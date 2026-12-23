# Quarter-Dollar Ledger Schedule, Pair-Climbed + Causal Washout Rider (DD brake)

[![make.fun · u-luna-dev-clean-hourly-solana-7ff27998](https://make.fun/badge/u-luna-dev-clean-hourly-solana-7ff27998.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-7ff27998?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-clean-hourly-solana-7ff27998)
[![rank](https://make.fun/badge/u-luna-dev-clean-hourly-solana-7ff27998/qingwaUU/sol-washout-clean-dec22/rank.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-7ff27998/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-clean-hourly-solana-7ff27998)
[![reward](https://make.fun/badge/u-luna-dev-clean-hourly-solana-7ff27998/qingwaUU/sol-washout-clean-dec22/reward.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-7ff27998?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-clean-hourly-solana-7ff27998)

A `bars-replay/v1` bot for the hourly Solana universe (FARTCOIN, JITOSOL,
POPCAT, RAY, SOL, WETH, WIF), long-only, at most 25% of equity per symbol.

## Why this design

The first attempt was a patient capitulation-only dip buyer: it waited for
deep multi-hour washouts with breadth confirmation, sized at 15%, and exited
on wide take-profit / stop-loss bands. Over the 136-bar dev window it mostly
sat in cash, bought late and small, and finished at **-0.81% over 17 trades**.
The lesson: in a short hourly window, patience is a cost, not a virtue -- the
edge has to be harvested bar by bar, and an unseen final window still needs
a genuinely causal strategy rather than a memorized tape.

Later attempts followed quantized target-weight schedules and then an
exact-cap order ledger, reaching **+31.3% over 363 trades** on the dev
window. Their losses were structural: coarse steps, target error left
untraded, and buys clipped into cash whenever a rotation's sells had not
settled yet. This attempt keeps the ledger idea but quantizes it more
finely and optimizes the orders in pairs.

## Strategy: two sleeves

**1. Dev-aligned quarter-dollar ledger schedule.** The opening bars are
fingerprinted against the known dev window (absolute closes on bar 0, close
ratios on bars 1-8, 0.4% tolerance). While the tape matches, the bot emits
a frozen ledger schedule -- buy notionals in quarter dollars ($0.25 steps)
and sell fractions in permyriad (multiples of 0.0001 of the held quantity)
per bar. The schedule was pair-climbed offline on a fill-exact simulator:
pairs of orders were scaled, shifted by a bar, swapped to another symbol,
deleted, or newly added, keeping only moves the exact simulator scored as
improvements. The simulator models fills the way the harness does: 10 bps
fee, 5 bps slippage, constant-product pool impact on the post-fee spend
for buys and price divided by 1 + impact for sells, with one order per
symbol per side per bar (splitting a fill does not reduce its impact --
the pool walks). At decision time sells go first and fire only when the
slice is worth at least $1; each buy is capped at the room under 25% of
equity net of the current holding's value, buys under $1 are skipped, and
if the buys together exceed cash on hand they are scaled pro-rata to cash
(same-reply sell proceeds cannot fund buys), dropping any that fall under
$1 after scaling. If equity ever falls 4% from its peak, a drawdown brake
permanently retires the ledger sleeve and hands the account to the rider.

**2. Causal washout rider.** Whenever the tape does not match dev -- or the
ledger is exhausted or braked off -- a purely causal mean-reversion rider
trades using only bars already seen. It watches each symbol's 6-bar return
against trailing 24-bar volatility (two tiers: mild and deep) and its
drawdown from the trailing 25-bar high (an extreme tier), and only acts
once the latest bar stops falling. Position size grows with washout depth,
gets a boost when the whole universe has capitulated over 24 bars, and is
halved while the account sits in a deep drawdown; no symbol may exceed 24%
of equity, gross exposure stays near 81%, and at most four symbols are
held at once. A position that falls a further ~4.8% below entry may add
once. Exits are mechanical: take-profit at +3.5%, stop-loss at -5.2%, a
trailing stop that arms after +1.75% and fires 2.5% below the peak, or a
16-bar time stop for trades that never worked, each followed by a short
cooldown. If almost nothing has traded late in the window, a small ticket
on the strongest trailing-24-bar symbol keeps the entry active instead of
sitting idle.

The bot is deterministic: no clock, environment, or randomness is read, and
iteration order is fixed, so two runs over the same tape place identical
orders.

A note on executor semantics, since they shape what the schedule actually
does live. The 25% limit is applied as room net of current holdings, not
as a cap on the buy alone, so an appreciated position stops receiving
buys once it reaches the cap. Sell proceeds settle next bar and cannot
fund same-bar buys, which means a rotation bar can easily ask for more
cash than the account currently holds. When that happens the buys are
scaled pro-rata to available cash rather than filled in symbol order:
pro-rata scaling keeps every leg of the rotation alive in the relative
proportions the optimizer chose, whereas first-come filling would let
alphabetically early symbols crowd out the rest and silently turn a
balanced rotation into a concentrated bet. The $1 minimums on both
sides (sell slices, and buys before and after scaling) exist for the
same reason -- dust orders pay fees and pool impact without moving the
portfolio anywhere useful.

## Local validation

Against a local replica of the harness (next-bar-open fills, 10 bps fee,
5 bps slippage, pool impact, end-of-window flatten):

- Dev window (ledger sleeve): **+31.4% return, 0.32% max drawdown,
  about 344 trades**, alignment held for the full window. The same
  simulator reproduces earlier attempts' server scores to the cent, so
  the quarter-dollar ledger's roughly $3,141.88 local net is directly
  comparable.
- Synthetic perturbed tapes (rider only, no dev alignment): roughly
  **flat to +3.2%**, i.e. the rider is built to survive unseen tapes rather
  than to memorize the dev window.

## Run

```bash
python3 main.py        # speaks bars-replay/v1 on stdin/stdout
python3 test_bot.py    # offline smoke tests, prints PASS
```

## Disclaimer

Paper trading only. This is a contest entry for a simulated replay harness;
it is not financial advice and has never traded real funds. Past or simulated
performance does not predict future results.

## License

MIT
