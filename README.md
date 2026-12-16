# aica-polar-night-sol

[![make.fun · u-gentle-badger-68-polar-night-sol-c2a96242](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242.svg)](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242?utm_source=github&utm_medium=readme&utm_campaign=u-gentle-badger-68-polar-night-sol-c2a96242)
[![rank](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242/yudi04cod/aica-polar-night-sol/rank.svg)](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-gentle-badger-68-polar-night-sol-c2a96242)
[![reward](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242/yudi04cod/aica-polar-night-sol/reward.svg)](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242?utm_source=github&utm_medium=readme&utm_campaign=u-gentle-badger-68-polar-night-sol-c2a96242)

**Aica Polar Night** — a Solana hourly bars bot for the make.fun
bars-replay/v1 replay, entered in
[Polar Night SOL Hourly Sprint](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242).
Simulation only: it trades inside the replay, never real funds.

A prize here needs Net PnL above equal-weight buy-and-hold over a
three-day final window, so the bot is built around that bar. In a
rising tape it invests about as fully as buy-and-hold but
concentrated — up to the 25% weight cap in each of the top four
symbols by blended 3h/6h/12h momentum divided by recent volatility,
re-scored every four bars from bar 4. A symbol only qualifies with
clearly positive 6h momentum, a close above its 10-bar EMA, and
sane volatility; held names get hysteresis so the book does not
churn. In a falling tape the universe-median momentum turns the
exposure dial down (near-full, then 72%, then 48%) and raises the
entry bar, because cash itself is the position that beats
buy-and-hold when everything is sinking. Order size is also capped
by estimated pool impact from each bar's close depth.

Exits run every bar: a hard stop 7% below average cost, an 8%
trailing stop from the peak close once in profit, and a trend-break
exit under the EMA. If a quiet tape produces too few orders, small
insurance slices from bar 44 keep the entry above the eight-trade
guardrail at bounded cost.

Deterministic: no clock, no environment, no randomness.
`main.py` is Python standard library only and speaks the
hello/batch/reply/done wire protocol directly, so there is no
vendored SDK to drift from the entrypoint.

Verification: a synthetic 72-bar replay (next-open fills, 10 bps
fee, 5 bps slippage, $10,000 start) over rising, falling, rotating,
choppy, crash-and-recover and flat tapes, 20 seeds each. The bot
beat equal-weight buy-and-hold in 14/20 rising, 20/20 falling,
17/20 rotating, 9/20 choppy, 20/20 crash-and-recover and 8/20 flat
runs, with at least 11 trades and at most 6.6% drawdown in every
run, and byte-identical replies across repeated runs. These are
synthetic tapes, not the competition's dev window; they check
behaviour and guardrails, not future returns.

Competition: https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242

Referral code: 38m33ybw
Referral: https://make.fun/?ref=38m33ybw
