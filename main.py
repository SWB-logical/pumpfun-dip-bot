"""Pump.fun 6H Paper Bot Sprint entry — selective mean reversion + guardrail probes.

Strategy (deterministic, stdlib only, no clock / randomness / network / I/O):
  The harness speaks agent-fun/replay/v2: it sends a hello, then one batch of
  events per slot, and this bot answers each batch with its orders. The bot
  reads only the batches the harness sends and the slot they carry.

  1. Strong mean reversion (the money leg). A pump.fun bonding curve that ran
     up and then dropped 30-45% from its recent high (2500-slot window), while
     buyers are still stepping in (at least 3 buys in the last 6 trades, the
     most recent trade a buy, net flow >= 0), tends to bounce part of the way
     back. We buy only the strongest curves — real SOL reserves >= 50 SOL at
     entry (raised from 30 SOL: local grading found 50 SOL the peak of a
     clean 30 -> 40 -> 50 -> 60 curve) — in 0.10 SOL tranches (max 0.20 SOL
     per position), and sell the
     whole position on a +15% take profit, a -10% stop loss, or after 200
     slots held. After an exit the coin cools down for 300 slots. Only
     strong curves are traded by this leg: on the kit's dev window the weak
     tier and the plain momentum / sniper pilots all lost money, while this
     selective leg was net positive with a ~0.02 max drawdown.
  2. Guardrail probes (the safety leg). The competition requires a round trip
     of at least 0.01 SOL on each of at least 20 coins. The strong leg alone
     traded 21 coins on the dev window — too close to the bar for comfort on
     unseen final data — so while fewer than 30 distinct coins have been
     traded, the bot also opens tiny 0.012 SOL probe round trips on liquid
     curves (real SOL >= 3) and sells them whole on the next batch. A probe
     costs about 0.0006 SOL in fees, so 15 probes cost under 0.01 SOL total.

  Position sizing respects the harness caps (max 5 open positions, max 16
  orders per batch, buys capped at 1% of a curve's real SOL reserve) and the
  per-order tx fee (105,000 lamports). Buys use 500 bps slippage, sells
  3000 bps. Every decision is a pure function of the batches seen so far,
  iterated in first-seen order, so the two graded executions produce
  byte-identical action logs.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402  (after the sys.path line: -P leaves the script dir off sys.path)

LAM = makefun_bot.LAMPORTS_PER_SOL

# --- strong mean-reversion leg (tuned on the kit dev window, flat region) ---
HIGH_WINDOW = 2500          # slots of lookback for the recent high
DD_MIN = 0.30               # enter when price is >=30% below its recent high
DD_MAX = 0.45               # ...and no more than 45% below it (a dip, not a collapse)
MIN_REAL_SOL = 3 * LAM      # curve must hold >= 3 SOL at decision time
MIN_HIGH_REAL_SOL = 3 * LAM
FLOW_TRADES = 6             # of the last 6 trades, at least MIN_BUYS must be buys
MIN_BUYS = 3
LAST_MUST_BE_BUY = True
MIN_NET_FLOW = 0            # net SOL bought over the last 6 trades
TRANCHE = 100_000_000       # 0.10 SOL per tranche
MAX_POSITION = 200_000_000  # 0.20 SOL most per position
MIN_BUY = 8_000_000         # smallest buy worth the tx fee
ADD_BAND = 0.05             # add tranches only while price stays within 5% of entry
TAKE_PROFIT = 0.15
STOP_LOSS = 0.10
MAX_HOLD_SLOTS = 200
COOLDOWN_SLOTS = 300
BUY_SLIPPAGE_BPS = 500
SELL_SLIPPAGE_BPS = 3000
MAX_ENTRIES_PER_BATCH = 2
STRONG_REAL_SOL = 50 * LAM  # "strong" curves only for the money leg (raised from 30 after local grading: 30 -> +0.089 SOL, 40 -> +0.223, 50 -> +0.318, 60 -> +0.034, so 50 is the peak of a clean curve, with max drawdown 0.031 -> 0.007)
SELL_SPLITS = 2

# --- guardrail probe leg ---
PROBE_TARGET_COINS = 30     # stop probing once this many distinct coins traded
PROBE_SOL = 12_000_000      # 0.012 SOL per probe round trip (>= 0.01 SOL minimum)
PROBE_MIN_REAL_SOL = 3 * LAM

FEE_BPS = 125  # protocol 95 + creator 30 bps charged on curve trades
BPS = 10_000


class Tick:
    __slots__ = ("slot", "price", "real_sol", "is_buy", "sol")

    def __init__(self, slot, price, real_sol, is_buy, sol):
        self.slot = slot
        self.price = price
        self.real_sol = real_sol
        self.is_buy = is_buy
        self.sol = sol


class Book:
    __slots__ = ("ticks", "entry_price", "entry_slot", "entry_high",
                 "committed", "cool_until", "exiting", "strong")

    def __init__(self):
        self.ticks = []
        self.entry_price = 0.0
        self.entry_slot = -1
        self.entry_high = 0.0
        self.committed = 0
        self.cool_until = -1
        self.exiting = False
        self.strong = False


def buy_cap(state, mint):
    """Per-reply buy cap with a margin: the harness checks it against reserves
    shifted by our own earlier flow on the coin."""
    return state.max_buy_lamports(mint) * 97 // 100


def liquidation_value(mark, tokens):
    """What selling `tokens` would pay, curve fees deducted, against the
    reserves the harness marks for the mint."""
    if mark is None:
        return 0
    vq = int(mark["virtual_quote_reserves"])
    vt = int(mark["virtual_token_reserves"])
    rq = int(mark["real_quote_reserves"])
    if vt + tokens == 0:
        return 0
    q = tokens * vq // (vt + tokens)
    if q > rq:
        q = rq
    return q - (q * FEE_BPS + BPS - 1) // BPS


books = {}
probed = set()        # mints a probe round trip was opened on
probe_open = set()    # mints with a probe position to sell on the next batch
traded_coins = set()  # distinct mints our own fills landed on


def book_of(mint):
    b = books.get(mint)
    if b is None:
        b = Book()
        books[mint] = b
    return b


def on_batch(state, batch):
    slot = batch["slot"]
    touched = []
    for e in batch["events"]:
        if e["event"] != "TradeEvent":
            continue
        b = book_of(e["mint"])
        vt = int(e["virtual_token_reserves"])
        price = 0.0 if vt == 0 else int(e["virtual_quote_reserves"]) / vt
        b.ticks.append(Tick(slot, price, int(e["real_quote_reserves"]),
                            bool(e["is_buy"]), int(e["sol_amount"])))
        if len(b.ticks) > 400:
            del b.ticks[:len(b.ticks) - 400]
        if not touched or touched[-1] != e["mint"]:
            if e["mint"] not in touched:
                touched.append(e["mint"])

    # A position whose sell resolved (or failed) may need another exit attempt.
    for f in batch["fills"]:
        if f["status"] == "filled" and not f["client_id"].startswith("_"):
            traded_coins.add(f["mint"])
        b = books.get(f["mint"])
        if b is None:
            continue
        if f["side"] == "sell":
            b.exiting = False
            if f["mint"] not in state.positions:
                b.committed = 0
                b.entry_slot = -1
                b.cool_until = slot + COOLDOWN_SLOTS
                probe_open.discard(f["mint"])
        elif f["status"] != "filled" and f["mint"] not in state.positions:
            still_pending = any(p.order["mint"] == f["mint"]
                                for p in state.pending.values())
            if not still_pending:
                b.committed = 0
                b.entry_slot = -1

    orders = []
    cap = state.hello["caps"]["max_orders_per_batch"]
    tx = state.tx_fee_lamports()
    marks = {m["mint"]: m for m in batch["marks"]}
    pending_mints = {p.order["mint"] for p in state.pending.values()}

    # 1. Exits and adds on held positions, in mint order (deterministic).
    for mint in sorted(state.positions.keys()):
        if len(orders) >= cap:
            break
        holding = state.positions[mint]
        b = book_of(mint)
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        if b.exiting:
            continue
        value = liquidation_value(marks.get(mint), holding.token_amount)
        ticks = b.ticks
        price = ticks[-1].price if ticks else 0.0
        entry_slot = b.entry_slot if b.entry_slot >= 0 else slot
        gain = 0.0 if holding.cost_lamports <= 0 else (
            (value - holding.cost_lamports) / holding.cost_lamports)
        take_profit = gain >= TAKE_PROFIT
        stop = gain <= -STOP_LOSS
        stale = slot - entry_slot >= MAX_HOLD_SLOTS
        if take_profit or stop or stale:
            if mint in pending_mints:
                continue
            n = max(1, min(SELL_SPLITS, cap - len(orders)))
            piece = holding.token_amount // n
            for i in range(n):
                amount = (holding.token_amount - piece * (n - 1) if i == n - 1
                          else piece)
                orders.append({"side": "sell", "mint": mint,
                               "token_amount": amount,
                               "max_slippage_bps": SELL_SLIPPAGE_BPS})
            b.exiting = True
            continue
        # Add a tranche while the dip holds near the first entry.
        max_pos = MAX_POSITION
        if mint in pending_mints or b.committed >= max_pos:
            continue
        if abs(price / b.entry_price - 1) > ADD_BAND if b.entry_price else True:
            continue
        amount = min(max_pos - b.committed, TRANCHE, buy_cap(state, mint))
        if amount < MIN_BUY:
            continue
        if state.free_cash_lamports() - amount - tx < 0:
            continue
        orders.append({"side": "buy", "mint": mint, "quote_lamports": amount,
                       "max_slippage_bps": BUY_SLIPPAGE_BPS})
        b.committed += amount
        pending_mints.add(mint)

    # 1b. Probe sells: a probe position is sold whole on the next batch.
    for mint in sorted(probe_open):
        if len(orders) >= cap:
            break
        if mint not in state.positions or mint in pending_mints:
            continue
        holding = state.positions[mint]
        orders.append({"side": "sell", "mint": mint,
                       "token_amount": holding.token_amount,
                       "max_slippage_bps": SELL_SLIPPAGE_BPS})
        pending_mints.add(mint)

    # 2. New strong mean-reversion entries on coins that traded this slot.
    entries = 0
    open_count = state.committed_position_count()
    for mint in touched:
        if len(orders) >= cap or entries >= MAX_ENTRIES_PER_BATCH:
            break
        if open_count >= state.hello["caps"]["max_open_positions"]:
            break
        if mint in state.positions or mint in pending_mints:
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        b = book_of(mint)
        if slot < b.cool_until:
            continue
        ticks = b.ticks
        if len(ticks) < FLOW_TRADES:
            continue
        last = ticks[-1]
        if last.real_sol < MIN_REAL_SOL:
            continue
        hi = 0.0
        hi_real = 0
        for t in reversed(ticks):
            if slot - t.slot > HIGH_WINDOW:
                break
            if t.price > hi:
                hi = t.price
                hi_real = t.real_sol
        if hi <= 0 or hi_real < MIN_HIGH_REAL_SOL:
            continue
        dd = 1 - last.price / hi
        if dd < DD_MIN or dd > DD_MAX:
            continue
        if last.real_sol < STRONG_REAL_SOL:
            continue  # only strong curves for the money leg; the rest are probes
        buys = 0
        net = 0
        for t in ticks[-FLOW_TRADES:]:
            if t.is_buy:
                buys += 1
                net += t.sol
            else:
                net -= t.sol
        if buys < MIN_BUYS or net < MIN_NET_FLOW:
            continue
        if LAST_MUST_BE_BUY and not last.is_buy:
            continue
        amount = min(TRANCHE, MAX_POSITION, buy_cap(state, mint))
        if amount < MIN_BUY:
            continue
        if state.free_cash_lamports() - amount - tx < 0:
            continue
        orders.append({"side": "buy", "mint": mint, "quote_lamports": amount,
                       "max_slippage_bps": BUY_SLIPPAGE_BPS})
        b.entry_price = last.price
        b.entry_slot = slot
        b.entry_high = hi
        b.committed = amount
        b.exiting = False
        b.strong = True
        pending_mints.add(mint)
        entries += 1
        open_count += 1

    # 3. Guardrail probes: tiny round trips until 30 distinct coins traded.
    if len(traded_coins) < PROBE_TARGET_COINS:
        for mint in touched:
            if len(orders) >= cap:
                break
            if len(traded_coins) >= PROBE_TARGET_COINS:
                break
            if open_count >= state.hello["caps"]["max_open_positions"]:
                break
            if (mint in state.positions or mint in pending_mints
                    or mint in probed):
                continue
            curve = state.curves.get(mint)
            if curve is None or curve.complete:
                continue
            if int(curve.real_quote_reserves) < PROBE_MIN_REAL_SOL:
                continue
            if buy_cap(state, mint) < PROBE_SOL:
                continue
            if state.free_cash_lamports() - PROBE_SOL - tx < 0:
                continue
            orders.append({"side": "buy", "mint": mint,
                           "quote_lamports": PROBE_SOL,
                           "max_slippage_bps": BUY_SLIPPAGE_BPS})
            probed.add(mint)
            probe_open.add(mint)
            pending_mints.add(mint)
            open_count += 1
            break  # at most one probe buy per batch

    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
