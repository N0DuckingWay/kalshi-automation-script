# Code rules: constants, imports, fees, retries, money and exit codes

The rules every module of the bot follows, whatever it does. Each one protects real money or keeps a live run and the backtest doing the same thing, so read the section for the code you are changing first.

## In this file

- [The constants rule](#the-constants-rule)
- [Values never to type](#values-never-to-type)
- [Values easily confused with one another](#values-easily-confused-with-one-another)
- [Which name to patch in a test](#which-name-to-patch-in-a-test)
- [The pipeline-isolation rule: which module may import which](#the-pipeline-isolation-rule-which-module-may-import-which)
- [Data classes](#data-classes)
- [Return None for a failed check](#return-none-for-a-failed-check)
- [Two-stage fee calculation](#two-stage-fee-calculation)
- [Fee multipliers](#fee-multipliers)
- [The retry rule](#the-retry-rule)
- [Order and transfer pacing](#order-and-transfer-pacing)
- [Comparing prices](#comparing-prices)
- [File paths](#file-paths)
- [Money units](#money-units)
- [Exit codes](#exit-codes)
- [New data columns](#new-data-columns)

## The constants rule

Every constant lives in `kalshi_betting/config.py`, and every other module imports it. Never type its value anywhere else, in code or in a test: a second copy goes on working with the old number when the constant changes, so two parts of the bot then trade by different rules.

- **The one exception is `backtester.SIZE_CAP_SWEEP`**, the per-trade size caps the backtest page offers: 0.05 to 0.95 in steps of 0.05, then 1.0 (no cap). It stays in `backtester.py` by the user's instruction, only `backtester._sweep_from_candidates` reads it, and it is not the cap a live run uses.
- **A few private constants stay in their module**, such as `_DAY_SECONDS` (86,400, in `historical` and `backtester`), `historical._EMPTY_CANDLE_TTL_SECONDS` (86,400) and `scanner._MIN_ACTIVE_PRICE` / `scanner._MAX_ACTIVE_PRICE` (0.01 / 0.99).
- **Live code reads no config.py toggle.** Every live run trades the saved live defaults, handed on as one `config.LiveSettings`. The toggle constants below are only the values `config.live_settings()` gives tests and direct library calls, and some are the backtest's own. See [the live settings page](live-defaults-and-dashboard.md).

## Values never to type

Each table gives the value in force, what it is, and the function to read it through where there is one.

### Fees, sizing and entry rules

| Constant | Value | What it is |
|---|---|---|
| `TAKER_FEE_RATE` | 0.07 | Kalshi's taker fee rate. Read it through the two fee functions |
| `CONFIRMED_FEE_MULTIPLIERS` | `frozenset({1.0})` | The series fee multipliers a leg may be charged at. Read through `confirmed_fee_multiplier` |
| `CONTRACT_PAYOUT_DOLLARS` | 1.0 | Dollars one winning contract pays |
| `MIN_BALANCE_CENTS` | 5000 | A live run stops below this portfolio value ($50) |
| `BUDGET_FRACTION` | 1.0 | The backtest's per-trade cap (1.0 is no cap). A live run reads `LiveSettings.size_cap`. Both apply it through `pair_size_cap` |
| `SIZE_CAP_STEP` | 0.05 | Every size cap must be a multiple of this |
| `LIVE_EXPOSURE_WARN_FRACTION` | 0.20 | `live_rule_warnings` warns when one pair may stake more than this. It limits no trade |
| `SIZE_SOLVE_MAX_ITERATIONS` | 64 | The most passes of the sizer's search |
| `TIME_SERIES_INTERVAL_PROB_DISCOUNT` | 0.80 | config.py's k, which the backtest uses. A live pair's k comes from `pair_interval_discount` |
| `INTERVAL_DISCOUNT_SWEEP` | 0.40 to 1.00, 13 values | The k values the backtest compares, every 0.05 |
| `MIN_PRICE_DIFF_SHORT_GAP`, `MIN_PRICE_DIFF_LONG_GAP` | 0.15, 0.30 | The tiered entry floors, in dollars. Read through `min_price_diff_for_gap`; live code reaches it only through `live_time_series_floor` |
| `SHORT_DEADLINE_GAP_DAYS` | 15 | The longest gap between deadlines that takes the lower floor |
| `MAX_DEADLINE_GAP_DAYS` | 30 | The longest gap between deadlines a pair may have |
| `LATER_DEADLINE_MAX_GAP_DAYS` | 31 | `MAX_DEADLINE_GAP_DAYS` + 1: how long after contract B's deadline the one it is compared with may be. For one model input; it decides no pair |
| `TIME_SERIES_TIER_FLOORS` | `False` | config.py's own value of the tiered-floors toggle |
| `TIME_SERIES_SPREAD_BAND` | (0.0, 0.5) | config.py's own value of the band on `pB − pA` |
| `BACKTEST_DEFAULT_SPREAD_BAND` | (0.0, 1.0) | The backtest's band, which is no band. Read through `time_series_spread_band` |
| `SPREAD_BAND_SWEEP_FLOORS` | 0, 0.20, 0.25, 0.30, 0.35, 0.40 | The band floors the backtest compares |
| `SPREAD_BAND_SWEEP_CEILINGS` | 0.50 to 1.00 by 0.10 | The band ceilings the backtest compares |
| `TIME_SERIES_SAME_EVENT_LADDERS` | `True` | Whether two rungs of one event's deadline ladder may pair |
| `TIME_SERIES_LEG_SIDES` | ("yes", "no") | YES on market A, NO on market B. Read through `scanner.leg_sides` |
| `HELD_PAIR_CLOSE_GAP_SECONDS` | 60 × 60 | DR-74: two held markets on two events that close within this are given no kind while a stated deadline is unread |
| `MVE_SERIES_FAMILY_PREFIX` | "KXMVE" | The combo series `scanner.event_series` reads as one series |

### Prices and orders

| Constant | Value | What it is |
|---|---|---|
| `PRICE_EPSILON` | 1e-6 | The slack on every price comparison, in dollars |
| `MIN_ACTIVE_PRICE_DOLLARS`, `MAX_ACTIVE_PRICE_DOLLARS` | 0.0001, 0.9999 | The lowest and highest order-book level the bot reads |
| `ROLLBACK_MAX_LOSS_CENTS_PER_CONTRACT` | 12 | The most a counted seller's buy-back may lose per contract, in cents (DR-80) |
| `BUY_SLIPPAGE_TICKS`, `SALE_HEDGE_SLIPPAGE_TICKS` | 1, 1 | Price steps of slack: above the scanned price for a buy, and below the walked bid for the second order of a pair's sale |
| `SALE_READ_BACK_RECHECK_SECONDS` | 1.0 | The wait before a second read of the positions after the sales, when the first differs from what they recorded |
| `TRADER_MAX_WORKERS` | 8 | Threads that check and place trades |
| `ORDER_WRITES_PER_SECOND`, `ORDER_WRITE_BURST` | 8, 8 | The write pacer's rate and burst. The burst must be at least 2 |
| `V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS` | (1, 2, 4) | Pauses before an unclear position is read again |
| `V2_MAPPING_CHECK_SERIAL_BUDGET_SECONDS` | 300 | How long trades run one at a time while the first NO fill is unchecked |
| `UNWIND_REMAINDER_PAUSE_SECONDS` | 1 | The pause before an unwind's follow-up order |
| `TRANSFER_SETTLE_TIMEOUT_SECONDS` | 30 | How long a transfer between shards is waited for |

### Selling, rebalancing and buying near a close

| Constant | Value | What it is |
|---|---|---|
| `SELL_AT`, `SELL_MIN_DAYS` | `None`, `None` | config.py's own sell level and minimum of days: never sell |
| `SELL_AT_STEP` | 0.01 | Every sell level must be a multiple of this |
| `TAKE_PROFIT_LEVELS` | 0.80 to 1.00 by 0.01 | The sell levels the backtest page offers. A live run may use any 1% step from 1% to 100% |
| `TAKE_PROFIT_MIN_DAYS` | 1 to 7, 14, 21 | The minimum-days choices the backtest page offers. A live run may use any whole number from 1 |
| `TAKE_PROFIT_HOLD_DAYS`, `TAKE_PROFIT_HOLD_DAYS_MAX` | 3, 7 | Days in a row at the level before a sale, and the most that setting may be |
| `REBALANCE` | `True` | config.py's own value of the rebalancing toggle |
| `MIN_PRICE_MOVE` | `None` | config.py's own minimum price move before a rebalance: none |
| `PRICE_MOVE_STEP_CENTS` | 5 | Every minimum price move must be a multiple of this, from 5¢ to $1 |
| `MIN_PRICE_MOVES` | 0.05 to 0.95 by 0.05 | The price moves the backtest page offers |
| `REBALANCE_MIN_DAYS_SINCE_TRADE`, `REBALANCE_MIN_DAYS_SINCE_TRADE_MAX` | 7, 30 | The backtest's wait after a trade before a rebalance, in days, and its maximum |
| `REBALANCE_WAIT_DAYS_CHOICES` | (1, 2, 3, 7) | The waits a live run may use (`LiveSettings.rebalance_wait_days`) |
| `REBALANCE_WAIT_DAYS_DEFAULT` | 7 | The wait a saved file that leaves it out reads |
| `REBALANCE_MIN_DAYS_TO_MATURITY` | `None` | config.py's own "Rebalance until": no limit |
| `REBALANCE_MATURITY_DAYS` | (0, 1, 7) | The choices of "Rebalance until". 0 is stored as `None` |
| `BUY_MIN_DAYS_TO_CLOSE` | `None` | config.py's own "Skip if closing within": off |
| `BUY_MIN_DAYS_TO_CLOSE_CHOICES` | (0, 3, 7, 14) | The choices of "Skip if closing within". 0 is stored as `None` |
| `BUY_MIN_DAYS_TO_CLOSE_DEFAULT` | 7 | What a saved file that leaves the setting out reads, and the backtest's main value. A live rule never reads it |
| `KELLY_TRIM_MAX_BID_DROP` | 0.20 | How far below the best bid a live trim may sell, in dollars |
| `PRICE_THEN_MAX_AGE_DAYS` | 7 | How far back `historical.ask_before` looks for a price |
| `SALE_KIND_TAKE_PROFIT`, `SALE_KIND_KELLY_TRIM` | "take_profit", "kelly_trim" | The two kinds of sale plan |
| `SALE_PARTNER_MAX_LOOKUPS`, `SALE_PARTNER_MAX_WIDER_LOOKUPS` | 20, 20 | The most lookups a run makes for a lone leg's paid-out partner |
| `SALE_PARTNER_REVENUE_TOLERANCE_DOLLARS` | 0.005 | How closely a partner's payout must match |
| `SALE_PARTNER_MAX_AGE_DAYS` | 32 | `MAX_DEADLINE_GAP_DAYS` + 2: the oldest payout taken for a partner. Keep it below 35, as far back as Kalshi's market lookup is to reach |

### The trade filter and k tables

| Constant | Value | What it is |
|---|---|---|
| `TRADE_EXCLUDE_CATEGORIES`, `TRADE_EXCLUDE_TAGS` | `None`, `None` | config.py's own category and tag filter: nothing excluded |
| `CATEGORY_FILTER_MAX_NAMED_SERIES` | 5 | How many unlisted series the filter's warning names |
| `CATEGORY_K`, `K_BY_DAYS`, `MODEL` | `None` each | config.py's own values: no table and no model |
| `PAIR_CHOICE` | "widest" | config.py's own way of choosing between pairs |
| `CATEGORY_K_BAND_WIDTH`, `CATEGORY_K_BAND_COUNT` | 0.20, 5 | The width in dollars and the number of a k table's mid-spread bands |
| `CATEGORY_K_MIN_COUNT_PERCENTILE` | 30 | A table cell with fewer candidates than this percentile of the counts uses its band's k |
| `CATEGORY_K_MIN_TABLE_CANDIDATES` | 100 | Settled candidates a backtest day needs before it uses its own table |
| `CATEGORY_K_FIXED_TOGGLES` | 9 toggles | The settings a per-category k table holds fixed |
| `K_TABLE_FORMAT`, `K_TABLE_MAX_BYTES` | "k-table-v1", 32,768 | A k table's format name and its longest text, in bytes |

How a run reads a tag tied to a category ("Sports · Basketball") is in [the pair-finding page](pair-finding.md); the k tables are in [the per-category k page](../known-gotchas/per-category-k.md).

### Schedule and exit codes

| Constant | Value | What it is |
|---|---|---|
| `SCHEDULED_RUN` | Monday 09:00, America/Los_Angeles | The backtest's weekly entry time and the bot's clock. Read its fields and methods, such as `label()` and `instant(d)` |
| `SCHEDULER_RUN_TIMES` | Every hour, 01:00 to 23:00 Pacific | The live scheduler's run times. Read its fields and methods, such as `times_label()` and `on(d)` |
| `SCHEDULER_JOB_TIMEOUT_SECONDS` | 4 × 60 × 60 | How long a scheduled run may take |
| `SCHEDULER_BLIND_RETRY_SECONDS` | 3600 | The wait before a run that scanned nothing is retried |
| `SCHEDULER_BLIND_MAX_RETRIES` | 0 | How often such a run is retried: never, since the next run is an hour away |
| `LIVE_RUN_LOCK_WAIT_SECONDS` | 2.0 | How long a real-money run waits for the live-run lock |
| `EXIT_*` | 0, 10, 20, 30, 40, 50 | The process exit codes, [below](#exit-codes) |

### Reading Kalshi's API

| Constant | Value | What it is |
|---|---|---|
| `KALSHI_CONNECT_RETRIES`, `KALSHI_GET_RESENDS` | 3, 1 | Reconnects before a request is sent, and re-sends of a read |
| `KALSHI_REQUEST_TIMEOUT_SECONDS` | (10, 60) | Seconds to connect, and to wait for each part of the reply |
| `KALSHI_EXPIRED_SIGNATURE_RETRIES` | 1 | Fresh tries after an expired signature |
| `SCANNER_PROGRESS_LOG_EVERY_PAGES` | 25 | Pages between two progress lines |
| `SETTLEMENT_PAGE_SIZE`, `FILLS_PAGE_SIZE` | 200, 200 | Records per page of settlements and of fills |
| `HISTORICAL_FILLS_PATH`, `ARCHIVED_FILLS_PAGE_SIZE` | a path, 1000 | The archived fills' address and page size |
| `FILLS_EARLIEST_YEAR` | 2021 | A fill dated earlier than this is refused |
| `RECENT_CANDLES_RATE_LIMIT_SLEEP_SECONDS` | 0.05 | The pause between two reads of recent candles |

### Backtest data

| Constant | Value | What it is |
|---|---|---|
| `SETTLED_FETCH_MAX_WORKERS`, `CANDLESTICK_FETCH_MAX_WORKERS` | 8, 8 | Threads that fetch settled markets, and candles |
| `SETTLED_FETCH_CHUNK_RECORDS` | 50,000 | Records a fetch thread holds before it writes them to disk |
| `WORKER_MAX` | 8 | The most processes the dashboard's menus are simulated in by default |
| `BACKTEST_MARKETS_RAM_WARN`, `BACKTEST_RECORD_BYTES_ESTIMATE` | 500,000, 2,700 | The market count that warns about memory, and the bytes assumed per market (SS-1) |
| `ARCHIVE_FIRST_CREATED_DATE` | 2021-06-01 | The first day the archive read covers |
| `ARCHIVE_MAX_BARREN_PAGES`, `EVENT_TITLE_LISTING_MAX_BARREN_PAGES` | 50, 50 | Pages in a row with nothing useful before each listing stops |
| `EVENT_TITLE_FALLBACK_MAX_LOOKUPS` | 5,000 | The most event titles looked up one at a time |
| `EVENT_TITLE_FALLBACK_MAX_WORKERS`, `EVENT_TITLE_FALLBACK_RATE_LIMIT_SLEEP_SECONDS` | 8, 0.15 | The threads for those lookups, and each one's pause in seconds (DR-51) |
| `EVENT_COMPETITION_MAX_LOOKUPS` | 2,000 | The most new events a backtest reads for fee overrides, and again for settlement facts. A market of an unread event pays the full fee |
| `CANDLESTICK_PERIOD_INTERVAL_MINUTES` | 60 | The length of one candle |
| `CANDLESTICK_MAX_CANDLES_PER_REQUEST` | 5,000 | The most candles one request returns |
| `CANDLESTICK_CACHE_FIELDS_VERSION` | 3 | The fields a cached candle holds. Raise it, and use a new folder, when a candle gains a field |
| `SETTLED_PREFILTER_CACHE_TAG` | "checkpoint-v3" | The version of `backtester._can_ever_enter`. Read through `backtester._prefilter_cache_tag` |
| `CANDLE_NO_ASK_CEILING` | 0.99 | A candle's NO ask at this price is no quote |
| `PAIR_FEATURE_QUOTE_RANGE` | (0.01, 0.99) | The YES asks an hour of the pair database must have to count as buyable |

Raise `SETTLED_PREFILTER_CACHE_TAG` when the logic of `_can_ever_enter` changes, and when `CANDLESTICK_PERIOD_INTERVAL_MINUTES` does: the check rounds each entry time down to the candle length, and the tag does not name that length. Without a new tag, a backtest reuses a cache filtered by the old rule.

### Backtest rules

| Constant | Value | What it is |
|---|---|---|
| `BACKTEST_SCHEDULED_CLOSE` | `True` | Use each settled market's scheduled close where a live run reads its close |
| `SCHEDULED_CLOSE_MIN_OBSERVATIONS`, `SCHEDULED_CLOSE_MIN_EVENTS` | 20, 2 | The observations, and the events they come from, that a series' close rule needs |
| `BACKTEST_STALE_QUOTE_MAX_AGE_SECONDS` | 86,400 | How recently a market must have traded or moved its quote. `None` is off |
| `BACKTEST_MAX_VOLUME_SHARE` | 0.10 | The largest share of a market's volume one trade may take. `None` is off |
| `BACKTEST_VOLUME_SHARE_WINDOW_SECONDS` | 86,400 | The time after the checkpoint that volume is counted over |
| `DEPTH_MODEL_DISTANCES` | 0, 0.01, 0.02, 0.03, 0.05, 0.10, 0.20 | The modeled book's distances below the best bid, in dollars |
| `DEPTH_MODEL_VOLUME_EDGES` | 1, 100, 1,000, 10,000 | Its groups of contracts traded in 24 hours |
| `DEPTH_MODEL_PRICE_EDGES` | 0.05, 0.20, 0.50, 0.80, 0.95 | Its price groups |
| `DEPTH_MODEL_QUANTILE`, `DEPTH_MODEL_MIN_LADDERS` | 0.5, 20 | It uses the median, and a group needs this many books |
| `DEPTH_SNAPSHOT_MARKETS`, `DEPTH_SNAPSHOT_MAX_WORKERS`, `DEPTH_SNAPSHOT_PROGRESS_EVERY` | 2,000, 4, 250 | Books saved per snapshot, its threads, and books between two progress lines |
| `DEPTH_SNAPSHOTS_DIRNAME`, `DEPTH_VOLUME_WINDOW_SECONDS` | "depth_snapshots", 86,400 | The snapshots' folder, and the volume window in seconds |

The volume cap reads hours a live run cannot see, and it only ever makes a trade smaller. `backtest.py` changes the first four rules for one run: `--scheduled-close` / `--no-scheduled-close`, `--stale-quote-hours` / `--no-stale-quote-check`, `--max-volume-share` / `--no-volume-cap`, and `--buy-min-days-to-close` / `--no-buy-min-days-to-close` for `BUY_MIN_DAYS_TO_CLOSE_DEFAULT`.

### Dashboard and Treasury rates

| Constant | Value | What it is |
|---|---|---|
| `TRADING_DAYS_PER_YEAR`, `CALENDAR_DAYS_PER_YEAR` | 252, 365 | The days per year for a trading-day series (the S&P 500), and for the backtest's daily balance |
| `KHAT_CONFIDENCE_LEVEL` | 0.95 | The level of the measured k's confidence interval. Never write 95 or 0.975 for it |
| `FLAT_RETURN_TOLERANCE` | 1e-12 | Daily returns that differ by less than this did not move |
| `DASHBOARD_BUILD_STALE_SECONDS` | 2 × 86,400 | How old an unfinished page build must be before it is cleared |
| `DASHBOARD_FILES_DIRNAME` | "backtest_dashboard_files" | The folder of data files beside the backtest page |
| `TREASURY_AUCTIONS_URL` | an address | The Treasury's auction results, read only by `treasury.py` |
| `RISK_FREE_BILL_TERM`, `RISK_FREE_RATE_FIELD` | "8-Week", "high_investment_rate" | The bill used, and its bond-equivalent yield. Never use the discount rate |
| `TREASURY_API_TIMEOUT_SECONDS`, `TREASURY_API_PAGE_SIZE`, `TREASURY_API_MAX_PAGES` | 30, 1000, 20 | The limits of that read |

## Values easily confused with one another

These constants share a value and nothing else. Changing one must not change the other, so always name the one you mean.

**Two exceptions, where the values must be changed together:**

- `KELLY_TRIM_MAX_BID_DROP` equals the last of `DEPTH_MODEL_DISTANCES`, so a live trim reaches as deep as the backtest's modeled order book (`tests/test_config.py::TestKellyTrimBids`).
- `PAIR_FEATURE_QUOTE_RANGE` equals the prices the backtest's entry step and the candle reader use, `CANDLE_NO_ASK_CEILING` among them (`tests/test_pair_features.py::TestQuoteRangeParity`).

| Value | Constants that hold it |
|---|---|
| 0.15 | `MIN_PRICE_DIFF_SHORT_GAP` (dollars); `EVENT_TITLE_FALLBACK_RATE_LIMIT_SLEEP_SECONDS` (seconds) |
| 0.20 | `LIVE_EXPOSURE_WARN_FRACTION`; `KELLY_TRIM_MAX_BID_DROP`; `CATEGORY_K_BAND_WIDTH`; the last of `DEPTH_MODEL_DISTANCES` |
| 0.99 | `CANDLE_NO_ASK_CEILING`; the top of `PAIR_FEATURE_QUOTE_RANGE`; `scanner._MAX_ACTIVE_PRICE` |
| 5 | `CATEGORY_FILTER_MAX_NAMED_SERIES`; `CATEGORY_K_BAND_COUNT`; `PRICE_MOVE_STEP_CENTS` |
| 7 | `REBALANCE_MIN_DAYS_SINCE_TRADE`; `REBALANCE_WAIT_DAYS_DEFAULT`; `BUY_MIN_DAYS_TO_CLOSE_DEFAULT`; `TAKE_PROFIT_HOLD_DAYS_MAX`; `PRICE_THEN_MAX_AGE_DAYS` |
| 8 | `TRADER_MAX_WORKERS`; `ORDER_WRITES_PER_SECOND`; `ORDER_WRITE_BURST`; `SETTLED_FETCH_MAX_WORKERS`; `CANDLESTICK_FETCH_MAX_WORKERS`; `EVENT_TITLE_FALLBACK_MAX_WORKERS`; `WORKER_MAX` |
| 20 | `EXIT_TRADES_NEED_ATTENTION`; `SCHEDULED_CLOSE_MIN_OBSERVATIONS`; `DEPTH_MODEL_MIN_LADDERS`; `SALE_PARTNER_MAX_LOOKUPS` |
| 30 | `EXIT_NO_TRADEABLE_SHARDS`; `MAX_DEADLINE_GAP_DAYS`; `REBALANCE_MIN_DAYS_SINCE_TRADE_MAX`; `CATEGORY_K_MIN_COUNT_PERCENTILE`; `TRANSFER_SETTLE_TIMEOUT_SECONDS` |
| 50 | `EXIT_RUN_IN_PROGRESS`; `ARCHIVE_MAX_BARREN_PAGES`; `EVENT_TITLE_LISTING_MAX_BARREN_PAGES` |
| 100 | `CATEGORY_K_MIN_TABLE_CANDIDATES`; `OUTPUT_NAME_MAX_ATTEMPTS`; `EDA_PROGRESS_EVERY_SLICES`; `LIVE_MARKET_TICKERS_PER_REQUEST`; `LIVE_CANDLE_TICKERS_PER_REQUEST`; `MARKET_DETAILS_BATCH_SIZE` |
| 365 | `CALENDAR_DAYS_PER_YEAR`; the one-year candle window in `backtester._find_entry`, which must stay a plain calendar lookback |
| 2,000 | `EVENT_COMPETITION_MAX_LOOKUPS`; `DEPTH_SNAPSHOT_MARKETS` |
| 3600 | `SCHEDULER_BLIND_RETRY_SECONDS`; `HELD_PAIR_CLOSE_GAP_SECONDS` |
| 5000 | `MIN_BALANCE_CENTS`; `EVENT_TITLE_FALLBACK_MAX_LOOKUPS`; `CANDLESTICK_MAX_CANDLES_PER_REQUEST` |
| 86,400 | `BACKTEST_STALE_QUOTE_MAX_AGE_SECONDS`; `BACKTEST_VOLUME_SHARE_WINDOW_SECONDS`; `DEPTH_VOLUME_WINDOW_SECONDS`; the private `_DAY_SECONDS` and `_EMPTY_CANDLE_TTL_SECONDS` |

Three sets of names look alike but are different rules:

- **Two price ranges in the live scan.** `MIN_ACTIVE_PRICE_DOLLARS` / `MAX_ACTIVE_PRICE_DOLLARS` (0.0001 / 0.9999) bound the order-book levels the bot reads. `scanner._MIN_ACTIVE_PRICE` / `scanner._MAX_ACTIVE_PRICE` (0.01 / 0.99) decide which markets it considers at all. Never merge the two (TS-14): the wider range would let in markets about to settle, where a leg could cost $0.0001.
- **Two rules about days before a close.** "Rebalance until" (`REBALANCE_MATURITY_DAYS`) holds back trims and add-ons, reads the pair's later market and counts UTC calendar dates (`config.days_to_maturity`). "Skip if closing within" (`BUY_MIN_DAYS_TO_CLOSE_CHOICES`) holds back purchases only, reads every market bought, so the earlier one decides, and counts 24-hour spans from the run's moment (`config.closes_far_enough`).
- **Three waits of seven days.** The backtest waits `REBALANCE_MIN_DAYS_SINCE_TRADE`; a live run waits `LiveSettings.rebalance_wait_days`; a saved file without that setting reads `REBALANCE_WAIT_DAYS_DEFAULT`.

## Which name to patch in a test

`from .config import X` copies the value into the importing module when it loads. A test that changes `config.X` afterwards therefore changes nothing there, and passes without testing anything. Patch the name in the module that reads it.

| Constant | Patch it on |
|---|---|
| `SCHEDULED_RUN` | `backtester`, `seller`; `reporter` for the time zone of the times it writes |
| `SCHEDULER_RUN_TIMES` | `scheduler` |
| `HELD_PAIR_CLOSE_GAP_SECONDS` | `scanner` |
| `TAKE_PROFIT_HOLD_DAYS` | `backtester`, `seller` |
| `TAKE_PROFIT_MIN_DAYS`, `REBALANCE_MIN_DAYS_SINCE_TRADE` | `backtester` |
| `KELLY_TRIM_MAX_BID_DROP` | `seller` |
| `BUY_MIN_DAYS_TO_CLOSE_DEFAULT`, `BACKTEST_SCHEDULED_CLOSE`, `BACKTEST_STALE_QUOTE_MAX_AGE_SECONDS`, `BACKTEST_MAX_VOLUME_SHARE` | `backtester` for the rule; `backtest` for the flags' help and the settings it prints |
| `CATEGORY_K_MIN_COUNT_PERCENTILE`, `CATEGORY_K_MIN_TABLE_CANDIDATES` | `backtester` |
| `CATEGORY_K_FIXED_TOGGLES`, `K_TABLE_MAX_BYTES` | `main`, for the `--category-k` help |
| `CONFIRMED_FEE_MULTIPLIERS` | `config`, since `confirmed_fee_multiplier` reads it at each call |

- One patch of `backtester.SCHEDULED_RUN` moves the entry time, the early filter and the cache name together, because all of them read it when called.
- Never patch `backtester.CATEGORY_K_BAND_COUNT` alone: `config.category_k_band` and `config.KTable` read config's own, so the two would disagree.
- Patch `TIME_SERIES_SAME_EVENT_LADDERS` by name in the module under test; never write `True` in its place.
- `tests/conftest.py` sets `BUY_MIN_DAYS_TO_CLOSE_DEFAULT`, `BACKTEST_STALE_QUOTE_MAX_AGE_SECONDS` and `BACKTEST_MAX_VOLUME_SHARE` to `None` for the whole suite, since its made-up candles are one a week. A test of one of those rules must turn it on.

## The pipeline-isolation rule: which module may import which

**The tools a person runs by hand stay out of the trading pipeline's imports.** The trading pipeline is everything `main.py`, the scheduler and the backtest load. A tool may import pipeline modules; no pipeline module may import a tool. One import would put the tool's code one call away from an unattended scheduled run.

| Tool | Why nothing may import it | Test that checks it |
|---|---|---|
| `v2_probe` | It submits real orders to check how Kalshi reads them | `tests/test_v2_probe.py::TestPipelineIsolation` |
| `defaults_server` | Its pages save the live defaults and start real-money runs | `tests/test_defaults_server.py::TestIsolation` |
| `live_dashboard` | It serves pages and has no part in trading | `tests/test_live_dashboard.py::TestIsolation` |

The probe's test refuses even the text `v2_probe` in a pipeline module's source, comments included. That is why the comments in `config.py` and `_http.py` say "the verification CLI".

The same idea sets the other limits on imports:

- **`scanner.py` and `strategy.py` never import `trader.py`.** `trader` imports both, so it would be a circular import. This is why the order-limit arithmetic (`ceil_to_tick`, `v2_limit_price`, `v2_effective_cap`) lives in `scanner`.
- **`config.py` imports nothing from the project, and `_http.py` imports only `config`,** so every module can use them.
- **`defaults_server` imports only `config` and `run_lock`** from the project. It starts a run as a separate process and never loads trading code itself.
- **`data_pull` loads no module that trades, sizes or backtests**, and nothing imports it. The scheduler starts it as a separate process.
- **Only `live_dashboard` may import `live_portfolio`,** which reads the account for the Portfolio tab. `tests/test_live_dashboard.py::TestIsolation` checks it.
- **No live trading module imports `treasury`, `depth_model` or `model_lab`.** Treasury rates are for reports only, the depth model makes up order books, and `model_lab` trains models for minutes at a time.
- **No live trading module imports `backtester`, `backtest` or `dashboard`, or names a spread-band or tier-floor constant or helper.** Live code reads those settings only from the run's `LiveSettings`, so one part of a run can never use a different rule from another. Only `config`, `backtester`, `backtest`, `dashboard`, `live_portfolio`, `live_dashboard`, `eda`, `model_page` and `new_models` are exempt. `tests/test_strategy.py::TestTimeSeriesKellyParity::test_ast_live_path_reads_toggles_only_through_live_settings` checks every other module, `model_lab` and `pair_features` included; it cannot see a value typed as a number, which the constants rule covers.

The full import order is in [the dependencies page](../module-map/dependencies.md).

## Data classes

**Use `@dataclass` for every object that carries data between functions.** Never use a plain dict where a dataclass fits: a misspelled dict key fails late or not at all.

- `scanner.py`: `CandidatePair`, `ApiMarket`, `PriceRange`, `HeldPosition`, `HeldPair`, `Settlement`, `FillTimes`
- `reporter.py`: `TradeResult`, `SaleResult`, and the run result's `RunReport`, `TradeRecord`, `LegRecord`, `SaleRecord`, `SaleLegRecord`
- `strategy.py`: `TradeSpec`
- `seller.py`: `SaleLeg`, `SalePlan`
- `config.py`: `LiveSettings`, `ScheduledRun`, `DailyRuns`
- `auth.py`: `AccountBalance`
- `backtester.py`: `BacktestTrade`; `backtest.py`: `StartingBalance`

`LiveSettings` cannot be edited in place and checks itself when built, so `dataclasses.replace` checks an override too.

## Return None for a failed check

**Return `None` when a check fails; raise only for the unexpected.** `strategy.compute_trade`, for example, returns `None` when a pair has no edge.

A market whose close time is missing or cannot be read is dropped and counted, never passed on (TS-22). A `None` close time would crash the sort by close time and take the run's other markets with it.

- `scanner._filter_active_markets` drops them and logs one WARNING with their count; nothing is logged when there are none.
- With "Skip if closing within" on, `scanner.filter_markets_closing_far_enough` drops them first, along with any close that has no time zone, and logs the one WARNING: `Left out N market(s) because their close time could not be read, …`.
- `main.py --max-horizon-days` drops such markets before both, with no warning.
- `warn_missing_close=False` silences only the report, never the drop. No module passes it.

## Two-stage fee calculation

The bot works out a trading fee two ways, at two stages. Never swap them.

1. **`config.fee_per_pair_approx(price_a, price_b, *, multiplier_a, multiplier_b)`** is the smooth fee for one contract pair at its two leg prices (`scanner.leg_prices`). Use it while the number of contracts is unknown: to filter pairs, and to test a fresh order book in `scanner.validate_pair_price`. By design it is also the fee in Kelly's `b`, in the reported `profit_ratio`, in a Kelly trim's value per pair and in `expected_monthly_return` (DR-62).
2. **`config.fee_leg_exact(n, p, *, multiplier)`** is one leg's real fee for `n` contracts, rounded up to the cent. Use it once `n` is known: for each leg's fee, the cost with fees, the fit in the budget and what a win pays.

- **Why it matters:** the approximation is never above the exact fee. A trade checked only against the approximation looks slightly better than it is, and its cost can pass its budget.
- **What stays open:** a trade of a few contracts can pass the approximate check and still have a slightly negative expected value at its exact fees. See [the DR-62 residual](sizing.md#open-residual-a-small-trade-can-be-slightly-negative-at-its-exact-fees).
- **Change the fee formula only in both functions together.** The live bot and the backtest use both.

## Fee multipliers

**Each leg pays its own market's fee multiplier, and only a confirmed multiplier counts.** Kalshi lists a `fee_multiplier` for each series: 1 for most, 0.5 for some, 0 for a few. A leg's fee rate is `TAKER_FEE_RATE` × `config.confirmed_fee_multiplier(listed)`.

- **Unconfirmed means the full fee.** `confirmed_fee_multiplier` returns the listed number only when it is a real, finite number in `CONFIRMED_FEE_MULTIPLIERS`, and 1.0 otherwise. The set holds only 1.0 today, so every leg is charged the full fee.
- **Add 0.5 or 0 only on fills that match it to the cent.** The account has no taker fill in a 0.5 series. Its 12 taker fills in 0 series were charged up to $0.008, close to free but not free. Trusting a wrong multiplier makes every pair in that series look better than it is.
- **An event can override its series** (`fee_multiplier_override`). `scanner.listed_fee_multiplier` is the one rule for both paths: the event's override when one was read, the series' multiplier when the event was read and has none, and 1.0 whenever the override is unknown. An unknown override must never fall back to the series' lower multiplier.
- **Never charge one leg the other's multiplier.** `scanner.leg_fee_multipliers(pair)` gives (market A's, market B's), the order `leg_prices` uses. Code that works in (YES, NO) order goes through `scanner._side_fee_multipliers`.
- **Name the multiplier at every fee call.** Leaving it to the default silently charges the full fee. `tests/test_strategy.py::TestTimeSeriesKellyParity::test_ast_every_fee_call_names_its_multiplier` checks every call.
- **Read a market's multiplier only through `scanner.market_fee_multiplier`.** A market without one reads as 1.0.

Where the multipliers come from:

- **Live:** `main._attach_fee_multipliers` sets one on every market right after the market fetch, before any sale or pair is looked at. A market looked up outside the run's list has an unknown override, so it pays the full fee.
- **Backtest:** `backtester._prepare_candidates` writes each pair market's multiplier on its record. `historical.load_event_fee_overrides` reads the events' overrides, at most `EVENT_COMPETITION_MAX_LOOKUPS` new events a run, and keeps them in `backtest_cache/event_fee_overrides.json`. An event it did not reach pays the full fee and is asked again next run.
- **A lone leg's paid-out partner** is charged at its own listed multiplier in the sell rule (`seller.plan_sales`, `fee_multipliers=`).

What a person sees: one INFO line per run, `Fee multipliers listed but not confirmed (charged in full): N markets (multipliers: 0.5 x A, 0 x B)`, and nothing when there are none. The trade log's notes gain ` fee_mult=A/B`, and the `Trade computed` line gains ` | fee multipliers A/B`, only when a leg was charged at something other than 1.0. `v2_probe` always models the full fee and says so.

## The retry rule

**Every read-only request goes through `_http.api_call_with_retry`, apart from the two single reads named below, and nothing that moves money ever does.** An order sent twice can fill twice, and a collateral transfer sent twice moves the money twice.

### Reads are retried

- **Use `_http.fetch_json_page` for a raw SDK call** (the `*_without_preload_content` methods). It adds the status check and the JSON parsing. Portfolio reads such as the balance and the positions list are read-only and use it too.
- **What is retried:** HTTP 429, 500, 502, 503 and 504, and network failures that carry no status, such as a dropped connection, a timeout, a failed lookup of the address or a TLS error. Any other status is raised at once.
- **How often:** 6 tries, with pauses of 2, 4, 8, 16 and 32 seconds, so one call can take about 62 seconds of waiting.
- **An expired signature** (HTTP 401 with the code `header_timestamp_expired`) gets one fresh, newly signed try per call. A second one is raised, and usually means this computer's clock is wrong. No other 401 is retried.
- `treasury._get_json` also uses the wrapper. A failed address lookup there is not retried.
- **Two reads never go through the wrapper, on purpose:** `trader._position_count_once` ([below](#position-reads-around-an-order)), and `auth.read_shard_balances`, which `trader._await_transfer_settlement` repeats while it waits for a transfer between shards. That wait has a 30-second limit, tested only between reads, so one retried read could hold it for about a minute. Never wrap either one.

### Orders, sales and transfers are sent once

- **`trader._submit_order_v2`, `trader._submit_sale_v2` and `trader._execute_transfer` call `_http.signed_request_json` directly.** It has no retry of any kind. Never add one.
- **The one exception is an unwind's follow-up,** which is a new order for the rest, not a repeat. See [the order rules](../known-gotchas/orders-and-v2.md).
- **The connection library must keep to the same rule.** `auth.build_client` sets urllib3 to `Retry(total=None, connect=3, read=1, other=0, status=0, redirect=False, allowed_methods={"GET"})`. It may reconnect before any byte of a request is sent, and may re-send a read once. It never re-sends a POST, never retries a TLS error in a reply, and follows no redirect. `tests/test_auth.py` pins these; they are safety rules, not settings to tune.
- **Every request has a time limit** (`KALSHI_REQUEST_TIMEOUT_SECONDS`) unless its caller sets one. The SDK's own default is to wait for ever.
- **A connection the bot closes is reset,** so nothing of a request it gave up on is still sent afterwards.

### Position reads around an order

- **`trader._position_count` is retried.** It only reads. Without the retry, one passing 429 would read as "unknown" and turn a clear outcome into `manual_review`.
- **`trader._position_count_once` is not retried,** and is used only while a NO leg may be filled and its YES leg has not been sent: the first-fill check (`_confirm_v2_no_mapping`) and the NO leg's re-reads (DR-64). A minute of retries there would leave the NO leg unhedged.
- **The YES leg's re-reads use the retried reader.** A failed read there, with no unchanged re-read before it, ends in `manual_review`, which leaves the NO leg open until a person acts. If a later re-read failed, an unchanged one taken as little as 1 second after the first reading would decide, and the bot could sell the hedge of a YES leg that did fill. Both are worse than a wait followed by a correct unwind.
- **Open residual:** those retried re-reads can hold the unwind back for about 193 seconds from the first pause, and about 255 seconds from the YES leg's error, or about 52 minutes when Kalshi's replies stall. A longer wait can turn `rolled_back` into `rollback_failed`. The re-reads stop at the first one that fails (SW-12); an earlier re-read that was unchanged then decides ([the order rules](../known-gotchas/orders-and-v2.md)).
- **Read the position after the `except` block has ended, never inside it.** Python links an error raised inside the block to the one being handled, and the retry check follows that link. A fatal error would then look like a passing timeout and hold an urgent decision for about 62 seconds. `trader._execute_one` and `trader._sell_leg` both do this.

`trader.py` therefore does import `api_call_with_retry`. The no-retry rule is about each function that sends, not about the module.

## Order and transfer pacing

**Every order, sale and transfer takes one place on the write pacer (`trader._ORDER_WRITE_PACER`), then is sent once.** Kalshi limits an account's writes: this account's tier allows 10 orders a second and 10 at once, and refuses anything above with HTTP 429, without processing it. A refused YES leg means an unwind at a loss, and a refused unwind means an open position.

- **The rate:** 8 a second, at most 8 at once (`ORDER_WRITES_PER_SECOND`, `ORDER_WRITE_BURST`). The 20% left over is for writes the bot cannot see, such as an order placed by hand. Never raise either above the account tier's write budget divided by 10, the cost of one order.
- **One place, just before the one POST.** The place is taken before the `Submitting V2 order` line too, so the logged time is the send time.
- **Pacing is not a retry.** Nothing is sent a second time.
- **Reads are not paced.** They use a separate limit.

### Hedging orders go first

While a NO leg is filled and its YES leg is not, the account holds an unhedged position, so the orders that end that state never wait behind another pair's opening order.

- **The NO leg** waits in turn for two free places, sends on one and holds the other (`acquire_with_hold`).
- **The YES leg** sends on the held place, with no wait.
- **An unwind** uses the hedge lane (`acquire_hedge`), which is served before everything waiting in turn. It uses the held place instead only if the YES leg failed before taking it. The follow-up unwind takes its own place in the hedge lane.
- **A held place is given back** as soon as the NO leg's POST raises, and otherwise in a `finally`. Holding it through a minute of position reads would block every other pair.
- **A held place counts against the limit until it is sent or given back.** The pacer refills only to the burst minus the places held. Without that, a held order sent late could go out on top of a full burst and pass Kalshi's limit.
- **At most `ORDER_WRITE_BURST` − 1 places are ever held,** and no caller waits while it holds one, so the pacer cannot lock up.

The cost is speed: each pair's opening order waits for two places. Keep the hold during the first-fill check too, since giving it back would put the YES leg back in a line. Until that check has a verdict, pairs run one at a time, for at most `V2_MAPPING_CHECK_SERIAL_BUDGET_SECONDS`.

### What a 429 still does

| Write | What happens |
|---|---|
| A buy leg | The outcome is unclear, so the position is read to decide |
| An unwind | `rollback_failed`: the NO position is open |
| A sale | `trader._sell_leg` asks the account how many contracts sold |
| A collateral transfer | It failed, and trades that need that shard are dropped |

Two residuals remain. Pacing controls when a request leaves, not when it arrives, so a very uneven network could still bunch requests over the limit. And each process has its own pacer, so the V2 probe's transfer step, or a run on another computer, is not counted.

A wait over 0.25 seconds logs `Paced an order or transfer write to the exchange's write limit: waited …s`. `tests/test_trader.py::TestWritePacer`, `::TestHeldWrites` and `::TestHedgeLane` pin the pacer.

## Comparing prices

**Compare prices with `config.PRICE_EPSILON`, never bare (TS-09).** Prices are floats read from dollar strings, so `0.35 - 0.30` comes out just under 0.05. A bare comparison would refuse a pair that sits exactly on a limit (it refused 21 of 84 live pairs that qualified at the 15¢ floor), or accept one that has no edge.

The slack must keep a price that is exactly on a limit on the side the rule intends:

| Kind of test | How it is written | Where |
|---|---|---|
| A floor or ceiling a pair may sit on | The slack widens it: `spread < floor - PRICE_EPSILON` refuses | The spread floor; the ceiling (`time_series_spread_too_wide`); the levels' price sum |
| Depth an order or an unwind can reach | The slack widens it: `price <= cap + PRICE_EPSILON` counts | `strategy._reachable_contracts`; `scanner.unwind_reach` |
| A crossed book, which is refused | `yes ask + no ask < 1.0 - PRICE_EPSILON` refuses, so a book summing to exactly 1 is kept | `scanner._enrich_pair`; the backtest's Monday check |
| An edge that must be above zero | The slack narrows it: `pA + nB >= 1.0 - PRICE_EPSILON` refuses, and so does a spread or a win at or below `PRICE_EPSILON` | The finders; `strategy.compute_trade` |

- **Never flip a sign.** It turns a boundary that is kept into one that is refused, or accepts a pair with no profit.
- **Never raise the constant.** The finest price step is $0.0001, and 1e-6 is 1% of it.
- **Change both paths together.** The live spread rule is `config.time_series_spread_refusal`, and `backtester._find_entry` mirrors it. The tests that compare live and backtest code by structure do not see the slack, so a missed copy makes the two differ silently. `tests/test_backtester.py::TestLiveBacktestSpreadParity` checks the boundaries by value.

## File paths

**Use `pathlib.Path` for every path.** Never build one with `os.path` or by joining strings. A few modules call `os.path` only to ask about a path, such as whether it is a link.

## Money units

Money appears in three units. Never mix them, and never assume that two fields called "balance" share one.

| Unit | Where |
|---|---|
| Dollars | Contract prices, 0 to 1 (a float, or a `Decimal` in a V2 order); each entry's `balance` in the reply's `balance_breakdown`, a dollar string |
| Whole cents | Balances and order costs; the reply's top-level `balance` and `portfolio_value` |
| Centicents (1/100 of a cent) | Only the `amount` of a collateral transfer |

- **A shard's dollar string is turned into cents with `Decimal` and rounded down** (`auth._balance_cents_by_shard`), so the bot never counts money it does not have.
- **Only `trader._cents_to_centicents` converts to centicents.** A missing × 100 would move 1% of the money needed; a doubled one would move 100 times too much.
- **`portfolio_value` is the open positions alone. It never includes cash.** Treating it as the whole account would size every trade wrongly.
- **`auth._positions_value_cents` reads that value.** It prefers `portfolio_value_dollars`, a dollar string rounded down to the cent, because Kalshi has deprecated the cents field. It returns `None`, never 0 and never an error, for a value that is missing, negative, unreadable, neither a string nor a plain number, or above `2**53` cents.
- **It cannot catch a value in the wrong unit.** `main._checked_positions_value` does that later, against the contracts held. See [the sizing page](sizing.md#when-kalshis-value-of-the-positions-is-refused).

## Exit codes

**A run's exit code is the only thing the scheduler learns about it (BS-14).** Each code means something different, so never fold one into another. Never end a run mode with a bare `return`: Python turns it into exit 0, a clean run.

| Code | Meaning | What `scheduler.run_job` does |
|---|---|---|
| 0, `EXIT_OK` | A clean run, real or dry, including one that found no trade worth making | Logs success. The time slot is done. The hourly data pull then starts if it is turned on (`HOURLY_DATA_PULL_ENABLED`) |
| 1 | An error stopped the run. Python's own code | ERROR `Job failed (exit 1)` with the error text. Slot done |
| 2 | The run was refused before it started | ERROR `Job failed (exit 2)` with the reason. Slot done |
| 10, `EXIT_SKIPPED_LOW_BALANCE` | The portfolio value is below $50 | WARNING `Job skipped: balance below minimum`. Slot done |
| 20, `EXIT_TRADES_NEED_ATTENTION` | A person must look at a trade, a sale or a transfer | ERROR that says to check `kalshi_arb.log` and `trade_log.xlsx`. Slot done |
| 30, `EXIT_NO_TRADEABLE_SHARDS` | The run read no market it could trade | ERROR `Job scanned nothing`. Not retried today, since the retry limit is 0 |
| 40, `EXIT_TIME_SERIES_SKIPPED` | The run could not tell which ladders it holds, so it bought no pair | ERROR `Job bought NO pair (exit 40)`. Slot done |
| 50, `EXIT_RUN_IN_PROGRESS` | Another real-money run, or the V2 probe, holds the live-run lock | WARNING that names the holder, or ERROR when it looks stuck. Slot done |
| none | The run was stopped at the 4-hour limit | ERROR `Job killed after …s timeout`. Slot done |

"Slot done" means that hour's run is not tried again, whatever happened (BS-17). `tests/test_scheduler.py::TestRunJobExitCodeMapping` checks that every `EXIT_*` code is distinct, is neither 1 nor 2, and has its own message.

### When each code is given

- **1** also covers a live-run lock file that cannot be made or opened. That is never 50, which would wrongly say another run is trading.
- **2** comes from `parser.error`: a bad flag, any `ORDER_API_VERSION` but "v2" (checked first), no saved live defaults or a refused file, `--result-file` outside prod mode, or a model file that failed its checks. It happens before logging starts, so `kalshi_arb.log` holds nothing. The reason goes to the terminal (stderr), and for a scheduled run the scheduler copies it into its own log. A scheduled run can exit 2 as well, which is why `scheduler._check_live_defaults` logs an ERROR when the scheduler starts and the saved defaults are missing or refused, or their model file cannot be used.
- **10** reads the portfolio value, or the cash alone when the positions' value is unread or refused. Cash alone below $50 is only a WARNING, and the run goes on.
- **20** is given for a trade left `rollback_failed` or `manual_review`; a sale left `unbalanced` or `manual_review` (`main._SALE_ATTENTION_STATUSES`), which includes one whose positions, read back afterwards, show more sold than was recorded (`main._flag_sales_sold_more`); or a transfer between shards that was accepted with no ID or was not seen to arrive in time (SW-19).
- **40** is given only by a prod run, when a held market could not be identified or the positions list was cut short or could not back Kalshi's value of the positions (DR-76, SW-08). It is an ERROR because the same failure could otherwise stop all buying, run after run, unseen.
- **50** is given after `LIVE_RUN_LOCK_WAIT_SECONDS`, before any client is made or request sent (SW-20). It becomes an ERROR when the holder's start is over `SCHEDULER_JOB_TIMEOUT_SECONDS` ago or was not recorded, since that run may be stuck and would stop every later one. Only `--mode prod` without `--dry-run`, and the V2 probe, take the lock.
- **Order between them:** `main._run_prod` picks its clean code once, after the sales: 20 if a sale needs a person, else 40 if the ladders are unknown, else 0. A transfer or a trade that needs a person raises it to 20. A dev run never gives 40 or 50.

### A run that scanned nothing (30)

An exchange-wide halt closes every shard, and the scan then returns an empty list that looks like a quiet market. Exit 0 would report that as a full scan. `main._blind_run_reason` decides it for both run modes, on either of two tests:

- **Every advertised shard is inactive** (TS-01).
- **The run read no market at all,** counted before anything was left out (VI-02). The shard status read gives `None` on any failure, so the first test cannot be relied on alone.

Keep both tests. During a halt, one stray market tagged with an unadvertised shard would pass the second alone, and the run would go on to trade while every book is shut.

- **Where it runs:** after the $50 check and the market fetch, and before the filters that may rightly empty the list. A dev run with nothing scanned writes no simulation file.
- **What the log may claim:** `main._log_shard_coverage` names only shards that could be scanned, not every advertised one. The scheduler's messages for 30 name both causes and must never say it was a halt; `kalshi_arb.log` says which it was (`tests/test_scheduler.py::TestBlindRunRetry`).
- **The retry is built but off.** `SCHEDULER_BLIND_MAX_RETRIES` is 0, because the next hourly run is the retry. If runs are ever spaced out again, keep the retries times `SCHEDULER_BLIND_RETRY_SECONDS` below the shortest gap between runs, or a retry could overlap the next one.
- **If the retry is turned on,** it runs once through `scheduler._guarded_job` with `on_error=schedule.CancelJob`; without that, a retry that raises would run again at every check (DR-59). Its count is kept in `scheduler_state.json`, and an unreadable count reads as 0 (DR-24).

## New data columns

**A new data column is on from the start, everywhere it applies.** This covers the pair database, the columns a model reads, a report and a dashboard page. Add no setting, flag or switch for it, and never ship it off until a test says it helps. This is the user's rule.

It is about columns only. It says nothing about switches for trading rules or for how a model is trained.
