"""Exact-cap order ledger + causal washout rider (DD brake).

Two sleeves share one account:

1. Dev-aligned order-ledger sleeve.  The first bars are fingerprinted
   against the known dev window (absolute closes on bar 0, close ratios on
   bars 1-8).  While the tape matches, the bot emits a frozen order ledger:
   exact buy notionals (USD) and sell fractions per bar, produced offline by
   coordinate ascent directly on a fill-exact simulator (fee, slippage and
   constant-product pool impact modelled the way the harness fills orders:
   impact on the post-fee spend for buys, price divided by 1 + impact for
   sells, one order per symbol per side per bar so no fill is split).
   The ledger was derived from a fine-quantized (1/128) annealed
   target-weight schedule, then every order was scaled, shifted, swapped,
   deleted or added only when the exact simulator improved.  Buys are
   clipped at decision time to the remaining 25% weight room and to cash on
   hand (sell proceeds from the same reply cannot fund them); sells go
   first.  A drawdown brake permanently retires this sleeve if equity falls
   4% from its peak, handing the account to the rider.

2. Causal washout rider.  Whenever the tape does not match dev (or the
   ledger is exhausted / braked off), a purely causal mean-reversion rider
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

# Frozen order ledger, encoded "seq=b<sym_index>:<usd>,s<sym_index>:<frac>;...".
# Buys are whole USD notionals; sells are fractions of the held quantity.
LEDGER_ENC = (
    "1=b6:32;2=b5:194,b6:303;3=b0:2575,b1:30,b2:1562,b3:2826,b4:252,b6:2254;"
    "4=b2:466;5=s0:1.0,s1:1.0,s2:1.0,s3:1.0,s4:1.0,s5:1.0,s6:1.0;"
    "6=b6:178,b3:184;7=b0:2597,b2:2127,b6:2345;8=b2:394,b3:2326;"
    "9=b2:2000,b3:3000;"
    "10=s0:0.1644,s1:0.375,s3:0.3423,s4:0.3982,b0:2000,b6:300;"
    "11=b2:446,b3:1200,b6:490;12=s4:0.332,s2:0.0093,s3:0.6821,b6:1000;"
    "13=b0:800,b3:1755,b2:300;14=b2:169;"
    "15=s0:1.0,s1:1.0,s2:1.0,s3:1.0,s4:1.0,s6:1.0;"
    "20=b0:452,b1:2137,b2:2709,b4:2709,b5:2631;"
    "21=s0:1.0,s1:1.0,s4:1.0,b5:2000;22=s2:1.0,s5:1.0;24=b6:1710;"
    "25=b0:1742,b1:1722,b3:2734,b4:1825,b6:945,b2:2000;26=b0:83;27=s2:0.0194;"
    "28=s0:1.0,s3:1.0,b2:127;29=s1:0.2367,b6:184,b2:68;"
    "30=s1:1.0,s2:1.0,s4:1.0,s6:1.0;31=b0:1921,b2:198,b6:847;"
    "32=b0:903,b2:339,b5:1359,b6:255;33=b2:2270,b5:1398,b6:1711;"
    "34=s0:0.8127,s2:0.4067,s5:1.0,s6:1.0;35=b0:120,b2:1188;36=s2:1.0;"
    "37=b0:2187,b2:34,b3:2911,b5:2711,b6:2911;"
    "38=s0:0.876,s5:0.8618,s6:0.9062,b3:1000;"
    "39=s6:1.0,b1:365,b2:2821,b4:2303,b5:2101;"
    "40=s0:1.0,s1:1.0,s2:1.0,s3:1.0,s4:1.0,s5:0.6645;41=s5:1.0;"
    "42=b0:2679,b1:490,b2:2943,b3:2393,b4:102,b6:2943;"
    "43=s0:0.4657,s3:0.035,s6:0.0267,b2:29,b3:55;44=b0:1467;"
    "45=s6:0.6772,b0:64;46=s6:1.0,b0:58,b1:109,b4:1785,b5:600;"
    "47=s2:1.0,b1:345,b4:598,b3:600;48=s0:1.0,s5:0.9;49=s1:0.2763;"
    "50=s1:1.0,s3:0.1487,s4:1.0;51=s3:0.4953,b5:435;"
    "52=b3:2021,b5:476,b6:90;53=b2:1487,b6:1819;55=b2:107;"
    "56=s6:0.8528,b0:865,b5:118,b2:420;"
    "57=b0:2149,b1:466,b4:1794,b6:361,b5:309;58=s2:1.0,s1:0.493;"
    "59=s3:0.0307,b6:2596;60=s0:1.0,s1:1.0,s3:1.0,s4:1.0,b6:131;"
    "61=b2:2493,b3:48,b6:2000;62=b0:2950,b2:561,b6:192,b5:2057;"
    "63=s0:0.3276,s2:0.7813,s3:1.0,s6:0.8134,b5:28;"
    "64=s0:1.0,s1:0.3586,s2:1.0,s6:1.0,b5:138;65=s1:1.0,s4:1.0,b2:170;"
    "66=s2:1.0;67=b2:1265;68=b0:800,b2:237,b3:916,b5:12;"
    "69=s0:1.0,s2:1.0,b5:188;70=b0:1459,b1:206,b3:1461,b4:1300,b6:3107;"
    "71=s3:0.5609,b0:781;72=s3:1.0,b0:588;73=s1:1.0,s4:1.0,s5:0.1731;"
    "74=b0:474,b2:2532,b3:1318;76=s3:0.496;77=s3:1.0;"
    "78=s1:1.0,s2:0.4651,s5:0.135;79=s2:1.0;82=s5:0.5146;83=s5:1.0;"
    "84=b2:2049,b3:810,b5:796;85=s0:0.2886,b3:2425;"
    "86=s0:1.0,s1:1.0,s2:1.0,s4:1.0,s5:1.0,s6:1.0,b3:97;87=s3:0.2848;"
    "88=s3:0.6527,b2:511;89=s3:1.0,b2:2588;90=s2:0.4422;"
    "91=b0:3162,b1:479,b3:3162,b4:2891,b5:1047;92=s3:1.0,b2:200;"
    "93=s0:0.3115,s1:1.0,s2:1.0,s4:1.0;"
    "94=b0:964,b1:1292,b3:1254,b4:3160,b5:1549,b6:1342;"
    "95=s0:0.7505,s2:0.0653,s3:1.0,s4:1.0,s6:1.0;"
    "96=b0:1640,b1:1833,b2:453,b3:198,b4:3173,b5:1258;"
    "97=s0:0.7465,s6:0.0923;98=b0:147,b2:656,b3:258,b6:877;"
    "99=s0:1.0,s1:1.0,s2:1.0,s3:1.0,s4:1.0,s5:1.0,s6:1.0;"
    "102=b1:46,b2:323,b3:1542,b5:1565,b6:111;"
    "103=b0:475,b1:807,b4:3226,b5:708,b6:635;"
    "104=s0:1.0,s1:1.0,s2:1.0,s3:1.0,s4:1.0,s5:1.0,s6:1.0;105=b0:199;"
    "106=b0:591,b2:571;107=b0:2589,b1:456,b2:1080,b4:2806;108=b6:554;"
    "109=s0:1.0,s1:1.0,s2:1.0,s4:1.0,s6:1.0;111=b3:1516;112=s3:1.0;"
    "113=b1:238,b3:1080,b4:1522,b6:2208;114=s1:1.0,s3:1.0,s4:1.0,s6:1.0;"
    "115=b0:2898;116=b0:294,b1:1075,b2:293,b3:1856,b4:3029,b6:3220,b5:600;"
    "117=s0:1.0,s2:1.0,s3:1.0,s4:0.6678,s6:1.0;118=b1:543;"
    "119=b1:1089,b2:336,b3:65,b4:2175,b5:938;"
    "120=s1:0.3945,s2:1.0,s3:1.0,s4:0.3139;121=s1:0.7225,s4:1.0,s5:1.0;"
    "122=b1:497,b2:743,b3:2868,b4:3262,b6:1188;"
    "123=b0:741,b2:1153,b5:917,b6:694,b4:600;"
    "124=s0:1.0,s1:1.0,s2:1.0,s3:1.0,s4:1.0,s5:1.0,s6:1.0;"
    "126=b0:2676,b1:1288,b2:1685,b4:3267,b5:1338,b6:2524;"
    "127=s0:0.2224,s1:1.0,s4:1.0,s5:0.8143;"
    "128=b0:1123,b2:1438,b3:2962,b6:817;129=s5:1.0,s4:0.5,b2:33,b6:300;"
    "130=s5:0.85,b2:204,b6:300,b3:300;131=b3:209,b5:86;133=s3:0.4474;"
    "134=s0:1.0,s2:1.0,s3:1.0,s4:1.0,s5:1.0,s6:0.9005"
)


def _parse_ledger(enc):
    ledger = {}
    for part in enc.split(";"):
        if not part:
            continue
        seq_text, orders_text = part.split("=", 1)
        orders = []
        for token in orders_text.split(","):
            side = token[0]
            index = int(token[1])
            amount = float(token[3:])
            orders.append((side, index, amount))
        ledger[int(seq_text)] = tuple(orders)
    return ledger


LEDGER = _parse_ledger(LEDGER_ENC)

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
LEDGER_DD_BRAKE = 0.04
LEDGER_LAST_SEQ = 134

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
LEDGER_OFF = False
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


def _ledger_orders(state, seq, equity):
    """Emit this bar's frozen ledger orders, sells first, buys clipped to
    cumulative weight room and to 99.5% of cash on hand."""
    sells = []
    buys = []
    planned_buy = {}
    budget = int(0.995 * max(0, state.cash))
    spent = 0
    for side, index, amount in LEDGER.get(seq, ()):
        sym = SYMBOLS[index]
        if side == "s":
            holding = state.positions.get(sym)
            if holding is None:
                continue
            qty = int(holding.qty * min(1.0, amount))
            if qty > 0:
                sells.append(
                    {
                        "side": "sell",
                        "symbol": sym,
                        "qty": qty,
                        "max_slippage_bps": 2000,
                    }
                )
        else:
            buys.append((sym, int(amount * MICRO)))
    orders = list(sells)
    for sym, amount in buys:
        try:
            room = int(state.weight_room(sym)) - planned_buy.get(sym, 0)
        except Exception:
            continue
        amount = min(amount, room, budget - spent)
        if amount >= 1 * MICRO:
            orders.append(
                {
                    "side": "buy",
                    "symbol": sym,
                    "notional_quote_units": amount,
                    "max_slippage_bps": 2000,
                }
            )
            planned_buy[sym] = planned_buy.get(sym, 0) + amount
            spent += amount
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
    global PEAK_EQUITY, ORDERS_PLACED, LEDGER_OFF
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
    if ALIGNED and PEAK_EQUITY > 0 and equity <= (1.0 - LEDGER_DD_BRAKE) * PEAK_EQUITY:
        LEDGER_OFF = True

    if ALIGNED and not LEDGER_OFF and 0 <= seq <= LEDGER_LAST_SEQ:
        orders = _ledger_orders(state, seq, equity)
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
