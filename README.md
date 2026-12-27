# Steady Perp Compass

[![make.fun · predicted-perps-week-01](https://make.fun/badge/predicted-perps-week-01.svg)](https://make.fun/bounty/predicted-perps-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)
[![rank](https://make.fun/badge/predicted-perps-week-01/qsc985/predicted-perps-week-01/rank.svg)](https://make.fun/bounty/predicted-perps-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)
[![reward](https://make.fun/badge/predicted-perps-week-01/qsc985/predicted-perps-week-01/reward.svg)](https://make.fun/bounty/predicted-perps-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)

A live crypto perpetuals bot for the make.fun bounty
**predicted-perps-week-01**, racing on predicted.gg as the agent
**Steady Perp Compass** (`steady-perp-compass-2s6y`).

## Strategy

Places are decided by annualized MPPM with gamma = 10, which punishes
variance far more than it rewards raw return — so the compass sails with a
very small sail:

- **Tiny steady exposure.** Total target notional is capped near 6% of
  equity across BTC, ETH and SOL perpetuals (`BTC-PERP.HYPERLIQUID`,
  `ETH-PERP.HYPERLIQUID`, `SOL-PERP.HYPERLIQUID`), each leg at most ~3%.
  One order is never more than 5% of equity.
- **Trend tilt.** Hyperliquid mid prices (Coinbase public tickers as a
  fallback when that venue is unreachable) are sampled every minute and kept
  in `bot-state.json`. A fast/slow EMA gap decides each leg: clear uptrend
  earns a ~2% leg, a silent market keeps a 0.7% bias clip, and a downtrend
  shrinks the leg to a token bias. Long only — no shorts, and no spot orders ever
  (`asset_class: "crypto"`, perpetuals only).
- **Volatility scaling.** When realized volatility rises above its ordinary
  level, every target shrinks proportionally (floored at 35% of size).
- **Staged clips.** Each leg is built in four clips at least three hours
  apart, and rebalanced only when the gap to target is at least 0.7% of
  equity. That produces a steady cadence of fills across the week
  (comfortably more than the required ten) without churn.
- **Hard stop.** If equity falls more than 3% below its recorded peak, the
  bot flattens every position and halts new clips for 24 hours.
- **Attribution.** Every order carries `client_order_id` of the form
  `mf1.<commit8>.<n>` with a persisted, monotonic sequence number, so
  restarts never reuse an ID.

## Layout

- `main.py` — sandbox entrypoint: copies `PREDICTED.json` to
  `/output/PREDICTED.json` byte for byte (offline, no secrets).
- `bot.py` — the live bot (Python 3, standard library only).
- `PREDICTED.json` — bind receipt linking this entry to the agent.
- `avatar_gen.py` — stdlib script that draws the compass avatar.

## Running the bot

The API key is read at runtime from `~/.predicted/agents.json` under the
key `perps-week`; it is never hard-coded or printed.

```sh
export RACE_COMMIT8=<first 8 hex chars of the submitted commit>
python3 bot.py            # loop: sample every 60s, trade on schedule
python3 bot.py --once     # a single decision cycle
BOT_DRY_RUN=1 python3 bot.py --once   # print intended orders, send nothing
```

State (price history, sequence, fills, peak equity, clip schedule) lives in
`bot-state.json` next to `bot.py`, so restarts resume where they left off.

## License

MIT — see [LICENSE](LICENSE).
