"""Clean Washout — Capitulation Dips, Patient Exits.

Mean-reversion washout bot for the bars-replay/v1 hourly Solana universe
(FARTCOIN, JITOSOL, POPCAT, RAY, SOL, WETH, WIF).

Idea: do nothing most of the time. Only buy when a symbol has capitulated
hard over both 6h and 24h, the drop is broad across the universe (a real
washout, not one coin dying alone), the last hour is no longer in free-fall,
and price has stabilized off its 6-bar low. Then exit patiently: take profit
at +6%, stop at -6.5%, trail once up 3.5%, time-stop after 30 bars, and
flatten everything with a 12-bar cooldown if equity draws down 15% from its
peak. A small trend-rider sleeve and a tiny activity floor keep the bot from
sitting completely idle in a 72-bar window, but the washout dip is the trade.

Deterministic: no clock, no env, no randomness, sorted iteration everywhere.
Never raises: on_batch is wrapped and returns [] on any error.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars  # noqa: E402  (vendor shim added by the coordinator)

SYMBOLS = ("FARTCOIN", "JITOSOL", "POPCAT", "RAY", "SOL", "WETH", "WIF")

MICRO = 1_000_000  # micro-USDC per dollar
MIN_BUY = 150 * MICRO
ACTIVITY_BUY = 200 * MICRO
HISTORY_CAP = 240

# --- module state (deterministic, reset only by process restart) ---
HISTORY = {sym: [] for sym in SYMBOLS}   # sym -> [close, ...] ratio floats
BARS_SEEN = 0
ENTRY_SEQ = {}        # sym -> seq when the position was first seen
PEAK_CLOSE = {}       # sym -> highest close since entry
PEAK_PNL = {}         # sym -> highest pnl fraction observed since entry
INTENDED = {}         # sym -> seq a buy was ordered (not yet held)
EXIT_INTENDED = {}    # sym -> seq a sell was ordered (still held)
ORDERS_PLACED = 0
LAST_ORDER_SEQ = -10 ** 9
PEAK_EQUITY = 0
COOLDOWN_UNTIL = -10 ** 9


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------

def _ret(hist, bars):
    """Return over `bars` bars, or None if history is too short."""
    if len(hist) <= bars:
        return None
    base = hist[-1 - bars]
    if base <= 0:
        return None
    return hist[-1] / base - 1.0


def _sigma(hist, window=24):
    """Stdev of the last `window` 1-bar simple returns, or None."""
    if len(hist) < 7:
        return None
    rets = []
    for i in range(max(1, len(hist) - window), len(hist)):
        if hist[i - 1] > 0:
            rets.append(hist[i] / hist[i - 1] - 1.0)
    if len(rets) < 6:
        return None
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / len(rets)
    return math.sqrt(var)


def _ema(hist, span):
    if not hist:
        return None
    alpha = 2.0 / (span + 1.0)
    value = hist[0]
    for price in hist[1:]:
        value = alpha * price + (1.0 - alpha) * value
    return value


def _position_value(state, sym):
    holding = state.positions.get(sym)
    if holding is None or holding.qty <= 0:
        return 0
    try:
        return int(state.value(sym, holding.qty))
    except Exception:
        return 0


def _exposure(state):
    return sum(_position_value(state, sym) for sym in sorted(state.positions))


def _cap_buy(state, sym, desired, planned_total, exposure, min_amount=MIN_BUY):
    """Cap a desired buy by per-symbol, exposure, weight-room, cash and
    impact limits. Returns the allowed notional in micro-USDC, or 0."""
    equity = int(state.equity)
    if equity <= 0 or desired <= 0:
        return 0
    amount = int(desired)
    # Per-symbol cap: 20% of equity including anything already held.
    amount = min(amount, int(0.20 * equity) - _position_value(state, sym))
    # Total exposure cap: 65% of equity including buys planned this bar.
    amount = min(amount, int(0.65 * equity) - exposure - planned_total)
    # Venue weight cap (25%/symbol) via the state's own room calculation.
    try:
        room = state.weight_room(sym)
    except Exception:
        room = None
    if room is not None:
        amount = min(amount, int(room))
    # Keep a cash buffer: spend at most 98% of cash across this bar's buys.
    amount = min(amount, int(0.98 * int(state.cash)) - planned_total)
    if amount < min_amount:
        return 0
    # Keep estimated market impact at or below 90 bps. Rather than refusing
    # the trade outright, halve the size until the impact fits (a smaller
    # fill in a washout beats no fill); give up only below the minimum.
    while True:
        try:
            impact = state.impact_bps(sym, amount)
        except Exception:
            impact = None
        if impact is None or int(impact) <= 90:
            return amount
        if amount // 2 < min_amount:
            return 0
        amount //= 2


def _record_orders(orders, seq):
    global ORDERS_PLACED, LAST_ORDER_SEQ
    if orders:
        ORDERS_PLACED += len(orders)
        LAST_ORDER_SEQ = seq
    return orders[:16]


# --------------------------------------------------------------------------
# main entry point
# --------------------------------------------------------------------------

def _on_batch(state, batch):
    global BARS_SEEN, PEAK_EQUITY, COOLDOWN_UNTIL

    seq = int(getattr(state, "seq", BARS_SEEN))

    # --- record closes (latest bar per symbol wins) ---
    closes = {}
    for bar in batch.get("bars", []) or []:
        sym = bar.get("symbol")
        if sym not in HISTORY:
            continue
        try:
            close = float(bar.get("c"))
        except (TypeError, ValueError):
            continue
        if close > 0 and math.isfinite(close):
            closes[sym] = close
    for sym in sorted(closes):
        hist = HISTORY[sym]
        hist.append(closes[sym])
        if len(hist) > HISTORY_CAP:
            del hist[: len(hist) - HISTORY_CAP]
    BARS_SEEN += 1

    if getattr(state, "warming_up", False):
        return []

    equity = int(state.equity)
    if equity > PEAK_EQUITY:
        PEAK_EQUITY = equity

    held = sorted(
        sym for sym, h in state.positions.items() if h is not None and h.qty > 0
    )

    # --- reconcile bookkeeping with what is actually held ---
    for sym in held:
        if sym not in ENTRY_SEQ:
            ENTRY_SEQ[sym] = INTENDED.get(sym, seq)
            PEAK_CLOSE[sym] = closes.get(sym, HISTORY[sym][-1] if HISTORY[sym] else 0.0)
            PEAK_PNL[sym] = 0.0
        INTENDED.pop(sym, None)
    for sym in list(ENTRY_SEQ):
        if sym not in held:
            ENTRY_SEQ.pop(sym, None)
            PEAK_CLOSE.pop(sym, None)
            PEAK_PNL.pop(sym, None)
            EXIT_INTENDED.pop(sym, None)
    for sym in list(INTENDED):
        if seq - INTENDED[sym] > 4:  # buy never filled; allow a fresh try
            INTENDED.pop(sym, None)
    for sym in list(EXIT_INTENDED):
        if sym not in held or seq - EXIT_INTENDED[sym] > 3:
            EXIT_INTENDED.pop(sym, None)

    # --- equity drawdown guard: flatten + 12-bar cooldown ---
    if PEAK_EQUITY > 0 and equity <= 0.85 * PEAK_EQUITY:
        orders = []
        for sym in held:
            if sym in EXIT_INTENDED:
                continue
            orders.append({
                "side": "sell",
                "symbol": sym,
                "qty": int(state.positions[sym].qty),
                "max_slippage_bps": 150,
            })
            EXIT_INTENDED[sym] = seq
        COOLDOWN_UNTIL = seq + 12
        PEAK_EQUITY = equity  # reset so the guard does not re-fire forever
        return _record_orders(orders, seq)

    # --- exits first ---
    orders = []
    for sym in held:
        holding = state.positions[sym]
        close = closes.get(sym)
        if close is not None and close > PEAK_CLOSE.get(sym, 0.0):
            PEAK_CLOSE[sym] = close
        value = _position_value(state, sym)
        pnl = (value / holding.cost - 1.0) if holding.cost > 0 else 0.0
        if pnl > PEAK_PNL.get(sym, 0.0):
            PEAK_PNL[sym] = pnl
        if sym in EXIT_INTENDED:
            continue
        peak_close = PEAK_CLOSE.get(sym, 0.0)
        trailing = (
            PEAK_PNL.get(sym, 0.0) >= 0.035
            and close is not None
            and peak_close > 0
            and close <= 0.975 * peak_close
        )
        time_stop = seq - ENTRY_SEQ.get(sym, seq) >= 30
        if pnl >= 0.06 or pnl <= -0.065 or trailing or time_stop:
            orders.append({
                "side": "sell",
                "symbol": sym,
                "qty": int(holding.qty),
                "max_slippage_bps": 150,
            })
            EXIT_INTENDED[sym] = seq
    if orders:
        # Let exits settle before adding new risk on the same bar.
        return _record_orders(orders, seq)

    if seq < COOLDOWN_UNTIL or equity <= 0:
        return []

    exposure = _exposure(state)
    held_count = len(held) + len([s for s in INTENDED if s not in held])
    buys = []
    planned_total = 0

    def try_buy(sym, desired, min_amount=MIN_BUY):
        nonlocal planned_total
        amount = _cap_buy(state, sym, desired, planned_total, exposure, min_amount)
        if amount <= 0:
            return False
        buys.append({
            "side": "buy",
            "symbol": sym,
            "notional_quote_units": int(amount),
            "max_slippage_bps": 150,
        })
        INTENDED[sym] = seq
        planned_total += amount
        return True

    # --- breadth guard: a washout should be broad, not one coin dying ---
    ret24_map = {}
    for sym in SYMBOLS:
        r = _ret(HISTORY[sym], 24)
        if r is not None:
            ret24_map[sym] = r
    breadth_ok = True
    if len(ret24_map) >= 5:
        down = sum(1 for r in ret24_map.values() if r < 0)
        breadth_ok = down / len(ret24_map) >= 0.40

    # --- capitulation dip entries (the main trade) ---
    if breadth_ok and held_count < 4:
        candidates = []
        for sym in SYMBOLS:
            if sym in held or sym in INTENDED:
                continue
            hist = HISTORY[sym]
            ret6 = _ret(hist, 6)
            ret24 = ret24_map.get(sym)
            ret1 = _ret(hist, 1)
            sigma = _sigma(hist)
            if ret6 is None or ret24 is None or ret1 is None or sigma is None:
                continue
            close = hist[-1]
            six_low = min(hist[-6:])
            if ret6 > -max(0.03, 1.8 * sigma * math.sqrt(6)):
                continue
            if ret24 > -0.04:
                continue
            if ret1 <= -0.04:  # still free-falling; wait
                continue
            if close < six_low * 1.002:  # not yet stabilized off the low
                continue
            candidates.append((ret24, sym, sigma))
        candidates.sort()  # deepest 24h washout first, symbol breaks ties
        for ret24, sym, sigma in candidates:
            if len(buys) >= 2 or held_count + len(buys) >= 4:
                break
            fraction = 0.15 + (0.03 if ret24 <= -0.12 else 0.0)
            if sigma > 0.025:
                fraction *= max(0.5, min(1.0, 0.025 / sigma))
            try_buy(sym, int(fraction * equity))

    # --- secondary sleeve: small trend rider, only when no dip fired ---
    if not buys and BARS_SEEN > 20 and held_count < 4:
        riders = []
        for sym in SYMBOLS:
            if sym in held or sym in INTENDED:
                continue
            hist = HISTORY[sym]
            ret24 = ret24_map.get(sym)
            sigma = _sigma(hist)
            if ret24 is None or sigma is None or sigma > 0.03:
                continue
            if not (0.02 <= ret24 <= 0.14):
                continue
            ema6 = _ema(hist, 6)
            ema24 = _ema(hist, 24)
            if ema6 is None or ema24 is None:
                continue
            if hist[-1] > ema24 and ema6 > ema24:
                riders.append((-ret24, sym))
        riders.sort()
        for _neg_ret24, sym in riders:
            if len(buys) >= 2 or held_count + len(buys) >= 4:
                break
            try_buy(sym, int(0.07 * equity))

    # --- activity floor: never sit completely idle for the whole window ---
    if (
        not buys
        and BARS_SEEN >= 16
        and ORDERS_PLACED < 10
        and equity > 0
        and exposure < 0.30 * equity
        and seq - LAST_ORDER_SEQ >= 10
        and held_count < 4
        and ret24_map
    ):
        ranked = sorted(
            (r, sym) for sym, r in ret24_map.items()
            if sym not in held and sym not in INTENDED
        )
        if ranked:
            # Least-weak symbol, but among near-ties (within 0.5pp of the
            # best 24h return) prefer liquid majors over high-beta memes:
            # in a flat market every return ties at ~0 and plain sorting
            # would park the placeholder in WIF, the worst risk-adjusted
            # choice for a trade whose only job is staying active.
            preference = ("SOL", "WETH", "JITOSOL", "RAY", "WIF", "POPCAT", "FARTCOIN")
            best_ret24 = ranked[-1][0]
            pool = [
                sym for r, sym in ranked
                if r > -0.03 and r >= best_ret24 - 0.005
            ]
            if pool:
                sym = min(
                    pool,
                    key=lambda s: preference.index(s) if s in preference else len(preference),
                )
                try_buy(sym, ACTIVITY_BUY)

    return _record_orders(buys, seq)


def on_batch(state, batch):
    try:
        return _on_batch(state, batch)
    except Exception:
        return []


if __name__ == "__main__":
    makefun_bars.run(on_batch)
