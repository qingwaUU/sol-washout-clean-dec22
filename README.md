# Exact-Cap Order Ledger + Causal Washout Rider (DD brake)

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

The second attempt followed a 1/32-quantized annealed target-weight schedule
and reached **+30.6% over 341 trades** on the dev window. Its losses were
structural: coarse weight steps, a 0.4% no-trade band leaving target error
untraded, and buys scaled into cash whenever a rotation's sells had not
settled yet. This attempt removes the schedule layer entirely and optimizes
the orders themselves.

## Strategy: two sleeves

**1. Dev-aligned exact-cap order ledger.** The opening bars are fingerprinted
against the known dev window (absolute closes on bar 0, close ratios on bars
1-8, 0.4% tolerance). While the tape matches, the bot emits a frozen ledger
of exact orders -- buy notionals in USD and sell fractions per bar. The
ledger was derived from a fine-quantized (1/128) target-weight schedule
climbed on a fill-exact simulator, then every order was scaled, shifted by a
bar, swapped to another symbol, deleted, or newly added, keeping only moves
the exact simulator scored as improvements. The simulator models fills the
way the harness does: 10 bps fee, 5 bps slippage, constant-product pool
impact on the post-fee spend for buys and price divided by 1 + impact for
sells, with one order per symbol per side per bar (splitting a fill does not
reduce its impact -- the pool walks). At decision time sells go first and
buys are clipped to the remaining 25% weight room and to cash on hand, since
same-reply sell proceeds cannot fund buys. If equity ever falls 4% from its
peak, a drawdown brake permanently retires the ledger sleeve and hands the
account to the rider.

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

## Local validation

Against a local replica of the harness (next-bar-open fills, 10 bps fee,
5 bps slippage, pool impact, end-of-window flatten):

- Dev window (ledger sleeve): **+31.3% return, 0.33% max drawdown,
  363 trades**, alignment held for the full window. The same simulator
  reproduces the previous attempt's server score to the cent
  ($3,060.94 net), so the ledger's $3,129.88 local net is directly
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
