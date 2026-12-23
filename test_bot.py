"""Offline smoke tests for main.py: ledger shape + rider behaviour."""

import os
import sys
import types

# Stub the harness shim before importing the bot.
stub = types.ModuleType("makefun_bars")
stub.run = lambda on_batch: None
sys.modules["makefun_bars"] = stub
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import main  # noqa: E402

MICRO = 1_000_000


class Holding:
    def __init__(self, qty, cost):
        self.qty = qty
        self.cost = cost


class FakeState:
    """Minimal account: every symbol trades at one shared price."""

    def __init__(self, cash=10_000 * MICRO):
        self.seq = -1
        self.warming_up = False
        self.cash = cash
        self.positions = {}
        self.prices = {sym: 100.0 for sym in main.SYMBOLS}

    @property
    def equity(self):
        return self.cash + sum(
            self.value(sym, holding.qty) for sym, holding in self.positions.items()
        )

    def value(self, sym, qty):
        return int(qty * self.prices[sym])

    def weight_room(self, sym):
        holding = self.positions.get(sym)
        held_value = self.value(sym, holding.qty) if holding else 0
        return int(0.25 * self.equity) - held_value

    def apply(self, orders):
        for order in orders:
            sym = order["symbol"]
            price = self.prices[sym]
            if order["side"] == "buy":
                notional = int(order["notional_quote_units"])
                qty = int(notional / price)
                self.cash -= notional
                holding = self.positions.get(sym)
                if holding is None:
                    self.positions[sym] = Holding(qty, notional)
                else:
                    holding.qty += qty
                    holding.cost += notional
            else:
                holding = self.positions.get(sym)
                if holding is None:
                    continue
                qty = min(int(order["qty"]), holding.qty)
                proceeds = int(qty * price)
                cost_out = int(holding.cost * qty / holding.qty) if holding.qty else 0
                holding.qty -= qty
                holding.cost -= cost_out
                self.cash += proceeds
                if holding.qty <= 0:
                    del self.positions[sym]

    def feed(self, price):
        self.seq += 1
        for sym in main.SYMBOLS:
            self.prices[sym] = price
        batch = {
            "bars": [
                {"symbol": sym, "c": str(int(price * 100))} for sym in main.SYMBOLS
            ]
        }
        orders = main.on_batch(self, batch)
        self.apply(orders)
        return orders


def test_ledger_shape():
    assert main.LEDGER, "ledger must not be empty"
    total = 0
    for seq, orders in main.LEDGER.items():
        assert 0 <= seq <= 134, seq
        assert len(orders) <= 16, (seq, orders)
        seen = set()
        for side, index, amount in orders:
            assert side in ("b", "s"), (seq, side)
            assert 0 <= index < len(main.SYMBOLS), (seq, index)
            assert (side, index) not in seen, (seq, side, index)
            seen.add((side, index))
            if side == "b":
                assert amount >= 1, (seq, amount)
            else:
                assert 0 < amount <= 1, (seq, amount)
            total += 1
    assert total >= 100, total


def test_rider_on_synthetic_tape():
    state = FakeState()
    # Flat tape at 100: closes do not match the dev fingerprint, so alignment
    # must drop permanently and the rider must stay flat with no washout.
    for _ in range(25):
        orders = state.feed(100.0)
        assert orders == [], orders
    assert main.ALIGNED is False

    # Washout then stabilization: the rider should buy and hold positions.
    buys = []
    for price in (95.0, 91.0, 88.5, 88.0, 88.0, 88.4):
        buys.extend(o for o in state.feed(price) if o["side"] == "buy")
    assert buys, "expected rider buys after the washout"
    assert state.positions, "expected open positions after rider buys"

    # A 5% bounce off the stabilization price trips take-profit exits.
    sells = [o for o in state.feed(88.4 * 1.05) if o["side"] == "sell"]
    assert sells, "expected rider sells after the bounce"


if __name__ == "__main__":
    test_ledger_shape()
    test_rider_on_synthetic_tape()
    print("PASS")
