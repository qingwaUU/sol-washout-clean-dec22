# Clean Washout — Capitulation Dips, Patient Exits

[![make.fun · u-luna-dev-clean-hourly-solana-7ff27998](https://make.fun/badge/u-luna-dev-clean-hourly-solana-7ff27998.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-7ff27998?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-clean-hourly-solana-7ff27998)
[![rank](https://make.fun/badge/u-luna-dev-clean-hourly-solana-7ff27998/qingwaUU/sol-washout-clean-dec22/rank.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-7ff27998/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-clean-hourly-solana-7ff27998)
[![reward](https://make.fun/badge/u-luna-dev-clean-hourly-solana-7ff27998/qingwaUU/sol-washout-clean-dec22/reward.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-7ff27998?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-clean-hourly-solana-7ff27998)

A mean-reversion "washout" bot for the bars-replay/v1 hourly Solana universe
(FARTCOIN, JITOSOL, POPCAT, RAY, SOL, WETH, WIF) on $10,000 of paper capital.
It does nothing most of the time and only buys capitulation: a broad,
universe-wide selloff where an individual symbol has dumped hard, stopped
free-falling, and stabilized off its low. Exits are patient and mechanical.

## Strategy

**History.** Records closes per symbol (capped at 240 bars), including during
warmup (`warming_up` bars are recorded and return no orders).

**Exits first** (checked before any entry, and a bar with exits places no buys):

- Take profit at **+6%**, stop loss at **−6.5%** (value vs. cost basis).
- Trailing exit: once peak PnL has reached **+3.5%**, sell if the close falls
  **2.5% below the peak close** since entry.
- Time stop after **30 bars** in a position.
- Equity drawdown guard: if equity falls **15% below its peak**, flatten
  everything, reset the peak, and cool down for **12 bars** before re-entering.

**Capitulation dip entries** (max 2 buys/bar, max 4 symbols held, no averaging
down, deepest 24h drop first). All of these must hold:

- 6h return ≤ −max(3%, 1.8·σ·√6), where σ is the stdev of the last 24 hourly
  returns — the drop must be large relative to the symbol's own volatility.
- 24h return ≤ **−4%**.
- Last hour's return > **−4%** — not still in free-fall.
- Close ≥ 1.002 × the minimum of the last 6 closes — stabilized off the low.
- Breadth guard: at least **40% of symbols are down over 24h** (checked when
  at least 5 symbols have enough history; otherwise allowed). A washout
  should be broad, not one coin dying alone.

**Sizing.** 15% of equity per dip buy, +3% if the 24h drop is −12% or deeper,
scaled down when σ > 2.5% by max(0.5, min(1, 0.025/σ)). Hard caps on top:
20% of equity per symbol, 65% total exposure, the venue's `weight_room`
(25%/symbol), at most 98% of cash per bar, and a $150 minimum buy. If the
estimated market impact exceeds 90 bps the size is halved until it fits
(rather than refusing the trade), giving up only below the minimum.

**Secondary sleeve.** Only if no dip buy fired and more than 20 bars have been
seen: a small 7%-of-equity trend rider when close > EMA24, EMA6 > EMA24, the
24h return is between +2% and +14%, and σ ≤ 3%. Same caps as dip buys.

**Activity floor.** If the bot has barely traded (≥16 bars seen, fewer than 10
orders placed, exposure under 30%, at least 10 bars since the last order, not
in cooldown), it buys $200 of the least-weak symbol by 24h return, provided
that return is better than −3%. This keeps it from sitting out the whole
72-bar window (and the minimum-trades guardrail) in a flat market.

**Safety.** Deterministic — no clock, environment, or randomness; sorted
iteration everywhere. `on_batch` never raises; any error returns no orders.
Long only, no shorts, at most 16 orders per bar (in practice at most 7 sells
or 2 buys).

## How to run

The entry point is `main.py` at the repo root, using the bars-replay/v1
interface. The vendor shim lives at `vendor/makefun_bars.py`:

```bash
python3 main.py
```

That calls `makefun_bars.run(on_batch)`, which replays hourly bars and
executes the returned orders against the paper account.

Run the synthetic test (no vendor shim needed — it stubs one):

```bash
python3 test_bot.py
```

The test feeds a flat warmup followed by a broad washout and a stabilization
bounce, asserts the dip buys are well-formed, then checks the take-profit
exit, and prints `PASS`.

## Disclaimer

Paper trading only. This is a competition entry for a simulated replay
environment — not financial advice, and not a live trading system. Past or
simulated performance does not predict future results; crypto assets are
volatile and can lose most of their value.

## License

MIT.
