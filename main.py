# SPDX-License-Identifier: MIT
"""Solana 1H paper-trading bot for make.fun's solana-bars-1h template.

Strategy (deterministic, long-only, no leverage):
  1. Open equal-weight across every priced symbol, like buy-and-hold, so a
     straight bull window is never missed while history is still thin.
  2. Every 12 bars starting at bar 12, rotate into the top 4 symbols by
     multi-horizon momentum (12h/24h/48h log returns, each scaled by
     sqrt(horizon)), keeping only names with a positive score. Weights are
     proportional to score, capped at the 25% per-symbol weight cap.
  3. Total exposure follows the equal-weight index trend (6h/12h/24h):
     full when the index is flat-to-up, 60% in a mild downtrend, 30% in a
     deep one, so bear windows bleed far less than buy-and-hold.
  4. Fast risk exit: if the index drops more than 2.5% in 3 hours, cut
     gross exposure to 35% immediately instead of waiting for the next
     scheduled rotation.

Turnover is deliberately low: each round trip pays the 10 bps fee, 5 bps
modelled slippage and constant-product impact on both sides, so rebalancing
hourly destroys more edge than it creates. Sell proceeds cannot fund buys
in the same reply, so a rotation sells on one bar and buys on the next.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

TOP_K = 4
LOOKBACKS = (12, 24, 48)
FIRST_ROTATION = 12
ROTATION_EVERY = 12
BUY_SLIPPAGE_BPS = 250
SELL_SLIPPAGE_BPS = 500
MIN_TRADE_FRACTION = 0.002  # ignore target changes under 0.2% of equity


class Bot:
    def __init__(self):
        self.history = {}       # symbol -> [close, ...] in arrival order
        self.opened = False     # initial equal-weight basket placed
        self.pending_buys = None  # {symbol: target_weight} for next bar
        self.risk_cut_done_at = -99

    # -- signal helpers -------------------------------------------------
    def momentum_score(self, closes):
        total = 0.0
        used = 0
        for lb in LOOKBACKS:
            if len(closes) > lb:
                total += math.log(closes[-1] / closes[-1 - lb]) / math.sqrt(lb)
                used += 1
        if used == 0:
            if len(closes) >= 2:
                return math.log(closes[-1] / closes[0])
            return 0.0
        return total / used

    def index_return(self, symbols, horizon):
        rets = []
        for s in symbols:
            closes = self.history.get(s, [])
            if len(closes) > horizon:
                rets.append(math.log(closes[-1] / closes[-1 - horizon]))
        if not rets:
            return None
        return sum(rets) / len(rets)

    def trend_exposure(self, symbols):
        parts = []
        for horizon in (6, 12, 24):
            r = self.index_return(symbols, horizon)
            if r is not None:
                parts.append(r)
        if not parts:
            return 1.0
        mkt = sum(parts) / len(parts)
        if mkt > -0.01:
            return 1.0
        if mkt > -0.03:
            return 0.6
        return 0.3

    def target_weights(self, symbols):
        scores = {s: self.momentum_score(self.history.get(s, [])) for s in symbols}
        ranked = sorted(symbols, key=lambda s: (-scores[s], s))
        chosen = [s for s in ranked[:TOP_K] if scores[s] > 0]
        if not chosen:
            return {}
        exposure = self.trend_exposure(symbols)
        raw = {s: max(scores[s], 0.0005) for s in chosen}
        total = sum(raw.values())
        weights = {s: min(0.25, exposure * raw[s] / total) for s in chosen}
        # Redistribute whatever the 25% cap clipped to names with room.
        for _ in range(3):
            excess = exposure - sum(weights.values())
            room = [s for s in chosen if weights[s] < 0.249]
            if excess <= 0.001 or not room:
                break
            for s in room:
                weights[s] = min(0.25, weights[s] + excess / len(room))
        return weights

    # -- order construction ---------------------------------------------
    def sell_orders(self, state, targets):
        """Sell every position down to its target weight (0 if absent)."""
        orders = []
        equity = state.equity
        for symbol, holding in sorted(state.positions.items()):
            if holding.qty <= 0:
                continue
            value = state.value(symbol, holding.qty)
            want = int(targets.get(symbol, 0.0) * equity)
            excess = value - want
            if excess <= max(1_000_000, int(MIN_TRADE_FRACTION * equity)):
                continue
            if want <= 0:
                qty = holding.qty
            else:
                qty = holding.qty * excess // value
            if qty > 0:
                orders.append({
                    "side": "sell",
                    "symbol": symbol,
                    "qty": qty,
                    "max_slippage_bps": SELL_SLIPPAGE_BPS,
                })
        return orders

    def buy_orders(self, state, targets):
        """Buy up to target weights with the cash actually on hand."""
        orders = []
        equity = state.equity
        cash = state.cash
        min_notional = int(state.hello["fees"]["min_notional_quote_units"])
        # Largest shortfall first, so scarce cash goes to the top names.
        gaps = []
        for symbol, weight in targets.items():
            held = state.positions.get(symbol)
            have = state.value(symbol, held.qty) if held else 0
            gaps.append((int(weight * equity) - have, symbol))
        for gap, symbol in sorted(gaps, reverse=True):
            if gap <= max(min_notional, int(MIN_TRADE_FRACTION * equity)):
                continue
            spend = min(gap, cash, state.weight_room(symbol))
            # Keep a small buffer so fees/impact never push a fill over cash.
            spend = spend * 999 // 1000
            if spend < min_notional:
                continue
            orders.append({
                "side": "buy",
                "symbol": symbol,
                "notional_quote_units": spend,
                "max_slippage_bps": BUY_SLIPPAGE_BPS,
            })
            cash -= spend
        return orders

    # -- main callback ----------------------------------------------------
    def on_batch(self, state, batch):
        for bar in batch["bars"]:
            self.history.setdefault(bar["symbol"], []).append(int(bar["c"]))
        if state.warming_up:
            return []
        symbols = [s["symbol"] for s in state.hello["symbols"]
                   if state.close(s["symbol"]) is not None]
        if not symbols:
            return []
        bar_index = state.seq - state.warmup_bars

        # Second leg of a rotation: yesterday's sells have settled into cash.
        if self.pending_buys is not None:
            targets = self.pending_buys
            self.pending_buys = None
            return self.buy_orders(state, targets)

        if not self.opened:
            self.opened = True
            return self.buy_orders(state, {s: 1.0 / len(symbols) for s in symbols})

        # Fast risk exit between scheduled rotations.
        gross = sum(state.value(s, h.qty) for s, h in state.positions.items())
        if gross > 0.35 * state.equity and bar_index - self.risk_cut_done_at >= 6:
            drop = self.index_return(symbols, 3)
            if drop is not None and drop < -0.025:
                self.risk_cut_done_at = bar_index
                scale = 0.35 * state.equity / gross
                targets = {}
                for s, h in state.positions.items():
                    targets[s] = state.value(s, h.qty) * scale / state.equity
                return self.sell_orders(state, targets)

        if bar_index >= FIRST_ROTATION and (bar_index - FIRST_ROTATION) % ROTATION_EVERY == 0:
            targets = self.target_weights(symbols)
            sells = self.sell_orders(state, targets)
            if sells:
                self.pending_buys = targets
                return sells
            return self.buy_orders(state, targets)
        return []


def main():
    bot = Bot()
    makefun_bars.run(bot.on_batch)


if __name__ == "__main__":
    main()
