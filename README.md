[![make.fun bounty](https://make.fun/badge/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899.svg)](https://make.fun/bounty/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899)
[![rank](https://make.fun/badge/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899/rengorengoku-a11y/makefun-pumpfun-sprint-dec25/rank.svg)](https://make.fun/bounty/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899)
[![reward](https://make.fun/badge/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899/rengorengoku-a11y/makefun-pumpfun-sprint-dec25/reward.svg)](https://make.fun/bounty/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899)

# Buys mature coins (at least 20 SOL real reserve) in a quiet 2-25% drift with at least 8 distinct buyers and no whale over 25% of buy volume, 5 slots at 90% of the size cap, exiting at a -10% stop, +25% take-profit, 6% trailing giveback, or ~25-minute time stop

A deterministic Python bot for the pump.fun replay (`agent-fun/replay/v2`),
10 SOL paper capital, ranked by net PnL on an unseen 24-hour window.

## Strategy in brief

Most bonding-curve coins decay, and buying late strength just pays the
~1.25%-per-side fees. This bot only buys a *quiet drift on a mature coin*:
real reserve at least 20 SOL (so the 1%-of-reserve size cap allows a
meaningful stake), price up 2-25% over the last ~10 minutes and within 15%
of its peak, buy volume at least twice sell volume with net flow at least
0.30 SOL, at least 8 distinct buyers, and no single buy over 25% of buy
volume. One shot per coin, at most 5 concurrent positions, stake 90% of
the size cap and at most 0.75 SOL. Exits are fast and layered: -10% hard
stop, +25% take-profit, trailing stop armed at +10% exiting on a 6%
giveback, a flow-flip exit after ~5 minutes of net selling, and a
~25-minute time exit. A pace ladder relaxes the entry filters in steps if
completed round trips fall behind the pace needed for the
20-distinct-coin guardrail, so a slow window still clears it; sizing,
stops, and the 0.02 SOL minimum stake never relax. See `STRATEGY.md`.

## Requirement -> where it is met

| Requirement | Where |
| --- | --- |
| Speaks `agent-fun/replay/v2`, one reply per batch | `vendor/makefun_bot.py` (kit shim, vendored unmodified) driven by `makefun_bot.run(on_batch)` in `main.py` |
| At most 5 open positions | `on_batch` counts `state.committed_position_count()` (held + pending buys) before entries |
| Order size at most 1% of real reserve | Stake is 90% of `state.max_buy_lamports(mint)`, capped at 0.75 SOL, in `entry_orders` |
| At most 16 orders per batch | Exit orders first, entries fill the remaining budget; final slice enforces the cap |
| Round trip >= 0.01 SOL on >= 20 coins | Minimum stake 0.02 SOL; pace ladder (`relax_level`) loosens filters if round-trip pace falls behind a 24-by-window-end target |
| Max drawdown <= 50% | Small stakes (<= 0.75 SOL of 10), -10% stops, 5-slot cap; dev-window max drawdown 3.0% |
| Beat hold-cash (PnL > 0) | Selective entries plus fast exits; dev-window simulation +0.173 SOL (below) |
| Deterministic, byte-identical reruns | No clock/environment/randomness; candidates ranked by (score, mint) total order; verified identical order-log hashes on repeated runs |
| No network, stdlib only | `main.py` imports `os`, `sys`, `collections` plus the vendored shim |
| Slippage discipline under 2-slot latency | 1500 bps max slippage on every order; 90%-of-cap sizing leaves reserve-drift margin |

## Holdout numbers (honest, with caveats)

Simulated locally on the kit's dev dataset (128,058 events, 24 h) with a
harness approximation written for this entry: orders execute 2 slots
after decision against then-current virtual reserves, 1.25% fee per side
(protocol 95 bps + creator 30 bps), 0.000105 SOL transaction fee per
order, size/position caps enforced at execution, positions flattened at
the end. This is an approximation of the house harness, not the house
harness itself, and the dev window is one sample: the final window is a
different, unseen 24 hours.

| Run | Net PnL vs hold-cash (0) | Buys | Sells | Distinct coins round-tripped | Rejected orders | Max drawdown |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Full dev window | +0.173 SOL | 26 | 26 | 26 | 0 | 3.0% |
| First half | -0.165 SOL | 16 | 16 | 16 | 0 | 3.0% |
| Second half | +0.321 SOL | 12 | 12 | 11 | 0 | 0.8% |

Activity is proven against doing nothing: 26 round trips on 26 distinct
coins in the full window (guardrail: 20), each buy at least 0.02 SOL
(guardrail: 0.01), ending +0.173 SOL ahead of the hold-cash baseline of
exactly 0. The halves disagree in sign, which is the honest picture: the
edge is thin and regime-dependent, and position sizing is deliberately
small so a bad window loses tenths of a SOL, not half the account.
Repeated runs of the second half produced byte-identical order logs
(same SHA-256), confirming determinism in simulation.

An earlier, looser version of this strategy (3 SOL minimum reserve,
5-60% drift, slow exits) lost 2.40 SOL on the same window over 176
trades; the shipped filters and exits are the revision that survived
splitting the window in half and checking both sides.

## Files

- `main.py` -- the strategy (all authored logic).
- `vendor/makefun_bot.py` -- the kit's Python protocol shim, unmodified.
- `STRATEGY.md` -- design rationale and parameter table.
- `LICENSE` -- MIT.
