# Strategy notes

## What the data said

Sampling candidate moments on the dev window (real reserve >= 5 SOL,
forward return over the next ~25k slots) showed the median coin decays
about -34% and only ~9% finish up more than 3%, while the median maximum
excursion is about +21%. Two conclusions drove the design:

1. **Entry quality is mostly about not buying the top.** Coins already up
   25-60% over ~10 minutes, or sitting exactly at their peak after a
   vertical move, had the worst forward returns. A quiet 2-25% drift on a
   coin that already holds at least 20 SOL of real reserve was the least
   bad shape, and requiring breadth (>= 8 distinct buyers, no single buy
   over 25% of buy volume, buy volume >= 2x sell volume) removed
   one-whale pumps that immediately round-tripped.
2. **Exit speed matters more than entry cleverness.** With slow exits
   (-18% stop, +80% target, ~1.5 h time stop) the same entries bled fees
   and decay. Fast layered exits (-10% stop, +25% take-profit, trailing
   stop armed at +10% with 6% giveback, ~25-minute time stop) turned the
   full dev window from -2.40 SOL (loose version, 176 trades) to
   +0.173 SOL (26 trades).

## Parameters

| Parameter | Value | Why |
| --- | --- | --- |
| Min real reserve | 20 SOL | Size cap (1% of reserve) then allows >= ~0.18 SOL stakes; smaller coins were fee fodder |
| Max real reserve | 78 SOL | Avoids the final stretch before curve completion |
| Flow window | 3000 slots (~10 min) | Long enough to measure drift/breadth, short enough to still be early |
| Drift band | +2% to +25% | Quiet accumulation, not a vertical top |
| Buy/sell volume | >= 2.0x, net >= 0.30 SOL | Real demand, not churn |
| Distinct buyers | >= 8 | Breadth over one whale |
| Max single buy share | 25% | One wallet is not a drift |
| Pullback from peak | <= 15% | Still near strength, not already collapsing |
| Stake | 90% of size cap, <= 0.75 SOL, >= 0.02 SOL | Margin for reserve drift over 2-slot latency; 0.02 keeps the 0.01 round-trip guardrail with room |
| Slots | 5 (cap) | Harness maximum; one shot per coin for breadth |
| Stop / take-profit | -10% / +25% | Matches the excursion distribution: cut decay, bank the median good move |
| Trailing | arm +10%, giveback 6% | Lets a runner pay a bit more without riding it back down |
| Time exit | 7000 slots (~25 min) if gain < 10% | A drift that has not paid is dead |
| Flow-flip exit | net <= -0.25 SOL over 1400 slots | Demand left; leave before the stop |
| Slippage | 1500 bps | Wide enough for latency, not a blank cheque |

## Guardrail pace ladder

The final window is unseen and could be slower than the dev window. The
bot tracks completed distinct-coin round trips against the pace that
reaches 24 by the estimated window end (~403k slots, the dev window's
slot count). Falling more than one round trip behind relaxes entry
filters one level at a time (reserve floor x0.72 per level, softer flow
and breadth requirements, wider drift band), up to 4 levels. Sizing,
stops, and the minimum stake never relax, so the insurance trades a
little entry quality for guardrail compliance instead of risking the
account. On the dev window the ladder barely engages (26 round trips
against a target of 24).

## Risks, stated plainly

- The edge is thin: first half of the dev window lost 0.165 SOL, second
  half made 0.321 SOL. A hostile final window can finish negative; the
  sizing keeps that loss in tenths of a SOL and drawdown far under 50%.
- Local simulation approximates the house harness (execution timing,
  fee application, completion handling). Numbers will differ in grading.
- Parameters were chosen by checking both halves of one dev window, not
  by fitting the full window alone, but one window is still one window.
