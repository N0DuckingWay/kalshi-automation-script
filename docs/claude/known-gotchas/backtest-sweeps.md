# The backtest's sweeps: k and k-hat, bands, size caps, the filter bar and the saved run

How one backtest measures `k`, simulates every setting the Backtest page offers, and hands the results to the page. Nothing here changes a live order, but a person reads these figures before choosing live settings. What the page looks like is in [the guide](../../guide/backtest.md#reading-the-backtest-page).

## In this file

- [Words used on this page](#words-used-on-this-page)
- [What gives a wrong page or comparison without an error](#what-gives-a-wrong-page-or-comparison-without-an-error)
- [How k-hat is measured](#how-k-hat-is-measured)
- [Label coverage on the page (DR-66)](#label-coverage-on-the-page-dr-66)
- [What makes two runs comparable](#what-makes-two-runs-comparable)
- [What a result knows that a live run could not](#what-a-result-knows-that-a-live-run-could-not)
- [The band sweep: spread bands by k](#the-band-sweep-spread-bands-by-k)
- [The split-half and top-event checks](#the-split-half-and-top-event-checks)
- [The runs with the tier floors off](#the-runs-with-the-tier-floors-off)
- [The size-cap sweep](#the-size-cap-sweep)
- [A run at another weighting](#a-run-at-another-weighting)
- [The other Skip if closing within choices](#the-other-skip-if-closing-within-choices)
- [Per-category k's results in the sweep](#per-category-ks-results-in-the-sweep)
- [The filter bar](#the-filter-bar)
- [The filter bar and the Trading tab](#the-filter-bar-and-the-trading-tab)
- [The Scenario Explorer](#the-scenario-explorer)
- [The live rule on the page and in the log](#the-live-rule-on-the-page-and-in-the-log)
- [Chunks wait on disk while the page is built](#chunks-wait-on-disk-while-the-page-is-built)
- [Adding a field to the saved sweep](#adding-a-field-to-the-saved-sweep)
- [Adding a sweep dimension or a filter-bar menu](#adding-a-sweep-dimension-or-a-filter-bar-menu)

## Words used on this page

- **k (the interval discount):** the share of the market's in-between chance that the bot believes. The chance of profit is `1 − k × mid spread` (DR-78, see [the forecast](forecast.md)).
- **k̂ (k-hat):** the same share as history measured it.
- **Spread band:** the lowest and highest price gap a pair may have, such as 0.20 to 0.80.
- **Tier floors:** a least gap that also depends on the days between the two deadlines. A band's floor and the tier floor both apply, so the higher one counts.
- **Sweep:** many simulations over one set of candidate pairs, each with one setting changed. `backtester.BacktestSweep` is the object that holds them all.
- **Primary:** the run's own scenario, which the page opens on. Its band is `config.BACKTEST_DEFAULT_SPREAD_BAND` (0 to 1), its tier floors are on, it has no size cap (`config.BUDGET_FRACTION`, 1.0) and its `k` is `config.TIME_SERIES_INTERVAL_PROB_DISCOUNT` (0.80), unless a flag says otherwise.
- **Eager and lazy:** an eager run is simulated during the backtest. A lazy one is simulated only when the page build reads it.
- **Family, cell and chunk** are defined [on the selling and rebalancing page](backtest-selling-and-rebalancing.md#words-used-here).

## What gives a wrong page or comparison without an error

- **An old `k̂` beside a new one.** Two changes moved what is measured ([details](#do-not-compare-k-hat-with-one-measured-earlier)).
- **A field left out where a `BacktestSweep` is built.** Every field has a default, so the page says "not measured" or "not recorded" where it should warn ([details](#adding-a-field-to-the-saved-sweep)).
- **A changed saved class with the old format tag.** An older `backtest_sweep.pkl.gz` then loads and is misread.
- **A run at one setting reused for another.** Runs may be shared only by the rules under [the size-cap sweep](#one-simulation-may-stand-for-several-caps) and [the Rebalance family](backtest-selling-and-rebalancing.md#when-one-run-stands-for-several-settings).
- **An empty half read as a 0% return.** Read the entry counts beside it ([details](#the-split-half-and-top-event-checks)).
- **Two curves that end on different days.** Their return, Sharpe and Sortino then cover different spans ([details](#what-makes-two-runs-comparable)).
- **A category or tag left out, read as a run without it.** It is only what the rest added to the same run ([details](#the-filter-bar)).
- **A new entry rule that reads the spread band.** The other bands scan only pairs that entered at the widest one, so such a rule would lose pairs ([details](#the-band-sweep-spread-bands-by-k)).
- **A test that patches `config` where `backtester` holds its own copy.** The patch does nothing, and the test passes for the wrong reason. Patch `backtester`'s name.
- More causes, in the menus and the saved run, are [on the selling and rebalancing page](backtest-selling-and-rebalancing.md#what-gives-a-wrong-page-without-an-error).

## How k-hat is measured

`k̂` is the share of pairs that settled between their two deadlines, divided by their mean mid spread. `backtester._interval_calibration` measures it, and `_calibration_bucket` is the one place that does the division. It comes pooled, and for deadlines 0 to 7, 8 to 15 and 16 to 31 days apart. No group crosses a tier.

**It is a recommendation only.** No backtest code writes `config.py` or the saved live defaults, and no module on the live trading path may import `backtester` or `dashboard`. (The Portfolio tab's `live_portfolio.py` imports `dashboard` for its ratio functions. It only reads, and no trading module imports it.) A live run's `k` comes from its saved settings.

### Rules for the measurement

- **Measure every candidate, before the Kelly test.** Kelly depends on `k`, so filtering by it would remove exactly the pairs that show a wrong `k`, and the wrong `k` would confirm itself.
- **Measure each pair at its first qualifying Monday,** never at the Monday it was traded on. The trading Monday depends on `k` too.
- **So there is one measurement per spread band and tier setting,** never one per `k` or size cap. Keep it off `SweepPoint`: thirteen copies of one measurement could disagree.
- **It describes pairs that passed the entry rules.** That is meant, because the live sizer sees the same kind of pair. It is not the chance for all pairs on Kalshi.
- **Impossible settlements are left out** (earlier YES with later NO). Two counts of them exist. The simulation's WARNING counts after the Kelly test, and the calibration's INFO line before it, so the second is usually larger. Neither is wrong. The causes are under [the impossible settlement](time-series-pairing.md#the-impossible-settlement-and-its-warning) (DR-72).
- **No value is "—" or `None`, never 0.** `k̂` is unknown when the mean mid spread is not above 0, which only crossed quotes on the earlier market can cause.
- **It looks back over the whole window.** The pairs it measures are the pairs the same run trades, so a run at `k = k̂` is not a test on unseen data. Only [per-category k's day-by-day tables](per-category-k.md#how-the-backtest-builds-its-tables) and the [K by days](pair-choice-and-k-by-days.md#how-the-backtest-measures-k-by-days) comparison handle time in another way.

### Do not compare k-hat with one measured earlier

- **Before 2026-10-07** it was divided by the gap between the two YES asks, not by the mid spread (DR-78).
- **Before 2026-12-16** it included pairs that rule SW-03 now refuses as one question listed twice. On the settled markets since 2024-01-01 (without combo markets) that rule cut the backtest from 7,510 pairs to 2,359, so an older `k̂` or return partly describes pairs the bot no longer buys ([more](per-category-k.md#do-not-reuse-a-table-measured-before-2026-12-16)). The figures quoted in the comment on `config.TIME_SERIES_SAME_EVENT_LADDERS` are older than both changes.
- **At another "Skip if closing within" or entry setting** it is measured on other pairs, because `k̂` is measured on the pairs that pass those rules.

### What the log says about k-hat

- **A table each run,** also with `--no-sweep`: one row per group and a pooled row, then `Configured k = … | pooled empirical k_hat = …`. The configured `k` on that line is `config.py`'s, even when the run used another. Only the primary band with tier floors on is logged.
- **Nothing to measure still logs a line:** `Interval-discount calibration: no time-series candidate entry with a readable settlement in this window — empirical k_hat is not measurable`. It also appears when candidates exist but none settled yes or no on both markets.

### Reading k-hat on the page

- **`k̂ − k` above 0 is red:** the event fell in between more often than the sizer assumed, so trades were sized too big. The one definition is `dashboard._khat_delta_value`. A negative value is green on a card and blue on the heatmap.
- **The 95% range counts each event once** (`config.KHAT_CONFIDENCE_LEVEL`), because the steps of one ladder settle together. It reads "95% CI: —" when `k̂` is unknown, when there are fewer than two events, or when none settled in between.
- **One question listed as several events still counts as several,** so the range can be too narrow.
- **A tier-off table labels each group with the band's own floor.** A floor of 0 reads "—".
- **A card matches a bar of the `k̂` chart** only when the ticks leave exactly one group. Several kept tags are pooled in the card and have no bar.
- **A band with no measurement reads "not recorded",** never "none measured".
- **Two scores of the forecast** (Brier score and log loss) sit beside `k̂`. See [scoring the forecast](forecast.md#scoring-the-forecast-in-the-backtest).

### The single observations

`IntervalCalibration.observations` holds one `CalibrationObservation` per measured pair. The page's `k̂` by category and tag, per-category k and K by days all read them.

- **`observations` is empty by default.** Compare `len(observations)` with `pooled.n` to tell "not carried" from "no candidates".
- **Its own fields are required** (event, category, dates), as with the label counts (DR-71). A forgotten one would file a pair under a category no market has, or on the wrong day.
- **Keep it to text, numbers and dates.** One calibration per band lives through every simulation, so a market record in it would hold the downloaded markets in memory (TS-07).
- **`known_on`, the UTC day both markets had settled, errs late, never early.** A market that settles on a Sunday evening in Los Angeles is dated Monday, so Monday's table leaves it out. A pair with no readable day counts in `k̂` but in no per-category table.

### Setting k for one run

`--interval-discount K` sets the run's `k`. It must be above 0 and at most 1, or the command exits 2. `--no-sweep` skips the other values of `k`.

Keep `config.time_series_profit_prob`'s default at `k=None`, looked up at the call. A number as the default would be fixed when Python loads the module, so a patched constant would be ignored.

## Label coverage on the page (DR-66)

When fewer than half the markets carry an outcome label, different strikes are taken for one question and every result describes another strategy. The run counts the labels, and the page must show the count. [The guide](../../guide/backtest.md#label-coverage) says how to repair it.

- **Three states:** "not measured for this run", "no eligible markets to census", or the counts. The share is undefined with no markets, so never print 0%.
- **A healthy run shows the figure too.** A missing warning must never be the only sign, because it looks the same as a missing check.
- **The verdict is the carried `below_floor` flag.** Never work it out again, or the log's WARNING and the page's banner could disagree. The limit is `config.BACKTEST_OUTCOME_LABEL_WARN_FRACTION`, 50%.
- **Below the limit:** a red line at the top, a red banner in the Interval Discount section, and a changed color and label on the `k̂` cards, so a screenshot of the cards alone still carries the caveat.
- **The counts travel with the pairs found** (DR-66b), as `label_coverage` on what `backtester._prepare_candidates` returns. When the window holds no Monday that function returns `None`: nothing was downloaded or counted, and the page says "not measured for this run". Test for `None` before reading anything off it.

## What makes two runs comparable

**A different setting needs its own simulation.** Candidates compete for the same cash and the same ladders, so a new `k`, band or cap changes which trades happen. Never re-score one run's trades to stand for another setting. The one download and the entry passes are shared, and each setting is then simulated from the starting balance.

Compare two results only when these agree:

- **The same pairs.** `--same-event-ladders` changes which pairs exist (DR-73), and so do a changed pairing rule and new market data. The page's header says when the run's ladder setting differs from `config.py`'s, because its pairs are then not the live bot's.
- **The same last day.** Every curve runs to today in UTC, so ratios drift from day to day with no change in the code. Quote the window or the number of days beside a Sharpe or Sortino ratio, and say which of the two it is. A lazy run is pinned to the last day of its eager twin (`_curve_end_date`, `end_dates`), so a page read after midnight still compares like with like. An eager run that crosses 00:00 UTC can end two of its cells on different days.
- **The same first day.** The curve opens one day before the start date at the untouched balance (DR-03, see [the equity curve](backtest-valuation.md#the-equity-curve-is-a-portfolio-value-dr-61)). The S&P 500 download starts the same day.
- **The same day count.** The strategy's ratios use 365 days a year, because its curve has a row for each calendar day. The S&P 500 row uses 252 trading days (DR-56).
- **The same ranking of pairs** (`--rank-by`). It travels with every family. See [how the backtest ranks pairs](pair-choice-and-k-by-days.md#how-the-backtest-ranks-pairs).
- **The same starting balance.** Without `--balance` a run starts from what the account is worth at that moment, so two plain runs differ. A larger balance does not simply scale the result, because contracts are whole and a large trade walks deeper into the modeled book. Give `--balance` to both.
- **The same entry and fill settings:** "Skip if closing within", `--max-horizon-days`, the scheduled-close switch, the old-quote limit, the volume cap, and the saved order-book snapshots the depth table is built from. The sweep records all but the horizon.
- **The same saved live settings,** for the results made from them: Per-category k, the models, K by days and the side-by-side rankings.
- **The same valuation and fills.** [Older results](backtest-valuation.md#which-old-results-can-be-compared) used others.

**A Sortino of exactly 0.00 means the curve has no losing day,** not that the result is flat.

**The run's own `k`, band and cap are always on the grids exactly.** `--interval-discount 0.62` adds a column of its own. The primary is the same object as its cell in the grid, never a copy, so the two cannot differ.

**Which run a log line is about.** Each simulation's line names its `k`, band, tier setting, population and cap, so a reader can tell the runs apart (TS-21): `Backtest complete at k=0.800, band …, all, cap 35%: N trades, M profitable`. The cap is left out at the run's default. Lazy size-cap runs log at DEBUG, their impossible-settlement WARNING included, because the eager run has already said it and repeats would flood the log (TS-02).

**A window with no Monday checkpoint** gives one empty point and no family. The settings are still recorded, so the page can say what was asked.

## What a result knows that a live run could not

- **`k̂`, the split date and the single most profitable event** come from the whole window.
- **The ranking of each day's pairs** reads the recorded close of a market with no scheduled one, and most have none. A pair that lost early then looks like a quick payout ([more](backtest-entries.md#what-to-expect-from-it)).
- **The modeled order book** comes from snapshots of recent books, not from books of the simulated day ([more](backtest-valuation.md#known-limits-of-the-modeled-book)).
- **The volume cap** reads trading after the purchase, and selling or "Rebalance until" with a minimum of days can read a recorded close. See [where the backtest differs from a live run](backtest-selling-and-rebalancing.md#where-the-backtest-differs-from-a-live-run).
- **Per-category k's first Mondays** read a table of the whole run ([why](per-category-k.md#how-the-backtest-builds-its-tables)).
- **Only settled markets are paired.** Near the end of the data, a pair whose later deadline has not passed is there only if its event happened early ([more](pair-choice-and-k-by-days.md#how-the-backtest-measures-k-by-days)).

"Skip if closing within" does not look ahead. It never reads the recorded close.

## The band sweep: spread bands by k

The band sweep simulates 36 spread bands (`config.SPREAD_BAND_SWEEP_FLOORS` by `SPREAD_BAND_SWEEP_CEILINGS`) at 13 values of `k` (`INTERVAL_DISCOUNT_SWEEP`, 0.40 to 1.00), which is 468 cells. `backtest.py` runs it unless `--no-band-sweep` is given. In `run_backtest_sweep` itself this sweep and every other family default to off.

- **Only the widest band (0 to 1) scans every pair.** The other bands scan again only the pairs that entered there. The result is exact, because a narrower band only removes Mondays: its floor is higher, and its limits on the price sum and the gap are lower.
- **A new entry rule must keep that true.** If `_find_entry` reads the band in any other way, a pair could enter a narrow band and not the wide one, and it would be lost with no error. Guard test: `tests/test_backtester.py::TestBandSweepPhaseOneSubset`.
- **Match pairs without regard to leg order.** A ladder's legs can be swapped by the entry pass.
- **Every entry list that needs quotes joins the one `_attach_leg_quotes` call.** The candles and the pair list are deleted before the first simulation to free memory, so a later list would get no quotes. A second sweep over the same `_Candidates` raises `AttributeError`.
- **Four populations per cell:** all, time-series, ladders (both markets in one event) and cross-event. Each is its own simulation from the starting balance, not a slice. "All" and "time-series" hold the same pairs today, because the backtest buys nothing else.
- **`_simulate_at_discount` refuses a population name it does not know,** so a typing error cannot mislabel a run.
- **Memory:** a kept curve takes about 138 KB over 2,460 days. A band sweep from 2020-01-01 kept 1,872 curves, about 258 MB, and the runs with tier floors off added 936, about 129 MB (measured 2026-09-23 and 2026-09-26). It grows with the days in the window, not with the pairs.
- **In a test,** patch `backtester._prepare_candidates` to run `run_backtest_sweep` on made-up pairs. Pass `same_event_ladders=` as an argument, because patching `config.TIME_SERIES_SAME_EVENT_LADDERS` changes nothing in `backtester`.

## The split-half and top-event checks

Both run for the "all" and "time-series" points of the band sweep, at the run's own "Skip if closing within". They exist because the best of 468 cells looks better than it is.

**The split-half check** simulates each half of the window alone from the starting balance. [Which half a pair is in](backtest-entries.md#the-split-half-check) is described with the entry rules.

- **One split date serves every cell:** the middle first-Monday of the primary band's pairs, or the lower of the two middle ones (`median_low`). So the cells compare the same two periods.
- **An empty half returns 0.0, which is not a measurement.** Read `h1_entries` and `h2_entries`. The page prints "—" and leaves the cell out of its rank correlation.
- **When it happens:** the first half is empty when at least half of the primary band's pairs share the earliest Monday. Another band's half is empty when all its pairs fall on one side.
- **Only the primary band warns:** `Split-half check: split date … leaves H1 empty; the split-half check is not measurable for this window`. The other bands go blank with no log line.

**The top-event check** finds the event that earned most and simulates again without it (`_ex_top_event`). It never subtracts the profit, because the other trades would have been sized differently. It is `None` when nothing traded.

## The runs with the tier floors off

The page's "Tier floors: off" view shows each band with its own floor as the only one. `run_backtest_sweep(tier_off_sweep=True)` makes these runs. The command line turns them on with the band sweep, and only `--no-band-sweep` drops them. Asking for them without the band sweep is a `ValueError` before any download.

- **What changes:** the gap must reach the band's floor only (`pB − pA ≥ floor`), and the price sum must stay at or under `1 − floor`. The gap must still be above 0, and the 31-day limit, the band's ceiling, the fee check and Kelly stay as they are.
- **What it means at a floor of 0:** the run buys gaps smaller than any the tiers allow, where the `k` in use was not tuned. Read those results with care.
- **Only 18 of the 36 bands are simulated again,** those with a floor of 0, 0.20 or 0.25 (`backtester._tier_floors_bind`). At 0.20 and 0.25 only pairs 16 to 31 days apart can differ. In the other 18 the tiers never raise the floor, so their tier-on run is also their tier-off run.
- **They have an entry pass of their own.** Never start from the tier-on list: a pair that the tiers refuse at every band can still enter with them off.
- **Never mix the two settings.** Each point carries `tier_floors`, each setting has its own size-cap sweep (`cap_sweep`, `tier_off_cap_sweep`), and neither may start from the other's points. The two share the same keys, so a mixed pair would not raise an error.
- **It fails closed.** With no such runs, a band that is not recorded, or one missing band that the tiers bind at, the page has no off view at all (`dashboard._tier_off_binds`). The menu is shut and reads "(not simulated for this run)". A tier-on run is never shown under the off label. Guard test: `tests/test_dashboard.py::TestTierOffGrid`.
- **Log lines:** they begin `Tier floors off`, a completion line adds `with the tier floors off`, and the impossible-settlement WARNING ends `[tier floors off]`. Do not start one with `Spread band` or `Split-half check: split date`, because tests count those.

**The live defaults ship with the tier floors off** (`config.TIME_SERIES_TIER_FLOORS`), but the page opens with them on. The page's live-rule line says what to choose to see the saved live setting.

## The size-cap sweep

The size cap is the largest share of the account one trade may take. The sweep offers 5% to 95% in steps of 5%, no cap (1.0), and the run's own cap: `backtester.SIZE_CAP_SWEEP`, the one named exception to [the constants rule](../key-patterns/code-rules.md). `--no-cap-sweep` drops it.

- **It caps every pair as a live run does:** the smaller of the cap and Kelly's share.
- **The backtest and live runs have separate caps.** The backtest's own is `config.BUDGET_FRACTION`, 1.0 as shipped, which means no cap. A live run uses its saved size cap or `--size-cap`. `strategy.py` never imports `backtester`.
- **A cap must be on the 5% grid** and in (0, 1], or `backtester._resolve_size_cap` refuses it. `None` means `backtester.BUDGET_FRACTION`, read at the call, so a test patches that name.
- **It is lazy.** `CapSweep` simulates one cell (one band and one `k`, every cap) when it is read. It keeps nothing, so reading a cell twice simulates it twice.
- **Read a cell, summarize it and drop it.** Keeping every point would take an estimated 2.5 to 5 GB (about 2.3 KB for a trade and 27 KB for a 370-day curve, measured on made-up records on 2026-09-26).
- **`CapSweep` keeps the candidate pairs and their market records in memory,** a few MB. Nothing else from the download may stay reachable from it (TS-07).

### One simulation may stand for several caps

At a cap above everything Kelly asks for, a higher cap changes nothing, so those caps share one run. The result is exact. The limit is [`_sharing_floor`](backtest-valuation.md#sharing-one-simulation-between-size-caps).

- **The run's own cap returns the eager point itself.**
- **An eager point capped below that limit must never stand in for a larger cap.** The first cap at or above the limit is simulated, and the larger ones share that run.
- **Guard tests:** `tests/test_backtester.py::TestCapSweep::test_every_cap_equals_a_fresh_simulation` and `TestCapSweepSeeding`.

### Rules for the size-cap code

- **`_sim_options` forwards only what differs from the defaults,** because many tests replace the simulator with a function that takes few arguments. `CapSweep` itself always passes the cap. Leaving out a cap equal to `BUDGET_FRACTION` would size at whatever that name holds by the time the page is built.
- **Print a cap with `_cap_percent`, never with `cap * 100`.** Multiplying rounds, so two different caps could print alike in the log (TS-21).
- **A `CapSweep` built by hand without a readable date column is not pinned to a last day.** Its curves run to today.

### What a failed size cap costs

- **A cell with the tier floors on that raises, or a sweep that does not fit the page's grid,** costs every other cap. One WARNING is logged, the page shows the run's own cap only, and the header says `on, but it could not be used`. The Rebalance menu is lost with it.
- **A cell with the tier floors off that raises** costs only the off view's other caps, and the header names that half.

**Log lines:** `Per-trade size cap (backtest): 100% (config.BUDGET_FRACTION); size-cap sweep on` (or `off`), then `Size-cap sweep: N caps (…) x B band(s) x K k, simulated on demand, …`, and the same line starting `Tier floors off: size-cap sweep:`.

## A run at another weighting

`_simulate_at_discount(weighting=...)` sizes each pair by equal risk or maximum Sharpe instead of Kelly. [The sizing notes](../key-patterns/sizing.md#two-other-share-rules-equal-risk-and-maximum-sharpe) give the formulas. `SweepPoint.weighting` and `CapSweep.weighting` record it, and the completion line adds `, weighted by Equal risk` after the size cap. No live run has this setting.

- **It changes how much a pair gets, never which pairs may be bought.** Kelly still decides whether a pair passes on a Monday, and the ranking stays the same. Bigger stakes can still leave too little cash for a later pair.
- **Size caps share a run only from the largest share any pair could get,** at any size of trade (`config.largest_weighted_share`). A bigger trade pays more for each contract pair, and an equal-risk share grows with that cost. Counting only the share at the best price would show a larger cap a smaller cap's trades, with no error.
- **That largest share is both `peak_kelly_fraction` and `cap_free_from`.** Kelly's own limit of `1 − k` plays no part, because each book is read as deep as the pair's own largest share needs.
- **The test for "no cash" must read the same share the book was read for** (`backtester._size_trade`). With Kelly's, a pair whose share is too small for one contract pair would be counted as a lack of cash.
- **Such a run holds each pair until it pays out, at one k.** `_simulate_at_discount` refuses it beside adding, trimming, selling early, a model or a table of k values. Adding and trimming buy or sell toward Kelly's size, and a model or a table gives each pair a k of its own.
- **A `CapSweep` at another weighting takes no ready-made points and runs no split-half or top-event check.** The run's own points, and both checks, size by Kelly. Its cells need `end_dates`.
- **Guard tests:** `tests/test_backtester.py::TestWeighting`. `test_equal_risk_never_shares_a_cap_too_early` fails if the share at the best price is used.

### The other weightings in the saved run

`backtester.WeightSweep` (`BacktestSweep.weight_sweep`) holds the inputs of every scenario at equal risk and at maximum Sharpe: each spread band, tier setting, `k` and size cap. Nothing in it is simulated until `sweep(weighting)` is read, which the page build does (`dashboard._with_weight`). The bar's Weighting menu shows them. `--no-weight-sweep` leaves it out.

- **It holds the run's own lists of pairs, never copies.** A weighting changes how much a pair gets, not which pairs may be bought, so it needs no search of its own. The saved file stores each pair once and hardly grows. Guard test: `tests/test_backtester.py::TestWeightSweep::test_it_holds_the_runs_own_entries`.
- **It never holds Kelly.** The run's own results are Kelly's, so asking the family for Kelly raises `ValueError`.
- **It does not depend on per-category k or K by days.** The run's own results are sized at one `k` whatever is saved for live runs. Those two only size runs of their own.
- **Every cell ends on its eager twin's last day.** `WeightSweep.sweep` refuses a setting when any of its cells has no such day.
- **`--new-models-only` does not read it.** It takes the run's pairs from the other families, which hold the same ones.

**On the page:**

- **A weighting is a word and a closing choice a number of days.** The page's script reads them through separate functions and grids (`weightAt`, `closeAt`), though Python walks both alike. Never merge them.
- **A scenario with no result at a weighting reads "was not simulated by this run".** It must never fall through to Kelly's chunk, which would show Kelly's trades under another name.
- **At another weighting** Rebalance, Sell, the menus that go with them and "Skip if closing within" are shut but keep their values. The two kinds of choice shut each other, because no run combines them. Per-category k "Yes" and Model based trading "Yes" hold Weighting at Kelly.
- **The Trading tab is told nothing there** (`syncBlocked`), and a red note says why. What was picked meanwhile is told once the menu is back on Kelly, also when Per-category k or Model based trading "Yes" puts it there (`keepPicks`, which must run before "Yes" moves any menu). Back at Kelly with nothing picked, nothing is told (`CHOSEN`). Any proposal from the Trading tab, which opening that tab sends, puts the menu on Kelly (`wanted`) and every other menu on that tab's settings, so picks made at another weighting are dropped. Never add Weighting to `SYNC_FIELDS`, `config.LiveSettings` or `defaults_server.py`.
- **After a proposal that could not be drawn, a choice sends the settings the bar shows** (`applyFailed` counts every setting as picked), at another weighting too: one pick there, or either "Yes", sends the bar's `k` and size cap once the menu is on Kelly. The red note there says so before anything is sent (`_WEIGHT_UNSHOWN`), so never let it say that the Trading tab keeps its settings. The menu going back to Kelly alone sends nothing (`CHOSEN`), and the red note stays.
- **A lost weighting costs itself alone,** as a closing choice does, and its option reads "(no results)". With none, the menu is shut on Kelly with a note: "the other weightings were not simulated in this backtest" or "this page has no results for the other weightings; see the log".
- **"Returns by contract weighting" shows every weighting at once** (`_section_weight_returns`, and `renderWeights` in the page's script), whatever the menu says. It follows the band, tier floors, `k`, size cap and ticks, and reads the plain runs only: no rebalancing, no selling, the run's own "Skip if closing within", no per-category k and no model.
- **The graph counts contract pairs, never trades.** A pair's percentage return is the same at any size, so a count of trades would draw nearly the same three bars.
- **A chunk holds no count of pairs.** The script works it out as profit plus stake less slippage, rounded, because a pair that pays is worth one dollar. The three are whole-position dollars and are shipped unrounded, so the count is exact at any size a run can reach. Never work it out from a rounded price or fee per contract, which would move a large position's count. The rule holds for a pair the run neither trimmed, sold nor added to, so never use it on a rebalanced or sold run.
- **The bars, the caption and the line beneath change together, for the latest choice only** (`WEIGH`). A weighting with no result, or nothing to count, draws no bar and is never divided by.
- **Guard tests:** `tests/test_dashboard.py::TestWeightMenu`, `TestWeightScript` and `TestWeightGraph`.

## The other Skip if closing within choices

The run applies one "Skip if closing within" choice to everything, 7 days unless `--buy-min-days-to-close` or `--no-buy-min-days-to-close` says otherwise. `backtester.CloseSweep` holds the entries of the menu's other choices (`config.BUY_MIN_DAYS_TO_CLOSE_CHOICES`: off, 3, 7 and 14 days), so the page can show each. `--no-close-sweep` drops it. [The rule itself](backtest-entries.md#skip-if-closing-within-in-the-backtest) is described with the entry rules.

- **Its results are plain runs:** no rebalancing, no selling, no split-half check, no top-event check, and only all pairs together.
- **The run's own results do not change** with it on or off.
- **On a band sweep, one scan with no minimum serves every choice,** once per tier setting. The rule only removes Mondays and reads no band, so the other scans start from the pairs found there. The run's own scan serves only when its own choice is off. At 7 days it has already dropped a pair whose only good Monday was 5 days before a close, which "3 days" would buy. With `--no-band-sweep` every pair is scanned once for each choice.
- **The choice is an argument (`_close_days`), never a field of `_Candidates`,** so the pair search and the price download stay as the run set them. Only the named callers may pass it (`tests/test_strategy.py::TestTimeSeriesKellyParity::test_ast_only_the_other_choices_and_per_category_k_name_a_close_choice`).
- **Off is 0 in every key, never `None`.** A choice must be a whole number of days, 0 or more, with no repeat. `_resolve_close_choices` refuses anything else before the download. It reads `backtester`'s name, so a test patches that one.
- **Every cell ends on its eager twin's last day.** `CloseSweep.sweep` refuses a cell with no such day, because a plain `CapSweep` would quietly end it on the day it is read.
- **Known limit:** nothing refuses a `k` off the grid. `CloseSweep.sweep` takes no `k`, and the plain `CapSweep` it returns does not check one, so such a cell ends on today.
- **Not measured:** the disk space and time these choices add to a full page.

**On the page:**

- **A choice is shown only when it fits the page's grid:** the same bands and values of `k`, all the grid's caps, and both tier settings when the page has both.
- **One bad choice costs that choice alone,** and its option reads "(no results)". The WARNINGs are `The "Skip if closing within" 3 days results could not be read; the page has none for that choice` and `A simulation for "Skip if closing within" 3 days failed; the page has no results for that choice`.
- **With none of them,** the menu is shut on the run's own choice, with a note: "the other choices were not simulated in this backtest" or "this page has no results for the other choices; see the log".
- **At another choice** Rebalance, Sell and the menus that go with them are shut but keep their values. The `k̂` figures, the Interval Discount section and the Scenario Explorer keep showing the run's own choice.
- **A category or tag that only another choice traded** stays on the exclude menus, with 0 trades at the others.

## Per-category k's results in the sweep

`BacktestSweep.category_k` (`backtester.CategoryKResults`) holds the table of `k`, four runs and two forecast scores. The rules, log lines and the page's section are on [the per-category k page](per-category-k.md#the-four-backtest-runs-and-the-forecast-scores). Two rules belong here.

- **The four runs live on these results alone.** Never put them in `points`, `scenarios` or a lazy family, and never hand them to a check that simulates again at the point's `k`. The `k` stamped on them is the run's own, and it sized none of their pairs.
- **Every count comes from the one `_DayTables`** that built the tables. A second count could disagree with the tables in use.

Its entries come from fixed rules: tier floors off, band 0 to 1, and "Skip if closing within" off. The run reuses another family's list when one holds them, and otherwise scans once more (`Per-category k: scanning every time-series pair at …`). `--no-cap-sweep` does not narrow the four runs, because they were simulated during the run. `category_k` is `None` when the option is off, the window holds no Monday, or no table could be built.

## The filter bar

The filter bar sits at the top of the Backtest page: fifteen menus and two lists of check boxes (`dashboard._filter_bar_html`). The guide says [what each one chooses](../../guide/backtest.md#the-filter-bar). Each scenario it offers is a real simulation.

### What the bar changes, and what it does not

- **It changes** the trade sections, the trade count at the top, and the `k̂` cards and chart.
- **Weighting changes only the trade sections and that count.** Every other section stays on Kelly, but the "Returns by contract weighting" graph, which always shows every weighting.
- **That graph** follows the band, tier floors, `k`, size cap and the ticks, and no other menu.
- **The Interval Discount section** follows only `k` and the size cap. It always shows the primary band with tier floors on.
- **The Scenario Explorer** follows the band, tier floors, `k` and size cap, never a category or tag.
- **Nothing moves** the per-category k table, "Your Live Settings Under Each Pair Ranking" or "K by Days Between Deadlines".
- **The summary line says what the bar reaches on this page** (`dashboard._bar_reach`). It must never claim more, so a section that could not be built changes the sentence.
- **`k̂` depends on the band and the tier floors,** never on `k`, the cap, the weighting, rebalancing or selling.

### Leaving out categories and tags

- **The boxes show a part of a run, not a run without the rest.** The figures are the starting balance plus the profit of the trades kept, as that run booked them (`_build_equity_curve` over the part). A real run without the others would have had more cash and other trades. The summary line says so.
- **A tag here is the first tag Kalshi gives the series.** The page files a trade as a live run does (`historical.series_labels`, `config.trade_filter_for`).
- **Names that differ only in letter case are ticked together,** because a live filter reads them as one.
- **A tag excluded under every category has no box of its own.** The page's live-rule line names the boxes that show it.
- **Python works out every figure but two kinds.** The page's script adds up a mix of several categories and tags, and must give Python's result (`tests/test_dashboard.py::TestMixedSelection`). It also counts the bars of "Returns by contract weighting", and must match the simulator's own counts (`TestWeightGraph`). The words are Python's too.

### Rules for the bar's data

- **Chunk 0 is the run's own scenario.** The build raises if it is not, which costs the bar.
- **Two equal trade lists share a chunk only at the same `k`,** because the Kelly chart is drawn at that `k`. Runs with a `k` for each trade are keyed apart. Keep `k` in the key.
- **Pass `generate_dashboard` the sweep's own primary `k`, or no `interval_discount` at all.** Any other value logs a WARNING, and the Risk section's Kelly chart then does not match the menus.
- **Never hold more than one cell's simulations in memory** (`dashboard._walk_grid`). Each reader keeps only what it makes from the cell.
- **Every curve is cut to the page's last date,** so a cell simulated after midnight adds no day.

### What a failure of the bar costs

- **A chunk or the bar's base data that cannot be built** costs the bar, never the page. A red line stands in its place, and the log has `The page-wide filter could not be built; the dashboard is written without it`.
- **A chunk file that cannot be loaded** puts every menu back to the scenario on screen, and the summary line names the one that failed. Choose it again to retry.
- **A scenario that was never simulated** shows an empty view: "Showing nothing: … was not simulated by this run."
- **A section that cannot follow the bar** shows the run's own figures, with a grey line that says why.

## The filter bar and the Trading tab

Inside the live dashboard, the bar and the Trading tab follow each other. The Trading tab's side is in [the live defaults notes](../key-patterns/live-defaults-and-dashboard.md#what-the-trading-tab-proposes). **The page saves nothing.** A setting is saved only by a confirm button on the Trading tab.

- **Only inside the dashboard.** The page exchanges messages only with the addresses in `config.LIVE_DASHBOARD_ORIGINS`. Opened as a file, it sends and listens to nothing.
- **Only settings the reader picked are sent as shown.** The rest go as the Trading tab has them. There are [two exceptions](backtest-selling-and-rebalancing.md#the-sell-and-rebalance-menus): the Trading tab has sent no settings yet, or the bar could not draw its last proposal. So the page's own "Skip if closing within" is not proposed until someone picks one, unless a proposal could not be drawn.
- **The Scenario Explorer's own menus send nothing.**
- **A proposal from the Trading tab that the bar has shown is not sent back.**
- **What the bar cannot show is named in red,** for example `k 0.62 (not among this page's choices)`. The Trading tab keeps that setting. At another "Skip if closing within" the note names a proposed Rebalance or Sell, which the page shows at the run's own choice only.
- **A choice still loading, or put back, sends nothing.**

A red note reads "The Trading tab is not following this bar" when the choice cannot be a live setting:

- the band, `k` or size cap was not recorded, or `k` or the cap is not above 0;
- the ticks leave no trade of the scenario. Live runs would then trade only categories the backtest had no trade in;
- every tag of a category is ticked while the same name in other letter case keeps one. A live filter cannot leave out the first without the second;
- the server would refuse a name (`dashboard._sync_refused`);
- too many names are ticked (400 of each, `config.DEFAULTS_SERVER_MAX_FILTER_NAMES`), or the link or its form would be too long (`TRADING_QUERY_MAX_BYTES`, `_sync_max_form_bytes`).

The proposal's note names the backtest it came from, and says when that run's ladder setting differs from `config.py`'s. The names behind the Trading tab's menus are in `backtest_filter_names.json`, written with the page. A page built by much older code sends settings the server no longer takes (`defaults_server._RETIRED_FIELDS`). Rebuild it.

## The Scenario Explorer

The Scenario Explorer is the heatmap of every band and `k`, with tables and a curve for the cell chosen. [The guide](../../guide/backtest.md#the-scenario-explorer) describes it, and says why nobody should pick its single best cell. It needs the band sweep: with `--no-band-sweep` it shows a line that says so.

- **The banner above it is there to stop a best-cell choice.** For time-series pairs it gives the share of cells with a positive return, and the rank correlation between the two halves, over the cells whose two halves both had candidate pairs (a half with candidates and no trade counts as 0%). Keep it above the heatmap.
- **The heatmap reads the "time-series" population,** and offers eleven measures (`dashboard._EXPLORER_METRICS`).
- **`k̂` is the same in every column of a row,** because it does not depend on `k`.
- **Ship color scales as lists, never as names.** plotly.py and plotly.js define "RdBu" in opposite directions, so a named scale would show losses as gains.
- **A population that was not simulated, or a missing cell, reads "—".**

**How it follows the filter bar:**

- **Its own menus never move the bar** or the Trading tab.
- **The bar moves a menu here only when the bar's own choice for it changed.** So a cell picked here stays when the reader changes something else on the bar.
- **A choice it could not show is tried again** at the bar's next change.
- **A size cap with no tier-off data** is refused: "… was not simulated by this run; the explorer still shows …".

**When its data fails,** the section is built again from the eager points, at the run's own cap only, and a grey line says so. If that fails too, a red line stands in its place. The page is always written.

**To use a scenario live:**

1. Set the filter bar to it, not the Explorer's menus.
2. Check the proposal on the Trading tab, then press Confirm and save, or Confirm and trade.

For one run only, give `main.py` the flags instead: `--tier-floors` or `--no-tier-floors`, `--spread-min`, `--spread-max`, `--interval-discount`, `--size-cap`, `--exclude-category` and `--exclude-tag "Sports · Hockey"`. The ladder setting comes from `config.py` alone.

## The live rule on the page and in the log

The run reads the saved live defaults once, before the download, and records them in the `live_*` fields of `BacktestSweep`. The page and the log then say which of its results matches them.

- **The run's own results never use them.** Only the comparisons under saved settings do: per-category k's four runs (the saved size cap and wait), the model replays, and the saved settings replayed under each ranking and with K by days.
- **It does not see `main.py`'s one-run flags.**
- **No usable defaults never stops a backtest.** One INFO line is logged when none are saved, or one WARNING when the file is refused. The line then reads `Live time-series rule: none recorded — no usable live defaults were saved when this run started, and live runs refuse to start without them`.
- **One verdict for both:** `backtester._live_rule_view` decides whether the live rule is the primary, another scenario on the bar, or not simulated. Never decide it a second time in the page.
- **On the page:** `Live rule (saved live defaults): …`. It also names what to choose in the bar, and the saved "Skip if closing within".
- **In the log,** the last line `run_backtest_sweep` writes is `Live time-series rule (saved live defaults): …`. The line `backtest.py` logs before the download carries `live rule=…` too. The log line does not name the saved "Skip if closing within".
- **It says what differs:** a saved `k`, size cap, ranking, rebalancing or selling that the primary does not use. The page cannot show rebalancing and selling together, and says that as well.
- **With a saved per-category k table or K by days,** it never names a `k` of the bar, because no single `k` shows that sizing.
- **It is a paragraph of its own.** Tests check the exact end of the settings line above it, so do not join the two.

## Chunks wait on disk while the page is built

A chunk is the packed data of one scenario. The page holds the run's own, and every other one is [a file beside it](backtest-selling-and-rebalancing.md#the-files-beside-the-page). `dashboard._ChunkParking` writes each to disk as soon as it is packed, in `backtest_dashboard_files/.parking-<time>-<process id>-<8 hex digits>`, and moves it into the build's folder at the end.

**Why:** a 365-day page once held 7.5 to 9 GB of packed chunks in memory until the end, too much for a Mac with 16 GB, and the page has gained menus since.

- **A chunk that cannot be written stops the build.** The disk is full, or `backtest_dashboard_files` is a file or cannot be written. The last page and its folder stay in place. This is deliberate: do not add a fall-back that keeps the chunks in memory.
- **`_ChunkParkError` is a `BaseException` on purpose,** so that no `except Exception` on the way out takes it for a failed menu. `generate_dashboard` turns it back into the disk's own error.
- **One fall-back remains.** If the parking folder worked and the build's own folder cannot be made (in practice, an unusable `.lock` file), every chunk goes into the page and the Sell menu stays shut.
- **Keep the parking folder inside `backtest_dashboard_files`.** The final move is then a rename on one disk, which copies nothing.
- **The folder is removed on every normal way out,** also after an error or Ctrl-C.

**Known limits:**

- **A forced quit, a kill for lack of memory, or a second Ctrl-C** leaves the folder behind. The next build deletes it once that process is gone.
- **A process number the system has given to another program** keeps the folder until that program ends.
- **A checkout shared by two machines** can delete the other machine's folder, because the process number means nothing there.
- **Two builds in one checkout at the same moment** can take a folder from each other as it is made. Then one page holds every chunk itself.
- **A build that runs code from before this folder existed** takes it for a build's own folder, and deletes it after 2 days, even while the walk is running.

## Adding a field to the saved sweep

Every full run saves its `BacktestSweep` in `backtest_sweep.pkl.gz`, and `--dashboard-only` builds the page from it ([how a rebuild works](backtest-selling-and-rebalancing.md#rebuilding-from-the-saved-run)).

- **Change `config.BACKTEST_SWEEP_FORMAT`** whenever a saved key, or a field of any class saved in the file, changes. That covers `BacktestSweep`, `SweepPoint`, `BacktestTrade`, the lazy families and the models' results. An older file is then refused (exit 1) instead of misread. Say in the constant's comment what the new version adds, and update the test that pins the tag. A new key in the file's first line that readers can do without (`models_updated`) needs no new tag.
- **Give the field a default,** so tests that build a sweep by hand still work.
- **Then pass it in both places that build a real one:** the no-Monday branch of `run_backtest_sweep`, and `_sweep_from_candidates`. The default hides a missed one, and the page then says "not recorded" or "not measured". Label coverage is the costly case, because a red warning would be lost.
- **A saved live setting goes in `backtester._live_rule_fields` instead.** Both places read that one function.
- **A result that depends on a model must also be renewed in `new_models.py`.** `--new-models-only` replaces `models` and `ranking_replays` and keeps every other field as saved.
- **`None` means not recorded.** Use another value for "off", as `max_volume_share=False` does.
- **Save plain values,** never a `config.LiveSettings`. A changed settings class would otherwise break old files.
- **A fact about the market data or about a band goes on the sweep,** never on each `SweepPoint`, where copies could disagree.
- **`SweepPoint` carries no return, drawdown or Sharpe ratio.** `dashboard.py` works them out. It imports `backtester`, so the reverse import would be a circle.
- **Keep market records out** unless a lazy family needs them to simulate. They would hold the download in memory and grow the file.

Other results that hang off the sweep have pages of their own: [the two rankings and K by days](pair-choice-and-k-by-days.md#how-the-backtest-ranks-pairs), and [the models' results](pair-data-and-models.md#the-model-replays).

## Adding a sweep dimension or a filter-bar menu

Work through this list. Most misses give a wrong or empty view with no error.

**In `backtester.py`:**

1. **Pass the setting as an argument,** from `run_backtest_sweep` down to `_simulate_at_discount`. Never change a global for it: worker processes start from `config`'s own values.
2. **Record it on `SweepPoint`,** and forward it in `_sim_options`, `_half_split`, `_ex_top_event` and `CapSweep`. Otherwise the checks simulate another setting than the point they judge. A setting the two checks do not take must refuse them instead, as [another weighting](#a-run-at-another-weighting) does.
3. **Name it in the completion line** when it is not the default, so its lines can be told from the others.
4. **Check that size caps may still share a run.** A setting whose effect depends on the cap must raise `cap_free_from`. Read [the rules for sharing](backtest-selling-and-rebalancing.md#when-one-run-stands-for-several-settings).
5. **Check that the narrow bands may still scan only the wide band's pairs,** if the setting changes when a pair is bought.
6. **Give a lazy family `end_dates` and `rank_by`,** so its curves end on the right day and its pairs are ranked as the run's.
7. **Refuse bad values before the download.** Add a new population to `_SCENARIO_POPULATIONS` and to `dashboard._POPULATION_LABELS`. A family that needs another one raises `ValueError` without it, as `wait_sweep` does without `rebalance_sweep`.
8. **Log one line at the start of the run** that names the setting.

**In `backtest.py`:**

1. **Add a `--no-…-sweep` flag** and the family to `_without_families`, so a rebuild can leave it out.
2. **Or, for a flag that shapes the run, add it to `_RUN_ONLY_FLAGS`,** which `--dashboard-only` refuses. A test compares that list with the ones in the guide, the run commands and the module map.
3. **Change the format tag** ([above](#adding-a-field-to-the-saved-sweep)).

**In `dashboard.py`:**

1. **Attach the family in every form of the grid that has bands** (`_grid_source`), the fall-back grids included.
2. **List its trades' categories and tags before the walk starts,** or the exclude menus miss some.
3. **Walk it in `_walk_once`, after every view it builds on,** and give each reader a `reset_…` method, so one failed family costs only itself. A reset drops every chunk packed since that view began, so a view packed later must be dropped too, or walked after the reset.
4. **Add it to the workers' steps** if it is part of the Rebalance family: `_VIEW_STEPS`, `_run_view_task` and `_rebalance_readers`.
5. **Name the choice and the tier setting in the key that remembers a chunk.** Python reuses the ids of freed lists, so an id alone can show another run's trades.
6. **Add the menu** to `_filter_payload`, `_filter_bar_html` and `_FILTER_JS`, and its reach to the summary line. Give a shut menu a note that says why.
7. **Decide what it sends to the Trading tab,** and add its name and words to the red notes. If it is a live setting, the defaults server must take the field.
8. **Decide what it means beside the menus that hold others shut:** Rebalance, Sell, "Skip if closing within", Per-category k and Model based trading.
9. **Name the setting in what a stopped build is matched on:** `_kept_inputs`, or the choices `_ViewWorkers` starts a job with (`start`, `start_close`). Otherwise the build is taken up with the old value. A setting the family carries reaches the workers with it. Only a value the simulator reads from a module must also go in `_ViewSetup` ([why](backtest-selling-and-rebalancing.md#settings-a-worker-is-handed)).

**Afterwards:**

1. **If it is also a live setting,** add it to `apply_pre_toggle_defaults` in `tests/conftest.py`, to `backtester._live_rule_fields` and, if it can move the live rule to another cell of the page, to `_live_rule_view`.
2. **Test the bar's script** through `tests/js/filter_harness.js`.
3. **Check the page digests in `tests/test_dashboard.py` (`TestGoldenSections` and `TestParkedChunks`).** In CI a changed page only makes the second one skip. See [the golden digests](../ci-and-packaging.md#golden-digests-of-the-dashboard).
4. **Update** [the guide](../../guide/backtest.md#the-filter-bar).
