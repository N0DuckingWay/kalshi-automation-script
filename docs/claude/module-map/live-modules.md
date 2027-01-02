# Live modules: where to look before you change one

This page is for someone about to change a file that live runs use. For each file it gives the functions to look for first, what the file must never do, and the notes page that holds each rule.

What each file does for a reader new to the bot is in [the architecture guide](../../guide/architecture.md#live-trading). What imports what is on [the dependencies page](dependencies.md).

## In this file

- [Before any change here](#before-any-change-here)
- [`scheduler.py`: starts the runs](#schedulerpy-starts-the-runs)
- [`main.py`: one run from start to end](#mainpy-one-run-from-start-to-end)
- [`config.py`: settings and formulas](#configpy-settings-and-formulas)
- [`run_lock.py`: one real-money run at a time](#run_lockpy-one-real-money-run-at-a-time)
- [`model_live.py`: scores pairs with a trained model](#model_livepy-scores-pairs-with-a-trained-model)
- [`auth.py`: signs in and reads the balance](#authpy-signs-in-and-reads-the-balance)
- [`_http.py`: sends requests](#_httppy-sends-requests)
- [`scanner.py`: reads Kalshi and finds pairs](#scannerpy-reads-kalshi-and-finds-pairs)
- [`seller.py`: plans sales, trims and add-ons](#sellerpy-plans-sales-trims-and-add-ons)
- [`strategy.py`: sizes and picks trades](#strategypy-sizes-and-picks-trades)
- [`trader.py`: sends the orders](#traderpy-sends-the-orders)
- [`reporter.py`: writes the trade log and the run result](#reporterpy-writes-the-trade-log-and-the-run-result)
- [`memory_use.py`: logs memory use](#memory_usepy-logs-memory-use)
- [`__init__.py`: marks the package](#__init__py-marks-the-package)

## Before any change here

- **Read [What not to do](../what-not-to-do.md) in full** before you touch trading, fee, sizing or order code.
- **Check whether the backtest uses the function too.** Many rules have one definition for both. [Rules with one definition](dependencies.md#rules-with-one-definition) lists the main ones.
- **Check which name a test patches.** Several modules copy a constant when they are imported, so patching `config` changes nothing there. See [Which name to patch in a test](../key-patterns/code-rules.md#which-name-to-patch-in-a-test).

## `scheduler.py`: starts the runs

A program that stays running and starts `main.py --mode prod` at each time in `config.SCHEDULER_RUN_TIMES`: every hour from 01:00 to 23:00 Pacific. It never imports `main`; each run is a separate process.

**Look first at:**

- `run_job`: one run, from claiming its time slot to acting on its exit code
- `_guarded_job`: wraps every job, so no error can end the scheduler
- `_maybe_catch_up`: runs a slot that was missed while the scheduler was down
- `_HeldStops`: holds a stop request until the run in progress ends
- `_start_data_pull`: starts the hourly data pull, when it is on

**It must never:**

- **Register a job without `_guarded_job`** (DR-59). See [Every job goes through the job guard](../known-gotchas/scheduler-and-credentials.md#every-job-goes-through-the-job-guard-dr-59).
- **Start two runs for one time slot** (BS-17). See [One run per time slot](../known-gotchas/scheduler-and-credentials.md#one-run-per-time-slot-bs-17).
- **Pass on a stop at once during a run.** That could kill the run between a pair's two orders. See [Stopping the scheduler](../known-gotchas/scheduler-and-credentials.md#stopping-the-scheduler).
- **Treat two exit codes alike.** See [What the scheduler does with a run's exit code](../known-gotchas/scheduler-and-credentials.md#what-the-scheduler-does-with-a-runs-exit-code).
- **Start a run because of a mistyped command.** `_parse_args` refuses everything but `--log-file-only` and `--help` before it takes the lock.

## `main.py`: one run from start to end

Runs one scan, in dev or production, and ends with the exit code the scheduler reads. The steps in order are in [Live Trading Data Flow](../../guide/architecture.md#live-trading-data-flow).

**Look first at:**

- `main`: flags, settings, model file, log, lock and exit code, in that order
- `_run_prod` and `_run_dev`: the two kinds of run
- `_resolve_live_settings`: the saved defaults with this run's flags laid over them
- `_build_parser`: every flag. Tests call it, so a renamed flag shows up there
- `_checked_positions_value`: decides whether Kalshi's value of the open positions may be used for sizing
- `_markets_always_kept`: the markets the fetch must keep whatever their price

**It must never:**

- **Trade without saved live defaults,** or fall back to the toggles in `config.py`. See [Saved live defaults](../key-patterns/live-defaults-and-dashboard.md#saved-live-defaults-no-file-no-live-run).
- **Trade a model file that failed its checks.** In model mode `main` loads the pinned file with `model_live.load_pinned_model` before logging, the lock or any request, and exits 2 when the file is refused. This holds for every kind of run, real money included. See [Model mode](../known-gotchas/pair-data-and-models.md#model-mode-dr-82).
- **Send an order without the live-run lock,** or take the lock for a run that sends none. See [Give the live-run lock only to runs that send orders](../what-not-to-do.md#give-the-live-run-lock-only-to-runs-that-send-orders).
- **Buy before it has sold.** See [Where selling sits in a run](../key-patterns/selling-and-rebalancing.md#where-selling-sits-in-a-run).
- **Look at a sale or a pair before `_attach_fee_multipliers` has run.** See [Fee multipliers](../key-patterns/code-rules.md#fee-multipliers).
- **Buy when it cannot tell what is held.** The run then buys no time-series pair and exits 40. See [When the ladder rule stops all buying](../known-gotchas/ladders-and-held-pairs.md#when-the-ladder-rule-stops-all-buying-exit-40).
- **Size on a value of the positions that the held contracts cannot back.** See [When Kalshi's value of the positions is refused](../key-patterns/sizing.md#when-kalshis-value-of-the-positions-is-refused).
- **Say it scanned when it read nothing** (TS-01, exit 30). See [A run that scanned nothing](../key-patterns/code-rules.md#a-run-that-scanned-nothing-30).

**Easy to miss:**

- **Some flags clear other settings, and removed flags still exit 2 with a reason.** Keep both when you change the parser: a setting left behind would be refused, and a defaults server running older code needs a clear answer. See [Rules for these flags](../run-commands.md#rules-for-these-flags).
- **The order at the end of a run matters.** `main` first logs the caffeinate and memory lines, so a warning in them reaches the result file. Then it writes that file, stops collecting warnings, and only then releases the lock. Nothing trades after that.
- **The lock does not guard the result file.** `main` removes an old file at that path before it takes the lock, and a run refused with exit 50 still writes its own result. Give each run a path of its own.

## `config.py`: settings and formulas

Every constant, the run's settings (`LiveSettings`), the saved-defaults file, and the formulas for fees, chances and sizes that the live bot and the backtest share.

**Look first at:**

- `LiveSettings`, `read_saved_live_defaults`, `save_live_defaults`: the settings and their file
- `fee_per_pair_approx`, `fee_leg_exact`, `confirmed_fee_multiplier`: fees
- `pair_interval_discount`, `time_series_profit_prob`, `model_interval_discount`: a pair's k and its chance of paying
- `kelly_budget`, `max_kelly_fraction`, `pair_size_cap`: the most a trade may spend
- `time_series_spread_refusal`, `trade_filter_for`, `closes_far_enough`: what a run may buy
- `kelly_trim_count`, `rebalance_rested`, `price_move_reached`, `take_profit_reached`: selling and trimming
- `expected_monthly_return`: the score that ranks pairs

**The rules for its values:**

- **Constants live here and nowhere else.** See [The constants rule](../key-patterns/code-rules.md#the-constants-rule) and [Values easily confused](../key-patterns/code-rules.md#values-easily-confused-with-one-another).
- **The toggles here are not the live defaults.** See [config.py's toggles are not the live defaults](../key-patterns/live-defaults-and-dashboard.md#configpys-toggles-are-not-the-live-defaults).
- **Only `save_live_defaults` writes the saved file,** and only the defaults server calls it. See [Who may read and write the file](../key-patterns/live-defaults-and-dashboard.md#who-may-read-and-write-the-file).
- **Change the fee formula in both fee functions or in neither.** See [Two-stage fee calculation](../key-patterns/code-rules.md#two-stage-fee-calculation).

**When you add a live setting:**

- **Add it to `_OPTIONAL_TOGGLES`** when older saved files lack it. If a missing value must not mean "off", add what it does mean to `_UNSAVED_TOGGLE_VALUES`. See [What the file holds](../key-patterns/live-defaults-and-dashboard.md#what-the-file-holds-and-what-a-missing-setting-means).
- **Add it to `live_settings_argv`,** which writes all eighteen settings as flags for a run the defaults server starts. A setting missing there would silently come from the saved file. Excluded names are written as `--exclude-category=NAME`, so a name that starts with "-" is still read as a name.
- **Add it to `rebalance_change_warnings`** when changing it can sell held pairs. See [Settings changes that sell held pairs](../key-patterns/selling-and-rebalancing.md#settings-changes-that-sell-held-pairs).

**When you change a saved format:**

- **`BACKTEST_SWEEP_FORMAT`** must change whenever the saved sweep's keys or its saved classes change. Otherwise an older file loads and is misread. See [Adding a field to the saved sweep](../known-gotchas/backtest-sweeps.md#adding-a-field-to-the-saved-sweep).
- **`EDA_SUMMARY_VERSION`, `EDA_CANDLE_FACTS_VERSION` and `EDA_KHAT_VERSION`** must go up when the Data page's saved files change shape. The first two make the next build work the files out again. The third hides the old k figures until a backtest saves new ones.

**Easy to miss:**

- **`installed_model_libraries`, `read_model_manifest` and `check_model_pin` use only the standard library.** The defaults server and the scheduler call them and must not load scikit-learn. Keep it that way.
- **`DEFAULTS_SERVER_SPREAD_BANDS` looks like a copy of the backtest's grid, on purpose.** Live modules may not name the backtest's band constants, so the server's list has a name of its own. It lists choices for a person and never decides a trade.
- **Most paths here are read when they are used** (`LIVE_DEFAULTS_FILE`, `LIVE_RUNS_DIR`, `MODELS_DIR`, `PAIR_DATA_FILE`, the lock files), so tests can point them elsewhere. Keep it so: do not copy one into another module's constant.
- **A few modules hold a path of their own, fixed at import:** `reporter.PROD_LOG_PATH` (the trade log), `historical.CACHE_DIR`, `scheduler._SCHEDULER_LOG_PATH` and the key files in `auth`. A test must patch those in that module; patching `config` would leave it writing to the real file.
- **`KELLY_TRIM_MAX_BID_DROP` must equal the last of `DEPTH_MODEL_DISTANCES`,** or live trims and backtest trims reach different depths. `tests/test_seller.py::TestTrimParityWithTheBacktest` checks it.
- **`create_new_output` never overwrites a file** (TS-18). Use it for every generated workbook.
- **`count_text` writes a contract count in full.** Python's `%g` would print 1234567 as 1.23457e+06, so do not use it for counts.

## `run_lock.py`: one real-money run at a time

File locks that keep two programs from doing the same job at once. `main`, the V2 probe, the scheduler, the data pull and the backtest commands take them; the defaults server only checks them.

**Look first at:**

- `acquire`: the live-run lock
- `acquire_scheduler`, `acquire_data_pull`, `acquire_backtest`: the other three
- `held` and `holder`: whether a run is going, and which one

**The rules:**

- **The live-run and scheduler locks must never move under the project folder.** See [Locks](../known-gotchas/scheduler-and-credentials.md#locks).
- **`holder()` is for messages only.** Its record stays in the file after a run ends, so only the lock itself says whether a run is going.
- **`held()` answers yes when it cannot check,** for example when the file cannot be opened. A caller then refuses instead of guessing.
- **`held()` takes a shared lock for an instant,** so `acquire` must keep trying for longer than that. Otherwise a check could stop a run that is starting.
- **`acquire_backtest` has no bearing on live runs.** It keeps two backtest commands in one checkout from writing the same files.
- **Two opens in one process shut each other out too.** Tests rely on it.
- **Runs on another computer are not covered.** Nothing stops two computers trading the same account at once.

## `model_live.py`: scores pairs with a trained model

In model mode, loads the one model file a run is pinned to and gives each pair that model's chance of paying. `main` uses it in every run in model mode, real-money and scheduled runs included. `model_lab` uses its `forecast`, so training and trading read a model the same way.

**Look first at:**

- `load_pinned_model`: checks the file, then opens exactly the bytes it checked
- `score_pairs`: the chance for each pair to buy or add to
- `HeldScorer`: the chance for a held pair, when a trim asks
- `build_row`: one pair's inputs, built as the pair database builds them
- `CandleReads`: each market's hourly candles, one-minute candles and trades, each read at most once a run and only when the model needs them

**It must never:**

- **Open a file before its fingerprint and library versions have passed.** Opening a pickled file runs code from it.
- **Give a pair a chance when any test fails.** A pair with no chance is not bought, added to or trimmed, and nothing falls back to k. Old quotes, or quotes that moved more than `config.MODEL_MAX_QUOTE_DRIFT` (2 cents), fail the test.
- **Work out an input column itself.** Every column comes from `pair_features`, so a live row equals a training row.

All of these are part of [Model mode](../known-gotchas/pair-data-and-models.md#model-mode-dr-82).

## `auth.py`: signs in and reads the balance

Builds the signed client every request goes through, and reads the cash on each shard (a separate section of the exchange with its own cash) with Kalshi's value of the open positions.

**Look first at:**

- `build_client`: the keys, the connection's retry settings and its time limit
- `read_account_balance`: the balance read a run starts from, tried again on a passing error
- `read_shard_balances`: the same read sent once, for the transfer check only
- `_balance_cents_by_shard`: turns the reply into whole cents, rounded down

**It must never:**

- **Let the connection library send a POST again.** An order could then fill twice (SW-01). See [An order is never sent twice by the connection library](../known-gotchas/orders-and-v2.md#an-order-is-never-sent-twice-by-the-connection-library-sw-01).
- **Send a request with no time limit** (SW-02). See [Every request has a time limit](../known-gotchas/orders-and-v2.md#every-request-has-a-time-limit-sw-02).
- **Pick a balance field with `or`** (TS-16). A real 0 would be skipped for an older field. See [The balance read](../known-gotchas/kalshi-api-and-shards.md#the-balance-read).
- **Add the cash to Kalshi's positions value, or treat an unread value as an error.** See [Money units](../key-patterns/code-rules.md#money-units).
- **Pass keys as arguments to `KalshiClient`.** See [The client patch](../known-gotchas/scheduler-and-credentials.md#kalshiclient-monkey-patch-pattern) and [How the API keys are found](../known-gotchas/scheduler-and-credentials.md#how-the-api-keys-are-found).

## `_http.py`: sends requests

The retry wrapper for reads, the raw-reply reader, the signed request for routes the Kalshi library lacks, and one-line descriptions of errors.

**Look first at:**

- `api_call_with_retry`: for reads only
- `fetch_json_page` and `signed_request_json`: one request, parsed as JSON
- `api_error_summary` and `api_error_payload`: what went wrong

**The rules:**

- **Never send an order, a sale or a transfer through `api_call_with_retry`.** See [Orders, sales and transfers are sent once](../key-patterns/code-rules.md#orders-sales-and-transfers-are-sent-once).
- **`_check_and_parse` must keep raising on an empty success reply.** An empty object would read as "the account holds nothing". See [Which readers check for a reply that is not an object](../known-gotchas/kalshi-api-and-shards.md#which-readers-check-for-a-reply-that-is-not-an-object).
- **Log a failed request with `api_error_summary`, never with the exception's own text** (TS-02). That text runs over many lines and lists every response header. The summary is one printable line with a length limit, and never raises. The trade log's notes need that too, since a workbook cell refuses control characters.
- **Read an error reply only through `api_error_payload`.** It finds the code that says a fill-or-kill order was killed, and the one that says a signature expired. A second reader could miss either.

## `scanner.py`: reads Kalshi and finds pairs

Reads markets, order books, holdings, settlements and fills, forms the time-series pairs and prices them. It also holds the price and side rules `trader` uses, because it may not import `trader`. The backtest uses its pairing rules.

**Look first at:**

- `fetch_open_events_with_markets`, `check_shard_coverage`: the market fetch and whether it saw every shard
- `find_time_series_pairs`: every rule a new pair must pass
- `enrich_with_orderbook_prices`: prices the pairs from their order books
- `validate_pair_price`: the last look at a trade's books, before cash is moved and orders are sent. `trader.pre_execution_check` calls it
- `leg_sides`, `leg_prices`: which side each leg buys, and at what price
- `v2_limit_price`, `v2_top_of_grid_price`, `unwind_reach`: order limits and what an unwind could buy back
- `get_held_positions`, `held_pairs`, `held_pair_kind`, `resolve_held_ladders`: what the account holds

**It must never:**

- **Import `trader`.** See [Do not import `trader.py`](../what-not-to-do.md#do-not-import-traderpy-from-scannerpy-or-strategypy).
- **Use the Kalshi library's own reply classes.** See [Read Kalshi's raw replies](../known-gotchas/kalshi-api-and-shards.md#read-kalshis-raw-replies-never-the-sdks-models).
- **Walk a listing without a page limit.** See [Every listing walk is bounded](../known-gotchas/kalshi-api-and-shards.md#every-listing-walk-is-bounded).
- **Leave a market out of the run except through `never_paired`.** See [Leave a market out of the run's list](../what-not-to-do.md#leave-a-market-out-of-the-runs-list-only-through-scannernever_paired).
- **Change a pairing rule on one path only.** See [Where the rules live](../known-gotchas/time-series-pairing.md#where-the-rules-live-and-the-order-they-run-in).
- **Order two rungs of one event by closing time** (DR-73). See [Deadline ladders inside one event](../known-gotchas/time-series-pairing.md#deadline-ladders-inside-one-event-dr-73).
- **Price a pair other than a time-series pair.** `leg_sides` raises `ValueError`. See [Time-series legs and submission order](../key-patterns/pair-finding.md#time-series-legs-and-submission-order).
- **Give a held same-title pair a kind.** See [Do not give a held same-title pair a kind](../what-not-to-do.md#do-not-give-a-held-same-title-pair-a-kind).
- **Let a levels cut or a crossed-book check go.** See [Keep enrichment's crossed-book guards](../what-not-to-do.md#keep-enrichments-crossed-book-guards-and-fee-truncation).

**Easy to miss:**

- **A missing event ticker is read two ways.** The finder treats a market with none, beside one that has one, as two events. `held_pair_kind` gives no kind when either is missing, so such a pair could be bought but never trimmed.
- **`held_positions_bid_value` is a lower bound.** A holding it cannot price counts as $0, never as what it cost.
- **`get_settlements` returns `None` for a list it could not read whole.** A single record it cannot read is left out and counted in `unreadable_out`, because that record may be the paid-out partner a sale looks for.
- **`validate_pair_price` logs `Pre-execution prices for …` for every trade whose two order books it could read,** before it decides anything. That line shows how far a price moved since the scan, even when the trade goes ahead. A trade dropped earlier has only its WARNING.

## `seller.py`: plans sales, trims and add-ons

Decides which held positions to sell, how much of a grown pair to trim, and which held pairs may be added to. It sends no order: `main` hands its plans to `trader.sell_positions`.

**Look first at:**

- `plan_sales`: whole positions that have reached the sell level
- `plan_trims`: part of a pair, or of a lone leg, past its Kelly share
- `plan_add_ons`: the held pairs this run may buy more of
- `SalePlan`: what `trader` and `reporter` read

**It must never:**

- **Sell when it is unsure.** See [Do not let live selling fail open](../what-not-to-do.md#do-not-let-live-selling-fail-open) and [Live selling: the rule](../key-patterns/selling-and-rebalancing.md#live-selling-the-rule).
- **Trim when it is unsure.** See [When a run trims nothing](../key-patterns/selling-and-rebalancing.md#when-a-run-trims-nothing) and [When one position is not trimmed](../key-patterns/selling-and-rebalancing.md#when-one-position-is-not-trimmed).
- **Pass a pair for adding when a check failed** (DR-77). See [Which held pairs may be added to](../known-gotchas/ladders-and-held-pairs.md#which-held-pairs-may-be-added-to).
- **Hold its own copy of the sell or trim arithmetic.** It is in `config`, shared with the backtest. Three classes in `tests/test_seller.py` compare the two paths: `TestParityWithTheBacktest`, `TestTrimParityWithTheBacktest` and `TestAddOnParityWithTheBacktest`.
- **Trim a model-mode pair at anything but the model's chance** (DR-82). See [Never price a model-mode pair at a k](../what-not-to-do.md#never-price-a-model-mode-pair-at-a-k).

**Easy to miss: pass the run's one read of the fills as `fills=`** to `plan_trims` and `plan_add_ons`. Left out, each reads the live list again, without the archived fills, and can judge a rested pair differently.

## `strategy.py`: sizes and picks trades

Works out how many contracts of each pair to buy, then picks trades until the cash runs out. The backtest sizes with the same `compute_trade`.

**Look first at:**

- `compute_trade`: one pair's size, or `None`. A refused add-on always logs why, and so does a new pair with no k or no forecast. A new pair that no size fits logs a line only with per-category k, K by days or model mode on
- `_evaluate_size`: every check on one contract count
- `pair_k`: the k a pair is sized at
- `select_portfolio`: which trades to take, in what order
- `TradeSpec`: what `trader` receives

**It must never:**

- **Import `trader`.** See [Do not import `trader.py`](../what-not-to-do.md#do-not-import-traderpy-from-scannerpy-or-strategypy).
- **Size a trade past what its unwind could buy back** (DR-80). See [Buy only what an unwind could buy back](../key-patterns/sizing.md#buy-only-what-an-unwind-could-buy-back-dr-80).
- **Size past what the order can reach** (TS-08). See [Buy only what the order can reach](../key-patterns/sizing.md#buy-only-what-the-order-can-reach-ts-08).
- **Leave the fee out of Kelly's denominator** (DR-62). See [Kelly's denominator includes the fee](../key-patterns/sizing.md#kellys-denominator-includes-the-fee-dr-62).
- **Forecast from anything but the mid spread** (DR-78). See [What the forecast is](../known-gotchas/forecast.md#what-the-forecast-is-dr-78).
- **Read a pair's k except through `config.pair_interval_discount`** (DR-81, DR-82). See [Where a pair's k is read](../known-gotchas/per-category-k.md#where-a-pairs-k-is-read).
- **Spend more than the cash,** though it sizes on the portfolio value. See [Size on the portfolio value, spend only cash](../key-patterns/sizing.md#size-on-the-portfolio-value-spend-only-cash).

**Easy to miss: always pass `held_ladders` to `select_portfolio`.** It defaults to an empty set, so a call without it blocks no ladder and raises no error (DR-76). See [In the selection](../known-gotchas/ladders-and-held-pairs.md#in-the-selection).

## `trader.py`: sends the orders

Checks each price again, moves cash between shards, sends each pair's two orders, and buys the first leg back when the second does not fill. It also sends the sales. **It is the only file in a live run that sends an order.** The V2 probe, which a person runs by hand, is the other one in the project.

**Look first at:**

- `pre_execution_check`: reads the order books again and drops each trade that no longer passes. `main` calls it first
- `ensure_shard_collateral`: then moves cash to the shards the trades need, and drops a trade whose shard cannot be funded. `main` calls it next
- `execute_trades`: sends the pairs, and nothing else. It checks no price and moves no cash, so a run that sends orders must call the two above first
- `_execute_one`: one pair, start to end
- `_ordered_legs`: which leg goes first
- `_rollback_no_leg`: the unwind and its one follow-up
- `_confirm_v2_no_mapping`: the check on each process's first NO fill
- `sell_positions`: the sales
- `_execute_transfer`: one transfer of cash

**It must never:**

- **Send an order, a sale or a transfer twice.** See [Do not add retry logic to order submission](../what-not-to-do.md#do-not-add-retry-logic-to-order-submission).
- **Skip or reorder the unwind.** See [Do not bypass the rollback](../what-not-to-do.md#do-not-bypass-the-rollback-in-trader_execute_one) and [Unwinding a half-filled pair](../known-gotchas/orders-and-v2.md#unwinding-a-half-filled-pair).
- **Judge an unclear order by what the account holds.** Only the change across the order counts. See [Unclear orders are judged by the position change](../known-gotchas/orders-and-v2.md#unclear-orders-are-judged-by-the-position-change).
- **Send a pair whose starting position could not be read** (SW-13). See [A pair is never sent while a starting position is unknown](../known-gotchas/orders-and-v2.md#a-pair-is-never-sent-while-a-starting-position-is-unknown).
- **Take `market_a` for the NO leg.** See [Never hardcode `market_a`](../what-not-to-do.md#never-hardcode-market_a-as-the-no-leg).
- **Run pairs side by side before the first NO fill is checked.** See [Pairs run one at a time until the mapping is settled](../known-gotchas/orders-and-v2.md#pairs-run-one-at-a-time-until-the-mapping-is-settled).
- **Send a write without its place on the pacer.** See [Order and transfer pacing](../key-patterns/code-rules.md#order-and-transfer-pacing).
- **Route an order to a guessed shard.** See [Order routing is per leg](../known-gotchas/kalshi-api-and-shards.md#order-routing-is-per-leg).
- **Convert a transfer's amount anywhere but in `_cents_to_centicents`.** See [Collateral transfers](../known-gotchas/kalshi-api-and-shards.md#collateral-transfers).
- **Add to a held pair whose holding changed during the run.** `_add_on_mismatch` refuses it. See [The last check before an add-on is sent](../known-gotchas/ladders-and-held-pairs.md#the-last-check-before-an-add-on-is-sent).

**Easy to miss:**

- **`sent` on a result means an order may have gone out.** It is set as the order takes its place on the pacer, before the reply. A pair whose worker crashed counts as sent (SW-11). The dashboard's attention warning depends on it. See [The attention warning](../key-patterns/live-defaults-and-dashboard.md#the-attention-warning).
- **The price rules are imported from `scanner` under older names,** such as `_v2_limit_price`. Change the function in `scanner`; in a test, patch the name in `trader`.
- **What each status means** is in [Trade statuses](../known-gotchas/orders-and-v2.md#trade-statuses) and [What each sale status means](../key-patterns/selling-and-rebalancing.md#what-each-sale-status-means).

## `reporter.py`: writes the trade log and the run result

Adds each run's trades and sales to `trade_log.xlsx`, writes the workbook of a dev run, and writes the JSON file `--result-file` asks for. `TradeResult` and `SaleResult`, which `trader` fills in, are defined here.

**Look first at:**

- `append_to_prod_log`: adds a run's rows to the shared log
- `write_dev_simulation`: a dev run's own workbook
- `RunReport` and `write_run_report`: the run result
- `RunReportHandler`: copies warnings and errors into the run result

**The rules:**

- **Change the log's layout only together with `live_portfolio`,** which reads it back for the Portfolio tab. It relies on the column titles (`live_portfolio._LOG_HEADERS`), the fallback files' names (`_FALLBACK_LOG`), sale notes that start `[sale: ` (`_SALE_NOTE`), the three asking-price columns and the `nB=` price in the notes (`_logged_mid_spread`), and times on the bot's own clock, Pacific (`_log_readings`).
- **Put a note about the whole run on its separator row, never in a new column.** An existing workbook keeps the header row it was made with.
- **Never lose a run's rows.** Each save replaces the whole file at once (BS-18). When another program holds the log's lock for too long, the rows go to a separate file with a new name (TS-18).
- **`report_trades`, `report_sales` and `write_run_report` must never raise.** They run after money has moved, and an error there would stop the run before it writes the trade log.
- **The run result is strict JSON, written to a hidden file and then renamed,** so a reader never sees half of it. A figure that is not a finite number becomes `null`.
- **The run result keeps the first 50 WARNING lines and every ERROR and CRITICAL line,** so a burst of warnings cannot push out a line a person must act on. It keeps only the first line of each message, so put what matters there. The limit is `config.RUN_REPORT_MAX_WARNINGS`.

Every field of the run result is in [Run result file](../../guide/live-trading.md#run-result-file). How sales are recorded, and what happens when the log cannot be written, is in [How sales are recorded](../key-patterns/selling-and-rebalancing.md#how-sales-are-recorded).

## `memory_use.py`: logs memory use

`log_peak_rss` logs the most memory the process has held so far, and `peak_rss_mib` returns it. Live runs, the backtest and the data pull all use it, so the figure means the same everywhere.

- **It must never raise.** A memory line may not change what a run trades or how it exits.
- **It converts by system.** macOS reports bytes and Linux reports kilobytes. Without the conversion one line would mean two things.
- **It logs one "not logged" line where the system cannot say,** such as Windows.
- **It imports only the standard library.** See [Files that live runs load](dependencies.md#files-that-live-runs-load).

The lines a run logs are in [Sleep, memory and the log](../run-commands.md#sleep-memory-and-the-log).

## `__init__.py`: marks the package

Holds only its description. Do not import the package's files here: `import kalshi_betting` would then load `trader.py`, which sends real orders, and the package would import itself in a loop.
