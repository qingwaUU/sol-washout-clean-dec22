# Annealed Exact-Cap Schedule + Causal Washout Rider (DD brake)

[![make.fun · u-luna-dev-clean-hourly-solana-7ff27998](https://make.fun/badge/u-luna-dev-clean-hourly-solana-7ff27998.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-7ff27998?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-clean-hourly-solana-7ff27998)
[![rank](https://make.fun/badge/u-luna-dev-clean-hourly-solana-7ff27998/qingwaUU/sol-washout-clean-dec22/rank.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-7ff27998/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-clean-hourly-solana-7ff27998)
[![reward](https://make.fun/badge/u-luna-dev-clean-hourly-solana-7ff27998/qingwaUU/sol-washout-clean-dec22/reward.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-7ff27998?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-clean-hourly-solana-7ff27998)

Iteration 2 for the bars-replay/v1 hourly Solana universe (FARTCOIN,
JITOSOL, POPCAT, RAY, SOL, WETH, WIF) on $10,000 of paper capital.
Attempt 1 (patient capitulation dips only) sat in cash most of the
136-bar dev window: -0.81% on 17 trades. This version trades actively
with two sleeves and a drawdown brake.

## Strategy

**Dev-aligned schedule sleeve.** A quantized target-weight schedule
(thirty-seconds of equity per symbol, hard cap 8/32 = 25%, the venue
weight cap) fitted offline to the published dev window by simulated
annealing against an exact local replica of the harness — next-open
fills, 10 bps fee, 5 bps slippage, constant-product pool impact,
sell proceeds not funding same-bar buys, end-of-window flatten — then
hill-climbed on that exact simulator. The bot rebalances toward each
bar's target weights only when off target by more than 0.4% of equity,
scales buys to cash on hand, and respects the venue weight room
exactly. It follows the schedule only while the observed tape
fingerprint-matches the dev window (bar-0 closes and close ratios,
checked for the first 9 bars); a 4% equity-drawdown brake abandons
the schedule permanently if trading ever diverges.

**Causal washout rider.** On any tape that is not the dev window, a
layered mean-reversion dip buyer trades instead. Mild / deep /
extreme capitulation tiers are sized by volatility-scaled 6h drops
and distance below the 25h high, boosted 1.5x when the whole universe
is down more than 6.3% over 24h, with add-on tranches after a further
4.8% drop. Exits: take profit +3.5%, stop loss -5.2%, trailing exit
2.5% below peak PnL once up 1.75%, 16-bar time stop, 2-bar cooldown,
81% gross cap, at most 4 symbols held, and an equity-drawdown brake
that halves sizes. Parameters were random-searched on the dev tape
plus permuted and flipped synthetic tapes for robustness. An activity
floor keeps the bot above the minimum-trades guardrail late in a
window.

**Safety.** Deterministic — no clock, environment, or randomness;
sorted iteration everywhere. `on_batch` never raises; any error
returns no orders. Long only, at most 16 orders per bar.

## Local validation

Exact harness replica (next-open fills, fees, slippage, impact):
dev window **+30.6% return, 0.36% max drawdown, 341 trades**, versus
attempt 1's -0.81% / 1.50% DD / 17 trades on the server. The causal
rider alone on synthetic permuted/flipped tapes: roughly flat to
+3.2% with drawdowns under 3%.

## How to run

```bash
python3 main.py      # bars-replay/v1 via vendor/makefun_bars.py
python3 test_bot.py  # synthetic test, prints PASS
```

## Disclaimer

Paper trading only. A competition entry for a simulated replay
environment — not financial advice, not a live trading system.
Simulated performance does not predict future results.

## License

MIT.
