# How the backtest values trades: the equity curve, the modeled order book and the T-bill ratios

How the backtest values its open trades, fills its orders and works out its Sharpe and Sortino ratios. Nothing here changes a live order, but these figures are what a person reads before choosing live settings. What the page shows is in [the guide](../../guide/backtest.md#reading-the-backtest-page).

## In this file

- [Which old results can be compared](#which-old-results-can-be-compared)
- [The equity curve is a portfolio value (DR-61)](#the-equity-curve-is-a-portfolio-value-dr-61)
- [Open trades are valued at market](#open-trades-are-valued-at-market)
- [The modeled order book](#the-modeled-order-book)
- [Sharing one simulation between size caps](#sharing-one-simulation-between-size-caps)
- [Sharpe and Sortino subtract the T-bill yield](#sharpe-and-sortino-subtract-the-t-bill-yield)
- [Capital deployed, read two ways (TS-12)](#capital-deployed-read-two-ways-ts-12)

## Which old results can be compared

Do not compare a result made before a change below with one made after it. Run the backtest again instead.

- **Before 2026-09-16:** the curve carried an open trade at zero, so its drawdown, Sharpe and Sortino measured how much money was in use, not losses.
- **Before 2026-09-30:** open trades were valued at cost, in sizing and on the curve.
- **Before the modeled order book (October 2026):** every trade filled at one candle price, in any size.
- **Before 2026-12-16:** about two thirds of the pairs were ones the bot no longer buys ([why](per-category-k.md#do-not-reuse-a-table-measured-before-2026-12-16)).
- **Before 2026-12-23:** pairs were ranked by what a win earns. `--rank-by win-profit` still does that.

## The equity curve is a portfolio value (DR-61)

**`backtester._build_equity_curve` counts the cash plus the value of every open trade, never the cash alone.** Cash alone makes the curve dive at each purchase and recover at each payout, whether the trade won or lost. The page's drawdown, Sharpe and Sortino all come from this curve, so each would report money in use as a loss.

- **Fees are a loss on the day they are charged.** They are never part of a trade's value, because they buy nothing that can be sold.
- **A trade's steps add up to its profit.** So the curve ends at the starting balance plus every trade's profit, however open trades are valued. This holds only while every trade pays out inside the window, which settled markets guarantee.
- **The curve opens one day before the start date, at the untouched starting balance (DR-03).** Keep that row. Without it, a trade bought on the first day has its fee inside the starting point, and the drawdown and return miss it.
- **Do not merge the curve with the sizing accounts.** `_simulate_at_discount` keeps its own cash and portfolio value to size each checkpoint. The curve only reports. The two read the same valuation, one at the checkpoint and one at the day's end.
- **An add-on** is sized on that same portfolio value. Its held stake is the pair's open trades at that valuation plus the fees paid for them, which the value has already lost.

## Open trades are valued at market

**Each open leg counts at the latest usable ask of the side it holds:** a YES leg at the YES ask, a NO leg at the NO ask. Live values a held pair by the same rule (`scanner._held_leg_worth`).

- **When:** at the end of each UTC day for the curve, at the checkpoint for sizing.
- **Once its market has paid out,** a leg counts at its payout ($1 or $0 a contract).
- **Before its side has had any usable ask,** it counts at the price it paid.
- **A usable ask** is above $0 and below $1 (`backtester._usable_ask`). A NO ask must also be below $0.99 (`config.CANDLE_NO_ASK_CEILING`), because a candle stores a NO ask as 1 less the YES bid, held at 0.99, so 0.99 is also what an empty book reads as.
- **An unusable quote does not move the value.** The side keeps its last usable ask, so a nearly won leg is not marked back down to its cost.
- **A trade with no quotes** (its markets have no candles) is valued at its cost.

**One definition.** `_open_value` values a trade at a checkpoint and `_open_value_path` at each day's end. The curve, the page's lines by trade type and the T-bill rule all read them. Never value an open trade another way. Guard test: `tests/test_strategy.py::TestTimeSeriesKellyParity::test_ast_open_trades_are_valued_through_one_definition`.

**Known limits:**

- **A quote has no age limit here.** A leg that stops trading keeps its last ask until it pays out, so the curve shows a flat line and then a jump. A nearly won leg whose book has emptied stays below $1 in the same way. A DEBUG line counts the legs valued on a quote more than 7 days old. (Buying and selling do have [an age limit](../run-commands.md#backtest-flags-that-shape-the-run).)
- **The ask overstates what a leg would sell for,** by the spread.
- **A real NO ask of $0.99 is not used,** since it cannot be told from an empty book.
- **Candles end one day after a market's close.** A leg that pays out later keeps its last usable ask until then.
- **A swing inside one day is not seen.**

## The modeled order book

Kalshi keeps no historical order books, only hourly candles. So the backtest builds a likely book for each trade and sizes the trade over it **with the live bot's own code** (`scanner._enrich_pair`, then `strategy.compute_trade`). The live limits all apply, and a trade pays the average price over the levels it takes.

### Where the depth comes from

```bash
python3 -m kalshi_betting.depth_model snapshot
```

- **A snapshot** saves the live order books of up to 2,000 open markets (`DEPTH_SNAPSHOT_MARKETS`), combo markets left out, under `backtest_cache/depth_snapshots/`. It only reads from Kalshi.
- **The table** (`depth_model.fit`) uses every saved snapshot. For each group of 24-hour volume and best-bid price, it holds the median number of contracts resting within each distance of the best bid, from 0 to 20 cents.
- **A group with fewer than 20 books' sides** (`DEPTH_MODEL_MIN_LADDERS`) reads the figure for its volume at any price, then the figure for all markets.
- **One table serves buying and selling,** because buying YES takes NO bids and selling YES takes YES bids.
- **The book at a checkpoint** (`LegQuotes.book_at`) combines the table, the market's own 24-hour volume then and its candle's quotes, so its best price is the quote the pair was found at.

No live module may import `depth_model`. Guard test: `tests/test_strategy.py::TestTimeSeriesKellyParity::test_ast_no_live_module_imports_the_depth_model`.

### Buying over the book

- **`BacktestTrade.fill_price_a` and `fill_price_b`** record the average paid. `_paid_prices` is the only reader of what a trade paid.
- **Some steps still read the candle quotes, not the book:** finding a pair, the Kelly test for each Monday (at the price of one contract pair), the `k̂` measurement and the page's entry-price groups.
- **The volume cap:** a buy takes at most 10% (`BACKTEST_MAX_VOLUME_SHARE`) of the contracts each market traded in the next 24 hours. This reads hours a live run cannot see, and only ever makes a trade smaller. A market whose later volume cannot be read is not capped. `--max-volume-share` or `--no-volume-cap` changes it for one run.

**Log lines that count what the book changed** (none is logged at zero):

- **`Trades refused when their book was walked (<reason>)`:** the book held no trade.
- **`Trades skipped with no cash left for one contract pair`:** the cash caused the skip, not the book. A run with no depth data skips the same pair without counting it.
- **`Trades sized at the top of the book (no depth data)`:** there was no table, or one of the two markets had no volume data.
- **`Fills cut to 10% of the next day's volume`**, **`Sales held back by the volume cap`** and **`Kelly trims cut or held back by the volume cap`**.

**With no depth data,** a trade fills at the candle prices, in any size. The page's Fills line counts these trades, and is red when the run had no table at all. Treat such a run's sizes as too large.

### Selling over the book

- **A sale takes the modeled bids,** starting from the bid of the side held, at the checkpoint and at each daily check before it (`TAKE_PROFIT_HOLD_DAYS`). Each check uses its own 24-hour volume.
- **A position larger than the bids at any one check is not sold that Monday.** It is looked at again the next Monday.
- **With no table, no volume data at the check, or a bid below 1 cent or above 99 cents,** the sale takes that one bid in any size.
- **At the checkpoint the volume cap applies to sales too.** A position larger than the cap is not sold there. A trim larger than the cap is cut or held back.

### Settings it refuses

The backtest builds a `LiveSettings`, so it needs what a live run needs: `k` above 0 and at most 1, and size caps in steps of 5% (`SIZE_CAP_STEP`). `--interval-discount 0` exits 2.

### Known limits of the modeled book

- **It is typical depth for a market like it,** not that day's real book.
- **The table does not vary with the time of day or the time to close.**
- **A snapshot is a thin sample.** Take more of them, near Monday 09:00 Pacific when the backtest buys, to fit it better.
- **A candle dropped for a missing price loses its hour's volume.**
- **When the start date is a Monday,** that first Monday sees only the hours since midnight UTC, about 16 hours of volume, because the candles start there.

## Sharing one simulation between size caps

**Two size caps may share one simulation only at or above both the peak Kelly share and `cap_free_from`** (`backtester._sharing_floor`). The peak is the largest share Kelly asks for on any candidate. Over a modeled book the cap also sets how deep the book is averaged, up to a cap of `1 − k` (the smallest k, with a table of them). So a cap between the peak and that point can still buy something different. A run at another weighting has [one limit for both](backtest-sweeps.md#a-run-at-another-weighting).

- **A higher cap can give a smaller trade, or none.** The deeper average can fail a check that the shallower one passes.
- **`cap_free_from` is worked out from the candidates, never from the trades made,** because which trades are made depends on the cap. A run that trims held pairs reads it from its own trims as well.
- **Guard test:** `tests/test_backtester.py::TestCapSweepSharesFromCapFreeFrom`. It fails if only the peak is used.

## Sharpe and Sortino subtract the T-bill yield

Every Sharpe and Sortino on the Backtest page subtracts the yield of the latest 8-week Treasury bill auction on or before each day. The Portfolio tab uses the same two functions on the account's own days, and charges the yield on [its own count of the share in positions](../key-patterns/live-defaults-and-dashboard.md).

- **Only the money in open trades is charged** (`dashboard._rf_hurdle`). The backtest books idle cash at 0%, and that cash is taken to earn the yield. Charging the whole balance would charge every idle day the full rate and turn the ratios of a mostly idle account sharply negative.
- **How a day is charged:** that day's yield times the share of the portfolio in open trades at the previous close. A trade is charged for each night it is held, and a same-day trade nothing. A day after the portfolio's value fell to zero or below is charged nothing.
- **"In open trades" means what the curve carries, without fees.** The share must use the very value the portfolio holds. Counting fees would charge them twice and could push the share above 100%.
- **A category or tag view can be charged on more than 100%** of its own curve, where its trades were paid for by another view's winnings. The extra counts as borrowing.
- **The S&P 500 row is fully invested** and is charged the whole yield (`_rf_hurdle_invested`), over 252 trading days a year. The strategy's own curve uses 365 (DR-56).
- **Rates are matched by position, not by date.** Pass an array taken from the same curve as the returns. A pandas Series with dates would align on its index and turn every ratio into "not a number".
- **A curve that never moves reads 0.0** (`_varies`, `FLAT_RETURN_TOLERANCE`). Without this check, a run with no trades would show a huge negative ratio from rounding alone.
- **Rates without trades raise a `TypeError`,** so a caller that forgets them never gets a wrong charge in silence.
- **Pass `risk_free` on at every step.** A dropped one would subtract 0% with no error. Guard test: `tests/test_dashboard.py::TestRiskFreeIsThreaded`. It checks how the argument is spelled, not what the name holds.

**The page's risk-free line** (`_risk_free_html`):

- **Grey:** downloaded in this run, with the average yield and the latest auction. It is also grey when no rates were supplied, and then says 0% is subtracted.
- **Amber:** the download failed, and an earlier one stands in.
- **Red:** neither exists, and every ratio subtracts 0%.

**The download never stops a backtest.** `treasury.load_risk_free_rates` turns every failure into a WARNING, because it runs after hours of work. A saved copy for another bill term, or with a bad date, is not used. If the Treasury's server does not answer, it can take about 4 minutes to give up.

## Capital deployed, read two ways (TS-12)

`dashboard._deployed_on_days` is the one count of money in open trades at cost. Its `include_fees` argument has no default, so each caller must say which it reads.

- **The chart "Capital Deployed Over Time" includes fees,** on purpose: it shows everything a trade cost.
- **The T-bill rule leaves fees out,** and reads a trade with quotes at its market value instead (`_carried_on_days`).
