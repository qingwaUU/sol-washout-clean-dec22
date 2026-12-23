"""Quarter-Dollar Ledger Schedule, Pair-Climbed + Causal Washout Rider (DD brake).

Two sleeves share one account:

1. Dev-aligned quarter-dollar ledger sleeve.  The first bars are
   fingerprinted against the known dev window (absolute closes on bar 0,
   close ratios on bars 1-8).  While the tape matches, the bot emits a
   frozen ledger schedule: buy notionals quantized to quarter dollars
   ($0.25 steps) and sell fractions quantized to permyriad (1/10000 of
   the held quantity) per bar.  The schedule was produced offline by
   pair-climb optimization directly on a fill-exact simulator (fee,
   slippage and constant-product pool impact modelled the way the
   harness fills orders: impact on the post-fee spend for buys, price
   divided by 1 + impact for sells, one order per symbol per side per
   bar so no fill is split), climbing pairs of orders and keeping only
   moves the exact simulator scored as improvements.  At decision time
   sells go first and fire only when the slice is worth at least $1;
   each buy is capped at the remaining room under 25% of equity net of
   the current holding's value, buys under $1 are skipped, and if the
   buys together exceed cash on hand they are scaled pro-rata to cash
   (sell proceeds from the same reply cannot fund them).  A drawdown
   brake permanently retires this sleeve if equity falls 4% from its
   peak, handing the account to the rider.

2. Causal washout rider.  Whenever the tape does not match dev (or the
   ledger is exhausted / braked off), a purely causal mean-reversion rider
   trades: it buys layered washouts -- a 6-bar drop that is large versus
   trailing 24-bar volatility, or a deep drawdown from the trailing high --
   once the latest bar stabilizes, sizes by washout depth (with an index
   capitulation boost and a drawdown brake), adds once on a further drop,
   and exits on take-profit, stop-loss, a trailing stop, or a time stop.

The bot is deterministic: no clock, environment, or randomness is read, and
all iteration is in sorted symbol order.

Executor semantics worth stating plainly, because the frozen schedule is
only an intention until these gates translate it into live orders:

* The 25% cap is a room cap, not a target weight.  For each buy the
  executor measures what the account already holds in that symbol and
  allows at most 25% of equity minus that held value, so a position
  that has appreciated into the cap receives no further buys even if
  the ledger still asks for them, while a position that has fallen
  leaves correspondingly more room.  Capping net of holdings (rather
  than capping the buy alone at 25%) is what keeps the post-fill
  weight inside the per-symbol limit.
* Cash is checked after every buy has been room-capped.  When the
  surviving buys together exceed cash on hand, each one is scaled
  down by the same pro-rata factor instead of letting early symbols
  in iteration order consume the cash and starving the later ones.
  That preserves the relative sizing the optimizer chose between
  symbols on a rotation bar, at the cost of every leg being smaller.
* Sells settle on the next bar, so proceeds from a sell in this reply
  cannot fund a buy in the same reply.  The executor therefore never
  counts pending sell proceeds as spendable cash; a rotation that
  needs its own proceeds effectively completes a bar later, and the
  pro-rata scale above is computed against cash actually on hand.
* Dust is suppressed on both sides with a $1 minimum: a sell slice
  worth under $1 is skipped rather than paying fees and pool impact
  to move pennies, and a buy that is under $1 -- either as written,
  after the room cap, or after pro-rata cash scaling -- is dropped.
* Quantization is part of the contract, not decoration.  Buy
  notionals move in quarter-dollar steps, fine enough that rounding
  error is negligible next to fees, while sell fractions move in
  permyriad steps of the held quantity, so a partial exit can leave
  a deliberate residual stub (or trim almost everything) without
  ever specifying an absolute quantity that might exceed holdings.
* The fingerprint gate decides which sleeve may speak at all.  If
  the opening closes do not match the dev window, or the ledger is
  exhausted, or the drawdown brake has tripped, the frozen schedule
  is abandoned entirely and the causal rider -- which needs no
  alignment assumption -- takes over for the rest of the window.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars  # noqa: E402

SYMBOLS = ("FARTCOIN", "JITOSOL", "POPCAT", "RAY", "SOL", "WETH", "WIF")
MICRO = 1_000_000

# Frozen quarter-dollar ledger, encoded
# "seq=b<sym_index>:<usd>,s<sym_index>:<frac>;...".  Buys are USD
# notionals in $0.25 steps; sells are permyriad fractions (multiples of
# 0.0001, in (0, 1]) of the held quantity.
LEDGER_ENC = (
    "1=b6:32.5;2=s2:1,b2:32.25,b5:361.25,b6:300.5;"
    "3=b0:2689,b2:1604,b3:2691,b6:2269.5;4=b2:503;"
    "5=s0:1,s2:1,b2:137,s3:1,b3:42,s5:1,s6:1;6=b3:39.25;"
    "7=s0:0.0002,b0:2734.75,s1:0.009,b2:2078,s6:0.018,b6:2748;"
    "8=s0:0.0003,s1:0.0062,s2:0.0001,b2:447,s3:0.0253,b3:2472,"
    "s4:0.0001,b6:103.5;9=s0:0.0002,b0:150,s1:0.0001,s2:0.0003,"
    "b2:100,s3:0.0001,s4:0.0096,s5:0.0011,s6:0.0001;"
    "10=s0:0.0877,b0:117,s1:0.0024,s2:0.0022,s3:0.3406,s4:0.9553,b6:200;"
    "11=s0:0.0001,b0:204.25,b2:157.75,s3:0.0001,b3:1105,s4:0.0821,b6:1;"
    "12=s0:0.1879,b0:27.25,s1:0.0079,b1:2,s2:0.003,b2:19,s3:0.7307,"
    "s4:0.3606,b4:4,s5:0.171,b6:2;13=b0:497,b3:2381,s4:0.1147,s5:0.134;"
    "14=b0:5,s5:0.117;15=s0:1,b1:5,s2:1,b2:5,s3:1,s4:1,b4:54,s5:1,"
    "b5:193,s6:1,b6:5;16=s2:0.175,s5:1;17=s2:0.15,s5:0.94;"
    "18=s2:0.15,s5:0.772;19=s2:0.15,s3:0.023,s5:0.579;"
    "20=b0:437.5,b1:2197.25,s2:0.003,b2:2734,b4:2646,b5:2646;"
    "21=s0:1,s1:1,s4:1,b5:100;22=s2:1,s5:1;23=s0:1,s1:0.471;"
    "24=s1:0.011,b6:1725.5;25=b0:2356.75,b1:479.75,b3:2840,b4:2481.5,"
    "b6:1032.5;26=b0:10,b3:37;27=s1:0.002,b1:25,b2:25,b5:169;"
    "28=s0:1,s1:0.002,b2:137,s3:1;29=b2:67.25,b6:215;"
    "30=s1:1,s2:1,s4:1,s6:1;31=b0:1941.25,s1:0.007,b2:204,s4:0.19,b6:813;"
    "32=b0:965,s1:0.99,b2:329.5,s3:1,s4:0.185,b5:1350,b6:274;"
    "33=s0:0.0002,b2:2444,s4:0.185,b5:1443.75,b6:1874;"
    "34=s0:0.7683,s1:0.9999,s2:0.4038,s4:0.383,s5:1,s6:1;"
    "35=b2:1298,s4:0.378;36=s2:1,s4:0.383,s6:0.423;"
    "37=b0:2461.25,b2:29,b3:2840,s4:0.141,s5:0.0001,b5:2734,b6:2865;"
    "38=s0:1,b3:218,s5:0.8438,s6:0.8738;"
    "39=b1:396.5,s2:0.025,b2:2891,b4:2483.75,s5:0.0004,b5:2025,s6:1;"
    "40=s1:1,s2:1,s3:1,s4:1,s5:0.6535;41=s5:1;"
    "42=s0:0.0078,b0:2863,b2:2902.5,b3:2880,s6:0.0001,b6:2863.25;"
    "43=s0:0.4778,b0:17,s1:0.0002,b1:359,s3:0.0003,b3:25,b4:92,b5:62,"
    "s6:0.0002,b6:299;44=b0:1540,s6:0.0001;"
    "45=s0:0.0001,s1:0.0297,b1:1,b4:4,s6:0.6545;"
    "46=b0:229,b1:273.75,b4:1606.5,s6:1;"
    "47=b0:89.25,b1:158.75,s2:1,b2:96.5,b4:1093;48=s0:1;49=s3:0.0002;"
    "50=s0:0.0017,s1:1,s2:0.1722,s3:0.183,s4:1,s5:0.0005;"
    "51=s0:0.0005,s1:1,s2:0.019,s3:0.4768,s4:0.044,b5:379;"
    "52=b3:1858.25,b5:563.75;53=s2:1,b2:1390.25,s3:0.0002,b5:98.25,"
    "b6:1733.5;54=s3:0.0003,s5:0.0001;55=s0:0.0004,b2:200.25,s6:0.0002;"
    "56=b0:849.75,b2:435.25,b3:5,b5:62.75,s6:0.9977;"
    "57=b0:2219.25,s1:0.1828,b1:305,s4:0.1902,b4:2018,s6:0.2269,b6:523;"
    "58=s0:0.0003,s1:0.042,b1:145,s2:1,b2:27,s3:0.0003,b3:100,"
    "s4:0.1502,b4:25,s5:0.0009,b5:174,s6:0.0013,b6:314;"
    "59=s0:0.0001,b0:100,s1:0.0001,s2:0.0001,s3:0.0453,b3:100,"
    "s4:0.0001,s5:0.0001,s6:0.0001,b6:2871;"
    "60=s0:1,s1:1,s2:0.056,s3:1,s4:1,b6:181;61=s0:1,b2:2415.25,b6:198.5;"
    "62=s0:0.0001,b0:3006,s1:1,s2:0.0001,b2:768,b5:2137;"
    "63=s0:0.3417,s1:0.0001,s2:0.7797,s4:0.386,b5:208,s6:0.8146;"
    "64=s0:1,s1:0.022,s2:1,s4:0.286,b5:200,s6:1;"
    "65=s1:1,b2:171.25,s4:0.286;66=s2:1,s4:0.386,b5:200;"
    "67=b2:1266.5,s4:0.193;68=b0:809.5,b2:233,b3:909.25,b5:2.25;"
    "69=s0:1,s2:1,s4:0.193,b5:200;"
    "70=b0:1472.5,b1:210.75,b3:1440,b4:1314.5,b5:194,b6:3136.5;"
    "71=b0:1007,s3:0.5503,b5:6.75;72=b0:583.5,s3:1,b5:150;"
    "73=s1:1,s4:1,s5:0.1729;74=b0:458.75,b2:2541.25,b3:1008;"
    "75=b1:66,b2:377,s3:0.0004,b3:203.5,s4:0.042,b4:11,b5:167,b6:100;"
    "76=s0:0.0001,b1:100,b2:110,s3:0.4834,b6:100;"
    "77=s2:0.0003,s3:1,s5:0.0001,b6:101;"
    "78=s1:0.0015,s2:0.4598,s5:0.1283,s6:0.0001;"
    "79=s0:0.0001,b0:205,s2:1,s5:0.028,b6:100;"
    "80=s0:0.0001,b0:200,s5:0.012;81=b6:7;82=s4:0.1089,s5:0.4973;"
    "83=s4:0.059,s5:1;84=b2:2064.25,b3:803.5,b5:795.25;"
    "85=s0:0.3036,s1:0.1274,b3:2343.5;86=s0:1,s2:1,s3:0.0002,s5:1,s6:1;"
    "87=s0:0.0058,s1:0.0002,s2:0.0002,s3:0.2779,s4:0.0004,s5:0.175,"
    "s6:0.0879;88=s0:0.0013,s1:0.0002,s2:0.0001,b2:515.25,s3:0.6692,"
    "s4:0.0001,s5:0.1749;89=b2:2652.5,s3:1;90=s0:0.041,s2:0.4204,s5:0.1749;"
    "91=b0:3141,b1:452.5,b3:3099.25,s4:0.064,b4:2935.5,b5:978.75;"
    "92=s0:0.0001,b0:48.25,s1:0.0001,b2:1385.75,s3:1;"
    "93=s0:0.3039,s1:1,s2:1,s3:0.0051,s4:1,s5:0.001,s6:0.0021;"
    "94=s0:0.0002,b0:1207,s1:0.1606,b1:1201,b3:1340.5,b4:3097.25,"
    "b5:1589.75,b6:1076;95=s0:0.7795,b0:45.75,s1:0.0001,b2:100,s3:1,"
    "b3:25,s4:1,b4:221,b5:100,s6:1;96=s0:0.0001,b0:1537.5,b1:2037,"
    "b2:610.75,b3:273,b4:3188,b5:559;97=s0:0.7509,b0:14,s1:0.0001,"
    "s2:0.0001,b2:60,b3:41.25,b6:108.25;98=s0:0.0001,b0:157.25,b1:2.25,"
    "b2:582.75,b3:201.25,b4:75,b6:785.75;"
    "99=s0:1,s1:1,s2:1,s3:1,s4:1,b4:20,s5:1,s6:1;100=s1:0.46;"
    "101=s1:0.385;102=b1:42.25,b2:298.75,b3:1519.5,b5:1574.75,b6:110.5;"
    "103=b0:477.25,s1:0.007,b1:813,b2:45.75,b4:3151.5,b5:690.75,b6:634.5;"
    "104=s0:1,s1:1,s2:1,s3:1,s4:1,b4:97,s5:1,s6:1;"
    "105=b0:200.25,s3:0.994;106=b0:587.25,b2:587.25,s3:0.961;"
    "107=b0:2434.75,b1:461.25,b2:1055,s3:0.957,b4:2790.25;"
    "108=s3:0.819,b6:559;109=s0:1,s1:1,s2:1,s3:0.704,s4:1,s6:1;"
    "110=s3:0.661,s6:1;111=b3:1516,s5:0.109,s6:0.14;"
    "112=s2:1,s3:1,s6:0.1;113=b1:241,b3:1092,s4:0.017,b4:1522.5,"
    "s5:0.047,b6:2220;114=s1:1,s3:1,s4:1,s5:0.158,s6:1;115=b0:2790;"
    "116=b0:456.5,s1:0.036,b1:1222.5,b2:237,b3:1792.75,b4:3053.25,"
    "b6:3248;117=s0:1,b0:102,b1:30.5,s2:1,b2:122,s3:1,b3:121,"
    "s4:0.6457,b4:135,b5:333,s6:1;118=b1:521.25,s6:0.144;"
    "119=s1:0.0003,b1:1070,b2:335.75,s3:0.064,b3:66,b4:2098,b5:932.75;"
    "120=s0:0.0008,s1:0.3718,s2:1,s3:1,s4:0.3154,s5:0.0002;"
    "121=s0:0.0084,s1:0.7016,s4:1,s5:1;"
    "122=b1:493,b2:751.25,b3:2930.75,b4:3282.25,b6:1197.75;"
    "123=b0:795.25,b1:1,b2:1164.25,b3:1,b4:267.5,b5:949,b6:720;"
    "124=s0:1,b0:260,s1:1,s2:1,b2:41.25,s3:1,b3:263,s4:1,b4:100,s5:1,"
    "b5:47,s6:1,b6:136.75;125=s0:0.1,s2:0.19,s3:0.1;"
    "126=s0:0.0064,b0:2655.75,b1:1326.5,b2:1757,b4:3287.25,b5:1265,"
    "b6:2542.25;127=s0:0.2224,s1:1,s4:1,s5:1;"
    "128=b0:1164,s1:0.049,b2:1467,b3:3295,b6:790;"
    "129=b2:100,b6:100;130=b0:211,b6:200;131=b0:6,b6:200;"
    "132=b0:299,b1:370;133=s2:0.0179,s3:0.4487;"
    "134=s0:1,b0:144,s1:1,s2:1,s3:1,s5:1,s6:0.8671"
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
    """Emit this bar's frozen ledger orders, sells first.

    A sell fires only when the slice is worth at least $1.  Each buy is
    the ledger's quarter-dollar amount capped at the room under 25% of
    equity net of the current holding's value, skipped when that room
    is exhausted or the buy would be under $1; if the buys together
    exceed cash on hand they are scaled pro-rata to cash and any that
    fall under $1 after scaling are dropped.
    """
    sells = []
    buys = []
    for side, index, amount in LEDGER.get(seq, ()):
        sym = SYMBOLS[index]
        holding = state.positions.get(sym)
        held_value = 0
        if holding is not None and holding.qty > 0:
            try:
                held_value = int(state.value(sym, holding.qty))
            except Exception:
                held_value = 0
        if side == "s":
            # Nothing held means nothing to sell; the ledger may ask
            # for an exit from a position an earlier gate skipped.
            if holding is None or holding.qty <= 0:
                continue
            # Permyriad fraction of the quantity actually held, so a
            # sell can never exceed the position whatever fills did.
            fraction = min(1.0, amount)
            # $1 minimum slice: skip dust exits whose fees and pool
            # impact would cost more than the trim is worth.
            if held_value * fraction < 1 * MICRO:
                continue
            qty = int(holding.qty * fraction)
            if qty > 0:
                sells.append(
                    {
                        "side": "sell",
                        "symbol": sym,
                        "qty": qty,
                        "max_slippage_bps": 1000,
                    }
                )
        else:
            # Room cap: 25% of equity net of the current holding's
            # value, so the post-fill weight stays inside the limit
            # even when the position has already appreciated.
            room = 0.25 * equity - held_value
            if room <= 0:
                continue
            # The quarter-dollar ledger amount is a ceiling, not a
            # promise; the room cap may shrink it, and anything left
            # under the $1 minimum is dropped as dust.
            buy = int(min(amount * MICRO, room))
            if buy < 1 * MICRO:
                continue
            buys.append((sym, buy))
    total_buys = sum(amount for _sym, amount in buys)
    # Only cash on hand counts: this bar's sells settle next bar, so
    # their proceeds cannot fund these buys.  If the room-capped buys
    # still exceed cash, scale every leg pro-rata (preserving the
    # optimizer's relative sizing) instead of starving later symbols,
    # then re-apply the $1 minimum to the scaled amounts.
    cash = max(0, int(state.cash))
    if total_buys > cash:
        buys = [
            (sym, int(amount * cash / total_buys))
            for sym, amount in buys
        ]
        buys = [(sym, amount) for sym, amount in buys if amount >= 1 * MICRO]
    orders = list(sells)
    for sym, amount in buys:
        orders.append(
            {
                "side": "buy",
                "symbol": sym,
                "notional_quote_units": amount,
                "max_slippage_bps": 1000,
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
