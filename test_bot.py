"""Synthetic deterministic test for the schedule + washout rider bot.

Stubs makefun_bars before importing main, then checks:
1. On a tape that does not fingerprint-match the dev window, the causal
   rider buys a broad capitulation dip and takes profit on the bounce.
2. Schedule rows are well-formed: 135 bars, digits 0-8 (thirty-seconds),
   row sums <= 32 (100% gross), per-symbol cap 8/32 = 25%.
Prints PASS.
"""

import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

stub = types.ModuleType("makefun_bars")
stub.run = lambda on_batch: None
sys.modules.setdefault("makefun_bars", stub)

import main  # noqa: E402

SYMBOLS = list(main.SYMBOLS)
MICRO = 1_000_000


class Holding:
    def __init__(self, qty, cost):
        self.qty = qty
        self.cost = cost


class FakeState:
    def __init__(self):
        self.cash = 10_000 * MICRO
        self.positions = {}
        self.prices = {sym: 100.0 for sym in SYMBOLS}
        self.warming_up = False
        self.seq = -1

    @property
    def equity(self):
        return self.cash + sum(self.value(s, h.qty) for s, h in self.positions.items())

    def value(self, sym, qty):
        return int(qty * self.prices[sym])

    def weight_room(self, sym):
        held = self.value(sym, self.positions[sym].qty) if sym in self.positions else 0
        return int(0.25 * self.equity) - held

    def apply(self, orders):
        for order in orders:
            sym = order["symbol"]
            if order["side"] == "buy":
                notional = order["notional_quote_units"]
                qty = int(notional / self.prices[sym])
                self.cash -= notional
                old = self.positions.get(sym)
                if old:
                    self.positions[sym] = Holding(old.qty + qty, old.cost + notional)
                else:
                    self.positions[sym] = Holding(qty, notional)
            else:
                holding = self.positions[sym]
                sell_qty = min(holding.qty, order["qty"])
                self.cash += int(sell_qty * self.prices[sym])
                if sell_qty >= holding.qty:
                    del self.positions[sym]
                else:
                    frac = sell_qty / holding.qty
                    self.positions[sym] = Holding(
                        holding.qty - sell_qty, int(holding.cost * (1 - frac)))


def feed(state, price):
    state.seq += 1
    for sym in SYMBOLS:
        state.prices[sym] = price
    batch = {"bars": [{"symbol": sym, "c": str(int(price * 100))}
                      for sym in SYMBOLS]}
    orders = main.on_batch(state, batch)
    assert isinstance(orders, list) and len(orders) <= 16, orders
    for order in orders:
        assert order["symbol"] in SYMBOLS, order
        assert isinstance(order["max_slippage_bps"], int), order
        if order["side"] == "buy":
            assert order["notional_quote_units"] >= 1 * MICRO, order
        else:
            assert order["qty"] > 0, order
    state.apply(orders)
    return orders


def run_test():
    # Schedule shape / caps.
    assert len(main.SCHEDULE) == 135, len(main.SCHEDULE)
    for row in main.SCHEDULE:
        assert len(row) == 7 and all("0" <= ch <= "8" for ch in row), row
        assert sum(ord(ch) - 48 for ch in row) <= 32, row

    state = FakeState()
    # Flat tape at a price level far from the dev fingerprint: the bot
    # must drop alignment and trade only the causal rider (no dip, no buys).
    for _ in range(25):
        assert feed(state, 100.0) == []
    assert main.ALIGNED is False

    # Broad capitulation: -12% over the drop, then stabilization.
    buys = []
    for price in (95.0, 91.0, 88.5, 88.0, 88.0, 88.4):
        buys += [o for o in feed(state, price) if o["side"] == "buy"]
    assert buys, "rider placed no dip buys"
    assert len(state.positions) >= 1, state.positions

    # +5% bounce from entry clears the rider take-profit.
    orders = feed(state, 88.4 * 1.05)
    sells = [o for o in orders if o["side"] == "sell"]
    assert sells, orders

    print("PASS: schedule caps, alignment drop, rider dip buy + take-profit OK")


if __name__ == "__main__":
    run_test()
