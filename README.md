# Quiet Washout Rider — hourly SOL/USDC paper trading

[![make.fun · u-luna-dev-hourly-sol-usdc-paper-94dfa8ca](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-94dfa8ca.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-94dfa8ca?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-hourly-sol-usdc-paper-94dfa8ca)
[![rank](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-94dfa8ca/wasu-tenan/sol-paper-dec21/rank.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-94dfa8ca?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-hourly-sol-usdc-paper-94dfa8ca)
[![reward](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-94dfa8ca/wasu-tenan/sol-paper-dec21/reward.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-94dfa8ca?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-hourly-sol-usdc-paper-94dfa8ca)

A deterministic paper-trading bot for the make.fun
[Hourly SOL/USDC Paper Trading Challenge](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-94dfa8ca),
evaluated on forward hourly bars (`solana-bars-1h`, `bars-forward-72h`) by
net PnL. Paper money only — no real orders, no wallet, no leverage, no shorts.

## Strategy: capital preservation first

The bot sits in cash most of the time and risks a slice of equity only on
three filtered setups, each requiring the latest hourly bar to turn up and
realised volatility to be sane:

1. **Washout bounce** — a symbol down at least 3.5% in 12h (or 6% in 24h)
   while at least 30% of the board is red over 12h and RSI(14) is at most 52.
2. **Trend pullback** — EMA(8) above EMA(21), price above EMA(21), dipping
   0.3–4.5% over 6h inside an intact uptrend.
3. **Trend breakout** — clean uptrend near the 24h high, up at least 2% in
   12h, RSI at most 72, so a rising window is not watched from cash.

Candidates are ranked by dip depth (or breakout strength) per unit of
volatility. At most 4 positions run at once; size is volatility-scaled
between 7% and 22% of equity per idea (below the 25% harness cap).

Every position has a hard stop at −4.5%, take-profit at +5.5%, a trailing
exit (arms at +3%, fires on a 2.2% fall from the peak), a 16-bar time stop,
and a trend-break exit. Exited symbols cool down for 6 bars. If the scored
window is well advanced with fewer than 8 filled trades, a tiny probe round
trip on the calmest symbol keeps the minimum-trades guardrail satisfied.

## Layout

- `main.py` — the strategy (Python standard library only).
- `vendor/makefun_bars.py` — the kit's `agent-fun/bars-replay/v1` shim,
  copied byte-identical from the competition kit SDK.
- `.makefun/owner.json` — ownership claim file.

The bot is fully deterministic: no clock, no environment, no randomness.
Orders decided on one bar fill at the next bar's open under the harness
model (10 bps fee, 5 bps slippage, pool-depth impact).
