# The forecast: the chance that a pair pays

How the bot works out a time-series pair's chance of profit, where that figure is read, when there is none, and what can still make it wrong. **Kelly sizes real money on this figure**, so a mistake here changes every stake.

## In this file

- [What the forecast is (DR-78)](#what-the-forecast-is-dr-78)
- [Where the forecast is read](#where-the-forecast-is-read)
- [When there is no forecast](#when-there-is-no-forecast)
- [Crossed books and the limit on Kelly's share](#crossed-books-and-the-limit-on-kellys-share)
- [What still reads the YES-ask gap](#what-still-reads-the-yes-ask-gap)
- [Known limits of the forecast](#known-limits-of-the-forecast)
- [Scoring the forecast in the backtest](#scoring-the-forecast-in-the-backtest)

## What the forecast is (DR-78)

The chance of profit is `1 − k × mid spread`, and never below zero.

- **A midpoint** is halfway between a market's YES ask (the lowest price to buy at) and its YES bid (the highest price to sell at).
- **The mid spread** is the later market's midpoint minus the earlier one's. It is the market's own chance that the event first happens between the two deadlines, which is the one result that loses.
- **k** is the share of that chance the bot believes. [overview.md](../overview.md#time-series-pairs) says where a run's k comes from.

An example: the earlier market has a YES bid of $0.18 and ask of $0.22, and the later one a bid of $0.56 and ask of $0.64. The midpoints are $0.20 and $0.60, so the mid spread is 0.40. At a k of 0.80 the chance of profit is `1 − 0.80 × 0.40`, which is 68%.

**Why midpoints and not asks:** the gap between the two YES asks (0.42 here) also holds half the later book's width less half the earlier book's. That is the cost of trading, not a view of the odds. On 154 settled ladders the mid spread forecast better than the ask gap in 93% of random resamples.

- **One definition each:** `config.time_series_mid_spread` works out the mid spread, and `config.time_series_profit_prob` turns it into the chance. Live sizing, the backtest and the dashboard all call them. Never write either formula again elsewhere.
- **Never forecast on the prices paid, or on the ask gap.** The prices an order pays change its cost, its fees and what it can win. They do not change the odds, so the chance is the same at every order size.
- **k̂ is measured on the same quantity:** `backtester._interval_calibration` divides how often the event really fell in between by the average mid spread, so `k̂` and k can be compared directly. Figures measured on the ask gap cannot be compared with these.

## Where the forecast is read

- **Live purchases:** `scanner._enrich_pair` writes `CandidatePair.mid_spread` from the best prices of both order books. `strategy._kelly_p_at` reads it through `scanner.pair_mid_spread`.
- **Live trims:** `config.held_pair_kelly_prob` gives a held pair's chance from the same mid spread. See [selling-and-rebalancing.md](../key-patterns/selling-and-rebalancing.md).
- **The backtest:** its Kelly test reads the four hourly quotes of the day it is pricing. `backtester._candidate_pair` puts the same mid spread on the pair the live sizer then sizes.
- **Each pair's k** comes from `config.pair_interval_discount` on every path: the run's k, a per-category table ([per-category-k.md](per-category-k.md)), K by days, or model mode. In model mode k is set so that the result is the model's chance, held between 0.001 and 0.999.
- **The log:** each sized trade's `Trade computed` line shows the chance and the mid spread, such as `p=0.68 (mid spread 0.400)`.

Tests guard this: `tests/test_strategy.py::TestForecastReadsTheMidSpread` and `tests/test_backtester.py::TestKellyGateReadsTheMidSpread`. Swapping two of the four quotes can leave the value unchanged, so `test_ast_the_forecast_reads_the_midpoint_spread` checks the source too.

## When there is no forecast

**A pair without a usable mid spread is refused, never priced.** The formula stops at zero spread, so a missing or negative one would read as a bet that cannot lose.

- **Usable means** a finite number above `config.PRICE_EPSILON` (`scanner.pair_mid_spread` returns `None` for anything else).
- **A new pair logs** `No forecast for <pair>: no usable mid spread — skipping`.
- **An add-on logs** `Not adding to held pair <pair>: no forecast (no usable mid spread)`.
- **No YES bid on the earlier market:** the bid counts as $0, which lowers that midpoint, widens the spread and lowers the chance. That is the cautious direction.
- **No YES ask on the later market:** enrichment refuses the pair, because nothing prices the in-between chance.

## Crossed books and the limit on Kelly's share

A book is crossed when a market's YES ask is below its own YES bid. Its midpoint is then wrong, and the forecast with it.

- **The limit that depends on this:** while neither book is crossed, Kelly's share of the portfolio value stays below `1 − k`. `config.max_kelly_fraction` relies on that when it decides how deep into a book to price a pair.
- **Live:** `scanner._enrich_pair` refuses a pair when either book is crossed, and logs `Pair <pair> dropped: the earlier contract's YES ask ... sits below its own YES bid ... — a crossed book`, or the same for the later contract. Keep both checks.
- **Backtest:** the Kelly test skips that day and tries the next Monday. The count is on the line `Time-series Mondays skipped because a market's YES ask sat below its own YES bid (a crossed book)`. Keep this check too.
- **Where the limit does not hold:** a per-category table can hold a k of 0, which makes the chance 100%, and model mode has no such limit. Only the per-trade cap limits the size there, and a cap of 100% (`config.BUDGET_FRACTION`'s own value) is no limit at all.

## What still reads the YES-ask gap

The entry rules decide which pairs are looked at, and they read the gap between the two YES asks, `pB − pA`. The forecast decides how much to stake. Do not move the entry rules to midpoints without measuring the change.

- The gap must be above zero, and inside the run's floor and ceiling.
- The floor also sets the most the two asks paid may add up to.
- The contest for a group's best pair uses it, while "Pair choice" is at "Widest gap".

The fee test reads neither: it checks the two prices paid, `1 − pA − nB`, against the fee. See [pair-finding.md](../key-patterns/pair-finding.md).

## Known limits of the forecast

- **A tiny order can move a large stake (open; the owner has not decided).** The forecast reads the best price on each side of both books, however little rests there. Two of those four prices are ones neither leg buys at. In a test on a made-up $10,000 account (k 0.70, a 15% per-trade cap, no entry floors), 0.01 of a contract resting at $0.44 turned no trade into a stake of $1,490.14. On the recorded real books tested, the chance moved by less than 0.09.
- **The last check does not catch it:** `scanner.validate_pair_price` reads the books again just before the orders, but never tests the mid spread, the chance or the earlier market's YES bid. Two fixes are possible: read the first price with at least one whole contract behind it, or test the forecast again there.
- **Model mode is less exposed:** the chance is the model's own. A pair gets no score, so no trade, when one of its four best asks or its mid spread is more than 2 cents from the hourly quotes the model read (`config.quotes_held`).
- **The best price is not the whole order's price:** the mid spread is read at the top of each book, while a large order fills deeper. Costs and fees do follow the deeper prices.
- **The backtest can read up to half a cent lower:** its hourly NO asks are held between $0.01 and $0.99, so its mid spread can be up to $0.005 below the live one.
- **k was not re-tuned for midpoints:** on a 365-day backtest from before the one-series rule was tightened, `k̂` read about 0.04 higher on midpoints than on ask gaps. At the same k, a pair whose later book is the wider one gets a higher chance than it would on the ask gap.
- **k̂ counts crossed Mondays:** `_find_entry` still records one as a qualifying Monday, and `k̂` measures it, though the Kelly test never trades it. Its mid spread can be zero or negative.

## Scoring the forecast in the backtest

`k̂` compares averages only, so a forecast can be right on average and wrong pair by pair. Two scores check each pair on its own. They are only reported: nothing is sized on them.

- **What is scored:** the forecast chance that the event falls in between, `k × mid spread`, against what happened. `backtester._in_between_forecast` holds it between 0.001 and 0.999 (`config.FORECAST_SCORE_PROB_FLOOR`), because the log loss cannot take 0 or 1.
- **Brier score:** the average squared error. Lower is better, 0 is perfect, and always saying 50% scores 0.25.
- **Log loss:** it punishes a confident miss far more. Lower is better.
- **Which pairs:** the ones `k̂` is measured on, which is every qualifying pair in the band, before the Kelly test. So the pairs scored do not change with k, but the scores do.
- **Where to see them:** the cards "Brier score (k × mid)" and "Log loss (k × mid)" on the backtest page. They follow the band, entry floors, category, tag and k chosen in the filter bar.
- **Not the same as "Brier Score" and "Log Loss" in the Calibration Analysis section:** those score the mid spread itself, without k, and only over the trades made. For a model replay they score the model's own forecasts.
