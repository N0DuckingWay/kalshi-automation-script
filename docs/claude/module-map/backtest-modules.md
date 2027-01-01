# Backtest modules: where to look before you change one

This page is for someone about to change a file of the backtest, its data, the models or the report pages. None of these files sends an order. For each it gives the functions to look for first, what the file must never do, and the notes page that holds each rule.

What each file does for a reader new to the bot is in [the architecture guide](../../guide/architecture.md#backtest-and-its-pages). What imports what is on [the dependencies page](dependencies.md#import-rules), which also says where each import rule is.

The files are in the order data flows through a full backtest.

## In this file

- [Before any change here](#before-any-change-here)
- Running it:
  - [`backtest.py`: the command line](#backtestpy-the-command-line)
  - [`keep_awake.py`: keeps the Mac awake](#keep_awakepy-keeps-the-mac-awake)
  - [`step_log.py`: logs what each step cost](#step_logpy-logs-what-each-step-cost)
- Market data:
  - [`historical.py`: downloads and saves market history](#historicalpy-downloads-and-saves-market-history)
  - [`data_pull.py`: the hourly data pull](#data_pullpy-the-hourly-data-pull)
  - [`market_details.py`: scheduled closes, trades and data checks](#market_detailspy-scheduled-closes-trades-and-data-checks)
  - [`depth_model.py`: made-up order books](#depth_modelpy-made-up-order-books)
- The pair database and the models:
  - [`event_types.py`: what kind of event a market is about](#event_typespy-what-kind-of-event-a-market-is-about)
  - [`pair_features.py`: how each column is worked out](#pair_featurespy-how-each-column-is-worked-out)
  - [`pair_db.py`: the pair database](#pair_dbpy-the-pair-database)
  - [`model_wrappers.py`: parts of a saved model](#model_wrapperspy-parts-of-a-saved-model)
  - [`model_lab.py`: trains the models](#model_labpy-trains-the-models)
  - [`input_effects.py`: what each column does to a forecast](#input_effectspy-what-each-column-does-to-a-forecast)
- The replay:
  - [`backtester.py`: replays the strategy on settled markets](#backtesterpy-replays-the-strategy-on-settled-markets)
  - [`treasury.py`: Treasury bill yields](#treasurypy-treasury-bill-yields)
- The pages:
  - [`dashboard.py`: builds the Backtest page](#dashboardpy-builds-the-backtest-page)
  - [`parallel.py`: worker processes](#parallelpy-worker-processes)
  - [`resume.py`: keeps a stopped build's work](#resumepy-keeps-a-stopped-builds-work)
  - [`eda.py`: builds the Data page](#edapy-builds-the-data-page)
  - [`pair_page.py`: builds the Pairs page](#pair_pagepy-builds-the-pairs-page)
  - [`model_page.py`: builds the Models page](#model_pagepy-builds-the-models-page)
  - [`input_definitions.py`: what each input column means](#input_definitionspy-what-each-input-column-means)
  - [`glossary.py`: the pages' Terms sections](#glossarypy-the-pages-terms-sections)
- [`new_models.py`: updates only the models](#new_modelspy-updates-only-the-models)

## Before any change here

- **Check whether live runs use the function too.** Every live run loads `historical.py`, `pair_features.py` and `event_types.py`. One that trades a model also loads `model_wrappers.py` when the model file needs it. [Rules with one definition](dependencies.md#rules-with-one-definition) lists the rules both sides share.
- **Changing the simulator's code makes the last saved run unusable for `--dashboard-only`.** That is `backtester`, `strategy`, `scanner`, `depth_model`, `historical` and the parts of `config.py` they read. Comments and docstrings do not count. See [Rebuilding from the saved run](../known-gotchas/backtest-selling-and-rebalancing.md#rebuilding-from-the-saved-run).
- **Check which name a test patches.** `backtester`, `backtest` and `dashboard` copy constants when they are imported, so patching `config` changes nothing there. See [Which name to patch in a test](../key-patterns/code-rules.md#which-name-to-patch-in-a-test).
- **A backtest never writes the saved live defaults.** `tests/test_strategy.py::TestTimeSeriesKellyParity::test_ast_the_reports_never_write_the_saved_live_defaults` checks the report modules.

## `backtest.py`: the command line

Checks the flags, runs each step in order, saves the run and builds the pages. It holds no trading rule. The flags are in [run commands](../run-commands.md#backtest-flags-that-shape-the-run) and the order of steps in [the architecture guide](../../guide/architecture.md#backtest-data-flow).

**Look first at:**

- `_build_parser` and `_run_command`: every flag, its checks, and the order of a full run
- `_account_starting_balance`: the starting balance when `--balance` is not given
- `_refresh_pair_data`: rebuilds the pair database. `_unbuildable_reason` and `_pairs_to_keep` decide when to refuse
- `_train_models`: trains in a separate process, or gives one line saying why not
- `_save_dashboard_inputs` and `_rebuild_dashboard`: save a run, and build its pages again (`--dashboard-only`)
- `_build_pages`: the Backtest, Data, Pairs and Models pages, for a full run and a rebuild alike
- `_simulator_fingerprint_parts`: what counts as a change to the simulator's code
- `_without_families`: takes a family of runs out of a saved run, for a `--no-…-sweep` flag

**It must never:**

- **Start from an amount nobody chose.** A balance that cannot be read, or comes to nothing, raises `StartingBalanceError` and stops the run before the fetch (exit 1). The cash alone is used, with a WARNING, when only the positions' value cannot be read.
- **Let a side step stop the run or change its exit code.** The pair database, the training, saving the run and each page after the first is one WARNING when it fails, and what was built before it stays.
- **Leave an earlier saved run beside a new page.** A save that fails deletes the old file, because `--dashboard-only` would build another run's page from it.
- **Accept a bad flag late.** Values are checked before logging and before any request (exit 2). A new flag needs its check there.
- **Run `main()` outside its `__main__` guard.** Worker processes import this file again, and each would start a backtest. See [Start them only under a guard](../known-gotchas/backtest-selling-and-rebalancing.md#start-them-only-under-a-__main__-guard).
- **Train or fetch markets during a rebuild.** `--dashboard-only` and `--pair-data-only` never train, and `--dashboard-only` sends Kalshi nothing.
- **Remove `k_table.json` or `k_by_days.json` during a rebuild because the saved run holds none.** Only a full run removes an earlier run's files (`remove_stale_k_table=True`).

**When you add a flag:**

- **Decide whether it shapes the run or only the page.** With `--dashboard-only`, the flags that shape a run (`_RUN_ONLY_FLAGS`: `--start-date`, `--balance`, `--no-cache`, `--latest-data`, `--max-horizon-days`, `--interval-discount`, `--no-sweep`, `--rank-by`, the ladder flags, `--spread-min`, `--spread-max`, `--no-band-sweep`, the scheduled-close, stale-quote, volume-cap and "Skip if closing within" flags, `--no-pair-data`, `--pair-data-only`, `--no-models` and `--new-models-only`) are refused (exit 2). Add a new one to that tuple and to this list, which `tests/test_backtest_docs.py` reads.
- **A flag that leaves part of the page out** also works on a rebuild, through `_without_families`. The page must be the one a full run with that flag builds.
- **Without the size-cap runs, the other families stay at the run's own cap.** Per-category k's four runs are never narrowed that way, because they were simulated during the run.
- **`--new-models-only` takes no other flag,** not even one that repeats its own default (exit 2).

Rules on other pages: [the pair database's rebuild](../known-gotchas/pair-data-and-models.md#the-rebuild-on-every-full-backtest), [training in a backtest](../known-gotchas/pair-data-and-models.md#training-on-its-own-and-in-a-backtest), [the saved run's format](../known-gotchas/backtest-sweeps.md#adding-a-field-to-the-saved-sweep).

## `keep_awake.py`: keeps the Mac awake

`keep_mac_awake` starts macOS's `caffeinate` for as long as the process lives. `backtest.py` and `data_pull.py` call it before they fetch anything.

- **A command that cannot start is one WARNING,** and the run goes on.
- **Live runs do not use it.** They have their own start of the same command, `main._keep_mac_awake`, so a change here does not reach them.

## `step_log.py`: logs what each step cost

`log_step(name)` wraps a step and logs its time, the peak memory so far and the free disk space, or "stopped after" when it raised. `log_free_disk` warns at the start when less than `config.BACKTEST_MIN_FREE_DISK_GB` is free.

- **The memory is the main process's highest so far.** It never goes down from one line to the next, and it leaves out worker processes.
- **Nothing here may raise.** A figure that cannot be read is left out of its line.

## `historical.py`: downloads and saves market history

Reads settled markets, hourly candles, event titles and the series listing from Kalshi, and keeps them in `backtest_cache/`. The backtest, the hourly data pull and the report pages use it. Live runs use its series listing and its candle readers.

**Look first at:**

- `fetch_all_settled_markets`: the market list, from the cache where it can. It returns a `SettledCorpus`, which streams the markets
- `CorpusProvenance`: where the list came from and how old it is, for the log and the page
- `fetch_candlesticks`: one settled market's saved hourly prices, or its one-minute ones for the pair database
- `recent_candles` and `recent_trades`: the same kind of data for a live run, never saved. They give `None` when a request fails
- `load_series_categories`: Kalshi's series listing
- `series_labels` and `listed_category`: how a pair is filed under a category
- `usable_candle_ask`, `candle_sale_bids`, `bid_before`, `ask_before`, `candle_reads_bid`: what a candle's price can be used for, in live selling and in the backtest

**It must never:**

- **Hold the whole market list in memory.** See [Memory](../known-gotchas/backtest-data.md#memory-never-hold-the-markets-in-a-list).
- **Read the archive one page after another.** See [The sharded fetch](../known-gotchas/backtest-data.md#the-sharded-fetch-never-make-it-sequential).
- **Drop the check that skips markets the backtest could never enter.** See [The eligibility prefilter](../known-gotchas/backtest-data.md#the-eligibility-prefilter-gotcha-do-not-remove-it) and [when to change its tag](../known-gotchas/backtest-data.md#when-to-change-the-prefilter-tag).
- **Drop a candle because an optional field is malformed.** That field reads as `None` and the rest is kept.
- **Read a candle that ended after the moment asked about.** `ask_before` and `bid_before` stop at the moment, so a past price never knows the future.
- **Guess a category from the ticker for per-category k.** `listed_category` gives `None` for a series the listing lacks, and the pair is then not sized. `series_labels` may fall back to a label from the ticker's prefix, because it only files pairs for display and for the trade filter. See [Filing a pair by category](../known-gotchas/per-category-k.md#filing-a-pair-by-category).

**Easy to miss:**

- **Call `load_series_categories` before `load_series_fee_multipliers`.** The first fetches the listing and writes both to one file, `series_categories.json`. The second only reads that file. A multiplier that is missing or not a number from 0 to 1 is left out, and the market pays the full fee. See [Fee multipliers](../key-patterns/code-rules.md#fee-multipliers).
- **With a client the listing is fetched on every call.** The saved copy is used only without a client or when the fetch fails. It never raises. See [Kalshi's series listing](../key-patterns/pair-finding.md#kalshis-series-listing).
- **`load_event_facts` is for the report only.** No trade may depend on it.

Rules on other pages: [day files](../known-gotchas/backtest-data.md#day-files-when-one-is-reused), [when a saved list is served, extended or rebuilt](../known-gotchas/backtest-data.md#cache-semantics-when-a-saved-list-is-served-extended-or-rebuilt), [price candles](../known-gotchas/backtest-data.md#price-candles), [when a saved candle file is reused](../known-gotchas/backtest-data.md#when-a-saved-candle-file-is-reused), [event titles](../known-gotchas/backtest-data.md#event-titles-dr-51).

## `data_pull.py`: the hourly data pull

A program of its own that saves newly settled markets, so a later backtest downloads less. When `config.HOURLY_DATA_PULL_ENABLED` is on, the scheduler starts it after each live run that ends with exit code 0, unless the scheduler is being stopped. `--ignore-setting` runs it by hand.

**Look first at:** `main`, and `_gate`, which every request goes through.

**It must never:**

- **Send anything but a GET, or send one outside `_gate`.** The gate spaces the requests and stops the pull once a live run is going or the time is up.
- **Load a module that trades, sizes or backtests,** or be imported by one.

Rules on other pages: [the hourly data pull](../known-gotchas/backtest-data.md#the-hourly-data-pull), [how the scheduler starts it](../known-gotchas/scheduler-and-credentials.md#the-scheduler-can-start-a-data-pull), [what not to do](../what-not-to-do.md#keep-the-hourly-data-pull-read-only-and-out-of-a-live-runs-way).

## `market_details.py`: scheduled closes, trades and data checks

Extra data about the markets a backtest pairs: their full records, every trade, and the close time a live run would have seen. It also checks that the saved data agrees with itself. `backtester.py` uses it, for the replay and to read the trades of every contract in the pair database, in a pair or not. Its two commands are in [run commands](../run-commands.md#data-page-and-saved-market-data).

**Look first at:**

- `load_close_rules` and `learn_close_rules`: work out, for each series, how to get the scheduled close from a settled market's own times
- `scheduled_close`: applies such a rule to one market, or gives `None`
- `load_market_details` and `load_market_trades`: the records and the trades, from the cache or from Kalshi
- `check_market` and `check_candles`: the data checks. `CHECK_NAMES` lists them
- `capture_scheduled_closes`: saves every open market's close time, for the rules to learn from

**The scheduled close is the only part that decides a trade,** and only while `config.BACKTEST_SCHEDULED_CLOSE` is on. Everything else is loaded and reported. Its rules:

- **A rule must reproduce every live close seen for its series.** It is one of the market's time fields plus one fixed offset.
- **It needs enough evidence:** at least 20 different markets (`config.SCHEDULED_CLOSE_MIN_OBSERVATIONS`) from at least 2 events (`config.SCHEDULED_CLOSE_MIN_EVENTS`). A market seen twice with one close counts once.
- **When several fields fit, `close_time` wins** (`CLOSE_RULE_PREFERENCE`). It fits only when every market closed on schedule, and then the rule changes nothing.
- **Apply a rule only to a market whose times are set the way the rule saw** (`close_rule_applies`): the gap between its latest and its expected expiration must be one the rule learned from. Kalshi has changed how it fills in these fields. Without this test, an older market's close could come out hours to weeks too late, and nothing after it would notice.
- **An answer before the market really closed is refused.** So is one with a field missing.
- **Whenever the answer is `None`, the backtest uses the close Kalshi recorded.**
- **Open limit:** game markets listed before Kalshi changed those fields (during 2026) keep their recorded close. What a live run saw for them cannot be checked.

**It must never:**

- **Save a market's record before it has fully settled.** Only `settled` and `finalized` records are cached, because a `determined` one can still lack its settlement fields.
- **Save trades that are not complete.** A file is written only when the reading reached its end and the trades add up to the market's total volume (`volume_fp`). A reading cut short gives `None`. One that reached its end but does not add up is handed back and not saved, and so is one whose total volume cannot be read. The pair database reads only saved trades, so it leaves that contract's net buying empty.
- **Count missing data as a failed check.** A check whose data is missing is skipped.
- **File a trade under the wrong hour.** A candle that ends at T holds trades from one hour before T up to, but not including, T.
- **Count a crossed candle as a failure.** A candle whose closing bid is above its ask is Kalshi's own data (`ANOMALY_NAMES`), and is reported apart.

## `depth_model.py`: made-up order books

Kalshi keeps no old order books. This file learns from saved snapshots how many contracts usually rest near the best price, and builds a likely book for any market and moment. The backtest sizes and sells over those books.

**Look first at:**

- `load_depth_model` and `fit`: read the snapshots and make the table. With no usable snapshot, `load_depth_model` gives `None` and a WARNING
- `book` and `bid_ladder`: build a book, and the bids a sale works through
- `can_start_at`: whether a ladder can start at a bid (1 to 99 cents)
- `volume_24h`: a market's trading in the last 24 hours
- `snapshot`: saves live order books, with read-only requests

**It must never:**

- **Price a real order.** No live module may import it.
- **Measure volume in two ways.** The snapshot and the backtest both call `volume_24h`. If they differed, a market would read the wrong row of the table. `pair_features._volumes` holds a second copy, because a file on the live path may not import this one; `tests/test_pair_features.py` holds the two equal, so change both.

Rules on other pages: [the modeled order book](../known-gotchas/backtest-valuation.md#the-modeled-order-book) and [its known limits](../known-gotchas/backtest-valuation.md#known-limits-of-the-modeled-book).

## `event_types.py`: what kind of event a market is about

`event_type_columns` reads a market's titles by fixed rules and gives its event type and who decides when it happens, as columns of 0 and 1. `pair_features.py` works out the columns with it. `model_page.py` and `input_definitions.py` read only its lists of names and meanings.

- **It reads titles only,** never a price, a date, a category or a result.
- **It imports only the standard library,** because live runs load it.
- **A changed rule changes a model's inputs.** See [Event types and deciders](../known-gotchas/pair-data-and-models.md#event-types-and-deciders).

## `pair_features.py`: how each column is worked out

The one definition of every column of the pair database. The database's writer, model training and live model scoring all use it, so a model is asked about live pairs exactly as it was taught.

**Look first at:**

- `SNAPSHOT_COLUMNS` and `COLUMN_MEANINGS`: the hourly columns, in table order, and what each means
- `CONTRACT_COLUMNS`: the hourly columns that each contract of a pair has on its own, without the `a_` or `b_`
- `contract_columns`: works out one contract's own hourly columns, for many hours at once
- `snapshot_columns`: works out every hourly column for all of a pair's hours at once. It takes each contract's own from `contract_columns` and adds the ones that compare the two
- `leg_history`, `trade_history`, `LaterContract`: what those two functions read
- `minutes_complete`: whether an hour's one-minute prices are all there. The database's writer and live scoring both ask it
- `contract_hours`, `pair_hours`: which hours one contract has, and which a pair has
- `contract_draw`: a fixed number for each hour of a contract, by which a share of all contracts' hours can be chosen
- `pair_columns`, `pair_paid`: the facts about a pair, and whether it paid
- `model_input_columns`: the columns a model may read

**It must never:**

- **Offer a model a column that gives the result away.** See [What a model may read](../known-gotchas/pair-data-and-models.md#what-a-model-may-read).
- **Work a column out in two places.** Both the writer and `model_live.build_row` call this file.
- **Import the backtester, the depth model or a dashboard.** Live runs load it.

**Easy to miss:**

- **The column lists are built when the file is imported,** from the windows in `config.py`. `snapshot_columns` and `contract_columns` refuse windows changed after that, so a test must not patch them alone.
- **Each contract's price at every minute is worked out once for a pair.** `snapshot_columns` hands the prices to `contract_columns` (`minute_prices`) and reads the gap's volatilities from them too. `contract_columns` does not check that they were made for its contract and its hours.

Rules on other pages: [adding or changing a column](../known-gotchas/pair-data-and-models.md#adding-or-changing-a-column), [how the hourly columns are measured](../known-gotchas/pair-data-and-models.md#how-the-hourly-columns-are-measured), [new data columns are on from the start](../key-patterns/code-rules.md#new-data-columns).

## `pair_db.py`: the pair database

Makes, writes and opens `pair_data.sqlite`.

**Look first at:**

- `write_pair_data`: builds the whole file from a list of potential pairs and a list of single contracts; a single contract it cannot store is counted, never a reason to refuse the build
- `open_read_only`: the one way to open it
- `files_beside`: the files another program left beside a database, also used for the models' forecasts
- `stored_pair_count`: how many pairs a file holds, for the check that a rebuild lost none
- `PotentialPair` and `PotentialLeg`: what the writer takes. `backtester.potential_pairs` makes them
- `PotentialContract`: a single contract with the question it asks, which the writer stores hour by hour. `backtester.potential_pairs` makes these too
- `META_KEYS`: the facts kept about each build

**It must never:**

- **Change the file in place.** See [The safe swap](../known-gotchas/pair-data-and-models.md#the-safe-swap).
- **Open it for writing from a reader.** See [Opening the database](../known-gotchas/pair-data-and-models.md#opening-the-database).
- **Hold every contract's candles at once.** See [The memory rule](../known-gotchas/pair-data-and-models.md#the-memory-rule).
- **Import `backtester`,** which imports it.

Rules on other pages: [writing the database](../known-gotchas/pair-data-and-models.md#writing-the-database), [contract A and what a pair paid](../known-gotchas/pair-data-and-models.md#contract-a-and-what-a-pair-paid).

## `model_wrappers.py`: parts of a saved model

Classes a trained model needs that scikit-learn and XGBoost lack, such as `EventStopNetwork` (the neural network), `ReshapedInputs`, `PriceStart`, `EveryEvent` and `EqualAverage`. A saved model file names its classes here.

The file of a single-contract model holds a `PairFromContracts`. It takes a pair's row, as every other model does, asks the model inside it about each of the two contracts, and works out the chance that the pair pays (`pair_chance`). `OwnPriceStart` holds the model inside close to its contract's own price, and `ContractInputs` is that model's first step.

- **Put a class a saved model needs here, never in `model_lab.py`.** A live run that opens the file loads this module and must not load the training code.
- **Raise a class's `VERSION` when a saved one would forecast differently.** Raise the version word of every switch that uses it as well. For `EventStopNetwork`, also raise the neural network's number in `config.MODEL_TRAINING_VERSIONS`. See [After you change the training code](../known-gotchas/pair-data-and-models.md#after-you-change-the-training-code).
- **Import it only inside a function.** It loads scikit-learn at its top.

## `model_lab.py`: trains the models

Trains the forecasting models on the pair database and tests each month by month. A full backtest and `--new-models-only` start it in a separate process, and it has a command line of its own.

**Look first at:**

- `train` and `train_in_process`: train here, or in a fresh process that gives its memory back
- `TrainingRun`: what a training hands the backtest
- `forecast_metrics` and `compare_forecasts`: score forecasts
- `would_buy`: when a forecast is high enough to buy
- `monthly_k`: the k a month's training pairs give
- `_contract_month`: one tested month of the single-contract models, from which contracts teach it (`_contract_plan`) to what it forecasts
- `unfinished_change` and `damaged`: whether another program's change to the forecasts is unfinished, and whether SQLite finds damage in them
- `daily_forecasts`, `scored_rows`, `contract_scored_rows`, `leg_rows`, `pair_facts`, `yardstick_hours`: the readers of `predictions.sqlite`

**It must never:**

- **Teach a month's model a pair or a contract whose outcome was not yet known.** See [What each month may learn from](../known-gotchas/pair-data-and-models.md#what-each-month-may-learn-from).
- **Keep using a model whose training code changed.** The key that decides this does not see the code, so you raise a version by hand. See [What is trained again](../known-gotchas/pair-data-and-models.md#what-is-trained-again).
- **Be imported by a live module,** or load scikit-learn, XGBoost or joblib when it is imported.
- **Keep a forecast from a file that does not match its checksum.** See [the forecasts file's checksum](../known-gotchas/pair-data-and-models.md#the-forecasts-files-checksum).
- **Write a models folder another training is writing.** The second one stops at once.

Rules on other pages: [the models folder and which files are trusted](../known-gotchas/pair-data-and-models.md#the-models-folder-and-which-files-are-trusted), [how forecasts are scored](../known-gotchas/pair-data-and-models.md#how-forecasts-are-scored), [checking a model file](../known-gotchas/pair-data-and-models.md#checking-a-model-file).

## `input_effects.py`: what each column does to a forecast

Five calculations for the Models page: `spreads_and_correlations`, `average_effects`, `shap_values`, `look_alikes` and `conditional_shap_values`. Each is handed rows of input columns, and all but the first and `look_alikes` a function that forecasts. `look_alikes` finds the similar hours that `conditional_shap_values` fills hidden columns from. `model_lab.py` calls them for each final model.

- **It knows nothing about the bot's own models,** so one method serves every kind. It imports numpy alone.
- **An empty value stays empty** when its column is moved.
- **Raise `model_lab._INPUT_EFFECTS_VERSION` with any change to the sums.** Otherwise the old figures stay on the page.

Rules on other pages: [what each input column does to a forecast](../known-gotchas/pair-data-and-models.md#what-each-input-column-does-to-a-forecast).

## `backtester.py`: replays the strategy on settled markets

Finds the pairs in the market history, decides which Mondays each could be bought on, and trades them with the live bot's own sizing code. It also makes the pair database's lists of pairs and single contracts. How it trades is in [the guide](../../guide/backtest.md#how-the-backtest-trades).

**Look first at:**

- `run_backtest_sweep`: the whole replay, as `backtest.py` calls it. It gives a `BacktestSweep`
- `potential_pairs`: the pair database's pairs and single contracts, and their downloads (hourly prices, one-minute prices, trades): the pairs' contracts first, then those in no pair
- `_prepare_candidates`: downloads the data and finds the pairs, once for every setting
- `_search_settled_pairs` and `_extract_pairs`: the pair search. `potential_pairs` shares it for the pair database
- `_entries_for_band` and `_find_entry`: the Mondays each pair may be bought on
- `_simulate_at_discount`: one simulation, day by day, with its purchases, sales, trims and payouts
- `_size_trade`: sizes one trade over a modeled book, through `scanner._enrich_pair` and `strategy.compute_trade`
- `_build_equity_curve` and `_open_value`: what the account is worth on each day
- `CapSweep`, `SellSweep`, `RebalanceSweep`, `CloseSweep`: runs made only when the page asks for them. `WeightSweep` is the same kind, for the other weightings
- `_category_k_results`, `_ranking_replays`, `_k_by_days_results`, `_model_results`: the comparisons made during a run

**It must never:**

- **Hold a second copy of a live rule.** Pairing, fees, sizing, selling, trimming and ladders come from the live functions. See [What the live run and the backtest must share](../known-gotchas/backtest-selling-and-rebalancing.md#what-the-live-run-and-the-backtest-must-share) and [Where the rules live](../known-gotchas/time-series-pairing.md#where-the-rules-live-and-the-order-they-run-in).
- **Trade a pair that is not a time-series pair.** `_find_entry` raises `ValueError` for one, and the two steps around it leave such a pair out with one WARNING that names it.
- **Find pairs in a second place.** The backtest's list and the pair database's both call `_search_settled_pairs`, once each.
- **Buy on a Monday using something only known later.** [The entry checkpoint](../known-gotchas/backtest-entries.md#the-entry-checkpoint-gotcha-one-moment-a-week) and [Which Monday a pair is bought on](../known-gotchas/backtest-entries.md#which-monday-a-pair-is-bought-on-dr-75) hold the rules. There are three known exceptions:
  - The volume cap reads the next day's trading. It can only make a trade smaller.
  - Per-category k's first days read a table that counts later outcomes. See [How the backtest builds its tables](../known-gotchas/per-category-k.md#how-the-backtest-builds-its-tables).
  - A market with no scheduled close is ranked on the close Kalshi recorded.
- **Decide a trade on the extra data.** The event facts, the data checks and `ExtraDataReport` are for the log and the page. `tests/test_backtester.py::TestExtraDataReport` checks that trades do not change with them.
- **Trade the saved live defaults in its own runs.** They size at the run's k and size cap. The saved settings are read once and named in the report. Only the per-category k runs, the two ranking replays, K by days and the model replays trade by them.

**Which close it reads.** `_maturity_close` is the one reader of a market's scheduled close, and gives the recorded close where there is none.

| What is decided | Close it uses |
|---|---|
| Days to maturity, the ranking, the order and gap of a pair on two events, the longest horizon | Scheduled, else recorded |
| "Skip if closing within" (`_buy_rule_close`) | Scheduled, else the wording's day, never recorded |
| Candle windows, the last day looked at, the early filter, the 32-day search, payouts | Recorded |
| The order and gap of a ladder inside one event | Neither: its stated deadlines |

- **Do not read the scheduled close anywhere else.** `tests/test_strategy.py::TestTimeSeriesKellyParity::test_ast_the_scheduled_close_has_one_reader_and_its_readers_are_listed` holds the list of readers. The K by days helpers are on it too.
- **`_find_entry` compares that order with the stated days (SW-09).** What it refuses there is on no log line; only `_extract_pairs` counts its own refusals. See [Stated days on two different events](../known-gotchas/time-series-pairing.md#stated-days-on-two-different-events-sw-09).

**Easy to miss:**

- **`None` and `False` differ for five settings:** `scheduled_close`, `stale_quote_max_age`, `max_volume_share`, `buy_min_days_to_close` and `same_event_ladders`. `None` reads the default as it is when the function runs, and `False` turns the rule off. For the first four, a bad value stops the run before the fetch.
- **A quiet market can look stale at the start of its window.** `_project_candles` counts trades and quote moves only from the first hour the backtest asked for. Until something moves, the stale-quote check refuses the market. This errs toward fewer trades.
- **`_project_candles` also cuts each candle to six fields to save memory.** A new rule that needs another candle field must add it there.
- **The five report-only fields of `BacktestTrade` do not count in comparisons** (`compare=False`): the two scheduled closes, the two quote ages and the share of the next day's volume. No trade may be decided on them. The page adds them to a chunk's key by name (`dashboard._TRADE_FIELDS`), so a new one the page shows goes there too.
- **`SIZE_CAP_SWEEP` is the one constant kept outside `config.py`.** See [The constants rule](../key-patterns/code-rules.md#the-constants-rule).

**Log lines that tell you the extra data's state:**

| Line starts | What it tells you |
|---|---|
| `Scheduled close:` | How many markets use a scheduled close, and why others do not |
| `Market details:` | How many pair markets have a full record |
| `Trades:` | How many pair markets' trades were read to the end. A WARNING counts the others. Trades that do not add up show under `Integrity check trade_volume` instead |
| `Integrity check` | One line for each check, 0 included, then up to 10 examples |
| `Data anomaly candle_crossed` | Crossed candles in Kalshi's own data, not a failure |
| `Markets with no readable volume ahead, not capped:` | Markets with an entry time whose next day of trading cannot be read. The volume cap does not limit a trade made then |
| `Report only —` | Pairs whose rules texts differ beyond their dates, and ladders whose event is a set of options that exclude each other |

Rules on other pages:

- Entries: [which pairs are looked at](../known-gotchas/backtest-entries.md#which-pairs-are-looked-at), ["Skip if closing within"](../known-gotchas/backtest-entries.md#skip-if-closing-within-in-the-backtest), [payout moments](../known-gotchas/backtest-entries.md#a-payout-counts-from-its-exact-moment-sw-21), [one open trade per ladder](../known-gotchas/ladders-and-held-pairs.md#the-ladder-rule-in-the-backtest)
- Money: [the equity curve](../known-gotchas/backtest-valuation.md#the-equity-curve-is-a-portfolio-value-dr-61), [open trades at market](../known-gotchas/backtest-valuation.md#open-trades-are-valued-at-market), [sharing one simulation between size caps](../known-gotchas/backtest-valuation.md#sharing-one-simulation-between-size-caps), [limits of the forecast](../known-gotchas/forecast.md#known-limits-of-the-forecast)
- Held positions: [selling early](../known-gotchas/backtest-selling-and-rebalancing.md#selling-early-the-rule), [trimming](../known-gotchas/backtest-selling-and-rebalancing.md#trimming-a-held-pair-the-rule), [the daily walk](../known-gotchas/backtest-selling-and-rebalancing.md#the-daily-walk), [when one run stands for several settings](../known-gotchas/backtest-selling-and-rebalancing.md#when-one-run-stands-for-several-settings)
- k: [how k̂ is measured](../known-gotchas/backtest-sweeps.md#how-k-hat-is-measured), [per-category k's tables](../known-gotchas/per-category-k.md#how-the-backtest-builds-its-tables), [K by days](../known-gotchas/pair-choice-and-k-by-days.md#how-the-backtest-measures-k-by-days), [the pair rankings](../known-gotchas/pair-choice-and-k-by-days.md#how-the-backtest-ranks-pairs)
- Changes: [adding a field to the saved sweep](../known-gotchas/backtest-sweeps.md#adding-a-field-to-the-saved-sweep), [adding a sweep dimension or a menu](../known-gotchas/backtest-sweeps.md#adding-a-sweep-dimension-or-a-filter-bar-menu), [the models' results layout](../known-gotchas/pair-data-and-models.md#the-models-results-layout), [the model replays](../known-gotchas/pair-data-and-models.md#the-model-replays), [the list of potential pairs](../known-gotchas/pair-data-and-models.md#the-list-of-potential-pairs)

## `treasury.py`: Treasury bill yields

Downloads the 8-week Treasury bill's yields from the Treasury's open data service. The reports' Sharpe and Sortino ratios subtract, for each day, the yield of the last auction by then. `load_risk_free_rates` is what they call, and `RiskFreeRates` is what they get.

- **It never raises.** It runs after hours of backtest. A failed download uses the last saved one, and with none the yields are "unavailable": the ratios subtract 0% and the page's header says so.
- **A slow Treasury server costs minutes, not the page.** One address that does not answer takes about 4 minutes.
- **It is for reports only.** Nothing may size, price or settle on it, and no file that places orders may import it.

The rule for the ratios is in [Sharpe and Sortino subtract the T-bill yield](../known-gotchas/backtest-valuation.md#sharpe-and-sortino-subtract-the-t-bill-yield).

## `dashboard.py`: builds the Backtest page

Turns a `BacktestSweep` into `backtest_dashboard.html` and the folder of files beside it. Many of the page's menus are simulated while the page is built, so a build can take hours. What a reader sees is in [the guide](../../guide/backtest.md#reading-the-backtest-page).

**Look first at:**

- `generate_dashboard`: the whole build, and the list of sections in page order
- The `_section_…` functions: one for each section
- `_walk_once`: reads every scenario once, and hands each to the parts of the page that need it
- `_ChunkVisitor`: packs each scenario's trades into a chunk, the data the page loads when that scenario is chosen
- `_filter_payload`, `_filter_bar_html` and `_FILTER_JS`: the filter bar's data, its menus and the page's script
- `_point_kpis`: the money figures of one run. The Models page uses it too
- `_live_rule_html`: the header line that says how to show the saved live settings
- `_publish_page`: puts a finished page and its folder in place

**It must never:**

- **Write the saved live defaults, or start a run.** The page only tells the dashboard's Trading tab what was chosen. See [The filter bar and the Trading tab](../known-gotchas/backtest-sweeps.md#the-filter-bar-and-the-trading-tab).
- **Let the script and Python show different figures.** For a mix of categories and tags, `_FILTER_JS` adds up the figures itself. Change a figure in both, and keep `tests/test_dashboard.py::TestMixedSelection` passing. See [The filter bar](../known-gotchas/backtest-sweeps.md#the-filter-bar).
- **Change a chunk's profit, stake or slippage without `weightRows`.** The page's script works out each trade's contract pairs from those three for the "Returns by contract weighting" graph, which Python only draws empty (`_section_weight_returns`). `tests/test_dashboard.py::TestWeightGraph` checks the counts against the simulator's own.
- **Add up a group with pandas.** Use `_compensated_sum` or `_group_sums`, which the script repeats step for step. pandas 3.1 adds some groups in another order, and the last digit can differ. `tests/test_dashboard.py::TestGroupSumsAreThePagesOwn`
- **Hold every chunk in memory.** See [Chunks wait on disk](../known-gotchas/backtest-sweeps.md#chunks-wait-on-disk-while-the-page-is-built).
- **Replace a page without its folder.** The two are swapped together under a lock, and a failed build leaves the earlier page and folder. See [The files beside the page](../known-gotchas/backtest-selling-and-rebalancing.md#the-files-beside-the-page).
- **Lose the page because the filter bar or one menu failed.** Each costs only itself, with one WARNING and a notice on the page. The one exception is a chunk that cannot be saved to disk: that stops the build and leaves the earlier page.

**What a caller must hand it:**

- **`risk_free`:** without it every ratio subtracts 0%, and the header says so.
- **`balance_source`:** where the starting balance came from, for the header.
- **`period_end`:** the UTC day the run finished. Without it, a page rebuilt later would name today as the end of the period.
- **`series_categories`:** the listing read for this run, so the page files trades as the run did.
- **`workers` above 1 only under a `__main__` guard.** See [Worker processes](../known-gotchas/backtest-selling-and-rebalancing.md#worker-processes).

**Files it writes beside the page, for the Trading tab.** No live run reads them by itself.

| File | What it holds | When an old one is removed |
|---|---|---|
| `backtest_filter_names.json` | The categories and tags in the Exclude menus | When the bar could not be built, the list is too long, or the write fails |
| `k_table.json` | The per-category k table, when its four runs exist | By a full run without them, never by a rebuild |
| `k_by_days.json` | The k measured for each group of days | By a full run that measured none, never by a rebuild for that reason. See [how it is measured](../known-gotchas/pair-choice-and-k-by-days.md#how-the-backtest-measures-k-by-days) |

- **`backtest_filter_names.json` leaves out any name the defaults server would refuse** (`_sync_refused`), because the server refuses a whole file that holds one.

Rules on other pages: [label coverage](../known-gotchas/backtest-sweeps.md#label-coverage-on-the-page-dr-66), [the scenario explorer](../known-gotchas/backtest-sweeps.md#the-scenario-explorer), [the live rule on the page](../known-gotchas/backtest-sweeps.md#the-live-rule-on-the-page-and-in-the-log), [the Sell and Rebalance menus](../known-gotchas/backtest-selling-and-rebalancing.md#the-sell-and-rebalance-families), [per-category k on the page](../known-gotchas/per-category-k.md#on-the-backtest-page), [the model menus](../known-gotchas/pair-data-and-models.md#the-backtest-tabs-model-menus).

## `parallel.py`: worker processes

Runs the page's simulations in several processes at once. It knows nothing of what a task does. `dashboard.py` uses it for the Rebalance, "Skip if closing within" and Sell menus and the other weightings.

**Look first at:** `WorkerSlots`, which holds the workers, `worker_count`, which says how many fit this machine, and `code_hashes`, which finds a file changed since the run began.

**It must never:**

- **Run a task that crashed a worker in the main process.** A second crash there would end the backtest. The task runs once more, alone in a worker, and is then given up.
- **Share one pool between the workers.** When a process of a shared pool dies, the whole pool is lost and nothing says which task it was on.

Rules on other pages: [when a worker fails](../known-gotchas/backtest-selling-and-rebalancing.md#when-a-worker-fails), [settings a worker is handed](../known-gotchas/backtest-selling-and-rebalancing.md#settings-a-worker-is-handed).

## `resume.py`: keeps a stopped build's work

Keeps the finished parts of a page build on disk, so `--dashboard-only` can go on from them after a crash. `open_kept` opens the folder and `KeptWork` reads and fills it. `new_models.py` refuses to start while a stopped build has one.

- **Never mix results of two runs or two versions of the code.** The folder is named for the saved run, every file of the package, Python and the main libraries.
- **Two builds never share a folder.** Each holds a lock on its own.

See [Taking up a stopped build](../known-gotchas/backtest-selling-and-rebalancing.md#taking-up-a-stopped-build).

## `eda.py`: builds the Data page

Counts what `backtest_cache/` holds and draws `eda_dashboard.html`. `backtest.py` calls it right after the Backtest page (`--no-eda` skips it), and it runs on its own as `python3 -m kalshi_betting.eda`. What the page shows is in [the guide](../../guide/backtest.md#data-page).

**Look first at:**

- `load_or_build_summaries` and `summarise_slice`: count each day file once and keep a small summary
- `merge`: adds the summaries up, under each category and tag
- `summarise_candles`: the prices some hours before a market closed, for the calibration charts
- `inventory`: the table of what is in the cache folder
- `khat_view`: the k̂ figures
- `build_eda_page`: the page

**It must never:**

- **Stop the backtest.** A step that fails is one WARNING and a line on the page.
- **Work out k̂ by itself.** `khat_view` calls the Backtest page's own functions, so the two pages cannot disagree.
- **Save a summary of a file it could not read.** The file is named on the page and read again next time.
- **Import `backtester`, `dashboard` or plotly at the top.** They load inside `khat_view` and `_plotly`, so worker processes stay small.
- **Use more than one worker outside a `__main__` guard.** Its workers are started, never forked.

**Raise a version when you change what is saved:**

| Constant in `config.py` | Raise it when you change | Effect |
|---|---|---|
| `EDA_SUMMARY_VERSION` | What a day file's summary holds | The next build reads every day file again |
| `EDA_CANDLE_FACTS_VERSION` | What is kept for each candle file | The next build reads every candle file again |
| `EDA_KHAT_VERSION` | How the k̂ figures are saved | The page hides the old ones until the next backtest |

**How it counts:**

- **An archive day counts only markets settled before that file's own cutoff.** This is the rule the market list uses.
- **A live day counts only when it ends after the newest archive cutoff,** so no day counts twice.
- **A live day's summary outlives its file.** It is kept until the archive reaches the end of that day, because the live day files are deleted before the archive is read again.
- **The build has one hour** (`config.EDA_BUILD_DEADLINE_SECONDS`) once its workers start. Day files left over are named "not summarised in time" and read next time. Without workers there is no limit.
- **A price counts only from a quote at most 24 hours old, in a book at most 10 cents wide** (`config.EDA_PRICE_MAX_AGE_HOURS`, `config.EDA_MAX_BOOK_WIDTH`). A 99-cent ask with no bid says only that nobody offered less. In the saved data, of the prices of 95 cents or more a day before the close, only 251 of 3,526 with no YES bid settled Yes, against 1,243 of 1,268 in books at most 10 cents wide.

**Known limits:**

- A market that appears in two day files counts twice.
- A candle file made after its day was summarised is left out until that day is read again.
- Titles, deadline wording and ladders are as they were when the day was summarised.
- The close is the one Kalshi recorded, so a price one hour before it can already show the result.
- A real YES bid of 1 cent looks like no bid. A book 10 to 11 cents wide with such a bid therefore counts as too wide.

## `pair_page.py`: builds the Pairs page

Draws `pair_data_page.html` from the pair database. `backtest.py` calls `build_pair_page` after the Data page, and after `--pair-data-only`. `_SECTIONS` lists the page's sections in order.

- **It only reads,** through `pair_db.open_read_only`, and reports. No trade depends on it.
- **A failed build costs only this page,** with one WARNING.
- **k̂ and the pair rules come from the functions the bot uses,** never a copy.

Rules on other pages: [how it counts](../known-gotchas/pair-data-and-models.md#how-it-counts), [rules for changing it](../known-gotchas/pair-data-and-models.md#rules-for-changing-it).

## `model_page.py`: builds the Models page

Draws `model_dashboard.html` from the models' results in a `BacktestSweep`. `backtest.py` calls `build_model_page` last, and `new_models.py` calls it after an update. `_SECTIONS` lists the page's sections in order.

- **It only reports.** It trains nothing and replays nothing.
- **Money figures come from `dashboard._point_kpis` and scores from `model_lab`,** so the pages agree.
- **A failed build costs only this page,** with one WARNING.

Rules on other pages: [the Models page](../known-gotchas/pair-data-and-models.md#the-models-page), [the models' results layout](../known-gotchas/pair-data-and-models.md#the-models-results-layout).

## `input_definitions.py`: what each input column means

`DEFINITIONS` gives every column the models read a short meaning in everyday words, and a formula where one helps. The Models page shows it when the pointer rests on a column.

- **Change a definition with the code that works its column out,** in the same commit. `tests/test_input_definitions.py` works each formula of the reshaping step out by hand.
- **It is its own file on purpose:** no training or simulator code reads it, so a new wording never asks for a new backtest.

## `glossary.py`: the pages' Terms sections

Holds what each score and word on the pages means and why it helps. `TERMS` is the list, `terms_for` gives one page's entries, and `terms_section_html` draws them.

- **Change a figure's arithmetic and its entry in the same commit.** An entry says how this code works the figure out.
- **Numbers here are typed by hand,** because the file imports only the standard library. When you change a tier floor, the 168-hour quote age, the 14-day settlement rule, the model cap and floor (`MODEL_PROBABILITY_BOUNDS`, which also names the "At the 99.9% cap" entry), the held-back fifth (`MODEL_VALIDATION_SHARE`) or its 30 event groups (`MODEL_MIN_VALIDATION_EVENTS`) in `config.py`, change it here too. `tests/test_glossary.py` compares them.
- **The "Rebalance" entry must not name a number of days.** The wait is picked on its own menu.

## `new_models.py`: updates only the models

Adds newly changed models to the last full backtest without running it again (`--new-models-only`). `backtest.py` calls `run`.

**Look first at:**

- `starting_checks`: everything checked before any training
- `train_again`: trains, and checks that the rest of the run still fits
- `bring_up_to_date` and `results_for`: work out the new results
- `publish`: puts the page, the Models page and the saved run in place together
- `Refused`: the reason and the remedy the command prints

**It must never:**

- **Go on when it is not sure.** Any doubt raises `Refused`, and nothing is changed.
- **Send a request, read the account or read the saved live settings.** It uses the settings the saved run kept.
- **Copy a function of `backtester`, `dashboard` or `backtest`.** It calls their private functions on purpose, so its results are the ones a full run would give. Renaming one of those breaks it.
- **Be imported at the top of `backtest.py`.** This file imports `backtest`, so `backtest` imports it inside a function.

Rules on other pages: [what it checks](../known-gotchas/pair-data-and-models.md#what-it-checks), [rules for changing the update](../known-gotchas/pair-data-and-models.md#rules-for-changing-the-update).
