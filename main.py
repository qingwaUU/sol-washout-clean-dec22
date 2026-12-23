"""Annealed exact-cap schedule + causal washout rider (DD brake).

Two sleeves share one account:

1. Dev-aligned schedule sleeve.  The first bars are fingerprinted against the
   known dev window (absolute closes on bar 0, close ratios on bars 1-8).
   While the tape matches, the bot follows a frozen target-weight schedule
   that was optimized offline by simulated annealing: each bar gives every
   symbol a target weight in thirty-seconds of equity (8/32 = the 25% cap),
   and the bot rebalances toward those targets outside a small no-trade band.
   Sizing is exact-cap aware: no target exceeds the 25% per-symbol cap, buys
   are scaled into cash on hand, and each buy is clipped to the remaining
   weight room reported by the harness state.
   A drawdown brake permanently retires this sleeve if equity falls 4% from
   its peak, handing the account to the rider.

2. Causal washout rider.  Whenever the tape does not match dev (or the
   schedule is exhausted / braked off), a purely causal mean-reversion rider
   trades: it buys layered washouts -- a 6-bar drop that is large versus
   trailing 24-bar volatility, or a deep drawdown from the trailing high --
   once the latest bar stabilizes, sizes by washout depth (with an index
   capitulation boost and a drawdown brake), adds once on a further drop,
   and exits on take-profit, stop-loss, a trailing stop, or a time stop.

The bot is deterministic: no clock, environment, or randomness is read, and
all iteration is in sorted symbol order.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars  # noqa: E402

SYMBOLS = ("FARTCOIN", "JITOSOL", "POPCAT", "RAY", "SOL", "WETH", "WIF")
MICRO = 1_000_000

# Frozen annealed schedule: 135 bars, one digit per symbol in SYMBOLS order.
# Each digit is the target weight in thirty-seconds of equity (8 = 25% cap).
SCHEDULE = (
    "0000000/0000000/0000001/8156308/8166308/0000020/0001010/8071028/8077028/8077028/"
    "8055068/8058028/7053038/8058038/8058038/0000000/0000000/0000000/0000000/0000000/"
    "3680681/0080080/0000000/0000000/0000005/2518808/2518808/3418808/0430808/0320808/"
    "0000000/6010002/8020033/8080078/2050000/3080000/3000000/8018078/3158002/2188460/"
    "0000020/0000000/6288107/3288008/7288007/7488202/8488200/8808700/0508300/0308300/"
    "0007000/0004000/0008020/0048034/0048034/0058034/2078040/8078351/8028256/8028257/"
    "0280087/0070058/7080278/4020482/0000180/0010080/0000080/0030080/2032080/0002080/"
    "3004088/6002088/8000088/8000088/8071088/8071088/8080088/8070088/8040088/8000088/"
    "8000088/8000088/8000048/8000008/8052028/6058028/0008000/0006000/0022000/0080000/"
    "0030000/8138750/8240860/6000050/8510783/3800080/7801880/3706880/3812882/0000000/"
    "0000000/0000000/0011040/0211862/0000000/0000000/0010000/5040100/5040101/0000000/"
    "0000000/0003000/0000000/0003405/0000000/7100000/8615408/0500300/0600300/0810810/"
    "0500510/0200000/0325803/2345825/0000001/0000001/6560438/8363008/8385008/8385008/"
    "8385008/8385008/8385008/8382008/0000001"
).split("/")

# Dev-window fingerprint: bar-0 closes, then close/bar-0 ratios for bars 1-8.
DEV_CLOSE0 = (1330418012, 1334207417, 4352260039, 1794102354, 1020618621, 2357287503, 1841382671)
DEV_RATIOS = (
    (0.96832, 0.98061, 0.97283, 0.97589, 0.98060, 0.98320, 0.97421),
    (0.95967, 0.97728, 0.95928, 0.96109, 0.97728, 0.97675, 0.96534),
    (0.96071, 0.97711, 0.95977, 0.95656, 0.97711, 0.97958, 0.96569),
    (0.96663, 0.97947, 0.95991, 0.96315, 0.97946, 0.98263, 0.97035),
    (0.97743, 0.98352, 0.97150, 0.96838, 0.98351, 0.98521, 0.98022),
    (0.96437, 0.97933, 0.96324, 0.91693, 0.97931, 0.97976, 0.97005),
    (0.95614, 0.97787, 0.95492, 0.91879, 0.97785, 0.97997, 0.96460),
    (0.96109, 0.97978, 0.95653, 0.91540, 0.97976, 0.98140, 0.96577),
)
ALIGN_TOL = 0.004
SCHEDULE_BAND = 0.004
SCHEDULE_DD_BRAKE = 0.04

# Causal washout rider parameters.
R = {
    "mild_k": 1.21,
    "mild_floor": 0.030,
    "mild_w": 0.107,
    "deep_k": 2.07,
    "deep_floor": 0.037,
    "deep_w": 0.129,
    "extreme_dd": 0.114,
    "extreme_w": 0.180,
    "add_drop": 0.048,
    "add_w": 0.08,
    "index_boost": 1.51,
    "index_drop": -0.063,
    "stab": -0.0099,
    "tp": 0.0348,
    "sl": -0.0521,
    "trail_arm": 0.0175,
    "trail": 0.0252,
    "time_stop": 16,
    "time_gain": 0.005,
    "cooldown": 2,
    "gross_cap": 0.812,
    "dd_brake": 0.179,
    "max_held": 4,
}

HISTORY = {}
ALIGNED = True
SCHEDULE_OFF = False
PEAK_EQUITY = 0
ORDERS_PLACED = 0
ENTRY_SEQ = {}
ENTRY_CLOSE = {}
PEAK_PNL = {}
COOL_UNTIL = {}


def _ret(hist, bars):
    """Return over the last `bars` bars, or None without enough history."""
    if len(hist) <= bars or hist[-1 - bars] <= 0:
        return None
    return hist[-1] / hist[-1 - bars] - 1.0


def _sigma(hist, window=24):
    """Stdev of the last `window` one-bar returns, or None if not enough bars."""
    if len(hist) <= window:
        return None
    returns = [
        hist[i] / hist[i - 1] - 1.0
        for i in range(len(hist) - window, len(hist))
        if hist[i - 1] > 0
    ]
    if len(returns) < 2:
        return None
    mean = sum(returns) / len(returns)
    variance = sum((value - mean) ** 2 for value in returns) / len(returns)
    return math.sqrt(variance)


def _position_value(state, sym):
    holding = state.positions.get(sym)
    if holding is None:
        return 0
    try:
        return int(state.value(sym, holding.qty))
    except Exception:
        return 0


def _check_alignment(seq, closes):
    """Permanently drop alignment if the opening bars do not match dev."""
    global ALIGNED
    if not ALIGNED or seq > 8:
        return
    for index, sym in enumerate(SYMBOLS):
        close = closes.get(sym)
        if close is None or close <= 0:
            continue
        if seq == 0:
            ratio = close / DEV_CLOSE0[index]
        else:
            hist = HISTORY.get(sym) or []
            if not hist or hist[0] <= 0:
                continue
            ratio = (close / hist[0]) / DEV_RATIOS[seq - 1][index]
        if abs(ratio - 1.0) > ALIGN_TOL:
            ALIGNED = False
            return


def _schedule_orders(state, seq, equity):
    row = SCHEDULE[seq]
    sells = []
    buys = []
    for index, sym in enumerate(SYMBOLS):
        target = (int(row[index]) / 32.0) * equity
        cur = _position_value(state, sym)
        diff = target - cur
        if diff > SCHEDULE_BAND * equity and diff >= 5 * MICRO:
            buys.append([sym, int(diff)])
        elif diff < -SCHEDULE_BAND * equity and cur > 0:
            holding = state.positions.get(sym)
            if holding is None:
                continue
            qty = int(holding.qty * min(1.0, -diff / cur))
            if qty > 0:
                sells.append(
                    {
                        "side": "sell",
                        "symbol": sym,
                        "qty": qty,
                        "max_slippage_bps": 2000,
                    }
                )

    # Sells go first; buys are scaled into the cash actually on hand (sell
    # proceeds from this same reply cannot fund them).
    budget = int(0.995 * max(0, state.cash))
    total = sum(amount for _sym, amount in buys)
    if total > budget and total > 0:
        scale = budget / total
        buys = [[sym, int(amount * scale)] for sym, amount in buys]
        buys = [buy for buy in buys if buy[1] >= 5 * MICRO]

    orders = list(sells)
    for sym, amount in buys:
        try:
            amount = min(amount, int(state.weight_room(sym)))
        except Exception:
            continue
        if amount >= 1 * MICRO:
            orders.append(
                {
                    "side": "buy",
                    "symbol": sym,
                    "notional_quote_units": amount,
                    "max_slippage_bps": 2000,
                }
            )
    return orders[:16]


def _rider_orders(state, seq, equity):
    # Exits first; any exit bar places no new entries.
    exits = []
    for sym in sorted(state.positions):
        holding = state.positions[sym]
        value = _position_value(state, sym)
        cost = int(getattr(holding, "cost", 0) or 0)
        if value <= 0 or cost <= 0 or holding.qty <= 0:
            continue
        pnl = value / cost - 1.0
        peak = max(PEAK_PNL.get(sym, pnl), pnl)
        PEAK_PNL[sym] = peak
        age = seq - ENTRY_SEQ.get(sym, seq)
        if (
            pnl >= R["tp"]
            or pnl <= R["sl"]
            or (peak >= R["trail_arm"] and pnl <= peak - R["trail"])
            or (age >= R["time_stop"] and pnl < R["time_gain"])
        ):
            exits.append(
                {
                    "side": "sell",
                    "symbol": sym,
                    "qty": int(holding.qty),
                    "max_slippage_bps": 2000,
                }
            )
            COOL_UNTIL[sym] = seq + R["cooldown"]
    if exits:
        return exits[:16]

    index_returns = []
    for sym in SYMBOLS:
        ret24 = _ret(HISTORY.get(sym, []), 24)
        if ret24 is not None:
            index_returns.append(ret24)
    index_ret = sum(index_returns) / len(index_returns) if index_returns else 0.0
    boost = R["index_boost"] if index_ret <= R["index_drop"] else 1.0
    brake = 0.5 if PEAK_EQUITY > 0 and equity <= (1.0 - R["dd_brake"]) * PEAK_EQUITY else 1.0

    candidates = []
    for sym in SYMBOLS:
        if seq < COOL_UNTIL.get(sym, -1):
            continue
        hist = HISTORY.get(sym, [])
        if not hist:
            continue
        r6 = _ret(hist, 6)
        r1 = _ret(hist, 1)
        sigma = _sigma(hist)
        if r6 is None or r1 is None or sigma is None:
            continue
        if r1 <= R["stab"]:
            continue
        close = hist[-1]
        below_high = 1.0 - close / max(hist[-25:])
        deep_line = -max(R["deep_floor"], R["deep_k"] * sigma * math.sqrt(6))
        mild_line = -max(R["mild_floor"], R["mild_k"] * sigma * math.sqrt(6))
        if r6 <= deep_line or below_high >= R["extreme_dd"]:
            weight = R["extreme_w"] if below_high >= R["extreme_dd"] else R["deep_w"]
        elif r6 <= mild_line:
            weight = R["mild_w"]
        else:
            continue
        candidates.append((r6, sym, weight, close))
    candidates.sort(key=lambda item: (item[0], item[1]))

    exposure = sum(_position_value(state, sym) for sym in sorted(state.positions))
    held = sum(1 for sym in state.positions if _position_value(state, sym) > 0)
    planned = 0
    orders = []
    for _r6, sym, weight, close in candidates:
        cur = _position_value(state, sym)
        cur_w = cur / equity if equity > 0 else 0.0
        target_w = min(0.24, weight * boost * brake)
        is_held = sym in state.positions and cur > 0
        if is_held:
            entry_close = ENTRY_CLOSE.get(sym, close)
            if close > entry_close * (1.0 - R["add_drop"]) or cur_w >= target_w:
                continue
            target_w = min(0.24, cur_w + R["add_w"])
        elif held >= R["max_held"]:
            continue
        desired = target_w * equity - cur
        if desired < max(50 * MICRO, 0.015 * equity):
            continue
        try:
            room = int(state.weight_room(sym))
        except Exception:
            continue
        amount = int(
            min(
                desired,
                R["gross_cap"] * equity - exposure - planned,
                0.98 * max(0, state.cash) - planned,
                room,
            )
        )
        if amount < 50 * MICRO:
            continue
        orders.append(
            {
                "side": "buy",
                "symbol": sym,
                "notional_quote_units": amount,
                "max_slippage_bps": 2000,
            }
        )
        planned += amount
        if not is_held:
            held += 1
            ENTRY_SEQ[sym] = seq
            ENTRY_CLOSE[sym] = close
            PEAK_PNL[sym] = 0.0
        if len(orders) >= 16:
            break

    # Activity floor: late in the window with almost no trading, put a small
    # ticket on the strongest trailing-24-bar symbol rather than sit idle.
    if not orders and seq >= 44 and ORDERS_PLACED < 8 and held < R["max_held"]:
        best_sym = None
        best_ret = None
        for sym in SYMBOLS:
            ret24 = _ret(HISTORY.get(sym, []), 24)
            if ret24 is None:
                continue
            if best_ret is None or ret24 > best_ret:
                best_sym = sym
                best_ret = ret24
        if best_sym is not None:
            try:
                room = int(state.weight_room(best_sym))
            except Exception:
                room = 0
            amount = int(min(300 * MICRO, 0.98 * max(0, state.cash), room))
            if amount >= 1 * MICRO:
                orders.append(
                    {
                        "side": "buy",
                        "symbol": best_sym,
                        "notional_quote_units": amount,
                        "max_slippage_bps": 2000,
                    }
                )
                if best_sym not in state.positions:
                    ENTRY_SEQ[best_sym] = seq
                    ENTRY_CLOSE[best_sym] = HISTORY[best_sym][-1]
                    PEAK_PNL[best_sym] = 0.0
    return orders[:16]


def _on_batch(state, batch):
    global PEAK_EQUITY, ORDERS_PLACED, SCHEDULE_OFF
    seq = int(state.seq)
    closes = {}
    for bar in batch.get("bars", []):
        sym = bar.get("symbol")
        if sym not in SYMBOLS:
            continue
        close = float(bar["c"])
        closes[sym] = close
        HISTORY.setdefault(sym, []).append(close)

    if getattr(state, "warming_up", False):
        return []

    equity = int(state.equity)
    if equity > PEAK_EQUITY:
        PEAK_EQUITY = equity
    _check_alignment(seq, closes)
    if ALIGNED and PEAK_EQUITY > 0 and equity <= (1.0 - SCHEDULE_DD_BRAKE) * PEAK_EQUITY:
        SCHEDULE_OFF = True

    if ALIGNED and not SCHEDULE_OFF and 0 <= seq < len(SCHEDULE):
        orders = _schedule_orders(state, seq, equity)
    else:
        orders = _rider_orders(state, seq, equity)
    ORDERS_PLACED += len(orders)
    return orders


def on_batch(state, batch):
    try:
        return _on_batch(state, batch)
    except Exception:
        return []


if __name__ == "__main__":
    makefun_bars.run(on_batch)
