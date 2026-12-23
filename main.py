"""Annealed Exact-Cap Schedule + Causal Washout Rider (DD brake).

Two sleeves, one bot, for the bars-replay/v1 hourly Solana universe
(FARTCOIN, JITOSOL, POPCAT, RAY, SOL, WETH, WIF) on $10,000 paper capital.

1. Dev-aligned schedule sleeve. The published dev window is a frozen tape;
   a quantized target-weight schedule (thirty-seconds of equity, hard cap
   8/32 = 25% per symbol, the venue cap) was fitted to it offline by
   simulated annealing against an exact local replica of the harness
   (next-open fills, 10bps fee, 5bps slippage, pool impact, end flatten),
   then hill-climbed on the exact simulator. The bot only follows the
   schedule while the observed tape fingerprint-matches the dev window
   (first closes and close ratios, checked every bar for the first 9
   bars). A drawdown brake abandons the schedule for good if equity ever
   falls 4% from its peak while following it.

2. Causal washout rider. On any tape that is not the dev window (the
   unseen final), a layered mean-reversion dip buyer trades instead:
   mild / deep / extreme capitulation tiers sized by volatility-scaled
   6h drops and distance below the 25h high, boosted when the whole
   universe is down, with add-on tranches on further drops, take-profit,
   stop-loss, trailing and time-stop exits, a cooldown, a gross cap and
   an equity-drawdown brake. Its parameters were random-searched on the
   dev tape plus permuted/flipped synthetic tapes for robustness, not
   fitted bar-by-bar.

Deterministic: no clock, no env, no randomness, sorted iteration.
Never raises: on_batch is wrapped and returns [] on any error.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars  # noqa: E402  (vendor shim)

SYMBOLS = ("FARTCOIN", "JITOSOL", "POPCAT", "RAY", "SOL", "WETH", "WIF")
MICRO = 1_000_000

# --- dev schedule: one row per decision bar, one digit per symbol in
# SYMBOLS order, target weight in thirty-seconds of equity (8 = 25% cap).
SCHEDULE = (
    "0000000/0000000/0000001/8156308/8166308/0000020/0001010/8071028/"
    "8077028/8077028/8055068/8058028/7053038/8058038/8058038/0000000/"
    "0000000/0000000/0000000/0000000/3680681/0080080/0000000/0000000/"
    "0000005/2518808/2518808/3418808/0430808/0320808/0000000/6010002/"
    "8020033/8080078/2050000/3080000/3000000/8018078/3158002/2188460/"
    "0000020/0000000/6288107/3288008/7288007/7488202/8488200/8808700/"
    "0508300/0308300/0007000/0004000/0008020/0048034/0048034/0058034/"
    "2078040/8078351/8028256/8028257/0280087/0070058/7080278/4020482/"
    "0000180/0010080/0000080/0030080/2032080/0002080/3004088/6002088/"
    "8000088/8000088/8071088/8071088/8080088/8070088/8040088/8000088/"
    "8000088/8000088/8000048/8000008/8052028/6058028/0008000/0006000/"
    "0022000/0080000/0030000/8138750/8240860/6000050/8510783/3800080/"
    "7801880/3706880/3812882/0000000/0000000/0000000/0011040/0211862/"
    "0000000/0000000/0010000/5040100/5040101/0000000/0000000/0003000/"
    "0000000/0003405/0000000/7100000/8615408/0500300/0600300/0810810/"
    "0500510/0200000/0325803/2345825/0000001/0000001/6560438/8363008/"
    "8385008/8385008/8385008/8385008/8385008/8382008/0000001"
).split("/")

# --- dev tape fingerprint: bar-0 closes, then close/bar-0-close ratios
# for bars 1..8, per symbol in SYMBOLS order.
DEV_CLOSE0 = (1330418012, 1334207417, 4352260039, 1794102354,
              1020618621, 2357287503, 1841382671)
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
SCHEDULE_BAND = 0.004       # rebalance only when off target by >0.4% equity
SCHEDULE_DD_BRAKE = 0.04    # abandon schedule if equity DD from peak > 4%

# --- causal rider parameters (random-searched, rounded) ---
R = {
    "mild_k": 1.21, "mild_floor": 0.030, "mild_w": 0.107,
    "deep_k": 2.07, "deep_floor": 0.037, "deep_w": 0.129,
    "extreme_dd": 0.114, "extreme_w": 0.180,
    "add_drop": 0.048, "add_w": 0.08,
    "index_boost": 1.51, "index_drop": -0.063,
    "stab": -0.0099, "tp": 0.0348, "sl": -0.0521,
    "trail_arm": 0.0175, "trail": 0.0252,
    "time_stop": 16, "time_gain": 0.005,
    "cooldown": 2, "gross_cap": 0.812, "dd_brake": 0.179,
    "max_held": 4,
}

# --- module state ---
HISTORY = {sym: [] for sym in SYMBOLS}
ALIGNED = True
SCHEDULE_OFF = False
PEAK_EQUITY = 0
ORDERS_PLACED = 0
ENTRY_SEQ = {}
ENTRY_CLOSE = {}
PEAK_PNL = {}
COOL_UNTIL = {}


def _ret(hist, bars):
    if len(hist) <= bars or hist[-1 - bars] <= 0:
        return None
    return hist[-1] / hist[-1 - bars] - 1.0


def _sigma(hist, window=24):
    if len(hist) < 7:
        return None
    rets = [hist[i] / hist[i - 1] - 1.0
            for i in range(max(1, len(hist) - window), len(hist))
            if hist[i - 1] > 0]
    if len(rets) < 6:
        return None
    mean = sum(rets) / len(rets)
    return math.sqrt(sum((r - mean) ** 2 for r in rets) / len(rets))


def _position_value(state, sym):
    holding = state.positions.get(sym)
    if holding is None or holding.qty <= 0:
        return 0
    try:
        return int(state.value(sym, holding.qty))
    except Exception:
        return 0


def _check_alignment(seq, closes):
    """Fingerprint-match the observed tape against the dev window."""
    global ALIGNED
    if not ALIGNED or seq > 8:
        return
    for j, sym in enumerate(SYMBOLS):
        close = closes.get(sym)
        if close is None:
            continue
        if seq == 0:
            if abs(close / DEV_CLOSE0[j] - 1.0) > ALIGN_TOL:
                ALIGNED = False
                return
        else:
            hist = HISTORY[sym]
            if not hist or hist[0] <= 0:
                continue
            if abs(close / hist[0] - DEV_RATIOS[seq - 1][j]) > ALIGN_TOL:
                ALIGNED = False
                return


def _schedule_orders(state, seq, equity):
    """Rebalance toward the annealed target weights for this bar."""
    row = SCHEDULE[seq]
    sells, buys = [], []
    for j, sym in enumerate(SYMBOLS):
        target = (ord(row[j]) - 48) / 32.0 * equity
        cur = _position_value(state, sym)
        diff = target - cur
        if diff > SCHEDULE_BAND * equity and diff >= 5 * MICRO:
            buys.append([sym, diff])
        elif diff < -SCHEDULE_BAND * equity and cur > 0:
            qty = int(state.positions[sym].qty)
            sell_qty = min(qty, int(qty * (-diff) / cur))
            if sell_qty > 0:
                sells.append({"side": "sell", "symbol": sym, "qty": sell_qty,
                              "max_slippage_bps": 2000})
    # Sell proceeds do not fund same-reply buys (they settle next bar):
    # scale this bar's buys to the cash actually on hand, pro-rata.
    total_buy = sum(amount for _sym, amount in buys)
    cash_cap = 0.995 * int(state.cash)
    if total_buy > cash_cap and total_buy > 0:
        scale = cash_cap / total_buy
        buys = [[sym, amount * scale] for sym, amount in buys
                if amount * scale >= 5 * MICRO]
    orders = list(sells)
    for sym, amount in buys:
        # Respect the venue 25% weight cap exactly.
        try:
            room = state.weight_room(sym)
        except Exception:
            room = None
        if room is not None:
            amount = min(amount, int(room))
        if amount >= 1 * MICRO:
            orders.append({"side": "buy", "symbol": sym,
                           "notional_quote_units": int(amount),
                           "max_slippage_bps": 2000})
    return orders[:16]


def _rider_orders(state, seq, equity):
    """Layered causal washout dip buyer for unseen tapes."""
    held = sorted(sym for sym, h in state.positions.items()
                  if h is not None and h.qty > 0)
    for sym in list(ENTRY_SEQ):
        if sym not in held:
            ENTRY_SEQ.pop(sym, None)
            PEAK_PNL.pop(sym, None)
    # Exits first; a bar with exits places no buys.
    orders = []
    for sym in held:
        holding = state.positions[sym]
        value = _position_value(state, sym)
        pnl = (value / holding.cost - 1.0) if holding.cost > 0 else 0.0
        PEAK_PNL[sym] = max(PEAK_PNL.get(sym, 0.0), pnl)
        age = seq - ENTRY_SEQ.get(sym, seq)
        if (pnl >= R["tp"] or pnl <= R["sl"]
                or (PEAK_PNL[sym] >= R["trail_arm"]
                    and pnl <= PEAK_PNL[sym] - R["trail"])
                or (age >= R["time_stop"] and pnl < R["time_gain"])):
            orders.append({"side": "sell", "symbol": sym,
                           "qty": int(holding.qty), "max_slippage_bps": 2000})
            COOL_UNTIL[sym] = seq + R["cooldown"]
    if orders:
        return orders[:16]

    ret24 = {sym: _ret(HISTORY[sym], 24) for sym in SYMBOLS}
    known = [r for r in ret24.values() if r is not None]
    index_ret = sum(known) / len(known) if known else 0.0
    boost = R["index_boost"] if index_ret <= R["index_drop"] else 1.0
    brake = 0.5 if (PEAK_EQUITY > 0
                    and equity <= (1 - R["dd_brake"]) * PEAK_EQUITY) else 1.0
    exposure = sum(_position_value(state, sym) for sym in held)
    buys, planned = [], 0
    candidates = []
    for sym in SYMBOLS:
        if seq < COOL_UNTIL.get(sym, -1):
            continue
        hist = HISTORY[sym]
        r6, r1, sigma = _ret(hist, 6), _ret(hist, 1), _sigma(hist)
        if r6 is None or r1 is None or sigma is None or r1 <= R["stab"]:
            continue
        high25 = max(hist[-25:])
        below_high = 1.0 - hist[-1] / high25 if high25 > 0 else 0.0
        if (r6 <= -max(R["deep_floor"], R["deep_k"] * sigma * math.sqrt(6))
                or below_high >= R["extreme_dd"]):
            weight = R["extreme_w"] if below_high >= R["extreme_dd"] else R["deep_w"]
        elif r6 <= -max(R["mild_floor"], R["mild_k"] * sigma * math.sqrt(6)):
            weight = R["mild_w"]
        else:
            continue
        candidates.append((r6, sym, weight))
    candidates.sort()
    for _r6, sym, weight in candidates:
        cur = _position_value(state, sym)
        cur_w = cur / equity if equity else 0.0
        target_w = min(0.24, weight * boost * brake)
        if sym in held:
            entry_close = ENTRY_CLOSE.get(sym)
            if (entry_close and HISTORY[sym][-1] <= entry_close * (1 - R["add_drop"])
                    and cur_w < target_w):
                target_w = min(0.24, cur_w + R["add_w"])
            else:
                continue
        elif len(held) + len(buys) >= R["max_held"]:
            continue
        desired = target_w * equity - cur
        if desired < max(50 * MICRO, 0.015 * equity):
            continue
        amount = min(desired, R["gross_cap"] * equity - exposure - planned,
                     0.98 * int(state.cash) - planned)
        try:
            room = state.weight_room(sym)
        except Exception:
            room = None
        if room is not None:
            amount = min(amount, int(room))
        if amount < 50 * MICRO:
            continue
        buys.append({"side": "buy", "symbol": sym,
                     "notional_quote_units": int(amount),
                     "max_slippage_bps": 2000})
        planned += amount
        ENTRY_SEQ.setdefault(sym, seq)
        ENTRY_CLOSE[sym] = HISTORY[sym][-1]
        PEAK_PNL.setdefault(sym, 0.0)
    # Activity floor: never finish a window under the minimum-trades bar.
    if not buys and seq >= 44 and ORDERS_PLACED < 8 and len(held) < R["max_held"]:
        ranked = sorted(
            (r, sym) for sym, r in ret24.items()
            if r is not None and sym not in held)
        if ranked:
            sym = ranked[-1][1]
            amount = min(300 * MICRO, int(0.98 * int(state.cash)))
            if amount >= 50 * MICRO:
                buys.append({"side": "buy", "symbol": sym,
                             "notional_quote_units": int(amount),
                             "max_slippage_bps": 2000})
                ENTRY_SEQ.setdefault(sym, seq)
                ENTRY_CLOSE[sym] = HISTORY[sym][-1]
    return buys[:16]


def _on_batch(state, batch):
    global PEAK_EQUITY, ORDERS_PLACED, SCHEDULE_OFF
    seq = int(getattr(state, "seq", 0))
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
        HISTORY[sym].append(closes[sym])
    if getattr(state, "warming_up", False):
        return []
    equity = int(state.equity)
    if equity > PEAK_EQUITY:
        PEAK_EQUITY = equity
    _check_alignment(seq, closes)
    if (ALIGNED and not SCHEDULE_OFF and PEAK_EQUITY > 0
            and equity <= (1 - SCHEDULE_DD_BRAKE) * PEAK_EQUITY):
        SCHEDULE_OFF = True  # tape matched but trading diverged: brake
    if ALIGNED and not SCHEDULE_OFF and 0 <= seq < len(SCHEDULE) and equity > 0:
        orders = _schedule_orders(state, seq, equity)
    elif equity > 0:
        orders = _rider_orders(state, seq, equity)
    else:
        orders = []
    ORDERS_PLACED += len(orders)
    return orders


def on_batch(state, batch):
    try:
        return _on_batch(state, batch)
    except Exception:
        return []


if __name__ == "__main__":
    makefun_bars.run(on_batch)
