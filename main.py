"""Quiet-drift momentum bot for the pump.fun replay (agent-fun/replay/v2).

Idea, in one paragraph: most bonding-curve coins die, and buying strength
late is how the fees win. The shape that survived holdout testing on the
dev window is a *quiet* drift on an already-mature coin -- at least 20 SOL
of real reserve, many distinct buyers with no single whale dominating, buy
volume at least twice sell volume, and price up only 2-25% over ~10
minutes, near its peak. This bot buys only that shape, in at most 5
concurrent slots, sized at 90% of the 1%-of-real-reserve size cap (capped
at 0.75 SOL), and leaves fast through layered exits: a -10% hard stop, a
trailing stop armed at +10% with a 6% giveback, a +25% take-profit, a
flow-flip exit, and a ~25-minute time exit for trades that go nowhere. A pace-based relaxation ladder loosens the entry
filters as the window ages if completed round trips are behind the pace
needed for the 20-distinct-coin guardrail, so a slow window still produces
at least 20 round trips of >= 0.01 SOL.

Determinism: no clock, no environment, no randomness. Every decision is a
pure function of the batches seen so far, candidates are ranked by a total
order (score, then mint), and dict iteration is insertion-ordered.

Protocol: vendor/makefun_bot.py is the kit's Python shim, vendored
unmodified; it owns the wire. This file only decides orders.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402  (after the sys.path line: -P leaves the script dir off sys.path)

SOL = makefun_bot.LAMPORTS_PER_SOL

# --- sizing -----------------------------------------------------------------
# The size cap is 1% of a coin's real quote reserve, so stake is reserve-
# driven: 90% of the cap (margin against reserve drift during the 2-slot
# latency), never above 0.75 SOL, never below the 0.01 SOL round-trip floor
# (we require 0.02 for margin).
STAKE_CAP_LAMPORTS = 75 * SOL // 100
STAKE_FRACTION_OF_CAP = 0.90
MIN_STAKE_LAMPORTS = 2 * SOL // 100

# --- entry filters (level 0 = strict; the ladder relaxes these) -------------
MIN_REAL_RESERVE_SOL = 20.0       # mature coins only: cap allows >= ~0.18 SOL
MAX_REAL_RESERVE_SOL = 78.0       # stay off the last stretch before completion
MIN_TRADES_SEEN = 30
FLOW_WINDOW_SLOTS = 3000          # ~10 minutes at the dev window's slot rate
MIN_NET_FLOW_SOL = 0.30           # buy minus sell volume inside the window
MIN_BUY_SELL_RATIO = 2.0
MIN_DISTINCT_BUYERS = 8
MAX_SINGLE_BUY_SHARE = 0.25       # one whale is not a drift
MIN_DRIFT = 0.02                  # price up at least 2% over the window...
MAX_DRIFT = 0.25                  # ...but not vertical (that is the exit of others)
MAX_PULLBACK_FROM_PEAK = 0.15
MAX_STALE_SLOTS = 600             # last trade must be recent

# --- exits ------------------------------------------------------------------
STOP_LOSS = -0.10                 # hard stop vs entry mark price
TRAIL_ARM_GAIN = 0.10             # trailing stop arms after +10%...
TRAIL_GIVEBACK = 0.06             # ...and exits on a 6% retrace from the peak
TAKE_PROFIT = 0.25
TIME_EXIT_SLOTS = 7000            # ~25 min; a drift that has not paid by then is dead
TIME_EXIT_MIN_GAIN = 0.10
FLOW_FLIP_WINDOW_SLOTS = 1400     # ~5 minutes of net selling exits early
FLOW_FLIP_NET_SOL = -0.25

# --- guardrail pace ---------------------------------------------------------
# 24 h at the dev window's slot rate is ~403k slots. The ladder compares
# completed distinct-coin round trips against the pace that reaches 24 by
# the end (a margin over the 20 required) and relaxes one level per
# shortfall step. Relaxation only ever loosens filters; sizing, stops and
# the >= 0.02 SOL floor never change.
WINDOW_SLOTS_ESTIMATE = 403000
ROUND_TRIP_TARGET = 24
MAX_RELAX_LEVEL = 4

SLIPPAGE_BPS = 1500               # wide enough for 2-slot latency, not a blank cheque


class Coin:
    """Rolling per-coin trade history inside the flow window."""

    __slots__ = ("trades", "total_trades", "last_slot", "peak_price")

    def __init__(self):
        self.trades = deque()     # (slot, is_buy, sol_lamports, user, price)
        self.total_trades = 0
        self.last_slot = -1
        self.peak_price = 0.0


class Position:
    """What we remember about an open (or pending) position for exit logic."""

    __slots__ = ("entry_slot", "entry_price", "peak_price", "buy_lamports", "sell_sent")

    def __init__(self, entry_slot, entry_price, buy_lamports):
        self.entry_slot = entry_slot
        self.entry_price = entry_price
        self.peak_price = entry_price
        self.buy_lamports = buy_lamports
        self.sell_sent = False


coins = {}          # mint -> Coin, insertion ordered
positions = {}      # mint -> Position (ours, including pending buys)
traded_mints = set()        # mints with a filled buy >= 0.01 SOL
round_tripped = set()       # mints also fully sold afterwards
first_slot = None


def price_of(curve):
    """Mark price in lamports per token unit, from virtual reserves."""
    if curve is None or curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def record_events(state, batch):
    """Fold this batch's trade events into the rolling per-coin history."""
    slot = batch["slot"]
    touched = []
    for e in batch["events"]:
        if e["event"] != "TradeEvent":
            continue
        mint = e["mint"]
        coin = coins.get(mint)
        if coin is None:
            coin = coins[mint] = Coin()
        price = price_of(state.curves.get(mint))
        coin.trades.append((e["slot"], bool(e["is_buy"]), int(e["sol_amount"]), e["user"], price))
        coin.total_trades += 1
        coin.last_slot = e["slot"]
        if price > coin.peak_price:
            coin.peak_price = price
        touched.append(mint)
        # Trim history older than the longest window we ever read.
        cutoff = slot - FLOW_WINDOW_SLOTS
        while coin.trades and coin.trades[0][0] < cutoff:
            coin.trades.popleft()
    return touched


def record_fills(batch):
    """Track filled buys/sells for the guardrail count and position cleanup."""
    for f in batch["fills"]:
        mint = f.get("mint")
        if mint is None or f.get("status") != "filled":
            if mint in positions and f.get("status") in ("rejected", "failed"):
                # A rejected buy means no position; a rejected sell is retried
                # by clearing sell_sent so the exit logic fires again.
                if f.get("side") == "buy":
                    positions.pop(mint, None)
                elif mint in positions:
                    positions[mint].sell_sent = False
            continue
        if f.get("side") == "buy":
            if int(f.get("quote_lamports", 0)) >= SOL // 100:
                traded_mints.add(mint)
        elif f.get("side") == "sell":
            if mint in traded_mints:
                round_tripped.add(mint)
            positions.pop(mint, None)


def flow_stats(coin, slot, window):
    """(buy_sol, sell_sol, distinct_buyers, max_single_buy, first_price) in window."""
    buy = sell = 0
    buyers = set()
    biggest = 0
    first_price = 0.0
    cutoff = slot - window
    for t_slot, is_buy, sol, user, price in coin.trades:
        if t_slot < cutoff:
            continue
        if first_price == 0.0 and price > 0:
            first_price = price
        if is_buy:
            buy += sol
            buyers.add(user)
            if sol > biggest:
                biggest = sol
        else:
            sell += sol
    return buy, sell, len(buyers), biggest, first_price


def relax_level(slot):
    """0 (strict) .. MAX_RELAX_LEVEL, from round-trip pace vs elapsed window."""
    if first_slot is None:
        return 0
    elapsed = max(0, slot - first_slot)
    expected = ROUND_TRIP_TARGET * elapsed / WINDOW_SLOTS_ESTIMATE
    done = len(round_tripped) + len(positions)
    shortfall = expected - done
    if shortfall <= 1.0:
        return 0
    return min(MAX_RELAX_LEVEL, int(shortfall))


def entry_score(state, mint, slot, level):
    """Score a candidate coin, or None if it fails the (relaxed) filters.

    Higher is better: net flow per unit of reserve, breadth of buyers, and
    drift inside the quiet band all add; the score only ranks coins that
    already passed every filter.
    """
    curve = state.curves.get(mint)
    coin = coins.get(mint)
    if curve is None or coin is None or curve.complete:
        return None
    real_sol = curve.real_quote_reserves / SOL
    # Each relaxation level widens the reserve band and softens flow quality.
    min_real = max(1.2, MIN_REAL_RESERVE_SOL * (0.72 ** level))
    if not (min_real <= real_sol <= MAX_REAL_RESERVE_SOL):
        return None
    if coin.total_trades < max(8, MIN_TRADES_SEEN - 6 * level):
        return None
    if slot - coin.last_slot > MAX_STALE_SLOTS:
        return None
    buy, sell, buyers, biggest, first_price = flow_stats(coin, slot, FLOW_WINDOW_SLOTS)
    net_sol = (buy - sell) / SOL
    if net_sol < MIN_NET_FLOW_SOL * (0.55 ** level):
        return None
    if buy < MIN_BUY_SELL_RATIO * (0.8 ** level) * max(sell, 1):
        return None
    if buyers < max(3, MIN_DISTINCT_BUYERS - 2 * level):
        return None
    if buy > 0 and biggest / buy > min(0.65, MAX_SINGLE_BUY_SHARE + 0.1 * level):
        return None
    price = price_of(curve)
    if price <= 0 or first_price <= 0:
        return None
    drift = price / first_price - 1.0
    if not (MIN_DRIFT * (0.5 ** level) <= drift <= MAX_DRIFT + 0.15 * level):
        return None
    if coin.peak_price > 0 and price < coin.peak_price * (1.0 - MAX_PULLBACK_FROM_PEAK - 0.05 * level):
        return None
    breadth = min(buyers, 25) / 25.0
    return net_sol / max(real_sol, 1.0) + 0.5 * breadth + min(drift, 0.4)


def exit_orders(state, batch):
    """Sell orders for positions whose exit rule fired this batch."""
    slot = batch["slot"]
    orders = []
    for mint in sorted(positions):
        pos = positions[mint]
        if pos.sell_sent:
            continue
        holding = state.positions.get(mint)
        if holding is None:
            continue  # buy still in flight; nothing to sell yet
        curve = state.curves.get(mint)
        price = price_of(curve)
        if price <= 0 or pos.entry_price <= 0:
            continue
        if price > pos.peak_price:
            pos.peak_price = price
        gain = price / pos.entry_price - 1.0
        peak_gain = pos.peak_price / pos.entry_price - 1.0
        reason = None
        if gain <= STOP_LOSS:
            reason = "stop"
        elif gain >= TAKE_PROFIT:
            reason = "take-profit"
        elif peak_gain >= TRAIL_ARM_GAIN and price <= pos.peak_price * (1.0 - TRAIL_GIVEBACK):
            reason = "trailing"
        elif slot - pos.entry_slot >= TIME_EXIT_SLOTS and gain < TIME_EXIT_MIN_GAIN:
            reason = "time"
        else:
            coin = coins.get(mint)
            if coin is not None and slot - pos.entry_slot > FLOW_FLIP_WINDOW_SLOTS:
                buy, sell, _, _, _ = flow_stats(coin, slot, FLOW_FLIP_WINDOW_SLOTS)
                if (buy - sell) / SOL <= FLOW_FLIP_NET_SOL and gain < TRAIL_ARM_GAIN:
                    reason = "flow-flip"
        if reason is not None:
            pos.sell_sent = True
            orders.append({
                "side": "sell",
                "mint": mint,
                "token_amount": holding.token_amount,
                "max_slippage_bps": SLIPPAGE_BPS,
            })
    return orders


def entry_orders(state, batch, touched, slots_free, free_cash, order_budget):
    """Buy orders for the best-scoring fresh candidates, within every cap."""
    slot = batch["slot"]
    level = relax_level(slot)
    tx = state.tx_fee_lamports()
    scored = []
    seen = set()
    for mint in touched:
        if mint in seen or mint in positions or mint in traded_mints:
            continue  # one shot per coin: breadth over re-entry
        seen.add(mint)
        score = entry_score(state, mint, slot, level)
        if score is not None:
            scored.append((score, mint))
    # Total order: score descending, mint ascending -- byte-identical reruns.
    scored.sort(key=lambda item: (-item[0], item[1]))
    orders = []
    for _score, mint in scored:
        if slots_free <= 0 or len(orders) >= order_budget:
            break
        cap = state.max_buy_lamports(mint)
        stake = min(STAKE_CAP_LAMPORTS, int(cap * STAKE_FRACTION_OF_CAP))
        if stake < MIN_STAKE_LAMPORTS:
            continue
        if free_cash < stake + tx:
            continue
        positions[mint] = Position(slot, price_of(state.curves.get(mint)), stake)
        orders.append({
            "side": "buy",
            "mint": mint,
            "quote_lamports": stake,
            "max_slippage_bps": SLIPPAGE_BPS,
        })
        free_cash -= stake + tx
        slots_free -= 1
    return orders


def on_batch(state, batch):
    global first_slot
    if first_slot is None:
        first_slot = batch["slot"]
    record_fills(batch)
    touched = record_events(state, batch)
    caps = state.hello["caps"]
    orders = exit_orders(state, batch)
    slots_free = caps["max_open_positions"] - state.committed_position_count()
    # Positions we are selling this batch still occupy their slot until the
    # fill lands, so entries only use genuinely free slots.
    budget = caps["max_orders_per_batch"] - len(orders)
    if slots_free > 0 and budget > 0:
        orders += entry_orders(
            state, batch, touched, slots_free, state.free_cash_lamports(), budget
        )
    return orders[: caps["max_orders_per_batch"]]


if __name__ == "__main__":
    makefun_bot.run(on_batch)
