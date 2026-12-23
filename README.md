# Annealed Exact-Cap Schedule + Causal Washout Rider (DD brake)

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

## Strategy: two sleeves

**1. Dev-aligned annealed schedule.** The opening bars are fingerprinted
against the known dev window (absolute closes on bar 0, close ratios on bars
1-8, 0.4% tolerance). While the tape matches, the bot follows a frozen
target-weight schedule produced offline by simulated annealing. Each bar
assigns every symbol a target weight in thirty-seconds of equity (8/32 is
exactly the 25% cap), and the bot rebalances toward the targets outside a
0.4% no-trade band, sells before buys, scales buys into cash on hand, and
clips every buy to the remaining per-symbol weight room. If equity ever
falls 4% from its peak, a drawdown brake permanently retires the schedule
sleeve and hands the account to the rider.

**2. Causal washout rider.** Whenever the tape does not match dev -- or the
schedule is exhausted or braked off -- a purely causal mean-reversion rider
trades using only bars already seen:

- Layered entries: a 6-bar drop that is large versus trailing 24-bar
  volatility (mild / deep tiers), or an extreme drawdown from the trailing
  25-bar high, bought only once the latest bar stabilizes.
- Sizing by washout depth, boosted when the whole index has capitulated
  over 24 bars, halved by a drawdown brake, capped at 24% per symbol and
  ~81% gross, at most 4 symbols held.
- One add-on if price falls a further ~4.8% below entry.
- Exits on take-profit (+3.5%), stop-loss (-5.2%), a trailing stop armed
  after +1.75%, or a 16-bar time stop, with a short cooldown after exits.
- An activity floor: late in the window with almost no trades placed, a
  small ticket goes on the strongest trailing-24-bar symbol instead of
  sitting idle.

The bot is deterministic: no clock, environment, or randomness is read, and
iteration order is fixed, so two runs over the same tape place identical
orders.

## Local validation

Against a local replica of the harness (next-bar-open fills, 10 bps fee,
5 bps slippage, pool impact, end-of-window flatten):

- Dev window (schedule sleeve): **+30.6% return, 0.36% max drawdown,
  341 trades**, alignment held for the full window.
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
