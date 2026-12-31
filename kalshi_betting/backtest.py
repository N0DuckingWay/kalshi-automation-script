"""
File: backtest.py
Author: Zachary Hoffman
Last edited by: Zachary Hoffman

Purpose:
    Command-line entry point for the Kalshi backtester. Parses CLI
    arguments (--start-date, --balance, --no-cache, --latest-data,
    --max-horizon-days, --interval-discount, --no-sweep, --same-event-ladders /
    --no-same-event-ladders, --scheduled-close / --no-scheduled-close,
    --stale-quote-hours / --no-stale-quote-check,
    --max-volume-share / --no-volume-cap,
    --buy-min-days-to-close / --no-buy-min-days-to-close, --rank-by,
    --spread-min, --spread-max, --no-band-sweep,
    --no-cap-sweep, --no-sell-sweep, --no-rebalance-sweep,
    --no-move-sweep, --no-maturity-sweep, --no-wait-sweep, --no-close-sweep,
    --no-weight-sweep, --no-category-k-sweep, --workers (or its old name --sell-workers),
    --no-eda, --no-pair-page, --no-model-page,
    --no-pair-data / --pair-data-only, --no-models,
    --dashboard-only, --new-models-only, --accept-changed-simulator),
    configures logging to
    kalshi_backtest.log, constructs the necessary API clients, works out the
    starting balance (--balance, or else what the Kalshi account is worth
    when the run starts), fits the depth model from the saved order-book
    snapshots (depth_model.load_depth_model) so each trade is sized over a
    modeled book, rebuilds the pair database (pair_data.sqlite, every
    potential time-series pair settled since config.PAIR_DATA_START_DATE,
    and every deadline contract on its own, hour by hour;
    _refresh_pair_data) unless --no-pair-data, trains the pair models and
    the single-contract models on that database in a separate process
    (_train_models, which
    calls model_lab.train_in_process into config.MODELS_DIR) unless
    --no-models, delegates the full backtest simulation to
    backtester.run_backtest_sweep(), handing it the training run for the
    Models page's results (or why there is none), saves what
    the dashboard is handed (config.BACKTEST_SWEEP_FILENAME), and then calls
    dashboard.generate_dashboard() to produce the interactive HTML report and
    the folder of chunk files beside it (config.DASHBOARD_FILES_DIRNAME, which
    must be kept with it): every scenario's chunk but the run's own, and, when
    the sell family is on, the Sell select's. Beside the page it also writes
    the names the filter bar's Exclude menus list
    (config.BACKTEST_FILTER_NAMES_FILENAME) and, when the run ran per-category
    k's four runs, the table the page shows (config.K_TABLE_FILENAME).
    With --dashboard-only it runs no backtest: it rebuilds the
    page from the inputs the last full run saved, and then the Data page from
    the saved sweep and listing too, unless --no-eda, the Pairs page from the
    pair database as it is, unless --no-pair-page, and the Models page from
    the saved sweep's model results, unless --no-model-page. A full run
    likewise rebuilds the Data page (eda.build_eda_page, the live dashboard's
    Data tab) after its backtest page, with its own sweep and /series
    listing, unless --no-eda, then the Pairs page (pair_page.build_pair_page,
    the live dashboard's Pairs tab: a report on the database the run rebuilt,
    drawing the run's own k), unless --no-pair-page, and last the Models page
    (model_page.build_model_page, the live dashboard's Models tab: how well
    each model forecast and what trading on it would have paid, from the run's
    own model results, with its Treasury bill yields), unless --no-model-page;
    those pages are reporting only, and a failure in any of them is one
    WARNING that changes neither the exit code nor the pages built before it.
    --pair-data-only rebuilds the pair database and then the Pairs page
    (unless --no-pair-page) and stops, with no account read, no model
    training, no backtest, no backtest page, no Data page and no Models page.
    --new-models-only runs no backtest either: it trains and replays only the
    models that changed since the last full run and adds their results to its
    page and Models page (new_models.run, which makes no request).
    Prints a summary of key metrics (trade count, win rate, total return) to
    the log on completion, closed on every run by what settled-market corpus
    the run read (its assembly time, whether it was cached, and the archive
    cutoff as of assembly, as information).

Dependencies:
    Imports run_backtest_sweep and BacktestSweep from backtester.py, with
    potential_pairs (the list of every potential time-series pair and
    deadline contract settled since config.PAIR_DATA_START_DATE, their
    candles and trades fetched into the caches),
    which it hands to pair_db.py's write_pair_data (with PairDataError, a
    refused build, TooFewPairsError, the refusal of a build under the floor
    of pairs to keep, PairDataSummary, what was written, and stored_pair_count,
    the old file's pairs, from which the fewest a rebuild must keep is
    worked out): this module is the one place the two meet, since pair_db
    never imports the backtester. Imports model_lab, whose train_in_process
    trains the models in a separate process on every full run (unless
    --no-models); besides model_lab's own command line, only this module and
    new_models start a training, and no live module imports model_lab.
    Imports generate_dashboard from dashboard.py, build_historical_client /
    build_prod_live_client / load_series_categories (Kalshi's /series
    listing, read once and handed to the sweep, which files each candidate
    of the per-category k tables by it, the dashboard's returns-by-category
    labels and the Data page) / load_series_fee_multipliers (each series'
    fee multiplier from the same listing, handed to the sweep) from
    historical.py, load_risk_free_rates
    (the T-bill yields the page's Sharpe and Sortino subtract) from
    treasury.py, load_depth_model (the table every trade's modeled order book
    is built from; the backtest's fills line names it) from depth_model.py,
    read_account_balance (the account's cash and open positions,
    the starting balance when --balance is not given) from auth.py,
    build_eda_page (the Data page, built after the backtest page; this is the
    one module of the package that imports eda) from eda.py,
    build_pair_page (the Pairs page, built after the Data page; this is the
    one module of the package that imports pair_page, which reads the pair
    database through pair_db.open_read_only) from pair_page.py,
    build_model_page (the Models page, built last; only this module and
    new_models import model_page, which reads the models' results the
    sweep holds and never the models' files) from model_page.py,
    keep_mac_awake (started before anything is fetched) from keep_awake.py,
    log_step and log_free_disk (each step's time, peak memory and free disk
    space in the log) from step_log.py, run_lock (the lock that keeps two
    backtest commands from running at once in one checkout), new_models (what
    --new-models-only runs; imported only then, since it reads this module), and
    api_error_summary (the one-line reason a failed balance read, a failed
    save or load of the saved sweep file, or a failed rebuild of the pair
    database is reported with) from _http.py.
    It reads, but does not import, the source files of the simulator modules
    (backtester, strategy, scanner, depth_model, historical) and config.py,
    to fingerprint the code a saved sweep was simulated with.
    Imports config itself, to read PAIR_DATA_FILE (where the pair database
    is written), PAIR_DATA_MAX_FAILED_SHARE and PAIR_DATA_MIN_KEPT_SHARE
    (the two rebuild refusals; the first is also the share above which the
    contracts in no pair get a WARNING) when the rebuild runs, and PAIR_DATA_FILE,
    MODELS_DIR, MODEL_LAB_LOG_FILE, MODEL_KINDS, MODEL_FILE_KINDS,
    MODEL_EQUAL_AVERAGE and MODEL_NAMES when the
    training runs, so tests can point them elsewhere, MODELS_DIRNAME and
    MODEL_LAB_LOG_FILENAME for the --no-models help text, and
    MODEL_PAGE_FILENAME (where the Models page is written, and named in the
    --no-model-page help text).
    Imports from config.py:
    PAIR_DATA_FILENAME and PAIR_DATA_START_DATE (the pair-data flags' help
    text and the rebuild's log line), PAIR_DATA_PAGE_FILENAME (the
    --no-pair-page help text),
    PROJECT_ROOT, WORKER_MAX (named in the --workers help text),
    EDA_MAX_WORKERS (the most worker processes the Data page counts
    day files in), BACKTEST_SWEEP_FILENAME, BACKTEST_SWEEP_FORMAT and
    BACKTEST_SWEEP_HEADER_MAX_BYTES (the saved sweep file: where it goes, the
    format tag it is written in, the most of its first line a rebuild reads),
    MIN_BALANCE_CENTS (the low starting-balance WARNING),
    BUY_MIN_DAYS_TO_CLOSE_DEFAULT and BUY_MIN_DAYS_TO_CLOSE_CHOICES (the
    "Skip if closing within" flags' check, help text and pre-fetch echo),
    CATEGORY_K_MIN_TABLE_CANDIDATES (the candidates per-category k's
    walk-forward tables need, named in --no-category-k-sweep's help text),
    K_TABLE_FILENAME (the per-category k table file the page writes beside
    itself, named in the same help text),
    TIME_SERIES_INTERVAL_PROB_DISCOUNT and TIME_SERIES_SAME_EVENT_LADDERS
    (the pre-fetch echo and the flag's help text), the deadline-gap tier constants
    MIN_PRICE_DIFF_SHORT_GAP, MIN_PRICE_DIFF_LONG_GAP, SHORT_DEADLINE_GAP_DAYS,
    MAX_DEADLINE_GAP_DAYS and PRICE_EPSILON (the spread-band tier WARNING),
    the band helpers time_series_spread_band and
    time_series_spread_too_wide — backtest is one of the four band readers
    tests/test_strategy.py::TestTimeSeriesKellyParity::
    test_ast_live_path_reads_toggles_only_through_live_settings allows — and
    live_defaults with its LiveDefaultsError / LiveDefaultsMissing refusals,
    describe_time_series_rule and describe_trade_filter (the pre-fetch echo's
    "live rule=" clause, which names the saved live defaults). Entry point for
    `python3 -m kalshi_betting.backtest`.

Notes:
    Historical data only exists on the production Kalshi API, so both API clients
    always use prod credentials regardless of what mode the live bot was run in.
    The backtest reads market data and, unless --balance is given, the
    account balance, but never submits any orders.

    The starting balance is the amount the simulation starts with, all of it
    cash: its trade sizes follow from it, and the dashboard's total return and
    cumulative-return charts are measured from it. --balance DOLLARS sets it.
    Without the flag the run reads, once and before the fetch, what the
    production account is worth now: the cash on every shard plus what Kalshi
    says the open positions are worth — the portfolio value a live run sizes
    its trades on — so the backtest's trades are sized for the account as it
    stands. When Kalshi's reply has no readable positions value the cash
    alone is used, with a WARNING. A balance that cannot be read, or a read
    that comes to nothing, stops the run before anything is fetched (exit 1,
    the reason on stderr and in the log), since a starting balance nobody
    chose would size every simulated trade for some other account; --balance
    then runs without the read. A starting balance below
    config.MIN_BALANCE_CENTS, the value below which a live run does not
    trade, draws a WARNING, since the backtest trades from it anyway. The
    log's "Starting balance" line and the dashboard's header say where the
    amount came from.

    Every full run trains the four pair models (logit, random forest, XGBoost
    and a small neural network), averages them when
    config.MODEL_EQUAL_AVERAGE is on, and trains the single-contract models
    of config.MODEL_CONTRACT_KINDS, after the pair database's rebuild and
    before the sweep (_train_models), unless --no-models. It trains on the
    database on disk, whichever it is: the one the run rebuilt, the old one
    a refused or failed rebuild kept, or the one --no-pair-data left, and
    the log line before it says which. The training runs in a separate
    process (model_lab.train_in_process), so its memory is freed before the
    sweep; it writes the models folder (config.MODELS_DIR) and its own log
    (config.MODEL_LAB_LOG_FILE). A later run trains again only the month
    models whose data or settings changed, and the final models
    whenever the database's last day of data moved, which a daily rebuild
    does, its format changed, or the saved forecasts do not match their
    checksum. The sweep is
    handed the training run (model_run), and the Models page's results
    replay each trained model and the saved live settings.
    No database file, a training that fails (another training run holding
    the models folder's lock among the reasons) or one that cannot be
    started is one WARNING: the sweep is handed the one-line reason, which
    its model results (BacktestSweep.models) keep and the Models page shows
    beside the kind that was not trained, and the run goes on with its exit
    code unchanged. --no-models hands the sweep None, which builds no model
    results; the Models page, built anyway, then says so. --dashboard-only
    and --pair-data-only never train. Nothing here reaches live trading: a
    live run trades with a model file only once it is picked on the
    dashboard's Trading tab and saved (or given to main.py with --model).

    --new-models-only starts from the saved run (config.BACKTEST_SWEEP_FILENAME)
    and takes every setting from it, so it refuses every other flag. The
    file's first line then holds one more entry, _MODELS_UPDATED: the day each
    newer model was added, which both pages show and a --dashboard-only
    rebuild keeps. The line's date stays the full run's.

    One backtest command runs at a time in a checkout: main() holds
    config.BACKTEST_LOCK_FILE from start to end, and exits 2, naming the
    other command, when it is taken.

    --workers N sets how many worker processes the dashboard simulates its
    Rebalance, "Skip if closing within" and Sell menus and the other
    weightings in (default: what the machine's cores and memory allow,
    parallel.worker_count; 1 runs them in the main process; --sell-workers is
    its old name). The workers are spawned, so they re-import this module:
    main() must only ever run under the `if __name__ == "__main__"` guard at
    the bottom of the file.

    The depth model is fitted before the fetch from the order-book snapshots
    saved by `python3 -m kalshi_betting.depth_model snapshot`, and handed to
    run_backtest_sweep, which sizes each trade over a modeled book built from
    it. With no usable snapshot every trade fills at the top of the book, in
    any size. The config echo's fills= clause says which, and the log names
    the reason.

    --interval-discount overrides the time-series interval discount k for this
    run ONLY: no live module imports this one (main.py's --interval-discount is
    a separate flag), and nothing here writes config.py or the saved live
    defaults — the calibration the run reports is a recommendation for a human
    to act on.

    --same-event-ladders / --no-same-event-ladders (DR-73) is the same kind of
    one-run override for config.TIME_SERIES_SAME_EVENT_LADDERS, and also never
    reaches the live finder — scanner.py binds that constant at import. Unlike
    k, it changes WHICH PAIRS EXIST rather than how they are priced, so it
    applies identically to every swept discount and a run with it on is not
    comparable to a baseline taken without it. The switch is on by the
    operator's 2026-09-26 decision, so a default run pairs ladders and
    --no-same-event-ladders replays the rule as it stood before it.

    --scheduled-close / --no-scheduled-close is the one-run override for
    config.BACKTEST_SCHEDULED_CLOSE (on by default): whether the backtest reads
    each settled market's scheduled close, from a rule learned per series,
    where a live run reads its close. It never reaches a live run.

    --stale-quote-hours N / --no-stale-quote-check is the one-run override for
    config.BACKTEST_STALE_QUOTE_MAX_AGE_SECONDS (24 hours by default): how
    recently each market of an entry, a sale or a Kelly trim must have traded,
    or moved its quote, before the checkpoint. It never reaches a live run.

    --max-volume-share PCT / --no-volume-cap is the one-run override for
    config.BACKTEST_MAX_VOLUME_SHARE (10% by default): the most of a market's
    next-day traded contracts a backtest buy or sale may take. It reads hours
    a live run cannot see, only ever makes a trade smaller, and never reaches
    a live run.

    --buy-min-days-to-close N / --no-buy-min-days-to-close is the one-run
    override for the backtest's "Skip if closing within" (the live setting
    the backtest applies too; config.BUY_MIN_DAYS_TO_CLOSE_DEFAULT, 7 days,
    by default): a pair is bought, or added to, only at a Monday checkpoint
    at least N days before both its markets close, N one of
    config.BUY_MIN_DAYS_TO_CLOSE_CHOICES (0 is off). An N outside those
    choices exits 2 before anything is fetched. It never reaches a live
    run, which reads the saved live defaults (or main.py's own flag).

    That setting reaches kalshi_backtest.log (the pre-fetch echo below and
    run_backtest_sweep's resolved line) AND the HTML dashboard's own page
    header: dashboard._run_settings_html(sweep) prints "same-event ladders:
    on / off / not recorded" (BacktestSweep.same_event_ladders), a recorded
    on/off followed by its reading against the configured switch, beside the
    primary spread band, under the "Period:" line, above every section — so a
    ladder-enabled run's dashboard is no longer indistinguishable from a
    switch-off one and needs no hand labelling. Unlike DR-66b's
    subtitle-coverage caveat, this setting is chosen by the operator on the
    command line rather than discovered by the run, which is why it is named
    rather than banner-flagged. When a run's resolved setting departs from
    the switch this checkout's config sets, all three places say so: the
    echo below appends " (config: on|off)" from this module's binding,
    run_backtest_sweep's own ladder line names the departure in its source
    clause from backtester's, and the header reads backtester's binding
    through BacktestSweep.config_same_event_ladders beside
    same_event_ladders.

    --spread-min/--spread-max set the PRIMARY scenario's backtest-only
    time-series spread band (floor, ceiling) on pB - pA. Once
    config.time_series_spread_band() has resolved and validated it,
    backtester._find_entry layers the floor on the deadline-gap tier through
    config.min_price_diff_for_gap(spread_min=) and refuses a spread above the
    ceiling through config.time_series_spread_too_wide(). They never reach live
    trading (main.py's same-named flags are separate). Either flag may be given
    alone; the omitted side comes from config.BACKTEST_DEFAULT_SPREAD_BAND,
    read through config.time_series_spread_band(None) at call time. Both
    omitted passes spread_band=None, the no-override sentinel, which
    run_backtest_sweep resolves to config.BACKTEST_DEFAULT_SPREAD_BAND and
    logs with that source. The flags (each in [0, 1], and the resolved floor
    strictly less than the resolved ceiling) and the configured default
    band are all validated BEFORE logging is configured (TS-20), so a
    rejected value leaves kalshi_backtest.log untouched. A ceiling at or
    below a deadline-gap tier empties that tier in the primary scenario (or,
    sitting on it, keeps only spreads exactly on it), whatever the floor;
    that is an advisory rather than a rejected value, so it is a WARNING
    logged after logging is configured. The band sweep is ON by default, so
    a default run also simulates every band of the
    config.SPREAD_BAND_SWEEP_FLOORS x SPREAD_BAND_SWEEP_CEILINGS grid (no
    grid ceiling sits at or below either tier) — and, with it, every band
    whose floor sits below a deadline-gap tier a second time with the tier
    floors off (tier_off_sweep=band_sweep: the band's floor alone gates the
    spread and sets the leg-price-sum ceiling, 1 − floor, backtest only);
    --no-band-sweep skips that grid and those
    tier-floors-off runs (band_sweep=False, tier_off_sweep=False): the
    primary scenario still runs, but the dashboard's scenario explorer has no
    scenarios to show, and its filter bar offers the primary band only, with
    the Tier floors select disabled. There is no separate flag for the
    tier-off runs.

    The per-trade size-cap sweep is ON by default too (cap_sweep=True): the
    result carries a lazy backtester.CapSweep over backtester.SIZE_CAP_SWEEP
    (5%..95% and no cap), whose cells are simulated only when a report reads
    them — the run itself simulates nothing extra, and every point it returns,
    the summary block included, is sized at the run's own cap,
    config.BUDGET_FRACTION. The dashboard reads every cell as it is built,
    for its filter bar's Size cap select, the Interval Discount section and
    the scenario explorer's cap axis. With the band sweep's tier-floors-off
    runs on too (the default), a second lazy CapSweep
    (BacktestSweep.tier_off_cap_sweep) covers them at every cap as well, so
    every tier x band x k x cap scenario the page offers is a real
    simulation.
    --no-cap-sweep returns cap_sweep=None, and the dashboard then offers the
    run's own cap only — a far smaller page, built far faster. Like the band
    and k sweeps it is backtest-only: live sizing reads
    its cap from its run's config.LiveSettings, built from the saved live
    defaults.

    The "Sell" family is ON by default too (sell_sweep=True): the result
    carries a lazy SellSweep (BacktestSweep.sell_sweep) that simulates, when
    the dashboard is built, every scenario selling a position early at each
    level of config.TAKE_PROFIT_LEVELS with each minimum of days before
    maturity of config.TAKE_PROFIT_MIN_DAYS (the dashboard's Sell and Min.
    days to maturity selects). None of those scenarios rebalances held
    pairs: the dashboard sets Sell to no selling and shuts it while
    Rebalance is yes. Like the cap sweeps it simulates nothing during the
    run — every figure and point the run returns is unchanged — and
    --no-sell-sweep skips it, leaving both selects disabled. Nothing here
    reaches live trading by itself: a live run sells at its saved sell_at
    level (main.py --sell-at overrides it for one run), which the dashboard's
    Trading tab can set.

    The "Rebalance" family is ON by default too (rebalance_sweep=True): the
    result carries a lazy RebalanceSweep (BacktestSweep.rebalance_sweep)
    that simulates, when the dashboard is built, every scenario again with
    held pairs rebalanced every day — topped up to their
    Kelly size when they have room and sold down to it when they have
    grown past it, the two together (the dashboard's Rebalance select). It
    simulates nothing during the run; --no-rebalance-sweep skips it,
    leaving the select disabled. A live run adds to and trims held pairs
    only by its own saved settings (main.py's flags for one run), which the
    dashboard's Trading tab can set.

    The family's minimum price movements are ON by default with it
    (move_sweep=True): the RebalanceSweep also carries every minimum of
    config.MIN_PRICE_MOVES (RebalanceSweep.min_moves), where a held pair is
    added to or trimmed only once its total price has moved that many
    cents, up or down, since the last trade on it (the dashboard's Min.
    price movement select). They too are simulated only when the dashboard
    is built. --no-move-sweep skips them and still builds Rebalance itself;
    --no-rebalance-sweep skips both.

    So are the family's "Rebalance until" choices (maturity_sweep=True):
    the RebalanceSweep also carries every choice of
    config.REBALANCE_MATURITY_DAYS besides "maturity"
    (RebalanceSweep.maturity_days), where a held position is added to or
    trimmed only while its later market closes at least that many days
    away, at every minimum price movement too. They are simulated only
    when a report reads them (RebalanceSweep.maturity_grid); the dashboard
    reads every one as it is built, for its "Rebalance until" select.
    --no-maturity-sweep skips them (that select then stays shut) and still
    builds Rebalance itself; --no-rebalance-sweep skips them too.

    So are the family's other waits after a trade (wait_sweep=True): the
    RebalanceSweep also carries every choice of
    config.REBALANCE_WAIT_DAYS_CHOICES besides the run's own
    (config.REBALANCE_MIN_DAYS_SINCE_TRADE; RebalanceSweep.wait_days), where
    a held pair is added to or trimmed only once that many days have passed
    since its last trade, at every "Rebalance until" choice and minimum
    price movement too. A run with the family checks held pairs every day
    (new pairs are still bought on Mondays alone), so a shorter wait can
    rebalance sooner. They are simulated only when a report reads them
    (RebalanceSweep.wait_grid); the dashboard reads every one as it is
    built, for its "Wait after a trade" select. --no-wait-sweep skips them
    (that select then offers the run's own wait alone) and still builds
    Rebalance itself; --no-rebalance-sweep skips them too.

    The other "Skip if closing within" choices are ON by default too
    (close_sweep=True): the result carries a lazy CloseSweep
    (BacktestSweep.close_sweep) holding, for every choice of
    config.BUY_MIN_DAYS_TO_CLOSE_CHOICES besides the run's own, the pairs
    that choice would buy (found during the run, after the run's own, in a
    few more entry passes) and every scenario of the grid at it, simulated
    only when a report reads it. The backtest page's "Skip if closing
    within" select shows them: the page's one grid walk simulates each of
    them as the page is built. --no-close-sweep skips them (that select
    then offers the run's own choice alone). A live run applies its own
    saved "Skip if closing within" choice (main.py --buy-min-days-to-close
    for one run).

    The other weightings are ON by default too (weight_sweep=True): the
    result carries a lazy WeightSweep (BacktestSweep.weight_sweep), which
    sizes the run's own pairs by each weighting of config.WEIGHTING_CHOICES
    besides Kelly (equal risk and maximum Sharpe) at every scenario of the
    grid, simulated only when a report reads it. It holds the run's own
    pairs, not copies, so it adds almost nothing to the run or to its saved
    file. --no-weight-sweep skips it. Live runs size by Kelly alone.

    The per-category k option is ON by default too (category_k_sweep=True).
    Per-category k sizes, adds to and trims each time-series pair at the k
    measured on its own Kalshi category's candidates in the band of its mid
    spread, rather than at one k for every pair. The result carries what
    the run found for it (BacktestSweep.category_k, a
    backtester.CategoryKResults): the table built from the run's own
    candidates, each filed under its category by the /series listing main()
    reads once and hands the sweep; and, once
    config.CATEGORY_K_MIN_TABLE_CANDIDATES (100) candidates have settled
    before the run's last Monday, four runs with it (Rebalance no, and
    Rebalance yes until maturity, 1 day and 7 days before maturity) and its
    forecast scored against the run's single k. Unlike the lazy families,
    the four runs are simulated during the run, and one log line says what
    they found. The backtest page's Per-category k Table section shows the
    table, its counts, its forecast scores and the runs' cap and wait, and its filter
    bar's Per-category k menu shows the four runs' results at "Yes" on a
    page that can show every setting they held fixed (spread band 0-1, the
    tier floors off, "Skip if closing within" off, their size cap and wait
    after a trade, and the Rebalance and "Rebalance until" choices that pick
    them). When the four
    runs exist, the page also writes the table beside itself
    (config.K_TABLE_FILENAME, the table's compact JSON); a full run
    without them removes an earlier run's file, and --dashboard-only never
    removes it. --no-category-k-sweep skips the table and the four runs.
    Nothing here reaches live trading: a live run sizes from the table
    saved with its live defaults, if they hold one (main.py --category-k
    for one run), and never reads that file. The defaults server's Trading
    tab offers that file's table on its Per-category k menu
    (config.read_k_table_file), and only a save there puts it in the live
    defaults.

    Every full run saves what it hands generate_dashboard, right after the
    sweep and before the page is built, in config.BACKTEST_SWEEP_FILENAME in
    PROJECT_ROOT (gitignored): the BacktestSweep with every lazy family, the
    start date, the starting balance and where it came from, the /series
    listing, the primary k and the window's last day (the UTC day the sweep
    finished, which the page's Period line names). The file is a gzip stream:
    one line of JSON (the format tag, the simulator fingerprint with a digest
    per module, when it was saved, the Python version and the start date),
    then the inputs pickled; it is written to a ".tmp" file renamed over the
    old one. A save that fails (an object that cannot be pickled, a full disk)
    is one WARNING: the page is still built, and any earlier run's file is
    deleted, since it no longer matches the page.

    --dashboard-only rebuilds the page from that file, with no fetch and no
    Kalshi request: it reads the T-bill yields again and calls
    generate_dashboard with the run's own arguments and its own
    --workers. It never trains a model or reads the forecasts file: the
    Models page is drawn from the saved sweep's own model results. The flags
    that shape a
    run (_RUN_ONLY_FLAGS: --start-date, --balance, --no-cache, --latest-data,
    --max-horizon-days, --interval-discount, --no-sweep, the ladder flags,
    the scheduled-close, stale-quote, volume-cap and "Skip if closing
    within" flags, --rank-by, --spread-min/--spread-max, --no-band-sweep,
    --no-pair-data, --pair-data-only, --no-models and --new-models-only) are
    refused with it;
    the other --no-*-sweep flags drop their lazy family (or, for
    --no-category-k-sweep, per-category k's results) from the loaded sweep
    (_without_families), giving the page a run with those flags would have
    built, and without the size-cap sweep the lazy families that stay are
    kept at the run's own cap, as such a run builds them. The fingerprint
    (_simulator_fingerprint_parts) is a SHA-256 per simulator module over its
    parsed code with docstrings left out, plus one over the config.py
    statements those modules read and everything those statements use, so
    comments, docstrings, layout and dashboard-only constants never count.
    The lazy families simulate their cells while the page is built, with the
    code as it is then, so a rebuild whose fingerprint differs from the
    file's is refused (exit 2) unless --accept-changed-simulator is given:
    the run's own figures and those cells would come from two different
    versions of the code. A missing file exits 2; a file that cannot be read
    or loaded exits 1. Loading a pickle runs the code its objects name, so
    only a file this program wrote should be loaded.

    The pre-fetch echo's "live rule=" clause names the saved live defaults'
    time-series rule and, when one is set, their category/tag filter (never
    main.py's per-run overrides), from a read of its own, failing soft;
    run_backtest_sweep reads them again and logs where THIS run's grid holds
    that rule. Only the dashboard's Trading tab (or ./start_dashboard.sh
    --seed), confirmed through defaults_server, sets the live defaults;
    nothing chosen here reaches live trading by itself. The run's last line
    says how: run ./start_dashboard.sh (it starts the defaults server and
    the live dashboard, whose Backtest tab is the page), choose the scenario
    on the Backtest tab's filter bar, which the Trading tab follows, then
    use the Trading tab's Confirm and save or Confirm and trade button.
"""
import argparse
import ast
import contextlib
import functools
import gzip
import hashlib
import json
import logging
import logging.handlers
import math
import os
import pickle
import platform
import sys
import time
import zlib
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from . import config, model_lab, run_lock
from ._http import api_error_summary
from .auth import read_account_balance
from .backtester import BacktestSweep, potential_pairs, run_backtest_sweep
from .config import (
    BACKTEST_MAX_VOLUME_SHARE,
    BACKTEST_SCHEDULED_CLOSE,
    BACKTEST_STALE_QUOTE_MAX_AGE_SECONDS,
    BACKTEST_SWEEP_FILENAME,
    BACKTEST_SWEEP_FORMAT,
    BACKTEST_SWEEP_HEADER_MAX_BYTES,
    BUY_MIN_DAYS_TO_CLOSE_CHOICES,
    BUY_MIN_DAYS_TO_CLOSE_DEFAULT,
    CATEGORY_K_MIN_TABLE_CANDIDATES,
    EDA_MAX_WORKERS,
    K_TABLE_FILENAME,
    MAX_DEADLINE_GAP_DAYS,
    MIN_BALANCE_CENTS,
    MIN_PRICE_DIFF_LONG_GAP,
    MIN_PRICE_DIFF_SHORT_GAP,
    PAIR_DATA_FILENAME,
    PAIR_DATA_PAGE_FILENAME,
    PAIR_DATA_START_DATE,
    PRICE_EPSILON,
    PROJECT_ROOT,
    RANK_BY_CHOICES,
    RANK_BY_DEFAULT,
    SHORT_DEADLINE_GAP_DAYS,
    TIME_SERIES_INTERVAL_PROB_DISCOUNT,
    TIME_SERIES_SAME_EVENT_LADDERS,
    WORKER_MAX,
    LiveDefaultsError,
    LiveDefaultsMissing,
    describe_time_series_rule,
    describe_trade_filter,
    live_defaults,
    live_setting_text,
    time_series_spread_band,
    time_series_spread_too_wide,
)
from .dashboard import generate_dashboard
from .depth_model import DepthModel, load_depth_model
from .eda import build_eda_page
from .historical import (
    build_historical_client,
    build_prod_live_client,
    load_series_categories,
    load_series_fee_multipliers,
)
from .keep_awake import keep_mac_awake
from .model_page import build_model_page
from .pair_db import (
    PairDataError,
    PairDataSummary,
    TooFewPairsError,
    stored_pair_count,
    write_pair_data,
)
from .pair_page import build_pair_page
from .parallel import code_hashes, worker_count
from .resume import KeptWork, open_kept
from .step_log import log_free_disk, log_step
from .treasury import RiskFreeRates, load_risk_free_rates

# Bytes in a MiB (mebibyte), for the pair database's size in the rebuild's
# log line, in the unit the writer's own line and the peak memory use
_BYTES_PER_MIB = 1024 * 1024


@dataclass(frozen=True)
class StartingBalance:
    """
    The amount a backtest starts with, and where that amount came from.

    main() works it out before the fetch: from --balance when the flag is
    given, otherwise from the Kalshi account (_account_starting_balance). The
    simulation starts with the amount, all of it cash, so its trade sizes
    follow from it, and the dashboard's total return and cumulative-return
    charts are measured from it. The source is printed beside it in the log
    and in the dashboard's header.

    Attributes:
        dollars (float): The starting balance in dollars; a finite amount above 0.
        source (str): A short note saying where the amount came from.

    Raises:
        ValueError: If dollars is not a finite amount above 0.
    """
    dollars: float
    source: str

    def __post_init__(self) -> None:
        # A run cannot start from nothing, and its returns are measured from this amount
        if not (math.isfinite(self.dollars) and self.dollars > 0):
            raise ValueError(
                f"a starting balance must be a finite amount above 0, not {self.dollars!r}")


class StartingBalanceError(Exception):
    """
    The account gave no amount a backtest can start from; the message says why.

    Raised by _account_starting_balance. main() turns it into a stop before
    the fetch (exit 1), adding that --balance chooses an amount instead.
    """


def _account_starting_balance(client) -> StartingBalance:
    """
    Read what the Kalshi account is worth now, the starting balance of a run given no --balance.

    The amount is the account's portfolio value: the cash on every shard plus
    what Kalshi says the open positions are worth. That is the figure a live
    run sizes its trades on, so the backtest's trades are sized for the
    account as it stands. When Kalshi's reply has no readable positions value,
    the cash alone is used and a WARNING says so, as a live run does. The live
    run's check of that value against the contracts held is not made here:
    the backtest risks no money, and the source note names the cash and the
    positions value apart, so a wrong part can be seen.

    Makes one read-only GET of the account balance, retried on temporary
    errors (auth.read_account_balance, which also logs its "Auth OK" line).

    Args:
        client: A production KalshiClient, as historical.build_prod_live_client() makes.

    Returns:
        StartingBalance: The account's value in dollars, and a note naming
            when it was read and what it is made of: "the account's value at
            <time> UTC: cash $X + open positions $Y", or, when the positions
            value could not be read, "the account's cash at <time> UTC; its
            open positions' value could not be read".

    Raises:
        StartingBalanceError: If the balance cannot be read (an error status
            such as 401 for bad credentials, a reply with no readable cash,
            or a network failure that outlasts the retries), or what was read
            comes to nothing: an account worth $0, or no cash beside a
            positions value that could not be read.
    """
    try:
        # One retried read: the cash on each shard and Kalshi's value of the open positions
        account = read_account_balance(client)
    except Exception as e:
        # The failure in one line (the HTTP status and Kalshi's error code, or
        # the error's type and first line), never the SDK's multi-line text
        raise StartingBalanceError(
            f"could not read the account balance ({api_error_summary(e)})") from e
    cash_cents = sum(account.shard_cash_cents.values())
    positions_cents = account.positions_value_cents
    read_at = f"{datetime.now(UTC):%Y-%m-%d %H:%M} UTC"
    if positions_cents is None:
        if cash_cents <= 0:
            # Positions of unknown worth may be held, so never say "worth $0"
            raise StartingBalanceError(
                f"the account's cash is ${cash_cents / 100:,.2f} and its open positions' "
                "value could not be read, so there is nothing to start from")
        logging.warning(
            "Kalshi's balance reply carried no readable portfolio_value — the backtest "
            "starts from the account's cash alone ($%s), as if no position were held",
            f"{cash_cents / 100:,.2f}",
        )
        return StartingBalance(
            cash_cents / 100,
            f"the account's cash at {read_at}; its open positions' value could not be read",
        )
    if cash_cents + positions_cents <= 0:
        raise StartingBalanceError(
            f"the account is worth ${(cash_cents + positions_cents) / 100:,.2f}, so there "
            "is nothing to start from")
    return StartingBalance(
        (cash_cents + positions_cents) / 100,
        f"the account's value at {read_at}: cash ${cash_cents / 100:,.2f} + open "
        f"positions ${positions_cents / 100:,.2f}",
    )


def _stale_quote_text(limit: float | None) -> str:
    """
    A stale-quote limit as the pre-fetch echo and --help name it: "24 h", or "off".

    Args:
        limit (float | None): The limit in seconds; None for the check off.

    Returns:
        str: The hours with %g and " h", or "off".
    """
    return "off" if limit is None else f"{limit / 3600:g} h"


def _volume_cap_text(share: float | None) -> str:
    """
    A volume cap as the pre-fetch echo and --help name it: "10%", or "off".

    Args:
        share (float | None): The share in (0, 1]; None for the cap off.

    Returns:
        str: The percent with %g, or "off".
    """
    return "off" if share is None else f"{share * 100:g}%"


def _skip_closing_text(days: int | None) -> str:
    """
    A "Skip if closing within" minimum as the pre-fetch echo and --help name it: "7 days", or "off".

    Args:
        days (int | None): The days; None or 0 for the rule off.

    Returns:
        str: The days with " days" (" day" for one), or "off".
    """
    if not days:
        return "off"
    return f"{days} day{'' if days == 1 else 's'}"


def _fills_echo(depth_model: DepthModel | None) -> str:
    """
    Say how the run's trades will fill, for the pre-fetch config line.

    Args:
        depth_model (DepthModel | None): The depth table load_depth_model
            fitted, or None when there is none.

    Returns:
        str: "walked book (S snapshots, L ladders)" with a model, otherwise
            "top of book (no usable depth snapshot)". The log line from
            load_depth_model says why there is none.
    """
    if depth_model is None:
        return "top of book (no usable depth snapshot)"
    snapshots, ladders = depth_model.snapshots, depth_model.ladders
    return (f"walked book ({snapshots} snapshot{'' if snapshots == 1 else 's'}, "
            f"{ladders} ladder{'' if ladders == 1 else 's'})")


def _rebalance_echo(rebalance_sweep: bool, move_sweep: bool, maturity_sweep: bool,
                    wait_sweep: bool = True) -> str:
    """
    Say which parts of the Rebalance family the run builds, for the pre-fetch config line.

    Args:
        rebalance_sweep (bool): Whether the family is built at all.
        move_sweep (bool): Whether it carries the minimum price movements.
        maturity_sweep (bool): Whether it carries the "Rebalance until" choices.
        wait_sweep (bool): Whether it carries the other waits after a trade.
            True (default).

    Returns:
        str: "off" without the family; "on" with every part; otherwise "on
            (no ...)" naming each part left out, e.g. "on (no minimum price
            movements, no Rebalance until, no other waits after a trade)".
    """
    if not rebalance_sweep:
        return "off"
    missing = [words for words, built in (("no minimum price movements", move_sweep),
                                          ("no Rebalance until", maturity_sweep),
                                          ("no other waits after a trade", wait_sweep))
               if not built]
    return f"on ({', '.join(missing)})" if missing else "on"


def _log_corpus_provenance(sweep: BacktestSweep) -> None:
    """
    Close the run's report with what settled-market corpus it read.

    The "Period:" line prints start_date → today (the simulated window), and
    the corpus holds no market settled after its assembly. Every run brings
    its corpus up to date — a cache from an earlier UTC day is extended
    through today, so a cached corpus is at most a few hours old (assembled
    earlier the same UTC day) — and this line says which it was (DR-13).
    Logged on every run, "not recorded" included — absence must never be the
    only signal (DR-66). A cache that could not be brought up to date
    (CorpusProvenance.stale: the cutoff read or the extension failed, each
    with its WARNING) is named as an earlier version. The archive cutoff is information only: a market
    settled after it is priced from Kalshi's live candlestick endpoint.

    Args:
        sweep (BacktestSweep): The run's result. Its corpus_provenance is None
            when not recorded (no corpus was fetched, or it did not come from
            an assembled cache).
    """
    provenance = sweep.corpus_provenance
    if provenance is None:
        logging.info(
            "Settled-market corpus: assembly time and archive cutoff not recorded "
            "(no corpus was fetched, or it did not come from an assembled cache)"
        )
        return
    if provenance.assembled_at is None:
        assembled = "assembly time not recorded"
    else:
        assembled = (f"assembled {provenance.assembled_at:%Y-%m-%d %H:%M} UTC, "
                     "holding no market settled after that")
    if provenance.full_assembly_at is not None:
        assembled += (f" (extended day by day since a full assembly of "
                      f"{provenance.full_assembly_at:%Y-%m-%d %H:%M} UTC)")
    if provenance.stale:
        source = ("served as an earlier version: it could not be brought up to "
                  "date this run (see the WARNING above); --no-cache re-assembles it "
                  "in full")
    elif provenance.from_cache:
        source = ("served from an earlier run's cache, assembled earlier today; "
                  "--no-cache re-assembles it in full")
    elif provenance.full_assembly_at is not None:
        source = "extended through today by this run"
    else:
        source = "assembled by this run"
    cutoff = ("not recorded" if provenance.archive_cutoff is None
              else f"{provenance.archive_cutoff:%Y-%m-%d}")
    logging.info(
        "Settled-market corpus: %s (%s); archive cutoff at assembly: %s",
        assembled, source, cutoff,
    )


def _unbuildable_reason(listed) -> str | None:
    """
    Say why a list of potential pairs must not be made into a pair database, if it must not.

    Such a database would be empty or short of many pairs, and writing it
    would replace a good one, so _refresh_pair_data keeps the old file
    instead. Four cases are known before anything is written: a list with
    no pair at all, a candle fill that got candles for none of the pairs'
    markets (the writer would then leave every pair out for want of
    candles), a candle fill that got no candles for more than
    config.PAIR_DATA_MAX_FAILED_SHARE of them (the pairs of those markets
    would be left out), and one-minute prices missing for more than that share
    of the time the pairs' markets with candles were open (the models would
    learn from volatilities that are empty for want of an answer). The
    contracts in no pair count toward none of these (_log_unpaired_fill
    reports theirs). The count of markets covers two kinds of miss: a request Kalshi
    failed or limited, which is not cached, so the next run asks again; and
    a market that misses on every run (one with no close time, which is
    never asked for, one neither endpoint serves, or one with no candle in
    its window). Should misses of the second kind ever pass the share,
    every rebuild is refused until config.PAIR_DATA_MAX_FAILED_SHARE is
    raised.

    Args:
        listed (backtester.PotentialPairList): potential_pairs' result.

    Returns:
        str | None: The reason in plain words, or None when the list may be
            made into a database.
    """
    if not listed.pairs:
        return "the list of potential pairs is empty (no settled market formed one)"
    markets = {leg.ticker for pair in listed.pairs for leg in (pair.leg_1, pair.leg_2)}
    no_candles = listed.provenance.get("candle_fill_failures")
    if not isinstance(no_candles, int):
        return None
    if no_candles >= len(markets):
        return (f"the candle fill got candles for none of the pairs' {len(markets)} markets, "
                "so every pair would be left out")
    # Read when called, so tests can move the bound; rounded so a share that
    # lands exactly on a whole number of markets is not pushed past it by
    # floating-point error
    share = config.PAIR_DATA_MAX_FAILED_SHARE
    if no_candles > round(share * len(markets), 9):
        return (f"the candle fill got no candles for {no_candles} of the pairs' "
                f"{len(markets)} markets, more than the {share:.0%} it may miss "
                "(config.PAIR_DATA_MAX_FAILED_SHARE): Kalshi may have failed or limited the "
                "requests, which the next run asks again, or markets that miss on every "
                "run (no close time, none served, or no candle in the window) may have "
                "passed the share, which only raising it lets through")
    missing = listed.minutes_missing_share
    if missing > share:
        return (f"the one-minute prices are missing for {missing:.1%} of the time the pairs' "
                f"markets were open, more than the {share:.0%} that may be missing "
                "(config.PAIR_DATA_MAX_FAILED_SHARE): what was downloaded is kept, and the "
                "next run asks again only for the rest")
    return None


def _log_unpaired_fill(fill) -> None:
    """
    Log what the download for the contracts in no pair did not get.

    Those contracts never stop a rebuild (_unbuildable_reason counts the
    pairs' markets alone), so this one line is what says that many of them
    are missing: a WARNING when more than config.PAIR_DATA_MAX_FAILED_SHARE
    of them have no hourly or no one-minute prices, INFO otherwise. It is
    logged before the rebuild goes ahead or is refused, so it never says
    whether the database is built.

    Args:
        fill (backtester.UnpairedFill): potential_pairs' counts.
    """
    # Read when called, so tests can move it; rounded so a share that lands
    # exactly on a whole number of contracts is not pushed past it by
    # floating-point error
    share = config.PAIR_DATA_MAX_FAILED_SHARE
    too_many = fill.without_candles + fill.without_minutes > round(share * fill.contracts, 9)
    logging.log(
        logging.WARNING if too_many else logging.INFO,
        "Pair database list: the second download, for the %d contracts in no pair, got no hourly "
        "prices for %d, no one-minute prices for %d more and not every trade of %d; the next run "
        "asks again for what Kalshi failed to serve%s", fill.contracts, fill.without_candles,
        fill.without_minutes, fill.without_trades,
        f". More than {share:.0%} of them have prices missing (config.PAIR_DATA_MAX_FAILED_SHARE), "
        "so Kalshi may have been failing or limiting requests. What is missing for these "
        "contracts never stops the rebuild" if too_many else "")


def _pairs_to_keep(out: Path) -> tuple[int | None, int | None]:
    """
    Work out the fewest pairs a rebuild of the pair database must keep.

    A rebuild must keep config.PAIR_DATA_MIN_KEPT_SHARE of the pairs the old
    file holds, rounded up to a whole pair, so a rebuild that lost many of
    them never replaces a good database. The old file is opened read-only
    (pair_db.stored_pair_count); with no old file, or one that cannot be
    read, there is no floor.

    Args:
        out (Path): Where the database is written (the old file, if any).

    Returns:
        tuple[int | None, int | None]: The old file's pair count and the
            fewest the new one must hold; (None, None) when there is no
            readable old file.
    """
    # The old file's pairs, read through the read-only reader; None when
    # there is no old file or it is not a pair database this code can open
    old = stored_pair_count(out)
    if old is None:
        return None, None
    # Rounded first so a share that lands exactly on a whole number of pairs
    # is not pushed one pair higher by floating-point error
    return old, math.ceil(round(config.PAIR_DATA_MIN_KEPT_SHARE * old, 9))


def _refresh_pair_data(hist_client, live_client, *, series_categories: Mapping[str, Any],
                       use_cache: bool, latest_data: bool = False) -> PairDataSummary | None:
    """
    Rebuild the pair database (config.PAIR_DATA_FILE), never stopping the run.

    The pair database holds every potential time-series pair settled since
    config.PAIR_DATA_START_DATE, and every deadline contract on its own, hour
    by hour (pair_db.open_read_only reads
    it: the Pairs page, and the models' training, which main() starts right
    after this; no live run reads it). This is the one place its
    two halves meet: the backtester's list of potential pairs and contracts
    (backtester.potential_pairs, which reads the settled markets and fills
    the candle and trades caches) and the writer (pair_db.write_pair_data), so pair_db
    never imports the backtester. main() calls it on a full run, unless
    --no-pair-data, after Kalshi's /series listing and the fee multipliers
    are read (the list reads the multipliers from that same cached file)
    and before the sweep; _pair_data_only calls it for --pair-data-only.

    One INFO line before the rebuild and one after it (its time, pairs,
    hourly rows, size, peak memory, the impossible pairs and the pairs left
    out by reason), with one between them on the contracts in no pair
    (_log_unpaired_fill), a WARNING when many of their prices are missing.
    Whatever goes wrong is one WARNING and None, and the old database, if
    there is one, is left as it was: a refused build
    (pair_db.PairDataError: data that cannot make a sound database, a file
    SQLite left beside the old one, or a build that would keep fewer than
    config.PAIR_DATA_MIN_KEPT_SHARE of the old file's pairs, the floor
    _pairs_to_keep works out and the writer checks before its swap, whose
    WARNING, pair_db.TooFewPairsError's, says to move the old file aside
    when the pairing rules changed on purpose: with no old file there is no
    floor), a list
    that must not be built (_unbuildable_reason, checked before anything is
    written: no pair, a candle fill that missed more than
    config.PAIR_DATA_MAX_FAILED_SHARE of the pairs' markets, or one-minute
    prices missing for more than that share of the time those markets were
    open), or any other error.

    Args:
        hist_client: The signed historical client, for the candle requests
            (the archive's endpoint, or the live one for a market settled
            after the archive cutoff).
        live_client: The production live client (the settled-market fetch
            and the event fee overrides).
        series_categories (Mapping[str, Any]): Kalshi's /series listing,
            series ticker to (category, tags), as
            historical.load_series_categories gives it.
        use_cache (bool): Keyword-only. The run's own --no-cache choice,
            handed to potential_pairs unchanged: False puts the database's
            settled markets together again in full and fetches their
            candles again, so the database is never built from a cache the
            run was told not to read.
        latest_data (bool): Keyword-only. The run's own --latest-data choice,
            handed to potential_pairs unchanged.

    Returns:
        pair_db.PairDataSummary | None: What was written. Returns None if the
            database was not rebuilt (the WARNING says why).
    """
    # Read when called, so tests can point it at their own folder
    out = config.PAIR_DATA_FILE
    reads = ("the settled markets (from the cache when it holds them), their hourly "
             "candles, one-minute prices and trades (from their caches, filled first)"
             if use_cache else
             "the settled markets (put together again in full: --no-cache), their hourly "
             "candles and one-minute prices (fetched again into their caches) and their "
             "trades (from the trades cache, filled first)")
    started = time.monotonic()
    try:
        # The old file's pair count and the fewest the new one must keep
        # (None, None with no readable old file: no floor)
        old_pairs, min_pairs = _pairs_to_keep(out)
    except Exception as e:
        logging.warning("Pair database not rebuilt: the old file's pairs could not be counted "
                        "(%s); the old database, if any, is unchanged",
                        api_error_summary(e), exc_info=True)
        return None
    floor = ("no old file to keep pairs from" if old_pairs is None else
             f"it must keep at least {min_pairs:,} of the old file's {old_pairs:,} pairs "
             f"({config.PAIR_DATA_MIN_KEPT_SHARE:.0%}, config.PAIR_DATA_MIN_KEPT_SHARE)")
    logging.info("Pair database: rebuilding %s from every market settled since %s: %s, "
                 "then the file. --no-pair-data skips this; a failure is one WARNING and "
                 "leaves the old file as it was; %s", out, PAIR_DATA_START_DATE, reads, floor)
    try:
        # The writer reads only what it is handed, so the list comes first:
        # every potential pair and every deadline contract, with their candles
        # (hourly and one-minute) and trades already in their caches, so the
        # build itself never asks Kalshi
        listed = potential_pairs(hist_client, live_client, use_cache=use_cache,
                                 latest_data=latest_data)
        _log_unpaired_fill(listed.unpaired_fill)
        reason = _unbuildable_reason(listed)
        if reason is not None:
            logging.warning("Pair database not rebuilt: %s; the old database, if any, is "
                            "unchanged", reason)
            return None
        # The whole database, written beside the old one and swapped in
        # only once complete, from exactly what the list holds, and only
        # when it keeps at least the floor worked out above. The writer logs
        # its own counts of the single contracts
        summary = write_pair_data(listed.pairs, listed.candles_for,
                                  trades_for=listed.trades_for,
                                  minutes_for=listed.minutes_for,
                                  contracts=listed.contracts,
                                  series_categories=series_categories,
                                  data_through=listed.data_through, out=out,
                                  provenance=listed.provenance, min_pairs=min_pairs)
    except TooFewPairsError as e:
        logging.warning("Pair database not rebuilt: the build was refused (%s: %s of the old "
                        "file's %s pairs, config.PAIR_DATA_MIN_KEPT_SHARE); the old database is "
                        "unchanged. If the pairing rules changed on purpose and dropped those "
                        "pairs, move %s aside and run again: with no old file there is no "
                        "floor", e, f"{config.PAIR_DATA_MIN_KEPT_SHARE:.0%}",
                        f"{old_pairs:,}", out)
        return None
    except PairDataError as e:
        logging.warning("Pair database not rebuilt: the build was refused (%s); the old "
                        "database, if any, is unchanged", e)
        return None
    except Exception as e:
        logging.warning("Pair database not rebuilt (%s); the old database, if any, is "
                        "unchanged", api_error_summary(e), exc_info=True)
        return None
    left_out = ", ".join(f"{key.replace('_', ' ')} {count}"
                         for key, count in summary.left_out.items() if key != "impossible")
    logging.info(
        "Pair database rebuilt in %.0f s: %s holds %d pairs (%d impossible, kept out of the "
        "modelling view) and %d hourly rows, %.1f MiB; peak memory %s; pairs left out: %s",
        time.monotonic() - started, summary.path, summary.pairs,
        summary.left_out["impossible"], summary.rows, summary.size_bytes / _BYTES_PER_MIB,
        "not reported" if summary.peak_mib is None else f"{summary.peak_mib:.0f} MiB",
        left_out)
    return summary


def _pair_data_only(*, use_cache: bool, pairs_page: bool, latest_data: bool = False) -> None:
    """
    Rebuild the pair database, then the Pairs page, and stop (--pair-data-only).

    Builds the two clients, reads Kalshi's /series listing as a full run does,
    runs _refresh_pair_data and, once the database is written, builds the
    Pairs page from it (unless --no-pair-page). Nothing else: no account read,
    no model training, no sweep, no saved inputs, no backtest page and no Data
    page. A full run's Pairs page draws its forecast line at the run's own k;
    this run has none, so the page draws it at the backtest's default k
    (config.TIME_SERIES_INTERVAL_PROB_DISCOUNT), which is what a full run uses
    when it is given no --interval-discount.

    Args:
        use_cache (bool): Keyword-only. False with --no-cache.
        pairs_page (bool): Keyword-only. False with --no-pair-page.
        latest_data (bool): Keyword-only. True with --latest-data.

    Raises:
        SystemExit: With a message (exit 1) when the database was not
            rebuilt, since that is the run's only job; the log says why. A
            Pairs page that cannot be built is one WARNING and no stop.
    """
    logging.info("Pair database only (--pair-data-only): no account read, no model "
                 "training, no backtest and no backtest page")
    # Always the production API: the settled markets and candles exist only there
    hist_client = build_historical_client()
    live_client = build_prod_live_client()
    # Kalshi's /series listing, for each contract's category and tags (one
    # read-only GET of /series, which never raises: it falls back to the
    # saved copy or to {}, and the database then files contracts with no
    # category); its fetch also rewrites the cached fee multipliers, which the
    # database's list reads for each contract's fee
    series_categories = load_series_categories(live_client)
    if _refresh_pair_data(hist_client, live_client, series_categories=series_categories,
                          use_cache=use_cache, latest_data=latest_data) is None:
        raise SystemExit("backtest: the pair database was not rebuilt; kalshi_backtest.log "
                         "says why")
    if pairs_page:
        # The page reads the file just written, so it is built only after a rebuild
        # that wrote it; with no run there is no saved k, so the page draws the
        # backtest's default one
        _build_pairs_page(k_reference=TIME_SERIES_INTERVAL_PROB_DISCOUNT)


# Why a run trains no model when there is no pair database to train on: the
# reason run_backtest_sweep is handed, which its model results keep and the
# Models page shows. The
# first is for a run that did not try to rebuild the database (--no-pair-data);
# the second for one whose rebuild wrote no file (its WARNING says why)
_NO_PAIR_DATABASE = "no pair database: run a full backtest without --no-pair-data first"
_NO_PAIR_DATABASE_WRITTEN = ("no pair database: this run's rebuild did not write one "
                             "(its WARNING above says why)")

# What main() tells _train_models about the database on disk, in the words of
# the INFO line before the training: the one this run rebuilt, the old one a
# refused or failed rebuild kept, or the one --no-pair-data left
_DATABASE_REBUILT = "the database this run rebuilt"
_DATABASE_KEPT = "the database from before: this run's rebuild did not replace it"
_DATABASE_LEFT = "the database as it was: --no-pair-data"


def _training_summary(run: model_lab.TrainingRun, minutes: float) -> str:
    """
    Say in one line what a training run did, for the log.

    Args:
        run (model_lab.TrainingRun): What model_lab.train_in_process returned.
        minutes (float): How long the training took, as this process timed
            it (the training process's start included), in minutes.

    Returns:
        str: "Training finished in N.N min: " (a run that reused every model
            finishes too), then for each kind of model the run was asked for
            (in config.MODEL_FILE_KINDS order, by its name in
            config.MODEL_NAMES) the tested months it trained
            and reused and whether its final model was trained or reused, or
            why it was not trained, then the tested months, the forecasts
            this run made (the hourly rows each kind forecast, of pairs and of
            single contracts, added up over the kinds, so one hour counts once
            for each), the forecasts file and the training process's peak memory.
    """
    kinds = []
    trained_kinds = {kind for kind, *_ in run.final_models}
    for kind in config.MODEL_FILE_KINDS:
        name = config.MODEL_NAMES.get(kind, kind)
        if kind in run.not_trained:
            kinds.append(f"{name} not trained ({run.not_trained[kind]})")
            continue
        if kind not in trained_kinds:
            # The run was not asked for it: the average, or a single-contract kind
            continue
        final = "trained" if kind in run.finals_trained else "reused"
        trained = len(run.months_trained.get(kind, ()))
        kinds.append(f"{name}: {trained} tested {'month' if trained == 1 else 'months'} "
                     f"trained, {len(run.months_reused.get(kind, ()))} reused, final model "
                     f"{final}")
    tested = len(run.tested_months)
    if not tested:
        months = "No month tested"
    elif tested == 1:
        months = f"1 tested month ({run.tested_months[0]:%Y-%m})"
    else:
        months = (f"{tested} tested months ({run.tested_months[0]:%Y-%m} to "
                  f"{run.tested_months[-1]:%Y-%m})")
    rows = sum(run.rows_scored.values())
    forecasts = run.predictions_file or "no file (nothing was tested)"
    peak = "not reported" if run.peak_mib is None else f"{run.peak_mib:,.0f} MiB"
    return (f"Training finished in {minutes:.1f} min: {'; '.join(kinds)}. {months}, "
            f"{rows:,} {'forecast' if rows == 1 else 'forecasts'} made this run (hourly "
            f"rows, added up over the kinds), forecasts file {forecasts}; peak memory of "
            f"the training process {peak}")


def _train_models(*, database: str) -> model_lab.TrainingRun | str:
    """
    Train the models on the pair database on disk, never stopping the run.

    main() calls it on a full run, unless --no-models, after the pair
    database's rebuild (or its skip) and before the sweep, and hands what it
    returns to run_backtest_sweep as model_run: a training run there fills
    the Models page's results (each trained model and the saved live settings
    replayed from each tested month, with their forecast scores), and a
    reason fills them with the saved settings alone and that reason.

    It trains on whatever database is at config.PAIR_DATA_FILE: the one this
    run rebuilt, the old one a refused or failed rebuild kept, or the one
    --no-pair-data left as it was (database names which, for the log). The
    training (model_lab.train_in_process) runs in a separate process, so its
    memory is given back before the sweep starts, and writes the models
    folder (config.MODELS_DIR) and its own log (config.MODEL_LAB_LOG_FILE).
    One INFO line before it and one after it (the time, each kind's months
    trained and reused, the forecasts file and the peak memory; a WARNING
    instead when no kind was trained, and a WARNING with the error should
    that line itself fail to be put together, the run still handed on).
    With no database file there is no training: one WARNING, and the reason
    is _NO_PAIR_DATABASE_WRITTEN when this run's rebuild wrote none
    (database is _DATABASE_KEPT), else _NO_PAIR_DATABASE. A training
    that fails (the reason train_in_process returns, such as a database it
    refuses or another training run holding the models folder's lock), or
    that cannot be started at all (any error from train_in_process itself),
    is one WARNING, and its one-line reason is returned; the run goes on
    with its exit code unchanged. Only errors are caught: Ctrl-C still
    stops the run.

    Args:
        database (str): Keyword-only. Which database is on disk, in plain
            words, for the INFO line before the training: _DATABASE_REBUILT,
            _DATABASE_KEPT or _DATABASE_LEFT.

    Returns:
        model_lab.TrainingRun | str: The training run, or why there is none
            (one line, which the sweep's model results keep and the
            Models page shows).
    """
    # Read when called, so tests can point them elsewhere
    db_file, out_dir, log_file = (config.PAIR_DATA_FILE, config.MODELS_DIR,
                                  config.MODEL_LAB_LOG_FILE)
    if not db_file.is_file():
        reason = _NO_PAIR_DATABASE_WRITTEN if database == _DATABASE_KEPT else _NO_PAIR_DATABASE
        logging.warning("Models not trained: %s (there is no file at %s); the backtest goes "
                        "on, and the Models page shows the reason", reason, db_file)
        return reason
    kinds = (*config.MODEL_KINDS, *config.MODEL_CONTRACT_KINDS)
    names = ", ".join(config.MODEL_NAMES.get(kind, kind) for kind in kinds)
    if config.MODEL_EQUAL_AVERAGE:
        names += ", and the first four averaged"
    logging.info(
        "Training the %d models (%s) on %s (%s) into %s, in a separate process: on an empty "
        "models folder this takes about an hour or two (an estimate from a training on a "
        "smaller database), and a later run "
        "trains again only the month models whose data or settings changed and the "
        "final models whenever the database's last day of data moved, its format changed or "
        "the saved forecasts do not match their checksum (a few minutes when nothing changed); "
        "--no-models skips it; progress in %s",
        len(kinds), names, db_file, database, out_dir, log_file)
    started = time.monotonic()
    try:
        # The whole training, in a fresh process whose memory is freed when
        # it ends; a failure inside it comes back as one line, never raised
        run = model_lab.train_in_process(db_file, out_dir, log_file=log_file)
    except Exception as e:
        logging.warning("Models not trained: the training could not be run (%s); the "
                        "backtest goes on, and the Models page shows the reason",
                        api_error_summary(e), exc_info=True)
        return f"the training could not be run: {api_error_summary(e)}"
    minutes = (time.monotonic() - started) / 60
    if isinstance(run, str):
        logging.warning("Models not trained after %.1f min: %s; the backtest goes on, and the "
                        "Models page shows the reason (%s has the details)",
                        minutes, run, log_file)
        return run
    try:
        summary = _training_summary(run, minutes)
        trained_any = bool(run.final_models)
    except Exception as e:
        # The training itself finished: a run whose fields cannot be read
        # for the log line is still handed to the sweep, which checks them
        logging.warning("Training finished in %.1f min, but its summary could not be put "
                        "together (%s); the backtest goes on with the run as it came back",
                        minutes, api_error_summary(e), exc_info=True)
        return run
    if trained_any:
        logging.info("%s", summary)
    else:
        logging.warning("%s. No kind of model was trained; the Models page shows each "
                        "kind's reason", summary)
    return run


# The modules whose code decides what a backtest simulates: during the run, and
# again while its dashboard is built, when the lazy families (the size caps,
# Sell and Rebalance) simulate their cells. With the
# parts of config.py they read, they make up the simulator fingerprint a saved
# sweep is stamped with. dashboard.py is not among them: changing it is what a
# rebuild from the saved sweep is for.
_SIMULATOR_MODULES = ("backtester", "strategy", "scanner", "depth_model", "historical")

# What a full run saves for the dashboard, by key: exactly what main() hands
# generate_dashboard but the T-bill yields (read again by a rebuild) and the
# worker count (a rebuild's own --workers). The trades and the equity
# curve are the sweep's primary point's, so they are not saved twice.
_DASHBOARD_INPUT_KEYS = frozenset({
    "sweep", "start_date", "initial_balance", "balance_source", "series_categories",
    "interval_discount", "period_end",
})

# The flags that only shape a run (what it fetches, trains, simulates and sizes).
# --dashboard-only refuses each one left away from its default, since a page
# rebuilt from a saved run shows that run's own settings; every other option
# is one a rebuild reads (tests/test_backtest.py checks that the two lists
# together cover the parser).
_RUN_ONLY_FLAGS = (
    ("start_date", "--start-date"), ("balance", "--balance"), ("no_cache", "--no-cache"),
    ("latest_data", "--latest-data"),
    ("max_horizon_days", "--max-horizon-days"), ("interval_discount", "--interval-discount"),
    ("no_sweep", "--no-sweep"),
    ("same_event_ladders", "--same-event-ladders / --no-same-event-ladders"),
    ("scheduled_close", "--scheduled-close / --no-scheduled-close"),
    ("stale_quote_hours", "--stale-quote-hours"),
    ("no_stale_quote_check", "--no-stale-quote-check"),
    ("max_volume_share", "--max-volume-share"),
    ("no_volume_cap", "--no-volume-cap"),
    ("buy_min_days_to_close", "--buy-min-days-to-close"),
    ("no_buy_min_days_to_close", "--no-buy-min-days-to-close"), ("rank_by", "--rank-by"),
    ("spread_min", "--spread-min"), ("spread_max", "--spread-max"),
    ("no_band_sweep", "--no-band-sweep"),
    ("no_pair_data", "--no-pair-data"), ("pair_data_only", "--pair-data-only"),
    ("no_models", "--no-models"), ("new_models_only", "--new-models-only"),
)

# The entry a saved run's header gains when only its models were brought up to
# date (new_models.py): each such model's kind, with the day and whether it was
# trained again or added. A reader that does not know the entry ignores it.
_MODELS_UPDATED = "models_updated"
_RETRAINED, _ADDED = "retrained", "added"


class SavedSweepError(Exception):
    """
    The saved sweep file cannot be used for a rebuild; the message says why.

    Raised by _read_saved_header and _load_saved_inputs. main() turns it into
    a stop (exit 1) that says to run the backtest again.
    """


def _without_docstrings(tree: ast.Module) -> ast.Module:
    """
    Remove every docstring from a parsed module, so a fingerprint reads its code alone.

    Why: a rebuild is refused whenever the fingerprint differs, and the
    simulator modules' docstrings are reworded often. Without this, a
    docstring edit, which changes no simulation, would refuse every rebuild
    until --accept-changed-simulator is passed, and a flag that has to be
    passed for harmless edits soon gets passed for real ones too.

    A docstring is the string a module, class or function body opens with.
    Comments are never in the parsed tree, and ast.dump ignores line numbers
    and layout, so with docstrings gone an edit to wording alone leaves the
    fingerprint as it was.

    Args:
        tree (ast.Module): A freshly parsed module; changed in place.

    Returns:
        ast.Module: The same tree, without docstrings.
    """
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if (body and isinstance(body[0], ast.Expr)
                    and isinstance(body[0].value, ast.Constant)
                    and isinstance(body[0].value.value, str)):
                # A body cannot be empty, so a docstring alone becomes "pass"
                node.body = body[1:] or [ast.Pass()]
    return tree


def _config_names_read(tree: ast.Module) -> set[str]:
    """
    The names a simulator module reads from config.py.

    Why: the fingerprint covers only the parts of config.py the simulator
    uses (with _config_closure), not the whole file. config.py also holds the
    dashboard's own constants, and a change to one of those is exactly what a
    rebuild is for; fingerprinting the whole file would refuse that rebuild.
    These names are where that part starts.

    A module reads them as `from .config import NAME` (anywhere in it) or as
    `config.NAME` after `from . import config`, the two ways the package
    reaches config (tests/test_backtest.py checks that the simulator modules
    use no other). A star import reads every name: "*" stands for that.

    Args:
        tree (ast.Module): The module, parsed.

    Returns:
        set[str]: The config names it reads.
    """
    names: set[str] = set()
    aliases: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom) or node.level != 1:
            continue
        if node.module == "config":
            names.update(alias.name for alias in node.names)
        elif node.module is None:
            # `from . import config [as name]`: config.NAME is read through the alias
            aliases.update(alias.asname or alias.name for alias in node.names
                           if alias.name == "config")
    for node in ast.walk(tree):
        if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                and node.value.id in aliases):
            names.add(node.attr)
    return names


def _config_closure(tree: ast.Module, names: set[str]) -> list[tuple[str, str]]:
    """
    The config.py statements that define the names read, and every config name they use.

    Why: a name the simulator reads can depend on others it never names. The
    backtester calls config.rebalance_min_days, which reads
    REBALANCE_MIN_DAYS_SINCE_TRADE_MAX; a change to that constant changes
    what a simulation does, so it must change the fingerprint, or a rebuild
    would mix two versions of the code without a word.

    A constant defined from other constants, a function calling other
    functions, a class whose fields default to constants: each brings in the
    statements its own names come from, until nothing new is reached. A name
    config.py does not define at its top level (an import such as UTC) is
    left out, since its definition is not config's code.

    Args:
        tree (ast.Module): config.py, parsed, its docstrings removed.
        names (set[str]): The names read ("*" for every one).

    Returns:
        list[tuple[str, str]]: Each name reached, in name order, with the
            ast.dump of the statement(s) defining it.
    """
    defined: dict[str, list[ast.stmt]] = {}
    for stmt in tree.body:
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            continue
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound = {stmt.name}
        else:
            # An assignment, or any other top-level statement: the names it stores
            bound = {node.id for node in ast.walk(stmt)
                     if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)}
        for name in bound:
            defined.setdefault(name, []).append(stmt)
    todo = sorted(defined) if "*" in names else sorted(names)
    reached: dict[str, str] = {}
    while todo:
        name = todo.pop()
        if name in reached or name not in defined:
            continue
        reached[name] = "\n".join(ast.dump(stmt) for stmt in defined[name])
        for stmt in defined[name]:
            todo.extend(node.id for node in ast.walk(stmt)
                        if isinstance(node, ast.Name) and node.id in defined
                        and node.id not in reached)
    return sorted(reached.items())


def _config_fingerprint(tree: ast.Module, read: set[str]) -> str:
    """
    Fingerprint the part of config.py the simulator uses.

    Its own function because the rerun of changed models only (new_models.py)
    asks what this part would be without a kind of model, or a change to
    training, that was added since the saved run.

    Args:
        tree (ast.Module): config.py, parsed; its docstrings are removed here.
        read (set[str]): The names the simulator modules read from it
            (_config_names_read).

    Returns:
        str: The SHA-256 hex digest of the statements behind those names
            (_config_closure).
    """
    digest = hashlib.sha256()
    for name, dump in _config_closure(_without_docstrings(tree), read):
        digest.update(f"{name}\0{dump}\0".encode())
    return digest.hexdigest()


def _simulator_fingerprint_parts(sources: Mapping[str, str]) -> dict[str, str]:
    """
    Fingerprint the simulator's code, module by module.

    Each module of _SIMULATOR_MODULES is fingerprinted as the SHA-256 of its
    parsed code (ast.dump, docstrings removed, so comments, docstrings and
    layout never count), and config.py as that of the statements those
    modules read, with everything they use in turn (_config_closure). An edit
    to config.py that no simulator module reads, a dashboard constant say,
    leaves it unchanged. ast.dump's form can change between Python versions,
    so the same code under another Python can fingerprint differently.

    Args:
        sources (Mapping[str, str]): The source text of each of
            _SIMULATOR_MODULES and of "config".

    Returns:
        dict[str, str]: Module name ("config" included) -> hex digest.

    Raises:
        SyntaxError: If a source cannot be parsed.
        KeyError: If a module's source is missing.
    """
    parts: dict[str, str] = {}
    read: set[str] = set()
    for name in _SIMULATOR_MODULES:
        tree = _without_docstrings(ast.parse(sources[name]))
        read |= _config_names_read(tree)
        parts[name] = hashlib.sha256(ast.dump(tree).encode("utf-8")).hexdigest()
    parts["config"] = _config_fingerprint(ast.parse(sources["config"]), read)
    return parts


def _fingerprint_of(parts: Mapping[str, str]) -> str:
    """
    Combine the per-module digests into one fingerprint.

    Args:
        parts (Mapping[str, str]): _simulator_fingerprint_parts' result.

    Returns:
        str: The SHA-256 hex digest over every module's name and digest.
    """
    return hashlib.sha256("".join(
        f"{name}={value}\n" for name, value in sorted(parts.items())).encode()).hexdigest()


@functools.cache
def _loaded_simulator_fingerprint() -> tuple[tuple[str, str], ...]:
    """
    Fingerprint the simulator's code as it is on disk now, once per process.

    main() asks for it as soon as a run starts, so it describes the code the
    run imported moments before; cached, since the code a process runs does
    not change while it runs.

    Returns:
        tuple[tuple[str, str], ...]: (module name, hex digest) pairs, in name order.

    Raises:
        OSError: If a module's file cannot be read.
        SyntaxError: If a module cannot be parsed.
    """
    here = Path(__file__).parent
    sources = {name: (here / f"{name}.py").read_text(encoding="utf-8")
               for name in (*_SIMULATOR_MODULES, "config")}
    return tuple(sorted(_simulator_fingerprint_parts(sources).items()))


def _changed_modules(saved: Mapping[str, Any], now: Mapping[str, str]) -> list[str]:
    """
    Name the simulator files whose fingerprint differs between a saved run and this code.

    Args:
        saved (Mapping[str, Any]): The saved file's per-module digests.
        now (Mapping[str, str]): This code's.

    Returns:
        list[str]: "<module>.py" for each one that differs, in a fixed order.
    """
    return [f"{name}.py" for name in (*_SIMULATOR_MODULES, "config")
            if saved.get(name) != now.get(name)]


def _dashboard_inputs(sweep: BacktestSweep, start_date: date, start: StartingBalance,
                      series_categories: dict, period_end: date) -> dict[str, Any]:
    """
    Gather what main() hands generate_dashboard, as a full run saves it.

    Args:
        sweep (BacktestSweep): run_backtest_sweep's result.
        start_date (date): The run's first day.
        start (StartingBalance): Its starting balance and where it came from.
        series_categories (dict): Kalshi's /series listing, as the run read it.
        period_end (date): The window's last day (the UTC day the sweep finished).

    Returns:
        dict[str, Any]: One value per key of _DASHBOARD_INPUT_KEYS.
    """
    return {
        "sweep": sweep, "start_date": start_date, "initial_balance": start.dollars,
        "balance_source": start.source, "series_categories": series_categories,
        # The k the plotted trades were sized at, read back off the point
        "interval_discount": sweep.primary.k, "period_end": period_end,
    }


def _models_updated(header: Mapping[str, Any] | None) -> dict[str, tuple[date, str]]:
    """
    Read which models of a saved run are newer than the rest of it.

    Args:
        header (Mapping[str, Any] | None): The saved run's first line; None
            for a run that has just ended.

    Returns:
        dict[str, tuple[date, str]]: Each such model's kind, with the day its
            results were added and _RETRAINED or _ADDED; {} when every result
            is the full run's own.
    """
    return {kind: (date.fromisoformat(day), how)
            for kind, (day, how) in ((header or {}).get(_MODELS_UPDATED) or {}).items()}


def _day_words(day: date) -> str:
    """
    Write a day as the note about newer models does.

    Args:
        day (date): The day.

    Returns:
        str: Such as "December 26".
    """
    return f"{day:%B} {day.day}"


def _models_note(header: Mapping[str, Any] | None) -> str:
    """
    Say which models are newer than the rest of the page, for the two pages that show them.

    Args:
        header (Mapping[str, Any] | None): As for _models_updated.

    Returns:
        str: Such as "Neural network retrained December 26. Everything else
            is from the full run of December 25."; "" when none is newer.
    """
    updated = _models_updated(header)
    if not updated:
        return ""
    # The models brought up to date on one day, in one way, share a sentence
    groups: dict[tuple[date, str], list[str]] = {}
    for kind in config.MODEL_FILE_KINDS:
        if kind in updated:
            groups.setdefault(updated[kind], []).append(config.MODEL_NAMES[kind])
    lines = [f"{join_names(names)} {how} {_day_words(day)}."
             for (day, how), names in sorted(groups.items(), key=lambda item: item[0])]
    # The saved time is UTC; the note names the reader's own day
    ran = datetime.fromisoformat(header["saved_at"]).astimezone().date()
    return " ".join([*lines, f"Everything else is from the full run of {_day_words(ran)}."])


def join_names(names: list[str]) -> str:
    """
    Write some names as a sentence lists them.

    Args:
        names (list[str]): The names, at least one.

    Returns:
        str: Such as "Logit, XGBoost and Neural network".
    """
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def _live_model_is_older(header: Mapping[str, Any] | None, sweep: BacktestSweep) -> bool:
    """
    Tell whether the live settings a run read trade an older version of a model it now shows.

    Args:
        header (Mapping[str, Any] | None): As for _models_updated.
        sweep (BacktestSweep): The run's results, which hold the live settings it read.

    Returns:
        bool: True when those settings name a model of a kind that was
            brought up to date since, and not the file shown now.
    """
    updated = _models_updated(header)
    if sweep.live_model is None or sweep.live_model[0] not in updated:
        return False
    kind, _file, digest = sweep.live_model
    return {one: mark for one, _name, mark, *_ in sweep.models.final_models}.get(kind) != digest


def _build_dashboard(inputs: Mapping[str, Any], *, risk_free, workers: int,
                     remove_stale_k_table: bool = False,
                     kept: KeptWork | None = None,
                     header: Mapping[str, Any] | None = None) -> Path:
    """
    Write the dashboard from a run's inputs: the one call a full run and a rebuild share.

    It writes the page and its folder of chunk files, and beside them the
    names its filter bar's Exclude menus list
    (config.BACKTEST_FILTER_NAMES_FILENAME) and, when the sweep holds
    per-category k's four runs, the table its Per-category k Table section
    shows (config.K_TABLE_FILENAME).

    Args:
        inputs (Mapping[str, Any]): _dashboard_inputs' result, or a saved copy of it.
        risk_free: treasury.load_risk_free_rates' bill yields.
        workers (int): The most worker processes the page's menus are simulated in.
        remove_stale_k_table (bool): Keyword-only. Whether an earlier run's
            per-category k table file is removed when this sweep holds no
            four runs to write in its place: True for a full run, False for
            a --dashboard-only rebuild. False (default) never removes it.
        kept (KeptWork | None): Keyword-only. Where finished cells are kept in
            case the build stops (_kept_work). None (default) keeps none.
        header (Mapping[str, Any] | None): Keyword-only. The saved run's first
            line, which says whether some models are newer than the rest;
            None (default) for a run that has just ended.

    Returns:
        Path: The page written.
    """
    sweep = inputs["sweep"]
    # balance_source: the header says where the starting balance came from;
    # period_end: the window's last day, the run's own even on a later rebuild;
    # remove_stale_k_table: whether this path may remove an earlier run's
    # per-category k table file (a full run may, a rebuild may not)
    return generate_dashboard(sweep.primary.trades, sweep.primary.equity_df,
                              inputs["start_date"], inputs["initial_balance"],
                              sweep=sweep, interval_discount=inputs["interval_discount"],
                              series_categories=inputs["series_categories"],
                              risk_free=risk_free, workers=workers,
                              balance_source=inputs["balance_source"],
                              period_end=inputs["period_end"],
                              remove_stale_k_table=remove_stale_k_table, kept=kept,
                              models_note=_models_note(header))


def _build_data_page(inputs: Mapping[str, Any], *, workers: int) -> None:
    """
    Rebuild the Data page (the live dashboard's Data tab) from a run's inputs, never stopping the run.

    eda.build_eda_page counts the cached day files (reusing every saved
    summary that still matches) and takes the k view from the run's sweep.
    It never raises; it is called inside a try anyway, so that whatever goes
    wrong is one WARNING and the run's exit code and backtest page are
    untouched. Reporting only: nothing the backtest computed is read back.

    Args:
        inputs (Mapping[str, Any]): _dashboard_inputs' result, or a saved copy
            of it (its sweep and its /series listing are read).
        workers (int): The dashboard's worker count; the Data page
            uses at most that many, and never more than config.EDA_MAX_WORKERS.
    """
    # Before the call, so a long first build is not taken for a hang
    logging.info("Building the Data page from backtest_cache/: the first build (or one after "
                 "many new day files) reads each cached day file once and can take several "
                 "minutes (about 10 on a full cache); later builds take seconds. --no-eda "
                 "skips it")
    try:
        page = build_eda_page(sweep=inputs["sweep"],
                              series_categories=inputs["series_categories"],
                              workers=min(workers, EDA_MAX_WORKERS))
    except Exception as e:
        logging.warning("Data page not built (%s); the backtest page above is unchanged",
                        api_error_summary(e), exc_info=True)
        return
    if page is None:
        logging.warning("Data page: no page could be written (the WARNING above says why); "
                        "the backtest page above is unchanged")
    else:
        logging.info("Data page written: %s (the live dashboard's Data tab)", page)


def _build_pairs_page(*, k_reference: float | None) -> None:
    """
    Write the Pairs page (the live dashboard's Pairs tab) from the pair database, never stopping the run.

    pair_page.build_pair_page opens pair_data.sqlite read-only, draws what it
    holds and writes pair_data_page.html beside the other pages. It never
    raises; it is called inside a try anyway, so that whatever goes wrong is
    one WARNING and the run's exit code and the pages built before it are
    untouched. With no database (a run given --no-pair-data before one was
    ever built, or a rebuild that failed) the page says so itself. Reporting
    only: nothing the backtest computed is read back, apart from the k whose
    forecast line the page draws.

    Args:
        k_reference (float | None): Keyword-only. The k the page draws its
            forecast line at (1 - k x mid spread): the run's own, or the
            backtest's default for --pair-data-only. None draws no line.
    """
    # Before the call, so a slow first build on a large database is not taken for a hang
    logging.info("Building the Pairs page from %s (a few seconds to a minute, by how many "
                 "hourly rows it holds); --no-pair-page skips it", PAIR_DATA_FILENAME)
    try:
        page = build_pair_page(k_reference=k_reference)
    except Exception as e:
        logging.warning("Pairs page not built (%s); the pages built before it are unchanged",
                        api_error_summary(e), exc_info=True)
        return
    if page is None:
        logging.warning("Pairs page: no page could be written (the WARNING above says why); "
                        "the pages built before it are unchanged")
    else:
        logging.info("Pairs page written: %s (the live dashboard's Pairs tab)", page)


def live_values(sweep: BacktestSweep) -> dict[str, Any]:
    """
    Gather the saved live settings a sweep read, which it keeps in a field each.

    Args:
        sweep (BacktestSweep): The run's sweep, or a saved one, that read some.

    Returns:
        dict[str, Any]: Each setting's field name (config.LIVE_TOGGLE_FIELDS)
            and its value.
    """
    values = {name: getattr(sweep, f"live_{name}") for name in config.LIVE_TOGGLE_FIELDS}
    if values["model"] is not None:
        # The sweep keeps the chosen model as plain (kind, file, digest)
        values["model"] = config.ModelPin(*values["model"])
    return values


def _settings_used(sweep: BacktestSweep) -> dict[str, str] | None:
    """
    Word every saved live setting this sweep read, for the Models page to keep.

    The live dashboard compares these words with the settings saved when its
    Models tab is opened, so both sides are worded by config.live_setting_text,
    which never words two different values alike.

    Args:
        sweep (BacktestSweep): The run's sweep, or a saved one (its live_* fields).

    Returns:
        dict[str, str] | None: Each setting's field name (config.LIVE_TOGGLE_FIELDS)
            and its value in words; None when the sweep read no saved settings.
    """
    if sweep.live_origin is None:
        return None
    return {name: live_setting_text(name, value) for name, value in live_values(sweep).items()}


def _build_models_page(inputs: Mapping[str, Any], *, risk_free,
                       header: Mapping[str, Any] | None = None,
                       out_path: Path | None = None) -> Path | None:
    """
    Write the Models page (the live dashboard's Models tab) from the run's model results, never stopping the run.

    model_page.build_model_page draws the models' results the sweep holds
    (inputs["sweep"].models: how well each trained model forecast, and what
    trading on each forecast would have paid in the run's replays) and writes
    model_dashboard.html beside the other pages. It never raises; it is called
    inside a try anyway, so that whatever goes wrong is one WARNING and the
    run's exit code and the pages built before it are untouched. With no
    results (a run given --no-models, or a saved sweep from before the
    results existed) the page says so itself, and nothing else. With results
    it also shows the reports scripts/model_accuracy_test.py left in its
    folder, if any, and keeps the saved live settings the run read
    (_settings_used). Reporting only: nothing the
    backtest computed is read back, and no model file is opened.

    Args:
        inputs (Mapping[str, Any]): _dashboard_inputs' result, or a saved copy
            of it (its sweep's models are read).
        risk_free: treasury.load_risk_free_rates' bill yields, the same ones
            the backtest page's Sharpe and Sortino ratios subtract.
        header (Mapping[str, Any] | None): As for _build_dashboard.
        out_path (Path | None): Where to write it; None (default) is its
            place beside the other pages.

    Returns:
        Path | None: The page; None when none could be written (the log says why).
    """
    # Before the call, so a slow build is not taken for a hang
    logging.info("Building the Models page from the run's model results; "
                 "--no-model-page skips it")
    try:
        # Where the live dashboard's Models tab reads the page
        page = build_model_page(inputs["sweep"].models, risk_free_rates=risk_free,
                                out_path=out_path or PROJECT_ROOT / config.MODEL_PAGE_FILENAME,
                                # The accuracy test's reports, if one was ever run
                                reports_dir=PROJECT_ROOT / config.MODEL_ACCURACY_TEST_DIRNAME,
                                # So the Models tab can say when they have changed since
                                settings_used=_settings_used(inputs["sweep"]),
                                note=_models_note(header),
                                live_model_older=_live_model_is_older(header,
                                                                      inputs["sweep"]))
    except Exception as e:
        logging.warning("Models page not built (%s); the pages built before it are unchanged",
                        api_error_summary(e), exc_info=True)
        return None
    if page is None:
        logging.warning("Models page: no page could be written (the WARNING above says why); "
                        "the pages built before it are unchanged")
    else:
        logging.info("Models page written: %s (the live dashboard's Models tab)", page)
    return page


def _build_pages(inputs: Mapping[str, Any], *, risk_free, workers: int,
                 data_page: bool, pairs_page: bool, models_page: bool,
                 remove_stale_k_table: bool = False, kept: KeptWork | None = None,
                 header: Mapping[str, Any] | None = None) -> None:
    """
    Write the backtest page and then, unless told not to, the Data, Pairs and Models pages: what a full run and a rebuild both end on.

    The backtest page is written with the files beside it (_build_dashboard),
    the per-category k table file among them when the sweep holds that
    option's four runs. The Data page, the Pairs page and the Models page
    follow it in that order, each in its own try, so one that fails costs
    nothing above it.

    Args:
        inputs (Mapping[str, Any]): _dashboard_inputs' result, or a saved copy of it.
        risk_free: treasury.load_risk_free_rates' bill yields.
        workers (int): The most worker processes the page's menus are simulated in.
        data_page (bool): False (--no-eda) skips the Data page.
        pairs_page (bool): Keyword-only. False (--no-pair-page) skips the Pairs
            page, which is drawn with the run's own k (inputs["interval_discount"]).
        models_page (bool): Keyword-only. False (--no-model-page) skips the
            Models page, which is drawn from the sweep's model results
            (inputs["sweep"].models) and the run's bill yields.
        remove_stale_k_table (bool): Keyword-only. Whether an earlier run's
            per-category k table file (config.K_TABLE_FILENAME) is removed
            when this sweep holds no four runs to write in its place: main()
            passes True for a full run, _rebuild_dashboard False. False
            (default) never removes it.
        kept (KeptWork | None): Keyword-only. As for _build_dashboard.
        header (Mapping[str, Any] | None): Keyword-only. As for _build_dashboard.
    """
    # The page and the files beside it; only a full run may remove an
    # earlier run's per-category k table file
    with log_step("building the results page, all steps"):
        _build_dashboard(inputs, risk_free=risk_free, workers=workers,
                         remove_stale_k_table=remove_stale_k_table, kept=kept, header=header)
    if data_page:
        # After the backtest page, so a Data page that fails costs nothing above
        with log_step("building the Data page"):
            _build_data_page(inputs, workers=workers)
    if pairs_page:
        # After the Data page (which can take minutes on a first build), reading
        # the database the run rebuilt before its sweep, or the one already there
        with log_step("building the Pairs page"):
            _build_pairs_page(k_reference=inputs["interval_discount"])
    if models_page:
        # Last, after the Pairs page: it reads the model results the sweep
        # already holds, so what the pages before it did costs it nothing
        with log_step("building the Models page"):
            _build_models_page(inputs, risk_free=risk_free, header=header)


def _write_saved_run(path: Path, header: Mapping[str, Any], inputs: Mapping[str, Any]) -> None:
    """
    Write a saved run's file: one line of JSON, then its inputs pickled, as one gzip stream.

    Args:
        path (Path): Where to write it.
        header (Mapping[str, Any]): The first line (_read_header_line).
        inputs (Mapping[str, Any]): _dashboard_inputs' result.

    Raises:
        Exception: Whatever stopped it (a full disk, an object that cannot be
            pickled); a part of the file may then be there.
    """
    # compresslevel 1, like the day slices: the file is large and written once
    with gzip.open(path, "wb", compresslevel=1) as handle:
        handle.write(json.dumps(header, sort_keys=True).encode("utf-8") + b"\n")
        pickle.dump(dict(inputs), handle, protocol=pickle.HIGHEST_PROTOCOL)


def _save_dashboard_inputs(path: Path, inputs: Mapping[str, Any],
                           parts: Mapping[str, str] | None) -> bool:
    """
    Save a run's dashboard inputs for --dashboard-only, never stopping the run.

    The file is a gzip stream: one line of JSON (the format tag, the simulator
    fingerprint with its per-module digests, when it was saved, the Python
    version and the run's start date), then the inputs pickled. It is written
    to a sibling ".tmp" file renamed over the old one, so a file at the path
    is always a whole one. Saving can fail (an object that cannot be pickled,
    a full disk): one WARNING then says so, the leftover file and any earlier
    run's file are deleted, since that one no longer matches the page this run
    builds, and the run goes on to build its page.

    Args:
        path (Path): Where the file goes (PROJECT_ROOT / BACKTEST_SWEEP_FILENAME).
        inputs (Mapping[str, Any]): _dashboard_inputs' result.
        parts (Mapping[str, str] | None): The simulator's per-module digests
            when the run started; None when they could not be computed, which
            saves nothing.

    Returns:
        bool: Whether the file at the path is now this run's.
    """
    tmp = path.with_name(path.name + ".tmp")
    logging.info("Saving this run's dashboard inputs to %s, for --dashboard-only", path)
    started = time.perf_counter()
    try:
        if parts is None:
            raise ValueError("the simulator's code could not be fingerprinted when the run "
                             "started (see the WARNING above)")
        header = {
            "format": BACKTEST_SWEEP_FORMAT,
            "fingerprint": _fingerprint_of(parts),
            "fingerprint_parts": dict(parts),
            "saved_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "python": platform.python_version(),
            "start_date": inputs["start_date"].isoformat(),
        }
        _write_saved_run(tmp, header, inputs)
        tmp.replace(path)
    except Exception as e:
        for leftover in (tmp, path):
            try:
                leftover.unlink(missing_ok=True)
            except OSError:
                pass
        logging.warning(
            "Could not save this run's dashboard inputs (%s): the page is still built, but "
            "--dashboard-only cannot rebuild it from this run, and any earlier run's saved "
            "file was removed since it no longer matches the page", api_error_summary(e))
        return False
    logging.info(
        "Saved this run's dashboard inputs (%.1f MB in %.1f s): python3 -m "
        "kalshi_betting.backtest --dashboard-only rebuilds the page from them",
        path.stat().st_size / 1e6, time.perf_counter() - started)
    return True


def _read_header_line(handle) -> dict[str, Any]:
    """
    Read and check a saved sweep file's first line, from its open gzip stream.

    Args:
        handle: The file, opened with gzip.open(path, "rb"), at its start.

    Returns:
        dict[str, Any]: The header: its format is BACKTEST_SWEEP_FORMAT, its
            fingerprint a string and its fingerprint_parts a dict of strings.

    Raises:
        SavedSweepError: If the line is not a saved sweep's header in this format.
    """
    line = handle.readline(BACKTEST_SWEEP_HEADER_MAX_BYTES + 1)
    if not line.endswith(b"\n"):
        raise SavedSweepError("it does not start with a saved backtest's header line")
    try:
        header = json.loads(line)
    except ValueError:
        raise SavedSweepError("its header line is not JSON") from None
    if not isinstance(header, dict):
        raise SavedSweepError("its header line is not a JSON object")
    if header.get("format") != BACKTEST_SWEEP_FORMAT:
        raise SavedSweepError(f"it is in format {header.get('format')!r}, and this code "
                              f"reads {BACKTEST_SWEEP_FORMAT!r}")
    parts = header.get("fingerprint_parts")
    if (not isinstance(header.get("fingerprint"), str) or not isinstance(parts, dict)
            or not all(isinstance(k, str) and isinstance(v, str) for k, v in parts.items())):
        raise SavedSweepError("its header line names no simulator fingerprint")
    return header


def _read_saved_header(path: Path) -> dict[str, Any]:
    """
    Read a saved sweep file's header line alone, without loading the run.

    Args:
        path (Path): The saved file.

    Returns:
        dict[str, Any]: The checked header (_read_header_line).

    Raises:
        SavedSweepError: If the file cannot be read or its header is not one
            in this format.
    """
    try:
        with gzip.open(path, "rb") as handle:
            return _read_header_line(handle)
    except (OSError, EOFError, zlib.error) as e:
        # gzip.BadGzipFile is an OSError; zlib.error a damaged stream
        raise SavedSweepError(f"it cannot be read ({api_error_summary(e)})") from e


def _load_saved_inputs(path: Path) -> dict[str, Any]:
    """
    Load the dashboard inputs a full run saved, checking their shape.

    Loading a pickle runs the code its objects name, so only a file this
    program wrote should ever be loaded: the file lives in the checkout's own
    folder and is gitignored.

    Args:
        path (Path): The saved file.

    Returns:
        dict[str, Any]: One value per key of _DASHBOARD_INPUT_KEYS, the sweep
            a BacktestSweep and both dates real dates.

    Raises:
        SavedSweepError: If the file cannot be read or unpickled with this
            code, or what it holds is not a run's dashboard inputs.
    """
    try:
        with gzip.open(path, "rb") as handle:
            _read_header_line(handle)
            inputs = pickle.load(handle)
    except SavedSweepError:
        raise
    except Exception as e:
        # A truncated or damaged stream, or a class this code no longer has
        raise SavedSweepError(f"its saved run could not be loaded ({api_error_summary(e)})") from e
    if not isinstance(inputs, dict) or set(inputs) != _DASHBOARD_INPUT_KEYS:
        raise SavedSweepError("it does not hold a run's dashboard inputs")
    if not (isinstance(inputs["sweep"], BacktestSweep)
            and isinstance(inputs["start_date"], date)
            and isinstance(inputs["period_end"], date)):
        raise SavedSweepError("its sweep or its dates are not what a run saves")
    return inputs


def _without_families(sweep: BacktestSweep, *, cap_sweep: bool, sell_sweep: bool,
                      rebalance_sweep: bool, move_sweep: bool,
                      maturity_sweep: bool, close_sweep: bool,
                      category_k_sweep: bool, wait_sweep: bool = True,
                      weight_sweep: bool = True) -> tuple[BacktestSweep, list[str]]:
    """
    Drop families from a loaded sweep, as a run given the matching --no-*-sweep flags builds it.

    Each flag that is False drops its family, so the rebuilt page leaves its
    select disabled and skips its simulations: a quick page for checking a
    change. Without the size-cap sweep, a run builds the Sell, Rebalance,
    close and weighting families at its own cap alone, so those that stay are narrowed
    to it too. Without the minimum price movements, the Rebalance family
    stays and carries none; without the "Rebalance until" choices, or the
    other waits after a trade, likewise.
    Per-category k's results (BacktestSweep.category_k) are not a lazy
    family: the run simulated their four runs already, at the saved live
    defaults' cap and wait after a trade or else its own, whatever the
    size-cap sweep or the other waits, so only their own flag drops them.

    Args:
        sweep (BacktestSweep): The loaded sweep; left as it is.
        cap_sweep, sell_sweep, rebalance_sweep, move_sweep, maturity_sweep,
            close_sweep, category_k_sweep (bool): Whether each family stays.
        wait_sweep (bool): Keyword-only. Whether the Rebalance family keeps
            its other waits after a trade. True (default).
        weight_sweep (bool): Keyword-only. Whether the other weightings stay.
            True (default).

    Returns:
        tuple[BacktestSweep, list[str]]: The sweep the page is built from
            (the same object when nothing is dropped), and a short note per
            family dropped, for the log.
    """
    changes: dict[str, Any] = {}
    dropped: list[str] = []
    if not cap_sweep:
        if sweep.cap_sweep is not None or sweep.tier_off_cap_sweep is not None:
            changes.update(cap_sweep=None, tier_off_cap_sweep=None)
            dropped.append("the size caps (--no-cap-sweep)")
        # The other lazy families at the run's own cap, as a run without the
        # size-cap sweep builds them
        for name in ("sell_sweep", "rebalance_sweep", "close_sweep", "weight_sweep"):
            family = getattr(sweep, name)
            if family is not None and family.caps != (family.primary_cap,):
                changes[name] = replace(family, caps=(family.primary_cap,))
    if not sell_sweep and sweep.sell_sweep is not None:
        changes["sell_sweep"] = None
        dropped.append("Sell (--no-sell-sweep)")
    if not rebalance_sweep and sweep.rebalance_sweep is not None:
        changes["rebalance_sweep"] = None
        dropped.append("Rebalance (--no-rebalance-sweep)")
    elif sweep.rebalance_sweep is not None:
        # The family stays, narrowed above when it had to be, without the
        # parts its flags drop
        family = changes.get("rebalance_sweep", sweep.rebalance_sweep)
        if not move_sweep and family.min_moves:
            family = changes["rebalance_sweep"] = replace(family, min_moves=())
            dropped.append("Min. price movement (--no-move-sweep)")
        if not maturity_sweep and family.maturity_days:
            family = changes["rebalance_sweep"] = replace(family, maturity_days=())
            dropped.append("Rebalance until (--no-maturity-sweep)")
        # getattr: a family saved before the waits existed has none to drop
        if not wait_sweep and getattr(family, "wait_days", ()):
            changes["rebalance_sweep"] = replace(family, wait_days=())
            dropped.append("Wait after a trade (--no-wait-sweep)")
    if not close_sweep and sweep.close_sweep is not None:
        changes["close_sweep"] = None
        dropped.append("the other \"Skip if closing within\" choices (--no-close-sweep)")
    if not weight_sweep and sweep.weight_sweep is not None:
        changes["weight_sweep"] = None
        dropped.append("the other weightings (--no-weight-sweep)")
    if not category_k_sweep and sweep.category_k is not None:
        changes["category_k"] = None
        dropped.append("per-category k (--no-category-k-sweep)")
    return (replace(sweep, **changes) if changes else sweep), dropped


def _configure_logging() -> None:
    """
    Send the log to kalshi_backtest.log in PROJECT_ROOT, as every run of this CLI does.

    No console handler: nothing reaches stdout.
    """
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-8s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=[
            # BS-25: a single unrotated FileHandler grew to 398MB during one backtest
            # sweep. 20MB/3 backups is logging infra sized for this CLI's own verbosity,
            # not a strategy constant, so it stays inline rather than in config.py.
            # TS-02: that budget only holds many runs because the per-ticker
            # candlestick failure is now ONE line (no HTTP header dump) and the
            # misses are summarized once per run by _fetch_candles_parallel.
            # Before that, 99.5% of this file was that single warning and a
            # sweep evicted ~419 MB of pre-sweep history through this rotation.
            # delay=True: the file is opened on the first emit, not at
            # construction, so a run that exits before logging anything leaves
            # no file behind. Matches main.py and scheduler.py (TS-20).
            logging.handlers.RotatingFileHandler(
                PROJECT_ROOT / "kalshi_backtest.log", maxBytes=20 * 1024 * 1024,
                backupCount=3, delay=True,
            ),
        ],
    )


def _workers(requested: int | None) -> int:
    """
    Decide how many worker processes the dashboard's simulations use, and log it.

    Also notes the code as it is on disk now (parallel.code_hashes), so that a
    worker started hours later can tell whether it changed meanwhile.

    Args:
        requested (int | None): --workers, or None when not given.

    Returns:
        int: The count, at least 1 (parallel.worker_count).
    """
    code_hashes()
    count, reason = worker_count(requested)
    logging.info("The dashboard's Rebalance, \"Skip if closing within\" and Sell simulations "
                 "and those of the other weightings will use %d worker process%s (%s)%s",
                 count, "" if count == 1 else "es", reason,
                 ": the main process itself" if count == 1 else "")
    return count


def _kept_work(*, wanted: bool, workers: int) -> tuple[KeptWork | None, RiskFreeRates]:
    """
    Open the folder that keeps this run's finished cells, and read the T-bill rates.

    A page takes many hours to simulate. Each cell a worker process finishes
    is kept, so when the build stops (a crash, a Ctrl-C, a restart)
    --dashboard-only goes on from there. The rates come from the same folder
    when an earlier build kept some: every result subtracts them.

    Args:
        wanted (bool): Keyword-only. False with --no-resume.
        workers (int): Keyword-only. The worker processes; with 1 the main
            process simulates every cell itself and keeps none.

    Returns:
        tuple[KeptWork | None, RiskFreeRates]: The folder, or None when
            nothing is kept, and the rates.
    """
    # The run's saved file names the folder: --dashboard-only reads the same one
    kept = (open_kept(PROJECT_ROOT, PROJECT_ROOT / BACKTEST_SWEEP_FILENAME)
            if wanted and workers > 1 else None)
    if kept is None:
        # Never raises (falls back to the saved copy, then "unavailable"), but an
        # unresponsive single-address host can cost about 4 minutes first
        return None, load_risk_free_rates()
    try:
        rates = kept.rates(load_risk_free_rates)
    except OSError:
        logging.warning("Finished work cannot be kept for this page, so it could not be "
                        "continued if it stopped", exc_info=True)
        kept.close()
        return None, load_risk_free_rates()
    logging.info("Finished cells are kept in %s until the page is written. If this build "
                 "stops, python3 -m kalshi_betting.backtest --dashboard-only goes on from "
                 "there", kept.folder)
    return kept, rates


def _log_how_to_open() -> None:
    """Close a run, or a rebuild, by saying how to view the page and trade what it shows."""
    logging.info("Open the HTML file in a browser to view the interactive charts.")
    # How a scenario on the page becomes the live defaults, or is traded: the
    # page cannot write files or start runs. Shown as the live dashboard's
    # Backtest tab (./start_dashboard.sh starts it beside the defaults
    # server), its filter bar moves the Trading tab, the defaults server's
    # trading page, whose buttons save and trade
    logging.info("To save the filter bar's scenario as the live defaults, or to trade: run "
                 "./start_dashboard.sh (it starts the defaults server and the live dashboard, "
                 "whose Backtest tab is this page), choose the scenario on the Backtest tab's "
                 "filter bar, which the Trading tab follows, then use the Trading tab's "
                 "Confirm and save or Confirm and trade button.")


def _rebuild_dashboard(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """
    Rebuild the dashboard from the inputs the last full run saved (--dashboard-only).

    Fetches nothing and makes no Kalshi request: it loads the saved file,
    takes up what an earlier build of that run finished before it stopped,
    unless --no-resume, with that build's T-bill yields (_kept_work; else
    they are read again, treasury.load_risk_free_rates) and calls
    generate_dashboard as the run did, with this command's --workers,
    then rebuilds the Data page from the saved sweep and listing unless
    --no-eda, the Pairs page from the pair database as it is unless
    --no-pair-page, and the Models page from the saved sweep's model results
    unless --no-model-page (_build_pages, as a full run ends). It never
    trains a model or reads the forecasts file: the Models page is drawn
    from the model results the saved sweep holds.
    Each --no-*-sweep flag drops its lazy family, or for
    --no-category-k-sweep per-category k's results, first (_without_families).
    When the saved results hold per-category k's four runs (and
    --no-category-k-sweep is not given), the page writes their table beside
    itself again (config.K_TABLE_FILENAME); a rebuild never removes that
    file, so with --no-category-k-sweep the page shows no table and the file
    is left as it was.

    The lazy families simulate their cells while the page is built, with the
    code as it is then, so after a change to the simulator (the modules of
    _SIMULATOR_MODULES or the config they read) the run's own figures and
    those cells would come from two versions of the code. A file whose
    simulator fingerprint differs from this code's is therefore refused
    (exit 2) unless --accept-changed-simulator is given, and then a WARNING
    names the files that changed.

    Exits 2, before logging is configured, for a run-only flag, a bad
    --workers, a missing file or a refused fingerprint; exits 1 for a
    file that cannot be read or loaded (its header before logging is
    configured, the run itself after, with an ERROR in the log).

    Args:
        parser (argparse.ArgumentParser): The CLI's parser, for its errors.
        args (argparse.Namespace): The parsed arguments.
    """
    given = [flag for dest, flag in _RUN_ONLY_FLAGS
             if getattr(args, dest) != parser.get_default(dest)]
    if given:
        parser.error(f"{', '.join(given)} cannot be used with --dashboard-only: the page is "
                     "rebuilt from the saved run, with that run's settings")
    if args.workers is not None and args.workers < 1:
        parser.error("--workers must be a positive integer")
    path = PROJECT_ROOT / BACKTEST_SWEEP_FILENAME
    if not path.exists():
        parser.exit(2, f"backtest: no saved backtest at {path}: a full run "
                       "(python3 -m kalshi_betting.backtest) saves one\n")
    try:
        header = _read_saved_header(path)
    except SavedSweepError as e:
        raise SystemExit(f"backtest: {path} cannot be used: {e}; run the backtest again "
                         "to save a new one") from None
    try:
        now_parts = dict(_loaded_simulator_fingerprint())
    except (OSError, SyntaxError) as e:
        raise SystemExit("backtest: the simulator's code could not be fingerprinted "
                         f"({api_error_summary(e)})") from None
    changed = _changed_modules(header["fingerprint_parts"], now_parts)
    python_note = ("" if header.get("python") == platform.python_version()
                   else f" (under Python {header.get('python')}; this is Python "
                        f"{platform.python_version()}, and the fingerprint reads code "
                        "through Python's own parser, so that alone can change it)")
    if changed and not args.accept_changed_simulator:
        parser.exit(2, (
            f"backtest: the run saved at {path} ({header.get('saved_at')}) was simulated by "
            f"other code: {', '.join(changed)} changed since it was saved{python_note}. "
            "A rebuild simulates the size caps, Sell and Rebalance "
            "cells while the page is built, with the code as it is now, so the run's own "
            "figures and those cells would come from two different versions of the code. "
            "Run the backtest again, or pass --accept-changed-simulator to build the page "
            "anyway.\n"))

    _configure_logging()
    # A rebuild simulates most of what a full run does, so it takes hours too
    keep_mac_awake()
    log_free_disk()
    # Also notes the code this run started with, for workers started later
    workers = _workers(args.workers)
    logging.info("Dashboard rebuild from %s: saved %s by a run that started %s (%.1f MB)",
                 path, header.get("saved_at"), header.get("start_date"),
                 path.stat().st_size / 1e6)
    if changed:
        logging.warning(
            "The simulator's code changed since this run was saved (%s)%s: the page's "
            "lazily simulated cells (size caps, Sell, Rebalance) "
            "come from this code and its other figures from the run's "
            "(--accept-changed-simulator)", ", ".join(changed), python_note)
    started = time.perf_counter()
    try:
        inputs = _load_saved_inputs(path)
    except SavedSweepError as e:
        message = f"{path} cannot be used: {e}; run the backtest again to save a new one"
        logging.error("Dashboard not rebuilt: %s", message)
        raise SystemExit(f"backtest: {message}") from None
    logging.info("Loaded the saved run in %.1f s", time.perf_counter() - started)
    sweep, dropped = _without_families(
        inputs["sweep"], cap_sweep=not args.no_cap_sweep, sell_sweep=not args.no_sell_sweep,
        rebalance_sweep=not args.no_rebalance_sweep, move_sweep=not args.no_move_sweep,
        maturity_sweep=not args.no_maturity_sweep, close_sweep=not args.no_close_sweep,
        category_k_sweep=not args.no_category_k_sweep, wait_sweep=not args.no_wait_sweep,
        weight_sweep=not args.no_weight_sweep)
    if dropped:
        logging.info("Dashboard rebuilt without: %s", "; ".join(dropped))
    # What an earlier build of this run finished before it stopped, and the
    # T-bill yields: that build's, else read again
    kept, risk_free = _kept_work(wanted=not args.no_resume, workers=workers)
    # The backtest page, then the Data page (unless --no-eda), the Pairs page
    # (unless --no-pair-page) and the Models page (unless --no-model-page), as
    # a full run ends. A rebuild rewrites the per-category k table file from
    # the saved sweep's results when they hold the four runs, and never
    # removes it
    _build_pages({**inputs, "sweep": sweep}, risk_free=risk_free,
                 workers=workers, data_page=not args.no_eda,
                 pairs_page=not args.no_pair_page, models_page=not args.no_model_page,
                 remove_stale_k_table=False, kept=kept, header=header)
    _log_how_to_open()


def _update_models(parser: argparse.ArgumentParser) -> None:
    """
    Bring the last full backtest up to date with only the models that changed (--new-models-only).

    new_models.run does the work and either finishes it or refuses and
    changes nothing. It fetches nothing, reads no account and takes every
    setting from the saved run, so every other flag is refused with it.

    Exits 2, with the reason on stderr and in the log, for another flag or a
    refusal. Otherwise it says what it did, on the screen and in the log.

    Args:
        parser (argparse.ArgumentParser): The CLI's parser, for its errors.
    """
    # As typed, so that a flag given its default value counts too. argparse lets
    # an option be shortened, this one included
    given = [word for word in sys.argv[1:] if not "--new-models-only".startswith(word)]
    if given:
        parser.error(f"{' '.join(given)} cannot be used with --new-models-only: every setting "
                     "comes from the saved run")
    # Read here, not at the top: it reads this module for the saved run
    from . import new_models
    _configure_logging()
    # Training can take a while, and sleep pauses it
    keep_mac_awake()
    log_free_disk()
    try:
        done = new_models.run()
    except new_models.Refused as refused:
        logging.error("The models' results were not brought up to date: %s", refused)
        parser.exit(2, f"backtest: {refused}\n")
    logging.info("%s", done)
    print(done)


def _build_parser() -> argparse.ArgumentParser:
    """
    Build the CLI's argument parser (main() parses with it; tests read its options).

    Returns:
        argparse.ArgumentParser: Every option of `python3 -m kalshi_betting.backtest`.
    """
    parser = argparse.ArgumentParser(
        description=(
            "Kalshi Arbitrage Backtester — replays the strategy on all settled "
            "Kalshi markets and writes an HTML dashboard."
        )
    )
    parser.add_argument(
        "--start-date", default="2024-01-01", metavar="YYYY-MM-DD",
        help="Earliest settlement date to include (default: 2024-01-01)",
    )
    # None means "read the account": its value is only known once a client exists
    parser.add_argument(
        "--balance", type=float, default=None, metavar="DOLLARS",
        help="Simulated starting balance in dollars (default: what the Kalshi "
             "account is worth when the run starts — its cash plus Kalshi's value "
             "of its open positions, read from the production account; the run "
             "stops if that cannot be read or comes to nothing)",
    )
    parser.add_argument(
        "--no-cache", action="store_true",
        help="Put the list of settled markets together again and fetch every candle again "
             "instead of reading them from the disk cache (the pair database's rebuild "
             "included). Finished days of settled markets already on disk are still used",
    )
    parser.add_argument(
        "--latest-data", action="store_true",
        help="Bring the settled markets up to the minute, for the backtest and the pair "
             "database. Without it, a second run on one UTC day uses the market list the "
             "first run put together. If the update fails, the log says so and the list on "
             "hand is used. The updated list replaces the saved one, which can stop another "
             "backtest that is still reading it. Cannot be used with --no-cache, which puts "
             "the whole list together again anyway",
    )
    parser.add_argument(
        "--max-horizon-days", type=int, default=None, metavar="DAYS",
        help="Only enter trades where the later-closing leg closes within DAYS "
             "of the simulated entry checkpoint (default: no limit)",
    )
    parser.add_argument(
        "--interval-discount", type=float, default=None, metavar="K",
        help="Override the time-series interval discount k for this backtest "
             "(above 0, at most 1; default: config.TIME_SERIES_INTERVAL_PROB_DISCOUNT). Affects "
             "this backtest only — the live sizer reads the saved live defaults' k "
             "unless main.py's own --interval-discount overrides it for one live run.",
    )
    # None is the "not given" sentinel (main() fills in config's default), so
    # --dashboard-only can refuse the flag whichever choice it names
    parser.add_argument(
        "--rank-by", choices=RANK_BY_CHOICES, default=None,
        help="What each day's candidate pairs are ranked by, best first, while the cash "
             "and the ladders last: expected, the profit a pair is expected to make on "
             "the money it puts at risk, per 30 days, or win-profit, the profit it makes "
             "if it wins, per 30 days, which leaves out how likely it is to win. Every "
             f"simulation of the run uses it (default: {RANK_BY_DEFAULT}). Affects the "
             "backtest only",
    )
    parser.add_argument(
        "--no-sweep", action="store_true",
        help="Skip the k sweep; with the band sweep on, each band is "
             "simulated at the primary k only",
    )
    # BooleanOptionalAction gives --same-event-ladders and
    # --no-same-event-ladders from one declaration; default=None is the "no
    # override" sentinel run_backtest_sweep resolves at call time, exactly as
    # --interval-discount's None resolves k. There is nothing to validate — the
    # action can only ever yield True, False or None.
    parser.add_argument(
        "--same-event-ladders", action=argparse.BooleanOptionalAction, default=None,
        help="Pair two dated cumulative rungs of ONE event as a time-series "
             "ladder for this backtest (default: config."
             "TIME_SERIES_SAME_EVENT_LADDERS, currently "
             f"{'on' if TIME_SERIES_SAME_EVENT_LADDERS else 'off'}). Affects the "
             "backtest only — the live finder binds that constant at import.",
    )
    # The same idiom for the scheduled close: None is the "no override"
    # sentinel _prepare_candidates resolves at call time
    parser.add_argument(
        "--scheduled-close", action=argparse.BooleanOptionalAction, default=None,
        help="Read each settled market's scheduled close (the close a live run "
             "saw, from a rule learned per series from the captures under "
             "backtest_cache/scheduled_closes/) for days to maturity, the "
             "ranking, and a cross-event pair's order, gap and horizon; a "
             "series with no rule keeps the realized "
             "close (default: config.BACKTEST_SCHEDULED_CLOSE, currently "
             f"{'on' if BACKTEST_SCHEDULED_CLOSE else 'off'}). Backtest only.",
    )
    # The stale-quote check: a limit in hours for this run, or off; neither
    # given reads config.BACKTEST_STALE_QUOTE_MAX_AGE_SECONDS at call time
    stale = parser.add_mutually_exclusive_group()
    stale.add_argument(
        "--stale-quote-hours", type=float, default=None, metavar="N",
        help="An entry, a sale or a Kelly trim at a checkpoint needs each of its "
             "markets to have traded, or moved its quote, within N hours before "
             "it (default: config.BACKTEST_STALE_QUOTE_MAX_AGE_SECONDS, currently "
             f"{_stale_quote_text(BACKTEST_STALE_QUOTE_MAX_AGE_SECONDS)}). Backtest only.",
    )
    stale.add_argument(
        "--no-stale-quote-check", action="store_true",
        help="Trade on a quote however long it has been unchanged, for this run. "
             "Backtest only.",
    )
    # The volume cap: a percent for this run, or off; neither given reads
    # config.BACKTEST_MAX_VOLUME_SHARE at call time
    volume = parser.add_mutually_exclusive_group()
    volume.add_argument(
        "--max-volume-share", type=float, default=None, metavar="PCT",
        help="A buy or a sale at a checkpoint may take at most PCT percent (above 0, "
             "at most 100) of the contracts that traded in each of its markets over the "
             "next day (default: config.BACKTEST_MAX_VOLUME_SHARE, currently "
             # argparse formats help with %, so the percent sign is doubled
             f"{_volume_cap_text(BACKTEST_MAX_VOLUME_SHARE).replace('%', '%%')}). It reads "
             "hours a live run "
             "cannot see and only ever makes a trade smaller. Backtest only.",
    )
    volume.add_argument(
        "--no-volume-cap", action="store_true",
        help="Hold a trade only to the modeled book, for this run. Backtest only.",
    )
    # "Skip if closing within": days for this run, or off; neither given reads
    # config.BUY_MIN_DAYS_TO_CLOSE_DEFAULT at call time. The words name
    # config.BUY_MIN_DAYS_TO_CLOSE_CHOICES, the only days main() accepts
    skip_off, *skip_days = BUY_MIN_DAYS_TO_CLOSE_CHOICES
    skip_closing = parser.add_mutually_exclusive_group()
    skip_closing.add_argument(
        "--buy-min-days-to-close", type=int, default=None, metavar="N",
        help="Skip if closing within N days: buy a pair, or add to a held one, only at "
             "a Monday checkpoint at least N days (24-hour spans) before each of its "
             f"markets closes: {skip_off} = off, or "
             f"{', '.join(str(d) for d in skip_days[:-1])} or {skip_days[-1]}. A market's "
             "close is its scheduled close where one is known, else the start of the last "
             "day its wording names, never the close Kalshi recorded (default: "
             "config.BUY_MIN_DAYS_TO_CLOSE_DEFAULT, currently "
             f"{_skip_closing_text(BUY_MIN_DAYS_TO_CLOSE_DEFAULT)}). Backtest only: a live "
             "run reads the saved live defaults, or main.py's own --buy-min-days-to-close.",
    )
    skip_closing.add_argument(
        "--no-buy-min-days-to-close", action="store_true",
        help="Buy however soon a market closes, for this run. Backtest only.",
    )
    # Each side is independently optional; the omitted one resolves from
    # config's own default band (see the validation block below), not from a
    # literal (0.0, 1.0) here — which is why the help names the constant
    # rather than a number.
    parser.add_argument(
        "--spread-min", type=float, default=None, metavar="X",
        help="Time-series spread-band FLOOR (0-1) for the primary scenario; "
             "default: config.BACKTEST_DEFAULT_SPREAD_BAND's floor (the "
             "deadline-gap tier alone while that floor is 0). Given alone, "
             "the ceiling comes from that default. Backtest only — live "
             "trading reads the saved live defaults' band, or main.py's own "
             "--spread-min / --spread-max for one live run.",
    )
    parser.add_argument(
        "--spread-max", type=float, default=None, metavar="Y",
        help="Time-series spread-band CEILING (0-1) for the primary "
             "scenario; default: config.BACKTEST_DEFAULT_SPREAD_BAND's "
             "ceiling (no ceiling while it is 1). Given alone, the floor "
             "comes from that default. Backtest only — live trading reads "
             "the saved live defaults' band, or main.py's own --spread-min / "
             "--spread-max for one live run.",
    )
    parser.add_argument(
        "--no-band-sweep", action="store_true",
        help="Skip the spread-band grid (and its tier-floors-off runs); the "
             "dashboard's scenario explorer is not computed, and its filter "
             "bar offers the primary band only, with the Tier floors select "
             "disabled",
    )
    parser.add_argument(
        "--no-cap-sweep", action="store_true",
        help="Skip the per-trade size-cap sweep: the dashboard offers the "
             "run's own cap (config.BUDGET_FRACTION) only — a far smaller, "
             "faster page. Backtest only — live sizing reads its cap from "
             "the saved live defaults, or main.py's own --size-cap for one "
             "live run",
    )
    parser.add_argument(
        "--no-sell-sweep", action="store_true",
        help="Skip the dashboard's Sell and Min. days to maturity selects (sell a "
             "whole position once it has held a chosen share of the profit it could "
             "make for config.TAKE_PROFIT_HOLD_DAYS days in a row, while at least a "
             "chosen number of days remain before its last market stops trading): "
             "their simulations run only while the dashboard is built, so skipping "
             "them makes that step much faster and leaves both selects disabled. "
             "Backtest only — a live run sells only at its saved sell_at level, "
             "which the dashboard's Trading tab can set to a level "
             "shown here",
    )
    parser.add_argument(
        "--no-rebalance-sweep", action="store_true",
        help="Skip the dashboard's Rebalance select and its Min. price movement select "
             "(every day, top a held pair up to its Kelly share of the "
             "portfolio when it has room and sell it down to it when it has grown past "
             "it): their simulations run only while the dashboard is built, so skipping "
             "them makes that step faster and leaves both selects disabled. It skips the "
             "family's \"Rebalance until\" choices and its other waits after a trade too. "
             "Backtest "
             "only — a live run adds to and trims held pairs by its own saved settings, "
             "which the dashboard's Trading tab can set to the choice shown "
             "here",
    )
    parser.add_argument(
        "--no-move-sweep", action="store_true",
        help="Skip the dashboard's Min. price movement select (with Rebalance yes, add "
             "to or trim a held pair only once its total price has moved a chosen "
             "number of cents, up or down, since the last trade on it); Rebalance "
             "itself is still built. Its simulations run only while the dashboard is "
             "built. Backtest only — a live run's rebalancing (add-ons and trims) "
             "waits for a price move by its own saved min_price_move (main.py "
             "--min-price-move for one run)",
    )
    parser.add_argument(
        "--no-maturity-sweep", action="store_true",
        help="Skip the Rebalance family's \"Rebalance until\" choices (with Rebalance "
             "yes, add to or trim a held position only while its later market closes "
             "at least a chosen number of days away, config.REBALANCE_MATURITY_DAYS); "
             "Rebalance itself is still built. Their simulations would run only while the "
             "dashboard is built; skipping them leaves the page's \"Rebalance until\" select "
             "shut. "
             "Backtest only — a live run holds its rebalancing back near maturity by "
             "its own saved rebalance_min_days_to_maturity (main.py "
             "--rebalance-min-days-to-maturity for one run)",
    )
    parser.add_argument(
        "--no-wait-sweep", action="store_true",
        help="Skip the Rebalance family's other waits after a trade (with Rebalance yes, "
             "add to or trim a held pair only once a chosen number of days, "
             "config.REBALANCE_WAIT_DAYS_CHOICES, have passed since its last trade); "
             "Rebalance itself is still built, at the run's own wait "
             "(config.REBALANCE_MIN_DAYS_SINCE_TRADE). Their simulations would run only "
             "while the dashboard is built; skipping them leaves the page's \"Wait after a "
             "trade\" select at the run's own wait. Backtest only — a live run waits by its "
             "own saved rebalance_wait_days (main.py --rebalance-wait-days for one run)",
    )
    parser.add_argument(
        "--no-close-sweep", action="store_true",
        help="Skip the other \"Skip if closing within\" choices (every one of "
             "config.BUY_MIN_DAYS_TO_CLOSE_CHOICES but this run's own): which pairs each "
             "would buy is found during the run, in a few more entry passes, and each "
             "scenario at it is simulated only when a report reads it. The backtest "
             "page's \"Skip if closing within\" select shows them; skipping them leaves "
             "that select on this run's own choice alone. Backtest only — a live run "
             "applies its own saved buy_min_days_to_close "
             "(main.py --buy-min-days-to-close for one run)",
    )
    parser.add_argument(
        "--no-weight-sweep", action="store_true",
        help="Skip the other weightings: the same pairs sized by equal risk and by maximum "
             "Sharpe instead of Kelly. Each scenario at one is simulated while the dashboard "
             "is built, so skipping them shortens the page build, not the backtest before it. "
             "The backtest page's Weighting select shows them; skipping them leaves that "
             "select on Kelly alone. Backtest only — a live run always sizes by Kelly",
    )
    parser.add_argument(
        "--no-category-k-sweep", action="store_true",
        help="Skip the per-category k option's table and its four runs (per-category k "
             "sizes, adds to and trims each time-series pair at the k measured on its own "
             "Kalshi category's candidates in the band of its mid spread). By default the "
             "run builds that table from its own candidates and, once "
             f"{CATEGORY_K_MIN_TABLE_CANDIDATES} of them (config."
             "CATEGORY_K_MIN_TABLE_CANDIDATES) have settled before its last Monday, "
             "simulates Rebalance no and Rebalance yes until maturity and until each other "
             "choice of config.REBALANCE_MATURITY_DAYS with it, during the run, and scores "
             "its forecast against the run's single k. The backtest page's Per-category k "
             "Table section shows that table and those scores, and once the four runs "
             f"exist the table is written beside the page ({K_TABLE_FILENAME}, "
             "config.K_TABLE_FILENAME), which the defaults server's Trading tab offers on "
             "its Per-category k menu. Skipping it leaves that section out; a full run "
             "then removes an earlier run's table file, and with --dashboard-only that "
             "file is left as it was. Backtest only — a live run sizes from the "
             "per-category table saved with its live defaults, if they hold one (main.py "
             "--category-k for one run)",
    )
    workers = parser.add_mutually_exclusive_group()
    workers.add_argument(
        "--workers", type=int, default=None, metavar="N",
        help="Worker processes the dashboard simulates its Rebalance, \"Skip if closing "
             "within\" and Sell menus and the other weightings in (default: what this "
             f"machine's cores and memory allow, at most {WORKER_MAX} — config.WORKER_MAX; the "
             "log says what limited it); 1 runs them in the main process. Each worker holds "
             "one spread band's trades, so memory grows with the count",
    )
    workers.add_argument("--sell-workers", dest="workers", type=int, default=None,
                         metavar="N", help="The old name of --workers; give one or the other")
    parser.add_argument(
        "--no-resume", action="store_true",
        help="Simulate every cell of the dashboard's menus again, and keep none of them for "
             "later. By default each finished cell is kept until the page is written, so when "
             "a build stops, --dashboard-only goes on from there. Not used with --workers 1",
    )
    parser.add_argument(
        "--no-eda", action="store_true",
        help="Skip the Data page (eda_dashboard.html, the live dashboard's Data tab). By "
             "default it is rebuilt after the backtest page, also with --dashboard-only: the "
             "first build (or one after many new day files) reads each cached day file once "
             "and can take several minutes (about 10 on a full cache); later builds take "
             "seconds. A failure there is one WARNING and changes neither the exit code nor "
             "the backtest page",
    )
    parser.add_argument(
        "--no-pair-page", action="store_true",
        help=f"Skip the Pairs page ({PAIR_DATA_PAGE_FILENAME}, the live dashboard's Pairs "
             f"tab), a report on what the pair database ({PAIR_DATA_FILENAME}) holds. By "
             "default it is built after the backtest page and the Data page (and before the "
             "Models page), also with --dashboard-only (from the database as it is then) and "
             "with --pair-data-only (right after the rebuild); it takes a few seconds to a "
             "minute. A failure there is one WARNING and changes neither the exit code nor "
             "the other pages",
    )
    parser.add_argument(
        "--no-model-page", action="store_true",
        help=f"Skip the Models page ({config.MODEL_PAGE_FILENAME}, the live dashboard's "
             "Models tab), which shows how well each model forecast and what "
             "trading on each forecast would have paid in the backtest's replays. By default "
             "it is built last, after the backtest, Data and Pairs pages, from the run's "
             "model results; with --dashboard-only, it is built from the saved run's results. "
             "It usually takes a few seconds. --pair-data-only, which runs no backtest, "
             "builds no Models page. A failure there is one WARNING and changes neither the "
             "exit code nor the other pages",
    )
    # The pair database's rebuild: skipped, or the run's only job (not both)
    pair_data = parser.add_mutually_exclusive_group()
    pair_data.add_argument(
        "--no-pair-data", action="store_true",
        help=f"Skip rebuilding the pair database ({PAIR_DATA_FILENAME} in the repo root, "
             "config.PAIR_DATA_FILE: every potential time-series pair settled since "
             f"{PAIR_DATA_START_DATE}, config.PAIR_DATA_START_DATE, and every deadline "
             "contract on its own, hour by hour), which "
             "every full run otherwise does after reading Kalshi's series listing and "
             "before the sweep. The rebuild reads those settled markets (from the cache "
             "when it holds them), downloads the hourly and one-minute prices "
             "and the trades not saved yet, and writes the file; the first one can take "
             "4 to 8 hours (an estimate). A failed rebuild is one WARNING, leaves the old "
             "file as it was, and the backtest goes on",
    )
    pair_data.add_argument(
        "--pair-data-only", action="store_true",
        help="Rebuild the pair database, then the Pairs page, and stop: no account read, "
             "no backtest, no saved inputs and no backtest or Data page. Exits 0 when the "
             "database was written and 1 when it was not (kalshi_backtest.log says why). "
             f"It always covers every market settled since {PAIR_DATA_START_DATE}; "
             "--no-cache, --latest-data and --no-pair-page are the only other flags it uses "
             "(the others, "
             "--no-model-page and --no-eda among them, are still checked for a valid value, "
             "then ignored)",
    )
    parser.add_argument(
        "--no-models", action="store_true",
        help="Skip training the models (a logit, a random forest, XGBoost and a small "
             "neural network of pairs, and the same four of single contracts, model_lab.py) "
             "on the pair database, and the Models page's "
             "replays of them. By default every full run trains them after the pair "
             "database's rebuild and before the backtest, in a separate process, into the "
             f"models folder ({config.MODELS_DIRNAME}/ in the repo root), with progress in "
             f"{config.MODEL_LAB_LOG_FILENAME}: on an empty models folder this takes about "
             "an hour or two (an estimate from a training on a smaller database), and a later run "
             "trains again only the month "
             "models whose data or settings changed and the final models whenever the "
             "database's last day of data moved, its format changed or the saved forecasts do "
             "not match their checksum (a few minutes when nothing changed). A "
             "failed training is one WARNING, and the backtest goes on: the Models page lists "
             "the reason each kind was not trained, and with --no-models it says there are "
             "no results (so a run given --no-models without --no-model-page replaces an "
             "earlier Models page with that note). Backtest only: live runs trade with a model "
             "only once it is picked on the dashboard's Trading tab and saved",
    )
    parser.add_argument(
        "--dashboard-only", action="store_true",
        help="Rebuild the dashboard from the inputs the last full run saved "
             f"({BACKTEST_SWEEP_FILENAME} in the repo root) instead of running the "
             "backtest: no fetch and no Kalshi request. A build of that run that stopped "
             "is taken up where it was (--no-resume starts again). --workers, --no-eda, "
             "--no-pair-page and --no-model-page apply, "
             "and each --no-*-sweep flag but --no-band-sweep drops its family from the "
             "saved run for a quicker page; the flags that shape a run are refused",
    )
    parser.add_argument(
        "--new-models-only", action="store_true",
        help="After a change to the forecasting models: train only the models that "
             "changed, work out their results on the last full backtest's own pairs, and "
             "add them to its pages. Everything else is kept, and checked to come out the "
             "same. No fetch and no Kalshi request. It says why and changes nothing when a "
             "full run is needed. Every other flag is refused with it",
    )
    parser.add_argument(
        "--accept-changed-simulator", action="store_true",
        help="With --dashboard-only: build the page even though the simulator's code "
             "(backtester, strategy, scanner, depth_model, historical, or the config they "
             "read) changed since the run was saved. The size caps, Sell and Rebalance "
             "cells are simulated while the page is built, so they then come from this "
             "code and the run's other figures from the old code",
    )
    return parser


@contextlib.contextmanager
def _only_backtest_command(parser: argparse.ArgumentParser) -> Iterator[None]:
    """
    Hold the lock every backtest command in this checkout takes, or stop if another holds it.

    A full run, --pair-data-only, --dashboard-only and --new-models-only all
    write the same results, so one that ended in the middle of another could
    be undone by it. The lock goes with the process, so a stopped command
    never leaves it behind.

    Args:
        parser (argparse.ArgumentParser): The CLI's parser, which exits 2
            with a message naming the other command when there is one.

    Yields:
        None: While the lock is held.
    """
    command = " ".join(["python3 -m kalshi_betting.backtest", *sys.argv[1:]])
    try:
        # An flock on config.BACKTEST_LOCK_FILE, which names the command to the next one
        lock = run_lock.acquire_backtest(command)
    except OSError as e:
        raise SystemExit(f"backtest: the lock file {config.BACKTEST_LOCK_FILE} cannot be used "
                         f"({api_error_summary(e)})") from None
    if lock is None:
        parser.exit(2, "backtest: another backtest command is running here "
                       f"({run_lock.backtest_holder().describe()}). Wait for it to finish, "
                       "then run this one again.\n")
    try:
        yield
    finally:
        os.close(lock)


def main() -> None:
    """
    Read the command line and run it, as the only backtest command in this checkout.

    Exits 2 when another one is running (_only_backtest_command).
    """
    parser = _build_parser()
    args = parser.parse_args()
    with _only_backtest_command(parser):
        _run_command(parser, args)


def _run_command(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """
    Run the backtest command the flags ask for.

    Reads the command-line arguments (--start-date, --balance, --no-cache,
    --max-horizon-days, --interval-discount, --no-sweep,
    --same-event-ladders / --no-same-event-ladders, --scheduled-close /
    --no-scheduled-close, --stale-quote-hours / --no-stale-quote-check,
    --max-volume-share / --no-volume-cap, --buy-min-days-to-close /
    --no-buy-min-days-to-close, --rank-by, --spread-min,
    --spread-max, --no-band-sweep, --no-cap-sweep, --no-sell-sweep,
    --no-rebalance-sweep, --no-move-sweep, --no-maturity-sweep, --no-wait-sweep,
    --no-close-sweep, --no-weight-sweep, --no-category-k-sweep,
    --workers (or --sell-workers), --no-eda,
    --no-pair-page, --no-model-page, --no-pair-data, --pair-data-only, --no-models,
    --dashboard-only, --new-models-only, --accept-changed-simulator); with
    --new-models-only it hands over to _update_models, and with
    --dashboard-only it
    hands over to _rebuild_dashboard, which rebuilds the page from the saved
    inputs and runs nothing below. Every other flag's value is checked next
    (a bad one is exit 2). With --pair-data-only it then configures logging
    and hands over to _pair_data_only, which builds the two clients, reads
    the /series listing and the fee multipliers, rebuilds the pair database,
    builds the Pairs page from it (unless --no-pair-page) and stops (exit 0
    when the database was written, 1 when not); nothing below runs, so it
    never trains a model and builds no Models page.
    Otherwise it configures
    logging, constructs historical and live
    Kalshi API clients, works out the starting balance (--balance, or else the
    account's value now, read through _account_starting_balance; a read that
    fails, or comes to nothing, stops the run with exit 1 before the
    fetch), reads the /series listing and the fee multipliers, rebuilds the
    pair database (_refresh_pair_data; skipped with --no-pair-data, and a
    failure there is one WARNING that changes nothing else in the run),
    trains the models on the database on disk in a separate process
    (_train_models; skipped with --no-models; a failure there is one
    WARNING, the sweep is handed its reason and the exit code stays the
    same), runs the full backtest simulation via run_backtest_sweep()
    with that training run as model_run (None with --no-models), saves
    what the dashboard is handed (_save_dashboard_inputs, for a later
    --dashboard-only), and generates
    an interactive HTML dashboard via generate_dashboard() (with the files
    it writes beside the page, an earlier run's per-category k table file
    removed when this run holds no four runs whose table replaces it), then
    the Data page (eda.build_eda_page) unless --no-eda, then the Pairs page
    (pair_page.build_pair_page) unless --no-pair-page, then the Models page
    (model_page.build_model_page, from the sweep's model results) unless
    --no-model-page, last. Logs a summary
    table of key metrics to
    kalshi_backtest.log on completion (this module installs only a
    RotatingFileHandler, no console handler, so nothing reaches stdout).

    The summary block reports the PRIMARY point of the sweep — the run at the
    effective interval discount, the primary spread band and the run's own
    per-trade size cap. The other swept discounts and bands exist for the
    dashboard (its page-wide filter bar, whose k select the Interval Discount
    section follows, its scenario explorer and k-hat breakdown) and the
    calibration report; the tier-floors-off family is read
    by the dashboard's filter bar, k-hat breakdown and scenario explorer
    (their Tier floors choice), carried to generate_dashboard on the sweep;
    and the lazily simulated size caps (result.cap_sweep, and the
    tier-floors-off family's at every cap, result.tier_off_cap_sweep) only
    by the dashboard, which reads every cell as the page is built (its filter
    bar, Interval Discount section and scenario explorer); the lazily
    simulated sell family (result.sell_sweep) and Rebalance family
    (result.rebalance_sweep, with its minimum price movements, its
    "Rebalance until" choices and its other waits after a trade) are read
    the same way, and so are the lazily
    simulated other "Skip if closing within" choices (result.close_sweep).
    The other weightings (result.weight_sweep) are read the same way, for
    its Weighting select.
    Per-category k's results (result.category_k, its table, four runs and
    forecast scores, simulated during the run from the /series listing read
    here once) are saved with the rest; the dashboard's Per-category k Table
    section shows the table, its counts, its forecast scores and the runs'
    cap and wait, its filter bar's Per-category k menu shows the four runs'
    results at "Yes" from trade lists packed beside the page's other chunks,
    and, when the four runs exist, the table is written beside the page
    (config.K_TABLE_FILENAME).

    Args:
        parser (argparse.ArgumentParser): The CLI's parser, for its errors.
        args (argparse.Namespace): The parsed arguments.
    """
    if args.new_models_only:
        # Bring only the models up to date and stop: nothing below runs
        _update_models(parser)
        return
    if args.dashboard_only:
        # Rebuild the page from the saved run and stop: nothing below runs
        _rebuild_dashboard(parser, args)
        return
    if args.accept_changed_simulator:
        parser.error("--accept-changed-simulator applies only with --dashboard-only")
    if args.latest_data and args.no_cache:
        parser.error("--latest-data cannot be used with --no-cache, which puts the whole "
                     "list of settled markets together again anyway")
    # Every return is measured against the starting balance, so it must be a
    # real amount above 0 (float() also reads "nan" and "inf")
    if args.balance is not None and not (math.isfinite(args.balance) and args.balance > 0):
        parser.error("--balance must be a positive number of dollars")
    if args.max_horizon_days is not None and args.max_horizon_days < 1:
        parser.error("--max-horizon-days must be a positive integer")
    if args.workers is not None and args.workers < 1:
        parser.error("--workers must be a positive integer")
    # Above 0, as the live sizer the backtest sizes through requires (k = 0
    # would price every time-series pair as riskless)
    if args.interval_discount is not None and not (0.0 < args.interval_discount <= 1.0):
        parser.error("--interval-discount must be above 0 and at most 1")
    if args.spread_min is not None and not (0.0 <= args.spread_min <= 1.0):
        parser.error("--spread-min must be between 0 and 1")
    if args.spread_max is not None and not (0.0 <= args.spread_max <= 1.0):
        parser.error("--spread-max must be between 0 and 1")
    if args.stale_quote_hours is not None and not (
            math.isfinite(args.stale_quote_hours) and args.stale_quote_hours > 0):
        parser.error("--stale-quote-hours must be a positive number of hours")
    if args.max_volume_share is not None and not (
            math.isfinite(args.max_volume_share) and 0 < args.max_volume_share <= 100):
        parser.error("--max-volume-share must be a percent above 0 and at most 100")
    if (args.buy_min_days_to_close is not None
            and args.buy_min_days_to_close not in BUY_MIN_DAYS_TO_CLOSE_CHOICES):
        skip_off, *skip_days = BUY_MIN_DAYS_TO_CLOSE_CHOICES
        parser.error(f"--buy-min-days-to-close must be "
                     f"{', '.join(str(d) for d in skip_days[:-1])} or {skip_days[-1]} days, "
                     f"or {skip_off} for off")

    # Resolved here, BEFORE logging is configured (TS-20 — see the comment
    # below). The configured default is read and validated on EVERY run,
    # flags or not, through config's own function at call time (never a
    # by-value copy of BACKTEST_DEFAULT_SPREAD_BAND): an invalid default then
    # raises here, before any log file exists, rather than after basicConfig
    # in the echo below; and it supplies the side a lone flag omits. Both
    # flags omitted still hands run_backtest_sweep None, the "no override"
    # sentinel it resolves to the configured default itself and logs with
    # that source; either flag given hands it a (floor, ceiling) validated
    # here against the same rule config.time_series_spread_band enforces
    # (0 <= floor < ceiling <= 1, NaN refused by every comparison), so that
    # function's own ValueError can never fire out of a multi-hour run. The
    # bounds print with repr, which is exact, so a rejection can never read
    # "floor 0.3 must be strictly less than the ceiling 0.3".
    default_floor, default_ceiling = time_series_spread_band(None)
    if args.spread_min is None and args.spread_max is None:
        spread_band = None
    else:
        resolved_floor = default_floor if args.spread_min is None else args.spread_min
        resolved_ceiling = default_ceiling if args.spread_max is None else args.spread_max
        if not (resolved_floor < resolved_ceiling):
            floor_source = "" if args.spread_min is not None else " (config default)"
            ceiling_source = "" if args.spread_max is not None else " (config default)"
            parser.error(
                f"--spread-min/--spread-max: the band floor {resolved_floor!r}"
                f"{floor_source} must be strictly less than the ceiling "
                f"{resolved_ceiling!r}{ceiling_source}"
            )
        spread_band = (resolved_floor, resolved_ceiling)

    # Validated BEFORE logging is configured, alongside the other argument
    # checks above, so a rejected argument leaves no trace: parser.error
    # exits, and doing this after basicConfig created kalshi_backtest.log for
    # a run that never happened — or, worse, ROTATED it, evicting real
    # history to record nothing (TS-20). delay=True on the handler below is
    # the belt to this brace, matching main.py and scheduler.py.
    try:
        start_date = date.fromisoformat(args.start_date)
    except ValueError:
        parser.error(f"Invalid --start-date: {args.start_date!r}. Use YYYY-MM-DD format.")

    _configure_logging()
    # Before anything is fetched: a run can take days, and sleep pauses it
    keep_mac_awake()
    log_free_disk()
    # Also notes the code this run started with, for workers started later
    workers = _workers(args.workers)
    if args.pair_data_only:
        # Rebuild the pair database and stop: nothing below runs (exit 1,
        # with a message, when it was not rebuilt)
        _pair_data_only(use_cache=not args.no_cache, pairs_page=not args.no_pair_page,
                        latest_data=args.latest_data)
        return
    # The simulator's code as this run imported it, for the saved sweep's
    # stamp; a failure saves no sweep file, never stops the run
    try:
        simulator_parts: dict[str, str] | None = dict(_loaded_simulator_fingerprint())
    except (OSError, SyntaxError) as e:
        simulator_parts = None
        logging.warning("The simulator's code could not be fingerprinted (%s): this run "
                        "saves no inputs for --dashboard-only", api_error_summary(e))

    use_cache = not args.no_cache
    cache_echo = ("off" if not use_cache else
                  "on, brought up to the minute (--latest-data)" if args.latest_data else "on")

    # Resolve --interval-discount's "no override" sentinel the same way
    # run_backtest_sweep does, purely so the echo lands BEFORE a multi-hour
    # fetch. result.primary.k below is the authoritative resolved copy and is
    # what the dashboard is handed.
    effective_k = (TIME_SERIES_INTERVAL_PROB_DISCOUNT if args.interval_discount is None
                   else args.interval_discount)
    # Same pre-fetch echo, same reason, for DR-73's switch: run_backtest_sweep
    # logs the authoritative resolved value with its source, but this line
    # lands BEFORE a multi-hour fetch so an operator can abort a run configured
    # the wrong way round.
    effective_ladders = (TIME_SERIES_SAME_EVENT_LADDERS if args.same_event_ladders is None
                         else args.same_event_ladders)
    # Named against the config when the run departs from it, so the line read
    # before a multi-hour fetch says the run will not replay the live rule.
    ladders_echo = "on" if effective_ladders else "off"
    if bool(effective_ladders) != bool(TIME_SERIES_SAME_EVENT_LADDERS):
        ladders_echo += f" (config: {'on' if TIME_SERIES_SAME_EVENT_LADDERS else 'off'})"
    # ... and for the scheduled close, named against the config when the run
    # departs from it
    effective_scheduled = (BACKTEST_SCHEDULED_CLOSE if args.scheduled_close is None
                           else args.scheduled_close)
    scheduled_echo = "on" if effective_scheduled else "off"
    if bool(effective_scheduled) != bool(BACKTEST_SCHEDULED_CLOSE):
        scheduled_echo += f" (config: {'on' if BACKTEST_SCHEDULED_CLOSE else 'off'})"
    # ... and for the stale-quote check: the limit this run hands the sweep
    # (None: the config's; False: off), echoed against the config's
    stale_quote_max_age = (False if args.no_stale_quote_check
                           else None if args.stale_quote_hours is None
                           else args.stale_quote_hours * 3600.0)
    effective_stale = (BACKTEST_STALE_QUOTE_MAX_AGE_SECONDS if stale_quote_max_age is None
                       else None if stale_quote_max_age is False else stale_quote_max_age)
    stale_echo = _stale_quote_text(effective_stale)
    if stale_echo != _stale_quote_text(BACKTEST_STALE_QUOTE_MAX_AGE_SECONDS):
        stale_echo += f" (config: {_stale_quote_text(BACKTEST_STALE_QUOTE_MAX_AGE_SECONDS)})"
    # ... and for the volume cap (a share for the sweep; None: config; False: off)
    max_volume_share = (False if args.no_volume_cap
                        else None if args.max_volume_share is None
                        else args.max_volume_share / 100.0)
    effective_volume = (BACKTEST_MAX_VOLUME_SHARE if max_volume_share is None
                        else None if max_volume_share is False else max_volume_share)
    volume_echo = _volume_cap_text(effective_volume)
    if volume_echo != _volume_cap_text(BACKTEST_MAX_VOLUME_SHARE):
        volume_echo += f" (config: {_volume_cap_text(BACKTEST_MAX_VOLUME_SHARE)})"
    # ... and for "Skip if closing within" (days for the sweep; None: config's
    # default; False: off)
    buy_min_days_to_close = (False if args.no_buy_min_days_to_close
                             else args.buy_min_days_to_close)
    effective_skip = (BUY_MIN_DAYS_TO_CLOSE_DEFAULT if buy_min_days_to_close is None
                      else None if buy_min_days_to_close is False else buy_min_days_to_close)
    skip_echo = _skip_closing_text(effective_skip)
    if skip_echo != _skip_closing_text(BUY_MIN_DAYS_TO_CLOSE_DEFAULT):
        skip_echo += f" (config: {_skip_closing_text(BUY_MIN_DAYS_TO_CLOSE_DEFAULT)})"
    # Same pre-fetch echo, same reason, for the spread band: the VALUE is
    # resolved through the same config function run_backtest_sweep calls
    # (never a by-value copy of BACKTEST_DEFAULT_SPREAD_BAND), so it cannot
    # resolve a different band. Both the configured default and any flag
    # were validated above, so this call only reads them back and cannot
    # raise here. It is RENDERED with %g, like k's %.3f beside it, so two
    # bands differing below %g's six significant digits print alike;
    # run_backtest_sweep's own "Time-series spread band" line, also logged
    # before any fetch, renders the resolved band exactly.
    echo_floor, echo_ceiling = time_series_spread_band(spread_band)
    band_sweep = not args.no_band_sweep
    # ON by default, like the band sweep: it simulates nothing during the run
    # (each cell is simulated lazily, only when a report reads it), so the
    # opt-out saves nothing in the run itself — only the time and size of
    # whatever report reads the cells, and the entries kept alive for it
    cap_sweep = not args.no_cap_sweep
    # ON by default too, and lazy the same way: the dashboard simulates it,
    # so the opt-out saves only the dashboard step
    sell_sweep = not args.no_sell_sweep
    # ... and so is the Rebalance select's family
    rebalance_sweep = not args.no_rebalance_sweep
    # ... and, as part of that family, the minimum price movements its
    # add-ons and trims can be made to wait for (the Min. price movement
    # select): on with it unless opted out, and off whenever the family is
    move_sweep = rebalance_sweep and not args.no_move_sweep
    # ... and its "Rebalance until" choices, the same way
    maturity_sweep = rebalance_sweep and not args.no_maturity_sweep
    # ... and its other waits after a trade, the same way
    wait_sweep = rebalance_sweep and not args.no_wait_sweep
    # ... and the other "Skip if closing within" choices: a few more entry
    # passes during the run, and nothing simulated until a report reads them
    close_sweep = not args.no_close_sweep
    # ... and the other weightings: the run's own pairs again, so they cost the
    # run nothing, and nothing is simulated until a report reads them
    weight_sweep = not args.no_weight_sweep
    # ... and the per-category k option: its table, built from this run's
    # candidates, and, once enough have settled, its four runs, simulated
    # during the run (not lazily), so the opt-out saves run time
    category_k_sweep = not args.no_category_k_sweep
    # The saved live defaults' rule and filter, for the echo only: a read of its
    # own, separate from run_backtest_sweep's (which logs the INFO or WARNING).
    # Fails soft, unlike the checks above (one echo clause must not abort a run)
    try:
        _live = live_defaults()
        live_rule_echo = describe_time_series_rule(_live.tier_floors, _live.spread_band)
        # The category/tag filter only when one is set, in the live run's words
        if _live.exclude_categories is not None or _live.exclude_tags is not None:
            live_rule_echo += f"; category/tag filter ({describe_trade_filter(_live)})"
        # Which saved file, when and from what
        live_rule_echo += f" ({_live.origin})"
    except LiveDefaultsMissing:
        live_rule_echo = "none saved (live runs refuse to start)"
    except LiveDefaultsError as e:
        live_rule_echo = f"not recorded — the saved live defaults are refused ({e})"

    # Always uses prod API — historical data only exists there.
    hist_client = build_historical_client()  # authenticated prod KalshiClient for /historical raw GETs
    live_client = build_prod_live_client()  # returns KalshiClient pointed at prod for recently-settled market fetching

    # The starting balance, before the fetch so the echo below can name it:
    # --balance when given, otherwise what the account is worth now
    if args.balance is not None:
        start = StartingBalance(args.balance, "set by --balance")
    else:
        try:
            # One read-only GET of the production account's balance
            start = _account_starting_balance(live_client)
        except StartingBalanceError as e:
            # Stop rather than guess an amount: the run's trade sizes and
            # returns follow from it. The log has no console handler, so the
            # reason is printed to stderr too (SystemExit with a message, exit 1)
            message = f"{e}; pass --balance DOLLARS to choose a starting balance"
            logging.error("Backtest not run: %s", message)
            raise SystemExit(f"backtest: {message}") from None
    logging.info("Starting balance: $%s (%s)", f"{start.dollars:,.2f}", start.source)
    if start.dollars < MIN_BALANCE_CENTS / 100:
        # A live run does not trade below this value; the backtest has no such stop
        logging.warning(
            "Starting balance $%s is below the $%s minimum (config.MIN_BALANCE_CENTS) "
            "below which a live run does not trade; the backtest trades from it anyway",
            f"{start.dollars:,.2f}", f"{MIN_BALANCE_CENTS / 100:,.2f}",
        )

    # Fit the depth table from the saved order-book snapshots before the fetch,
    # so the echo below can say how trades will fill; never raises (with no
    # usable snapshot it returns None and logs why)
    depth_model = load_depth_model()

    logging.info(
        "Backtest config: start=%s | balance=$%.2f | cache=%s | scheduled close=%s "
        "| k=%.3f | stale quotes=%s | volume cap=%s | ladders=%s | spread band=%g-%g "
        "| skip if closing within=%s | band sweep=%s | cap sweep=%s "
        "| sell sweep=%s | rebalance sweep=%s | live rule=%s | rank by=%s | fills=%s",
        start_date, start.dollars, cache_echo, scheduled_echo,
        effective_k, stale_echo, volume_echo, ladders_echo, echo_floor, echo_ceiling,
        skip_echo, "on" if band_sweep else "off", "on" if cap_sweep else "off",
        "on" if sell_sweep else "off",
        # A default run reads "on"; the family without its minimum price
        # movements, its "Rebalance until" choices or its other waits says so
        _rebalance_echo(rebalance_sweep, move_sweep, maturity_sweep, wait_sweep),
        live_rule_echo, args.rank_by or RANK_BY_DEFAULT, _fills_echo(depth_model),
    )
    # Warn on a ceiling that empties a tier. config.time_series_spread_band's
    # docstring asks a caller taking an operator-typed ceiling to warn when it
    # sits at or below a deadline-gap tier, so an emptied tier is not read as
    # a strategy result. TS-20 does not apply — this is an advisory, not a
    # rejected argument — so the WARNING is deliberately AFTER logging is
    # configured, unlike the parser.error() checks above. The floor is
    # irrelevant: the effective floor is max(tier, floor) and the floor sits
    # below the ceiling. Each tier is judged on a spread sitting exactly on
    # it, the smallest real spread that tier's floor keeps. Two outcomes are
    # warned:
    #   - EMPTIED: config.time_series_spread_too_wide refuses even that
    #     spread. That function is the one place the ceiling's PRICE_EPSILON
    #     lives, and _find_entry refuses on the same predicate, so this
    #     cannot drift from what the backtest does.
    #   - ON THE TIER: the ceiling is within PRICE_EPSILON of the tier. The
    #     tier then keeps only spreads sitting exactly on it, since no price
    #     grid is fine enough to put a real spread within 2 x PRICE_EPSILON
    #     above it.
    # Only the PRIMARY scenario is affected: every band of the sweep grid
    # sits above both tiers (config.SPREAD_BAND_SWEEP_CEILINGS), so the
    # message says so when that grid runs. Tier labels come from the config
    # day counts, never a literal.
    tier_notes = []
    for tier_days, tier in (
        (f"0-{SHORT_DEADLINE_GAP_DAYS}-day", MIN_PRICE_DIFF_SHORT_GAP),
        (f"{SHORT_DEADLINE_GAP_DAYS + 1}-{MAX_DEADLINE_GAP_DAYS}-day", MIN_PRICE_DIFF_LONG_GAP),
    ):
        # The backtest's own ceiling test, applied to an on-tier spread
        if time_series_spread_too_wide(tier, echo_ceiling):
            tier_notes.append(
                f"no {tier_days}-gap time-series candidate can enter "
                f"(deadline-gap tier {tier:.2f})"
            )
        elif echo_ceiling <= tier + PRICE_EPSILON:
            tier_notes.append(
                f"only {tier_days}-gap spreads sitting exactly on the "
                f"{tier:.2f} deadline-gap tier can enter"
            )
    if tier_notes:
        logging.warning(
            "Spread-band ceiling %r sits at or below a deadline-gap tier, so "
            "in the PRIMARY scenario %s — do not read its time-series result "
            "as a strategy result for the tier(s) named%s",
            echo_ceiling, "; ".join(tier_notes),
            " (the band sweep's grid bands are unaffected)" if band_sweep else "",
        )

    # Kalshi's /series listing, fetched again every backtest so a series
    # Kalshi added since the last read is filed by its real labels: the
    # sweep files each candidate of the per-category k tables under its
    # series' category, as a live run files a pair, and the dashboard files
    # each trade under its series' category and tags. Read once, before the
    # sweep, and handed to both. One read-only GET of /series, which never
    # raises (it falls back to the saved copy or to {}, with which the sweep
    # builds no per-category k table); its fetch also rewrites the fee
    # multipliers read just below
    series_categories = load_series_categories(live_client)
    # ... and each series' fee multiplier, handed to the sweep, from the same
    # cache file (the line above's fetch writes both), with no request
    fee_multipliers = load_series_fee_multipliers()
    # The pair database, rebuilt before the sweep from every market settled
    # since config.PAIR_DATA_START_DATE: after the reads above, since its list
    # reads the fee multipliers from the file the listing's fetch writes.
    # With the run's own use_cache, so --no-cache puts its settled markets
    # together again and fetches their candles again too (the candles of
    # markets the sweep also reads are then fetched twice). A failure is one
    # WARNING and the run goes on, its exit code unchanged
    if args.no_pair_data:
        logging.info("Pair database: not rebuilt this run (--no-pair-data); %s is left as "
                     "it was", config.PAIR_DATA_FILE)
        database = _DATABASE_LEFT
    else:
        with log_step("rebuilding the pair database"):
            refreshed = _refresh_pair_data(hist_client, live_client,
                                           series_categories=series_categories,
                                           use_cache=use_cache,
                                           latest_data=args.latest_data)
        database = _DATABASE_KEPT if refreshed is None else _DATABASE_REBUILT
    # The models, trained on that database in a separate process (so their
    # memory is freed before the sweep) for the Models page's results: a
    # training run, or the one-line reason there is none. A failure is one
    # WARNING and the run goes on, its exit code unchanged; --no-models hands
    # the sweep None, and it then builds no model results at all (the Models
    # page, built last, then says so)
    if args.no_models:
        logging.info("Models: not trained this run (--no-models)")
        model_run = None
    else:
        with log_step("training the models"):
            model_run = _train_models(database=database)
    with log_step("fetching the data and simulating the backtest"):
        result = run_backtest_sweep(
            hist_client=hist_client,
            live_client=live_client,
            start_date=start_date,
            initial_balance=start.dollars,
            use_cache=use_cache,
            # Whether a market list from earlier today is brought up to the minute
            latest_data=args.latest_data,
            max_horizon_days=args.max_horizon_days,
            interval_discount=args.interval_discount,
            sweep=not args.no_sweep,
            same_event_ladders=args.same_event_ladders,
            # Whether a market's close is read as a live run read it (None: config)
            scheduled_close=args.scheduled_close,
            # How recently each market's quote must have moved (None: config; False: off)
            stale_quote_max_age=stale_quote_max_age,
            # The share of the next day's volume a buy or sale may take (None: config; False: off)
            max_volume_share=max_volume_share,
            # "Skip if closing within": the fewest days from a checkpoint to both
            # markets' close for a purchase (None: config; False: off)
            buy_min_days_to_close=buy_min_days_to_close,
            spread_band=spread_band,
            band_sweep=band_sweep,
            # The dashboard's "Tier floors: off" view: the band sweep's
            # tier-bound bands simulated again with the tiers off (needs the grid)
            tier_off_sweep=band_sweep,
            cap_sweep=cap_sweep,
            # The dashboard's Sell select, simulated lazily when the page is built
            # (no simulation during the run)
            sell_sweep=sell_sweep,
            # ... and its Rebalance select, lazy the same way
            rebalance_sweep=rebalance_sweep,
            # ... with the Min. price movement select's minimums, part of that family
            move_sweep=move_sweep,
            # ... and its "Rebalance until" choices (simulated only when read)
            maturity_sweep=maturity_sweep,
            # ... and its other waits after a trade (simulated only when read)
            wait_sweep=wait_sweep,
            # The other "Skip if closing within" choices (simulated only when read)
            close_sweep=close_sweep,
            # The run's own pairs at the other weightings (simulated only when read)
            weight_sweep=weight_sweep,
            # Per-category k's table, four runs and forecast scores (simulated now)
            category_k_sweep=category_k_sweep,
            # ... each candidate of its tables filed by the listing read above
            series_categories=series_categories,
            # Every trade's order book is built from this table (None: top of book)
            depth_model=depth_model,
            # Each series' fee multiplier, which every trade's fees read
            fee_multipliers=fee_multipliers,
            # The training run (or why there is none; None with --no-models): the
            # Models page's replays of each trained model and the saved settings
            model_run=model_run,
            # What every simulation ranks each day's candidate pairs by
            rank_by=args.rank_by or RANK_BY_DEFAULT,
            # The saved live settings replayed under both rankings (simulated now)
            compare_rankings=True,
            # K by days measured under them and compared with their k (simulated now)
            measure_k_by_days=True,
        )  # returns BacktestSweep — primary point, one point per swept k and the calibration, plus the band-sweep payload (scenarios, calibrations_by_band) and the tier-floors-off family (tier_off_scenarios, tier_off_calibrations_by_band) unless --no-band-sweep, the lazy size-cap sweeps (cap_sweep, and tier_off_cap_sweep with the band sweep) unless --no-cap-sweep, the lazy sell and Rebalance families (sell_sweep, rebalance_sweep) unless --no-sell-sweep / --no-rebalance-sweep, the lazy other "Skip if closing within" choices (close_sweep) unless --no-close-sweep, the lazy other weightings (weight_sweep) unless --no-weight-sweep, and per-category k's results (category_k) unless --no-category-k-sweep or no table could be built, and the Models page's results (models) unless --no-models
    # What the dashboard is handed, saved before the page is built, so
    # --dashboard-only can rebuild the page (or finish a build that stopped)
    # without running the backtest again. period_end is the window's last day,
    # read now so the page and any later rebuild name the same day
    inputs = _dashboard_inputs(result, start_date, start, series_categories,
                               datetime.now(UTC).date())
    with log_step("saving the run for a later rebuild"):
        saved = _save_dashboard_inputs(PROJECT_ROOT / BACKTEST_SWEEP_FILENAME, inputs,
                                       simulator_parts)

    # Everything below reports the PRIMARY point, so the summary block and the
    # dashboard's other six sections read exactly as they did before the sweep
    # existed. The remaining k points are read by the filter bar's k select
    # (which the Interval Discount section follows), the band-sweep payload by
    # the dashboard's scenario explorer, filter bar and k-hat breakdown, the
    # tier-floors-off family by that filter bar, k-hat breakdown and scenario
    # explorer too (their Tier floors choice), and the lazy size-cap sweeps
    # (result.cap_sweep and, over the
    # tier-floors-off family, result.tier_off_cap_sweep, simulated only when
    # a cell is read) only by the dashboard, whose one grid walk reads
    # every cell as the page is built (filter bar, Interval Discount section
    # and scenario explorer). The sell and Rebalance families
    # (result.sell_sweep and result.rebalance_sweep) are lazy the same way,
    # and so are the other "Skip if closing within" choices
    # (result.close_sweep). Per-category k's results (result.category_k)
    # were simulated during the run: the page's Per-category k Table section
    # shows the table and its forecast scores, and the page packs the four
    # runs' trade lists as chunks, which its filter bar's Per-category k menu
    # shows at "Yes".
    trades, equity_df = result.primary.trades, result.primary.equity_df

    if not trades:
        logging.info("No backtest trades found. Dashboard will show empty charts.")
    else:
        final_value  = float(equity_df["portfolio_value"].iloc[-1])
        total_return = (final_value - start.dollars) / start.dollars
        n_win        = sum(1 for t in trades if t.profit > 0)
        logging.info("Backtest Summary")
        # UTC, matching the window the backtester actually simulates
        # (_prepare_candidates' feasibility end and _build_equity_curve's last
        # row are both UTC dates) — a local date here would print a period
        # the run did not cover (TS-13).
        logging.info("  Period:        %s → %s", start_date, datetime.now(UTC).date())
        logging.info("  Total trades:  %d", len(trades))
        logging.info("  Win rate:      %.1f%%", n_win / len(trades) * 100)
        logging.info("  Total return:  %+.1f%%", total_return * 100)
        # %-style logging has no thousands-separator flag — pre-format the value
        logging.info("  Final balance: $%s", f"{final_value:,.2f}")

    # After either branch: the window (the Period line, when printed) runs to
    # today but the corpus only to its assembly — say so beside the result
    # rather than only at the top of a long log (DR-13)
    _log_corpus_provenance(result)

    # generate_dashboard() already logs "Dashboard written: %s" itself (BS-26) —
    # don't duplicate that line here, just point the user at the file.
    #
    # sweep carries the calibration and every swept point for the k
    # selectors, the scenario explorer's band x k payload, the filter bar,
    # the k-hat breakdown, both Tier floors views (the bar's and the
    # explorer's, from its tier-floors-off family), the lazy size-cap sweeps
    # (cap_sweep and tier_off_cap_sweep, None under --no-cap-sweep — every
    # cell of them is simulated here, in the page's one grid walk), the lazy
    # sell and Rebalance families (sell_sweep and rebalance_sweep, None under
    # --no-sell-sweep and --no-rebalance-sweep) and the header's run-settings
    # line (it also carries close_sweep, the other "Skip if closing within"
    # choices, None under --no-close-sweep, whose cells the same walk reads,
    # and category_k, per-category k's results, None under
    # --no-category-k-sweep, whose table the page's Per-category k Table
    # section shows and, when the four runs exist, writes beside the page,
    # and whose four runs' trade lists the page packs as chunks for its
    # filter bar's Per-category k menu);
    # interval_discount is the resolved k these trades were sized at, which
    # the Risk section's Kelly scatter must price on
    #
    # series_categories (read above, before the sweep) files each trade under
    # Kalshi's own series category and tags for the Returns Decomposition
    # breakdown.

    # Where each finished cell is kept in case the build stops, and the T-bill
    # yields every Sharpe and Sortino on the page subtracts
    # Only a run that was saved keeps anything: its file names the folder, and
    # whatever file is there otherwise belongs to another run
    kept, risk_free = _kept_work(wanted=not args.no_resume and saved, workers=workers)
    # The one call a rebuild from the saved inputs makes too: the backtest
    # page, then the Data page with this run's sweep and listing (--no-eda
    # skips it), then the Pairs page, which reads the database rebuilt above
    # and draws the run's k (--no-pair-page skips it), then the Models page,
    # drawn from the sweep's model results (--no-model-page skips it). A full
    # run removes an
    # earlier run's per-category k table file when it holds no four runs
    # whose table it writes in its place
    _build_pages(inputs, risk_free=risk_free, workers=workers,
                 data_page=not args.no_eda, pairs_page=not args.no_pair_page,
                 models_page=not args.no_model_page, remove_stale_k_table=True, kept=kept)
    _log_how_to_open()


if __name__ == "__main__":
    main()
