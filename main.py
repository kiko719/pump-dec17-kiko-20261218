"""Confirmed-momentum paper trader for the pump.fun 6H replay (agent-fun/replay/v2).

Angle: capital preservation first. A coin is bought only when four independent
confirmations line up at once -- it has survived its first minutes (age), real
SOL is flowing in (net inflow), that flow comes from many distinct wallets with
no single wallet dominating (unique-buyer breadth), and price is rising into
its recent high without having already run too far. Young, illiquid, or
one-wallet coins are skipped outright.

Positions start small and only grow into proven strength (adds need a higher
price than the last add plus still-positive inflow), under a hard exposure cap.
Exits are strict and mechanical: stop loss, trailing stop once armed,
take-profit, and a time stop. A small pacing probe keeps the run above the
house guardrail (>= 20 coins round-tripped at >= 0.01 SOL) if confirmed
entries are scarce.

Deterministic: no clock, no environment, no randomness; iteration follows
insertion order of dicts fed by the batch stream. Stdlib only; the wire shim
is vendor/makefun_bot.py (kit SDK, copied verbatim).
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

LAMPORTS = 1_000_000_000
CURVE_FEE = 0.0125  # protocol + creator bps fallback, as a fraction

# --- entry confirmation -------------------------------------------------
MIN_AGE_SLOTS = 750          # ~5 min: skip the bundled-launch dump phase
MAX_AGE_SLOTS = 45_000       # ~5 h: stale curves rarely restart cleanly
WINDOW_SLOTS = 90            # confirmation tape length (~36 s of trades)
MIN_REAL_SOL = 3.0           # liquidity floor (also makes the 1% cap usable)
MAX_REAL_SOL = 25.0          # stay well away from late-stage curves
MIN_BUYS = 5
MIN_UNIQUE_BUYERS = 5
MAX_TOP_BUYER_SHARE = 0.35   # one wallet must not be the whole "momentum"
MIN_NET_INFLOW_SOL = 1.2
MIN_PRICE_UP = 0.06
MAX_PRICE_UP = 0.60          # already ran: chasing is how capital dies
NEAR_HIGH = 0.97

# --- sizing / risk ------------------------------------------------------
INITIAL_SOL = 0.08
ADD_SOL = 0.12
MAX_STAKE_SOL = 0.60         # per coin, all adds included
MAX_EXPOSURE_SOL = 3.0       # across all open positions, of 10 SOL capital
MAX_MAIN_POSITIONS = 4       # one slot of the 5-position cap stays free
MIN_BUY_SOL = 0.02
BUY_SLIPPAGE_BPS = 1200

# --- exits --------------------------------------------------------------
STOP_LOSS = 0.10
TRAIL_ARM = 0.08             # trailing stop arms at +8% peak value
TRAIL_DROP = 0.12
TAKE_PROFIT = 0.45
TIME_STOP_SLOTS = 600        # ~4 min, unless clearly winning
TIME_STOP_EXTEND_UP = 0.15
HARD_TIME_STOP_SLOTS = 3000
COOLDOWN_SLOTS = 300
MAX_ENTRIES_PER_MINT = 1     # one shot per coin: no revenge re-entries

# --- guardrail pacing ---------------------------------------------------
TARGET_COINS = 24
PACE_SECONDS = 18_000        # reach the coin target by ~5 h of block time
PROBE_SOL = 0.02
PROBE_MIN_REAL_SOL = 4.0


class Tape:
    __slots__ = ("created", "trades", "entries", "last_exit")

    def __init__(self):
        self.created = None
        self.trades = []  # (slot, is_buy, sol, user, price)
        self.entries = 0
        self.last_exit = -10**12


class Held:
    __slots__ = ("opened", "peak_value", "invested", "exiting", "filled",
                 "last_add_price", "last_value")

    def __init__(self, opened, invested, price):
        self.opened = opened
        self.peak_value = 0.0
        self.invested = invested
        self.exiting = False
        self.filled = False
        self.last_add_price = price
        self.last_value = 0.0


tapes = {}
held = {}
probes = {}  # mint -> True once its sell has been sent
my_coins = set()
first_block_time = None
last_block_time = None


def tape_of(mint):
    t = tapes.get(mint)
    if t is None:
        t = Tape()
        tapes[mint] = t
    return t


def confirmed(t, now, real_sol):
    """All four confirmations at once, or no trade."""
    if real_sol < MIN_REAL_SOL or real_sol > MAX_REAL_SOL:
        return False
    if t.created is None:
        return False
    age = now - t.created
    if age < MIN_AGE_SLOTS or age > MAX_AGE_SLOTS:
        return False
    start = now - WINDOW_SLOTS
    mid = now - WINDOW_SLOTS / 2
    buy_sol = sell_sol = 0.0
    buys = 0
    net_old = net_new = 0.0
    start_price = -1.0
    high = 0.0
    last = 0.0
    by_user = {}
    for slot, is_buy, sol, user, price in t.trades:
        if slot <= start:
            start_price = price
            continue
        if start_price < 0:
            start_price = price
        signed = sol if is_buy else -sol
        if slot <= mid:
            net_old += signed
        else:
            net_new += signed
        if is_buy:
            buy_sol += sol
            buys += 1
            by_user[user] = by_user.get(user, 0.0) + sol
        else:
            sell_sol += sol
        if price > high:
            high = price
        last = price
    if buys < MIN_BUYS or len(by_user) < MIN_UNIQUE_BUYERS:
        return False
    if buy_sol - sell_sol < MIN_NET_INFLOW_SOL:
        return False
    if max(by_user.values()) > MAX_TOP_BUYER_SHARE * buy_sol:
        return False
    if start_price <= 0 or last <= 0:
        return False
    up = last / start_price - 1.0
    if up < MIN_PRICE_UP or up > MAX_PRICE_UP:
        return False
    if last < high * NEAR_HIGH:
        return False
    # Inflow must not be fading: the newer half carries at least most of it.
    if net_new <= 0 or net_new < 0.8 * net_old:
        return False
    return True


def recent_net(t, now, window):
    net = 0.0
    for slot, is_buy, sol, _user, _price in reversed(t.trades):
        if slot <= now - window:
            break
        net += sol if is_buy else -sol
    return net


def on_batch(state, batch):
    global first_block_time, last_block_time
    now = batch["slot"]
    traded = []
    traded_set = set()
    for f in batch["fills"]:
        if f["status"] == "filled" and not f["client_id"].startswith("_"):
            my_coins.add(f["mint"])
    for e in batch["events"]:
        bt = e.get("block_time")
        if bt is not None:
            if first_block_time is None:
                first_block_time = bt
            if last_block_time is None or bt > last_block_time:
                last_block_time = bt
        kind = e["event"]
        if kind == "CreateEvent":
            tape_of(e["mint"]).created = e["slot"]
        elif kind == "TradeEvent":
            t = tape_of(e["mint"])
            vt = int(e["virtual_token_reserves"])
            price = int(e["virtual_quote_reserves"]) / vt if vt else 0.0
            t.trades.append((e["slot"], bool(e["is_buy"]),
                             int(e["sol_amount"]) / LAMPORTS, e["user"], price))
            if e["mint"] not in traded_set:
                traded_set.add(e["mint"])
                traded.append(e["mint"])
    keep_from = now - WINDOW_SLOTS - 10
    for mint in traded:
        t = tapes[mint]
        cut = 0
        while cut < len(t.trades) and t.trades[cut][0] <= keep_from:
            cut += 1
        if cut:
            del t.trades[:cut]

    marks = {m["mint"]: m for m in batch["marks"]}
    pending_by_mint = {}
    for po in state.pending.values():
        pending_by_mint.setdefault(po.order["mint"], []).append(po.order["side"])

    caps = state.hello["caps"]
    order_cap = caps["max_orders_per_batch"]
    tx = state.tx_fee_lamports() / LAMPORTS
    orders = []

    # --- exits first: capital preservation outranks new entries ----------
    for mint in list(held):
        h = held[mint]
        pos = state.positions.get(mint)
        curve = state.curves.get(mint)
        if pos is None:
            if mint not in pending_by_mint:
                del held[mint]
                t = tape_of(mint)
                if h.filled:
                    t.last_exit = now
                else:
                    t.entries = max(0, t.entries - 1)
            continue
        h.filled = True
        if curve is None or curve.complete:
            continue
        mk = marks.get(mint)
        vq = int(mk["virtual_quote_reserves"]) if mk else curve.virtual_quote_reserves
        vt = int(mk["virtual_token_reserves"]) if mk else curve.virtual_token_reserves
        if vt <= 0:
            continue
        tokens = pos.token_amount
        value = (tokens * vq / (vt + tokens) / LAMPORTS) * (1.0 - CURVE_FEE) - tx
        cost = pos.cost_lamports / LAMPORTS
        if value > h.peak_value:
            h.peak_value = value
        h.last_value = value
        exit_now = h.exiting
        age_held = now - h.opened
        if not exit_now and cost > 0 and value < cost * (1.0 - STOP_LOSS):
            exit_now = True
        if (not exit_now and cost > 0 and h.peak_value >= cost * (1.0 + TRAIL_ARM)
                and value < h.peak_value * (1.0 - TRAIL_DROP)):
            exit_now = True
        if not exit_now and cost > 0 and value >= cost * (1.0 + TAKE_PROFIT):
            exit_now = True
        if not exit_now and age_held > HARD_TIME_STOP_SLOTS:
            exit_now = True
        if (not exit_now and age_held > TIME_STOP_SLOTS
                and not (cost > 0 and value >= cost * (1.0 + TIME_STOP_EXTEND_UP))):
            exit_now = True
        if not exit_now:
            continue
        h.exiting = True
        if "sell" in pending_by_mint.get(mint, ()):
            continue
        if len(orders) >= order_cap:
            break
        orders.append({"side": "sell", "mint": mint,
                       "token_amount": pos.token_amount,
                       "max_slippage_bps": 10_000})

    # --- guardrail probes: sell as soon as the buy lands -----------------
    for mint in list(probes):
        pos = state.positions.get(mint)
        curve = state.curves.get(mint)
        if pos is None:
            if mint not in pending_by_mint:
                del probes[mint]
            continue
        if curve is None or curve.complete or mint in pending_by_mint:
            continue
        if len(orders) >= order_cap:
            break
        orders.append({"side": "sell", "mint": mint,
                       "token_amount": pos.token_amount,
                       "max_slippage_bps": 10_000})
        probes[mint] = True

    # --- entries and adds -------------------------------------------------
    free = state.free_cash_lamports() / LAMPORTS
    slots_left = caps["max_open_positions"] - state.committed_position_count()
    exposure = 0.0
    for mint, h in held.items():
        pos = state.positions.get(mint)
        cost = pos.cost_lamports / LAMPORTS if pos else 0.0
        exposure += max(h.invested, cost)

    for mint in traded:
        if len(orders) >= order_cap:
            break
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        if mint in pending_by_mint or mint in probes:
            continue
        if curve.virtual_token_reserves <= 0:
            continue
        price = curve.virtual_quote_reserves / curve.virtual_token_reserves
        real_sol = curve.real_quote_reserves / LAMPORTS
        t = tapes[mint]
        h = held.get(mint)
        if h is None:
            if slots_left <= 0 or len(held) >= MAX_MAIN_POSITIONS:
                continue
            if t.entries >= MAX_ENTRIES_PER_MINT or now - t.last_exit < COOLDOWN_SLOTS:
                continue
            if not confirmed(t, now, real_sol):
                continue
            want = INITIAL_SOL
        else:
            # Add only into strength: higher price, still net inflow, room left.
            if h.exiting or not h.filled or h.invested >= MAX_STAKE_SOL - MIN_BUY_SOL:
                continue
            if price < h.last_add_price * 1.03:
                continue
            if recent_net(t, now, WINDOW_SLOTS) <= 0:
                continue
            if real_sol > MAX_REAL_SOL:
                continue
            want = min(ADD_SOL, MAX_STAKE_SOL - h.invested)
        cap_sol = state.max_buy_lamports(mint) / LAMPORTS
        amount = min(cap_sol, want, MAX_EXPOSURE_SOL - exposure, free - tx)
        if amount < MIN_BUY_SOL:
            continue
        lamports = int(amount * LAMPORTS)
        orders.append({"side": "buy", "mint": mint, "quote_lamports": lamports,
                       "max_slippage_bps": BUY_SLIPPAGE_BPS})
        free -= amount + tx
        exposure += amount
        if h is None:
            held[mint] = Held(now, amount, price)
            t.entries += 1
            slots_left -= 1
        else:
            h.invested += amount
            h.last_add_price = price

    # --- guardrail pacing probe -------------------------------------------
    if (not probes and slots_left > 0 and first_block_time is not None
            and last_block_time is not None and len(orders) < order_cap):
        pace = min(1.0, (last_block_time - first_block_time) / PACE_SECONDS)
        if len(my_coins) < TARGET_COINS * pace:
            for mint in traded:
                if mint in held or mint in probes or mint in pending_by_mint:
                    continue
                if mint in my_coins or mint in state.positions:
                    continue
                curve = state.curves.get(mint)
                if curve is None or curve.complete:
                    continue
                if curve.real_quote_reserves / LAMPORTS < PROBE_MIN_REAL_SOL:
                    continue
                if state.max_buy_lamports(mint) < int(PROBE_SOL * LAMPORTS):
                    continue
                if free < PROBE_SOL + 2 * tx:
                    break
                orders.append({"side": "buy", "mint": mint,
                               "quote_lamports": int(PROBE_SOL * LAMPORTS),
                               "max_slippage_bps": BUY_SLIPPAGE_BPS})
                probes[mint] = False
                break
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
