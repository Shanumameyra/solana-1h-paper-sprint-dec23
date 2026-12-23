# Solana 1H Paper Sprint Bot

[![make.fun competition](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-fa2d5333.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-fa2d5333)
[![rank](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-fa2d5333/Shanumameyra/solana-1h-paper-sprint-dec23/rank.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-fa2d5333)
[![reward](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-fa2d5333/Shanumameyra/solana-1h-paper-sprint-dec23/reward.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-fa2d5333)

A deterministic paper-trading bot for make.fun's `solana-bars-1h` template
(`bars-forward-72h`, ranked by `net_pnl`). Paper money only; no real funds
are traded. Entry for the
[Solana 1H Bar Paper Sprint (Dec 23)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-fa2d5333)
bounty.

## Strategy

Long-only, no leverage, deliberately low turnover (every round trip pays
the 10 bps fee, 5 bps modelled slippage and constant-product price impact
on both sides):

1. **Open equal-weight** across every priced symbol, like buy-and-hold, so
   a straight bull window is never missed while history is still thin.
2. **Rotate every 12 bars** starting at bar 12 into the top 4 symbols by
   multi-horizon momentum (12h/24h/48h log returns, each scaled by
   sqrt(horizon)), keeping only names with a positive score. Weights are
   proportional to score, capped at the 25% per-symbol weight cap.
3. **Trend-scaled exposure**: total exposure follows the equal-weight
   index trend (6h/12h/24h) — full when flat-to-up, 60% in a mild
   downtrend, 30% in a deep one.
4. **Fast risk exit**: if the index drops more than 2.5% in 3 hours, gross
   exposure is cut to 35% immediately instead of waiting for the next
   scheduled rotation.

Sell proceeds cannot fund buys in the same reply, so a rotation sells on
one bar and buys on the next. The bot is fully deterministic: no clock, no
environment, no unseeded randomness; the two grader executions produce
byte-identical action logs.

## Local results (dev window, kit grader)

- Net PnL **-550.14 USDC** vs buy-and-hold baseline **-869.34 USDC**
  (margin +319.20 USDC on the published dev window)
- Max drawdown 5.5%, 45 trades over 7 symbols, guardrails met
  (min 8 trades, max 25% drawdown)
- Reproduced byte for byte across the grader's two executions

The final phase grades on a fresh 72-hour window recorded after entries
close, so the dev result is a sanity check, not a promise.

## Layout

- `main.py` — the bot (Python 3.13, standard library only)
- `vendor/makefun_bars.py` — the kit's `agent-fun/bars-replay/v1` shim

## License

MIT — see [LICENSE](LICENSE).
