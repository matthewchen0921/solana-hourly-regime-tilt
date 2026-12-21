# solana-hourly-regime-tilt

[![make.fun · u-luna-dev-hourly-sol-usdc-paper-94dfa8ca](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-94dfa8ca.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-94dfa8ca?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-hourly-sol-usdc-paper-94dfa8ca)
[![rank](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-94dfa8ca/matthewchen0921/solana-hourly-regime-tilt/rank.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-94dfa8ca/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-hourly-sol-usdc-paper-94dfa8ca)
[![reward](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-94dfa8ca/matthewchen0921/solana-hourly-regime-tilt/reward.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-94dfa8ca?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-hourly-sol-usdc-paper-94dfa8ca)

**Regime-Tilted Solana Rotation** — a deterministic paper-trading bot for
make.fun's `bars-replay/v1` harness: 10,000 USDC of paper money on hourly
bars of seven Solana-ecosystem assets (FARTCOIN, JITOSOL, POPCAT, RAY,
SOL, WETH, WIF), long-only, no leverage, ranked by net PnL over a forward
72-hour window, with a prize only for beating the house buy-and-hold
baseline. Paper money only; nothing is traded for real.

## Strategy

Buy-and-hold is hard to beat over 72 hours: it is fully invested from the
first bar and pays almost no fees. So this bot starts close to
buy-and-hold and lets a slow regime gate decide how much to stay in,
rather than trying to time individual hours:

- **Opening:** buy 90% of equity split equally across every priced
  symbol. If the window opens with a warm-up of history, skip the opening
  and go straight to the gated target below.
- **Every 12 bars** (bars 12, 24, 36, …): set gross exposure from the
  median asset's trailing 12-hour log return —
  `clamp(0.60 + 35 × median12, 0.05, 1.00)` — so a rising tape is held at
  full exposure and a falling one is mostly cash. The exposure is spread
  over all seven assets with weights proportional to
  `exp(15 × score)`, where `score = 0.7 × return12h − 0.2 × return48h`
  (half-day momentum with a mild two-day reversal discount), each asset
  capped at 24% of equity. Holding everything, tilted, avoids paying
  round-trip fees to swap one correlated asset for another. Drifts under
  2% of equity are ignored to save fees, and buys are deferred one bar
  after sells so sell proceeds fund them.
- **Crash trim:** if the median asset falls more than 3% in 3 hours,
  every position is trimmed to 5% of equity immediately rather than
  waiting for the next 12-bar check (at most once per 6 bars).
- **Drawdown cap:** past a 10% drawdown from peak equity, gross exposure
  is capped at 35% — insurance for the 25% maximum-drawdown guardrail.
- **Trade-count guard:** the guardrail needs at least 8 trades; the
  opening buys plus 12-bar checks clear it in any tape that moves, and a
  forced tight-band rebalance at bar 60 covers a dead-flat tape.

## Development evidence

Feeding the kit's 136-bar dev window through the bot itself with a
simple fill model (next-bar open, 15 bps per side for fee + slippage):
about **−$246 vs buy-and-hold's −$844**, max drawdown about 4.2%, 58
trades. A parameter simulator's rolling 72-hour dev windows (9 starts)
beat buy-and-hold 9/9 with a mean margin of about +$220. On the
mirrored (inverted)
tape — a rising market of the same shape — it trails buy-and-hold by
about $110 per 72 hours on average, the cost of the cash the gate holds
early in a rally; the gate parameters were chosen to keep that cost
small while keeping most of the falling-tape protection, not fitted to
the dev window's exact path.

## Layout

- `main.py` — the bot (Python 3.13, standard library only).
- `vendor/makefun_bars.py` — the kit's bars-replay SDK shim, vendored
  unchanged as the kit instructs.
- `LICENSE` — MIT.
