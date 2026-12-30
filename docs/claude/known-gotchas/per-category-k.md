# Per-category k: a k for each category and price-gap band (DR-81)

With per-category k on, each time-series pair is sized, added to and trimmed at a k measured for its own Kalshi category and price gap, in place of one k for every pair. **It sizes real money.** The steps for a person are in the guide: [the Trading tab's menus](../../guide/live-trading.md#the-trading-tabs-dropdown-bar) and [the Backtest page's filter bar](../../guide/backtest.md#the-filter-bar).

## In this file

- [What per-category k is](#what-per-category-k-is)
- [Do not reuse a table measured before 2026-12-16](#do-not-reuse-a-table-measured-before-2026-12-16)
- [The table of k](#the-table-of-k)
- [Where a pair's k is read](#where-a-pairs-k-is-read)
- [What the option holds fixed](#what-the-option-holds-fixed)
- [How a table reaches a live run](#how-a-table-reaches-a-live-run)
- [Filing a pair by category](#filing-a-pair-by-category)
- [What fails closed](#what-fails-closed)
- [How deep the order books are read](#how-deep-the-order-books-are-read)
- [Warnings before a change that can sell](#warnings-before-a-change-that-can-sell)
- [What the log and the settings line say](#what-the-log-and-the-settings-line-say)
- [How the backtest builds its tables](#how-the-backtest-builds-its-tables)
- [The four backtest runs and the forecast scores](#the-four-backtest-runs-and-the-forecast-scores)
- [On the Backtest page](#on-the-backtest-page)
- [On the Trading tab](#on-the-trading-tab)
- [Known limits](#known-limits)

## What per-category k is

A pair's chance of profit is `1 − k × mid spread` ([the forecast](forecast.md#what-the-forecast-is-dr-78)). The mid spread is the later market's midpoint less the earlier market's.

- **Off (as shipped):** every pair of a run uses the run's one k (`LiveSettings.interval_discount`).
- **On:** each pair's k comes from a table with one k per Kalshi category in each of five bands of mid spread. Each k is meant to be the backtest's `k̂` for the pairs in that cell: the share whose event happened between the two deadlines, divided by their average mid spread.
- **Which mid spread:** a live pair's at the moment it is sized, added to or trimmed. A backtest candidate's at its first qualifying Monday, when a table is measured.
- **Range:** k runs from 0 to 1.00, with no other bound (the user's choice).

## Do not reuse a table measured before 2026-12-16

**Do not save, paste or quote a `k̂` or a k table measured before 2026-12-16.** On 2026-12-15 the backtest and live runs began to refuse two events of one series whose titles match once dates are removed ([SW-03](time-series-pairing.md#the-one-series-rule-dr-02-dr-54-dr-55-sw-03)). On the settled markets since 2024-01-01 (without combo markets), that took the backtest from 7,510 pairs to 2,359. Some of the old pairs still qualify, so an older table only partly describes what the bot buys now.

- **Nothing in the code checks this.** An older table loads, saves and trades, from the live defaults, from `k_table.json` or from `--category-k`.
- **How to tell:** the table's "Built from" line (`built_from`) ends its dates with the last day measured (`backtest candidates from … to 2026-12-20, …`). Do not use a table whose last day is before 2026-12-16, or one made by code older than that. The confirmation page shows this line only when the table is new or changed, not for a table already saved.
- **What to do:** if a saved table is older, or you cannot tell, pick No and save. Then run a full backtest and save the table it writes.
- **Older results of the option** (its scores and returns against one k) describe those other pairs too, so they do not show whether it helps now.

## The table of k

`config.KTable` holds the table. It checks itself when it is built, so a damaged table is refused when it is read.

- **Five bands of mid spread, each $0.20 wide:** 0–0.2, 0.2–0.4, 0.4–0.6, 0.6–0.8 and 0.8–1 (`CATEGORY_K_BAND_WIDTH`, `CATEGORY_K_BAND_COUNT`). `config.category_k_band` picks the band.
- **On an edge:** a spread on an edge, or below it by no more than float noise (`PRICE_EPSILON`), is in the band above. $1 is in the last band.
- **No band:** a mid spread that is missing, not finite, or `PRICE_EPSILON` or less has no band, so the pair has no k.

**Where a cell's k comes from** (`KCell.source`):

- **`own`:** the cell's own `k̂`, held at 1 at most. The cell needs at least one candidate and at least `min_count` of them. `min_count` is the 30th percentile (`CATEGORY_K_MIN_COUNT_PERCENTILE`) of the counts of the category cells that hold any candidate.
- **`band`:** the k of every category together in that band, when the cell holds too few. A category with no row in the table reads this too.
- **`overall`:** the k of every candidate, when the band holds none.

**The two ends:**

- **k of 0:** the pair reads as sure to pay, so only the size cap holds back its Kelly share. The cash, the order books and the unwind limit (DR-80) still limit the trade. Guard test: `tests/test_strategy.py::TestEachPairIsSizedAtItsOwnK::test_a_k_of_zero_sizes_at_the_size_cap_and_never_above`.
- **k of 1:** the pair is never bought.

**What a table refuses:**

- **Category names:** a name must be printable, not blank, with no space around it and never two in a row, and may appear only once. Lookups match names exactly, so a listed category that no row can be named after reads its band's k.
- **Size:** its compact JSON may be at most 32,768 bytes (`K_TABLE_MAX_BYTES`). A larger one raises `config.KTableTooLarge`, an error of its own, so the backtest can tell a table too large to keep from one built wrong. A real table is far smaller: 13 categories took 5,510 bytes (the 2026-11-22 run).

## Where a pair's k is read

**Only `config.pair_interval_discount` gives a pair its k**, in live runs and in the backtest ([the full rule](../what-not-to-do.md#read-a-pairs-k-only-through-configpair_interval_discount)). A second way to read it could size and trim one pair at two different k's.

- **What it returns:** in model mode, the k that gives the model's own chance. Else the table's cell, with per-category k on. Else the k for the pair's [days between deadlines](pair-choice-and-k-by-days.md#k-by-days), with K by days on. Else the run's k.
- **`None` means no k:** the pair is not bought, not added to and not trimmed. Never fall back on the run's k or on one from `config.py`.
- **The sizer** reads it once per pair, through `strategy.pair_k`, for a new pair and an add-on alike. The helpers it calls take `k` as a keyword with no default, so a caller that forgets it fails.
- **A trim** reads it through `config.held_pair_kelly_prob`, live and in the backtest.
- **The sell warning** (`config.rebalance_change_warnings`) reads it cell by cell.
- **The backtest** reads it for its Kelly test on each Monday, its sizing, its trims and its forecast scores, each at the table of the day it acts on.
- **One exception, for wording only:** `config.pair_k_text` reads the cell itself, to say in a log line where the k came from. `tests/test_config.py::TestPairKText` holds it equal to the rule.

Guard test: `tests/test_strategy.py::TestTimeSeriesKellyParity::test_ast_each_pair_is_sized_at_its_own_k`.

## What the option holds fixed

`LiveSettings.category_k` holds a table (on) or `None` (off), in one field, so the option can never be on without its table.

**Nine settings must have these values** (`config.CATEGORY_K_FIXED_TOGGLES`), because the table was measured under them. `LiveSettings` refuses any other value and names each one that differs (`per-category k needs …; got …`):

- tier floors off, and spread band 0–1;
- no excluded category and no excluded tag;
- "Skip if closing within" off;
- no sell level, and no minimum of days for one;
- no minimum price movement;
- K by days off.

**Model mode must be off too,** since only one of them can give a pair its k.

**These stay free:**

- **Pair choice, Rebalance and Rebalance until** can be changed as usual.
- **The size cap** still caps every trade, add-on and trim.
- **The wait after a trade** still holds back every add-on and trim.
- **k** is kept but unused. No live sizer or trim reads it while a table is on.

`config.CATEGORY_K` is `None` and only `config.live_settings()` reads it (tests and direct library calls). No live module may read it.

## How a table reaches a live run

**A live run uses the table saved with the live defaults, or one given to that run by a flag. It never uses a newer backtest's.** So a backtest alone never changes what a live run trades.

- **Saved:** the optional `category_k` key of `live_defaults.json`, written only by `config.save_live_defaults` from the defaults server's confirmation page. Every run that reads the file uses it, the scheduled ones included.
- **Off in the file:** no key, or `null`. The key is never written while the option is off.
- **For one run:** `--category-k=<JSON>` turns it on with that table, and `--no-category-k` turns it off whatever is saved.
- **`--model` turns per-category k off for that run,** as it does K by days.
- **Runs the defaults server starts** always get one of the two flags (`config.live_settings_argv`), so a run trades exactly what its page showed.
- **`k_table.json` is not read by any live run.** The backtest writes it, and only the Trading tab reads it.

**Refused, with exit 2, before any market data is read:**

- **A saved table that cannot be read,** which refuses the whole file (the message starts `"category_k": `). Every live run then stops.
- **A `--category-k` text that is not a table:** too long, a key given twice, `NaN` or `Infinity`, nested too deeply, or any wrong field (`config.load_k_table_json`). The line starts `--category-k: `.
- **Both flags together.**
- **A table laid over settings that break a held value:** `invalid live setting for this run (--category-k): per-category k needs …; got …`.
- **`--no-category`,** which is not a flag. `main.py` keeps it hidden only to refuse it, because the parser would otherwise read it as `--no-category-k`. A shortened `--category` or `--no-category` is refused as ambiguous.

**To undo it:** pick No on the Trading tab and save. The settings the table held stay at its values until you change them. **Before running code older than this option, save it off first.** Older code refuses a file that holds a table, and every live run then exits 2 ([going back to older code](../../guide/live-trading.md#before-going-back-to-older-code)).

## Filing a pair by category

**A pair's category is the one Kalshi's `/series` listing gives its earlier market's series, never a guess from the ticker.** `historical.listed_category` is the one reader, live and in the backtest. The category filter and the dashboards do guess when the listing lacks a series; this never does, because a guess would read another category's k.

- **No category (`None`):** the listing is missing or empty, it lacks the series, or the ticker is blank.
- **A listed series with a blank category** reads `Uncategorised`.
- **Where the listing comes from:** a production run fetches it every run and uses the saved copy only when that fails. A dev run reads the saved copy alone.
- **New pairs and add-ons** are filed by `main._with_categories`, after the category filter and before the order books are read. With the option off it changes nothing and logs nothing.
- **A held pair** is filed by `seller._trim_one` when a trim weighs it, from the listing the run read.
- **A lone leg** (the later market, still held after the earlier one paid out $0) is filed by its paid-out partner. The partner is priced at its settlement, so the mid spread is the held market's own midpoint.

## What fails closed

A pair with no k is not bought, added to or trimmed. The run goes on with the other pairs.

- **No category listing at all.** Nothing is bought, added to or trimmed. The run still ends with exit 0, or 40 when its time-series search did not run.
  - Buying: `Per-category k is on but Kalshi's category listing could not be read: no pair is bought or added to this run`.
  - Trimming: `Not trimming any held pair this run: per-category k is on but Kalshi's category listing could not be read, …`.
  - The run's last line names the missing listing as the reason nothing was bought (`main._no_pairs_msg`).
- **A series the listing lacks.** The pair is not bought or added to, and a held one is not trimmed.
  - One WARNING counts the pairs: `Per-category k: N candidate pair(s) have no category, because their series is not in Kalshi's /series listing, …`. It names at most 5 series (`CATEGORY_FILTER_MAX_NAMED_SERIES`).
  - Each pair then gets its own line: `No k for <pair> (category none, mid spread 0.300): not sized`, or `Not adding to held pair <pair>: no k (…)`.
  - A held pair gets `Not trimming <pair>: the series of <ticker> is not in Kalshi's category listing, so with per-category k on it has no k to be trimmed at`.
- **No usable mid spread.** The sizer refuses the pair first for the forecast's own reason (`No forecast for <pair>: no usable mid spread — skipping`). A trim says the chance of paying cannot be read.
- **A table that cannot be read** stops the run with exit 2.
- **Take-profit sales do not need the listing,** but none can happen: a table allows no sell level.

## How deep the order books are read

**One bound serves every pair of a run: the table's smallest k** (`KTable.smallest_k`, read by `config.max_kelly_fraction`). One less that k is the largest share any pair could be sized at, so no book is read too shallow for its own pair. At a smallest k of 0 the size cap is the bound.

**Keep this one bound.** Reading each book at its own pair's k would match a single-k run exactly, but would change enrichment (the step that prices each pair from its order book), which the backtest shares. The user was asked on 2026-12-10 and chose one bound.

A pair whose own k is higher can have its book read deeper than it could buy. None of the three effects sizes a pair past what its own k allows (`tests/test_strategy.py::TestNoPairIsSizedPastItsOwnK`):

- **Enrichment may skip a pair** that a shallower read would keep, because it tests the average price over the deeper read.
- **The sizer may refuse a pair that enrichment passed,** when its own k cannot afford one contract pair: `No size fits <pair> this run at k 0.62 ('Politics' in band 0.2-0.4: the cell's own k)`.
- **The count can differ from a single-k run's,** higher or lower, on a book where the sizes that pass every check have gaps between them.

When every k in the table is 1, the bound is 0 and every pair is skipped with `No affordable contract pairs for …`.

## Warnings before a change that can sell

With Rebalance on, a higher k can make a later run sell part of a held pair: any pair now above its new Kelly size, once its wait after a trade has passed. `config.rebalance_change_warnings` names each such change. The Trading tab's confirmation page shows it in red. A real-money run logs it as a WARNING only when its flags differ from the saved defaults.

- **A k that rises in any cell.** With a table on either side, every category either table names, plus one that neither names, is compared in all five bands. The line names the three largest rises and counts the rest: `k rises in 10 cells of a category and a band of mid spread (…)`.
- **Turning the option off** also names the `pairs whose series Kalshi's category listing lacks, never trimmed with per-category k on, can be trimmed at k X`. The function cannot see what is held, so it says this whatever the account holds.
- **A lower per-trade cap or a shorter wait after a trade** is named as at one k.
- **The run's own k is not named beside a table,** since it is unused.
- **With model mode on before or after the change,** no k or table is compared. A separate line says what turning the model on, off or changing it can sell.

Two more red lines show only on the confirmation page (`defaults_server._category_k_warnings`):

- **Turning it off** lists each setting still at the value the table held, since they are not put back. When model mode takes its place, it lists only Min. price movement and the two Exclude menus, since model mode holds the rest.
- **Turning it on with Rebalance yes over a minimum price movement** says that minimum is lifted, so held pairs it was holding back can be trimmed at the next run. The other warnings do not mention this.

**On every live run,** a table whose every k is 1 logs `every k in the per-category k table is 1.00: time-series Kelly cannot be positive, so no time-series trade can size` (`config.live_rule_warnings`).

## What the log and the settings line say

- **The `Live settings:` line** reads `per-category k on (table 3f9a1c2b5d6e7f80, 9 categories, k 0.00-1.00)`: the table's digest, its number of categories, and its lowest and highest k. The run's own k ends with `(unused: per-category k on)`.
- **The digest** (`KTable.digest`) is the first 16 hex digits of the SHA-256 of the table's compact text. Equal digests mean the same table on every page and in every log.
- **A trim's check line** names the k and its source: `at k 0.60 ('Economics' in band 0.2-0.4: the cell's own k)`. The other sources read `the band's k, as the cell holds too few candidates`, `the band's k, as the table has no row for this category` and `the overall k, as the band holds no candidates`.

## How the backtest builds its tables

A command-line backtest measures the tables from its own candidates (`backtester._category_k_table`, `backtester._DayTables`).

- **Which pairs count:** every pair the option's own fixed rules find, whether traded or not. It must have settled yes or no on both markets with a possible outcome, have a mid spread in a band, and have a readable settlement day. A pair that fails any of these is in no table and does not count toward the 100 below.
- **How they are filed:** as live pairs are, by `historical.listed_category`. A series the listing lacks counts only toward its band's k and the overall k. A category no row can be named after does too, with one WARNING.
- **The all-time table** is built from every candidate. It is the one the page shows and `k_table.json` holds, so it is the one a person saves for live trading.
- **Walk-forward tables:** once 100 candidates have settled (`CATEGORY_K_MIN_TABLE_CANDIDATES`), each day reads a table built only from candidates settled before that day. One that settles on the day itself is left out.

**Before the 100th settlement the backtest looks ahead.** Those first days read the all-time table, which counts outcomes that came later, so what they buy rests on knowledge a live run could not have. The user accepted this because a table built from the first one or two settlements could read a k of 0 everywhere and buy every pair at the full size cap. The page says how many Mondays this covers, and the forecast scores leave those candidates out. The four runs' returns do not.

**In a simulated run** (`backtester._simulate_at_discount` with `day_tables`), each pair is tested, sized and trimmed at the table of that day.

- **A pair with no k on one Monday** may still be bought on a later one.
- **A day with no table,** which happens only when that day's table is too large to keep, buys, adds to and trims nothing. It still pays out trades that settle.
- **Entries found under other rules are refused** with an error, before anything is simulated.

## The four backtest runs and the forecast scores

`backtester._category_k_results` runs the option four times with day-by-day tables: Rebalance no, and Rebalance yes until maturity, until 1 day before it and until 7 days before it.

- **What they use:** the saved live defaults' size cap and wait after a trade. With no usable defaults saved, the run's own cap and a 7-day wait (`REBALANCE_MIN_DAYS_SINCE_TRADE`). They rank pairs as the run does (`--rank-by`).
- **Daily checks:** runs that rebalance check held pairs every day, so the option makes the whole backtest collect daily quotes even with `--no-rebalance-sweep`.
- **The scores** compare the table's forecast with the run's single k over the same candidates, as a Brier score and a log loss (both measure how far a forecast missed; lower is better). They use only walk-forward tables. The all-time table was measured on the same candidates, so it would flatter itself.

**When it is not run,** the log says why:

- **No category listing:** no table is built (WARNING `Per-category k: no table was built because Kalshi's category listing could not be read; the option is not run`).
- **No table can be built:** no candidate can be measured, or the table is too large to keep.
- **Fewer than 100 candidates settled before the last Monday:** the all-time table and its counts are kept, with no run and no score (`Per-category k: not run: N candidates settled before the last Monday, …`). It is not offered for live trading.
- **`--no-category-k-sweep`** skips it.

**What needs a new full backtest:** new tables, new runs, and runs at a newly saved cap or wait. A rebuild with `--dashboard-only` shows the saved run's results.

## On the Backtest page

- **The section `Per-category k Table`** shows the all-time table, its counts and, when the option ran, the scores and the first walk-forward day. The filter bar does not move it. It is missing when the run built no table.
- **Marks in a cell:** `band k` or `overall k` when the cell borrows its k, `full cap` at k 0, `never bought` at k 1. A k close to 0 or 1 gets more decimals, so it never reads as the end itself.
- **The header's live-rule line and the "Recommendation only" captions** name the saved table when the live defaults hold one, and say whether it is the one this run built.
- **The filter bar's Per-category k menu** shows the four runs at Yes and holds every other menu but Rebalance and Rebalance until. The runs are sized by Kelly, so Yes puts Weighting on Kelly and shuts it. Beside the performance cards it shows one k under the same rules. The `k̂` cards, the Interval Discount section and the Scenario Explorer cannot follow Yes, and each says so.
- **Yes is offered only on a page that can show everything the runs used** (`dashboard._catk_why`). A grey note names what is missing, as after `--no-cap-sweep`, `--no-band-sweep` or `--no-close-sweep`.
- **Yes also proposes this page's table on the Trading tab,** but saves nothing. A choice that breaks a held setting sends per-category k as off.
- **A red note** says when the live defaults hold an earlier backtest's table, or a size cap or wait other than the runs'. Live runs use the saved cap and wait, so the figures shown are not at them.

**The table file, `k_table.json`,** sits beside the page (`dashboard._write_k_table`) and is ignored by git.

- **Written** only when the four runs exist, from the table the section shows, also on a rebuild.
- **Removed** by a full run that has no four runs. `--dashboard-only` never removes one just because its page has no table.
- **A failed write,** or a table over the size limit, costs only the file: one WARNING, and the earlier file is removed where it can be, so it never holds a table other than the page's.

## On the Trading tab

- **The menu:** No. Yes is the saved table or, with none saved, the proposal's own or the latest backtest's. Yes (new table) is any other the proposal or the latest backtest names. So a new backtest never replaces the saved table until a person picks it and saves.
- **A table is offered only when a save of it would be taken** (`defaults_server._yes_refusal`). A grey note says why one is missing.
- **At Yes,** each held menu offers its one value, k, Size cap and Wait after a trade stay as they were, and nothing is excluded. Pick No to change them.
- **The confirmation page shows the whole table** when the option is turned on or its table changes, before anything is saved or run.
- **A link names a table by its digest.** A digest that is neither saved nor the latest backtest's shows the saved defaults with a banner (status 409). A form posted from a page that is not out of date is refused instead (400), with nothing saved or run.
- **A link that does not name the option keeps the saved table.** If it moves a setting the table holds, it is refused with advice to pick No first, so a link can never turn the option off by accident.
- **One exception:** a link carrying the seed's note proposes every seed value, per-category k off included. The page shows that change in its table and in red.

## Known limits

- **Early walk-forward tables are thin.** Just after the 100th settlement one candidate can be enough for a cell to keep its own k. Such a cell often reads 0, and its pairs are then bought at the full size cap.
- **A k of 0 is not proof of safety.** It means no candidate in that cell has lost yet.
- **The option has not been shown to forecast better than one k.** On the pairs of the 2026-11-22 run, found before SW-03, it forecast worse in every band. Read the scores on the page of a new full backtest before turning it on.
- **A return can rest on a few events.** Check the page's best trades before trusting the four runs' returns.
- **A settlement on Sunday evening Pacific time is Monday in UTC,** so that Monday's table leaves it out. The error is always late, never early.
