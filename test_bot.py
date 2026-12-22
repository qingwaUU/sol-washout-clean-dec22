"""Synthetic deterministic test for the Clean Washout bot.

Stubs makefun_bars before importing main (so it runs without the vendor
shim), feeds a flat warmup, then a broad capitulation washout that
stabilizes, asserts well-formed dip buys, then a +7% bounce that should
trigger the take-profit exit. Prints PASS.
"""

import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# Stub the vendor shim before importing main.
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
    """Minimal bars-replay/v1 state: $10,000 cash, fills at current price."""

    def __init__(self):
        self.cash = 10_000 * MICRO
        self.positions = {}
        self.prices = {sym: 100.0 for sym in SYMBOLS}
        self.warming_up = True
        self.seq = 0

    @property
    def equity(self):
        return self.cash + sum(self.value(s, h.qty) for s, h in self.positions.items())

    def value(self, sym, qty):
        return int(qty * self.prices[sym])

    def weight_room(self, sym):
        held = self.value(sym, self.positions[sym].qty) if sym in self.positions else 0
        return int(0.25 * self.equity) - held

    def impact_bps(self, sym, amount):
        return 10

    def apply(self, orders):
        for order in orders:
            sym = order["symbol"]
            if order["side"] == "buy":
                notional = order["notional_quote_units"]
                qty = int(notional / self.prices[sym])
                self.cash -= notional
                self.positions[sym] = Holding(qty, notional)
            else:
                holding = self.positions.pop(sym)
                self.cash += self.value(sym, holding.qty)


def feed(state, price, warming_up):
    """One hourly bar for every symbol at the same price level."""
    state.warming_up = warming_up
    state.seq += 1
    for sym in SYMBOLS:
        state.prices[sym] = price
    batch = {
        "bars": [
            {
                "symbol": sym,
                "t": state.seq,
                "o": str(int(price * 100)),
                "h": str(int(price * 100)),
                "l": str(int(price * 100)),
                "c": str(int(price * 100)),
                "v": "0",
            }
            for sym in SYMBOLS
        ]
    }
    orders = main.on_batch(state, batch)
    check_well_formed(orders)
    state.apply(orders)
    return orders


def check_well_formed(orders):
    assert isinstance(orders, list), orders
    assert len(orders) <= 16, orders
    for order in orders:
        assert order["symbol"] in SYMBOLS, order
        assert isinstance(order["max_slippage_bps"], int), order
        if order["side"] == "buy":
            assert isinstance(order["notional_quote_units"], int), order
            assert order["notional_quote_units"] >= 1 * MICRO, order
        elif order["side"] == "sell":
            assert isinstance(order["qty"], int) and order["qty"] > 0, order
        else:
            raise AssertionError(order)


def run_test():
    state = FakeState()

    # Warmup: 25 flat bars, history recorded, no orders ever.
    for _ in range(25):
        orders = feed(state, 100.0, warming_up=True)
        assert orders == [], orders

    # Broad washout: sharp drop, decelerating, then a stabilization bounce.
    # No buys while still falling / pinned to the 6-bar low.
    for price in (96.0, 93.0, 92.0, 92.0, 92.1):
        orders = feed(state, price, warming_up=False)
        assert orders == [], (price, orders)

    # Stabilized at 92.3: ret24 ~ -7.7%, ret6 ~ -7.7%, last hour up,
    # close above the 6-bar low, breadth 100% down -> dip buys fire.
    orders = feed(state, 92.3, warming_up=False)
    buys = [o for o in orders if o["side"] == "buy"]
    assert len(buys) == 2, orders  # max 2 buys/bar, deepest first (ties: sorted)
    assert [o["symbol"] for o in buys] == ["FARTCOIN", "JITOSOL"], buys
    for order in buys:
        # 15% of $10k = $1,500, within the 20% per-symbol cap.
        assert 150 * MICRO <= order["notional_quote_units"] <= 2_000 * MICRO, order
    assert len(state.positions) == 2, state.positions

    # No averaging down / no extra buys while holding at the same level.
    orders = feed(state, 92.3, warming_up=False)
    assert all(o["symbol"] not in ("FARTCOIN", "JITOSOL") for o in orders), orders

    # +7% bounce from entry -> take-profit exits for both positions.
    orders = feed(state, 92.3 * 1.07, warming_up=False)
    sells = [o for o in orders if o["side"] == "sell"]
    assert sorted(o["symbol"] for o in sells) == ["FARTCOIN", "JITOSOL"], orders
    assert state.positions == {}, state.positions
    assert state.cash > 10_000 * MICRO, state.cash  # banked a profit

    print("PASS: washout dip buys, no averaging down, take-profit exits all OK")
    print("final cash (micro-USDC):", state.cash)


if __name__ == "__main__":
    run_test()
