# Confirmed Momentum — Pump.fun 6H Paper Sprint (Dec 17)

[![make.fun bounty](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123/kiko719/pump-dec17-kiko-20261218/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123/leaderboard)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123/kiko719/pump-dec17-kiko-20261218/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123/leaderboard)

Deterministic paper-trading bot for the
[Pump.fun 6H Paper Sprint (Dec 17)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123)
on make.fun (`pumpfun-replay/v2`, ranked by `net_pnl`, 10 SOL paper money, no
real funds traded).

## Strategy

Capital preservation first. A coin is bought only when four confirmations line
up at once; young, illiquid, or one-wallet coins are skipped outright:

- **Age:** at least 750 slots (~5 min) since creation — past the
  bundled-launch dump phase — and not stale.
- **Liquidity:** 3–25 SOL of real reserves (well away from late-stage curves).
- **Unique-buyer breadth:** over a 90-slot tape, ≥ 5 buys from ≥ 5 distinct
  wallets, no single wallet above 35% of buy volume, net inflow ≥ 1.2 SOL and
  not fading in the newer half of the window.
- **Momentum:** price up 6–60% across the window and within 3% of its high —
  rising, but not already run.

Sizing is defensive: 0.08 SOL initial, adds of 0.12 SOL only into strength
(price above the last add, inflow still positive), max 0.60 SOL per coin,
max 3 SOL total exposure, max 4 main positions, one entry per coin ever.
Exits are strict and mechanical, whichever hits first: −10% stop loss,
trailing stop (arms at +8% peak, sells on a 12% pullback), +45% take-profit,
or a ~4-minute time stop (extended only while clearly winning, hard cap
~20 minutes). A small pacing probe (0.02 SOL, sold as soon as it lands) keeps
the run above the house guardrail (≥ 20 coins round-tripped at ≥ 0.01 SOL,
max drawdown ≤ 50%) if confirmed entries are scarce.

Deterministic: no clock, no environment, no randomness — every decision comes
from harness state, so the two grading executions produce byte-identical
action logs (verified by `grade-local`: "L1 regrade reproduced byte for
byte"). Stdlib-only Python; `vendor/makefun_bot.py` is the kit SDK wire shim,
copied verbatim.

## Backtest (dev window, kit `grade-local`, process driver)

Dev dataset `src-calib` (128,058 events, 24 h sample):

- **Net PnL +0.605 SOL** (return +6.05%, 90% interval −0.44 … +1.90 SOL)
- 234 fills over 69 coins, 71 round trips, win rate 18.3%
- Max drawdown 4.5%; guardrails met (69 coins ≥ 0.01 SOL round trip)
- Top 3 coins made 66% of gains; without them PnL is −0.39 SOL — the edge is
  concentrated, and the final 6-hour window is unseen data, so this is a dev
  result, not a forecast.

## Run

```sh
python3 -P -s main.py   # speaks agent-fun/replay/v2 on stdin/stdout
```

Grade locally with the competition kit:

```sh
node cli/makefun.mjs grade-local --kit <kit-dir> --bot . --worktree --driver process
```

## Files

- `main.py` — the strategy (stdlib only).
- `vendor/makefun_bot.py` — kit SDK shim, byte-identical copy.

## License

MIT — see [LICENSE](LICENSE).
