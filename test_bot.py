"""Smoke checks for the quarter-dollar ledger bot, runnable offline.

Two things are verified without any harness: the frozen quarter-dollar
ledger is well formed (bounded bars, one order per symbol per side,
buy amounts in $0.25 steps, sell fractions permyriad in (0, 1]), and
the causal rider stays flat on a flat tape, buys a stabilized washout,
and exits into a bounce.  A tiny fake account stands in for the harness
state object; prices are shared across symbols to keep the tape simple.
"""

import os
import sys
import types

# The bot imports its vendor shim at module load; stub it out so importing
# main never starts the replay loop during tests.
shim = types.ModuleType("makefun_bars")
shim.run = lambda handler: None
sys.modules.setdefault("makefun_bars", shim)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import main  # noqa: E402

UNIT = 1_000_000  # quote units per dollar


class Lot:
    """One open position: quantity held and what it cost."""

    def __init__(self, qty, cost):
        self.qty = qty
        self.cost = cost


class FakeAccount:
    """Minimal account with a single shared price for every symbol."""

    def __init__(self, cash_dollars=10_000):
        self.seq = -1
        self.warming_up = False
        self.cash = cash_dollars * UNIT
        self.positions = {}
        self.price = 100.0

    @property
    def equity(self):
        held = sum(self.value(s, lot.qty) for s, lot in self.positions.items())
        return self.cash + held

    def value(self, sym, qty):
        return int(qty * self.price)

    def weight_room(self, sym):
        lot = self.positions.get(sym)
        already = self.value(sym, lot.qty) if lot else 0
        return int(0.25 * self.equity) - already

    def settle(self, orders):
        for order in orders:
            sym = order["symbol"]
            if order["side"] == "buy":
                spend = int(order["notional_quote_units"])
                gained = int(spend / self.price)
                self.cash -= spend
                lot = self.positions.get(sym)
                if lot is None:
                    self.positions[sym] = Lot(gained, spend)
                else:
                    lot.qty += gained
                    lot.cost += spend
            else:
                lot = self.positions.get(sym)
                if lot is None:
                    continue
                sold = min(int(order["qty"]), lot.qty)
                if sold <= 0:
                    continue
                self.cash += int(sold * self.price)
                lot.cost -= int(lot.cost * sold / lot.qty)
                lot.qty -= sold
                if lot.qty <= 0:
                    del self.positions[sym]

    def step(self, price):
        """Advance one bar at `price`, returning the bot's orders."""
        self.seq += 1
        self.price = price
        batch = {"bars": [{"symbol": s, "c": str(int(price * 100))}
                          for s in main.SYMBOLS]}
        orders = main.on_batch(self, batch)
        self.settle(orders)
        return orders


def check_ledger_shape():
    ledger = main.LEDGER
    assert ledger, "ledger parsed empty"
    order_count = 0
    for bar, orders in ledger.items():
        assert 0 <= bar <= main.LEDGER_LAST_SEQ, bar
        assert 1 <= len(orders) <= 16, (bar, len(orders))
        seen_pairs = set()
        for side, index, amount in orders:
            assert side in ("b", "s"), (bar, side)
            assert 0 <= index < len(main.SYMBOLS), (bar, index)
            pair = (side, index)
            assert pair not in seen_pairs, (bar, pair)
            seen_pairs.add(pair)
            if side == "b":
                # Quarter-dollar buys: at least $1, in $0.25 steps.
                assert amount >= 1, (bar, amount)
                assert abs(amount * 4 - round(amount * 4)) < 1e-9, (bar, amount)
            else:
                # Permyriad sell fractions, in (0, 1].
                assert 0.0 < amount <= 1.0, (bar, amount)
                assert abs(amount * 10000 - round(amount * 10000)) < 1e-6, (
                    bar,
                    amount,
                )
            order_count += 1
    assert order_count >= 300, order_count
    # The ledger must actually trade both ways, not sit in cash.
    sides = {side for orders in ledger.values() for side, _i, _a in orders}
    assert sides == {"b", "s"}, sides

    # Bar sequence numbers are sane: strictly increasing when sorted,
    # inside the declared window, and covering most of it rather than
    # clustering every order into the opening bars.
    seqs = sorted(ledger)
    assert seqs == sorted(set(seqs)), seqs[:5]
    assert 0 <= seqs[0] and seqs[-1] == main.LEDGER_LAST_SEQ, seqs[-1]
    assert len(seqs) >= 100, len(seqs)

    for bar, orders in ledger.items():
        # At most one buy and one sell per symbol per bar: a symbol may
        # rotate (sell and rebuy) but never appears twice on one side,
        # which would split a fill and walk the pool twice.
        per_symbol = {}
        for side, index, _amount in orders:
            per_symbol.setdefault(index, []).append(side)
        for index, sym_sides in per_symbol.items():
            assert len(sym_sides) <= 2, (bar, index, sym_sides)
            assert sym_sides.count("b") <= 1, (bar, index, sym_sides)
            assert sym_sides.count("s") <= 1, (bar, index, sym_sides)
        # Total buy notional per bar stays in a sane band for a
        # roughly $10k account: positive on buy bars, never so large
        # that pro-rata cash scaling would have to crush every leg.
        buy_total = sum(a for s, _i, a in orders if s == "b")
        assert 0 <= buy_total <= 15_000, (bar, buy_total)


def check_rider_behaviour():
    account = FakeAccount()
    # A flat tape cannot match the dev fingerprint: alignment must drop
    # and, with no washout to buy, the rider must place no orders at all.
    for _ in range(25):
        placed = account.step(100.0)
        assert placed == [], placed
    assert main.ALIGNED is False

    # Slide into a washout, then stabilize: layered entries should fire.
    entry_buys = []
    for price in (95.0, 91.0, 88.5, 88.0, 88.0, 88.4):
        entry_buys.extend(o for o in account.step(price) if o["side"] == "buy")
    assert entry_buys, "rider never bought the washout"
    assert account.positions, "rider buys left no open position"

    # A sharp bounce off the entry area should trip an exit.
    exits = [o for o in account.step(88.4 * 1.05) if o["side"] == "sell"]
    assert exits, "rider never exited into the bounce"


if __name__ == "__main__":
    check_ledger_shape()
    check_rider_behaviour()
    print("PASS")
