"""
File: backtester.py
Author: Zachary Hoffman
Last edited by: Zachary Hoffman

Purpose:
    Replays the directional time-series pair strategy (one question at two
    deadlines) on the full history of settled Kalshi markets. Groups settled
    markets into potential time-series pairs, fetches
    hourly candlestick price series for each involved market, then scans weekly
    Monday snapshots to find every date each pair was tradeable at the required
    threshold. Applies Kelly sizing to compute trade size, records actual P&L from
    settlement outcomes, deduplicates overlapping pairs by priority, and builds
    a daily equity curve. Results feed into dashboard.py for visualization.

Dependencies:
    Imports time_series_group_key (the single definition of the time-series
    grouping key, shared with the live scanner), event_series (the single
    definition of an event's series IDENTITY — the literal prefix, with every
    combo (KXMVE*) prefix collapsed onto one family — so the live and backtest
    one-series rules can never disagree), leg_sides, deadline_profile and
    cumulative_deadline_pair (the single definition of whether two legs are a
    two-cumulative-deadline pair, over the DEADLINE_CUMULATIVE/
    DEADLINE_SNAPSHOT/DEADLINE_UNKNOWN verdict constants), deadline_pair_refusal
    (the single definition of WHY a candidate is not one; built on the
    same three verdicts cumulative_deadline_pair reads, so the boolean and the
    reason can never disagree) and its
    REFUSED_SNAPSHOT/REFUSED_NO_STATED_DEADLINE/REFUSED_SAME_DEADLINE
    constants, and stated_deadline / same_event_ladder with its SAME_DAY
    sentinel (the single definition of which calendar day a rung's deadline
    names and of how two rungs of one event are ordered and gapped, so the
    live and backtest ladder rules can never disagree), and ladder_keys
    (which ladders a market is on, shared with the live rule), from
    scanner.py; fee/model helpers
    (fee_leg_exact, fee_per_pair_approx, min_price_diff_for_gap — whose
    spread_min and tier_floors keywords apply this module's bands and
    tier-floors-off family — time_series_profit_prob, and
    time_series_mid_spread, the mid spread the Kelly gate prices each
    time-series Monday at, _candidate_pair gives each time-series
    candidate at its Monday's quotes and _interval_calibration measures
    k-hat against at each pair's first qualifying Monday), the
    spread-band helpers
    time_series_spread_band and time_series_spread_too_wide (which
    _find_entry applies to time-series candidates; the first also validates
    and resolves a band up front in _entries_for_band, run_backtest_sweep,
    _sweep_from_candidates and _simulate_at_discount's completion line; no
    live module calls either except through config's own live helpers, and
    TestLiveBacktestSpreadParity pins _find_entry to the live spread rule),
    plus BUDGET_FRACTION (bound by value),
    closes_far_enough (the one test of "Skip if closing within", shared with
    live runs; _find_entry asks it at each Monday checkpoint) with
    BUY_MIN_DAYS_TO_CLOSE_DEFAULT (bound by value: the rule's main value,
    which _resolve_buy_min_days_to_close reads when a run names none) and
    BUY_MIN_DAYS_TO_CLOSE_CHOICES (the days a run may name),
    pair_size_cap (one definition, shared with live sizing),
    held_pair_fraction (the one definition of an add-on's size, shared with
    live sizing), LiveSettings (one per simulation, handed to the live
    sizer; a simulation given per-category k tables makes one more from it
    for each table it reads, and _category_k_results builds one at
    CATEGORY_K_FIXED_TOGGLES, with a copy per table, for its forecast
    scores), pair_interval_discount (the one rule for a pair's k, which
    the simulation's Kelly gate reads, as live sizing does, and which
    per-category k's forecast scores read each candidate's k by) and
    held_pair_kelly_prob (the chance a held pair pays at its own
    k, which the backtest's Kelly trim reads, as a live trim does),
    _step_cap (the size-cap grid LiveSettings accepts),
    live_defaults with its LiveDefaultsError / LiveDefaultsMissing refusals,
    describe_time_series_rule, _names_text, _exact_number and _cap_text (the
    reporting-only "Live time-series rule" line, which names the saved live
    defaults),
    CANDLESTICK_FETCH_MAX_WORKERS, CANDLESTICK_PERIOD_INTERVAL_MINUTES (the
    candle length, the grid _candle_window_open and _checkpoint_floor round
    down to),
    LARGE_GROUP_WARN_THRESHOLD,
    INTERVAL_DISCOUNT_SWEEP and the band grid SPREAD_BAND_SWEEP_FLOORS /
    SPREAD_BAND_SWEEP_CEILINGS (both read only by _sweep_from_candidates;
    the size-cap grid SIZE_CAP_SWEEP is defined HERE instead, see Notes),
    MAX_DEADLINE_GAP_DAYS,
    SCHEDULED_RUN and ScheduledRun (the backtest's weekly moment, whose UTC
    moments are the entry checkpoints; tests patch backtester.SCHEDULED_RUN, never
    config.*), SETTLED_PREFILTER_CACHE_TAG (the prefilter's version name),
    SHORT_DEADLINE_GAP_DAYS, TIME_SERIES_INTERVAL_PROB_DISCOUNT and
    TIME_SERIES_SAME_EVENT_LADDERS, KTable (the per-category k table, which
    types BacktestSweep.live_category_k and CategoryKResults.table and which
    _category_k_table builds),
    and for the per-category k tables (_category_k_table, _DayTables,
    _category_k_results) KTableTooLarge (KTable's one refusal the builder
    catches), KCell, category_k_band (which _category_k_results' scores
    read too), check_filter_name (the rule a table row's name
    follows), CATEGORY_K_MIN_COUNT_PERCENTILE and
    CATEGORY_K_MIN_TABLE_CANDIDATES (bound by value: tests patch
    backtester's binding) and CATEGORY_K_BAND_COUNT (bound by value too,
    but a test never patches backtester's binding alone: config's
    category_k_band and KTable read config's own, so the two must stay
    equal), and CATEGORY_K_FIXED_TOGGLES (the values per-category k holds
    every other choice at, which _simulate_at_discount requires of the
    entries it is handed with per-category k tables, and at which
    _category_k_results runs its four runs and builds its scores'
    settings), from config.py;
    fetch_all_settled_markets(),
    fetch_candlesticks(), infer_category() and listed_category() (the one
    rule live runs file a pair's Kalshi category by, which the per-category
    k table builder files each k-hat observation by and the simulation
    files each candidate by) from historical.py, with
    load_event_facts() (each event's settlement sources and
    mutually_exclusive flag, read and cached for the report only), plus its
    SettledCorpus (read by TYPE, to take the corpus's provenance) and
    CorpusProvenance (carried out on
    BacktestSweep.corpus_provenance and re-exported to dashboard.py, which
    imports only from here). Also
    depends on pandas (external) for the equity-curve DataFrame and numpy
    (external, a declared dependency pandas already pulls in) for counting
    the grouping-key hashes behind the groupable subset and for the
    per-category k tables' 30th percentile. Sizes every trade
    with the live bot's own code: scanner._enrich_pair walks a synthetic
    order book (depth_model.book, from the DepthModel the caller hands in)
    and strategy.compute_trade picks the count, through scanner's
    CandidatePair, HeldPair, _market_from_dict and leg_prices. The Kelly
    gate in Pass 1 still copies the formula, at the top of the book, with
    the forecast read from that Monday's mid spread as live sizing reads it.
    Exports BacktestTrade, HalfSplit, SaleCheck, SweepPoint,
    CalibrationObservation, IntervalCalibrationBucket, IntervalCalibration,
    OutcomeLabelCoverage, CapSweep, SIZE_CAP_SWEEP, CategoryKResults and
    BacktestSweep
    (BacktestTrade, BacktestSweep,
    IntervalCalibration, OutcomeLabelCoverage and SweepPoint are consumed by
    dashboard.py, which also imports the private helpers _exact_label,
    _paid_prices (what a trade paid, which its trade rows and Kelly
    scatter read), _build_equity_curve — the one definition of an equity
    curve, which its page-wide filter runs over a category's or tag's trades
    for that slice's curve — _calibration_bucket, _band_label (the bare
    "floor-ceiling" its filter bar and scenario explorer name a band's
    tier-floors-off run with, so the page and the log spell that run alike),
    _tier_floors_bind (the one test of whether a deadline-gap tier binds
    at a band, which the page's Tier floors views — the filter bar's and the
    scenario explorer's — read to decide whether a band absent from the
    tier-off family may show its tier-on run, or no off view is shown),
    _cap_percent (the size-cap option formatter), and the pieces of the live
    rule's report that dashboard._live_rule_html shares with this module's
    log line — _live_rule_view with its _LIVE_RULE_PRIMARY and
    _LIVE_RULE_NOT_SIMULATED verdicts, _live_rule_ladder_note,
    _live_filter_text, _live_sizing_note, _live_rebalance_note, _live_sell_note,
    _LIVE_RULE_LABEL and _LIVE_RULE_NONE; an
    IntervalCalibration carries the CalibrationObservations its pooled row
    was reduced from, so a report can regroup that population through
    _calibration_bucket, the one definition of the k-hat arithmetic, as
    dashboard.py's k-hat breakdown does by category, tag and spread band)
    plus run_backtest() and run_backtest_sweep() (called by backtest.py).
    Imports log_peak_rss from memory_use.py, the one definition of the
    "Peak RSS" memory lines, which live runs log too.

Notes:
    The backtester works in two passes. A pair can pass the entry checks on
    several Mondays. Pass 1 scores each of them with the Kelly rule (the
    formula that sets how much to bet) at the simulated interval discount k,
    and a pair keeps every Monday with a positive Kelly fraction. Every pair
    the backtest simulates is a time-series pair: _entries_for_band hands
    _find_entry no pair of another type, and _simulate_at_discount refuses
    any other record a caller builds by hand before scoring it, each with
    one WARNING naming how many it refused.

    Pass 2 walks the candidates in date order, best expected return first
    within a date, with a running cash balance. Each trade is sized by the
    live sizer, strategy.compute_trade, on that Monday's opening portfolio
    value (the cash after that day's pay-outs plus every open trade at
    market: each leg at the latest usable ask of the side it holds, at its
    payout once paid out; a trade with no quotes at its cost) and the cash
    left, so it bets a share of the value but never spends more than the
    cash. With a depth model it first walks a synthetic order book
    (scanner._enrich_pair), as a live run walks the real one, so a larger
    trade pays a worse average price; without one, or with no volume data
    for a leg that Monday, it fills at the candle prices (the top of the
    book). A candidate is skipped if not one contract pair fits or a win no
    longer pays after fees. A market is in the open trades of at
    most one pair at a time (freed when that pair pays out; an add-on to a
    held pair is another trade of that pair, with the same pay-out day), and
    at most one time-series pair is open per ladder (one question at several
    deadlines; a market's ladders are freed on the day it pays out). Each
    pair opens at most once; a time-series pair that cannot be taken one
    Monday is tried again on its next passing Monday. The live run values
    open positions at Kalshi's own price, the backtest at the held side's
    latest usable ask on its candles (_open_value); the two can differ either
    way.

    The prices that value an open trade come from the candles the backtest
    already fetched: _attach_leg_quotes (the one writer) samples each traded
    market into a LegQuotes on the entry records before the candles are
    released, Pass 1b (the one reader) hands them to each trade as
    BacktestTrade.marks, Pass 2 values open trades at each checkpoint through
    _open_value, and the equity curve values them at each day's end through
    _open_value_path (read by _carry_steps and _value_steps, which the
    dashboard reads too). A record without quotes (every hand-built one)
    values its trades at cost: each is carried at what it cost from its
    entry day to its pay-out day.

    A simulation run with add_to_held (off unless a caller asks) may also add
    to a pair it still holds, as the live sizer does for a held pair: on a
    later passing Monday, while both of its markets are unpaid, the pair
    trades again as a new trade of its own, sized through
    config.held_pair_fraction (the live sizer's rule: Kelly sizes the whole
    position as a share of the portfolio value, counting the pair's open
    trades at market plus the fees paid for them, and an add-on never stakes
    more than a new pair would). It is refused while any other
    open trade shares one of its ladders, as live adds only to a held pair no
    other held market shares a ladder with.

    A simulation run with trim_to_kelly (off unless a caller asks) sells part
    of a held pair once it is worth more than its Kelly share of the
    portfolio value, each contract pair counted at what selling it returns
    (config.kelly_trim_count, with the chance it pays from
    config.held_pair_kelly_prob, at the pair's own k). It sells part of a
    lone leg the same way: the
    later market of a time-series pair, still held after the earlier market
    paid out $0, with that market read at its settlement price (_lone_leg,
    config.settled_bids), as a live trim reads it. It checks at every entry
    checkpoint, after the day's pay-outs and take-profit sales and before its
    purchases. With add_to_held as well, a pair is rebalanced both ways.

    Both of these are rebalances, and both follow the same rules. With
    rebalance_min_days_to_maturity set ("Rebalance until": 1 or 7), a held
    pair is neither added to nor trimmed while its later market (a lone
    leg's own) closes fewer than that many days after the checkpoint
    (_rebalance_days_left, config.days_left_reached, as live rebalancing
    reads it). A held
    pair is added to or trimmed only once REBALANCE_MIN_DAYS_SINCE_TRADE
    calendar days have passed since its last trade: its latest purchase,
    add-on or trim (_last_trade_day, config.rebalance_rested). Checkpoints
    are a week apart, so the shipped 7 days hold nothing back here. With
    min_move set (a minimum price movement), a pair is added to or trimmed
    only once its total price (the asks of the sides held, added; for a lone
    leg, its one market's ask) has moved at least that many dollars, up or
    down, since that last trade (_price_move, _lone_leg_move,
    config.price_move_reached). A rebalance held back leaves the cash and
    the holding as they were, which can change what a run buys later.

    The work is split at two boundaries. _prepare_candidates() is the half
    that depends on neither the backtest's time-series spread band nor the
    interval discount k — fetch, prefilter, census, grouping, pair extraction
    and candlesticks — returned as a _Candidates. _entries_for_band() is the
    _find_entry sweep at ONE spread band (the band acts only there; it holds
    no probability model, so its entries are k-independent).
    _simulate_at_discount() is everything that reads k — the Kelly gate,
    Pass 2 and the equity curve — and returns a SweepPoint stamped
    with the resolved discount, band, population and tier-floor setting.
    run_backtest() is a thin
    wrapper over _prepare_entries() (_prepare_candidates() plus one
    _entries_for_band() pass at the default band, which is no band at all)
    and one _simulate_at_discount() call with k=None, which the simulation
    resolves once, to this module's copy of
    config.TIME_SERIES_INTERVAL_PROB_DISCOUNT (bound by value at import), and
    hands to its Kelly gate, sizing and trims through its LiveSettings
    (config.pair_interval_discount). A test that changes k for a k=None
    run patches backtester.TIME_SERIES_INTERVAL_PROB_DISCOUNT, not config's.

    _interval_calibration() measures the EMPIRICAL discount from one band's
    k-independent entries — the realised in-between rate divided by the mean
    market-implied gap at the midpoints (the mid spread, which the forecast's
    k multiplies too), pooled and per deadline-gap band — and
    _log_interval_calibration() reports it. Because it reads the prepared
    entries rather than _simulate_at_discount(), it is never filtered by the
    Kelly gate, which is what stops the estimate confirming whatever k
    produced it. It is a RECOMMENDATION ONLY: nothing here writes config.py
    or the saved live defaults, and live sizing reads its k from its run's
    config.LiveSettings, built from the saved live defaults.

    run_backtest_sweep() is the entry point that exposes all of that:
    _prepare_candidates() once, then _sweep_from_candidates() — one
    _find_entry pass per band, one calibration per band, and one
    _simulate_at_discount() per discount on config.INTERVAL_DISCOUNT_SWEEP
    (unioned with the caller's own, so the primary is always an exact grid
    member), returned as a BacktestSweep. With band_sweep it crosses every
    band of config.SPREAD_BAND_SWEEP_FLOORS x SPREAD_BAND_SWEEP_CEILINGS with
    that k grid and adds standalone time-series (ladders + cross-event),
    ladder and cross-event populations, a split-half check and an
    excluding-top-event check — the backtest-only scenario explorer.
    run_backtest() keeps its own signature and two-tuple return.

    With tier_off_sweep as well (backtest.py turns it on with the band
    sweep), every band where a deadline-gap tier floor binds
    (_tier_floors_bind: a floor below a tier — on the shipped grid floors 0,
    0.20 and 0.25, 18 of the 36 bands) is entered and simulated a second
    time with the tiers not applied — config.min_price_diff_for_gap's
    tier_floors=False, so that band's floor alone gates pB − pA
    (which must still be strictly positive) and sets the leg-price-sum
    ceiling — through the same scenario block, and returned beside the
    tier-on grid as BacktestSweep.tier_off_scenarios /
    tier_off_calibrations_by_band. Every tier-on figure is exactly what the
    run returns without it; a band at or above both tiers is not re-run,
    since it enters the same pairs either way.

    The per-trade Kelly size cap is a simulation parameter too:
    _simulate_at_discount(..., size_cap=None) sizes every candidate at
    min(size_cap, f*), the cap read through config.pair_size_cap (the one
    definition live sizing caps through), None meaning this module's
    BUDGET_FRACTION.

    With cap_sweep, run_backtest_sweep also returns a CapSweep over every other
    cap of SIZE_CAP_SWEEP (defined here, not in config.py), seeded from the
    eager points (caps at or above a point's peak share one simulation; with
    a walked book, at or above its cap_free_from too) and
    simulated lazily, one (band, k) cell at a time. With tier_off_sweep too, a SECOND CapSweep
    (BacktestSweep.tier_off_cap_sweep, tier_floors False) does the same over
    the tier-floors-off family's binding bands, seeded from that family's own
    points — so every tier x band x k x cap scenario is a real simulation.
    The two never share a seed: the tier-on CapSweep is seeded from tier-on
    points only and the tier-off one from tier-off points only. Live sizing
    never reads any of it.

    With sell_sweep, run_backtest_sweep also returns the dashboard's "Sell" family
    (BacktestSweep.sell_sweep, a SellSweep): every level of
    config.TAKE_PROFIT_LEVELS — sell a whole position once its realized
    profit has stayed at or above that share of its potential profit for
    config.TAKE_PROFIT_HOLD_DAYS days in a row (_simulate_at_discount's
    sell_at) — each with every minimum of config.TAKE_PROFIT_MIN_DAYS — sell
    only while at least that many days remain before the position's last
    market stops trading (sell_min_days) — over every scenario the filter bar
    shows that does not rebalance, tier floors on and off (the bar shuts Sell
    while Rebalance is yes). No eager run of this module sells, so the family
    has no eager point to start from: it simulates nothing during the run,
    and each cell is simulated when the dashboard reads it, ending its curves
    on the day its eager twin's curve ended. Every selling run records each
    sale it makes as a SaleCheck on SweepPoint.sales, which is how
    SellSweep.sold_grid simulates only the (level, minimum) settings that
    differ: one no position of the no-selling run would sell at is that run
    (_sale_reach), and one at least as strict as a run it already simulated,
    when every sale of that run also meets it, is that run (_sale_cover,
    yielded as a SameSale). The sell rule's arithmetic lives in config,
    scanner and historical, shared with live selling; _sells_at,
    _days_left, _ladder_average, _usable_ask and _leg_quotes call it there.

    With rebalance_sweep, it also returns the dashboard's "Rebalance" family
    (BacktestSweep.rebalance_sweep, a RebalanceSweep): every scenario of the
    same grid with held pairs rebalanced at each weekly checkpoint — topped
    up to their Kelly size when they have room (_simulate_at_discount's
    add_to_held) and sold down to it when they have grown past it
    (trim_to_kelly), the two always together — tier floors on and off. Like
    the Sell family it simulates nothing during the run; each cell is
    simulated when the dashboard reads it. With move_sweep too, the family
    also covers every minimum price movement of config.MIN_PRICE_MOVES
    (min_move). Every run that adds to or trims held pairs records how far a
    pair's price had moved, up or down, before each add-on and each trim it
    made (SweepPoint.moves), which is how RebalanceSweep.move_grid simulates
    only the minimums that differ: a larger minimum that still lets through
    every add-on and trim a run made (config.price_move_reached) is that
    run, yielded as a SameMove. With maturity_sweep, the family also carries
    each "Rebalance until" choice besides "maturity"
    (RebalanceSweep.maturity_days), and every run records the days left
    before each add-on and trim it made (SweepPoint.rebalance_days_left),
    which is how RebalanceSweep.maturity_grid, starting from the runs at
    "maturity" its reader already has, simulates only the cells that
    differ: a cell whose minimum and days limit still let through every
    add-on and trim of a run no stricter (config.price_move_reached,
    config.days_left_reached) is that run, yielded as a SameMaturity. The
    backtest page's "Rebalance until" select reads those cells
    (dashboard._walk_maturity_cells). No other family adds to or trims held
    pairs, so a backtest never simulates one without the other.

    With close_sweep, it also returns the other "Skip if closing within"
    choices (BacktestSweep.close_sweep, a CloseSweep): every choice of
    config.BUY_MIN_DAYS_TO_CLOSE_CHOICES besides the run's own, with the
    entries each one finds (looked for during the run, after the run's own)
    and every scenario of the same grid at it, tier floors on and off, the
    "all" population only, never adding, trimming or selling. It too
    simulates nothing during the run; each cell is simulated when a report
    reads it, ending its curves on the day its eager twin's ended. The
    backtest page's "Skip if closing within" select reads those cells
    (dashboard._walk_close_cells).

    _category_k_table() builds a per-category k table (config.KTable: one k
    per Kalshi category in each band of mid spread, DR-80) from the k-hat
    observations _interval_calibration() measures: every k-hat through
    _calibration_bucket, and each observation filed by
    historical.listed_category, the rule live runs file a pair by.
    _DayTables gives any day the table built from exactly the candidates
    whose outcome was known before that day, once
    config.CATEGORY_K_MIN_TABLE_CANDIDATES are, and before that the table
    built from every candidate. _simulate_at_discount reads those tables
    when it is handed them (its day_tables): its Kelly gate, its sizing
    and its Kelly trims read each pair's k from the table of the day they
    act on, each candidate filed by the same rule (_record_category).
    With category_k_sweep, run_backtest_sweep builds them: _sweep_from_candidates
    takes the entries per-category k's own rules find, and _category_k_results
    makes the run's one _DayTables from their observations and, once 100
    candidates settled before the run's last Monday, runs the four
    per-category k runs with it (Rebalance no, and yes until maturity, 1 day
    and 7 days) and scores the table's forecast against the single k's over
    the candidates priced by a walk-forward table, returning a
    CategoryKResults on BacktestSweep.category_k (with fewer settled, it
    holds the all-time table and its counts alone). Its runs are kept there
    alone. The backtest page's Per-category k Table section
    (dashboard._section_category_k) shows the table, its counts, its
    forecast scores and the runs' cap, and the page's filter bar shows the
    four runs' results at its Per-category k "Yes", on a page that can show
    every setting they held fixed (dashboard._catk_why). When the four runs
    exist, the page also writes the all-time table beside itself
    (config.K_TABLE_FILENAME, dashboard._write_k_table); nothing here
    writes it, and no live run reads it. The defaults server's Trading tab
    offers that file's table on its Per-category k menu
    (config.read_k_table_file), and only a save there puts it in the live
    defaults.

    An ENTRY CHECKPOINT is a moment at which the backtest may open a
    simulated trade: the weekly moment config.SCHEDULED_RUN names (Monday
    09:00 America/Los_Angeles) on each run weekday. The live scheduler runs
    at its own times (config.SCHEDULER_RUN_TIMES), which the backtest does
    not follow. The backtest keeps
    UTC dates, so _prepare_candidates() refuses, before fetching, a schedule
    whose run does not fall once on its own UTC date (ScheduledRun.date_problems).

    "Skip if closing within": _find_entry skips a Monday checkpoint that is
    less than the run's minimum days before either leg's close (asked of
    config.closes_far_enough, as live runs do). An earlier Monday can still
    enter. Sales and trims are never held back. Each leg's close comes from
    _buy_rule_close: the scheduled close if carried, else the wording's last
    day (00:00 UTC), never the recorded close, which would leak the outcome.
    A leg with neither is never bought. The minimum defaults to
    config.BUY_MIN_DAYS_TO_CLOSE_DEFAULT (_resolve_buy_min_days_to_close).
    With close_sweep, _sweep_from_candidates also finds the entries of the
    menu's other choices (config.BUY_MIN_DAYS_TO_CLOSE_CHOICES), which the
    run's own results never read, and returns their results on demand
    (CloseSweep, BacktestSweep.close_sweep).

    Before grouping, _prepare_candidates() filters markets through
    _can_ever_enter(), a cheap per-market PREFILTER that drops only markets no
    entry checkpoint can reach, given Kalshi's observed candle behaviour (that
    function gives the argument): they can never appear in any entered pair,
    as either leg, so dropping them up front avoids
    materializing them into any group at all. A normalized-title group can
    hold tens of thousands of markets (intraday crypto ladders), and without
    the prefilter and _extract_pairs' close-time window, pair extraction is
    O(n^2) per group and infeasible. Neither optimization changes results:
    both only skip work that cannot produce an entry.

    Only the GROUPABLE eligible records are then grouped, and this
    module builds no list of every eligible record of its own: the corpus is
    walked twice. The first walk (_index_eligible_keys) hashes each eligible
    record's time-series grouping key — through _ts_group_key, the very
    helper the grouping function groups on — and the second
    (_materialize_groupable) keeps only the records whose key hash is shared
    with another eligible record. The grouping drops every single-member
    group, so a record whose key no other eligible record shares can never
    appear in any pair. The subset holds every member of every time-series
    group of two or more, in order, so every group, its members, their order
    and so every time-series pair are exactly those of the whole eligible
    list; a hash collision can only keep an extra record, which the exact
    grouping then drops. The corpus itself is whatever
    historical.fetch_all_settled_markets returns — a disk-backed
    historical.SettledCorpus that streams the assembled
    settled_markets_*.jsonl.gz cache afresh on each walk, so the eligible set
    is never resident as a whole (a legacy settled_markets_*.json cache, the
    one format that was handed over as a list, is no longer served). The
    corpus must re-iterate identically, and a second walk that
    disagrees with the first on anything the subset was chosen from (the
    eligible count, or an eligible record's ticker or grouping fields) raises
    rather than misaligning the subset — as does a SettledCorpus walk that
    cannot read its file or ends on a different record count
    (historical.SettledCorpusError, a RuntimeError).

    Time-series pairs buy YES on the earlier-closing contract (market A) and
    NO on the later one (market B) — scanner.leg_sides is the only source of
    truth for the sides, and _settlement_receipt pays by side. Their
    settlement table therefore has exactly three cells (the premise behind
    that table — both legs being cumulative "by <date>" markets — is screened
    in _extract_pairs through scanner.cumulative_deadline_pair, the same helper
    the live finder uses): event by A (A=YES,
    B=YES — YES-on-A pays n), never by B (A=NO, B=NO — NO-on-B pays n), and in
    between (A=NO, B=YES — both legs worthless, the full stake is lost). A=YES
    with B=NO is impossible for a cumulative-deadline pair: a candidate that
    settled that way is excluded from Pass 1 (never traded, never paid) and
    counted, and one summary WARNING reports the count. Kalshi also lists
    snapshot-style markets ("on <date>"), which the normalized-title grouping
    can put in one group with cumulative ones; _extract_pairs refuses such a
    pair on its WORDING (scanner.cumulative_deadline_pair, shared with the
    live finder), so this counter is a backstop behind a text heuristic. A
    non-zero count most likely means a wording false negative, though legs
    that nest but were ordered on an early REALIZED close, or strike-blind
    grouping on a cache without subtitles, can also produce it.
"""
import bisect
import functools
import hashlib
import logging
import math
import numbers
import re
import statistics
from array import array
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfoNotFoundError

import numpy as np
import pandas as pd

from . import market_details
from .config import (
    BACKTEST_MARKETS_RAM_WARN,
    BACKTEST_MAX_VOLUME_SHARE,
    BACKTEST_OUTCOME_LABEL_WARN_FRACTION,
    BACKTEST_RECORD_BYTES_ESTIMATE,
    BACKTEST_SCHEDULED_CLOSE,
    BACKTEST_STALE_QUOTE_MAX_AGE_SECONDS,
    BACKTEST_VOLUME_SHARE_WINDOW_SECONDS,
    BUDGET_FRACTION,
    BUY_MIN_DAYS_TO_CLOSE_CHOICES,
    BUY_MIN_DAYS_TO_CLOSE_DEFAULT,
    CANDLE_NO_ASK_CEILING,
    CANDLESTICK_FETCH_MAX_WORKERS,
    CANDLESTICK_PERIOD_INTERVAL_MINUTES,
    CATEGORY_K_BAND_COUNT,
    CATEGORY_K_FIXED_TOGGLES,
    CATEGORY_K_MIN_COUNT_PERCENTILE,
    CATEGORY_K_MIN_TABLE_CANDIDATES,
    CONTRACT_PAYOUT_DOLLARS,
    FORECAST_SCORE_PROB_FLOOR,
    INTEGRITY_MAX_EXAMPLES,
    INTERVAL_DISCOUNT_SWEEP,
    LARGE_GROUP_WARN_THRESHOLD,
    MAX_DEADLINE_GAP_DAYS,
    MIN_ACTIVE_PRICE_DOLLARS,
    MIN_PRICE_MOVES,
    PRICE_EPSILON,
    REBALANCE_MATURITY_DAYS,
    REBALANCE_MIN_DAYS_SINCE_TRADE,
    SCHEDULED_RUN,
    SETTLED_PREFILTER_CACHE_TAG,
    SHORT_DEADLINE_GAP_DAYS,
    SPREAD_BAND_SWEEP_CEILINGS,
    SPREAD_BAND_SWEEP_FLOORS,
    TAKE_PROFIT_HOLD_DAYS,
    TAKE_PROFIT_HOLD_DAYS_MAX,
    TAKE_PROFIT_LEVELS,
    TAKE_PROFIT_MIN_DAYS,
    TIME_SERIES_INTERVAL_PROB_DISCOUNT,
    TIME_SERIES_SAME_EVENT_LADDERS,
    KCell,
    KellyTrim,
    KTable,
    KTableTooLarge,
    LiveDefaultsError,
    LiveDefaultsMissing,
    LiveSettings,
    ScheduledRun,
    _cap_text,
    _exact_number,
    _names_text,
    _rebalance_until_text,
    _step_cap,
    category_k_band,
    check_filter_name,
    closes_far_enough,
    confirmed_fee_multiplier,
    days_left_reached,
    days_to_maturity,
    describe_time_series_rule,
    fee_leg_exact,
    fee_per_pair_approx,
    held_pair_fraction,
    held_pair_kelly_prob,
    kelly_trim_count,
    live_defaults,
    max_kelly_fraction,
    min_price_diff_for_gap,
    pair_interval_discount,
    pair_price_move,
    pair_size_cap,
    price_move_reached,
    rebalance_min_days,
    rebalance_rested,
    settled_bids,
    take_profit_reached,
    time_series_mid_spread,
    time_series_profit_prob,
    time_series_spread_band,
    time_series_spread_too_wide,
    unconfirmed_fee_multipliers_text,
)
from .depth_model import DepthModel, bid_ladder, can_start_at, volume_24h
from .depth_model import book as _synthetic_book
from .historical import (
    CorpusProvenance,
    SettledCorpus,
    candle_sale_bids,
    fetch_all_settled_markets,
    fetch_candlesticks,
    infer_category,
    listed_category,
    load_event_facts,
    load_event_fee_overrides,
    load_series_fee_multipliers,
    series_ticker,
    usable_candle_ask,
)
from .memory_use import log_peak_rss
from .scanner import (
    DEADLINE_CUMULATIVE,
    DEADLINE_SNAPSHOT,
    DEADLINE_UNKNOWN,
    ENRICH_UNAFFORDABLE,
    ENRICH_UNPROFITABLE,
    EVENT_FEE_OVERRIDE_UNKNOWN,
    REFUSED_NO_STATED_DEADLINE,
    REFUSED_SAME_DEADLINE,
    REFUSED_SNAPSHOT,
    SAME_DAY,
    CandidatePair,
    HeldPair,
    _cash_binds,
    _enrich_pair,
    _market_from_dict,
    cumulative_deadline_pair,
    deadline_pair_refusal,
    deadline_profile,
    event_series,
    ladder_keys,
    leg_prices,
    leg_sides,
    listed_fee_multiplier,
    same_event_ladder,
    stated_deadline,
    time_series_group_key,
    walk_bids,
)
from .strategy import TradeSpec, compute_trade

# Seconds in one UTC day. Same value as historical._DAY_SECONDS, kept local
# rather than importing a private name.
_DAY_SECONDS = 86_400

# How far past today _prepare_candidates checks SCHEDULED_RUN's run dates
# (ScheduledRun.date_problems): ten years, since a market's close_time, and so
# the checkpoints the prefilter compares it with, can lie years ahead.
_SCHEDULE_CHECK_DAYS_AHEAD = 3_653

# The top of the range historical.fetch_candlesticks clamps a candle's NO ask
# into (config.CANDLE_NO_ASK_CEILING); a NO ask there is no usable quote (_usable_ask).
_CANDLE_NO_ASK_CEILING = CANDLE_NO_ASK_CEILING

# How old, in days, the candle behind a leg's day-end value may be before
# _attach_leg_quotes counts the leg on its DEBUG line of legs valued on old
# quotes. Reporting only: no quote is ever refused for its age.
_STALE_QUOTE_DAYS = 7

# The most days the sell rule may span (TAKE_PROFIT_HOLD_DAYS): one week. A
# sale at an entry checkpoint then looks back at most six days, all after the
# previous checkpoint, so every trade the position holds at the sale was
# already held at each daily check (trades are bought only at checkpoints);
# the rule values those trades at every check.
_HOLD_DAYS_MAX = TAKE_PROFIT_HOLD_DAYS_MAX

# date.toordinal() of 1970-01-01, so a UTC midnight's Unix time is
# (ordinal - _EPOCH_ORDINAL) * _DAY_SECONDS.
_EPOCH_ORDINAL = date(1970, 1, 1).toordinal()

# Deadline-gap bands the interval-discount calibration report groups its
# candidates into, as inclusive (lo, hi) day counts; the row label is derived
# from the pair, so the numbers exist exactly once. Reporting only — nothing
# sizes, prices or filters on these bands.
#
# The edges come from config wherever config defines one, so a band can never
# straddle the price tier it is labelled with: the short tier ends at
# SHORT_DEADLINE_GAP_DAYS and _find_entry rejects any pair beyond
# MAX_DEADLINE_GAP_DAYS, so every band's tier is min_price_diff_for_gap of its
# own upper edge. The short tier is split at 7 days purely so the report can
# show whether the empirical discount drifts WITHIN a tier — one row per tier
# could not reveal that.
_CALIBRATION_GAP_BANDS: tuple[tuple[int, int], ...] = (
    (0, 7),
    (8, SHORT_DEADLINE_GAP_DAYS),
    (SHORT_DEADLINE_GAP_DAYS + 1, MAX_DEADLINE_GAP_DAYS),
)

# Label of the calibration's all-bands row. Not a gap band, so it carries no
# single price tier (see IntervalCalibrationBucket.tier).
_CALIBRATION_POOLED_LABEL = "POOLED"

# The populations a band sweep simulates as standalone scenarios (see
# SweepPoint.population), and the run labels its split-half and
# excluding-top-event simulations carry on their completion lines only — the
# points those runs return are reduced to a return and a trade count and never
# kept. Those two checks run on the two populations that carry them, "all" and
# "time_series", hence one label set per population. _simulate_at_discount
# refuses anything else, so a typo cannot mislabel a scenario.
_SCENARIO_POPULATIONS = ("all", "time_series", "ladder", "cross")
_CHECKED_POPULATIONS = ("all", "time_series")
_SIMULATION_LABELS = _SCENARIO_POPULATIONS + tuple(
    f"{population}/{run}" for population in _CHECKED_POPULATIONS
    for run in ("H1", "H2", "ex-top"))

# The per-trade size caps a size-cap sweep offers the dashboard: 5% steps to
# 95%, then 1.0 — NO cap. Kelly's f* = p - q/b <= p <= 1 (time_series_profit_prob
# is 1 - k*max(0, mid spread) with k in [0, 1]), so min(1.0, f*) is f* itself
# and "100%" and "off" are one run. BACKTEST-ONLY:
# strategy.py never imports this module. Rounded to two decimals, so 0.2
# is a member by value; the run's own cap is unioned in anyway (CapSweep), as
# the k grid unions its primary. Lives here rather than in config.py beside
# INTERVAL_DISCOUNT_SWEEP by the operator's instruction for this change (only
# the dashboard and backtest code may move) — the one named exception in
# CLAUDE.md's constants rule. Read only by _sweep_from_candidates.
SIZE_CAP_SWEEP: tuple[float, ...] = tuple(round(0.05 * i, 2) for i in range(1, 20)) + (1.0,)


def _validated_cap(value: Any, name: str) -> float:
    """
    Check one per-trade size cap and return it as a builtin float.

    The cap must be a real number in (0, 1] (numpy numbers included). NaN, a
    bool and anything that is not a real-number type (e.g. a string or a
    Decimal) are refused; a wrong type gets a message naming the type.

    Args:
        value (Any): The cap, the largest share of the portfolio value one trade may bet.
        name (str): The cap's name, for the error message.

    Returns:
        float: The cap, as a builtin float.

    Raises:
        ValueError: If value is a bool, not a numbers.Real, or not in (0, 1].
    """
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, numbers.Real):
        raise ValueError(
            f"{name} must be a real number in (0, 1], got {value!r} "
            f"({type(value).__name__})")
    resolved = float(value)
    if not 0.0 < resolved <= 1.0:
        raise ValueError(f"{name} must be in (0, 1], got {value!r}")
    return resolved


def _resolve_size_cap(size_cap: float | None) -> float:
    """
    Return the checked per-trade size cap one simulation sizes under.

    None reads this module's BUDGET_FRACTION when called, not when defined,
    so a test that patches backtester.BUDGET_FRACTION takes effect. The cap
    must sit on config.SIZE_CAP_STEP's grid, as LiveSettings requires: each
    simulation hands it to the live sizer.

    Args:
        size_cap (float | None): The cap, a share in (0, 1]; None for BUDGET_FRACTION.

    Returns:
        float: The resolved cap, as a builtin float on the grid.

    Raises:
        ValueError: If the resolved cap is a bool, not a numbers.Real, NaN, outside
            (0, 1], or off the grid.
    """
    cap = _validated_cap(BUDGET_FRACTION if size_cap is None else size_cap, "size_cap")
    # config's own grid rule, which names the value it refuses
    return _step_cap(cap, "size_cap")


def _cap_percent(cap: float) -> str:
    """
    Render a size cap as a percentage, injectively.

    The cap's shortest round-trip decimal (repr) shifted two places, in plain
    notation with trailing zeros dropped: every SIZE_CAP_SWEEP member reads as
    it is written ("5", "20", "55", "100"), while an off-grid cap keeps every
    digit that tells it apart (0.19999999999999998 -> "19.999999999999998",
    never "20"). The shift is exact decimal arithmetic, so two different caps
    can never print alike — the property a completion-line prefix needs
    (TS-21). A float product such as repr(cap * 100) is NOT injective: cap *
    100 rounds, and neighbouring doubles (0.003 and 0.0029999999999999996)
    land on one product.

    Args:
        cap (float): A cap in (0, 1] — a builtin float or any float
            subclass (numpy's float64 included), rendered by the shortest
            round-trip digits of its builtin float value.

    Returns:
        str: The percentage, without the "%" sign.
    """
    # repr of the BUILTIN float: a float subclass such as numpy's float64
    # reprs as "np.float64(0.35)", which Decimal cannot parse
    return format((Decimal(repr(float(cap))) * 100).normalize(), "f")


def _cap_label(cap: float) -> str:
    """
    Name a resolved size cap for a completion line or a log summary.

    Args:
        cap (float): A resolved cap in (0, 1].

    Returns:
        str: "no cap" for 1.0, else "cap <percent>%" through _cap_percent.
    """
    return "no cap" if cap >= 1.0 else f"cap {_cap_percent(cap)}%"


def _sim_options(size_cap: float | None, quiet: bool, *,
                 end_date: date | None = None,
                 tier_floors: bool = True,
                 add_to_held: bool = False,
                 sell_at: float | None = None,
                 sell_min_days: int | None = None,
                 trim_to_kelly: bool = False,
                 min_move: float | None = None,
                 rebalance_min_days_to_maturity: int | None = None) -> dict:
    """
    Build the keyword arguments a sweep helper forwards to _simulate_at_discount.

    ONLY the options that differ from _simulate_at_discount's defaults are
    included, so every default call is made with exactly the keywords it
    carried before the size cap and the tier-floors-off family existed, plus
    the series_categories=None its caller names (see below) — the
    test stand-ins with fixed signatures (tests/test_backtester.py's
    golden_band_sweep and cap_sweep_run simulate_spy, and the fake_simulate of
    TestBandSweepSplitAndPopulationWiring, TestTimeSeriesPopulation and
    TestBandSweepPhaseOneSubset's tier-on sweep: the six positional
    parameters plus a keyword-only series_categories they check is None)
    and the verbatim kwargs assertions in
    TestSweepHelpers::test_ex_top_event_picks_the_largest_summed_profit keep
    working. The other stand-ins accept only the options their runs forward:
    the tier-off sweeps' take tier_floors, while TestCapSweepSeeding's and
    TestCapSweepEndDate's take only size_cap/quiet[/end_date] and the
    series_categories they check is None, so a stray tier_floors raises
    there too. A cap equal to this module's BUDGET_FRACTION
    (read at call time) means the same as None and is dropped too, and
    tier_floors is forwarded only when it is exactly False — the one value
    that marks a tier-off simulation — so a tier-on call never carries it.
    _half_split, _ex_top_event and _band_sweep_cell build their keywords
    here, and so do CapSweep's split-half and excluding-top-event checks
    (through those two helpers) and CapSweep._by_cap's own cap simulation —
    which builds quiet, end_date and tier_floors here (as
    _sim_options(None, True, end_date=..., tier_floors=...)) but passes
    size_cap EXPLICITLY beside them: dropping a cap equal to BUDGET_FRACTION
    would hand the simulation None, which resolves BUDGET_FRACTION again at
    call time — the same value unless that binding moved after the run, when
    the cell would silently size at a cap its caps tuple does not name — and
    would change the keywords TestCapSweepSeeding's stand-ins record. So a
    tier-on CapSweep calls the simulator with size_cap, quiet, end_date when
    pinned and the series_categories=None it names by hand, and a tier-off
    one adds tier_floors=False. add_to_held is forwarded only when it is exactly True
    (a CapSweep that adds to held pairs), and sell_at and sell_min_days each
    only when it is set (a CapSweep that sells early, with or without a
    minimum of days before maturity), and trim_to_kelly only when it is
    exactly True (a CapSweep that trims held pairs to their Kelly size, or a
    split-half or excluding-top-event check of a point that does), and
    min_move only when it is set (a run that adds to or trims a pair
    only after its price has moved), and rebalance_min_days_to_maturity
    only when it is set (a run that stops adding to and trimming a pair
    near its maturity), so a call that sets none of them carries none of them.

    Kalshi's /series listing never goes in here: each caller that forwards
    these keywords also names series_categories=None by hand beside them (a
    single-k simulation files no candidate), so the listing is always handed
    to the simulation by name, never inside an unpacked dict, and every
    such call carries that one keyword besides the ones built here.
    Per-category k's four runs (_category_k_results), which hand the
    simulation the listing and the day tables, call _simulate_at_discount
    directly with every keyword named, never through this.

    Args:
        size_cap (float | None): The cap the caller simulates under; None or
            BUDGET_FRACTION for the default.
        quiet (bool): Whether the simulation's completion line and
            premise-violation WARNING go to DEBUG.
        end_date (date | None): Keyword-only. The day the simulation's
            equity curve must end on (a lazy size-cap run pins its eager
            point's); None (default) leaves _build_equity_curve reading
            today (UTC) and is not forwarded.
        tier_floors (bool): Keyword-only. Whether the entries were detected
            with the deadline-gap tier floors applied; forwarded (as False)
            only when it is exactly False. Default True, not forwarded.
        add_to_held (bool): Keyword-only. Whether the simulation may add to a
            pair it still holds (see _simulate_at_discount); forwarded (as
            True) only when it is exactly True. Default False, not forwarded.
        sell_at (float | None): Keyword-only. The share of potential profit
            at which the simulation sells a position early (see
            _simulate_at_discount); forwarded only when it is not None.
            Default None, not forwarded.
        sell_min_days (int | None): Keyword-only. The fewest days a position
            must have left before its last market stops trading for the
            simulation to sell it (see _simulate_at_discount); forwarded only
            when it is not None. Default None, not forwarded.
        trim_to_kelly (bool): Keyword-only. Whether the simulation sells a
            held pair down to its Kelly size (see _simulate_at_discount);
            forwarded (as True) only when it is exactly True. Default False,
            not forwarded.
        min_move (float | None): Keyword-only. The least move, up or
            down, in a held pair's total price, in dollars, before the
            simulation adds to it or looks at it for a trim (see
            _simulate_at_discount); forwarded only when it is not None.
            Default None, not forwarded.
        rebalance_min_days_to_maturity (int | None): Keyword-only. The fewest
            days a held pair's later market must be from its close for the
            simulation to add to it or trim it ("Rebalance until", see
            _simulate_at_discount); forwarded only when it is not None.
            Default None, not forwarded.

    Returns:
        dict: {} on a default call; otherwise "size_cap", "quiet",
            "end_date", "tier_floors" (always False when present),
            "add_to_held" (always True when present), "sell_at",
            "sell_min_days", "trim_to_kelly" (always True when present),
            "min_move" and/or "rebalance_min_days_to_maturity".
    """
    out: dict = {}
    if size_cap is not None and size_cap != BUDGET_FRACTION:
        out["size_cap"] = size_cap
    if quiet:
        out["quiet"] = True
    if end_date is not None:
        out["end_date"] = end_date
    if tier_floors is False:
        out["tier_floors"] = False
    # Only when on, so an ordinary call carries no extra keyword
    if add_to_held is True:
        out["add_to_held"] = True
    if sell_at is not None:
        out["sell_at"] = sell_at
    if sell_min_days is not None:
        out["sell_min_days"] = sell_min_days
    if trim_to_kelly is True:
        out["trim_to_kelly"] = True
    if min_move is not None:
        out["min_move"] = min_move
    if rebalance_min_days_to_maturity is not None:
        out["rebalance_min_days_to_maturity"] = rebalance_min_days_to_maturity
    return out

# ─── Data structures ──────────────────────────────────────────────────────────

def _carried_forward(values: Any) -> np.ndarray:
    """
    A float array with every NaN after a number replaced by the last number before it.

    NaNs before the first number stay NaN. LegQuotes stores its samples this
    way, so a leg with no usable quote on some day counts at its last usable
    one.

    Args:
        values: A sequence of floats (NaN for no usable ask).

    Returns:
        np.ndarray: A new float array of the same length.
    """
    array = np.array(values, dtype=float)
    if array.size:
        known = ~np.isnan(array)
        # The index of the last number at or before each position
        last = np.maximum.accumulate(np.where(known, np.arange(array.size), 0))
        array = np.where(np.logical_or.accumulate(known), array[last], np.nan)
    return array


def _cut_levels(levels: list, cap: int) -> list[list[float]]:
    """
    Keep the best bids, in order, until they add up to `cap` contracts.

    The last bid kept is cut short if needed. Used so a sale or a modeled
    order book can never take more than the volume cap allows.

    Args:
        levels (list): [[price, contracts], ...], best (highest) first.
        cap (int): The most contracts kept; 0 keeps none.

    Returns:
        list[list[float]]: New [price, contracts] levels.
    """
    out: list[list[float]] = []
    left = float(cap)
    for price, size in levels:
        if left <= 0:
            break
        take = min(float(size), left)
        if take > 0:
            out.append([price, take])
        left -= take
    return out


class LegQuotes:
    """
    One market's asks over the days a backtest trade in it can be open.

    The backtest values each open leg at the ask of the side it holds. This
    holds one market's asks, from candles already fetched (_leg_quotes
    builds it), sampled two ways:
      * day-end, one per UTC day: the equity curve reads these
        (_open_value_path);
      * checkpoint, one per weekly entry checkpoint: Pass 2 sizes on these
        (_leg_mark).
    Each sample is the latest usable ask (_usable_ask) at or before that
    moment, kept with no age limit; from settlement on it is the payout (1.0
    or 0.0), and before the first usable ask it is NaN, read as the price
    the leg paid. Past the arrays' end it reads the payout (or the last
    day-end sample when the payout is unknown).

    For selling a position early (_simulate_at_discount's sell_at), it also
    holds each side's BID at every checkpoint and whether the market had paid
    out by then. A bid is what selling one contract of that side would
    fetch: the YES bid is 1 − the NO ask and the NO bid is 1 − the YES ask,
    read from the latest candle at or before the checkpoint only when that
    candle ended at most one candle period before it and the opposite ask is
    usable. Unlike the asks, bids are NOT carried forward: an old or missing
    quote means no bid (NaN), and a leg with no bid cannot be sold.

    The sell rule also checks a position on the days before a sale
    (TAKE_PROFIT_HOLD_DAYS), so it holds, for every day from first_day, each
    side's bid at that day's check and whether the market had paid out by
    then. A day's check is at the moment of the next checkpoint (on or after
    that day) less whole days — 24 hours apart, the check on a checkpoint's
    date being the checkpoint itself — and reads the latest candle that ended
    in the 24 hours before it, that day's last quote. These bids are not
    carried forward either.

    For trading through a modeled order book it also holds the market's
    24-hour traded volume at every checkpoint and at every day's check, and
    the depth model (one object shared by every market). From them book_at
    builds a checkpoint's synthetic book for a buy, and sale_ladder the bids
    a sale walks at a checkpoint or at one of the daily checks before it.

    A plain __slots__ class, not a dataclass, so astuple does not walk into
    it and a copy is the object itself. Two built from the same candles
    compare equal and share a `fingerprint` (read by dashboard._list_key).
    The arrays are read-only.

    Attributes:
        ticker (str): The market's ticker.
        first_day (date): The first day with a day-end sample.
        yes_days (np.ndarray): Day-end YES asks, one per day from first_day.
        no_days (np.ndarray): Day-end NO asks, the same days.
        first_checkpoint (date): The first entry checkpoint date on or after
            first_day; every later one is a whole number of weeks after it.
        yes_checkpoints (np.ndarray): YES asks at each checkpoint.
        no_checkpoints (np.ndarray): NO asks at each checkpoint.
        paid_yes (float): What a YES contract pays: 1.0 or 0.0, NaN when the
            result or the settlement time is unknown.
        paid_no (float): What a NO contract pays (1 - paid_yes, NaN alike).
        yes_bid_checkpoints (np.ndarray): YES bids at each checkpoint (NaN:
            no fresh bid); never carried forward.
        no_bid_checkpoints (np.ndarray): NO bids at each checkpoint, alike.
        paid_checkpoints (np.ndarray): Whether the market had paid out (a
            known payout, at or before the checkpoint) at each checkpoint.
        yes_bid_daily (np.ndarray): YES bids at each day's check, one per day
            from first_day (NaN: no quote in the 24 hours before it); never
            carried forward.
        no_bid_daily (np.ndarray): NO bids at each day's check, alike.
        paid_daily (np.ndarray): Whether the market had paid out by each
            day's check.
        volume_checkpoints (np.ndarray): Contracts traded in the 24 hours up
            to each checkpoint (depth_model.volume_24h; NaN: no volume data).
        volume_daily (np.ndarray): Contracts traded in the 24 hours up to
            each day's check, one per day from first_day, alike.
        depth (DepthModel | None): The depth model the synthetic books come
            from; None means every trade fills at the top of the book.
        moved_checkpoints (np.ndarray): For each checkpoint, the "moved_ts"
            of the candle it reads (the latest at or before it): the end of
            the latest hour in which the market traded or either side's
            quote changed (_project_candles). int64; -1 where there is no
            such candle or it carries no moved_ts.
        stale_max_age (float | None): The run's stale-quote limit, in
            seconds (config.BACKTEST_STALE_QUOTE_MAX_AGE_SECONDS or the run's
            override): _quote_is_fresh reads a checkpoint's quote as fresh
            only when it moved at most this long before the checkpoint. None
            (every hand-built quote, and a run with the check off) checks
            nothing.
        volume_ahead_checkpoints (np.ndarray): For each checkpoint, the
            contracts traded in the market over the window after it
            (BACKTEST_VOLUME_SHARE_WINDOW_SECONDS: candles ending in
            (checkpoint, checkpoint + window]); NaN when a candle in that
            window carries no readable volume (or for a hand-built quote).
        volume_share (float | None): The run's volume cap, the share of that
            volume a buy or a sale at the checkpoint may take
            (config.BACKTEST_MAX_VOLUME_SHARE or the run's override); None
            (every hand-built quote, and a run with the cap off) caps nothing.
        fingerprint (str): A hex digest of everything above; two LegQuotes
            that compare equal share it.
    """

    __slots__ = ("ticker", "first_day", "yes_days", "no_days", "first_checkpoint",
                 "yes_checkpoints", "no_checkpoints", "paid_yes", "paid_no",
                 "yes_bid_checkpoints", "no_bid_checkpoints", "paid_checkpoints",
                 "yes_bid_daily", "no_bid_daily", "paid_daily",
                 "volume_checkpoints", "volume_daily", "depth", "moved_checkpoints",
                 "stale_max_age", "volume_ahead_checkpoints", "volume_share",
                 "fingerprint")

    def __init__(self, ticker: str, first_day: date, yes_days: np.ndarray, no_days: np.ndarray,
                 first_checkpoint: date, yes_checkpoints: np.ndarray,
                 no_checkpoints: np.ndarray, paid_yes: float, paid_no: float,
                 yes_bid_checkpoints: np.ndarray | None = None,
                 no_bid_checkpoints: np.ndarray | None = None,
                 paid_checkpoints: np.ndarray | None = None,
                 yes_bid_daily: np.ndarray | None = None,
                 no_bid_daily: np.ndarray | None = None,
                 paid_daily: np.ndarray | None = None,
                 volume_checkpoints: np.ndarray | None = None,
                 volume_daily: np.ndarray | None = None,
                 depth: DepthModel | None = None,
                 moved_checkpoints: np.ndarray | None = None,
                 stale_max_age: float | None = None,
                 volume_ahead_checkpoints: np.ndarray | None = None,
                 volume_share: float | None = None) -> None:
        """
        Store one market's samples, made read-only, and their fingerprint.

        Each ask array is carried forward first: a NaN after a usable sample
        takes that sample's value, so a side reads NaN only before its first
        usable ask, whoever built the arrays (_leg_quotes already builds them
        so). The bid arrays, checkpoint and daily, are stored as given — a bid
        is never carried forward.

        Args:
            ticker (str): The market's ticker.
            first_day (date): The day of yes_days[0] and no_days[0].
            yes_days (np.ndarray): Day-end YES asks (NaN: no usable ask).
            no_days (np.ndarray): Day-end NO asks, the same days.
            first_checkpoint (date): The date of yes_checkpoints[0].
            yes_checkpoints (np.ndarray): YES asks at weekly checkpoints.
            no_checkpoints (np.ndarray): NO asks at the same checkpoints.
            paid_yes (float): A YES contract's payout, NaN when unknown.
            paid_no (float): A NO contract's payout, NaN when unknown.
            yes_bid_checkpoints (np.ndarray | None): YES bids at the same
                checkpoints (NaN: none). None (a hand-built quote) reads as
                no bid at any checkpoint.
            no_bid_checkpoints (np.ndarray | None): NO bids, alike.
            paid_checkpoints (np.ndarray | None): Whether the market had paid
                out by each checkpoint. None reads as never.
            yes_bid_daily (np.ndarray | None): YES bids at each day's check,
                one per day from first_day (NaN: none). None (a hand-built
                quote) reads as no bid on any day.
            no_bid_daily (np.ndarray | None): NO bids at each day's check, alike.
            paid_daily (np.ndarray | None): Whether the market had paid out by
                each day's check. None reads as never.
            volume_checkpoints (np.ndarray | None): 24-hour volume at each
                checkpoint (NaN: none). None reads as no volume data.
            volume_daily (np.ndarray | None): 24-hour volume at each day's
                check, one per day from first_day (NaN: none). None reads as
                no volume data.
            depth (DepthModel | None): The depth model; None for none.
            moved_checkpoints (np.ndarray | None): Each checkpoint's moved_ts
                (-1: none). None (a hand-built quote) reads as none at every
                checkpoint.
            stale_max_age (float | None): The stale-quote limit in seconds;
                None for no check.
            volume_ahead_checkpoints (np.ndarray | None): The volume traded
                in the window after each checkpoint (NaN: unreadable). None
                (a hand-built quote) reads as unreadable everywhere.
            volume_share (float | None): The volume cap's share; None for no cap.
        """
        self.ticker = ticker
        self.first_day = first_day
        self.first_checkpoint = first_checkpoint
        # Adding 0.0 turns -0.0 into 0.0, so equal payouts give one fingerprint
        self.paid_yes = float(paid_yes) + 0.0
        self.paid_no = float(paid_no) + 0.0
        digest = hashlib.blake2b(digest_size=16)
        digest.update(repr((ticker, first_day.isoformat(), first_checkpoint.isoformat(),
                            self.paid_yes, self.paid_no)).encode("utf-8"))
        for name, values in (("yes_days", yes_days), ("no_days", no_days),
                             ("yes_checkpoints", yes_checkpoints),
                             ("no_checkpoints", no_checkpoints)):
            array = _carried_forward(values)
            array.setflags(write=False)
            setattr(self, name, array)
            # One spelling of NaN and of zero, so arrays that compare equal
            # (NaN equal to NaN) hash alike; the length keeps two arrays apart
            canonical = np.where(np.isnan(array), np.nan, array + 0.0)
            digest.update(len(array).to_bytes(8, "little"))
            digest.update(canonical.tobytes())
        # The bids, as given (never carried forward), and the paid-out
        # markers; missing ones read as no bid and never paid
        count = len(self.yes_checkpoints)
        for name, values in (("yes_bid_checkpoints", yes_bid_checkpoints),
                             ("no_bid_checkpoints", no_bid_checkpoints)):
            array = (np.full(count, np.nan) if values is None
                     else np.array(values, dtype=float))
            array.setflags(write=False)
            setattr(self, name, array)
            canonical = np.where(np.isnan(array), np.nan, array + 0.0)
            digest.update(len(array).to_bytes(8, "little"))
            digest.update(canonical.tobytes())
        paid = (np.zeros(count, dtype=bool) if paid_checkpoints is None
                else np.array(paid_checkpoints, dtype=bool))
        paid.setflags(write=False)
        self.paid_checkpoints = paid
        digest.update(len(paid).to_bytes(8, "little"))
        digest.update(paid.tobytes())
        # The sell rule's daily checks (TAKE_PROFIT_HOLD_DAYS): one per day
        # from first_day, each side's bid at that day's check and whether the
        # market had paid out by then. The old checkpoint arrays above only
        # cover Mondays; a sale needs a price for each of the days before
        # its Monday too (a leg already paid out counts at its payout). A
        # hand-built quote has none: no bid, never paid. Like every array
        # here they go into the fingerprint, so two quotes that differ in any
        # stored number never share one (dashboard._list_key shares a page
        # chunk between trade lists whose quotes' fingerprints match)
        days = len(self.yes_days)
        for name, values in (("yes_bid_daily", yes_bid_daily),
                             ("no_bid_daily", no_bid_daily)):
            array = (np.full(days, np.nan) if values is None
                     else np.array(values, dtype=float))
            array.setflags(write=False)
            setattr(self, name, array)
            canonical = np.where(np.isnan(array), np.nan, array + 0.0)
            digest.update(len(array).to_bytes(8, "little"))
            digest.update(canonical.tobytes())
        paid = (np.zeros(days, dtype=bool) if paid_daily is None
                else np.array(paid_daily, dtype=bool))
        paid.setflags(write=False)
        self.paid_daily = paid
        digest.update(len(paid).to_bytes(8, "little"))
        digest.update(paid.tobytes())
        # The volume, at each checkpoint and at each day's check, as given;
        # missing reads as no volume data
        for name, values, size in (("volume_checkpoints", volume_checkpoints, count),
                                   ("volume_daily", volume_daily, days)):
            volume = (np.full(size, np.nan) if values is None
                      else np.array(values, dtype=float))
            volume.setflags(write=False)
            setattr(self, name, volume)
            canonical = np.where(np.isnan(volume), np.nan, volume + 0.0)
            digest.update(len(volume).to_bytes(8, "little"))
            digest.update(canonical.tobytes())
        # The model's digest names its table, so equal models fingerprint alike
        self.depth = depth
        digest.update((depth.digest if depth is not None else "none").encode("utf-8"))
        # When each checkpoint's quote last moved, and the run's limit on how
        # long ago that may be: both decide which Mondays can trade, so two
        # quotes differing in either never share a fingerprint
        moved = (np.full(count, -1, dtype=np.int64) if moved_checkpoints is None
                 else np.array(moved_checkpoints, dtype=np.int64))
        moved.setflags(write=False)
        self.moved_checkpoints = moved
        digest.update(len(moved).to_bytes(8, "little"))
        digest.update(moved.tobytes())
        # As a float, so 86_400 and 86_400.0 (equal) fingerprint alike
        self.stale_max_age = None if stale_max_age is None else float(stale_max_age)
        digest.update(repr(self.stale_max_age).encode("utf-8"))
        # The volume traded after each checkpoint, and the share of it a buy
        # or a sale may take: both decide what can trade
        ahead = (np.full(count, np.nan) if volume_ahead_checkpoints is None
                 else np.array(volume_ahead_checkpoints, dtype=float))
        ahead.setflags(write=False)
        self.volume_ahead_checkpoints = ahead
        canonical = np.where(np.isnan(ahead), np.nan, ahead + 0.0)
        digest.update(len(ahead).to_bytes(8, "little"))
        digest.update(canonical.tobytes())
        self.volume_share = None if volume_share is None else float(volume_share)
        digest.update(repr(self.volume_share).encode("utf-8"))
        self.fingerprint = digest.hexdigest()

    def __reduce__(self) -> tuple:
        """
        Rebuild from the samples when pickled (a dashboard worker process receives it so).

        Re-running __init__ gives the same read-only arrays and fingerprint:
        carrying the asks forward again changes nothing, and the bids,
        volumes and moved times are stored as given. The depth model travels with it, so a
        worker buys and sells through the same books.

        Returns:
            tuple: (LegQuotes, its constructor arguments).
        """
        return (LegQuotes, (self.ticker, self.first_day, self.yes_days, self.no_days,
                            self.first_checkpoint, self.yes_checkpoints, self.no_checkpoints,
                            self.paid_yes, self.paid_no, self.yes_bid_checkpoints,
                            self.no_bid_checkpoints, self.paid_checkpoints,
                            self.yes_bid_daily, self.no_bid_daily, self.paid_daily,
                            self.volume_checkpoints, self.volume_daily, self.depth,
                            self.moved_checkpoints, self.stale_max_age,
                            self.volume_ahead_checkpoints, self.volume_share))

    def __copy__(self) -> "LegQuotes":
        """Return this object: it is read-only, and trades share one per market."""
        return self

    def __deepcopy__(self, memo: dict) -> "LegQuotes":
        """
        Return this object (dataclasses.astuple deep-copies every field).

        Args:
            memo (dict): copy.deepcopy's memo, unused.

        Returns:
            LegQuotes: self.
        """
        return self

    def __eq__(self, other: object) -> bool:
        """
        Compare two markets' samples by value, NaN equal to NaN.

        Args:
            other (object): Anything.

        Returns:
            bool: True when every attribute matches; NotImplemented for a
                non-LegQuotes.
        """
        if not isinstance(other, LegQuotes):
            return NotImplemented

        def same(a: float, b: float) -> bool:
            """Whether two payouts are equal, NaN counting as equal to NaN."""
            return a == b or (a != a and b != b)

        def model(quotes: "LegQuotes") -> str | None:
            """The depth model's digest, or None for no model."""
            return None if quotes.depth is None else quotes.depth.digest

        return (self.ticker == other.ticker and self.first_day == other.first_day
                and self.first_checkpoint == other.first_checkpoint
                and same(self.paid_yes, other.paid_yes) and same(self.paid_no, other.paid_no)
                and all(np.array_equal(getattr(self, name), getattr(other, name), equal_nan=True)
                        for name in ("yes_days", "no_days", "yes_checkpoints",
                                     "no_checkpoints", "yes_bid_checkpoints",
                                     "no_bid_checkpoints", "yes_bid_daily",
                                     "no_bid_daily", "volume_checkpoints",
                                     "volume_daily"))
                and np.array_equal(self.paid_checkpoints, other.paid_checkpoints)
                and np.array_equal(self.paid_daily, other.paid_daily)
                and np.array_equal(self.moved_checkpoints, other.moved_checkpoints)
                and self.stale_max_age == other.stale_max_age
                and np.array_equal(self.volume_ahead_checkpoints,
                                   other.volume_ahead_checkpoints, equal_nan=True)
                and self.volume_share == other.volume_share
                and model(self) == model(other))

    def __hash__(self) -> int:
        """Hash on the ticker and first day, which equal objects share."""
        return hash((self.ticker, self.first_day))

    def __repr__(self) -> str:
        """Name the market and its first day, not the arrays."""
        return f"LegQuotes({self.ticker!r}, from {self.first_day.isoformat()})"

    def _side(self, side: str) -> tuple[np.ndarray, np.ndarray, float]:
        """
        Pick one side's day-end samples, checkpoint samples and final value.

        The final value is what a lookup past the end of the arrays reads:
        the side's payout, or, when the payout is unknown, its last day-end
        sample (the last usable ask it had; NaN when it never had one).

        Args:
            side (str): "yes" or "no" (scanner.leg_sides).

        Returns:
            tuple: (day-end samples, checkpoint samples, final value).

        Raises:
            ValueError: For any other side.
        """
        if side == "yes":
            days, checkpoints, paid = self.yes_days, self.yes_checkpoints, self.paid_yes
        elif side == "no":
            days, checkpoints, paid = self.no_days, self.no_checkpoints, self.paid_no
        else:
            raise ValueError(f"side must be 'yes' or 'no', got {side!r}")
        if paid != paid and len(days):
            # An unknown payout: past the samples the last usable ask stands
            paid = float(days[-1])
        return days, checkpoints, paid

    def at_checkpoint(self, day: date, side: str, entry_price: float) -> float:
        """
        One contract's value at the entry checkpoint on `day`.

        Args:
            day (date): A checkpoint date on this market's weekly grid.
            side (str): The side the leg holds, "yes" or "no".
            entry_price (float): The price the leg paid, returned when the
                side has had no usable ask yet.

        Returns:
            float: The side's latest usable ask at the checkpoint, the payout
                once the market has paid out, or entry_price.

        Raises:
            ValueError: For a day before first_checkpoint or not a whole
                number of weeks after it — a schedule other than the one the
                samples were taken on — or for an unknown side.
        """
        _days, checkpoints, final = self._side(side)
        offset = (day - self.first_checkpoint).days
        if offset < 0 or offset % 7:
            raise ValueError(
                f"{day} is not an entry checkpoint of {self.ticker}'s quotes "
                f"(weekly from {self.first_checkpoint})")
        index = offset // 7
        value = checkpoints[index] if index < len(checkpoints) else final
        # NaN (no usable ask yet, and no payout) values the leg at entry
        return entry_price if value != value else float(value)

    def _checkpoint_index(self, day: date) -> int:
        """
        The index of the checkpoint on `day` in the weekly checkpoint arrays.

        Args:
            day (date): A checkpoint date on this market's weekly grid.

        Returns:
            int: Weeks since first_checkpoint (may be past the arrays' end).

        Raises:
            ValueError: For a day before first_checkpoint or not a whole
                number of weeks after it.
        """
        offset = (day - self.first_checkpoint).days
        if offset < 0 or offset % 7:
            raise ValueError(
                f"{day} is not an entry checkpoint of {self.ticker}'s quotes "
                f"(weekly from {self.first_checkpoint})")
        return offset // 7

    @staticmethod
    def _days_back(days_back: Any) -> int:
        """
        Check how many days before a checkpoint a lookup asks about.

        Args:
            days_back (Any): 0 for the checkpoint itself, or 1 to
                _HOLD_DAYS_MAX - 1 for a daily check before it.

        Returns:
            int: days_back, as a builtin int.

        Raises:
            ValueError: For a bool, a number that is not whole, or one
                outside 0 to _HOLD_DAYS_MAX - 1.
        """
        if (isinstance(days_back, (bool, np.bool_)) or not isinstance(days_back, numbers.Integral)
                or not 0 <= days_back < _HOLD_DAYS_MAX):
            raise ValueError(f"days_back must be a whole number from 0 to "
                             f"{_HOLD_DAYS_MAX - 1}, got {days_back!r}")
        return int(days_back)

    def _day_index(self, day: date, back: int) -> int:
        """
        The index, in the daily bid arrays, of the check `back` days before the checkpoint on `day`.

        Args:
            day (date): A checkpoint date on this market's weekly grid.
            back (int): A checked number of days back (_days_back), 1 or more.

        Returns:
            int: Days from first_day to that check (negative before
                first_day; may be past the arrays' end).

        Raises:
            ValueError: For a day off the weekly checkpoint grid.
        """
        self._checkpoint_index(day)
        return (day - self.first_day).days - back

    def paid_at_checkpoint(self, day: date, days_back: int = 0) -> bool:
        """
        Whether the market had paid out, with a known payout, by the checkpoint on `day` (or a check before it).

        Args:
            day (date): A checkpoint date on this market's weekly grid.
            days_back (int): 0 (the default) for the checkpoint itself; 1 to
                _HOLD_DAYS_MAX - 1 for the daily check that many days before
                it.

        Returns:
            bool: The marker; past the arrays' end (after the market's
                settlement date), True exactly when the payout is known; for
                a check before first_day, False.

        Raises:
            ValueError: For a day off the weekly checkpoint grid, or a bad
                days_back.
        """
        back = self._days_back(days_back)
        if back:
            index, paid = self._day_index(day, back), self.paid_daily
        else:
            index, paid = self._checkpoint_index(day), self.paid_checkpoints
        if index < 0:
            return False
        if index < len(paid):
            return bool(paid[index])
        return self.paid_yes == self.paid_yes

    def bid_at_checkpoint(self, day: date, side: str, days_back: int = 0) -> float:
        """
        What selling one contract of `side` would fetch at the checkpoint on `day` (or a check before it).

        Args:
            day (date): A checkpoint date on this market's weekly grid.
            side (str): The side held, "yes" or "no".
            days_back (int): 0 (the default) for the checkpoint itself; 1 to
                _HOLD_DAYS_MAX - 1 for the daily check that many days before
                it.

        Returns:
            float: At the checkpoint, the side's fresh bid (from a candle
                within one candle period of it); at an earlier check, the bid
                from the last quote in the 24 hours before that check. NaN
                when there is none (no such candle, an unusable opposite ask,
                before first_day, or past the arrays' end).

        Raises:
            ValueError: For a day off the weekly checkpoint grid, an unknown
                side or a bad days_back.
        """
        if side == "yes":
            bids, daily = self.yes_bid_checkpoints, self.yes_bid_daily
        elif side == "no":
            bids, daily = self.no_bid_checkpoints, self.no_bid_daily
        else:
            raise ValueError(f"side must be 'yes' or 'no', got {side!r}")
        back = self._days_back(days_back)
        if back:
            index, bids = self._day_index(day, back), daily
        else:
            index = self._checkpoint_index(day)
        return float(bids[index]) if 0 <= index < len(bids) else float("nan")

    def _volume_at(self, day: date, days_back: int = 0) -> float | None:
        """
        The 24-hour volume behind the checkpoint on `day` (or a check before it), when a book can be built there.

        Args:
            day (date): A checkpoint date.
            days_back (int): 0 (the default) for the checkpoint itself; 1 to
                _HOLD_DAYS_MAX - 1 for the daily check that many days before
                it.

        Returns:
            float | None: The volume; None when there is no depth model, the
                day is not one of this market's checkpoints, the check falls
                outside the samples, or the volume is unknown there.

        Raises:
            ValueError: For a bad days_back.
        """
        back = self._days_back(days_back)
        if self.depth is None:
            return None
        offset = (day - self.first_checkpoint).days
        if offset < 0 or offset % 7:
            return None
        if back:
            # The daily check `back` days before the checkpoint
            index, volumes = (day - self.first_day).days - back, self.volume_daily
        else:
            index, volumes = offset // 7, self.volume_checkpoints
        if not 0 <= index < len(volumes):
            return None
        volume = float(volumes[index])
        return None if volume != volume else volume

    def has_book_at(self, day: date) -> bool:
        """
        Whether book_at can build this market's book at the checkpoint on `day`.

        Args:
            day (date): A checkpoint date.

        Returns:
            bool: True when there is a depth model and a volume there.
        """
        return self._volume_at(day) is not None

    def book_at(self, day: date, yes_ask: float, yes_bid: float) -> dict | None:
        """
        This market's synthetic order book at the checkpoint on `day`, anchored at these prices.

        Built by depth_model.book from the depth model and the market's 24-hour
        volume there, in scanner._fetch_orderbook's shape, so the live
        enrichment can walk it.

        Args:
            day (date): A checkpoint date.
            yes_ask (float): The market's YES ask then, where the NO bids start.
            yes_bid (float): Its YES bid then (1 - its NO ask), where the YES bids start.

        Returns:
            dict | None: {"yes": YES bids, "no": NO bids}; None when there is no
                model, the day is not one of its checkpoints, or the volume is
                unknown there.
        """
        volume = self._volume_at(day)
        if volume is None:
            return None
        return _synthetic_book(self.depth, yes_ask, yes_bid, volume)

    def volume_cap_at(self, day: date) -> int | None:
        """
        The most contracts a buy or a sale in this market may take at the checkpoint on `day`, under the volume cap.

        floor(volume_share x the contracts traded in the window after the
        checkpoint), rounded to six decimals first so float noise never costs
        a contract. It reads the window AFTER the checkpoint, which a live
        run cannot see; it only ever makes a trade smaller.

        Args:
            day (date): A checkpoint date.

        Returns:
            int | None: The cap (0: no trade); None when there is no cap: the
                cap is off, the volume ahead is unreadable (NaN), or the day
                is not one of these quotes' checkpoints.
        """
        if self.volume_share is None:
            return None
        offset = (day - self.first_checkpoint).days
        if offset < 0 or offset % 7 or offset // 7 >= len(self.volume_ahead_checkpoints):
            return None
        volume = float(self.volume_ahead_checkpoints[offset // 7])
        if volume != volume:
            return None
        return math.floor(round(self.volume_share * volume, 6))

    def volume_ahead_at(self, day: date) -> float | None:
        """
        The contracts this market traded in the window after the checkpoint on `day`.

        Report only (a trade's BacktestTrade.next_day_volume_share): nothing decides
        on it, and it reads no switch.

        Args:
            day (date): A checkpoint date.

        Returns:
            float | None: The volume ahead; None when it is unreadable (NaN)
                or the day is not one of these quotes' checkpoints.
        """
        offset = (day - self.first_checkpoint).days
        if offset < 0 or offset % 7 or offset // 7 >= len(self.volume_ahead_checkpoints):
            return None
        volume = float(self.volume_ahead_checkpoints[offset // 7])
        return None if volume != volume else volume

    def quote_age_at(self, day: date) -> float | None:
        """
        How many hours before the checkpoint on `day` this market last traded or moved its quote.

        Report only (a trade's BacktestTrade.quote_age_hours_a/_b): the
        checkpoint instant less the moved_ts of the candle the checkpoint
        reads, in hours. Nothing decides on it; the stale-quote check
        (_quote_is_fresh) reads the same moved time on its own.

        Args:
            day (date): A checkpoint date.

        Returns:
            float | None: The age in hours; None when the candle carries no
                moved time or the day is not one of these quotes' checkpoints.
        """
        offset = (day - self.first_checkpoint).days
        if offset < 0 or offset % 7 or offset // 7 >= len(self.moved_checkpoints):
            return None
        moved = int(self.moved_checkpoints[offset // 7])
        if moved < 0:
            return None
        return (_checkpoint_epoch(SCHEDULED_RUN, day) - moved) / 3600.0

    def sale_ladder(self, day: date, best_bid: float,
                    days_back: int = 0, *, volume_cap: bool = True) -> list[list[float]] | None:
        """
        The bids a sale into this market would walk at the checkpoint on `day` (or a check before it).

        Built by depth_model.bid_ladder from the depth model and the market's
        24-hour volume there, starting at best_bid: the bid of the side sold
        at that check, which the caller reads. The sell rule's daily checks
        (TAKE_PROFIT_HOLD_DAYS) read the volume of the 24 hours before each
        check (volume_daily); the checkpoint reads its own
        (volume_checkpoints).

        Args:
            day (date): A checkpoint date.
            best_bid (float): The side's bid at that check.
            days_back (int): 0 (the default) for the checkpoint itself; 1 to
                _HOLD_DAYS_MAX - 1 for the daily check that many days before
                it.

        Returns:
            list[list[float]] | None: [[price, contracts], ...], best first;
                empty when the model puts no contracts near that bid. None
                when the model cannot say: no model, no volume data there,
                or a bid the model has no ladders for (below 1c or above
                99c, depth_model.can_start_at). The sale then takes that one
                bid, in any size. At the checkpoint itself (days_back 0),
                with the volume cap (volume_cap_at), the ladder is cut to
                that many contracts, and with no modeled ladder it is that
                one bid holding that many: a sale larger than the cap cannot
                be made there.

        Raises:
            ValueError: For a bad days_back.
        """
        volume = self._volume_at(day, days_back)
        ladder = (None if volume is None or not can_start_at(best_bid)
                  else bid_ladder(self.depth, best_bid, volume))
        cap = self.volume_cap_at(day) if volume_cap and self._days_back(days_back) == 0 else None
        if cap is None:
            return ladder
        return _cut_levels([[best_bid, math.inf]] if ladder is None else ladder, cap)

    def day_values(self, first: date, last: date, side: str, entry_price: float) -> np.ndarray:
        """
        One contract's value at the end of each day from `first` to `last`.

        Args:
            first (date): The first day (inclusive).
            last (date): The last day (inclusive); before `first` gives [].
            side (str): The side the leg holds, "yes" or "no".
            entry_price (float): The price the leg paid, used for a day before
                the side's first usable ask (before first_day too).

        Returns:
            np.ndarray: One float per day: that side's latest usable ask at the
                day's end, the payout once the market has paid out, or
                entry_price.

        Raises:
            ValueError: For an unknown side.
        """
        days, _checkpoints, final = self._side(side)
        count = (last - first).days + 1
        if count <= 0:
            return np.empty(0)
        start = (first - self.first_day).days
        # Past the end of the samples: the payout (or the last usable ask)
        out = np.full(count, final)
        lo, hi = max(start, 0), min(start + count, len(days))
        if hi > lo:
            out[lo - start:hi - start] = days[lo:hi]
        if start < 0:
            # Before the first sample there is no quote
            out[:min(-start, count)] = np.nan
        return np.where(np.isnan(out), entry_price, out)


@dataclass
class BacktestTrade:
    """
    Complete record of a single simulated pair trade from the backtest.

    Captures both the trade setup (entry prices, sizing, pair metadata) and the
    final outcome (settlement results, P&L, slippage) for use in performance analysis
    and dashboard generation. Which side each leg bought comes from pair_type
    (scanner.leg_sides). The backtest simulates time-series pairs only, which
    buy YES on market A (the earlier-closing contract) and NO on market B
    (the later one).

    Attributes:
        pair_type (str): Always "time_series", the only pair type the
            backtest simulates. No choice reads it any more; it is carried
            because the helpers that give each leg its side, price and
            payout take a pair type (scanner.leg_sides and leg_prices,
            which the live bot also calls, and this module's
            _settlement_receipt and _leg_prices_for, which follow them), and
            the dashboard reads it from saved results.
        ticker_a (str): Kalshi ticker of market A — the earlier-closing
            contract, YES bought.
        ticker_b (str): Kalshi ticker of market B — the later-closing
            contract, NO bought.
        title_a (str): Display title of market A.
        title_b (str): Display title of market B.
        category (str): Human-readable market category inferred from event_ticker prefix
            (e.g. "Crypto", "Sports", "Politics"); a guess for reports, not
            Kalshi's own listing (kalshi_category).
        entry_date (date): The Monday the trade was entered. The entry
            prices (entry_pA..entry_nB), the tickers and event_ticker all
            come from that Monday.
        exit_date (date): The date the later-settling market resolved; marks when cash returned.
        entry_pA (float): YES ask price of market A at entry (the candle
            quote, the top of the book). Range: [0.01, 0.99]. The quote of the
            market-A leg.
        entry_pB (float): YES ask price of market B at entry. Range: [0.01, 0.99].
            Not traded: with the other three entry quotes it gives the mid
            spread the profit model reads (config.time_series_mid_spread).
        entry_nA (float): NO ask price of market A at entry (≈ 1 − yes_bid_A).
            Range: [0.01, 0.99]. Not traded: it gives market A's YES bid in
            the mid spread.
        entry_nB (float): NO ask price of market B at entry (≈ 1 − yes_bid_B).
            Range: [0.01, 0.99]. The quote of the market-B leg.
        n (int): Number of contracts bought on each leg (x = y = n). Always >= 1.
            Both legs are always the same size.
        total_cost (float): Dollar cost of the contracts: n times the two
            prices paid (_paid_prices: fill_price_a and fill_price_b, or the
            leg quotes for a trade built without them). Excludes taker fees
            (see fees).
        fees (float): Exact ceiling-rounded taker fee for both legs at the
            prices paid, charged at entry.
        outcome_a (str): Settlement result of market A — "yes" or "no".
        outcome_b (str): Settlement result of market B — "yes" or "no".
        actual_payoff (float): Gross dollar value received at settlement: $1 per
            contract for each leg whose market resolved to the side it bought
            (see _settlement_receipt for the table). Fees and entry
            cost are NOT deducted here — they are accounted in profit.
        profit (float): actual_payoff − total_cost − fees. Negative only in
            the in-between cell (A=NO, B=YES); both win cells (A=YES, B=YES
            and A=NO, B=NO) realize exactly expected_payoff.
        profit_ratio (float): profit / (total_cost + fees). Return on the cash
            actually invested.
        monthly_profit_ratio (float): Realized profit_ratio scaled to 30 days:
            profit_ratio * 30 / holding_days. Reporting only — trades are
            ranked on an expected ratio computed at entry, which never reads
            how the markets settled (though its horizon ends at whichever
            leg actually closed last).
        kelly_fraction (float): Capped Kelly fraction used for sizing (on an
            add-on, the share of the portfolio value held_pair_fraction
            allowed); <= the size cap it was simulated under —
            config.BUDGET_FRACTION unless a size-cap sweep (CapSweep)
            simulated another.
        expected_payoff (float): NET profit in a win scenario after exact fees:
            n * (1 − price_a − price_b) − fees on the prices paid: the profit
            realized in either win cell, while the in-between cell loses
            total_cost + fees instead. Always > 0 for recorded trades.
        slippage (float): profit − expected_payoff: zero in both win cells
            and negative in the loss cell — there is no positive-slippage cell.
        holding_days (int): Calendar days between entry_date and exit_date. Always >= 1.
        balance_at_entry (float): Portfolio value in dollars at the entry
            checkpoint, after that day's pay-outs and before its trades: the
            cash plus every open trade at market (_open_value: each leg at the
            ask of the side it holds, at its payout once paid out; a trade
            with no quotes at its cost). The Kelly share is taken of it; the
            trade can cost less when the cash left was smaller. It is taken at
            the checkpoint, so it equals no day-end row of the equity curve
            exactly.
        deadline_gap_days (int | None): Calendar days between the two legs'
            deadlines — their close_times for a cross-event pair, their two
            STATED deadlines for a same-event ladder (DR-73), which is also
            what ordered its legs. Carried out of _find_entry (which selected
            the price tier and applied the MAX_DEADLINE_GAP_DAYS cutoff on
            exactly this number) rather than recomputed, so the number
            reported is always the one the pair was tiered on — for a ladder
            the two quantities routinely disagree (measured on a 1,506-market
            archive corpus: 101 of 408 ladder pairs have a ZERO-day close gap,
            37 of them closing at the identical instant, while every stated
            gap is in [1, 30]). None for any trade constructed without it
            (test fixtures). Reporting only — nothing sizes, prices or settles
            on this field.
        event_ticker (str): Event ticker of market A as traded (the earlier
            contract, as _find_entry ordered the legs), "" when the record
            carried none. The key a report groups trades by to measure how
            much of a run's P&L one event contributed. Reporting only.
        same_event_ladder (bool): True for a time_series trade whose two legs
            share one NON-EMPTY event ticker — a same-event deadline ladder
            (DR-73), which _extract_pairs only ever proposes while the ladder
            switch is on. False for a cross-event pair, and when either leg's
            event ticker is missing, since an unknown event cannot be shown
            to be one event. Reporting only — it lets a report separate the
            ladder and cross-event populations, which price and settle
            identically here.
        subtitle_a (str): Market A's outcome label ("" when absent).
        subtitle_b (str): Market B's outcome label ("" when absent).
        close_date_a (date | None): The date market A closed for trading:
            its scheduled close (the close a live run saw) when the
            scheduled close is on and its series' rule fits the market
            (_maturity_close), else its realized close.
        close_date_b (date | None): The same for market B.
        settled_date_a (date | None): The date market A settled.
        settled_date_b (date | None): The date market B settled. All six are
            read by the dashboard's best/worst trade tables, and the two
            close dates also by the sell rule's minimum of days before
            maturity (_days_left: a position matures when its last market
            closes); None/"" on a trade constructed without them.
        add_on (bool): True when this trade added to a pair the simulation
            still held — the same two markets, bought the same way round, while
            an earlier trade of the pair was open (only a simulation run with
            add_to_held makes one). It is a trade of its own, with its own
            count, cost, fees and payout; adding never changes the earlier
            trade (a Kelly trim can shrink it, _split_trade).
            Reporting only. False by default, so every other construction
            still builds.
        sold (bool): True when the trade was sold before it paid out: its
            whole position by a simulation run with sell_at, or by one run
            with trim_to_kelly, whose record of a part sale is the part sold
            (the rest stays in the trade it came from). exit_date is then
            the sale day, actual_payoff what the sale returned after its fees
            (each leg at its sale price less config.fee_leg_exact on the sale,
            a leg whose market had already paid out at its payout), and
            profit, profit_ratio, monthly_profit_ratio, holding_days and
            slippage are the sale's. outcome_a/_b and settled_date_a/_b keep
            how the markets really settled. False by default.
        sale_price_a (float | None): The price market A's leg sold at: the
            average down the modeled bid ladder, or the bid itself with no
            ladder (_position_sale_value). None when the trade was not sold,
            or market A had paid out by the sale.
        sale_price_b (float | None): The same for market B's leg.
        sale_fees (float): The taker fees the sale paid, both legs; 0.0 when
            the trade was not sold. Already deducted from actual_payoff.
        marks (tuple[LegQuotes, LegQuotes] | None): Market A's and market B's
            prices over time (LegQuotes), which value the open trade at
            market: Pass 2 at each checkpoint (_open_value) and the equity
            curve at each day's end (_open_value_path). None (the default, and
            every hand-built trade) values it at its cost. Left out of
            equality and repr, so two trades compare on what was traded;
            references only, shared by every trade in the same markets.
        fill_price_a (float | None): The average price paid per contract on
            market A's leg: the candle quote at the top of the book, or the
            average over the synthetic book's levels the trade walked. None on
            a trade built without it, which reads its leg quote instead
            (_paid_prices).
        fill_price_b (float | None): The same for market B's leg.
        book_walked (bool): True when the trade was sized by walking a
            synthetic order book; False when it filled at the top of the book
            (no depth model, or no volume data that Monday).
        fee_multiplier_a (float): The fee multiplier market A's leg was
            charged at: config.confirmed_fee_multiplier of its series' listed one, so
            1.0 (the full fee) unless config.CONFIRMED_FEE_MULTIPLIERS holds
            it. A sale or trim of that leg pays its fee at the same one.
        fee_multiplier_b (float): The same for market B's leg.
        kalshi_category (str | None): The Kalshi category of market A's
            series as Kalshi's /series listing names it
            (historical.listed_category, through _record_category): the row
            of a per-category k table the trade was sized at and is trimmed
            at. Not the same as category, which is a label guessed from the
            event ticker's prefix. None when the simulation was handed no
            listing or the listing lacks the series: only per-category k's
            four runs (_category_k_results) hand it one, so every other
            run's trades carry None.
        interval_discount (float | None): The k the trade was sized at (its
            TradeSpec's): the run's k, or with per-category k, the cell of
            that day's table for kalshi_category in the band of the trade's
            mid spread. None on a trade built without it.
        scheduled_close_a (date | None): Market A's close date as the trade
            read it (close_date_a) when that is its scheduled close and
            differs from its realized close; None otherwise. Report only.
        scheduled_close_b (date | None): The same for market B.
        quote_age_hours_a (float | None): Hours between the entry checkpoint
            and the last time market A traded or moved its quote before it
            (LegQuotes.quote_age_at); None when not known. Report only.
        quote_age_hours_b (float | None): The same for market B.
        next_day_volume_share (float | None): The trade's contract count over the
            lower of its two markets' contracts traded in the day after the
            entry checkpoint (LegQuotes.volume_ahead_at); None when either is
            unknown or zero. Report only. The five report fields are left out
            of equality.
    """
    pair_type: str       # "time_series", the only type the backtest simulates
    ticker_a: str
    ticker_b: str
    title_a: str
    title_b: str
    category: str
    entry_date: date
    exit_date: date      # date the last-settling market resolved
    entry_pA: float      # YES ask of A at entry — the market-A leg quote
    entry_pB: float      # YES ask of B at entry (not traded; read for the mid spread)
    entry_nA: float      # NO ask of A at entry (≈ 1 - yes_bid_A); not traded, read for the mid spread
    entry_nB: float      # NO ask of B at entry (≈ 1 - yes_bid_B) — the market-B leg quote
    n: int               # contracts bought on each leg (x = y = n)
    total_cost: float
    fees: float          # exact both-leg taker fees, charged at entry
    outcome_a: str       # "yes" | "no"
    outcome_b: str       # "yes" | "no"
    actual_payoff: float
    profit: float
    profit_ratio: float
    monthly_profit_ratio: float  # realized profit_ratio * 30 / holding_days (reporting only)
    # Capped Kelly fraction used for sizing (on an add-on, the share of the
    # portfolio value held_pair_fraction allowed); <= the run's size cap
    kelly_fraction: float
    expected_payoff: float  # n * (1 - price_a - price_b) minus fees — the win-cell profit
    slippage: float         # profit - expected_payoff
    holding_days: int
    balance_at_entry: float  # portfolio value at the entry checkpoint (cash + open trades at market)
    # Calendar days between the two legs' deadlines — their close_times for a
    # cross-event pair, their two STATED deadlines for a same-event ladder
    # (DR-73) — carried out of _find_entry rather than recomputed, so it is
    # always the gap that chose the tier. None for any trade constructed
    # without it (test fixtures).
    # Reporting only — nothing sizes, prices or settles on this field, but
    # _interval_calibration DOES band k-hat on the same quantity via
    # CalibrationObservation.gap_days, so a ladder's bands are stated-gap bands.
    deadline_gap_days: int | None = None
    # Market A's event ticker ("" when absent) and whether the pair is a
    # same-event ladder (time_series, both legs on one non-empty event
    # ticker). Set by _simulate_at_discount; defaulted so a trade constructed
    # without them (test fixtures) still builds. Reporting only — nothing
    # sizes, prices or settles on either field.
    event_ticker: str = ""
    same_event_ladder: bool = False
    # Each leg's own market: its outcome label (the subtitle — for a game
    # "Western Illinois", for a strike "$80,000 or above"), the date it closed
    # for trading and the date it settled. Set by _simulate_at_discount for
    # the dashboard's best/worst trade tables, which spell out what each leg
    # bought and how it resolved; defaulted so a trade constructed without
    # them (test fixtures) still builds. Reporting only — nothing sizes,
    # prices or settles on any of them (exit_date is what settlement reads).
    subtitle_a: str = ""
    subtitle_b: str = ""
    close_date_a: date | None = None
    close_date_b: date | None = None
    settled_date_a: date | None = None
    settled_date_b: date | None = None
    # Whether this trade added to a pair the simulation still held (only with
    # _simulate_at_discount(add_to_held=True)); reporting only
    add_on: bool = False
    # Whether it was sold early (only with _simulate_at_discount's sell_at or
    # trim_to_kelly), at what price each leg sold (None: not sold, or that market had
    # already paid out) and the fees the sale paid; defaulted so every other
    # construction still builds
    sold: bool = False
    sale_price_a: float | None = None
    sale_price_b: float | None = None
    sale_fees: float = 0.0
    # Each leg's prices over time, for valuing the open trade at market; None
    # values it at cost. Not compared or printed: it is how the trade is
    # valued while open, not what was traded
    marks: tuple[LegQuotes, LegQuotes] | None = field(default=None, compare=False, repr=False)
    # The average price paid per contract on each leg (None: read the leg
    # quotes, _paid_prices), and whether a synthetic book was walked
    fill_price_a: float | None = None
    fill_price_b: float | None = None
    book_walked: bool = False
    # The fee multiplier each leg was charged at (config.confirmed_fee_multiplier of its
    # market's series' listed one; 1.0 is the full fee). Every fee the trade
    # pays later — a sale's, a trim's — reads its own leg's
    fee_multiplier_a: float = 1.0
    fee_multiplier_b: float = 1.0
    # Kalshi's category for market A's series, from the /series listing: the
    # per-category k table's row the trade reads its k from. Not `category`
    # above, which is a label guessed from the event ticker's prefix. None
    # when the run had no listing or the listing lacks the series
    kalshi_category: str | None = None
    # The k the trade was sized at (its spec's): the run's k, or with
    # per-category k, its cell of that day's table. None when built without it
    interval_discount: float | None = None
    # Report only, shown in the dashboard's trade rows: each leg's scheduled
    # close where it differs from its realized close, how old each leg's quote
    # was at entry, and the share of the next day's volume the trade took.
    # Left out of equality, so no comparison of trades reads them
    scheduled_close_a: date | None = field(default=None, compare=False)
    scheduled_close_b: date | None = field(default=None, compare=False)
    quote_age_hours_a: float | None = field(default=None, compare=False)
    quote_age_hours_b: float | None = field(default=None, compare=False)
    next_day_volume_share: float | None = field(default=None, compare=False)


@dataclass(frozen=True)
class HalfSplit:
    """
    A split-half out-of-sample check on one band-sweep scenario.

    The scenario's entries are split at BacktestSweep.split_date and each half
    is simulated ALONE from the run's initial balance, at the scenario's own
    band and k — so a band x k cell that only looks good because of one
    stretch of history shows it as two very different numbers. A pair is in
    the half its first qualifying Monday falls in, and a first-half pair is
    only ever entered before the split (see _split_halves). Only the two
    final-balance returns and trade counts are kept; neither half's equity
    curve is (a band sweep would otherwise hold two extra frames per
    scenario).

    Declared BEFORE SweepPoint on purpose: SweepPoint annotates a field with
    this class, and the annotation is evaluated when the class body runs (this
    module has no `from __future__ import annotations`), so a later
    declaration would raise NameError at import on CI's Python 3.11.

    A half with NO entries is not a measurement: its simulation enters
    nothing, so its h*_return reads 0.0 — indistinguishable from a half that
    entered and broke even. The entry counts are carried so a reader can tell
    the two apart (the dashboard renders such a half's return as "—" and
    leaves the cell out of its split-half correlation). Two things empty a
    half. At the primary band, for the time-series entries the split date is
    computed from: H1 is empty whenever AT LEAST half of them share the
    earliest entry date (one of two is enough), since the split date is their
    median_low and H1 is strictly before it — _sweep_from_candidates warns
    when that happens. And everywhere else — every other band's cells — the
    split date is that ONE primary-band date, not the point's own median, so
    either half is empty whenever all of the point's own entries fall on one
    side of it; no WARNING names those, but the dashboard blanks every empty
    half alike.

    Attributes:
        h1_return (float): Total return of the pairs that first qualified
            STRICTLY BEFORE split_date, simulated alone and only on their
            Mondays before it: (final portfolio value − initial balance) /
            initial balance. 0.0 when that half is empty — read h1_entries
            before trusting it.
        h2_return (float): The same for the pairs that first qualified ON or
            after split_date.
        h1_trades (int): Trades the first half's simulation entered.
        h2_trades (int): Trades the second half's simulation entered.
        h1_entries (int | None): Time-series entries the first half's
            simulation was handed (it refuses a record of any other kind, and
            such a record is not counted) — 0 means that half is EMPTY and
            h1_return is not a measurement. None means not recorded (a
            hand-built instance); every sweep records it. Appended after the
            four original fields, with a default, so a positional four-field
            construction still builds.
        h2_entries (int | None): The same for the second half.
    """
    h1_return: float
    h2_return: float
    h1_trades: int
    h2_trades: int
    h1_entries: int | None = None
    h2_entries: int | None = None


@dataclass(frozen=True)
class SaleCheck:
    """
    One position a selling simulation sold: how many days it had left, and its profit at each check.

    _simulate_at_discount records one for every position it sells, in the
    order it sells them, on SweepPoint.sales. Together they say, without
    simulating again, whether a stricter sell setting would have made every
    one of the same sales: a higher share of potential profit (every check's
    profits must still reach it, as _reached_every_day reads them) or more
    days required before maturity (days_left must still be at least that
    many, as _far_enough reads it).

    Declared before SweepPoint for the same reason as HalfSplit: SweepPoint
    annotates a field with this class.

    Attributes:
        days_left (int | None): Calendar days from the sale's checkpoint date
            to the latest close date among the position's markets
            (_days_left); None when one of its trades has no close date.
        profits (tuple[tuple[float, float], ...]): (realized profit,
            potential profit), in dollars, at each daily check the sale
            read, the checkpoint's own first (_hold_readings).
    """
    days_left: int | None
    profits: tuple[tuple[float, float], ...]


@dataclass
class SweepPoint:
    """
    One complete simulation of the prepared entries at one interval discount.

    Returned by _simulate_at_discount(). Deliberately carries NO derived
    presentation metrics (total return, max drawdown, Sharpe): dashboard.py
    imports FROM this module, so importing its _max_drawdown()/_sharpe()
    helpers back here would be a circular import and a layering violation.
    Every such metric is computable from equity_df by the dashboard, using the
    helpers it already owns. The two exceptions below — halves and
    ex_top_event — are returns of simulations whose equity curves are NOT
    kept, so there is nothing for the dashboard to derive them from.

    Attributes:
        k (float): The RESOLVED interval discount this point was simulated at
            — never None. When _simulate_at_discount() was called with k=None
            (the "no override" sentinel, which the simulation resolves once,
            to this module's copy of config.TIME_SERIES_INTERVAL_PROB_DISCOUNT),
            this is that value, config.py's k, which the backtest defaults to
            (a live run prices at the saved live defaults' k instead). On a
            point simulated with per-category k
            tables (category_k_digest set) it is the run's own k, which no
            pair was sized at: each pair read its k from that day's table,
            so a reader must not show it as the point's k.
        trades (list[BacktestTrade]): One record per purchase, in
            entry-date order; a run that trims to Kelly adds one record per
            part a trim sold, appended when it was sold. Empty if nothing
            was ever entered.
        equity_df (pd.DataFrame): Daily equity curve with columns
            [date, portfolio_value, daily_return], opening one row before the
            run's start_date at the initial balance and flat at it when trades
            is empty. portfolio_value is cash plus open positions at market
            (at cost for a trade with no quotes), so deploying capital never
            moves it: it moves on fees, on open trades' changes in value and
            on pay-outs (see _build_equity_curve).
        spread_band (tuple[float, float] | None): The RESOLVED time-series
            spread band (floor, ceiling) this point's entries were detected
            under — the same tuple that was handed to _entries_for_band, so a
            reader never has to re-derive it. None when the simulation was
            given no band (run_backtest()); a band sweep stamps every scenario
            with its tuple, the default band's (0.0, 1.0) included.
        population (str): Which entries were simulated: "all" (every entry at
            this band — the run's actual result), "time_series" (every
            time-series entry at this band — ladders and cross-event
            together: the population the dashboard's heatmap and fragility
            banner read; every entry the backtest simulates is a time-series
            one, so it holds the same entries as "all"), "ladder" (only the
            time-series entries whose two legs share one non-empty event
            ticker) or "cross" (every other time-series entry). Each
            population is its OWN standalone simulation from the initial
            balance, never a slice of an "all" run, so its return, drawdown
            and Sharpe are defined. On every point a BacktestSweep holds it
            is one of those four; _simulate_at_discount also accepts the
            completion-line labels "<all|time_series>/H1", "/H2" and
            "/ex-top" for the split-half and excluding-top-event runs, whose
            transient points are reduced to the numbers below and never kept.
        halves (HalfSplit | None): The split-half check — each half of this
            point's entries, split at BacktestSweep.split_date, simulated
            alone from the initial balance. Set only on the "all" and
            "time_series" points of a band sweep; None everywhere else.
        ex_top_event (tuple[str, float] | None): (event ticker, total return):
            the event whose trades made the most profit here, and the return
            of a re-run of this point's entries without that event's pairs
            (see _ex_top_event). Set only on a band sweep's "all" and
            "time_series" points; None when no trade names an event.
        tier_floors (bool): False only for a tier-off sweep's points
            (BacktestSweep.tier_off_scenarios), whose entries were detected at
            the band floor alone with the deadline-gap tier floors not
            applied. A label; the entries already reflect it. Appended with a
            default of True, so every existing construction still builds as a
            tier-on point.
        size_cap (float | None): The RESOLVED per-trade Kelly size cap this
            point was sized under — config.BUDGET_FRACTION unless a size-cap
            sweep simulated another; 1.0 means no per-trade cap (full Kelly).
            None only on a hand-built point, which a report labels "not
            recorded".
            Appended with a default, like the fields below it, so no
            existing construction moves.
        peak_kelly_fraction (float | None): The largest uncapped Kelly
            fraction f* over every Monday a pair may be traded on (every
            passing Monday of every pair); 0.0 when none passed, None only on
            a hand-built point. It does not depend on the cap, and
            with no walked book every cap at or above it sizes the point the
            same way — an add-on's size included, since the cap reaches it
            only through min(pair cap, f*) — so CapSweep reuses one
            simulation for all of them (with a walked book, or on a run that
            trims to Kelly, from cap_free_from).
        add_to_held (bool): True when the simulation could add to a pair it
            still held (_simulate_at_discount(add_to_held=True)). Not only a
            label: _ex_top_event re-simulates the point at this setting, so its
            excluding-top-event run adds to held pairs exactly when the point
            did. Appended with a default of False, so every existing
            construction still builds as a point that never adds.
        sell_at (float | None): The share of potential profit at which the
            simulation sold a position early (_simulate_at_discount's sell_at),
            or None when it never sold. Like add_to_held, _half_split and
            _ex_top_event re-simulate the point at this setting. Appended with
            a default of None, so every existing construction still builds as
            a point that never sells.
        cap_free_from (float | None): The size cap at and above which no
            trade of this simulation depends on the cap: the larger of
            peak_kelly_fraction and, when a candidate could walk a synthetic
            book, the cap above which the live search range stops moving
            (round(1 - k, 12), config.max_kelly_fraction; with per-category
            k tables, at the smallest k of any table the run read).
            On a run that trims to Kelly it is also at least the largest
            cap any of that run's trim decisions depended on
            (config.KellyTrim.cap_free_from), which is read off the run's own
            walk: it says the run is the one every larger cap gives only
            when the run's own cap is at or above it.
            CapSweep shares one simulation only at caps at or above it. None
            on a hand-built point, which shares from peak_kelly_fraction.
        sell_min_days (int | None): The fewest days a position had to have
            left before its last market stopped trading for the simulation
            to sell it (_simulate_at_discount's sell_min_days), or None when
            there was no such minimum. Like sell_at, _half_split and
            _ex_top_event re-simulate the point at this setting. Defaulted,
            so every existing construction still builds as a point with no
            minimum.
        sales (tuple[SaleCheck, ...] | None): One SaleCheck per position a
            take-profit sale sold (a Kelly trim records none), in the order
            they were sold: () when it could sell early
            and sold nothing, None when it never sells early (sell_at None) or the
            point was built by hand. A copy CapSweep shares at another cap
            keeps it, since its walk, and so its sales, are the same. Not in
            repr and not compared: it describes how the trades came about,
            which the trades themselves already record.
        trim_to_kelly (bool): True when the simulation could sell held pairs
            down to their Kelly size (_simulate_at_discount(trim_to_kelly=True)),
            whether or not any was. Like add_to_held, _ex_top_event
            re-simulates the point at this setting. Defaults to False: a
            point that never trims.
        min_move (float | None): The least move, up or down, in a held
            pair's total price, in dollars, the simulation needed before it
            added to the pair or looked at it for a trim
            (_simulate_at_discount's min_move), or None when it had no
            such minimum. Like trim_to_kelly, _ex_top_event re-simulates the
            point at this setting. Defaults to None.
        moves (tuple[float, ...] | None): How far the held pair's
            total price had moved since the last trade on it (_price_move;
            for a lone leg, its one market's price, _lone_leg_move) behind
            every trim and every add-on the run made, one figure each, in
            the order they were made; a figure is negative where the price
            had fallen. () when it could add or trim and did neither, None
            when it does neither (add_to_held and trim_to_kelly both off) or
            the point was built by hand. A copy CapSweep shares at another
            cap keeps it, since its walk, and so its trims and add-ons, are
            the same. RebalanceSweep.move_grid reads it to tell which larger
            minimums give this same run. Not in repr and not compared, like
            sales.
        rebalance_min_days_to_maturity (int | None): "Rebalance until": the
            fewest days the held position's later market (a lone leg's own)
            had to be from its close for the simulation to add to it or
            trim it (_simulate_at_discount's rebalance_min_days_to_maturity,
            1 or 7), or None when it had no such minimum ("maturity", given
            as 0 or None). Like min_move, _half_split and _ex_top_event
            re-simulate the point at this setting. Defaults to None.
        rebalance_days_left (tuple[int | None, ...] | None): The days left to
            the held position's later market's close (_rebalance_days_left;
            None where a close date was unknown) at every trim and every
            add-on the run made, one figure each, in the order of moves:
            the very number "Rebalance until" tested before it. () when it
            could add or trim and did neither, None when it does neither or
            the point was built by hand. A copy CapSweep shares at another
            cap keeps it. Not in repr and not compared, like moves.
        category_k_digest (str | None): The digest (config.KTable.digest)
            of the all-time per-category k table of the tables the point
            was simulated with (_simulate_at_discount's day_tables), which
            names the run; None for a single-k run. Only per-category k's
            four runs (CategoryKResults.runs) have one: every point among a
            sweep's points, scenarios and families has None. Defaults to
            None.
    """
    k: float
    trades: list[BacktestTrade]
    equity_df: pd.DataFrame
    spread_band: tuple[float, float] | None = None
    population: str = "all"
    halves: HalfSplit | None = None
    ex_top_event: tuple[str, float] | None = None
    tier_floors: bool = True
    size_cap: float | None = None
    peak_kelly_fraction: float | None = None
    add_to_held: bool = False
    sell_at: float | None = None
    cap_free_from: float | None = None
    sell_min_days: int | None = None
    sales: tuple[SaleCheck, ...] | None = field(default=None, repr=False, compare=False)
    trim_to_kelly: bool = False
    min_move: float | None = None
    moves: tuple[float, ...] | None = field(default=None, repr=False, compare=False)
    rebalance_min_days_to_maturity: int | None = None
    rebalance_days_left: tuple[int | None, ...] | None = field(default=None, repr=False,
                                                               compare=False)
    category_k_digest: str | None = None


@dataclass(frozen=True)
class CalibrationObservation:
    """
    One time-series candidate entry reduced to what calibration needs.

    Built by _interval_calibration() — one per candidate it measures, so a
    band's observations ARE the population its pooled row is computed over
    (premise violations, records of any other pair type and non-binary
    settlements never become one) — and carried out on
    IntervalCalibration.observations, so a report can regroup that
    population (by category, by tag) without a second definition of which
    entries count. Reduce any subset of them with
    _calibration_bucket(), the one definition of the k-hat arithmetic.

    Holds scalars, strings and dates only, never a market record: a band
    sweep keeps one calibration per band for the whole simulation phase, and
    a reference to a market dict here would pin it alive long after the entry
    pass released the candles and the pair list (TS-07's residency rule). A
    date counts as a scalar for that rule: it holds no reference to any
    record.

    Attributes:
        gap_days (int | None): Deadline gap the pair's price tier was selected
            from, carried out of _find_entry. None only if a time-series entry
            somehow reached here without one, in which case the observation
            still counts in the pooled row but lands in no gap band.
        implied (float): The market-implied chance, at entry, that the event
            first happens between the two deadlines: the pair's mid spread
            at its first qualifying Monday's four quotes
            (config.time_series_mid_spread — the later market's midpoint
            minus the earlier one's), the quantity the forecast's k
            multiplies. Zero or negative only when the earlier market's
            quote is crossed (its YES ask below its own YES bid): on any
            other entry, _find_entry's fee check keeps the later book's
            width (its YES ask plus its NO ask, minus 1) under the YES-ask
            gap, which keeps the mid spread above half that gap.
        in_between (bool): Whether the pair actually settled in-between
            (earlier NO, later YES) — the time-series bet's only loss cell.
        event_ticker (str): Market A's event ticker as the entry carries it
            (the earlier leg, as _find_entry ordered the pair — the same one
            BacktestTrade.event_ticker records for a traded pair), "" when
            the record carried none or carried a non-string. The key a report
            files the observation under: its series names Kalshi's category
            and tags.
        category (str): infer_category(event_ticker) — the ticker-prefix label
            BacktestTrade.category carries, which a report falls back to when
            the series is missing from Kalshi's category listing.
        known_on (date | None): The day the candidate's outcome was known:
            the later of its two markets' settlement dates, each read in UTC
            (_settled_utc_date of the market's "settlement_ts"). None when
            either market's settlement time is missing or cannot be read;
            such an observation still counts in every k-hat figure of the
            calibration report (its pooled row and gap bands, and the
            dashboard's breakdowns), though in no per-category k table. The
            backtest's per-category k tables read it: _table_observations
            keeps only the observations with a mid-spread band and a
            known_on, and _DayTables counts, for each day, those known
            before it (known_on < day), building a walk-forward table from
            exactly those once CATEGORY_K_MIN_TABLE_CANDIDATES are. So one
            with no known_on enters no table, the all-time one included.
            The UTC date errs late, never early: a market that settled on a
            Sunday evening Pacific time settled early on Monday in UTC, so
            its known_on is that Monday, and that Monday's count leaves it
            out, though it settled before the Monday's 09:00 Pacific
            checkpoint.
        entry_on (date): The candidate's first qualifying Monday (the
            entry's "entry_date", as _find_entry found it), where `implied`
            was measured. Per-category k's forecast scores
            (_category_k_results) read it to score the candidate with the
            table of that Monday: they score it only when that Monday reads
            a walk-forward table (_DayTables.walk_forward_on) and take its k
            from that Monday's table (_DayTables.table_on). _table_order
            reads it too, as one sort key of the fixed order a per-category
            k table adds its observations up in.

    All seven fields are REQUIRED, with no default. For event_ticker and
    category that is the reason DR-71 made OutcomeLabelCoverage's phrasing
    fields required: a construction that forgot them would silently file its
    observation under "" — not even the "Other" infer_category("") gives a
    missing ticker — and a report would render that as a real category. The
    two dates are required for the same reason: a construction that forgot
    one must fail, rather than quietly put the observation on no day or on a
    wrong one.
    """
    gap_days: int | None
    implied: float
    in_between: bool
    event_ticker: str
    category: str
    # The UTC date by which both markets had settled (the later of the two
    # settlement_ts dates): _DayTables counts, for each day, only the
    # observations known before it (known_on < day), and builds a day's
    # walk-forward per-category k table from exactly those. None when either
    # date cannot be read, and then _table_observations leaves it out of
    # every table, the all-time one included. The date is read in UTC,
    # which runs 7 or 8 hours ahead of Pacific time, so it errs late, never
    # early: a market that settled on a Sunday evening Pacific time, early
    # Monday in UTC, has known_on that Monday, and that Monday's count
    # (only known_on before the day) leaves it out, though it settled before
    # the Monday's 09:00 Pacific checkpoint. Required, like event_ticker
    # (DR-71's reason)
    known_on: date | None
    # The candidate's first qualifying Monday, where implied was measured:
    # the Monday whose table would have priced it, which per-category k's
    # forecast scores (_category_k_results) score it with. Required, like
    # event_ticker
    entry_on: date


@dataclass
class IntervalCalibrationBucket:
    """
    One row of the interval-discount calibration report.

    A bucket is either one deadline-gap band from _CALIBRATION_GAP_BANDS or
    the pooled all-bands row. Every field is a measurement over the candidates
    in that bucket; nothing here is written back to config.py.

    Attributes:
        label (str): Row label — "<lo>-<hi>d" for a gap band, or
            _CALIBRATION_POOLED_LABEL ("POOLED") for the all-bands row.
        tier (float): The minimum YES-gap floor config.min_price_diff_for_gap
            returns for this band — its deadline-gap tier (0.15 or 0.30), or
            the backtest spread band's floor where that is higher, since the
            report labels each band with the floor its entries were actually
            detected under (_interval_calibration's spread_min) — or, in a
            tier-off sweep's calibration (_interval_calibration's
            tier_floors=False), the band's floor alone. The pooled row spans
            every band and therefore has no single tier: it carries 0.0,
            which the report renders as "-". Read `tier <= 0` as "no floor to
            print" — the pooled row, or a tier-off bucket at a band floor of
            0, whose entries cleared no floor at all — never as a real
            threshold.
        n (int): Candidates in the bucket. Can be 0 on the pooled row when
            every time-series candidate was a premise violation (empty gap
            bands are omitted from IntervalCalibration.buckets entirely).
        realised_rate (float): Fraction of the bucket that actually settled
            in-between (earlier NO, later YES) — the event the time-series bet
            loses on. 0.0 when n is 0.
        mean_implied (float): Mean market-implied in-between mass at entry
            across the bucket: the mean of its observations' mid spreads
            (CalibrationObservation.implied). 0.0 when n is 0.
        empirical_k (float | None): realised_rate / mean_implied — the
            fraction of the market-implied in-between mass that actually
            materialized, i.e. the empirical counterpart of
            config.TIME_SERIES_INTERVAL_PROB_DISCOUNT, a fraction of the same
            mid spread. None when mean_implied is not positive (including the
            n == 0 case), since the ratio is undefined rather than zero.
    """
    label: str
    tier: float
    n: int
    realised_rate: float
    mean_implied: float
    empirical_k: float | None


@dataclass
class IntervalCalibration:
    """
    The empirical interval-discount report for one backtest window.

    Produced by _interval_calibration() from one spread band's prepared
    entries (_prepare_entries()' output, or one band's _entries_for_band()
    output inside a sweep), so it is INDEPENDENT of the interval discount k:
    it is computed once per band and is valid for every k at that band,
    which is why it hangs off BacktestSweep (the primary band's as
    `calibration`, every band's in `calibrations_by_band`, and each binding
    band's tier-floors-off entries' in `tier_off_calibrations_by_band`)
    rather than off any single SweepPoint. It is NOT band-independent: a
    band changes which pairs enter, and when — and so do the tier floors.

    Attributes:
        pooled (IntervalCalibrationBucket): The all-bands row, labelled
            _CALIBRATION_POOLED_LABEL. Its empirical_k is the single number
            the report recommends comparing against
            config.TIME_SERIES_INTERVAL_PROB_DISCOUNT.
        buckets (list[IntervalCalibrationBucket]): One row per deadline-gap
            band that had at least one candidate, in ascending gap order.
            Empty bands are omitted rather than reported as zero-width rows.
        excluded_premise_violations (int): Time-series candidates dropped from
            the denominator because they settled earlier-YES/later-NO, which
            is impossible for a cumulative-deadline pair. This is NOT the same
            number as _simulate_at_discount()'s `premise_violations` counter:
            that one is k-dependent (it counts only candidates that already
            passed the Kelly gate) while this one counts over the whole
            k-independent population, so this is generally the LARGER of the
            two. Neither is a bug in the other — see _interval_calibration().
        observations (tuple[CalibrationObservation, ...]): Every candidate the
            pooled row was computed over, in the order they were measured —
            _calibration_bucket(label, 0.0, observations) on this very tuple
            reproduces `pooled` exactly (a regrouped, reordered or reassembled
            copy agrees only to float rounding, since its sums run in another
            order). Carried so a report can regroup the same population — by
            category, tag or spread band — through the same arithmetic instead
            of re-deriving which entries count. Appended with a default of ()
            so a hand-built instance (a test fixture, the golden fixture) still
            builds, which leaves "not carried" and "no candidate" looking
            alike: a consumer must compare len(observations) with pooled.n,
            never test observations == ().
    """
    pooled: IntervalCalibrationBucket
    buckets: list[IntervalCalibrationBucket]
    excluded_premise_violations: int
    observations: tuple[CalibrationObservation, ...] = ()


@dataclass(frozen=True)
class OutcomeLabelCoverage:
    """
    The outcome-label census over one backtest window's eligible markets.

    Produced by _report_outcome_label_coverage() as it emits its log line —
    reached through _log_outcome_label_coverage() for a whole iterable, or
    directly by _prepare_candidates, which counts during its first walk over
    the corpus (SS-1) — so the page and the log can never report two
    different numbers or disagree about where the warning floor sits: there is
    exactly ONE measurement, one pass and one threshold comparison per run.

    Holds scalars only (counts, fractions and one verdict) and no reference to
    any market record: _prepare_candidates (the first half of
    _prepare_entries) releases the corpus right after its second pass and
    the groupable subset immediately after pair extraction, to lower
    residency across grouping and the candlestick fetch (TS-07, SS-1), and a
    carrier that kept examples (sample tickers, a per-category breakdown)
    would pin those dicts alive past both statements.

    The population is the ELIGIBLE-MARKET CORPUS — every record of
    _prepare_candidates' corpus that passes the _can_ever_enter prefilter,
    counted during its first pass. Since SS-1 that is a SUPERSET of what the
    grouping call receives (only the eligible records that share a
    grouping key are materialized for it), but it is the same population
    this census has always covered: every eligible record, whether or not it
    can group. It is NOT the population the empirical k-hat is
    computed over (_interval_calibration measures over entered, binarily
    settled, non-premise-violating time-series candidates, a far smaller and
    differently-selected subset). Any rendering of these numbers must be
    phrased over the corpus, never over "the pairs behind k̂".

    Attributes:
        total (int): Eligible markets censused. Zero means the corpus was
            empty, not that the census failed to run.
        with_subtitle (int): Records carrying a non-blank `subtitle` — the
            outcome discriminator in the time-series key.
        with_event_title (int): Records carrying a non-blank `event_title` —
            the first part of the combined title the time-series key is
            built from (_pair_key).
        subtitle_fraction (float | None): with_subtitle / total, or None when
            total is 0. None rather than 0.0 because the fraction is UNDEFINED
            on an empty corpus, matching the helper's own empty-list branch,
            which reports no coverage rather than 0%.
        event_title_fraction (float | None): with_event_title / total, or None
            when total is 0, for the same reason.
        cumulative_markets (int): Records worded as a cumulative "by <date>"
            deadline (scanner.deadline_phrasing). Only a pair of these can be a
            time-series candidate, so a ZERO here on a non-empty corpus means
            this run can produce no time-series trade at all — the one reading
            of this census that is actionable on its own.
        snapshot_markets (int): Records worded as a snapshot ("price ON
            <date>", "in <Month>", "after <date>"). Refused as a time-series
            leg because a snapshot probability need not nest inside another's:
            "after <date>" nests the wrong way, and a shared-start "after X and
            before Y" window CAN nest — a known, accepted over-refusal.
        unknown_deadline_markets (int): Records that carry no deadline wording
            the classifier recognises — the deadline may live in the event
            ticker, but nothing the pair-finders read can prove it, so nesting
            cannot be shown and they are refused too. Expected to dominate a
            combo-heavy corpus.

            These three are DESCRIPTIVE and carry no warning floor, unlike
            subtitle coverage: the cumulative FRACTION has no healthy baseline
            (most Kalshi markets are not deadline markets at all), so any
            threshold would be arbitrary and would fire on every run.
        below_floor (bool): Whether subtitle_fraction fell below
            config.BACKTEST_OUTCOME_LABEL_WARN_FRACTION — the SAME comparison
            the WARNING branches on, evaluated once and carried, so a reader of
            the log and a reader of the dashboard can never be told different
            things. False when total is 0 (nothing to warn about) and False
            when only event_title coverage is low, which never escalates (see
            config.py beside that constant for why).
    """
    total: int
    with_subtitle: int
    with_event_title: int
    subtitle_fraction: float | None
    event_title_fraction: float | None
    below_floor: bool
    # Declared AFTER below_floor: this dataclass is frozen but not kw_only, so
    # appending is the only way to add a field without reordering every
    # positional construction.
    #
    # REQUIRED, with no default (DR-71). A default of 0 let a construction
    # that forgot them render the dashboard's strongest sentence ("could not
    # have produced a time-series trade at all") as if it had been measured. A
    # forgotten keyword is now a TypeError at construction — the same "cannot
    # be forgotten" reasoning DR-66b used for returning the carrier in the
    # first place.
    cumulative_markets: int
    snapshot_markets: int
    unknown_deadline_markets: int


@dataclass(frozen=True)
class ExtraDataReport:
    """
    What the backtest's side data says about its pairs, as counts only.

    Built by _prepare_candidates once the side data is loaded and carried on
    BacktestSweep.extra_data_report for the dashboard header. Report only:
    no trade, size or pair reads it. Scalars and tuples only, so it holds no
    market record alive.

    Attributes:
        rules_differ (int): Time-series pairs whose two rules texts differ
            once their dates, times and weekdays are taken out
            (_rules_skeleton).
        rules_checked (int): Time-series pairs whose two records both carry
            a rules text.
        option_ladders (int): Same-event ladder pairs (both markets on one
            event) whose event is mutually exclusive: a set of options, not
            a deadline ladder.
        ladders_checked (int): Same-event ladder pairs whose event's
            mutually_exclusive flag is known.
        integrity_failures (tuple[tuple[str, int], ...]): Each integrity
            check's name (market_details.CHECK_NAMES, in order) and how many
            pair markets fail it.
        anomaly_markets (int): Pair markets with a crossed candle (Kalshi's
            own data, not a failure).
        anomaly_hours (int): The hours those candles cover.
        pair_markets (int): How many pair markets there are.
        scheduled_close_markets (int | None): How many of them use a
            scheduled close; None with the scheduled close off.
    """
    rules_differ: int
    rules_checked: int
    option_ladders: int
    ladders_checked: int
    integrity_failures: tuple[tuple[str, int], ...]
    anomaly_markets: int
    anomaly_hours: int
    pair_markets: int
    scheduled_close_markets: int | None


@dataclass
class _Candidates:
    """
    The band- and k-independent half of a backtest: fetch -> pairs -> candles.

    Returned by _prepare_candidates() and consumed by _entries_for_band(),
    which runs the _find_entry sweep over it at one spread band —
    once, inside _prepare_entries(), or once per band, inside
    _sweep_from_candidates(). Everything up
    to and including the candlestick fetch is independent of the band (the
    band acts only inside _find_entry's per-Monday price tests) and of the
    interval discount k, so one of these can feed an entry pass per band.

    It also carries the three inputs the entry pass must share with pair
    extraction — start_date, max_horizon_days and the ladder flag — so no
    later pass can be handed a different start date than the candles were
    fetched from, a horizon other than the one the run asked for, or a
    different ladder-flag ARGUMENT than _extract_pairs was handed (the DR-73c
    agreement rule: a pair the ladder rule admitted must be ordered and
    tiered by that same rule). _entries_for_band reads them from here and
    takes none of them as arguments, and reads the run's "Skip if closing
    within" minimum (buy_min_days_to_close) from here the same way.

    The ladder flag is stored UNRESOLVED, which bounds that last guarantee:
    when it is None, _extract_pairs and every later _find_entry call each
    resolve this module's TIME_SERIES_SAME_EVENT_LADDERS at their OWN call
    time, so they agree only if that name is not rebound between
    _prepare_candidates and the last entry pass. Before the split both
    resolutions sat inside one _prepare_entries call; a _Candidates object
    now stretches that window for as long as it is kept. Production never
    rebinds the name; a test or harness that patches it between the halves
    re-opens the DR-73c inversion (a ladder admitted on stated deadlines,
    then entered on close_time), and a caller that needs the guarantee
    unconditionally passes an explicit bool instead of None.

    Not frozen, deliberately: a caller that has finished every entry pass
    may del its candles_by_ticker and all_pairs attributes to release the
    candle series and the pair list (and every market record only it still
    references) before a long simulation phase — _sweep_from_candidates()
    does exactly that, which is why one _Candidates feeds one sweep (and why
    such an instance can no longer be repr()'d).

    Attributes:
        all_pairs (list): [((mA, mB, canon, group_key), pair_type), ...] — every
            candidate pair _extract_pairs proposed, in scan order, each a
            time-series pair labelled "time_series".
        candles_by_ticker (dict): Ticker -> hourly candle list, from
            _fetch_candles_parallel; every ticker of every pair in all_pairs
            is a key.
        label_coverage (OutcomeLabelCoverage | None): The eligible-market
            census _prepare_candidates counted in its first walk and reported
            through _report_outcome_label_coverage. _prepare_candidates
            always carries it — on the feasibility short-circuit, where no
            census is taken, it returns no _Candidates at all — so None only
            ever appears on a hand-built instance (a test stub).
        start_date (date): The backtest start date the markets, pairs and
            candles were prepared for.
        max_horizon_days (int | None): The optional bet-horizon cap,
            forwarded to every _find_entry call. None applies no cap.
        same_event_ladders (bool | None): The ladder flag EXACTLY as
            _prepare_candidates received it — UNRESOLVED, None included — the
            same argument the _extract_pairs call was handed and every
            entry pass hands _find_entry (see above for when None resolves
            the same way in both).
        corpus_provenance (CorpusProvenance | None): What the fetched corpus
            says about itself — when it was assembled or last extended,
            whether it was served from an earlier run's cache, and the
            archive cutoff as of that assembly — taken off the corpus BY TYPE
            (a historical.SettledCorpus) before it is released. None when the
            corpus was a plain list (a test stub).
            Carried to BacktestSweep.corpus_provenance for the dashboard
            header.
        details (dict): Ticker -> the full market_details record (timing
            fields, numbers, strikes, rules text) of every PAIR market (the
            tickers the candles are fetched for; the groupable markets that
            form no pair are not loaded, there being a million of them on a
            long window). Side data only: nothing in the backtest reads it to
            decide a trade. Empty on a hand-built instance.
        trade_summaries (dict): Pair-market ticker -> the small summary
            market_details.audit_market kept of that market's trades (their
            count, contracts and duplicates, whether the walk reached its end,
            and the integrity failures found); the trades themselves are never
            held.
        candle_failures (dict): Ticker -> (failure count, up to
            INTEGRITY_MAX_EXAMPLES sentences) for the candle series whose
            open/high/low/close order does not hold; absent tickers passed.
        fee_multipliers (dict): Series ticker -> fee multiplier, from Kalshi's
            /series listing (historical.load_series_fee_multipliers); a
            series it lacks is charged the full fee (_fee_multiplier_of
            reads 1.0). _prepare_candidates writes each pair market's on its
            record (_LISTED_FEE_KEY), where every backtest fee reads it.
            Empty on a hand-built instance.
        scheduled_close (bool | None): Whether this run read the scheduled
            close (the resolved switch: config.BACKTEST_SCHEDULED_CLOSE or the
            run's override); None on a hand-built instance. Each pair market
            carrying one has it on its record (_SCHEDULED_CLOSE_KEY).
        close_rules (dict): Series ticker -> (field, offset seconds), the
            rules market_details.load_close_rules learned; empty with the
            switch off.
        stale_quote_max_age (float | None): The stale-quote limit in seconds
            this run trades under (_resolve_stale_quote_max_age: the
            constant or the run's override); None with the check off, and on
            a hand-built instance. Every LegQuotes the entry passes attach
            carries it.
        max_volume_share (float | None): The volume cap this run trades under
            (_resolve_max_volume_share: the constant or the run's override);
            None with the cap off, and on a hand-built instance. Every
            LegQuotes the entry passes attach carries it.
        extra_data_report (ExtraDataReport | None): What the side data says
            about the pairs, as counts (report only); None on a hand-built
            instance.
        buy_min_days_to_close (int | None): The "Skip if closing within"
            minimum this run applies, in days
            (_resolve_buy_min_days_to_close: the default or the run's
            override); None with the rule off, and on a hand-built instance.
            _entries_for_band hands it to every _find_entry call of a pass,
            like the start date and the horizon, unless the pass names
            another of the menu's choices (its private _close_days, for
            _sweep_from_candidates' close_sweep).
    """
    all_pairs: list
    candles_by_ticker: dict
    label_coverage: OutcomeLabelCoverage | None
    start_date: date
    max_horizon_days: int | None
    same_event_ladders: bool | None
    corpus_provenance: CorpusProvenance | None = None
    details: dict = field(default_factory=dict)
    trade_summaries: dict = field(default_factory=dict)
    candle_failures: dict = field(default_factory=dict)
    fee_multipliers: dict = field(default_factory=dict)
    scheduled_close: bool | None = None
    close_rules: dict = field(default_factory=dict)
    stale_quote_max_age: float | None = None
    max_volume_share: float | None = None
    extra_data_report: ExtraDataReport | None = None
    buy_min_days_to_close: int | None = None


def _fee_multiplier_of(market: dict, fee_multipliers: dict | None) -> float:
    """
    Read the fee multiplier of a cached market record's series.

    Looks the record's series (historical.series_ticker of its event ticker)
    up in the multipliers map; 1.0, the full fee, when the map or the series
    is missing. _prepare_candidates files each pair market's multiplier from
    it and its event's override (scanner.listed_fee_multiplier) onto the
    record (_LISTED_FEE_KEY), which every backtest fee reads
    (_charged_fee_multiplier).

    Args:
        market (dict): A cached market record (its event_ticker is read).
        fee_multipliers (dict | None): series ticker -> multiplier
            (historical.load_series_fee_multipliers), or None.

    Returns:
        float: The series' multiplier, or 1.0 when it is not known.
    """
    return (fee_multipliers or {}).get(series_ticker(market.get("event_ticker") or ""), 1.0)


# The key _prepare_candidates writes a pair market's listed fee multiplier
# under, on its record, when the series lists one other than 1.0
_LISTED_FEE_KEY = "_listed_fee_multiplier"


def _listed_fee_multiplier(market: dict) -> float:
    """
    The fee multiplier a market's series lists, as _prepare_candidates wrote it on the record.

    Read by type: a record without the key (every series listing none, and
    every hand-built record) or with anything but a number reads 1.0.

    Args:
        market (dict): A market record.

    Returns:
        float: The listed multiplier, 1.0 when none.
    """
    raw = market.get(_LISTED_FEE_KEY, 1.0) if isinstance(market, dict) else 1.0
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return 1.0
    return float(raw)


def _charged_fee_multiplier(market: dict) -> float:
    """
    The fee multiplier a market's leg is charged at: config.confirmed_fee_multiplier of its listed one.

    The full fee (1.0) unless config.CONFIRMED_FEE_MULTIPLIERS holds the
    multiplier its series lists (_listed_fee_multiplier).

    Args:
        market (dict): A market record.

    Returns:
        float: The multiplier to price the leg's fee at.
    """
    return confirmed_fee_multiplier(_listed_fee_multiplier(market))


def _curve_end_date(point: SweepPoint | None) -> date | None:
    """
    Read the last day of a point's equity curve, when it can be read.

    CapSweep pins every lazy size-cap simulation of a population to this day,
    so a cell read after UTC midnight still ends every cap's curve where the
    eager point's ended (see CapSweep). Read BY TYPE, never by truthiness:
    a hand-built point whose frame has no "date" column, an empty frame or a
    non-date value yields None, and the caller then leaves the simulation
    reading today (UTC) as before.

    Args:
        point (SweepPoint | None): The eager point, or None when there is none.

    Returns:
        date | None: The curve's last "date" (a datetime reduced to its date),
            or None when point is None or its curve carries no readable date.
    """
    if point is None:
        return None
    df = point.equity_df
    if not isinstance(df, pd.DataFrame) or "date" not in df.columns or df.empty:
        return None
    last = df["date"].iloc[-1]
    if isinstance(last, datetime):
        return last.date()
    return last if isinstance(last, date) else None


def _sharing_floor(point: SweepPoint | None) -> float | None:
    """
    The size cap at and above which a point's simulation is the same at every cap.

    Args:
        point (SweepPoint | None): A simulated point, or None.

    Returns:
        float | None: The larger of its peak_kelly_fraction and its
            cap_free_from (the peak alone when cap_free_from is None, as on a
            hand-built point); None when there is no point or no peak.
    """
    if point is None or point.peak_kelly_fraction is None:
        return None
    if point.cap_free_from is None:
        return point.peak_kelly_fraction
    return max(point.peak_kelly_fraction, point.cap_free_from)


@dataclass
class CapSweep:
    """
    Every per-trade size cap of one sweep, simulated ON DEMAND, one (band, k) cell at a time.

    run_backtest_sweep simulates every band x k scenario eagerly at the run's
    own cap (config.BUDGET_FRACTION), exactly as it did before the size cap
    existed. The other caps of SIZE_CAP_SWEEP are simulated only here, when a
    reader asks for a cell: keeping every band x k x cap x population point
    would hold gigabytes of trades and curves (an estimated 2.5-5 GB; one
    BacktestTrade retains ~2.3 KB and one equity curve ~27 KB at 370 rows,
    ~114 KB at 2,463 rows, measured 2026-09-26 with tracemalloc on synthetic
    records). The reader — the dashboard — is meant
    to summarise each cell and drop it; nothing here is memoised, so asking
    for a cell twice simulates it twice.

    Seeded from the eager point. An eager point's peak_kelly_fraction (its
    "peak" below; with a walked book, the larger cap_free_from — _sharing_floor
    reads whichever applies) does not depend on the cap, and every cap at or
    above it sizes the point's entries identically. So:
      * the primary cap always returns the eager object ITSELF;
      * when the primary cap is itself at or above the eager point's peak,
        every other cap at or above that peak returns a
        dataclasses.replace(eager, size_cap=cap) copy sharing its trades,
        curve, halves and top-event check;
      * when the primary cap is BELOW the peak (the eager point was capped),
        the eager point does NOT size as the larger caps do — the first cap
        at or above the peak is simulated, and every larger cap shares THAT
        point's objects instead;
      * every other cap below the peak is simulated.
    Sharing is exact. The peak covers every Monday a pair may be traded on,
    so at any cap at or above it no size depends on the cap, and the whole
    walk — cash, open markets, ladders, the Monday each pair trades on — is
    the same. A simulation that walks synthetic books shares only from its
    cap_free_from (_sharing_floor), since there the cap also bounds how deep
    the live enrichment averages a book. The halves and the
    excluding-top-event run use subsets of the point's candidates, whose
    floors are no higher.
    A sweep that trims to Kelly (trim_to_kelly) has no eager point. Each of
    its simulations reads its own cap_free_from off its own walk — a trim
    reads the cap too — and that number certifies sharing only for the run
    it came from: a run whose cap is at or above it made no decision that
    depended on the cap, so every larger cap makes the same run. A run
    over a subset of the entries has a different portfolio value, so its
    trims can depend on the cap where the full run's do not; such a sweep
    therefore runs no split-half or top-event check (checks must be False).
    A sweep that adds to or trims held pairs may also do so only after a
    pair's total price has moved min_move dollars, up or down, since
    the last trade on it (_simulate_at_discount's min_move), in every
    simulation it runs; and each of its simulations waits
    REBALANCE_MIN_DAYS_SINCE_TRADE days after a trade before an add-on or a
    trim. With rebalance_min_days_to_maturity ("Rebalance until") as well,
    no simulation adds to or trims a held position whose later market
    closes within that many days. These tests read prices and dates (of the
    pair's trades, and of its markets' closes), never the cap: a pair the
    trim's gate holds back is not asked for a trim decision, and an add-on
    the add-on gate holds back is never sized, so sharing stays exact with
    them. Adding (add_to_held) and trimming
    (trim_to_kelly) are two switches here so each step can be tested alone,
    but the one family that rebalances, RebalanceSweep, turns both on in
    every sweep it builds, so no backtest run adds without trimming or trims
    without adding.
    A simulated cap runs quiet — its completion line and its
    premise-violation WARNING go to DEBUG, since the primary-cap run already
    reported the same count and ~10 repeats per cell would flood the log
    (TS-02) — and it is pinned to the eager point's end date
    (_curve_end_date): _build_equity_curve otherwise runs every curve to
    today (UTC) as read at simulation time, so a cell read after UTC
    midnight (a dashboard walks every cell long after the run) would give
    its simulated caps one more row than the eager point and the copies
    sharing its curve, and neighbouring caps' Sharpe/Sortino would cover
    different spans. The eager points themselves still read the clock as
    they are simulated, exactly as before the cap sweep, so an eager phase
    that straddles UTC midnight can end two cells' (or two populations')
    curves on different days; every cap of ONE population ends on the same
    day. On a sweep that neither adds, sells early nor trims, a population
    with neither an eager point nor a day in end_dates (a hand-built
    CapSweep, say) reads the clock at simulation time (end_dates says what
    the others do). The sell, Rebalance and close families build CapSweeps
    with no eager point and hand them the run's end-date maps instead.

    Retention (TS-07's residency rule, declared): the sweep keeps
    entries_by_band alive for the reader: one small entry dict per band per
    entry, and every entered pair's two market dicts. Every band's entered
    PAIRS are a subset of the no-band band's (see the pre-pass comment in
    _sweep_from_candidates), so the market dicts are bounded by the no-band
    band's entries: 399 time-series entries on the 2026-09-26 01:22 365-day
    run's log, hence at most ~800 distinct market dicts — a few MB. Nothing
    else from the corpus is kept; the eager points it references are the
    ones BacktestSweep already holds. Each entry also carries one small dict per later qualifying
    Monday; those point at the pair's own two market dicts, so they add no
    market dicts. Each record's "leg_quotes" (the prices that value its
    trades at market) holds one LegQuotes per market, shared by every record
    and band: about 47 bytes per market per day of its life in the window
    (two asks, two bids, a 24-hour volume and a paid-out marker a day, and
    the same at each checkpoint; the depth model is one object shared by
    every market), and no candle list. The quotes depend on no cap, k, band,
    tier setting or population, so the reuse rule below stays exact.

    One Tier floors setting per CapSweep (tier_floors). The tier-on one
    (BacktestSweep.cap_sweep, tier_floors True) holds the tier-on
    entries_by_band and is seeded from tier-on points only; the tier-off one
    (BacktestSweep.tier_off_cap_sweep, tier_floors False, built only when the
    tier-floors-off family ran) holds the family's entries at the bands a
    deadline-gap tier binds at, and is seeded from the family's own points
    (BacktestSweep.tier_off_scenarios) only — _sweep_from_candidates keeps
    the two seed maps apart, so a cell can never hand one setting's
    simulation back under the other's (band, k, population) key. Every
    simulation it runs, and its split-half and excluding-top-event checks,
    carry its tier_floors (forwarded through _sim_options, so only a False is
    ever forwarded), and every point it returns is stamped with it: a
    simulated one by _simulate_at_discount, a shared copy by the point it
    copies. The tier-off one runs the band sweep's checks (its family exists
    only on a band sweep).

    A CapSweep with add_to_held runs every simulation, and its checks, with
    _simulate_at_discount(add_to_held=True). No eager run adds to held pairs,
    so such a sweep has no eager point to seed from: it refuses to be built
    with any (eager must be {}), since an eager point would be handed back as
    one of its own. Each cap is simulated in turn until one reaches the peak
    of the point it simulated, and every
    larger cap shares that point; each cell's curves end on the day end_dates
    gives it, and a cell end_dates has no day for is refused rather than ended
    on today. Sharing stays exact, because the cap reaches an add-on's size
    only through min(pair cap, f*), as it reaches any trade's, and the peak
    covers every Monday an add-on may be made on.

    A CapSweep with sell_at sells a position early at that share of its
    potential profit in every simulation it runs, and in its checks
    (_simulate_at_discount's sell_at); it may also add to held pairs. No
    eager run sells either, so it takes no eager point and needs end_dates
    exactly as an add-to-held sweep does. Sharing stays exact: selling
    changes neither which Mondays a pair may trade on nor its Kelly fraction
    (peak_kelly_fraction is the no-selling run's), and at caps at or above
    the peak every size, and so every position and sale, is the same. A
    selling sweep may also hold back every sale that comes fewer than
    sell_min_days days before the position's last market stops trading
    (_simulate_at_discount's sell_min_days), in every simulation and check
    it runs; the days rule reads only the positions' close dates and the
    checkpoint date, which no cap moves, so sharing stays exact with it too.

    Retention of the tier-off one, declared the same way: it keeps the
    family's entries_by_band — one entry dict per binding band per tier-off
    entry, each band's tier-off time-series entries. Its market dicts are
    the corpus records the entries point at, shared with
    the tier-on entries of any pair that also enters with the tiers on; with
    the tiers off a binding band's floor alone gates the spread, so its
    entered pairs are a superset of the same band's tier-on ones, all bounded
    by the tier-off no-band band's. Measured 2026-11-09 on the golden fixture
    (tests/test_backtester.py's TestPrepareEntriesGolden, 36 bands, 18
    binding, ladders on): the tier-on sweep holds 72 entries over its 36
    bands (72 distinct entry dicts, 8 distinct market dicts); the tier-off
    one holds 45 over its 18 (45 distinct entry dicts, every one new) and
    ZERO new market dicts, since every pair the family enters also enters at
    some tier-on band there. On any
    corpus the new market dicts are only those of pairs that enter with the
    tiers off and at no tier-on band, so they are bounded by that corpus's
    own tier-off-only pairs at the no-band band — a bound to re-measure per
    corpus. On the DR-73 calibration corpus (start 2020-01-01, ladders on;
    see CLAUDE.md's tier-off paragraph) that is 278 pairs, i.e. at most 556
    new dicts (derived, not measured) beside at most 660 for its 330 tier-on
    no-band entries, a few MB. The ~800 tier-on figure above is a different
    corpus's (the 365-day run's), whose tier-off-only count was not measured.
    The later-Monday dicts of its entries add no market dicts either.

    Attributes:
        caps (tuple[float, ...]): Ascending: SIZE_CAP_SWEEP with the primary
            cap unioned in (1.0 = no cap).
        primary_cap (float): The run's own resolved cap — every eager point's
            size_cap.
        bands (tuple[tuple[float, float], ...]): The resolved bands the sweep
            simulated, ascending.
        ks (tuple[float, ...]): The k grid every band was simulated on,
            ascending, the primary k included.
        primary_k (float): The resolved primary k — the k of the run's
            primary point (BacktestSweep.primary.k).
        start_date (date): The backtest's start date.
        initial_balance (float): The balance every simulation starts from, in
            dollars.
        split_date (date | None): BacktestSweep.split_date — the date the
            split-half checks split at; None without a band sweep.
        checks (bool): Whether the band sweep ran: cells then carry the
            "time_series"/"ladder"/"cross" populations and the "all" and
            "time_series" points their halves and top-event checks.
        entries_by_band (dict): Band -> that band's entries, exactly as the
            eager loop simulated them. Not in repr.
        eager (dict): (band, k, population) -> the eager primary-cap point
            of that cell, recorded by _sweep_from_candidates — always a point
            of this sweep's own Tier floors setting (tier_floors) and add-on
            setting, so {} when add_to_held. Not in repr.
        tier_floors (bool): Whether this sweep's entries were detected with
            the deadline-gap tier floors applied (True, default) or not
            (False: the tier-floors-off family's). Forwarded to every
            simulation and check it runs, only when False.
        add_to_held (bool): Whether every simulation it runs, and its checks,
            may add to a pair still held (_simulate_at_discount's add_to_held).
            Forwarded only when True. Default False.
        sell_at (float | None): The share of potential profit at which every
            simulation it runs, and its checks, sells a position early
            (_simulate_at_discount's sell_at). Forwarded only when set.
            Default None (never sells).
        sell_min_days (int | None): The fewest days a position must have
            left before its last market stops trading for every simulation
            it runs, and its checks, to sell it (_simulate_at_discount's
            sell_min_days). Needs sell_at. Forwarded only when set. Default
            None (no minimum).
        trim_to_kelly (bool): Whether every simulation it runs, and its
            checks, sells held pairs down to their Kelly size
            (_simulate_at_discount's trim_to_kelly). Forwarded only when
            True. Default False.
        min_move (float | None): The least move, up or down, in a held
            pair's total price, in dollars, before any simulation it runs
            adds to the pair or looks at it for a trim
            (_simulate_at_discount's min_move). Needs add_to_held or
            trim_to_kelly. Forwarded only when set. Default None (no
            minimum).
        rebalance_min_days_to_maturity (int | None): "Rebalance until": the
            fewest days a held position's later market must be from its
            close for any simulation it runs, and its checks, to add to it
            or trim it (_simulate_at_discount's rebalance_min_days_to_maturity:
            1 or 7). Needs add_to_held or trim_to_kelly; a 0 given in
            ("maturity") is stored as None. Forwarded only when set. Default
            None (no minimum).
        end_dates (dict): (band, k, population) -> the day that population's
            curves end on, for a cell with no eager point (the eager map is
            empty for a sweep whose setting no eager run shares: one that
            adds to held pairs, sells early or trims to Kelly, or one of
            CloseSweep's, over another "Skip if closing within" choice's
            entries); a cell with an eager point ends where that point's
            curve ended. A cell in neither map ends on today (UTC) on a sweep
            that neither adds, sells early nor trims, and is refused
            (ValueError) on one that does; CloseSweep's sweeps are of the
            first kind, so CloseSweep.sweep refuses a missing day itself,
            before it builds one. The keys
            must be the exact band and k objects the cells are read with.
            Not in repr.
        simulated (int): Simulations this object has run (each cap point
            counts once; its halves and top-event re-simulations are not
            counted separately).
        reused (int): Cap points returned as a copy of another point rather
            than simulated. The primary-cap identity is counted in neither.
    """
    caps: tuple[float, ...]
    primary_cap: float
    bands: tuple[tuple[float, float], ...]
    ks: tuple[float, ...]
    primary_k: float
    start_date: date
    initial_balance: float
    split_date: date | None
    checks: bool
    entries_by_band: dict = field(repr=False)
    eager: dict = field(repr=False)               # (band, k, population) -> primary-cap point
    tier_floors: bool = True
    # Whether every simulation adds to held pairs, forwarded like tier_floors
    add_to_held: bool = False
    # (band, k, population) -> the day a cell's curves end when it has no
    # eager point to take it from
    end_dates: dict = field(default_factory=dict, repr=False)
    simulated: int = 0
    reused: int = 0
    # The share of potential profit that sells a position early (None: never)
    sell_at: float | None = None
    # The fewest days before maturity a sale needs (None: no minimum)
    sell_min_days: int | None = None
    # Whether every simulation sells held pairs down to their Kelly size
    trim_to_kelly: bool = False
    # The least price move, up or down, an add-on or a trim needs (None: any);
    # only with add_to_held or trim_to_kelly
    min_move: float | None = None
    # "Rebalance until": the fewest days to maturity an add-on or a trim needs
    # (None: any); only with add_to_held or trim_to_kelly
    rebalance_min_days_to_maturity: int | None = None

    def _own_setting(self) -> str | None:
        """
        What this sweep's simulations do that no eager run does, in words; None when nothing.

        A sweep that adds to held pairs, sells early or trims to Kelly has no
        eager point to start from, so it must be built without any and every
        cell needs its end day (end_dates). The words name the first of the
        three it does, for the error messages.

        Returns:
            str | None: "adds to held pairs", "sells early", "trims to Kelly", or None.
        """
        if self.add_to_held:
            return "adds to held pairs"
        if self.sell_at is not None:
            return "sells early"
        return "trims to Kelly" if self.trim_to_kelly else None

    def __post_init__(self) -> None:
        """
        Refuse a sweep with a setting of its own that was handed eager points, or a bad sell setting.

        Every eager point was simulated without adding to held pairs,
        selling or trimming, and _by_cap returns the eager point itself at
        the primary cap (and copies of it above its peak), so a sweep that
        does one of those and holds an eager point would hand back points
        that never did it, stamped as if they had.

        Raises:
            ValueError: If add_to_held, sell_at or trim_to_kelly is set and
                eager is not empty, if
                sell_at is not a share in (0, 1], if sell_min_days is set
                without sell_at or is not a whole number of at least 1, if
                trim_to_kelly is not True or False, if min_move is set
                without add_to_held (exactly True) or trim_to_kelly, or is not
                a number from the finest price step to 1, if
                rebalance_min_days_to_maturity is not one of
                config.REBALANCE_MATURITY_DAYS or is 1 or 7 without
                add_to_held (exactly True) or trim_to_kelly, or if
                trim_to_kelly is set with checks (see the class docstring).
        """
        if not isinstance(self.trim_to_kelly, bool):
            # Only an actual True reaches the simulations (_sim_options), so
            # any other truthy value would name a sweep that never trims
            raise ValueError(
                f"CapSweep trim_to_kelly must be True or False, got {self.trim_to_kelly!r}")
        # The minimum price move, checked as the simulation checks it (it
        # needs a sweep that adds to or trims held pairs), before any cell is
        # read. Only an actual True add_to_held reaches the simulations
        # (_sim_options), so only that counts as adding here
        _resolve_min_move(self.min_move, self.add_to_held is True or self.trim_to_kelly)
        # "Rebalance until", checked the same way; "maturity" (0) is stored as
        # None, so it reaches no simulation as a keyword
        self.rebalance_min_days_to_maturity = _resolve_rebalance_until(
            self.rebalance_min_days_to_maturity,
            self.add_to_held is True or self.trim_to_kelly)
        if self.sell_at is not None:
            # Checked as the simulation checks it, before any cell is read
            _resolve_sell_at(self.sell_at)
        # The days rule, checked the same way (it needs a sell level)
        _resolve_sell_min_days(self.sell_min_days, self.sell_at)
        if self._own_setting() is not None and self.eager:
            raise ValueError(
                "a CapSweep that adds to held pairs, sells early or trims to Kelly "
                "simulates every cap itself: it takes no eager points (eager must be {})")
        if self.trim_to_kelly and self.checks:
            raise ValueError(
                "a CapSweep that trims to Kelly runs no split-half or top-event check "
                "(checks must be False): a half's trims can depend on the cap at a cap "
                "the full run shares from")

    def _by_cap(
        self,
        subset: list[dict],
        band: tuple[float, float],
        k: float,
        population: str,
        eager_point: SweepPoint | None,
    ) -> dict[float, SweepPoint]:
        """
        Simulate (or share) one population of one cell at every cap.

        The eager branch comes FIRST, so the primary cap always returns the
        eager object itself; then the eager seed (only when the primary cap
        is at or above the cap the eager point shares from, _sharing_floor —
        see the class docstring); then a point this call simulated at a cap
        at or above the cap it shares from;
        else a quiet simulation, pinned to the eager point's end date (with
        no eager point, to end_dates' day for this cell) and run at this
        sweep's Tier floors, add-on, sell and Kelly-trim settings (tier_floors,
        add_to_held, sell_at, sell_min_days, trim_to_kelly, min_move,
        rebalance_min_days_to_maturity),
        with the split-half and top-event checks — at those settings too —
        when the band sweep ran and the population carries them.

        Args:
            subset (list[dict]): The population's entries.
            band (tuple[float, float]): The resolved band, one of self.bands.
            k (float): The resolved interval discount.
            population (str): The population label.
            eager_point (SweepPoint | None): The eager primary-cap point of
                this (band, k, population), or None when the sweep recorded
                none (a hand-built CapSweep, or one that adds to held pairs,
                which holds no eager points).

        Returns:
            dict[float, SweepPoint]: cap -> point, one per self.caps entry,
                each stamped with its own size_cap (and, simulated or copied,
                with this sweep's tier_floors and add_to_held).

        Raises:
            ValueError: If this sweep adds to held pairs, sells early or
                trims to Kelly and
                end_dates has no day for (band, k, population): its curves
                would otherwise end on whatever day (UTC) the cell happens to
                be read.
        """
        out: dict[float, SweepPoint] = {}
        # The eager point is the one the backtest simulated during the run, at
        # its own cap; an eager run never trims, so the cap it shares from
        # does not depend on the cap and is this subset's too
        seed = _sharing_floor(eager_point)
        # Every simulated cap ends its curve where the eager point's ended, not
        # on whatever day (UTC) this cell happens to be read; a cell with no
        # eager point takes its day from end_dates
        if eager_point is not None:
            end_date = _curve_end_date(eager_point)
        else:
            end_date = self.end_dates.get((band, k, population))
            if end_date is None and self._own_setting() is not None:
                # A sweep with a setting of its own has no eager point to fall
                # back on, so a missing day (a key off by float noise
                # included) is refused
                raise ValueError(
                    f"CapSweep {self._own_setting()} "
                    f"but end_dates has no day for (band, k, population) = "
                    f"{(band, k, population)!r}")
        # The eager point sizes as every cap at or above the seed ONLY if its
        # own cap is at or above it too — a capped eager point does not
        eager_seeds = seed is not None and self.primary_cap >= seed
        reuse: SweepPoint | None = None
        for cap in self.caps:
            if eager_point is not None and cap == self.primary_cap:
                point = eager_point                              # identity, always
            elif eager_seeds and cap >= seed:
                out[cap] = replace(eager_point, size_cap=cap)   # sizes as the eager point
                self.reused += 1
                continue
            elif reuse is not None:
                out[cap] = replace(reuse, size_cap=cap)
                self.reused += 1
                continue
            else:
                # size_cap explicit (see _sim_options: a cap equal to
                # BUDGET_FRACTION must still name itself); quiet, the pinned
                # end date and this sweep's own settings (tier floors,
                # adding, selling, trimming) through _sim_options, which
                # forwards only the ones that differ from the defaults
                point = _simulate_at_discount(
                    subset, self.start_date, self.initial_balance, k=k, spread_band=band,
                    population=population, size_cap=cap, series_categories=None,
                    **_sim_options(None, True, end_date=end_date,
                                   tier_floors=self.tier_floors,
                                   add_to_held=self.add_to_held,
                                   sell_at=self.sell_at,
                                   sell_min_days=self.sell_min_days,
                                   trim_to_kelly=self.trim_to_kelly,
                                   min_move=self.min_move,
                                   rebalance_min_days_to_maturity=(
                                       self.rebalance_min_days_to_maturity)))
                self.simulated += 1
                if self.checks and population in _CHECKED_POPULATIONS:
                    point.halves = _half_split(
                        _split_halves(subset, self.split_date), self.start_date,
                        self.initial_balance, k, band, population=population,
                        tier_floors=self.tier_floors, size_cap=cap, quiet=True,
                        end_date=end_date, add_to_held=self.add_to_held,
                        sell_at=self.sell_at, sell_min_days=self.sell_min_days,
                        trim_to_kelly=self.trim_to_kelly,
                        min_move=self.min_move,
                        rebalance_min_days_to_maturity=self.rebalance_min_days_to_maturity)
                    point.ex_top_event = _ex_top_event(
                        point, subset, self.start_date, self.initial_balance, band,
                        population=population, tier_floors=self.tier_floors, quiet=True,
                        end_date=end_date)
                # The first simulated point whose cap reaches the cap it
                # shares from sizes as every larger cap (never set while the
                # eager point seeds, whose floor every simulated cap here
                # sits below)
                floor = _sharing_floor(point)
                if reuse is None and floor is not None and cap >= floor:
                    reuse = point
            out[cap] = point
        return out

    def cell(self, band: tuple[float, float], k: float) -> dict[float, dict[str, SweepPoint]]:
        """
        Every cap's points for one (band, k) cell.

        Args:
            band (tuple[float, float]): One of self.bands.
            k (float): One of self.ks.

        Returns:
            dict[float, dict[str, SweepPoint]]: cap -> population -> point.
                "all" always; with checks, also "time_series", "ladder" and
                "cross", each only when non-empty at this band — the eager
                loop's rule, through the same _population_subsets. The
                primary cap's points are the eager objects themselves, where
                the sweep has an eager point.

        Raises:
            KeyError: If band is not one of self.bands.
            ValueError: If this sweep adds to held pairs, sells early or
                trims to Kelly and end_dates has no day for one of the cell's
                populations (see _by_cap).
        """
        entries = self.entries_by_band[band]
        subsets = [("all", entries)]
        if self.checks:
            subsets += [(label, sub) for label, sub in _population_subsets(entries) if sub]
        out: dict[float, dict[str, SweepPoint]] = {cap: {} for cap in self.caps}
        for population, subset in subsets:
            points = self._by_cap(subset, band, k, population,
                                  self.eager.get((band, k, population)))
            for cap, point in points.items():
                out[cap][population] = point
        return out

    def entry_events(self) -> set[tuple[str, str]]:
        """
        Every (event ticker, fallback category) any cell's trades could carry.

        Built the way _simulate_at_discount fills BacktestTrade.event_ticker and
        .category (market A's event ticker, and infer_category of it), but for
        every qualifying Monday of every band's entries, so the dashboard can
        list every category and tag before any cell is simulated. It is a
        superset of the events the trades carry: it includes pairs no cell
        trades.

        Returns:
            set[tuple[str, str]]: (event ticker, category) pairs; the ticker
                is "" for an entry that carries none.
        """
        return _entry_events(self.entries_by_band)


def _entry_events(entries_by_band: dict) -> set[tuple[str, str]]:
    """
    Every (event ticker, fallback category) a simulation of some entries could file a trade under.

    Market A's event ticker on every qualifying Monday of every entry, and
    infer_category of it — what _simulate_at_discount fills
    BacktestTrade.event_ticker and .category with — so a report can list
    every category and tag before a cell is simulated (CapSweep.entry_events,
    SellSweep.entry_events).

    Args:
        entries_by_band (dict): Band -> that band's entry records.

    Returns:
        set[tuple[str, str]]: (event ticker, category) pairs; the ticker is ""
            for an entry that carries none.
    """
    return {(monday["mA"].get("event_ticker") or "",
             # infer_category maps the event-ticker prefix to the fallback
             # label BacktestTrade.category carries (e.g. "Crypto")
             infer_category(monday["mA"].get("event_ticker", "")))
            for entries in entries_by_band.values() for rec in entries
            # Every Monday a cell could enter the pair on
            for monday in _entry_mondays(rec["entry"])}


@dataclass(frozen=True)
class SameSale:
    """
    A sell cell that is exactly a run SellSweep.sold_grid already yielded, at the same size cap.

    sold_grid yields one of these, instead of a point, for a (level, minimum
    days, cap) that walks exactly as an earlier (level, min_days) of the
    same cell and cap that it simulated and yielded as a point (_sale_cover
    says why the two are one run). A reader reuses whatever it made of that
    earlier point; nothing is simulated or kept for this one.

    Attributes:
        level (float): The sell level of the earlier, simulated cell.
        min_days (int): Its minimum of days before maturity.
    """
    level: float
    min_days: int


@dataclass(frozen=True)
class SameMove:
    """
    A minimum-price-movement cell that is exactly a run RebalanceSweep.move_grid already has, at the same size cap.

    move_grid yields one of these, instead of a point, for a (minimum price
    move, cap) that walks exactly as a run of the same cell and cap at a
    smaller minimum, or at no minimum: every trim and every add-on that run
    made came after a move this minimum also lets through, so the two runs
    make the same trades (move_grid says why). A reader reuses whatever it
    made of that earlier run; nothing is simulated or kept for this one.

    Attributes:
        min_move (float | None): The minimum the earlier run was simulated
            at, which move_grid yielded as a point for this cap; None for the
            rebalancing run with no minimum (the run move_grid starts from).
    """
    min_move: float | None


@dataclass(frozen=True)
class SameMaturity:
    """
    A "Rebalance until" cell that is exactly a run RebalanceSweep.maturity_grid already has, at the same size cap.

    maturity_grid yields one of these, instead of a point, for a (choice,
    minimum price movement, cap) that walks exactly as a run of the same
    cell and cap at a choice and a minimum no stricter: every add-on and
    every trim that run made came after a move this minimum lets through
    and with at least this choice's days left, so the two runs make the
    same trades (maturity_grid says why). A reader reuses whatever it made
    of that run; nothing is simulated or kept for this one.

    Attributes:
        min_move (float | None): The minimum price movement the run was
            simulated at; None for no minimum.
        min_days (int | None): Its "Rebalance until" choice: one that
            maturity_grid yielded as a point for this cap at min_move, or
            None for the run at "maturity" (no days limit), one of the runs
            the caller handed maturity_grid in `starts`.
    """
    min_move: float | None
    min_days: int | None


@dataclass(frozen=True)
class SellSweep:
    """
    The dashboard's "Sell" family: every sell level and minimum of days of every scenario that neither adds nor trims, simulated on demand.

    The backtest dashboard's Sell select offers "no selling" (the scenario as
    simulated) and each of `levels` (config.TAKE_PROFIT_LEVELS): sell a whole
    position once its realized profit has stayed at or above that share of
    its potential profit for config.TAKE_PROFIT_HOLD_DAYS days in a row
    (_simulate_at_discount's sell_at) — and, for each of `min_days`
    (config.TAKE_PROFIT_MIN_DAYS), only while at least that many days remain
    before the position's last market stops trading (sell_min_days). It
    covers every scenario the filter bar shows that does not rebalance —
    every band, Tier floors setting, k and size cap (the bar sets Sell to
    "no selling" and shuts it while Rebalance is yes, so those scenarios
    never need a sell run).
    Every simulation here sells; none adds to held pairs or trims. Nothing
    is simulated while the backtest runs: sweep() builds, for one level,
    minimum and Tier floors setting, a CapSweep over the same entries the
    size-cap family holds, and cell() reads one (band, k) cell of it, every
    cap, the "all" population only (what the filter bar shows). It has no
    eager point to start from, so each cell's curves end on the day its
    eager twin's did (end_dates / off_end_dates), and each cap is simulated
    until one reaches the peak Kelly fraction, which every larger cap
    shares.

    sold_grid() reads one (band, k) cell at every level and minimum while
    simulating as few of them as it can, and exactly: a (level, minimum) no
    position can sell at is the no-selling run (_sale_reach), and one at
    least as strict as a run it already simulated, when every sale of that
    run also meets it, is that run (_sale_cover). Every other one is
    simulated.

    Retention: none of its own. Its entry maps are the very objects
    BacktestSweep's size-cap family already holds.

    Attributes:
        levels (tuple[float, ...]): The sell levels, ascending, distinct,
            each in (0, 1] (_resolve_sell_levels).
        min_days (tuple[int, ...]): The minimum-days options, ascending,
            each a whole number of at least 1 (_resolve_min_days_options).
        caps (tuple[float, ...]): The size caps of every scenario (the
            size-cap sweep's, or the run's own alone).
        primary_cap (float): The run's own cap.
        bands (tuple): The tier-on bands.
        off_bands (tuple): The bands a deadline-gap tier binds at, re-run
            with the tier floors off; () without the tier-floors-off family.
        ks (tuple[float, ...]): The k grid.
        primary_k (float): The run's own k.
        start_date (date): The backtest's start date.
        initial_balance (float): The balance every simulation starts from.
        entries_by_band (dict): Band -> tier-on entries. Not in repr.
        off_entries_by_band (dict): Binding band -> tier-off entries. Not in repr.
        end_dates (dict): (band, k, "all") -> the day the tier-on eager
            point's curve ended. Not in repr.
        off_end_dates (dict): The same for the tier-off family. Not in repr.
    """
    levels: tuple[float, ...]
    min_days: tuple[int, ...]
    caps: tuple[float, ...]
    primary_cap: float
    bands: tuple
    off_bands: tuple
    ks: tuple[float, ...]
    primary_k: float
    start_date: date
    initial_balance: float
    entries_by_band: dict = field(repr=False)
    off_entries_by_band: dict = field(repr=False)
    end_dates: dict = field(repr=False)
    off_end_dates: dict = field(repr=False)

    def sweep(self, level: float | None, *, min_days: int | None = None,
              tier_floors: bool = True,
              caps: Iterable[float] | None = None) -> CapSweep:
        """
        The lazy size-cap sweep that sells at `level` under one minimum of days and Tier floors setting.

        Args:
            level (float | None): One of self.levels, or None for the same
                sweep never selling (the run each level is measured against).
            min_days (int | None): Keyword-only. One of self.min_days: sell
                only while at least that many days remain before the
                position's last market stops trading. None (default) sets no
                minimum.
            tier_floors (bool): Keyword-only. False for the tier-floors-off
                family's binding bands.
            caps (Iterable[float] | None): Keyword-only. The caps to simulate,
                each one of self.caps; None (default) means every one. A cap
                left out is not simulated, and caps at or above a point's peak
                still share one simulation among those kept.

        Returns:
            CapSweep: Over the tier-on or tier-off entries, the "all"
                population only, selling at `level` with that minimum and
                neither adding to held pairs nor trimming them.

        Raises:
            ValueError: For a level not in self.levels, a minimum not in
                self.min_days or one given without a level, a cap not in
                self.caps, or tier floors off on a run without the
                tier-floors-off family.
        """
        if level is not None and level not in self.levels:
            raise ValueError(f"sell level {level!r} is not one of {self.levels}")
        if min_days is not None:
            if level is None:
                raise ValueError("a minimum of days before maturity needs a sell level: "
                                 "a sweep that never sells has no sale to hold back")
            if (isinstance(min_days, (bool, np.bool_))
                    or min_days not in self.min_days):
                raise ValueError(f"minimum days {min_days!r} is not one of {self.min_days}")
        if not tier_floors and not self.off_bands:
            raise ValueError("this run has no tier-floors-off family to sell in")
        chosen = self.caps if caps is None else tuple(sorted(set(caps)))
        if any(cap not in self.caps for cap in chosen):
            raise ValueError(f"size caps {chosen!r} are not all among {self.caps}")
        bands = self.bands if tier_floors else self.off_bands
        return CapSweep(
            caps=chosen, primary_cap=self.primary_cap, bands=tuple(bands), ks=self.ks,
            primary_k=self.primary_k, start_date=self.start_date,
            initial_balance=self.initial_balance, split_date=None, checks=False,
            entries_by_band=self.entries_by_band if tier_floors else self.off_entries_by_band,
            eager={}, tier_floors=tier_floors,
            end_dates=self.end_dates if tier_floors else self.off_end_dates,
            sell_at=level, sell_min_days=min_days)

    def cell(self, level: float, band: tuple[float, float], k: float, *,
             min_days: int | None = None,
             tier_floors: bool = True) -> dict[float, dict[str, SweepPoint]]:
        """
        One (band, k) cell, every size cap, selling at `level` with an optional minimum of days.

        Args:
            level (float): One of self.levels.
            band (tuple[float, float]): One of the setting's bands.
            k (float): One of self.ks.
            min_days (int | None): Keyword-only. One of self.min_days, or None
                (default) for no minimum.
            tier_floors (bool): Keyword-only. The Tier floors setting.

        Returns:
            dict[float, dict[str, SweepPoint]]: cap -> {"all": point}.

        Raises:
            ValueError: As sweep(); and from CapSweep, for a cell with no end day.
            KeyError: For a band the setting does not hold.
        """
        return self.sweep(level, min_days=min_days, tier_floors=tier_floors).cell(band, k)

    def entry_events(self) -> set[tuple[str, str]]:
        """
        Every (event ticker, fallback category) a sell run's trades could carry.

        Over both Tier floors settings' entries, every qualifying Monday of
        each (_entry_events): selling frees cash, so a sell run can trade a
        pair no other scenario traded, and a report must list its category and
        tag before any cell is simulated.

        Returns:
            set[tuple[str, str]]: (event ticker, category) pairs.
        """
        return _entry_events(self.entries_by_band) | _entry_events(self.off_entries_by_band)

    def for_band(self, band: tuple[float, float], *, tier_floors: bool = True) -> "SellSweep":
        """
        This family narrowed to one band of one Tier floors setting.

        A dashboard worker process receives one band's family, never every
        band's entries: the copy holds that band's entries and end days alone
        (the same objects, before pickling), and every other field unchanged.

        Args:
            band (tuple[float, float]): One of self.bands (tier floors on) or
                self.off_bands (off).
            tier_floors (bool): Keyword-only. Which setting's entries to keep.

        Returns:
            SellSweep: A copy whose only band, of that setting, is `band`.

        Raises:
            KeyError: For a band the setting does not hold.
        """
        days = self.end_dates if tier_floors else self.off_end_dates
        kept = {key: day for key, day in days.items() if key[0] == band}
        if tier_floors:
            return replace(self, bands=(band,), off_bands=(),
                           entries_by_band={band: self.entries_by_band[band]},
                           off_entries_by_band={}, end_dates=kept, off_end_dates={})
        return replace(self, bands=(), off_bands=(band,), entries_by_band={},
                       off_entries_by_band={band: self.off_entries_by_band[band]},
                       end_dates={}, off_end_dates=kept)

    def sold_grid(self, band: tuple[float, float], k: float, *, tier_floors: bool = True,
                  caps: Iterable[float] | None = None,
                  stats: dict | None = None,
                  ) -> Iterator[tuple[float, int,
                                      dict[float, SweepPoint | SameSale | None]]]:
        """
        Every (sell level, minimum of days) of one (band, k) cell, simulating only the runs that differ.

        First the cell is simulated without selling, at every cap asked for,
        and _sale_reach reads each distinct run once (caps that share one run
        share its reading): for each level, the most days before maturity at
        which one of its positions would have sold there.
        Then the levels are read in ascending order, and each level's
        minimums in ascending order, and every (level, minimum, cap) is one
        of three things:
          * None — the no-selling run itself: the level is not in the cap's
            reach, or the minimum is above it, so the run never sells
            (_sale_reach), and nothing is simulated;
          * SameSale(level0, min_days0) — exactly the run already yielded as
            a point at that earlier (level0, min_days0) and the same cap:
            this level is at or above level0 and at or below the highest
            level all of that run's sales reached, and this minimum is at or
            above min_days0 and at or below the fewest days any of its sales
            had left (_sale_cover). Both days bounds are needed: a run from
            an earlier level can have a larger minimum than this one;
          * a point — simulated, the caps at or above a point's peak sharing
            one run (CapSweep). Every such run sells at least once, since
            its minimum is within the cap's reach (_sale_reach); a run that
            did not would mean the replay and the walk disagree, and raises.
        Only one (level, minimum)'s points are alive at a time: between
        yields the generator keeps, per simulated run, its level, minimum
        and _sale_cover — never a point.

        Args:
            band (tuple[float, float]): One of the setting's bands.
            k (float): One of self.ks.
            tier_floors (bool): Keyword-only. The Tier floors setting.
            caps (Iterable[float] | None): Keyword-only. The caps to cover,
                each one of self.caps; None (default) means every one.
            stats (dict | None): Keyword-only. When given, its "simulated"
                and "reused" counts are raised by the cap points this call
                simulated and shared (CapSweep's counters, the no-selling
                runs included), its "same" count by the cells yielded as
                SameSale and its "pruned" count by those yielded as None, for
                a report's log line.

        Yields:
            tuple[float, int, dict[float, SweepPoint | SameSale | None]]:
                (level, minimum, cap -> the "all" point selling at that level
                with that minimum, a SameSale naming the earlier point it
                equals, or None where it equals the no-selling run), for
                every level of self.levels and every minimum of
                self.min_days, levels ascending and each level's minimums
                ascending.

        Raises:
            ValueError: As sweep(); and from CapSweep, for a cell with no end day.
            KeyError: For a band the setting does not hold.
            RuntimeError: When a run simulated because the no-selling run
                showed a position that would sell there made no sale.
        """
        chosen = self.caps if caps is None else tuple(sorted(set(caps)))
        if stats is not None:
            for key in ("simulated", "reused", "same", "pruned"):
                stats.setdefault(key, 0)

        def read(level: float | None, min_days: int | None, wanted) -> dict:
            """One sweep's cell at (level, min_days) over the caps wanted, counted into stats."""
            swept = self.sweep(level, min_days=min_days, tier_floors=tier_floors,
                               caps=wanted)
            cell = swept.cell(band, k)
            if stats is not None:
                stats["simulated"] += swept.simulated
                stats["reused"] += swept.reused
            return cell

        base = read(None, None, chosen)
        # For each cap, the most days left at which each level sells
        # somewhere. Caps at or above a run's sharing floor hold copies of one
        # run, with the same trades list, and _sale_reach's answer depends on
        # the trades alone, so each distinct run is replayed once
        replayed: dict[int, dict[float, int]] = {}
        reach: dict[float, dict[float, int]] = {}
        for cap, pops in base.items():
            point = pops["all"]
            if id(point.trades) not in replayed:
                replayed[id(point.trades)] = _sale_reach(point, self.levels)
            reach[cap] = replayed[id(point.trades)]
        del base, replayed
        # Per cap, every run simulated so far: (level index, minimum, its _sale_cover)
        runs: dict[float, list[tuple[int, int, tuple[int, int]]]] = {cap: [] for cap in chosen}

        def cells_at(li: int, level: float, min_days: int) -> dict:
            """Every cap of one (level, minimum): None, a SameSale or a simulated point."""
            out: dict[float, SweepPoint | SameSale | None] = {}
            needed = []
            for cap in chosen:
                top = reach[cap].get(level)
                if top is None or min_days > top:
                    # No position of the no-selling run sells here
                    out[cap] = None
                    continue
                # An earlier run of this cap that makes exactly these sales;
                # every earlier run's level index is at or below li
                out[cap] = next((SameSale(self.levels[i0], d0)
                                 for i0, d0, (fewest, top_index) in runs[cap]
                                 if d0 <= min_days <= fewest and li <= top_index), None)
                if out[cap] is None:
                    needed.append(cap)
            if needed:
                sold = read(level, min_days, needed)
                for cap in needed:
                    point = sold[cap]["all"]
                    if not point.sales:
                        raise RuntimeError(
                            f"the run selling at {level!r} with at least {min_days} day(s) "
                            f"before maturity at cap {cap!r} made no sale, though the "
                            "no-selling run has a position that would sell there")
                    runs[cap].append((li, min_days, _sale_cover(point.sales, self.levels)))
                    out[cap] = point
            if stats is not None:
                stats["same"] += sum(isinstance(v, SameSale) for v in out.values())
                stats["pruned"] += sum(v is None for v in out.values())
            return {cap: out[cap] for cap in chosen}

        for li, level in enumerate(self.levels):
            for min_days in self.min_days:
                # Built inside the call, so between yields this frame holds no point
                yield level, min_days, cells_at(li, level, min_days)


@dataclass(frozen=True)
class RebalanceSweep:
    """
    The dashboard's "Rebalance" family: every scenario with held pairs rebalanced, simulated on demand.

    To rebalance a held pair is to bring it back to its Kelly size (the share
    of the portfolio the Kelly rule gives it): at every weekly checkpoint a
    pair with room below that size is topped up (_simulate_at_discount's
    add_to_held) and a pair that has grown past it is sold down to it
    (trim_to_kelly). The backtest dashboard's Rebalance select offers "no"
    (the scenario as simulated) and "yes": the same scenario with both steps
    on. Every simulation this family runs turns both on together, so no
    backtest run adds without trimming or trims without adding. It covers
    every band, Tier floors setting, k and size cap the filter bar shows.
    Nothing is simulated while the backtest runs: sweep() builds, for one
    Tier floors and price-movement setting, a CapSweep over the same
    entries the size-cap family holds, whose cells a report reads one
    (band, k) at a time, every cap, the "all" population only. No eager run
    rebalances, so it has no eager point to start from: each cell's curves
    end on the day its eager twin's did (end_dates / off_end_dates), and
    each cap is simulated until one reaches the cap the walk stops
    depending on (SweepPoint.cap_free_from), which every larger cap shares.

    With min_moves (config.MIN_PRICE_MOVES on a run that asked for them),
    the family also covers the dashboard's Min. price movement choice: the
    same scenarios with a held pair added to or trimmed only once its total
    price has moved that far, up or down, since the last trade on it
    (_simulate_at_discount's min_move). sweep(min_move=...) is the CapSweep
    at one minimum, and move_grid() reads one (band, k) cell at every
    minimum while simulating only the runs that differ: a minimum that
    holds back none of the add-ons and trims a run at a smaller minimum
    made is that run, yielded as a SameMove.

    With maturity_days (the choices of config.REBALANCE_MATURITY_DAYS other
    than "maturity", on a run that asked for them), the family also covers
    the dashboard's "Rebalance until" data: the same scenarios with a held
    position added to or trimmed only while its later market (a lone leg's
    own market) closes at least that many days after the checkpoint
    (_simulate_at_discount's rebalance_min_days_to_maturity), at every
    minimum price movement too. sweep(rebalance_min_days_to_maturity=...)
    is the CapSweep at one choice, and maturity_grid() reads one (band, k)
    cell at every choice and minimum while simulating only the runs that
    differ, starting from the runs at "maturity" its caller has already
    read: a cell that holds back none of the add-ons and trims a run at a
    choice and a minimum no stricter made is that run, yielded as a
    SameMaturity.

    Retention: its entry maps are the very objects BacktestSweep's size-cap
    and sell families hold, so beside either of them it keeps nothing more
    alive; on a run with neither it is what keeps those entries.

    Attributes:
        caps (tuple[float, ...]): The size caps of every scenario (the
            size-cap sweep's, or the run's own alone).
        primary_cap (float): The run's own cap.
        bands (tuple): The tier-on bands.
        off_bands (tuple): The bands a deadline-gap tier binds at, re-run
            with the tier floors off; () without the tier-floors-off family.
        ks (tuple[float, ...]): The k grid.
        primary_k (float): The run's own k.
        start_date (date): The backtest's start date.
        initial_balance (float): The balance every simulation starts from.
        entries_by_band (dict): Band -> tier-on entries. Not in repr.
        off_entries_by_band (dict): Binding band -> tier-off entries. Not in repr.
        end_dates (dict): (band, k, "all") -> the day the tier-on eager
            point's curve ended. Not in repr.
        off_end_dates (dict): The same for the tier-off family. Not in repr.
        min_moves (tuple[float, ...]): The minimum price movements the
            family covers, in dollars, ascending, distinct, each from the
            finest price step (MIN_ACTIVE_PRICE_DOLLARS) to 1 (_checked_min_move).
            Empty (default) on a family built without them: sweep() then
            takes no minimum and move_grid() yields nothing.
        maturity_days (tuple[int, ...]): The "Rebalance until" choices the
            family covers besides "maturity" (no days limit): whole days,
            ascending, distinct, each a choice of
            config.REBALANCE_MATURITY_DAYS other than its first, "maturity"
            (_resolve_rebalance_until). Empty (default) on a family built
            without them: sweep() then takes no days limit and
            maturity_grid() yields nothing.
    """
    caps: tuple[float, ...]
    primary_cap: float
    bands: tuple
    off_bands: tuple
    ks: tuple[float, ...]
    primary_k: float
    start_date: date
    initial_balance: float
    entries_by_band: dict = field(repr=False)
    off_entries_by_band: dict = field(repr=False)
    end_dates: dict = field(repr=False)
    off_end_dates: dict = field(repr=False)
    # The minimum price movements the dashboard offers (empty: none simulated)
    min_moves: tuple[float, ...] = ()
    # The "Rebalance until" choices besides "maturity" (empty: none simulated)
    maturity_days: tuple[int, ...] = ()

    def __post_init__(self) -> None:
        """
        Refuse minimum price movements and "Rebalance until" choices that are not ascending choices of their own.

        move_grid reads the minimums in the order they are held and lets a
        run stand for the minimums after it, which is exact only when each
        is larger than the one before; maturity_grid reads the choices the
        same way, each holding back more than the one before.

        Raises:
            ValueError: If a value of min_moves is not a real number from
                the finest price step to 1 (_checked_min_move), a value of
                maturity_days is not a choice of
                config.REBALANCE_MATURITY_DAYS that holds a rebalance back
                (an int, never "maturity"), or either one's values are not
                strictly ascending.
        """
        checked = [_checked_min_move(move, "each of RebalanceSweep's min_moves")
                   for move in self.min_moves]
        # Ascending with none repeated is the sorted list of its distinct values
        if checked != sorted(set(checked)):
            raise ValueError("RebalanceSweep's min_moves must be in ascending order, each "
                             f"named once, got {self.min_moves!r}")
        for days in self.maturity_days:
            # The check a simulation makes (a bool, 7.0 or "7" refused); every
            # family run rebalances, so only "maturity" reads as None
            try:
                resolved = _resolve_rebalance_until(days, True)
            except ValueError as e:
                raise ValueError(f"each of RebalanceSweep's maturity_days: {e}") from None
            if resolved is None:
                raise ValueError(
                    "RebalanceSweep's maturity_days cannot name \"maturity\" (no days "
                    "limit): those runs are the family's plain ones, which "
                    f"maturity_grid starts from, got {self.maturity_days!r}")
        if list(self.maturity_days) != sorted(set(self.maturity_days)):
            raise ValueError("RebalanceSweep's maturity_days must be in ascending order, each "
                             f"named once, got {self.maturity_days!r}")

    def sweep(self, *, tier_floors: bool = True, min_move: float | None = None,
              rebalance_min_days_to_maturity: int | None = None,
              caps: Iterable[float] | None = None) -> CapSweep:
        """
        The lazy size-cap sweep that rebalances under one Tier floors, price-movement and "Rebalance until" setting.

        Args:
            tier_floors (bool): Keyword-only. True (default) for the tier-on
                bands; False for the bands the tiers bind at, re-run with the
                tier floors off.
            min_move (float | None): Keyword-only. One of self.min_moves:
                add to or trim a held pair only once its total price has
                moved that many dollars, up or down, since the last trade on
                it. None (default) sets no minimum.
            rebalance_min_days_to_maturity (int | None): Keyword-only. One
                of self.maturity_days: add to or trim a held position only
                while its later market (a lone leg's own) closes at least
                that many days after the checkpoint. None (default) is
                "maturity": no days limit.
            caps (Iterable[float] | None): Keyword-only. The caps to simulate,
                each one of self.caps; None (default) means every one. A cap
                left out is not simulated, and the caps that cannot change a
                run still share one simulation among those kept.

        Returns:
            CapSweep: Over that setting's bands and entries, every k and the
                caps chosen, the "all" population only, adding to and
                trimming held pairs (add_to_held and trim_to_kelly both on,
                after that price movement and within that days limit when
                given); nothing is simulated until one of its cells is read.

        Raises:
            ValueError: For tier_floors False on a family with no
                tier-floors-off bands, a minimum not in self.min_moves, a
                days limit not in self.maturity_days, or a cap not in
                self.caps.
        """
        if not tier_floors and not self.off_bands:
            raise ValueError("this run has no tier-floors-off family to rebalance in")
        if min_move is not None and min_move not in self.min_moves:
            raise ValueError(
                f"minimum price move {min_move!r} is not one of {self.min_moves}")
        # type() is int as well, since True and 7.0 compare equal to 1 and 7
        if rebalance_min_days_to_maturity is not None and (
                type(rebalance_min_days_to_maturity) is not int
                or rebalance_min_days_to_maturity not in self.maturity_days):
            raise ValueError(f"rebalance until {rebalance_min_days_to_maturity!r} day(s) is "
                             f"not one of {self.maturity_days}")
        chosen = self.caps if caps is None else tuple(sorted(set(caps)))
        if any(cap not in self.caps for cap in chosen):
            raise ValueError(f"size caps {chosen!r} are not all among {self.caps}")
        # Both steps on, always: this family is the backtest's one rebalancing
        # family, and a rebalance tops a pair up and sells it down alike
        return CapSweep(
            caps=chosen, primary_cap=self.primary_cap,
            bands=tuple(self.bands if tier_floors else self.off_bands), ks=self.ks,
            primary_k=self.primary_k, start_date=self.start_date,
            initial_balance=self.initial_balance, split_date=None, checks=False,
            entries_by_band=self.entries_by_band if tier_floors else self.off_entries_by_band,
            eager={}, tier_floors=tier_floors, add_to_held=True,
            end_dates=self.end_dates if tier_floors else self.off_end_dates,
            trim_to_kelly=True, min_move=min_move,
            rebalance_min_days_to_maturity=rebalance_min_days_to_maturity)

    def move_grid(self, band: tuple[float, float], k: float, *, tier_floors: bool = True,
                  caps: Iterable[float] | None = None,
                  start: Mapping[float, tuple[float, ...]] | None = None,
                  stats: dict | None = None,
                  ) -> Iterator[tuple[float, dict[float, SweepPoint | SameMove]]]:
        """
        Every minimum price movement of one (band, k) cell, simulating only the runs that differ.

        The minimums (self.min_moves) are read in ascending order. For each
        size cap the grid keeps one run in hand: at first the rebalancing
        run with no minimum, later the last run it simulated for that cap.
        All it keeps of a run is the minimum it was simulated at and how far
        the pair's price had moved, up or down, before each add-on and each
        trim it made (SweepPoint.moves). Every (minimum, cap) is then one of
        two things:
          * SameMove(m0) — exactly the run in hand, which was simulated at
            the smaller minimum m0 (None: no minimum): every add-on and
            every trim that run made came after a move this minimum lets
            through too (config.price_move_reached, the test the walk itself
            asks before a trim and before an add-on). A run that made
            neither always qualifies. Nothing is simulated;
          * a point — simulated at this minimum, the caps that cannot change
            the run sharing one simulation (CapSweep). It becomes the run in
            hand for its cap.

        Why a SameMove is exact. Follow the run in hand and a run at the
        larger minimum side by side, one weekly checkpoint at a time. While
        they have made the same trades they hold the same pairs, each last
        traded on the same day, so the wait after a trade
        (config.rebalance_rested) holds back the same pairs in both and
        each pair's price move reads the same in both. A pair the smaller
        minimum holds back, the larger one holds back too: the test only
        gets harder as the minimum grows. Trims come first at a checkpoint:
        a pair the run in hand trimmed is let through by the larger minimum
        as well (its move is in the record, so the condition above covers
        it) and, everything else being equal, is trimmed by the same
        amount; a pair the run in hand looked at and did not trim is not
        trimmed under the larger minimum either, whether it is looked at
        there or held back. Then add-ons, the same way: an add-on the run in
        hand made is let through by the larger minimum (its move is in the
        same record) and is sized the same; an add-on the smaller minimum
        held back is held back by the larger one; and one the run in hand
        let through and then did not make (no room below its Kelly share, no
        size that fits) changed nothing, which a hold-back at the larger
        minimum does not either. So both make the same trades at that
        checkpoint, and at the next, to the end. The day a pair's move is
        measured from moves only when the pair is traded, so it never
        differs between the two. A run with no minimum that traded a pair
        after almost no move (or, for a pair with no quotes, recorded 0.0)
        stands for no minimum: every minimum holds that trade back, so each
        one is simulated until a run makes only trades the next minimum lets
        through. A cover that read the trims' moves alone would be wrong
        exactly where a larger minimum holds back an add-on the run in hand
        made.

        The tests read prices and trade dates, never the size cap, so the
        sharing across caps inside each CapSweep is as it is without a
        minimum. Only one minimum's points are alive at a time: between
        yields the generator keeps, per cap, a minimum and a tuple of moves,
        never a point.

        Args:
            band (tuple[float, float]): One of the setting's bands.
            k (float): One of self.ks.
            tier_floors (bool): Keyword-only. The Tier floors setting.
            caps (Iterable[float] | None): Keyword-only. The caps to cover,
                each one of self.caps; None (default) means every one.
            start (Mapping[float, tuple[float, ...]] | None): Keyword-only.
                For each cap covered, the moves of this cell's rebalancing
                run with no minimum, for a caller that has already read that
                run. They must be that very run's — the same band, k, Tier
                floors setting and cap — since every SameMove is decided
                from them and nothing here can check where they came from.
                None (default) simulates the run here.
            stats (dict | None): Keyword-only. When given, its "simulated"
                and "reused" counts are raised by the cap points this call
                simulated and shared across caps (CapSweep's counters, the
                run with no minimum included when it is simulated here) and
                its "same" count by the cells yielded as SameMove, for a
                report's log line.

        Yields:
            tuple[float, dict[float, SweepPoint | SameMove]]: (minimum, cap
                -> the "all" point rebalancing only after that move, or a
                SameMove naming the earlier run it equals), for every
                minimum of self.min_moves, ascending. Nothing on a family
                without minimums.

        Raises:
            ValueError: On the first step: as sweep(); for a k the family
                does not hold; and for a `start` that lacks a cap covered or
                holds None for one (the moves of a run that does not
                rebalance). From CapSweep, for a cell with no end day, at the
                first simulation the cell needs: the first step without
                `start`, a later one (or none) with it.
            KeyError: On the first step, for a band the setting does not hold.
        """
        # Checked as sweep() checks them, here because with `start` given no
        # sweep may be built at all; its caps are the ones asked for, ascending
        setting = self.sweep(tier_floors=tier_floors, caps=caps)
        chosen = setting.caps
        if band not in setting.entries_by_band:
            raise KeyError(band)
        if k not in setting.ks:
            # With `start` given a cell may need no simulation at all, so a k
            # the family does not hold is refused here rather than never
            raise ValueError(f"k {k!r} is not one of {setting.ks}")
        if stats is not None:
            for key in ("simulated", "reused", "same"):
                stats.setdefault(key, 0)
        if not self.min_moves:
            return

        def read(min_move: float | None, wanted) -> dict:
            """One sweep's cell at one minimum over the caps wanted, counted into stats."""
            swept = self.sweep(tier_floors=tier_floors, min_move=min_move, caps=wanted)
            cell = swept.cell(band, k)
            if stats is not None:
                stats["simulated"] += swept.simulated
                stats["reused"] += swept.reused
            return cell

        if start is None:
            base = read(None, chosen)
            start = {cap: base[cap]["all"].moves for cap in chosen}
            del base
        missing = [cap for cap in chosen if start.get(cap) is None]
        if missing:
            raise ValueError(
                f"start has no moves for size cap(s) {missing!r}: it must give, for "
                "every cap covered, the moves of the rebalancing run with no minimum "
                "(None is a run that does not rebalance)")
        # Per cap, the run in hand: the minimum it was simulated at (None: no
        # minimum) and the move behind each add-on and trim it made
        runs: dict[float, tuple[float | None, tuple[float, ...]]] = {
            cap: (None, tuple(start[cap])) for cap in chosen}

        def cells_at(min_move: float) -> dict:
            """Every cap of one minimum: a SameMove, or a simulated point."""
            out: dict[float, SweepPoint | SameMove] = {}
            needed = []
            for cap in chosen:
                at, moves = runs[cap]
                # config.price_move_reached, the walk's own test: every
                # add-on and trim that run made is still let through (a run
                # that made none included), and what it held back stays held
                # back
                if all(price_move_reached(move, min_move) for move in moves):
                    out[cap] = SameMove(at)
                else:
                    needed.append(cap)
            if needed:
                cell = read(min_move, needed)
                for cap in needed:
                    point = cell[cap]["all"]
                    runs[cap] = (min_move, point.moves)
                    out[cap] = point
            if stats is not None:
                stats["same"] += sum(isinstance(v, SameMove) for v in out.values())
            return {cap: out[cap] for cap in chosen}

        for min_move in self.min_moves:
            # Built inside the call, so between yields this frame holds no point
            yield min_move, cells_at(min_move)

    def maturity_grid(
            self, band: tuple[float, float], k: float, *, tier_floors: bool = True,
            caps: Iterable[float] | None = None,
            starts: Mapping[float, Mapping[float | None,
                                           tuple[Sequence[float], Sequence[int | None]]]],
            stats: dict | None = None,
    ) -> Iterator[tuple[int, float | None, dict[float, SweepPoint | SameMaturity]]]:
        """
        Every "Rebalance until" choice and minimum price movement of one (band, k) cell, simulating only the runs that differ.

        The grid has one row per choice (self.maturity_days, ascending) and,
        in each row, one cell per minimum price movement: no minimum first,
        then each of self.min_moves, ascending. The row before the first is
        the runs at "maturity" (no days limit), one per minimum, which the
        caller has already read and hands over as `starts`, so none of them
        is simulated again. All the grid keeps of a run is which run it is
        and, for each add-on and each trim the run made, how far the price
        had moved before it (SweepPoint.moves) and how many days its
        position's later market had left (SweepPoint.rebalance_days_left).
        Every (choice, minimum, cap) is then one of two things:
          * SameMaturity(m0, d0) — exactly a run the grid already has for
            that cap. It tries two: first the run of the cell above (the
            same minimum at the choice before; in the first row, the
            `starts` run of that minimum), then the run of the cell to the
            left (the minimum before, at this choice). The cell is that run
            when every add-on and every trim the run made came after a move
            this minimum lets through (config.price_move_reached) and with
            at least this choice's days left (config.days_left_reached):
            the two tests the walk itself asks before a trim and before an
            add-on. A run that made neither always qualifies; a day the run
            could not count (None) never does. Nothing is simulated;
          * a point — simulated at this choice and minimum, the caps that
            cannot change the run sharing one simulation (CapSweep). Later
            cells of that cap can name it.
        A cell that equals a SameMaturity's run names that run itself, so
        every name is a `starts` run (d0 None) or a point already yielded
        for the same cap.

        Why a SameMaturity is exact. It is move_grid's reasoning, in both
        directions at once. The run named was made at a minimum no larger
        than this cell's and at a choice no stricter: the cell above and the
        cell to the left are each no stricter, and so is any run they name.
        Follow the named run and a run at this cell side by side, one
        weekly checkpoint at a time. While they have made the same trades
        they hold the same positions, each last traded on the same day, so
        the wait after a trade holds back the same positions in both, and
        each position's price move and days left read the same in both (the
        days depend only on what is held and the date). A position the
        named run holds back, this cell holds back too: both tests only get
        harder as the minimum and the days limit grow. Trims come first at
        a checkpoint: a trim the named run made passes both of this cell's
        tests (its move and its days are in the record, which the condition
        above covers) and, everything else being equal, sells the same
        amount; a position it looked at and did not trim is not trimmed
        here either, whether it is looked at here or held back. Then
        add-ons, the same way: an add-on it made passes both tests here and
        is sized the same; one it held back is held back here; one it let
        through and then did not make (no room below its Kelly share, no
        size that fits) changed nothing, which a hold-back here does not
        either. So both make the same trades at that checkpoint, and at the
        next, to the end. An add-on to a lone leg is judged on the held
        leg's days, worked out before the add-on and recorded so; the new
        market it pairs with, which may close later, never counts. Trying
        only the two nearest runs misses none: a run no stricter than this
        cell that it equals is no stricter than the cell above or the cell
        to the left either, so that cell is the same run, with the same
        records, and those records let this cell name it.

        The tests read prices, trade dates and close dates, never the size
        cap, so the sharing across caps inside each CapSweep is as it is
        without them. Only one cell's points are alive at a time: between
        yields the generator keeps, per cap, the name and records of each
        run of the row above and of this row so far, never a point.

        Args:
            band (tuple[float, float]): One of the setting's bands.
            k (float): One of self.ks.
            tier_floors (bool): Keyword-only. The Tier floors setting.
            caps (Iterable[float] | None): Keyword-only. The caps to cover,
                each one of self.caps; None (default) means every one.
            starts (Mapping): Keyword-only, required. For each cap covered,
                a mapping from each minimum price movement (None for no
                minimum, and every one of self.min_moves) to the records of
                this cell's rebalancing run at "maturity" with that
                minimum: (moves, days left), its SweepPoint.moves and
                SweepPoint.rebalance_days_left. They must be those very
                runs' records — the same band, k, Tier floors setting, cap
                and minimum (a run move_grid named for a minimum is that
                minimum's run) — since every SameMaturity is decided from
                them and nothing here can check where they came from.
            stats (dict | None): Keyword-only. When given, its "simulated"
                and "reused" counts are raised by the cap points this call
                simulated and shared across caps (CapSweep's counters) and
                its "same" count by the cells yielded as SameMaturity, for a
                report's log line.

        Yields:
            tuple[int, float | None, dict[float, SweepPoint | SameMaturity]]:
                (choice, minimum, cap -> the "all" point rebalancing only
                with at least that many days left and after that move, or a
                SameMaturity naming the run it equals), for every choice of
                self.maturity_days, ascending, and in each, no minimum
                (None) and then every minimum of self.min_moves, ascending;
                on a family without minimums, (choice, None) alone. Nothing
                on a family without choices.

        Raises:
            ValueError: On the first step: as sweep(); for a k the family
                does not hold; and for `starts` that lacks a cap covered or
                one of its minimums, or holds for one something other than
                a run's (moves, days left): None for either (a run that does
                not rebalance), or the two of different lengths. From
                CapSweep, for a cell with no end day, at the first
                simulation the cell needs.
            KeyError: On the first step, for a band the setting does not hold.
        """
        # Checked as sweep() checks them, here because a cell may need no
        # simulation at all; its caps are the ones asked for, ascending
        setting = self.sweep(tier_floors=tier_floors, caps=caps)
        chosen = setting.caps
        if band not in setting.entries_by_band:
            raise KeyError(band)
        if k not in setting.ks:
            # Every run may already be in `starts`, so a k the family does
            # not hold is refused here rather than never
            raise ValueError(f"k {k!r} is not one of {setting.ks}")
        if stats is not None:
            for key in ("simulated", "reused", "same"):
                stats.setdefault(key, 0)
        if not self.maturity_days:
            return
        minimums = (None, *self.min_moves)

        def start(cap: float, min_move: float | None) -> tuple | None:
            """starts' (moves, days left) for one cap and minimum, as tuples; None when it has none."""
            try:
                moves, days_left = starts[cap][min_move]
                moves, days_left = tuple(moves), tuple(days_left)
            except (KeyError, TypeError, ValueError):
                # No entry, or not a pair of sequences (None included)
                return None
            # One move and one day count per add-on and trim made
            return (moves, days_left) if len(moves) == len(days_left) else None

        records = {(cap, min_move): start(cap, min_move)
                   for cap in chosen for min_move in minimums}
        missing = [key for key, record in records.items() if record is None]
        if missing:
            raise ValueError(
                f"starts has no (moves, days left) for (size cap, minimum) {missing!r}: it "
                "must give, for every cap covered and every minimum (None and each of "
                f"{self.min_moves}), that rebalancing run's records at maturity (None is a "
                "run that does not rebalance)")
        # Per cap and minimum, the run of the row above: (the SameMaturity
        # naming it, the move and the days left behind each add-on and trim
        # it made). At first the runs at maturity
        above: dict[float, dict[float | None, tuple]] = {
            cap: {min_move: (SameMaturity(min_move, None), *records[cap, min_move])
                  for min_move in minimums}
            for cap in chosen}
        del records

        def covers(run: tuple, min_move: float | None, min_days: int) -> bool:
            """Whether every add-on and trim `run` made is still made at this minimum and choice."""
            _name, moves, days_left = run
            # The walk's own two tests: what the run made is still let
            # through, and what it held back stays held back
            return (all(price_move_reached(move, min_move) for move in moves)
                    and all(days_left_reached(left, min_days) for left in days_left))

        def read(min_days: int, min_move: float | None, wanted) -> dict:
            """One sweep's cell at one choice and minimum over the caps wanted, counted into stats."""
            swept = self.sweep(tier_floors=tier_floors, min_move=min_move,
                               rebalance_min_days_to_maturity=min_days, caps=wanted)
            cell = swept.cell(band, k)
            if stats is not None:
                stats["simulated"] += swept.simulated
                stats["reused"] += swept.reused
            return cell

        def cells_at(min_days: int, min_move: float | None, row: dict) -> dict:
            """Every cap of one (choice, minimum): a SameMaturity, or a simulated point; each cap's run joins `row`."""
            out: dict[float, SweepPoint | SameMaturity] = {}
            needed = []
            for cap in chosen:
                # The cell above, then (after the row's first cell) the cell
                # to the left: this row's latest run
                nearest = [above[cap][min_move]]
                if row[cap]:
                    nearest.append(next(reversed(row[cap].values())))
                run = next((run for run in nearest if covers(run, min_move, min_days)), None)
                if run is None:
                    needed.append(cap)
                else:
                    out[cap] = run[0]
                    row[cap][min_move] = run
            if needed:
                cell = read(min_days, min_move, needed)
                for cap in needed:
                    point = cell[cap]["all"]
                    out[cap] = point
                    row[cap][min_move] = (SameMaturity(min_move, min_days), point.moves,
                                          point.rebalance_days_left)
            if stats is not None:
                stats["same"] += sum(isinstance(v, SameMaturity) for v in out.values())
            return {cap: out[cap] for cap in chosen}

        for min_days in self.maturity_days:
            # Per cap, this row's runs by minimum, in the order read
            row: dict[float, dict[float | None, tuple]] = {cap: {} for cap in chosen}
            for min_move in minimums:
                # Built inside the call, so between yields this frame holds no point
                yield min_days, min_move, cells_at(min_days, min_move, row)
            above = row

    def entry_events(self) -> set[tuple[str, str]]:
        """
        Every (event ticker, fallback category) a rebalancing run's trades could carry.

        Over both Tier floors settings' entries, every qualifying Monday of
        each (_entry_events): a trim frees cash and an add-on spends it, so
        a rebalancing run can trade a pair no other scenario traded, and a
        report must list its category and tag before any cell is simulated.

        Returns:
            set[tuple[str, str]]: (event ticker, category) pairs.
        """
        return _entry_events(self.entries_by_band) | _entry_events(self.off_entries_by_band)


@dataclass(frozen=True)
class CloseSweep:
    """
    The other "Skip if closing within" choices: every scenario of the filter bar's first four menus at each, simulated on demand.

    The backtest's main results apply the run's own "Skip if closing
    within" choice (BacktestSweep.buy_min_days_to_close: 7 days unless a run
    says otherwise). This family holds the entries of every OTHER choice of
    the menu (config.BUY_MIN_DAYS_TO_CLOSE_CHOICES: 0 for off, 3, 7 and 14
    days), which Phase 1 of _sweep_from_candidates found at every band and,
    with the tier-floors-off family, at every binding band with the tier
    floors off, so a report can show each choice's results at every spread
    band, Tier floors setting, k and size cap. Nothing is simulated while
    the backtest runs: sweep() builds, for one choice and Tier floors
    setting, a plain CapSweep over that choice's entries, and cell() reads
    one (band, k) cell of it, every cap, the "all" population only. Every
    simulation here neither adds to held pairs, trims nor sells, and none
    runs the split-half or top-event check, which are reported for the
    run's own choice only.

    No eager run applies another choice, so such a CapSweep has no eager
    point to take its curves' last day from, and a CapSweep with no setting
    of its own would quietly end a cell with no end day on whatever day
    (UTC) the cell is read. So each cell ends on the day the run's own
    eager "all" point of the same (band, k) ended (end_dates /
    off_end_dates), and sweep() itself refuses (ValueError) a setting whose
    map lacks a day for any of its (band, k) cells, so no cell can be read
    around that check. Each cap is simulated until one reaches the cap the
    walk stops depending on, which every larger cap shares (CapSweep).

    Retention: each choice's own entry dicts (a rescan makes new ones),
    one per band per entry. Their market dicts are corpus records the run's
    own entries share wherever a pair enters at both, and their quotes are
    the one LegQuotes per market every record shares; a choice below the
    run's own (off, or 3 days under a 7-day run) also keeps the pairs that
    enter only there. Not measured on a full corpus.

    Attributes:
        days (tuple[int, ...]): The choices besides the run's own,
            ascending, 0 for off (_resolve_close_choices): the menu's own
            values, which every map here is keyed by.
        own_days (int): The run's own choice, 0 for off; its results are the
            main ones, never this family's.
        caps (tuple[float, ...]): The size caps of every scenario (the
            size-cap sweep's, or the run's own alone).
        primary_cap (float): The run's own cap.
        bands (tuple): The tier-on bands.
        off_bands (tuple): The bands a deadline-gap tier binds at, re-run
            with the tier floors off; () without the tier-floors-off family.
        ks (tuple[float, ...]): The k grid.
        primary_k (float): The run's own k.
        start_date (date): The backtest's start date.
        initial_balance (float): The balance every simulation starts from.
        entries_by_days (dict): Choice -> band -> that choice's tier-on
            entries. Not in repr.
        off_entries_by_days (dict): Choice -> binding band -> that choice's
            tier-off entries; {} without the tier-floors-off family. Not in
            repr.
        end_dates (dict): (band, k, "all") -> the day the run's own tier-on
            eager point's curve ended. Not in repr.
        off_end_dates (dict): The same for the tier-off family. Not in repr.
    """
    days: tuple[int, ...]
    own_days: int
    caps: tuple[float, ...]
    primary_cap: float
    bands: tuple
    off_bands: tuple
    ks: tuple[float, ...]
    primary_k: float
    start_date: date
    initial_balance: float
    entries_by_days: dict = field(repr=False)
    off_entries_by_days: dict = field(repr=False)
    end_dates: dict = field(repr=False)
    off_end_dates: dict = field(repr=False)

    def __post_init__(self) -> None:
        """
        Refuse choices that name the run's own, or entry maps that do not hold exactly the choices.

        Raises:
            ValueError: If own_days is one of days (its results are the
                main ones), or entries_by_days does not hold exactly the
                choices of days, or off_entries_by_days does not hold
                exactly them on a family with tier-off bands (and nothing
                on one without).
        """
        if self.own_days in self.days:
            raise ValueError(
                f"CloseSweep's days {self.days!r} name the run's own choice "
                f"{self.own_days!r}, whose results are the main ones")
        if set(self.entries_by_days) != set(self.days):
            raise ValueError(f"CloseSweep's entries are for {sorted(self.entries_by_days)!r}, "
                             f"not its days {self.days!r}")
        wanted = set(self.days) if self.off_bands else set()
        if set(self.off_entries_by_days) != wanted:
            raise ValueError(f"CloseSweep's tier-off entries are for "
                             f"{sorted(self.off_entries_by_days)!r}, not {sorted(wanted)!r}")

    def sweep(self, days: int, *, tier_floors: bool = True,
              caps: Iterable[float] | None = None) -> CapSweep:
        """
        The lazy size-cap sweep at one "Skip if closing within" choice and Tier floors setting.

        Args:
            days (int): One of self.days (0 for off).
            tier_floors (bool): Keyword-only. True (default) for the tier-on
                bands; False for the bands the tiers bind at, re-run with the
                tier floors off.
            caps (Iterable[float] | None): Keyword-only. The caps to simulate,
                each one of self.caps; None (default) means every one.

        Returns:
            CapSweep: Over that choice's entries at that setting's bands,
                every k and the caps chosen, the "all" population only, with
                no eager point and no checks, each cell ending on its eager
                twin's day; it neither adds to held pairs, trims nor sells.
                Nothing is simulated until one of its cells is read.

        Raises:
            ValueError: For a choice not in self.days (the run's own
                included: its results are the main ones; a bool or 7.0 too),
                tier floors off on a run without the tier-floors-off family,
                a cap not in self.caps, or an end-date map with no day for
                one of the setting's (band, k) cells.
        """
        # type() is int as well, since True and 7.0 compare equal to 1 and 7
        if type(days) is not int or days not in self.days:
            own = (" (the run's own choice, whose results are the main ones)"
                   if type(days) is int and days == self.own_days else "")
            raise ValueError(f"\"Skip if closing within\" {days!r}{own} is not one of "
                             f"{self.days}")
        if not tier_floors and not self.off_bands:
            raise ValueError("this run has no tier-floors-off family to skip closing in")
        chosen = self.caps if caps is None else tuple(sorted(set(caps)))
        if any(cap not in self.caps for cap in chosen):
            raise ValueError(f"size caps {chosen!r} are not all among {self.caps}")
        bands = self.bands if tier_floors else self.off_bands
        end_dates = self.end_dates if tier_floors else self.off_end_dates
        # A CapSweep with no setting of its own ends a cell with no end day on
        # today, so a missing day is refused here, before any cell is read
        missing = [(band, k) for band in bands for k in self.ks
                   if end_dates.get((band, k, "all")) is None]
        if missing:
            raise ValueError(f"no end day recorded for the (band, k) cells {missing!r}: "
                             "their curves would end on whatever day they were read")
        return CapSweep(
            caps=chosen, primary_cap=self.primary_cap, bands=tuple(bands), ks=self.ks,
            primary_k=self.primary_k, start_date=self.start_date,
            initial_balance=self.initial_balance, split_date=None, checks=False,
            entries_by_band=(self.entries_by_days if tier_floors
                             else self.off_entries_by_days)[days],
            eager={}, tier_floors=tier_floors, end_dates=end_dates)

    def cell(self, days: int, band: tuple[float, float], k: float, *,
             tier_floors: bool = True) -> dict[float, dict[str, SweepPoint]]:
        """
        One (band, k) cell, every size cap, at one "Skip if closing within" choice.

        Args:
            days (int): One of self.days (0 for off).
            band (tuple[float, float]): One of the setting's bands.
            k (float): One of self.ks.
            tier_floors (bool): Keyword-only. The Tier floors setting.

        Returns:
            dict[float, dict[str, SweepPoint]]: cap -> {"all": point}.

        Raises:
            ValueError: As sweep(), and for a k not in self.ks, whose cell
                has no end day either.
            KeyError: For a band the setting does not hold.
        """
        if k not in self.ks:
            raise ValueError(f"k {k!r} is not one of {self.ks}")
        return self.sweep(days, tier_floors=tier_floors).cell(band, k)


@dataclass
class CategoryKResults:
    """
    What the backtest found for per-category k (DR-80): the table, its four runs and its forecast scores.

    Per-category k sizes, adds to and trims each pair at the k measured on
    its own Kalshi category's candidates in the band of its mid spread,
    rather than at one k for every pair. _category_k_results builds this
    from the candidates per-category k's own rules find (tier floors off,
    spread band 0-1, "Skip if closing within" off). Each Monday of its runs
    reads a table built only from candidates settled before it (a
    walk-forward table), once CATEGORY_K_MIN_TABLE_CANDIDATES (100) have
    settled; the Mondays before read the all-time table, which knows
    outcomes that came later. When fewer than 100 settle before the run's
    last Monday, the walk-forward tables never start, so nothing is run or
    scored: runs and both score sums are None, and only the table and the
    counts are kept.

    The four runs' points live here alone: never in BacktestSweep.points,
    scenarios, a CapSweep or any other family, and never handed to the
    checks that re-simulate a point at its k (the split-half and
    excluding-top-event checks, a size-cap cell). Each run's k (SweepPoint.k)
    is the run's own single k, stamped but never used: each pair was sized
    at its own k from a day's table, which the point names by its
    category_k_digest.

    The forecast scores compare the table's forecast with the run's own
    single k's over one set of candidates (the scored set): those priced on
    a Monday that reads a walk-forward table, which that day's table gives a
    k (a band and a listed category). Each sum is _forecast_score_sums',
    the one forecast definition; dividing both by `scored`
    (_mean_forecast_scores) gives the Brier score and the log loss. The
    other candidates are counted by why they were left out, each under the
    first reason that applies, in this order: no band (a mid spread in no
    band), priced by the all-time table, no listed category, no table that
    day (the day's walk-forward table was too large to keep).

    Attributes:
        table (KTable): The all-time table: built from every candidate whose
            band and settlement day can be read. It is the table a live run
            would be offered, and each Monday before first_walk_forward_day
            read it.
        runs (dict[str, SweepPoint] | None): The four runs: "no" (Rebalance
            no), "maturity" (Rebalance yes until maturity), and one per other
            "Rebalance until" choice of config.REBALANCE_MATURITY_DAYS, keyed
            by its days as text ("1" and "7": until 1 day and until 7 days
            before maturity). None when the option was not run.
        first_walk_forward_day (date | None): The first day that read a
            walk-forward table: the day after the 100th candidate's
            settlement day. None when fewer than 100 settled.
        last_monday (date | None): The run's last Monday checkpoint (the
            last config.SCHEDULED_RUN weekday from the start date to the
            day its curves end on); None when the window holds none.
        all_time_mondays (int): How many of the run's Monday checkpoints
            came before first_walk_forward_day and so read the all-time
            table (every one of them when it is None).
        candidates (int): Every candidate measured: the k-hat observations
            of the option's entries.
        table_candidates (int): Those the tables count: with a band and a
            settlement day (_DayTables.candidate_count); the all-time
            table's overall count.
        no_category (int): Of table_candidates, how many Kalshi's /series
            listing gives no category; they count toward their band's and
            the overall k only.
        settled_before_last_monday (int): Of table_candidates, how many
            settled before last_monday (_DayTables.known_before); the
            walk-forward tables need CATEGORY_K_MIN_TABLE_CANDIDATES of
            them.
        cells_at_zero (int): The table's category cells at k = 0 (whatever
            the k's source), whose pairs read as always paying and are
            bought at the full size cap.
        cells_at_one (int): The table's category cells at k = 1, whose pairs
            are never bought.
        size_cap (float): The per-trade cap the four runs used, as a
            fraction in (0, 1]; 1.0 is no cap.
        cap_source (str): Where it came from: "saved live defaults" (the
            run read them) or "the run's own" (it did not).
        single_k (float): The run's own single k, which the table's forecast
            is scored against.
        table_score_sums (tuple[float, float] | None): The table's forecast
            over the scored set: (sum of squared errors, sum of log losses).
            None when nothing was scored.
        single_k_score_sums (tuple[float, float] | None): The single k's,
            over the same set. None when nothing was scored.
        scored (int): How many candidates both sums run over.
        left_no_band (int): Candidates left out of the scores with no band.
        left_all_time (int): Left out as priced on a Monday that read the
            all-time table, which counts their own outcome.
        left_no_category (int): Left out with no listed category, so no
            table gives them a k.
        left_no_table (int): Left out because the day's table could not be
            built (too large to keep).
    """
    table: KTable
    runs: dict[str, SweepPoint] | None
    first_walk_forward_day: date | None
    last_monday: date | None
    all_time_mondays: int
    candidates: int
    table_candidates: int
    no_category: int
    settled_before_last_monday: int
    cells_at_zero: int
    cells_at_one: int
    size_cap: float
    cap_source: str
    single_k: float
    table_score_sums: tuple[float, float] | None = None
    single_k_score_sums: tuple[float, float] | None = None
    scored: int = 0
    left_no_band: int = 0
    left_all_time: int = 0
    left_no_category: int = 0
    left_no_table: int = 0

    @property
    def table_scores(self) -> tuple[float, float] | None:
        """
        The table's forecast scores over the scored set.

        Returns:
            tuple[float, float] | None: (Brier score, log loss), each sum
                divided by scored; None when nothing was scored.
        """
        return _mean_forecast_scores(self.table_score_sums, self.scored)

    @property
    def single_k_scores(self) -> tuple[float, float] | None:
        """
        The single k's forecast scores over the same set.

        Returns:
            tuple[float, float] | None: (Brier score, log loss), each sum
                divided by scored; None when nothing was scored.
        """
        return _mean_forecast_scores(self.single_k_score_sums, self.scored)


@dataclass
class BacktestSweep:
    """
    Everything one backtest run produces across every interval discount — and,
    when the spread-band sweep is on, across every band of the grid (and, with
    tier_off_sweep, again with the deadline-gap tier floors off at every band
    they bind).

    Returned by run_backtest_sweep(). One preparation pass (the expensive,
    network-bound half, _prepare_candidates) feeds every point here, so the
    whole aggregate costs one fetch, one _find_entry pass per band (and a
    second at each band the tier floors bind, on a tier-off sweep), and one
    sizing/selection pass per simulated scenario.

    Attributes:
        primary (SweepPoint): The point at the effective discount and the
            primary spread band — the run's actual result, and the one a
            caller that wants a single answer should read. It is the SAME
            object as the matching entry of points (and of scenarios, on a
            band sweep), never a copy. There is deliberately no separate
            primary_k field: primary.k already carries the resolved discount,
            and a second copy could disagree with it.
        points (list[SweepPoint]): The primary band's k sweep, population
            "all": one point per swept discount, ascending by k, always
            including primary. A single-element list when sweeping is off or
            the run was infeasible. Unchanged by the band sweep — every object
            here is also in scenarios, never simulated twice.
        calibration (IntervalCalibration | None): The empirical-discount
            measurement over the PRIMARY band's entries, or None when there
            was no time-series candidate to measure. It hangs off the sweep
            rather than off any point because it is k-independent — one
            measurement valid for every k at that band (see
            _interval_calibration). The same object as
            calibrations_by_band[primary.spread_band] on a feasible run.
        label_coverage (OutcomeLabelCoverage | None): The outcome-label census
            over this run's eligible-market corpus, or None when no census was
            taken (the Monday-feasibility short-circuit skips the fetch
            entirely, and a hand-built sweep never had a corpus). It hangs off
            the sweep for exactly the reason `calibration` does: one
            measurement over one corpus, k-independent, valid at every point.
            DEFAULTED, so a hand-built sweep may omit it — but a caller that
            omits it renders "not measured" on the dashboard rather than the
            caveat, so the two production constructions — the infeasible
            branch of run_backtest_sweep() and _sweep_from_candidates() — must
            always pass it.
        scenarios (list[SweepPoint]): Every simulated (band, k) cell of a
            band sweep, band by band in ascending band order and ascending k
            within a band: the "all" point, then a "time_series", a "ladder"
            and a "cross" point for each of those populations that is
            non-empty at that band. Every "all" and "time_series" point
            carries halves, and ex_top_event whenever one of its trades names
            an event. Every object in points is in here (the primary band's
            "all" points).
            [] when the band sweep is off OR the window was infeasible —
            label_coverage (None only on an infeasible window) tells the two
            apart.
        calibrations_by_band (dict): Band -> that band's own
            IntervalCalibration (or None), keyed by the RESOLVED band tuple,
            each labelling its tiers with the floor that band actually
            applied. Always holds the primary band on a feasible run; every
            grid band on a band sweep; {} on an infeasible window.
        same_event_ladders (bool | None): The RESOLVED ladder setting the
            run's pairs were extracted and entered under — the flag
            decides which pairs exist, so a report must say which it was.
            None means not recorded (a hand-built sweep).
        split_date (date | None): The date the split-half check (SweepPoint.
            halves) splits entries at — the median_low of the primary band's
            TIME-SERIES entries' first qualifying Mondays, which do not depend
            on k, or the window's midpoint when that band has none. One date
            for every scenario and both checked populations, so every cell's
            halves cover the same two stretches of history. None when the band
            sweep is off or the window was infeasible.
        corpus_provenance (CorpusProvenance | None): What this run's
            settled-market corpus covers: when it was assembled or last
            extended — it holds nothing settled after that, while the window
            nominally runs to today — whether it came from an earlier run's
            cache (assembled earlier the same UTC day), when it was last
            assembled in full if it was extended since, and the archive
            cutoff AS OF that assembly (information only). It hangs off the
            sweep for the reason label_coverage does: one fact about one
            corpus, valid at every point. The dashboard renders it under the
            Period line whether healthy or not (absence must never be
            the only signal).
            None when not recorded: the feasibility short-circuit (no fetch),
            a test that stubs the fetch with a plain list, or a hand-built
            sweep. DEFAULTED, like
            label_coverage, so a hand-built sweep may omit it; the one
            production construction that has a corpus
            (_sweep_from_candidates) always passes it.
        config_same_event_ladders (bool | None): The ladder switch as this
            process's config set it (backtester's binding of
            config.TIME_SERIES_SAME_EVENT_LADDERS) — the value this
            checkout's live finder would run with — so a report can say
            whether the run replays that rule. None = not recorded (a
            hand-built sweep). DEFAULTED like label_coverage; both
            production constructions must pass it.
        tier_off_scenarios (list[SweepPoint]): The tier-off family: every
            tier-bound band x k cell (_tier_floors_bind — on the shipped grid
            the bands with a floor below 0.30) simulated again with the
            deadline-gap tier floors off, i.e. at the band floor alone, in the
            same order and shape as scenarios — the "all" point, then its
            non-empty "time_series", "ladder" and "cross" points, the "all"
            and "time_series" points carrying halves split at the ONE
            split_date and, where they traded an event, ex_top_event. Every
            point here has tier_floors False. A band whose floor is at or
            above both tiers has no twin: its tier-on cells ARE its tier-off
            cells. [] unless run_backtest_sweep(tier_off_sweep=True) — which
            the CLI turns on together with the band sweep — ran on a feasible
            window (the Monday-feasibility short-circuit returns it empty).
        tier_off_calibrations_by_band (dict): Band -> the tier-off entries'
            own IntervalCalibration (or None), each bucket labelled with the
            floor alone. Its keys are exactly the tier-bound bands, and the
            dashboard reads them as "simulated again": a band that is absent
            AND where _tier_floors_bind is False counts as its own tier-on
            run. {} unless tier_off_sweep ran on a feasible window.
        cap_sweep (CapSweep | None): Every other per-trade size cap of
            SIZE_CAP_SWEEP, simulated lazily, one (band, k) cell at a time,
            by whoever reads it (see CapSweep). None when the size-cap sweep
            was off — run_backtest_sweep's default, and the infeasible
            window. Every point above is the run's own cap
            (config.BUDGET_FRACTION) whether or not this is set; setting it
            simulates nothing during the run itself. Appended with a
            default, so no construction moves.
        tier_off_cap_sweep (CapSweep | None): The same lazy size-cap sweep
            over the tier-floors-off family (tier_floors False): its binding
            bands, every k, every cap, seeded from tier_off_scenarios' own
            points (never a tier-on one, and cap_sweep is never seeded from
            one of these). None unless BOTH cap_sweep and tier_off_sweep ran
            on a feasible window with at least one binding band; like
            cap_sweep it simulates nothing during the run. Its primary-cap
            points ARE the tier_off_scenarios objects. Appended with a
            default, so no construction moves.
        live_tier_floors (bool | None): The saved live defaults' tier_floors,
            from run_backtest_sweep's one fail-soft pre-fetch read
            (_live_settings_for_report); reporting only, blind to main.py's
            per-run overrides. None, with the other live_* fields, when no
            live defaults are saved, the saved file is refused, or on a
            hand-built sweep.
        live_spread_band (tuple[float, float] | None): The saved live
            defaults' spread_band.
        live_exclude_categories (tuple[str, ...] | None): The saved live
            defaults' exclude_categories; None means no category is excluded
            when live_tier_floors is recorded.
        live_exclude_tags (tuple[str, ...] | None): The saved live defaults'
            exclude_tags; None means no tag is excluded when live_tier_floors
            is recorded.
        live_origin (str | None): Where the saved live defaults were read
            (LiveSettings.origin: the file, when and from what it was saved),
            from the same read; reporting only.
        live_interval_discount (float | None): The saved live defaults' k,
            from the same read; reporting only (this run sized at its own k,
            primary.k).
        live_size_cap (float | None): The saved live defaults' per-trade cap,
            from the same read: the cap per-category k's four runs size at
            (CategoryKResults.size_cap); for the run's own points reporting
            only (they sized at their own, primary.size_cap).
        live_rebalance (bool | None): Whether the saved live defaults
            rebalance held pairs (add to them and sell them down to their
            Kelly size), from the same read; reporting only (this run's own
            points never do).
        live_min_price_move (float | None): Their minimum price movement,
            up or down, before a rebalance, in dollars; None for no minimum
            (or not recorded).
        live_rebalance_min_days_to_maturity (int | None): Their "Rebalance
            until" setting: the fewest days a held position's later market
            may be from its close for a rebalance (1 or 7); None for
            "maturity", no days limit (or not recorded).
        live_sell_at (float | None): The saved live defaults' sell level, a
            share of potential profit; None if they never sell (or not recorded).
            Reporting only: this run's own points never sell.
        live_sell_min_days (int | None): Their minimum of days before
            maturity; None for no minimum (or not recorded).
        live_buy_min_days_to_close (int | None): Their "Skip if closing
            within" days (3, 7 or 14); None for off (or not recorded).
            Reporting only: this run applied its own minimum
            (buy_min_days_to_close).
        live_category_k (KTable | None): Their per-category k table (one k
            per Kalshi category in each band of mid spread); None for off (or
            not recorded). Reporting only: this run sized at its own k
            (primary.k), or per-category k's four runs at the table they
            built from the run's own candidates, never at this one. A plain
            default, so a hand-built sweep may leave it out.
        entry_checkpoint (str | None): SCHEDULED_RUN.label() of the schedule
            the entry checkpoints were placed by (e.g. "Monday 09:00
            America/Los_Angeles"), for the dashboard header. None = not
            recorded (a hand-built sweep).
        sell_sweep (SellSweep | None): The dashboard's "Sell" family: every
            sell level (config.TAKE_PROFIT_LEVELS), each with every minimum of
            days before maturity (config.TAKE_PROFIT_MIN_DAYS), of every
            scenario that neither adds to held pairs nor trims, simulated
            when the dashboard reads it. None unless
            run_backtest_sweep(sell_sweep=True) ran on a feasible window.
        rebalance_sweep (RebalanceSweep | None): The dashboard's "Rebalance"
            family: every scenario with held pairs topped up to and sold
            down to their Kelly size (adding and trimming together),
            simulated when the dashboard reads it. None unless
            run_backtest_sweep(rebalance_sweep=True) ran on a feasible
            window. With move_sweep=True too, its min_moves hold every
            minimum price movement of config.MIN_PRICE_MOVES an add-on or a
            trim can be made to wait for; otherwise they are empty. With
            maturity_sweep=True, its maturity_days hold the "Rebalance
            until" choices besides "maturity" (config.REBALANCE_MATURITY_DAYS);
            otherwise they are empty.
        depth_model (DepthModel | None): The depth model every trade's
            synthetic order book came from (which snapshots, how many
            ladders, when they were taken), for the page's header; None when
            the run had none, so every trade filled at the top of the book.
        scheduled_close (bool | None): Whether the run read each market's
            scheduled close where a live run reads its close (the resolved
            config.BACKTEST_SCHEDULED_CLOSE, or backtest.py's override);
            None = not recorded (a hand-built sweep).
        stale_quote_max_age (float | bool | None): The stale-quote limit the
            run traded under, in seconds (the resolved
            config.BACKTEST_STALE_QUOTE_MAX_AGE_SECONDS, or backtest.py's
            override); False when the check was off; None = not recorded (a
            hand-built sweep).
        max_volume_share (float | bool | None): The volume cap the run traded
            under, the share of the next window's traded contracts a buy or
            a sale may take (the resolved config.BACKTEST_MAX_VOLUME_SHARE,
            or backtest.py's override); False when the cap was off; None =
            not recorded (a hand-built sweep).
        buy_min_days_to_close (int | bool | None): The "Skip if closing
            within" days every entry pass of the run applied: a pair was
            bought only at a Monday checkpoint at least that many days
            before both its markets closed (the resolved
            config.BUY_MIN_DAYS_TO_CLOSE_DEFAULT, or backtest.py's override);
            False when the rule was off; None = not recorded (a hand-built
            sweep). Both production constructions record it.
        extra_data_report (ExtraDataReport | None): What the pair markets'
            side data says against the pairing rules, the integrity checks'
            failures, the candle anomalies and how many pair markets use a
            scheduled close, as counts; report only. None = not recorded (a
            hand-built sweep, or the Monday-infeasible window).
        close_sweep (CloseSweep | None): The other "Skip if closing within"
            choices: every choice of config.BUY_MIN_DAYS_TO_CLOSE_CHOICES
            besides the run's own (buy_min_days_to_close), each with its own
            entries at every band and Tier floors setting, its results at
            every k and size cap simulated when a report reads them (the
            "all" population only, never adding, trimming or selling). None
            unless run_backtest_sweep(close_sweep=True) ran on a feasible
            window. Every other field here is the run's own choice's.
        category_k (CategoryKResults | None): Per-category k's results: the
            all-time table, the four runs (Rebalance no, and yes until
            maturity, 1 day and 7 days) and the forecast scores. Its runs'
            points are held there alone, out of points, scenarios and every
            other family, since each pair in them was sized at its own k
            rather than at the point's k. None unless
            run_backtest_sweep(category_k_sweep=True) ran on a feasible
            window and a table could be built (Kalshi's category listing
            was read, at least one candidate had a band and a settlement
            day, and the all-time table was small enough to keep,
            config.K_TABLE_MAX_BYTES).
    """
    primary: SweepPoint
    points: list[SweepPoint]
    calibration: IntervalCalibration | None
    label_coverage: OutcomeLabelCoverage | None = None
    scenarios: list[SweepPoint] = field(default_factory=list)
    calibrations_by_band: dict[tuple[float, float], IntervalCalibration | None] = field(
        default_factory=dict)
    same_event_ladders: bool | None = None
    split_date: date | None = None
    corpus_provenance: CorpusProvenance | None = None
    config_same_event_ladders: bool | None = None
    tier_off_scenarios: list[SweepPoint] = field(default_factory=list)
    tier_off_calibrations_by_band: dict[tuple[float, float], IntervalCalibration | None] = field(
        default_factory=dict)
    cap_sweep: CapSweep | None = None
    tier_off_cap_sweep: CapSweep | None = None
    live_tier_floors: bool | None = None
    live_spread_band: tuple[float, float] | None = None
    live_exclude_categories: tuple[str, ...] | None = None
    live_exclude_tags: tuple[str, ...] | None = None
    entry_checkpoint: str | None = None
    live_origin: str | None = None
    live_interval_discount: float | None = None
    live_size_cap: float | None = None
    # The saved live defaults' rebalance, min_price_move,
    # rebalance_min_days_to_maturity, sell_at and sell_min_days
    live_rebalance: bool | None = None
    live_min_price_move: float | None = None
    live_rebalance_min_days_to_maturity: int | None = None
    live_sell_at: float | None = None
    live_sell_min_days: int | None = None
    # The saved live defaults' "Skip if closing within" days (None: off or not recorded)
    live_buy_min_days_to_close: int | None = None
    # The saved live defaults' per-category k table (None: off or not recorded)
    live_category_k: KTable | None = None
    # The dashboard's "Sell" family, lazy (None unless run_backtest_sweep(sell_sweep=True))
    sell_sweep: SellSweep | None = None
    # The depth model the trades' synthetic books came from (None: top of the book)
    depth_model: DepthModel | None = None
    # The dashboard's "Rebalance" family, lazy (None unless run_backtest_sweep(rebalance_sweep=True))
    rebalance_sweep: RebalanceSweep | None = None
    # Whether the run read each market's scheduled close (None: not recorded)
    scheduled_close: bool | None = None
    # The stale-quote limit in seconds (False: the check was off; None: not recorded)
    stale_quote_max_age: float | bool | None = None
    # The volume cap's share (False: the cap was off; None: not recorded)
    max_volume_share: float | bool | None = None
    # "Skip if closing within" days (False: the rule was off; None: not recorded)
    buy_min_days_to_close: int | bool | None = None
    # What the side data says about the pairs, as counts (None: not recorded)
    extra_data_report: ExtraDataReport | None = None
    # The other "Skip if closing within" choices, lazy (None unless
    # run_backtest_sweep(close_sweep=True))
    close_sweep: CloseSweep | None = None
    # Per-category k's table, four runs and scores (None unless
    # run_backtest_sweep(category_k_sweep=True) could build a table)
    category_k: CategoryKResults | None = None


def _settlement_receipt(n: int, outcome_a: str, outcome_b: str, pair_type: str) -> float:
    """
    Compute the gross dollar amount received at settlement for one pair trade.

    Each contract pays exactly $1 when its side wins and $0 otherwise, so the
    receipt is n per leg whose market resolved to the side that leg bought —
    scanner.leg_sides(pair_type) is the only source of the sides — and is
    independent of entry prices.

    time_series (n YES on the earlier market A + n NO on the later market B)
    has exactly three cells:

      A=YES, B=YES: n   [event by A — YES on A pays; NO on B worthless]
      A=NO,  B=NO:  n   [never by B — NO on B pays; YES on A worthless]
      A=NO,  B=YES: 0   [in between — the loss cell; both legs worthless]

    A=YES with B=NO is impossible for a cumulative-deadline pair (YES by the
    earlier deadline implies YES by the later one), so that combination is not
    a payout cell at all: it raises. run_backtest excludes such candidates in
    Pass 1 before ever sizing them, so the guard here is defensive and
    unreachable from the pipeline — it exists so no caller can ever price the
    fourth cell by accident.

    Any other pair_type raises ValueError: scanner.leg_sides gives sides to
    time-series pairs only. The backtest simulates time-series pairs only
    (_simulate_at_discount refuses every other record before scoring it), so
    no trade of another type reaches here from a run.

    Entry cost and taker fees are deliberately NOT deducted here — callers
    subtract them exactly once when computing profit and the equity curve.

    Args:
        n (int): Number of contracts bought on each leg.
        outcome_a (str): Settlement result of market A — "yes" or "no".
        outcome_b (str): Settlement result of market B — "yes" or "no".
        pair_type (str): "time_series" — selects the sides via
            scanner.leg_sides; any other type raises.

    Returns:
        float: Gross settlement receipt in dollars: n per leg that paid.

    Raises:
        ValueError: For a time_series pair whose earlier contract settled YES
            while the later settled NO — a premise violation, never a payout —
            and for any pair_type but "time_series" (scanner.leg_sides).
    """
    if pair_type == "time_series" and outcome_a == "yes" and outcome_b == "no":
        raise ValueError(
            "time-series premise violated: earlier contract settled YES but later settled NO"
        )
    # Sides bought on (market_a, market_b) — the pipeline's single side mapping
    side_a, side_b = leg_sides(pair_type)
    receipt = 0.0
    if outcome_a == side_a:
        # Market A resolved to the side bought there: $1 per contract
        receipt += n
    if outcome_b == side_b:
        # Market B resolved to the side bought there: $1 per contract
        receipt += n
    return receipt


def _leg_prices_for(
    pair_type: str, pA: float, nA: float, pB: float, nB: float,
) -> tuple[float, float]:
    """
    Return the per-contract cost of the side bought on each leg, from the four quotes.

    Dict-world mirror of scanner.leg_prices for the backtester, which carries a
    market's quotes as loose floats rather than a CandidatePair: (pA, nB) for
    a time-series pair (YES on the earlier market A, NO on the later market
    B), the sides scanner.leg_sides gives it. Like scanner.leg_prices, it
    raises for any other pair type: the backtest refuses every record that
    is not time-series before it prices one, so only a bug reaches that.
    These are the top-of-the-book prices: _find_entry and Pass 1's Kelly gate
    read them, and a trade built without fill prices paid them
    (_paid_prices).

    Args:
        pair_type (str): "time_series"; any other value raises.
        pA (float): YES ask of market A, dollars in [0.01, 0.99].
        nA (float): NO ask of market A, dollars in [0.01, 0.99]. Read by no
            time-series leg; taken so every caller hands the four quotes alike.
        pB (float): YES ask of market B, dollars in [0.01, 0.99]. Likewise.
        nB (float): NO ask of market B, dollars in [0.01, 0.99].

    Returns:
        tuple[float, float]: (price_a, price_b) — the quote of the side bought
            on market A and on market B respectively.

    Raises:
        ValueError: For any pair_type but the exact string "time_series".
    """
    if pair_type != "time_series":
        # Reached only by a bug: the backtest refuses every other type before
        # it prices a pair
        raise ValueError(f"not a time-series pair type: {pair_type!r}")
    return pA, nB


def _paid_prices(trade: BacktestTrade) -> tuple[float, float]:
    """
    The average price a trade paid per contract on each leg.

    The one reader of what a trade paid: its fill prices, or, for a trade
    built without them, its two leg quotes (_leg_prices_for), which is what
    a top-of-the-book fill pays.

    Args:
        trade (BacktestTrade): A trade.

    Returns:
        tuple[float, float]: (market A's leg, market B's leg), in dollars.

    Raises:
        ValueError: For a trade built without fill prices whose pair type is
            not time-series (_leg_prices_for).
    """
    if trade.fill_price_a is not None and trade.fill_price_b is not None:
        return trade.fill_price_a, trade.fill_price_b
    return _leg_prices_for(trade.pair_type, trade.entry_pA, trade.entry_nA,
                           trade.entry_pB, trade.entry_nB)


def _open_value(trade: BacktestTrade, day: date) -> float:
    """
    What an open trade is worth at the entry checkpoint on `day`: the one valuation Pass 2 sizes on.

    Each leg counts at the latest usable ask of the side it holds at that
    checkpoint (a YES leg at the YES ask, a NO leg at the NO ask), at its
    payout (1 or 0 per contract) once its market has paid out, and at the
    price it paid (_paid_prices) before that side has had any usable ask
    (LegQuotes.at_checkpoint). A trade with no quotes
    (trade.marks is None, every hand-built trade) is worth exactly its
    total_cost, the value the portfolio carried before trades were valued at
    market. Fees are never part of the value: they are spent.

    Args:
        trade (BacktestTrade): An open trade (it entered on or before `day`
            and pays out after it).
        day (date): A checkpoint date on the trade's legs' weekly grid.

    Returns:
        float: The trade's value in dollars.

    Raises:
        ValueError: From LegQuotes.at_checkpoint, for a day off the legs'
            checkpoint grid (the quotes were taken on another schedule).
    """
    if trade.marks is None:
        return trade.total_cost
    return trade.n * (_leg_mark(trade, 0, day) + _leg_mark(trade, 1, day))


def _leg_mark(trade: BacktestTrade, index: int, day: date) -> float:
    """
    What one contract of one leg of an open trade is worth at the checkpoint on `day`.

    The one reader of a leg's checkpoint quote (LegQuotes.at_checkpoint),
    shared by _open_value (both legs) and _open_leg_stake (one leg): the
    latest usable ask of the side the leg holds, its payout once its market
    has paid out, or the price it paid (_paid_prices) before that side has
    had a usable ask, or when the trade has no quotes at all.

    Args:
        trade (BacktestTrade): An open trade.
        index (int): 0 for its market A leg, 1 for its market B leg.
        day (date): A checkpoint date on the legs' weekly grid.

    Returns:
        float: The leg's value per contract, in dollars.

    Raises:
        ValueError: From LegQuotes.at_checkpoint, for a day off the legs'
            checkpoint grid.
    """
    # Which side the leg holds (scanner.leg_sides, the one definition) and
    # what it paid, for a leg that has had no usable ask yet
    side = leg_sides(trade.pair_type)[index]
    price = _paid_prices(trade)[index]
    if trade.marks is None:
        return price
    return trade.marks[index].at_checkpoint(day, side, price)


def _trade_fee_multipliers(trade: BacktestTrade) -> tuple[float, float]:
    """
    Return the fee multipliers a trade's two legs were charged at, in market order.

    Read by type, so a trade built without them (or a test double) reads 1.0,
    the full fee, on both legs. Every later fee on the trade (a sale, a
    trim, a lone leg's stake) reads its leg's here, so a leg is never charged
    the other leg's multiplier.

    Args:
        trade (BacktestTrade): A trade.

    Returns:
        tuple[float, float]: (market A's multiplier, market B's), each through
            config.confirmed_fee_multiplier.
    """
    return (confirmed_fee_multiplier(getattr(trade, "fee_multiplier_a", 1.0)),
            confirmed_fee_multiplier(getattr(trade, "fee_multiplier_b", 1.0)))


def _open_leg_stake(trade: BacktestTrade, ticker: str, day: date) -> float:
    """
    What one leg of an open trade stakes at the checkpoint on `day`: its value at market plus its fee.

    Read for a lone leg: once an open trade's other market has paid out, only
    this leg is still held, as live's scanner.held_pairs counts a lone held
    leg at its own worth plus its own fees (the other leg's payout is already
    cash). The leg counts at the latest usable ask of the side it holds
    (LegQuotes.at_checkpoint), or at the price it paid when the trade has no
    quotes, plus the exact fee on it (config.fee_leg_exact at the price
    paid: the fee the trade was charged for that leg, or, for a trade a
    Kelly trim has split, the fee a trade of what is left would be charged).

    Args:
        trade (BacktestTrade): An open trade with a leg on `ticker`.
        ticker (str): The leg's market.
        day (date): A checkpoint date on the leg's weekly grid.

    Returns:
        float: The leg's stake in dollars.
    """
    index = 0 if trade.ticker_a == ticker else 1
    # What the leg paid per contract, for the exact fee it was charged (at the
    # leg's own fee multiplier)
    price = _paid_prices(trade)[index]
    return trade.n * _leg_mark(trade, index, day) + fee_leg_exact(
        trade.n, price, multiplier=_trade_fee_multipliers(trade)[index])


# ─── Selling a position early ─────────────────────────────────────────────────

def _resolve_sell_at(sell_at: float | None) -> float | None:
    """
    Check the share of potential profit at which a simulation sells a position.

    Args:
        sell_at (float | None): A share in (0, 1] (0.25 sells once a position
            has made 25% of the profit it could make), or None to never sell.

    Returns:
        float | None: The share as a builtin float, or None.

    Raises:
        ValueError: If sell_at is a bool, not a real number, NaN or outside (0, 1].
    """
    if sell_at is None:
        return None
    return _validated_cap(sell_at, "sell_at")


def _resolve_sell_levels() -> tuple[float, ...]:
    """
    Check the sell levels the Sell family offers, and return them in ascending order.

    Reads this module's TAKE_PROFIT_LEVELS when called (patch backtester's,
    never config's). run_backtest_sweep calls it before its fetch when the
    sell family is on, so a bad level is refused in milliseconds rather than
    after the fetch, and _sweep_from_candidates calls it again to build the
    SellSweep's levels. Each level is checked as one simulation's sell level
    is (_resolve_sell_at's rule, _validated_cap). A level named twice is
    refused: the dashboard's Sell build finds each level's place among the
    options by its value, so a repeated level would leave one of its two
    places unfilled.

    Returns:
        tuple[float, ...]: The levels, ascending, as builtin floats.

    Raises:
        ValueError: If TAKE_PROFIT_LEVELS is not a collection, is empty, holds
            a value that is not a real number in (0, 1] (a bool or NaN
            included), or names one level twice.
    """
    try:
        levels = tuple(TAKE_PROFIT_LEVELS)
    except TypeError:
        raise ValueError("TAKE_PROFIT_LEVELS must be a tuple of shares in (0, 1], got "
                         f"{TAKE_PROFIT_LEVELS!r}") from None
    if not levels:
        raise ValueError("TAKE_PROFIT_LEVELS must name at least one sell level")
    checked = [_validated_cap(level, "each of TAKE_PROFIT_LEVELS") for level in levels]
    if len(set(checked)) != len(checked):
        raise ValueError(f"TAKE_PROFIT_LEVELS names a level twice: {levels!r}")
    return tuple(sorted(checked))


def _resolve_hold_days() -> int:
    """
    Check how many days in a row a position must stay at its sell level before it is sold.

    Reads this module's TAKE_PROFIT_HOLD_DAYS when called (patch
    backtester's, never config's). Read wherever the sell rule is applied
    (_simulate_at_discount with sell_at, _sale_reach) and by
    run_backtest_sweep before its fetch when the sell family is on.
    seller._hold_days repeats this check for live selling: change both together.

    Returns:
        int: A whole number from 1 to _HOLD_DAYS_MAX.

    Raises:
        ValueError: For a bool, a number that is not whole, or one outside 1
            to _HOLD_DAYS_MAX.
    """
    days = TAKE_PROFIT_HOLD_DAYS
    if (isinstance(days, (bool, np.bool_)) or not isinstance(days, numbers.Integral)
            or not 1 <= days <= _HOLD_DAYS_MAX):
        raise ValueError(f"TAKE_PROFIT_HOLD_DAYS must be a whole number from 1 to "
                         f"{_HOLD_DAYS_MAX}, got {days!r}")
    return int(days)


def _resolve_sell_min_days(min_days: int | None, sell_at: float | None) -> int | None:
    """
    Check the fewest days before maturity at which a simulation may sell a position.

    The days rule (_simulate_at_discount's sell_min_days, CapSweep's): a
    position that has reached its sell level is sold only if at least this
    many days remain before its last market stops trading (_far_enough);
    nearer than that it is held until it pays out. It means nothing without
    a sell level, so it is refused without one.

    Args:
        min_days (int | None): A whole number of at least 1 (numpy whole
            numbers too, never a bool), or None for no minimum.
        sell_at (float | None): The simulation's resolved sell level, or None
            when it never sells.

    Returns:
        int | None: The minimum as a builtin int, or None.

    Raises:
        ValueError: If min_days is set while sell_at is None, or is a bool,
            not a whole number, or below 1.
    """
    if min_days is None:
        return None
    if sell_at is None:
        raise ValueError("sell_min_days needs sell_at: a run that never sells "
                         "has no sale to hold back")
    return _whole_days(min_days, "sell_min_days")


def _whole_days(days: Any, name: str) -> int:
    """
    Check one minimum of days before maturity: a whole number of at least 1.

    The one test of a days value, shared by _resolve_sell_min_days (one
    simulation's minimum) and _resolve_min_days_options (the Sell family's
    options), so the two can never accept different values.

    Args:
        days (Any): The value to check. A numpy whole number is accepted; a
            bool never is.
        name (str): What the value is, for the error message.

    Returns:
        int: The value as a builtin int.

    Raises:
        ValueError: If days is a bool, not a whole number, or below 1.
    """
    if (isinstance(days, (bool, np.bool_)) or not isinstance(days, numbers.Integral)
            or days < 1):
        raise ValueError(f"{name} must be a whole number of at least 1, got {days!r}")
    return int(days)


def _resolve_min_days_options() -> tuple[int, ...]:
    """
    Check the minimum-days options the Sell family offers, and return them in ascending order.

    Reads this module's TAKE_PROFIT_MIN_DAYS when called (patch
    backtester's, never config's). run_backtest_sweep calls it before its
    fetch when the sell family is on, so a bad option is refused in
    milliseconds rather than after the fetch, and _sweep_from_candidates
    calls it again to build the SellSweep's min_days. Each option is checked
    as one simulation's minimum is (_whole_days).

    Returns:
        tuple[int, ...]: The options, ascending, as builtin ints.

    Raises:
        ValueError: If TAKE_PROFIT_MIN_DAYS is not a collection, is empty,
            holds a value that is not a whole number of at least 1 (a bool
            included), or names one value twice.
    """
    try:
        options = tuple(TAKE_PROFIT_MIN_DAYS)
    except TypeError:
        raise ValueError("TAKE_PROFIT_MIN_DAYS must be a tuple of whole numbers of at "
                         f"least 1, got {TAKE_PROFIT_MIN_DAYS!r}") from None
    if not options:
        raise ValueError("TAKE_PROFIT_MIN_DAYS must name at least one minimum of days")
    checked = [_whole_days(days, "each of TAKE_PROFIT_MIN_DAYS") for days in options]
    if len(set(checked)) != len(checked):
        raise ValueError(f"TAKE_PROFIT_MIN_DAYS names a value twice: {options!r}")
    return tuple(sorted(checked))


def _resolve_min_moves() -> tuple[float, ...]:
    """
    Check the minimum price movements the Rebalance family offers, and return them in ascending order.

    Reads this module's MIN_PRICE_MOVES when called (patch backtester's,
    never config's). run_backtest_sweep calls it before its fetch when the
    family's minimum price movements are on, so a bad value is refused in
    milliseconds rather than after the fetch, and _sweep_from_candidates
    calls it again to build the RebalanceSweep's min_moves. Each value is
    checked as one simulation's minimum is (_checked_min_move). A value
    named twice is refused: a report finds each minimum's place among the
    options by its value.

    Returns:
        tuple[float, ...]: The minimums, in dollars, ascending, as builtin floats.

    Raises:
        ValueError: If MIN_PRICE_MOVES is not a collection, is empty,
            holds a value that is not a real number from the finest price
            step to 1 (a bool or NaN included), or names one value twice.
    """
    try:
        moves = tuple(MIN_PRICE_MOVES)
    except TypeError:
        raise ValueError("MIN_PRICE_MOVES must be a tuple of dollar amounts from the "
                         f"finest price step to 1, got {MIN_PRICE_MOVES!r}") from None
    if not moves:
        raise ValueError("MIN_PRICE_MOVES must name at least one minimum price move")
    checked = [_checked_min_move(move, "each of MIN_PRICE_MOVES") for move in moves]
    if len(set(checked)) != len(checked):
        raise ValueError(f"MIN_PRICE_MOVES names a value twice: {moves!r}")
    return tuple(sorted(checked))


def _resolve_maturity_days() -> tuple[int, ...]:
    """
    Name the "Rebalance until" choices the Rebalance family covers besides "maturity", ascending.

    Reads this module's REBALANCE_MATURITY_DAYS when called (patch
    backtester's, never config's): every choice a live run takes, each
    checked as one simulation checks it (_resolve_rebalance_until), less
    the one that holds nothing back ("maturity"), whose runs are the
    family's plain ones. run_backtest_sweep calls it before its fetch when
    the choices are on, and _sweep_from_candidates calls it again to build
    the RebalanceSweep's maturity_days.

    Returns:
        tuple[int, ...]: The whole days, ascending, e.g. (1, 7).

    Raises:
        ValueError: If REBALANCE_MATURITY_DAYS is not a tuple, a value of it
            is not an int (a bool, 7.0 or "7" included), or one is named twice.
    """
    if not isinstance(REBALANCE_MATURITY_DAYS, tuple):
        raise ValueError("REBALANCE_MATURITY_DAYS must be a tuple of whole days, got "
                         f"{REBALANCE_MATURITY_DAYS!r}")
    # Every rebalancing run of the family adds and trims, so only "maturity"
    # resolves to None (no days limit)
    try:
        held_back = [days for days in REBALANCE_MATURITY_DAYS
                     if _resolve_rebalance_until(days, True) is not None]
    except ValueError as e:
        raise ValueError(f"each of REBALANCE_MATURITY_DAYS: {e}") from None
    if len(set(held_back)) != len(held_back):
        raise ValueError(f"REBALANCE_MATURITY_DAYS names a value twice: "
                         f"{REBALANCE_MATURITY_DAYS!r}")
    return tuple(sorted(held_back))


def _moves_span(moves: Sequence[float]) -> str:
    """
    Name the range a set of minimum price movements covers, in cents, for a log line.

    Args:
        moves (Sequence[float]): The minimums, in dollars, ascending and not
            empty (_resolve_min_moves).

    Returns:
        str: "<lowest>c to <highest>c" through _cap_percent, e.g. "5c to 95c";
            "<value>c" alone when there is one minimum.
    """
    lowest, highest = _cap_percent(moves[0]), _cap_percent(moves[-1])
    return f"{lowest}c" if lowest == highest else f"{lowest}c to {highest}c"


def _days_left(position: list[BacktestTrade], day: date) -> int | None:
    """
    Days from `day` to the date the position's last market stops trading: its days to maturity.

    A position matures when the last of its markets closes, so this is the
    latest close date among its trades' markets (BacktestTrade.close_date_a
    and close_date_b: the date of each market's scheduled close when the
    scheduled close is on and its series' rule fits the market, else the
    date its realized close_time names — UTC on every Kalshi timestamp;
    _maturity_close) less the checkpoint's date, in whole calendar days. It
    is 0 when the last market closes on the checkpoint's own date, and
    negative when it closed before it (a market that has stopped trading
    but not yet paid out). The days rule (_far_enough) reads it, and every
    sale records it (SaleCheck.days_left).

    Args:
        position (list[BacktestTrade]): One position's open trades (_positions).
        day (date): The checkpoint date.

    Returns:
        int | None: The days left; None when any trade lacks a close date
            (only a hand-built trade can: _simulate_at_discount gives every
            trade both) or the position is empty (the walk never passes one).
    """
    # config.days_to_maturity, which live selling reads too
    return days_to_maturity([d for t in position for d in (t.close_date_a, t.close_date_b)],
                            day)


def _far_enough(position: list[BacktestTrade], day: date, min_days: int | None) -> bool:
    """
    Whether the days rule lets a position be sold at the checkpoint on `day`.

    With no minimum, always. With one, only when the position has at least
    that many days left before its last market stops trading (_days_left);
    a position whose days left are unknown is never sold under a minimum.
    The test is config.days_left_reached, the one "Rebalance until" asks
    too (the walk's _rebalance_days_left gate, seller._too_near_maturity).
    The walk's sales (_simulate_at_discount) and its quick test at a
    checkpoint with no candidate (_position_sells) both ask here before they
    value the position, so they apply one rule.

    Args:
        position (list[BacktestTrade]): One position's open trades.
        day (date): The checkpoint date.
        min_days (int | None): The resolved minimum (_resolve_sell_min_days),
            or None for none.

    Returns:
        bool: True when the position may be sold there.
    """
    # config.days_left_reached: True with no minimum, never with unknown days,
    # else whether the days left (0 or below for a market closing today or
    # closed already) reach the minimum
    return days_left_reached(_days_left(position, day), min_days)


def _rebalance_days_left(trades: list[BacktestTrade], day: date,
                         lone_ticker: str | None = None) -> int | None:
    """
    Days from `day` to the close date of a held position's later market: what "Rebalance until" tests.

    A pair is judged on the later of its two markets' close dates, over
    every trade of it (_days_left). A lone leg is judged on the market still
    held alone, as a live run reads one (seller._too_near_maturity, whose
    lone HeldPair holds that one market): its paid-out partner's close date
    is not read, nor, for an add-on to it, the new market's (live does not
    know which market an add-on will pair it with when it decides). The
    partner's can be the later of the two: a same-event ladder is ordered
    on its stated deadlines, not on close dates (DR-73), and a scheduled
    close (_maturity_close) need not follow the order either. Whole
    calendar days between UTC dates (config.days_to_maturity), as a
    take-profit sale counts them. The walk works this out once per
    position it may trim (planned_trims) and once per add-on (Pass 2), then
    tests it with config.days_left_reached and records the same number on
    every trim and add-on it makes (SweepPoint.rebalance_days_left).

    Args:
        trades (list[BacktestTrade]): The position's open trades: one exact
            pair's, or those holding a lone leg's market.
        day (date): The checkpoint date.
        lone_ticker (str | None): The market a lone leg holds (market A in
            one trade, market B in another); None for a pair.

    Returns:
        int | None: The days left (0 or below once the market closes on or
            before `day`); None when a close date read is unknown (only a
            hand-built trade lacks one), which no minimum lets through.
    """
    if lone_ticker is None:
        # A pair: the later of its two markets
        return _days_left(trades, day)
    # A lone leg: its own market's close date, read from whichever leg of
    # each trade holds it (config.days_to_maturity, which live reads too)
    return days_to_maturity([t.close_date_a if t.ticker_a == lone_ticker else t.close_date_b
                             for t in trades], day)


def _hold_days_text(hold_days: int) -> str:
    """
    Say, for a log line or the dashboard, when a position is sold at a level.

    Args:
        hold_days (int): A resolved day count (_resolve_hold_days).

    Returns:
        str: "once it reaches a level at a checkpoint" for 1; otherwise
            e.g. "once it has stayed at or above a level for 3 days in a row".
    """
    if hold_days == 1:
        return "once it reaches a level at a checkpoint"
    return f"once it has stayed at or above a level for {hold_days} days in a row"


def _sale_label(sell_at: float, min_days: int | None = None) -> str:
    """
    Name a sell level, and any minimum of days before maturity, for a completion line or a log summary.

    Args:
        sell_at (float): A resolved share in (0, 1].
        min_days (int | None): The resolved minimum of days before maturity
            (_resolve_sell_min_days), or None for none.

    Returns:
        str: "selling at <percent>% of potential profit", the percent through
            _cap_percent, which never prints two levels alike; with a
            minimum, followed by ", at least <N> day(s) before maturity".
    """
    days = ("" if min_days is None
            else f", at least {min_days} day{'' if min_days == 1 else 's'} before maturity")
    return f"selling at {_cap_percent(sell_at)}% of potential profit{days}"


def _ladder_average(ladder: list[list[float]], contracts: float) -> float | None:
    """
    The average price of selling `contracts` down a bid ladder, best bid first.

    Args:
        ladder (list[list[float]]): [[price, contracts], ...], best first.
        contracts (float): How many contracts to sell; above 0.

    Returns:
        float | None: Their average price (exactly the best bid when that
            level holds them all); None when the ladder holds fewer contracts
            than that.
    """
    # scanner.walk_bids, which live selling walks a real book with too
    walked = walk_bids(ladder, contracts)
    return None if walked is None else walked[0]


def _positions(open_trades: list[BacktestTrade]) -> list[list[BacktestTrade]]:
    """
    Group open trades into positions: trades joined, directly or through others, by a market.

    Without add_to_held every open trade is a position of its own, since no
    two open trades share a market. With it, an add-on shares both markets
    with the pair it adds to, and an add-on to a lone leg shares that leg's
    market, so a position is a pair with everything added to it — what a
    take-profit sale sells whole and a Kelly trim sells part of.

    Args:
        open_trades (list[BacktestTrade]): The open trades, in the order they were made.

    Returns:
        list[list[BacktestTrade]]: The positions, in the order of their first
            trade, each holding its trades in open_trades' order.
    """
    parent = list(range(len(open_trades)))

    def root(i: int) -> int:
        """The lowest index of i's group (its root), shortening the path on the way."""
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    # The first trade on each market; a later trade on it joins that one's group
    owner: dict[str, int] = {}
    for i, trade in enumerate(open_trades):
        for ticker in (trade.ticker_a, trade.ticker_b):
            first = owner.setdefault(ticker, i)
            a, b = root(i), root(first)
            if a != b:
                # A group's root is its lowest index, so groups list in order
                parent[max(a, b)] = min(a, b)
    groups: dict[int, list[BacktestTrade]] = {}
    for i, trade in enumerate(open_trades):
        groups.setdefault(root(i), []).append(trade)
    return list(groups.values())


def _resolve_max_volume_share(value: Any = None) -> float | None:
    """
    The volume cap a run trades under, as a share in (0, 1], or None when the cap is off.

    A run's cap can come from three places (the config value, an override such
    as backtest.py's --max-volume-share, or False for --no-volume-cap); this
    picks the one that applies and checks it once, before the hour-long fetch,
    so a bad value stops the run at once.

    Args:
        value (Any): None (the default) reads THIS MODULE's binding of
            config.BACKTEST_MAX_VOLUME_SHARE at call time (itself None to
            turn the cap off); False turns it off for this run; a real number
            in (0, 1] sets it for this run.

    Returns:
        float | None: The share as a float, or None for no cap.

    Raises:
        ValueError: For True or another bool, a non-number, NaN, or a number
            outside (0, 1] (the constant's value too).
    """
    if value is None:
        value = BACKTEST_MAX_VOLUME_SHARE
        if value is None:
            return None
    elif value is False:
        return None
    if (isinstance(value, (bool, np.bool_)) or not isinstance(value, numbers.Real)
            or not math.isfinite(value) or not 0 < value <= 1):
        raise ValueError("the volume cap must be a share in (0, 1], None or False, "
                         f"got {value!r}")
    return float(value)


def _resolve_stale_quote_max_age(value: Any = None) -> float | None:
    """
    The stale-quote limit a run trades under, in seconds, or None when the check is off.

    Args:
        value (Any): None (the default) reads THIS MODULE's binding of
            config.BACKTEST_STALE_QUOTE_MAX_AGE_SECONDS at call time (itself
            None to turn the check off); False turns it off for this run; a
            positive, finite number of seconds sets it for this run.

    Returns:
        float | None: The limit as a float, or None for no check.

    Raises:
        ValueError: For True or another bool, a non-number, NaN, an infinity,
            or a number at or below zero (the constant's value too).
    """
    if value is None:
        value = BACKTEST_STALE_QUOTE_MAX_AGE_SECONDS
        if value is None:
            return None
    elif value is False:
        return None
    if (isinstance(value, (bool, np.bool_)) or not isinstance(value, numbers.Real)
            or not math.isfinite(value) or value <= 0):
        raise ValueError("the stale-quote limit must be a positive, finite number of "
                         f"seconds, None or False, got {value!r}")
    return float(value)


def _resolve_buy_min_days_to_close(value: Any = None) -> int | None:
    """
    The "Skip if closing within" minimum a run applies, in days, or None when the rule is off.

    A run's minimum can come from three places (the default, an override
    such as backtest.py's --buy-min-days-to-close, or False for
    --no-buy-min-days-to-close); this picks the one that applies and checks
    it once, before the hour-long fetch, so a bad value stops the run at
    once. The days must be one of config.BUY_MIN_DAYS_TO_CLOSE_CHOICES, a
    real int as LiveSettings holds them: a bool, a float such as 7.0 or a
    numpy integer is refused.

    Args:
        value (Any): None (the default) reads THIS MODULE's binding of
            config.BUY_MIN_DAYS_TO_CLOSE_DEFAULT at call time (itself None, or
            0, to turn the rule off); False or 0 turns it off for this run;
            another of the choices sets it for this run.

    Returns:
        int | None: The days, or None for no minimum.

    Raises:
        ValueError: For True, a float, a numpy integer, or a number that is
            not one of the choices (the binding's value too).
    """
    if value is None:
        value = BUY_MIN_DAYS_TO_CLOSE_DEFAULT
        if value is None:
            return None
    elif value is False:
        return None
    # type() is int refuses a bool, a float such as 7.0 and a numpy integer
    if type(value) is not int or value not in BUY_MIN_DAYS_TO_CLOSE_CHOICES:
        off, *choices = BUY_MIN_DAYS_TO_CLOSE_CHOICES
        raise ValueError("\"Skip if closing within\" must be "
                         f"{', '.join(str(d) for d in choices[:-1])} or {choices[-1]} days, "
                         f"{off}, None or False for off, got {value!r}")
    # 0 days is "Off": no minimum
    return value or None


def _resolve_close_choices(own_days: int | None) -> tuple[int, ...]:
    """
    Name the "Skip if closing within" choices the backtest also works out, besides the run's own.

    The menu offers every value of this module's BUY_MIN_DAYS_TO_CLOSE_CHOICES
    (0 is "Off"). The run's own choice is the one the main results apply;
    with close_sweep on, _sweep_from_candidates also finds the entries of
    each choice this returns and builds the family that works out their
    results on demand (CloseSweep). Reads the binding when called (patch
    backtester's, never config's) and checks it: run_backtest_sweep calls
    this before its fetch when the family is on, so a bad choice stops the
    run before anything downloads, and _sweep_from_candidates calls it again
    to build the family.

    Args:
        own_days (int | None): The run's own minimum, as resolved by
            _resolve_buy_min_days_to_close: the days, or None for off, which
            is the menu's 0.

    Returns:
        tuple[int, ...]: The other choices' days, ascending, 0 for "Off"
            (the menu's own values), e.g. (0, 3, 14) for a run at 7 days.
            Empty when the menu offers no other choice.

    Raises:
        ValueError: If BUY_MIN_DAYS_TO_CLOSE_CHOICES is not a tuple, a value
            of it is not a whole number of days of at least 0 (a bool, 7.0, a
            numpy integer or "7" included), or one is named twice.
    """
    choices = BUY_MIN_DAYS_TO_CLOSE_CHOICES
    if not isinstance(choices, tuple):
        raise ValueError("BUY_MIN_DAYS_TO_CLOSE_CHOICES must be a tuple of whole days, got "
                         f"{choices!r}")
    for days in choices:
        # type() is int refuses a bool, a float such as 7.0 and a numpy
        # integer, as LiveSettings does
        if type(days) is not int or days < 0:
            raise ValueError("each of BUY_MIN_DAYS_TO_CLOSE_CHOICES must be a whole number "
                             f"of days of at least 0, got {days!r} in {choices!r}")
        # The check a run's own value gets
        _resolve_buy_min_days_to_close(days)
    if len(set(choices)) != len(choices):
        raise ValueError(f"BUY_MIN_DAYS_TO_CLOSE_CHOICES names a value twice: {choices!r}")
    # The run's own choice on the menu's scale: None (off) is 0
    own = 0 if own_days is None else own_days
    return tuple(sorted(days for days in choices if days != own))


def _share_text(share: float | None) -> str:
    """
    The volume cap's share as the log lines print it ("10%", "2.5%").

    Args:
        share (float | None): The share in (0, 1].

    Returns:
        str: The percent with %g, or "?" when unknown.
    """
    return "?" if share is None else f"{share * 100:g}%"


def _stale_hours_text(limit: float | None) -> str:
    """
    The stale-quote limit in hours, as the log lines print it ("24", "1.5").

    Args:
        limit (float | None): The limit in seconds.

    Returns:
        str: The hours with %g, or "?" when unknown.
    """
    return "?" if limit is None else f"{limit / 3600:g}"


@functools.lru_cache(maxsize=4096)
def _checkpoint_epoch(run: ScheduledRun, d: date) -> int:
    """
    The Unix time of the run's moment on date `d` (cached per schedule and date).

    Args:
        run (ScheduledRun): The schedule (this module's SCHEDULED_RUN).
        d (date): A checkpoint date.

    Returns:
        int: run.instant(d) as whole seconds.
    """
    return int(run.instant(d).timestamp())


def _quote_is_fresh(quotes: LegQuotes, day: date) -> bool:
    """
    Whether one market's quote at the checkpoint on `day` has moved recently enough to trade on.

    The stale-quote check (config.BACKTEST_STALE_QUOTE_MAX_AGE_SECONDS): the
    candle the checkpoint reads must exist and the market must have traded,
    or changed either side's quote, at most quotes.stale_max_age seconds
    before the checkpoint (exactly that old is still fresh). A live run
    always reads a fresh order book; a backtest quote that has sat unchanged
    for days may no longer be on the book. It reads nothing the size cap
    moves, so every cap of a CapSweep sees the same verdicts. Read in three
    places that decide: the Kelly gate of _simulate_at_discount's Pass 1b (an
    entry Monday), _position_sale_value at the checkpoint (a sale) and
    _fresh_bids (a Kelly trim); and by _stale_unpaid_leg, which only gates the
    walk's counts of what the check held back.

    Args:
        quotes (LegQuotes): The market's quotes.
        day (date): A checkpoint date.

    Returns:
        bool: True when the quotes carry no limit (the check is off, or a
            hand-built quote) or the quote moved within it; False otherwise,
            and for a day that is not one of these quotes' checkpoints or
            falls outside them.
    """
    limit = quotes.stale_max_age
    if limit is None:
        return True
    offset = (day - quotes.first_checkpoint).days
    if offset < 0 or offset % 7 or offset // 7 >= len(quotes.moved_checkpoints):
        return False
    moved = int(quotes.moved_checkpoints[offset // 7])
    if moved < 0:
        return False
    return _checkpoint_epoch(SCHEDULED_RUN, day) - moved <= limit


def _stale_unpaid_leg(position: list[BacktestTrade], day: date) -> bool:
    """
    Whether some market of a position, still to pay out, has a stale quote at the checkpoint on `day`.

    The gate of the walk's counts of the sales and trims the stale-quote check
    held back: only such a position is valued again with the check skipped,
    so the extra work is paid only where the check can have held something
    back. A trade with no quotes has nothing to check.

    Args:
        position (list[BacktestTrade]): One position's open trades.
        day (date): A checkpoint date on the legs' weekly grid.

    Returns:
        bool: True when a leg not yet paid out reads stale (_quote_is_fresh).
    """
    return any(not quotes.paid_at_checkpoint(day) and not _quote_is_fresh(quotes, day)
               for trade in position if trade.marks is not None for quotes in trade.marks)


def _volume_capped_leg(position: list[BacktestTrade], day: date) -> bool:
    """
    Whether the volume cap holds fewer contracts than a position sells on some market still to pay out, at the checkpoint on `day`.

    The gate of the walk's count of the sales the volume cap held back: only
    such a position is valued again with the cap skipped.

    Args:
        position (list[BacktestTrade]): One position's open trades.
        day (date): A checkpoint date on the legs' weekly grid.

    Returns:
        bool: True when a market's contracts (totalled over the position's
            trades) exceed its cap (LegQuotes.volume_cap_at) there.
    """
    held: dict[str, list] = {}
    for trade in position:
        if trade.marks is None:
            continue
        for ticker, quotes in zip((trade.ticker_a, trade.ticker_b), trade.marks, strict=True):
            held.setdefault(ticker, [quotes, 0])[1] += trade.n
    for quotes, contracts in held.values():
        cap = quotes.volume_cap_at(day)
        if cap is not None and contracts > cap and not quotes.paid_at_checkpoint(day):
            return True
    return False


def _position_sale_value(position: list[BacktestTrade], day: date,
                         days_back: int = 0, *, sold: list[int] | None = None,
                         stale_check: bool = True, volume_cap: bool = True) -> tuple | None:
    """
    What selling a position at the checkpoint on `day` would return, and what it cost and could pay.

    The one valuation a sale decides on (and _sale_reach replays). By default
    the whole position is sold; with `sold`, only that many contract pairs of
    each trade are, and everything below reads that count in place of the
    trade's own.
    The contracts sold are totalled per market (by ticker and side
    held: an add-on to a lone leg can hold one market as A in one trade and
    as B in another), and each market gets one sale price:
      * a market that had paid out by the check
        (LegQuotes.paid_at_checkpoint) counts at its payout, with no sale and
        no fee;
      * otherwise the sale starts at the bid of the side held at the check
        (LegQuotes.bid_at_checkpoint). With a modeled bid ladder there
        (LegQuotes.sale_ladder) the price is the average over the position's
        contracts walked down it, and a ladder holding fewer contracts than
        the position means it cannot be sold at that check; with none (no
        model, no volume data, or a bid the model has no ladders for), the
        price is the bid itself, in any size.
    Each trade's leg returns its contracts at that price, less the taker fee
    on selling them (config.fee_leg_exact). The cost is each trade's
    contracts plus entry fees, and the potential total return each trade's
    contract pairs times CONTRACT_PAYOUT_DOLLARS — what one leg pays in a win
    (both for the share of the trade sold).
    With days_back, everything is read at the sell rule's daily check that
    many days before the checkpoint (TAKE_PROFIT_HOLD_DAYS): what a sale then
    would have returned. The sell rule reads it through _hold_readings, the
    Kelly trim (which passes `sold`) through _kelly_trim.

    Args:
        position (list[BacktestTrade]): One position's open trades (_positions).
        day (date): A checkpoint date on the legs' weekly grid.
        days_back (int): 0 (the default) for the checkpoint; 1 to
            _HOLD_DAYS_MAX - 1 for a daily check before it.
        sold (list[int] | None): Keyword-only. How many contract pairs of
            each trade are sold, in the position's order, each from 0 to the
            trade's n, with at least one contract sold on every market the
            position holds; None (the default) sells every trade whole.
        stale_check (bool): Keyword-only. True (the default) applies the
            stale-quote check at the checkpoint; False skips it, which only
            the walk's counts of what the check held back ask (they change
            nothing).
        volume_cap (bool): Keyword-only. True (the default) cuts each
            market's sale at the checkpoint to the volume cap
            (LegQuotes.sale_ladder); False skips the cut, for the walk's
            count of sales the cap held back alone.

    Returns:
        tuple | None: (each trade's sale as (value, fees, (market A's sale
            price, market B's)), in order — a price None for a leg that paid
            out; the sale value; the total cost; the potential total return).
            None when a trade has no quotes, or a market still to pay out has
            no bid at this check (at the checkpoint, no fresh bid; at an
            earlier check, no quote in the 24 hours before it) or too few
            contracts on its ladder there, or, at the checkpoint, a quote
            that has not moved or traded within the stale-quote limit
            (_quote_is_fresh).

    Raises:
        ValueError: From LegQuotes, for a day off the legs' checkpoint grid
            or a bad days_back.
    """
    # Every leg: its market and side, with the trade's quotes for that market
    legs = []
    for trade in position:
        if trade.marks is None:
            return None
        # Which side each leg holds (scanner.leg_sides, the one definition),
        # and the fee multiplier that leg was charged at (market order)
        legs.append(list(zip((trade.ticker_a, trade.ticker_b), trade.marks,
                             leg_sides(trade.pair_type), _trade_fee_multipliers(trade),
                             strict=True)))
    # How many contract pairs each trade sells: all of them unless told otherwise
    counts = [trade.n for trade in position] if sold is None else sold
    # The contracts sold on each market, and its quotes
    held: dict[tuple[str, str], list] = {}
    for count, trade_legs in zip(counts, legs, strict=True):
        for ticker, quotes, side, _multiplier in trade_legs:
            held.setdefault((ticker, side), [quotes, 0])[1] += count
    # One sale price per market; None when it has paid out
    prices: dict[tuple[str, str], float | None] = {}
    for (ticker, side), (quotes, contracts) in held.items():
        if quotes.paid_at_checkpoint(day, days_back):
            prices[(ticker, side)] = None
            continue
        if stale_check and days_back == 0 and not _quote_is_fresh(quotes, day):
            # At the checkpoint, a market still to pay out whose quote has
            # not moved or traded within the stale-quote limit cannot be
            # sold (the earlier daily checks are not held to it)
            return None
        bid = quotes.bid_at_checkpoint(day, side, days_back)
        if bid != bid:
            # No bid at this check (NaN): this market cannot be sold then
            return None
        ladder = quotes.sale_ladder(day, bid, days_back, volume_cap=volume_cap)
        price = bid if ladder is None else _ladder_average(ladder, contracts)
        if price is None:
            # The modeled bids hold fewer contracts than the position
            return None
        prices[(ticker, side)] = price
    per_trade = []
    value = cost = potential = 0.0
    for trade, count, trade_legs in zip(position, counts, legs, strict=True):
        trade_value = fees = 0.0
        sale_prices: list[float | None] = []
        for ticker, quotes, side, multiplier in trade_legs:
            price = prices[(ticker, side)]
            if price is None:
                # Paid out: worth its payout, with nothing to sell
                trade_value += count * (quotes.paid_yes if side == "yes" else quotes.paid_no)
                sale_prices.append(None)
                continue
            # config.fee_leg_exact: the taker fee on selling the contracts at
            # the price, at this leg's own fee multiplier
            fee = fee_leg_exact(count, price, multiplier=multiplier)
            trade_value += count * price - fee
            fees += fee
            sale_prices.append(price)
        sale = (trade_value, fees, (sale_prices[0], sale_prices[1]))
        per_trade.append(sale)
        value += sale[0]
        # The share of the trade sold: exactly 1.0 for a whole trade, so a
        # whole sale's cost is the trade's own to the last bit
        share = count / trade.n
        cost += (trade.total_cost + trade.fees) * share
        potential += count * CONTRACT_PAYOUT_DOLLARS
    return per_trade, value, cost, potential


def _sells_at(sell_at: float, realized: float, potential: float) -> bool:
    """
    Whether a position has realized at least sell_at of its potential profit.

    The sell rule: realized profit is the sale value less the total cost,
    potential profit the potential total return less the total cost, and a
    position with a potential profit sells once realized >= sell_at x
    potential (less PRICE_EPSILON of float noise). For a fixed position the
    test holds at every level below one at which it holds, since a float
    product with a positive number never falls as the other factor rises;
    _sale_reach relies on that. The sell rule applies it at every
    daily check (_reached_every_day).

    Args:
        sell_at (float): The share, in (0, 1].
        realized (float): The sale value less the total cost, in dollars.
        potential (float): The potential total return less the total cost.

    Returns:
        bool: True when the position sells.
    """
    # config.take_profit_reached, which live selling decides a sale with too
    return take_profit_reached(sell_at, realized, potential)


def _hold_readings(position: list[BacktestTrade], day: date, hold_days: int, *,
                   level: float | None = None, stale_check: bool = True,
                   volume_cap: bool = True) -> tuple | None:
    """
    A position's sale at the checkpoint on `day`, and its profit at each daily check the sell rule reads.

    The sell rule (TAKE_PROFIT_HOLD_DAYS) sells a position at a checkpoint
    only when it has reached its level there and at the daily check on each
    of the hold_days - 1 days before it — so it has stayed at the level for
    hold_days days in a row, checked once a day, 24 hours apart. Each check
    is valued as a sale then would be (_position_sale_value: at the
    checkpoint the fresh bids, at an earlier check the last quote of the 24
    hours before it; with a depth model, each check walks its own modeled
    bid ladder, built from that check's 24-hour volume). The walk's sales
    (_simulate_at_discount), its quick test at a checkpoint where nothing is
    bought (_position_sells) and the shortcut that replays the walk
    (_sale_reach) all read the checks here and decide through
    _reached_every_day, so they apply one rule.

    Args:
        position (list[BacktestTrade]): One position's open trades (_positions).
        day (date): A checkpoint date on the legs' weekly grid.
        hold_days (int): How many checks, the checkpoint's included (_resolve_hold_days).
        level (float | None): Keyword-only. When given, stop at the first
            check below this share of potential profit and return None: the
            walk asks about its one level, so a check after a failing one is
            never read. _sale_reach asks about every level and
            passes none.
        stale_check (bool): Keyword-only. Handed to _position_sale_value at
            the checkpoint; False only for the walk's count of sales the
            stale-quote check held back.
        volume_cap (bool): Keyword-only. Handed to _position_sale_value;
            False only for the walk's count of sales the volume cap held back.

    Returns:
        tuple | None: (the checkpoint's _position_sale_value, [(realized
            profit, potential profit) at each check, the checkpoint's
            first]); None when the position cannot be valued at some check
            (a trade with no quotes, or a leg still to pay out with no bid
            there or too few contracts on its ladder there) or, with level,
            a check falls below it.
    """
    sale = _position_sale_value(position, day, stale_check=stale_check, volume_cap=volume_cap)
    profits = []
    for days_back in range(hold_days):
        # days_back 0 is the checkpoint itself — the day of the sale, valued
        # just above as `sale` (it is also the sale's proceeds), so it is
        # reused rather than valued twice; 1, 2, ... are the days before it
        valued = sale if days_back == 0 else _position_sale_value(position, day, days_back)
        if valued is None:
            return None
        _per_trade, value, cost, potential = valued
        profits.append((value - cost, potential - cost))
        if level is not None and not _sells_at(level, value - cost, potential - cost):
            # Below the one level asked about: no later check is read
            return None
    return sale, profits


def _reached_every_day(sell_at: float, profits: list[tuple[float, float]]) -> bool:
    """
    Whether a position reached sell_at of its potential profit at every daily check.

    _sells_at at each check of _hold_readings. Like _sells_at it holds at
    every level below one at which it holds (it holds at each check), which
    _sale_reach relies on.

    Args:
        sell_at (float): The share, in (0, 1].
        profits (list[tuple[float, float]]): (realized profit, potential
            profit) at each check (_hold_readings).

    Returns:
        bool: True when every check reaches it.
    """
    return all(_sells_at(sell_at, realized, potential) for realized, potential in profits)


def _position_sells(sell_at: float, position: list[BacktestTrade], day: date,
                    hold_days: int, min_days: int | None = None) -> bool:
    """
    Whether a position would be sold at the checkpoint on `day`.

    The walk's quick test at a checkpoint with no candidate
    (_simulate_at_discount): it applies the walk's own rule, the days rule
    first (_far_enough), then the checks.

    Args:
        sell_at (float): The share of potential profit that sells it.
        position (list[BacktestTrade]): One position's open trades.
        day (date): A checkpoint date on its legs' weekly grid.
        hold_days (int): How many days in a row it must stay at that share
            (_resolve_hold_days).
        min_days (int | None): The fewest days it must have left before its
            last market stops trading (_resolve_sell_min_days); None (default)
            for no minimum.

    Returns:
        bool: False when it is too near maturity (_far_enough) or cannot be
            valued at some check (_hold_readings is None); otherwise whether
            it reached sell_at at every check (_reached_every_day).
    """
    if not _far_enough(position, day, min_days):
        # Too near maturity: held to pay out, never valued
        return False
    readings = _hold_readings(position, day, hold_days, level=sell_at)
    # Sold only when every check has a price (readings is not None) and each
    # reaches sell_at. With level=sell_at, _hold_readings already stops at
    # the first check below it, so the second test repeats the first; it is
    # kept so this, the walk's sales and _sale_reach all decide
    # through the one function
    return readings is not None and _reached_every_day(sell_at, readings[1])


def _sold_copy(trade: BacktestTrade, day: date, sale: tuple) -> BacktestTrade:
    """
    The record of a trade sold at the checkpoint on `day`.

    For a trade sold whole it replaces the trade's own record; for the part
    of a trade a Kelly trim sold (_split_trade) it is a record beside it.

    The sale is the trade's exit: exit_date is the sale day, actual_payoff
    the sale's value after its fees, and the figures read off them (profit,
    profit_ratio, monthly_profit_ratio, holding_days, slippage) are
    recomputed as the cash walk computes them for a trade that pays out, so
    profit is still actual_payoff - total_cost - fees and the equity curve
    needs nothing new. outcome_*, settled_date_* and everything about the
    entry are kept.

    Args:
        trade (BacktestTrade): The open trade sold.
        day (date): The sale's checkpoint date.
        sale (tuple): Its sale, as _position_sale_value gives each trade's.

    Returns:
        BacktestTrade: A copy marked sold.
    """
    value, fees, (price_a, price_b) = sale
    profit = value - trade.total_cost - trade.fees
    invested = trade.total_cost + trade.fees
    profit_ratio = profit / invested if invested > 0 else 0.0
    holding_days = max(1, (day - trade.entry_date).days)
    return replace(
        trade, exit_date=day, actual_payoff=value, profit=profit,
        profit_ratio=profit_ratio, monthly_profit_ratio=profit_ratio * 30.0 / holding_days,
        slippage=profit - trade.expected_payoff, holding_days=holding_days,
        sold=True, sale_price_a=price_a, sale_price_b=price_b, sale_fees=fees,
    )


# ─── Trimming a held pair to its Kelly size ───────────────────────────────────

# The decision for a position the Kelly trim leaves alone
_NO_TRIM = KellyTrim(0, 0.0)


def _lone_leg(trade: BacktestTrade, day: date) -> bool | None:
    """
    Whether an open trade is a lone leg the Kelly trim may sell at the checkpoint on `day`.

    A lone leg is one market of a pair still held after the other market has
    paid out. The trim sells part of one only as a live trim does
    (seller._trim_one): the later market (B) of a time-series pair, still to
    pay out, once the earlier market (A) has paid out $0 on the side held
    there. That side lost, so the event the leg bets against has not happened
    by A's deadline and the leg can still win. A's payout is read from its own
    record (LegQuotes.paid_yes and paid_no), the one _position_sale_value pays
    the leg from, so the trim and the money paid cannot disagree.

    Args:
        trade (BacktestTrade): An open trade.
        day (date): A checkpoint date on its legs' weekly grid.

    Returns:
        bool | None: None when neither market has paid out by then (a pair,
            judged as one) or the trade has no quotes; True for a lone leg the
            trim may sell; False when a market has paid out and the trade is
            no such lone leg: a trade of another pair type, an earlier market
            still open beside a paid-out later one, both markets paid out, or
            a side held on A that paid $1 (or an unknown payout).

    Raises:
        ValueError: From LegQuotes, for a day off the legs' checkpoint grid.
    """
    if trade.marks is None:
        return None
    paid = [quotes.paid_at_checkpoint(day) for quotes in trade.marks]
    if not any(paid):
        return None
    if paid != [True, False] or trade.pair_type != "time_series":
        return False
    # What the side held on A paid (scanner.leg_sides: YES for a time-series pair)
    quotes_a = trade.marks[0]
    payout = quotes_a.paid_yes if leg_sides(trade.pair_type)[0] == "yes" else quotes_a.paid_no
    return payout == 0.0


def _settled_result(quotes: LegQuotes) -> str:
    """
    How a paid-out market settled, read from its own payout record.

    Args:
        quotes (LegQuotes): A market that has paid out, with a known payout.

    Returns:
        str: "yes" when a YES contract paid $1, otherwise "no".
    """
    return "yes" if quotes.paid_yes == 1.0 else "no"


def _fresh_bids(trade: BacktestTrade, day: date, *,
                stale_check: bool = True) -> tuple[float, float, float, float] | None:
    """
    Both markets' fresh bids at the checkpoint on `day`, or None when any is missing.

    The Kelly trim (_kelly_trim) reads all four: the two sides the pair holds
    price a sale, and with the other two they give each market's YES ask and
    NO ask (an ask is 1 minus the other side's bid), which the chance of
    profit is read from. Fresh means from a candle within one candle period
    of the checkpoint (LegQuotes.bid_at_checkpoint), as a sale needs.

    For a lone leg (_lone_leg) the paid-out earlier market has no bids: it
    reads as its settlement price (config.settled_bids: a market that settled
    "no" is a YES bid of 0 and a NO bid of 1), so the side held there adds $0
    to a sale and the forecast reads the later market's quotes against a
    market whose event did not happen. Only the open market is held to the
    stale-quote check.

    Args:
        trade (BacktestTrade): An open trade.
        day (date): A checkpoint date on its legs' weekly grid.
        stale_check (bool): Keyword-only. False skips the stale-quote check
            (only for the walk's count of trims it held back).

    Returns:
        tuple[float, float, float, float] | None: (market A's YES bid, its NO
            bid, market B's YES bid, its NO bid), in dollars; None for a trade
            with no quotes, one with a paid-out market that is no lone leg the
            trim sells, when a market still to pay out has a quote that has
            not moved or traded within the stale-quote limit
            (_quote_is_fresh), or when a side of such a market has no fresh
            bid.

    Raises:
        ValueError: From LegQuotes, for a day off the legs' checkpoint grid.
    """
    if trade.marks is None:
        return None
    lone = _lone_leg(trade, day)
    if lone is False:
        # A market has paid out, and what is left is no lone leg the trim sells
        return None
    # The markets still to pay out: both of a pair; the later one of a lone leg
    paid = (True, False) if lone else (False, False)
    if stale_check and not all(_quote_is_fresh(quotes, day)
                               for quotes, done in zip(trade.marks, paid, strict=True) if not done):
        # A market whose quote has not moved or traded within the
        # stale-quote limit: no trim this Monday
        return None
    bids: list[float] = []
    for quotes, done in zip(trade.marks, paid, strict=True):
        if done:
            # Cross-module: a paid-out market reads as its settlement price
            bids += settled_bids(_settled_result(quotes))
        else:
            bids += [quotes.bid_at_checkpoint(day, side) for side in ("yes", "no")]
    # A missing bid is NaN, which is not equal to itself
    if any(bid != bid for bid in bids):
        return None
    return bids[0], bids[1], bids[2], bids[3]


def _exact_pair(position: list[BacktestTrade]) -> bool:
    """
    Whether every trade of a position is the same two markets bought the same way round.

    Such a position is one pair with whatever was added to it, held in equal
    counts on both markets: what the Kelly trim sells part of (once its
    earlier market has paid out, as a lone leg: _lone_leg). A position that
    also holds an add-on to a lone leg (a third market) is not one.

    Args:
        position (list[BacktestTrade]): One position's open trades (_positions).

    Returns:
        bool: True when all its trades share pair type and both tickers, in order.
    """
    first = position[0]
    return all((trade.pair_type, trade.ticker_a, trade.ticker_b)
               == (first.pair_type, first.ticker_a, first.ticker_b) for trade in position)


def _last_bought_first(position: list[BacktestTrade], pairs: int) -> list[int]:
    """
    How many contract pairs each trade of a position gives up when `pairs` are sold.

    The latest trade is sold first, so what was added last goes first and the
    pair's first purchase goes last. Which trade gives up the contracts
    decides whose cost the sale is set against; it moves the proceeds only by
    a cent or two of fee rounding, since each trade's fee on the sale is
    rounded up on its own.

    Args:
        position (list[BacktestTrade]): One position's open trades, oldest first.
        pairs (int): Contract pairs to sell, at most the position's total.

    Returns:
        list[int]: One count per trade, in the position's order, summing to `pairs`.
    """
    out = [0] * len(position)
    left = pairs
    for index in range(len(position) - 1, -1, -1):
        out[index] = min(position[index].n, left)
        left -= out[index]
    return out


def _kelly_trim(position: list[BacktestTrade], day: date, portfolio_value: float,
                settings: LiveSettings, cap: float, *,
                stale_check: bool = True,
                volume_cap: bool = True) -> tuple[KellyTrim, tuple | None]:
    """
    What the Kelly trim sells of one position at the checkpoint on `day`.

    A held pair is sold down when it is worth more than its Kelly share of
    the portfolio value, each contract pair counted at what selling it
    returns now (config.kelly_trim_count, the rule; this function gathers
    what it reads). The chance the pair pays comes from the four fresh quotes
    as a new trade's would, at the pair's own k
    (config.held_pair_kelly_prob, which a live trim reads too), one pair's
    sale value from the best bids of the two sides held less the fee on
    selling them, and the real proceeds of a sale from _position_sale_value,
    which walks the modeled bid ladder. The latest trade's contracts go
    first (_last_bought_first).

    The pair's own k is the run's k (settings.interval_discount) on a
    single-k run. With a per-category k table in the settings
    (settings.category_k, that day's table) it is the table's cell for the
    trade's Kalshi category (BacktestTrade.kalshi_category, the row its
    earlier market's series is filed under) in the band of these four
    quotes' mid spread, through config.pair_interval_discount, the rule live
    sizing and live trims read. When the table gives the pair no k (no
    category, or a mid spread in no band) nothing is sold.

    A lone leg (_lone_leg: the later market of a time-series pair, its
    earlier market paid out $0) is judged the same way, the paid-out market
    read at its settlement price (_fresh_bids): it adds $0 to one contract
    pair's sale value and nothing to a sale, so what is sold is contracts of
    the open market alone. Its mid spread is then the later market's
    midpoint alone (its partner's reads $0), and it reads the k of the row
    its partner, the earlier market, is filed under, as a live trim does.

    Left alone, with nothing sold: a position that is not one exact pair
    (_exact_pair), one with no quotes or without a fresh bid on both sides of
    each market still to pay out, a time-series pair whose chance of paying
    cannot be read (a crossed quote, or a mid spread not above zero), one
    the table gives no k, and one with a paid-out market that is no such
    lone leg (a trade of another pair type, the earlier market still open,
    both paid out, or the earlier market's side held paid $1).

    Args:
        position (list[BacktestTrade]): One position's open trades (_positions).
        day (date): A checkpoint date on its legs' weekly grid.
        portfolio_value (float): The portfolio value at the checkpoint, in dollars.
        settings (LiveSettings): The settings of the checkpoint the trim is
            decided at (the simulation's settings_on of that day): the run's
            k, or that day's per-category k table. Only the pair's k is read
            from them.
        cap (float): The simulation's per-trade size cap.
        stale_check (bool): Keyword-only. False skips the stale-quote check
            (_fresh_bids, _position_sale_value): only for the walk's count of
            trims it held back, which changes nothing.
        volume_cap (bool): Keyword-only. False skips the volume cap on the
            sale ladders (_position_sale_value): likewise only for the walk's
            count of trims the cap cut or held back.

    Returns:
        tuple[KellyTrim, tuple | None]: (the decision; its sale as (how many
            contract pairs each trade sells, each trade's sale as
            _position_sale_value gives it), or None when nothing is sold).

    Raises:
        TypeError: If settings is not a config.LiveSettings (a bare k, say),
            before anything is read.
    """
    if not isinstance(settings, LiveSettings):
        # A bare k (a number in place of the settings) is refused before
        # anything is read, never half-way through the forecast
        raise TypeError(f"_kelly_trim takes the day's LiveSettings, got {settings!r}")
    first = position[0]
    bids = _fresh_bids(first, day, stale_check=stale_check) if _exact_pair(position) else None
    if bids is None:
        return _NO_TRIM, None
    # A lone leg: market A has paid out, and the trim sells market B alone
    lone = _lone_leg(first, day)
    yes_bid_a, no_bid_a, yes_bid_b, no_bid_b = bids
    # config.held_pair_kelly_prob: the chance a new trade of the pair is
    # sized with, at these quotes and the pair's own k (the run's, or that
    # day's table's cell for the trade's Kalshi category in the band of
    # these quotes' mid spread), as a live trim reads it; each ask is 1
    # minus the other side's bid. None: no chance to read, or no k
    win_prob = held_pair_kelly_prob(first.pair_type, 1.0 - no_bid_a, 1.0 - yes_bid_a,
                                    1.0 - no_bid_b, 1.0 - yes_bid_b,
                                    settings=settings, category=first.kalshi_category)
    if win_prob is None:
        return _NO_TRIM, None
    # The best bid of the side each leg holds (scanner.leg_sides), and what
    # one contract pair sells for there after the fee
    side_a, side_b = leg_sides(first.pair_type)
    bid_a = yes_bid_a if side_a == "yes" else no_bid_a
    bid_b = yes_bid_b if side_b == "yes" else no_bid_b
    # Each leg at its own market's fee multiplier (every trade of an exact
    # pair is the same two markets, so the first trade's are the pair's)
    mult_a, mult_b = _trade_fee_multipliers(first)
    top_value = bid_a + bid_b - fee_per_pair_approx(bid_a, bid_b, multiplier_a=mult_a,
                                                    multiplier_b=mult_b)
    # Each sale the rule asks about, kept so the one it picks is not valued twice
    sales: dict[int, tuple] = {}

    def net_sale(pairs: int) -> float | None:
        """What selling `pairs` contract pairs returns after fees; None when it cannot be sold."""
        sold = _last_bought_first(position, pairs)
        valued = _position_sale_value(position, day, sold=sold, stale_check=stale_check,
                                      volume_cap=volume_cap)
        # None: the bids hold fewer. A leg with no sale price has paid out:
        # on a lone leg that is market A, worth its $0 payout; on a pair
        # there is no pair left to sell
        if valued is None or any(None in (sale[2][1:] if lone else sale[2])
                                 for sale in valued[0]):
            return None
        sales[pairs] = (sold, valued[0])
        return valued[1]

    # config.kelly_trim_count: the rule, capped as a new trade of this pair
    # type is (config.pair_size_cap, the one cap definition, which live trims
    # read too)
    decision = kelly_trim_count(sum(trade.n for trade in position), portfolio_value,
                                win_prob, pair_size_cap(first.pair_type, cap),
                                top_value, net_sale)
    if not decision.sell:
        return decision, None
    if decision.sell not in sales:
        # The rule returns only a count it priced; should it ever return
        # another, price it here
        net_sale(decision.sell)
    return decision, sales.get(decision.sell)


def _pair_price(trade: BacktestTrade, day: date) -> float:
    """
    One contract pair's total price at the checkpoint on `day`: the side held on each market, added.

    Each leg is read through _leg_mark, the quote an open trade is valued
    at: the latest usable ask of the side it holds (scanner.leg_sides: YES on
    market A and NO on market B for a time-series pair), its payout once its
    market has paid out, or the price it paid before that side has had a
    usable ask. It is the backtest's reading of the price
    config.pair_price_move compares at two moments.

    Args:
        trade (BacktestTrade): An open trade of the pair.
        day (date): A checkpoint date on its legs' weekly grid.

    Returns:
        float: The two legs' values per contract, added, in dollars.

    Raises:
        ValueError: From LegQuotes.at_checkpoint, for a day off the legs'
            checkpoint grid, or before a leg's quotes begin.
    """
    return _leg_mark(trade, 0, day) + _leg_mark(trade, 1, day)


def _last_trade_day(position: list[BacktestTrade],
                    last_trim: dict[tuple[str, str], date]) -> date:
    """
    The day of the last trade on a held pair: its latest purchase or add-on, or a later trim.

    The one definition of that day, so the wait after a trade
    (config.rebalance_rested) and the price move (_price_move) count from
    the same day, for a trim and for an add-on alike (_held_pair_move). A
    trim counts as a trade on the pair. The open trades are
    enough for the purchases: one that left them was sold by a trim (noted
    in last_trim, which is later) or left with its whole pair (a
    take-profit sale or a pay-out).

    Args:
        position (list[BacktestTrade]): The open trades of one exact pair
            (the same two markets, bought the same way round), oldest first.
        last_trim (dict[tuple[str, str], date]): (ticker A, ticker B) -> the
            last checkpoint a trim sold part of that pair at.

    Returns:
        date: The latest entry date among the open trades, or the last trim
            if that is later.
    """
    latest = position[-1]
    last_day = max(trade.entry_date for trade in position)
    trimmed = last_trim.get((latest.ticker_a, latest.ticker_b))
    if trimmed is not None and trimmed > last_day:
        last_day = trimmed
    return last_day


def _price_move(position: list[BacktestTrade], day: date,
                last_trim: dict[tuple[str, str], date]) -> float | None:
    """
    How far a held pair's total price has moved since the last trade on it, at the checkpoint on `day`.

    The last trade is the pair's latest purchase or add-on (the latest entry
    date among its open trades) or, when it is later, the last checkpoint a
    Kelly trim sold part of the pair at (_last_trade_day, the day the wait
    after a trade counts from too). The price (_pair_price) is read the
    same way at that checkpoint and at this one — the ask of the side held on
    each market — so neither what a trade paid nor the gap between a market's
    bid and ask counts as a move. For a lone leg (_lone_leg: the earlier
    market paid out $0, the later one still open) only the open market's ask
    is read (_leg_mark), at both moments, as a live trim reads it: the
    paid-out market sells nothing, so its payout is no move.
    config.pair_price_move sets the sign: the result is negative when the
    price fell. The Kelly trim's gate and the add-on gate both read it (an
    add-on through _held_pair_move, which never reaches a lone leg on
    Kalshi's settlement times, all written in UTC: an add-on to an exact pair
    needs both settlement dates after the checkpoint date).

    Args:
        position (list[BacktestTrade]): One position's open trades
            (_positions), oldest first.
        day (date): The checkpoint date the pair is looked at on.
        last_trim (dict[tuple[str, str], date]): (market A's ticker, market
            B's ticker) -> the last checkpoint a trim sold part of that pair
            at; a pair never trimmed is not a key.

    Returns:
        float | None: The move in dollars; None for a position the Kelly trim
            leaves alone whatever its price did: one that is not one exact
            pair (_exact_pair), or one with no quotes.

    Raises:
        ValueError: From LegQuotes.at_checkpoint, for a day off the legs'
            checkpoint grid, or when a leg's quotes begin after the day the
            pair was last traded on. Quotes the backtest builds
            (_attach_leg_quotes) begin on or before every entry day, since an
            entry needs a candle there; only hand-built quotes can begin later.
    """
    latest = position[-1]
    if latest.marks is None or not _exact_pair(position):
        return None
    # The same day the wait after a trade counts from
    last_day = _last_trade_day(position, last_trim)
    if _lone_leg(latest, day):
        # A lone leg: its own market's price alone, then and now. The paid-out
        # market sells nothing, so it counts 0 at both moments and its payout
        # never reads as a move (as a live trim measures it)
        return pair_price_move(_leg_mark(latest, 1, last_day), _leg_mark(latest, 1, day))
    # config.pair_price_move: the shared rule's own measure of a move
    return pair_price_move(_pair_price(latest, last_day), _pair_price(latest, day))


def _held_pair_move(trades: list[BacktestTrade], day: date,
                    last_trim: dict[tuple[str, str], date]) -> tuple[date, float | None]:
    """
    When a held pair last traded, and how far its total price has moved since, for an add-on to it.

    An add-on is a rebalance, so it reads the very day and price a Kelly
    trim of the pair reads: the day of its latest purchase, add-on or trim
    (_last_trade_day) and the move of its total price since then
    (_price_move). The walk's add-on gate waits on the first and, with a
    minimum, holds the add-on back until the second is large enough.

    Args:
        trades (list[BacktestTrade]): The open trades of one exact held
            pair, oldest first (its add-on record's trades).
        day (date): The checkpoint date the add-on would be made on.
        last_trim (dict[tuple[str, str], date]): (market A's ticker, market
            B's ticker) -> the last checkpoint a trim sold part of that pair
            at; a pair never trimmed is not a key.

    Returns:
        tuple[date, float | None]: The day of the last trade on the pair,
            and the move in dollars since then (negative for a fall; None
            when the pair has no quotes, or is not one exact pair).

    Raises:
        ValueError: From LegQuotes.at_checkpoint, as _price_move.
    """
    return _last_trade_day(trades, last_trim), _price_move(trades, day, last_trim)


def _lone_leg_move(lone_legs: list[dict], day: date,
                   last_trim: dict[tuple[str, str], date]) -> tuple[date, float | None]:
    """
    When a lone held leg last traded, and how far its own market's price has moved since.

    A lone leg is one held market whose partner in every open trade holding
    it has paid out (_lone_leg_records), so a new pair beside it is an
    add-on to that one market. Its last trade is the latest purchase among
    those open trades or, when it is later, the last trim of any of their
    pairs (a trim made while the pair was still whole). Its price is that
    one market's: the ask of the side held there (_leg_mark), read on the
    newest of those trades at that day and at `day`, through
    config.pair_price_move, which sets the sign. The market can be market A
    in one trade and market B in another, so each trade's own side of it is
    read.

    Args:
        lone_legs (list[dict]): The held market's open leg records, oldest
            first, each with its "trade" and "ticker".
        day (date): The checkpoint date the add-on would be made on.
        last_trim (dict[tuple[str, str], date]): (market A's ticker, market
            B's ticker) -> the last checkpoint a trim sold part of that pair
            at; a pair never trimmed is not a key.

    Returns:
        tuple[date, float | None]: The day of the leg's last trade, and the
            move of its market's price since then, in dollars (negative for
            a fall; None when the newest trade has no quotes).

    Raises:
        ValueError: From LegQuotes.at_checkpoint, for a day off the leg's
            checkpoint grid, or before its quotes begin.
    """
    trades = [leg["trade"] for leg in lone_legs]
    last_day = max(trade.entry_date for trade in trades)
    for trade in trades:
        trimmed = last_trim.get((trade.ticker_a, trade.ticker_b))
        if trimmed is not None and trimmed > last_day:
            last_day = trimmed
    latest = trades[-1]
    if latest.marks is None:
        return last_day, None
    # Which leg of the newest trade holds the market (A in one trade, B in another)
    index = 0 if latest.ticker_a == lone_legs[-1]["ticker"] else 1
    # config.pair_price_move: the shared rule's own measure of a move
    return last_day, pair_price_move(_leg_mark(latest, index, last_day),
                                     _leg_mark(latest, index, day))


def _resolve_rebalance_min_days() -> int:
    """
    Check how many days a held pair must go without a trade before it may be added to or trimmed.

    Reads this module's REBALANCE_MIN_DAYS_SINCE_TRADE when called (patch
    backtester's, never config's). Called by every simulation that adds to
    or trims held pairs, before any entry is scored, and by
    run_backtest_sweep before its fetch, so a bad value stops the run at
    once.

    Returns:
        int: A whole number from 0 (no wait) to
            config.REBALANCE_MIN_DAYS_SINCE_TRADE_MAX.

    Raises:
        ValueError: For a bool, a number that is not whole, or one outside
            that range.
    """
    # config.rebalance_min_days: the one check of this number
    return rebalance_min_days(REBALANCE_MIN_DAYS_SINCE_TRADE)


def _rebalance_wait_text(min_days: int) -> str:
    """
    Say, for a log line, how long a held pair must go without a trade before it is added to or trimmed.

    Args:
        min_days (int): A resolved day count (_resolve_rebalance_min_days).

    Returns:
        str: "with no wait after a trade on it" for 0; otherwise e.g. "only
            when at least 7 days have passed since the last trade on it".
    """
    if min_days == 0:
        return "with no wait after a trade on it"
    passed = "day has" if min_days == 1 else "days have"
    return f"only when at least {min_days} {passed} passed since the last trade on it"


def _resolve_min_move(min_move: float | None, rebalances: Any) -> float | None:
    """
    Check the least price move an add-on to, or a Kelly trim of, a held pair needs.

    The price-move rule (_simulate_at_discount's min_move, CapSweep's):
    a held pair is added to or looked at for trimming only once its total
    price is at least this far above or below where it stood at the last
    trade on it (_price_move; a lone leg's own market, _lone_leg_move). It
    means nothing on a run that neither adds to nor trims held pairs, so it
    is refused there.

    Args:
        min_move (float | None): A number of dollars from the finest price
            step (MIN_ACTIVE_PRICE_DOLLARS) to 1 (0.10 is ten cents), or None
            for no minimum.
        rebalances (Any): Whether the run adds to or trims held pairs
            (add_to_held or trim_to_kelly); any true value means it does.

    Returns:
        float | None: The minimum as a builtin float, or None.

    Raises:
        ValueError: If min_move is set on a run that neither adds to nor
            trims held pairs, or is a bool, not a real number, NaN, below
            the finest price step or above 1.
    """
    if min_move is None:
        return None
    if not rebalances:
        raise ValueError("min_move needs add_to_held or trim_to_kelly: a run that "
                         "neither adds to nor trims held pairs has nothing to hold back")
    return _checked_min_move(min_move, "min_move")


def _checked_min_move(value: Any, name: str) -> float:
    """
    Check one minimum price move: a dollar amount from the finest price step to 1.

    A move smaller than one price step is no price move, and a minimum
    that small would sit inside the float slack config.price_move_reached
    allows, where a flat price would pass as a move.

    Args:
        value (Any): The minimum, in dollars.
        name (str): What the value is called in the error message.

    Returns:
        float: The minimum as a builtin float.

    Raises:
        ValueError: If value is a bool, not a real number, NaN, below
            MIN_ACTIVE_PRICE_DOLLARS or above 1.
    """
    checked = _validated_cap(value, name)
    if checked < MIN_ACTIVE_PRICE_DOLLARS:
        raise ValueError(f"{name} must be at least {MIN_ACTIVE_PRICE_DOLLARS!r} dollars "
                         f"(the finest price step), got {value!r}")
    return checked


def _move_label(min_move: float) -> str:
    """
    Name a minimum price movement for a run's label.

    Follows ", rebalancing" on the completion line of a run that adds to and
    trims held pairs (", trimming to Kelly" or ", adding to held pairs" on a
    run that does only one), so a run with a minimum never shares a label
    with one without, nor with a run at another minimum (_cap_percent prints
    every digit that tells two values apart). The live-rule line reads it
    too, for the saved live defaults' minimum (_live_rebalance_note).

    Args:
        min_move (float): The minimum, in dollars, in (0, 1].

    Returns:
        str: " only after a <cents>c price move", e.g. " only after a 10c
            price move" for 0.10.
    """
    return f" only after a {_cap_percent(min_move)}c price move"


def _resolve_rebalance_until(min_days: Any, rebalances: Any) -> int | None:
    """
    Check "Rebalance until": how near maturity a held pair may still be added to or trimmed.

    The rule (_simulate_at_discount's rebalance_min_days_to_maturity,
    CapSweep's) is the live setting's (LiveSettings.rebalance_min_days_to_maturity),
    checked the same way: one of config.REBALANCE_MATURITY_DAYS, as a real
    int. Its first choice, "maturity", always rebalances, so it reads as
    None (no minimum) on any run. Any other choice holds a rebalance back,
    so it means nothing on a run that neither adds to nor trims held pairs,
    and is refused there, as a minimum price move is (_resolve_min_move).

    Args:
        min_days (Any): One of config.REBALANCE_MATURITY_DAYS, or None for
            no minimum.
        rebalances (Any): Whether the run adds to or trims held pairs
            (add_to_held or trim_to_kelly); any true value means it does.

    Returns:
        int | None: The fewest whole days to maturity a rebalance needs;
            None for no minimum (None or "maturity" given).

    Raises:
        ValueError: For a value that is not an int of
            config.REBALANCE_MATURITY_DAYS (a bool, a float such as 7.0, a
            string, a numpy integer, any other number), or for a minimum on
            a run that neither adds to nor trims held pairs.
    """
    if min_days is None:
        return None
    # type() is int refuses a bool, a float such as 7.0 and a numpy integer
    if type(min_days) is not int or min_days not in REBALANCE_MATURITY_DAYS:
        raise ValueError(
            "rebalance_min_days_to_maturity must be "
            f"{', '.join(str(d) for d in REBALANCE_MATURITY_DAYS[:-1])} or "
            f"{REBALANCE_MATURITY_DAYS[-1]}, got {min_days!r}")
    if min_days == REBALANCE_MATURITY_DAYS[0]:
        # "maturity": always rebalance, which is no minimum
        return None
    if not rebalances:
        raise ValueError("rebalance_min_days_to_maturity needs add_to_held or trim_to_kelly: "
                         "a run that neither adds to nor trims held pairs has nothing to "
                         "hold back")
    return min_days


def _until_label(min_days: int) -> str:
    """
    Name a run's "Rebalance until" minimum in its completion line's label.

    In the words of the live "Live settings:" line (config._rebalance_until_text).

    Args:
        min_days (int): A resolved minimum (_resolve_rebalance_until), not None.

    Returns:
        str: ", until 7 days before maturity"; ", until 1 day before
            maturity" for 1.
    """
    return f", until {_rebalance_until_text(min_days)}"


def _split_trade(trade: BacktestTrade, pairs: int) -> BacktestTrade:
    """
    Take `pairs` contract pairs out of an open trade, as a trade record of their own.

    The Kelly trim sells part of a trade. The part sold becomes its own
    record (which _sold_copy then marks sold), and `trade` itself is changed
    in place to hold what is left, so every record the cash walk keeps of it
    stays valid. The cost and entry fees are divided in proportion, so the
    two parts add up to the trade (to float rounding); pay-out, profit and the figures
    read off them are worked out again for each part as the cash walk works
    them out for a whole trade.

    Args:
        trade (BacktestTrade): An open trade; changed in place.
        pairs (int): Contract pairs to take out: at least 1, fewer than trade.n.

    Returns:
        BacktestTrade: The part taken out, still unsold, with the trade's
            entry, markets and quotes.
    """
    share = pairs / trade.n
    part_cost, part_fees = trade.total_cost * share, trade.fees * share
    # What each contract pair paid, for the profit a win pays
    price_a, price_b = _paid_prices(trade)

    def figures(n: int, cost: float, fees: float) -> dict:
        """A part's count, cost, fees, pay-out and the figures read off them."""
        receipt = _settlement_receipt(n, trade.outcome_a, trade.outcome_b, trade.pair_type)
        profit = receipt - cost - fees
        expected = n * (1.0 - price_a - price_b) - fees
        invested = cost + fees
        ratio = profit / invested if invested > 0 else 0.0
        return {"n": n, "total_cost": cost, "fees": fees, "actual_payoff": receipt,
                "profit": profit, "profit_ratio": ratio,
                "monthly_profit_ratio": ratio * 30.0 / trade.holding_days,
                "expected_payoff": expected, "slippage": profit - expected,
                # Report only: the part's own count over the same volume
                "next_day_volume_share": (
                    None if trade.next_day_volume_share is None
                    else trade.next_day_volume_share * n / trade.n)}

    part = replace(trade, **figures(pairs, part_cost, part_fees))
    # What is left keeps the rest of the cost and fees
    for name, value in figures(trade.n - pairs, trade.total_cost - part_cost,
                               trade.fees - part_fees).items():
        setattr(trade, name, value)
    return part


def _sale_checkpoints(first: date, last: date) -> list[date]:
    """
    Every entry-checkpoint date from `first` to `last`: the dates a position can be sold on.

    Args:
        first (date): The first date (inclusive).
        last (date): The last date (inclusive).

    Returns:
        list[date]: Each SCHEDULED_RUN weekday in range, in order.
    """
    day = first
    # Advance to the first run weekday, then step a week at a time
    while day.weekday() != SCHEDULED_RUN.weekday:
        day += timedelta(days=1)
    out = []
    while day <= last:
        out.append(day)
        day += timedelta(weeks=1)
    return out


def _sale_stream(candidates: list[dict]):
    """
    The candidates as (date, candidate), with (date, None) at every other checkpoint a position may be sold on.

    The checkpoints run from the first candidate's date to the last pay-out
    date of any candidate (_sale_checkpoints), so a position can be sold on a
    Monday nothing is bought and after the last purchase.

    Args:
        candidates (list[dict]): Pass 2's candidates, in date order.

    Yields:
        tuple[date, dict | None]: In date order; a candidate date is never
            also yielded with None.
    """
    if not candidates:
        return
    grid = _sale_checkpoints(candidates[0]["entry_date"],
                             max(c["exit_date"] for c in candidates))
    at = 0
    for c in candidates:
        day = c["entry_date"]
        while at < len(grid) and grid[at] < day:
            yield grid[at], None
            at += 1
        while at < len(grid) and grid[at] == day:
            at += 1
        yield day, c
    for day in grid[at:]:
        yield day, None


def _sale_reach(point: "SweepPoint", levels: Iterable[float]) -> dict[float, int]:
    """
    For each level, the most days before maturity at which some position of a no-selling run would sell there.

    It replays the sell test on a run that never sold: at every checkpoint
    from the first entry to the last pay-out (_sale_checkpoints) it groups
    the trades open there — entered before it and paying out after it, the
    trades a selling walk would hold — into positions (_positions) and
    reads each at the checkpoint and the daily checks before it, as a sale
    would (_hold_readings, TAKE_PROFIT_HOLD_DAYS). For each position it
    also reads its days left before maturity (_days_left; a position with
    an unknown one is skipped, since a minimum never sells it) and records
    them against every level _reached_every_day holds at — a prefix of the
    ascending levels, since reaching a share means reaching every lower
    one. The value kept per level is the largest such count.

    What it guarantees, for SellSweep.sold_grid: a run selling at level L
    with a minimum of N days is the no-selling run itself whenever L is not a
    key, or N is more than the value at L. A selling run walks exactly as
    the no-selling run does until its first sale, and that first sale would
    have to be one of the (checkpoint, position) pairs replayed here that
    reaches L at every check with at least N days left — there is none.
    (The converse holds too: with N at or below the value the run sells at
    least once. Had it sold nothing before the (checkpoint, position) that
    set the value, it would reach that pair just as the no-selling run did,
    and sell it there.)

    Args:
        point (SweepPoint): A simulation that never sold (sell_at None).
        levels (Iterable[float]): The shares to test, each in (0, 1].

    Returns:
        dict[float, int]: level -> the most days left of a position that
            reaches it; a level no such position reaches is not a key. Empty
            when there is no trade.

    Raises:
        ValueError: For a point that sold, or a bad TAKE_PROFIT_HOLD_DAYS.
    """
    if point.sell_at is not None:
        raise ValueError("_sale_reach reads a run that never sold, "
                         f"not one selling at {point.sell_at!r}")
    hold_days = _resolve_hold_days()
    ascending = sorted(levels)
    reach: dict[float, int] = {}
    if not point.trades or not ascending:
        return reach
    by_entry = sorted(range(len(point.trades)), key=lambda i: point.trades[i].entry_date)
    first = point.trades[by_entry[0]].entry_date
    last = max(t.exit_date for t in point.trades)
    added = 0
    open_ids: list[int] = []
    for day in _sale_checkpoints(first + timedelta(days=1), last - timedelta(days=1)):
        # Open here: entered before this checkpoint, paying out after it
        while added < len(by_entry) and point.trades[by_entry[added]].entry_date < day:
            open_ids.append(by_entry[added])
            added += 1
        open_ids = [i for i in open_ids if point.trades[i].exit_date > day]
        if not open_ids:
            continue
        # In the order the trades were made, as the walk holds them
        open_trades = [point.trades[i] for i in sorted(open_ids)]
        for position in _positions(open_trades):
            left = _days_left(position, day)
            if left is None:
                # Never sold under a minimum (_far_enough)
                continue
            readings = _hold_readings(position, day, hold_days)
            if readings is None:
                continue
            for level in ascending:
                if not _reached_every_day(level, readings[1]):
                    # Nor any higher level
                    break
                reach[level] = max(reach.get(level, left), left)
    return reach


def _sale_cover(sales: tuple[SaleCheck, ...], levels: tuple[float, ...]) -> tuple[int, int]:
    """
    How far a selling run's own sales say it reaches: the fewest days left among them, and the highest level all reached.

    SellSweep.sold_grid reads it to tell, without simulating, which stricter
    sell settings walk exactly as a run it simulated. A run selling at level
    levels[i0] with a minimum of N0 days is the same run as one at
    levels[i], with a minimum of N days, whenever i0 <= i <= the index
    returned and N0 <= N <= the days returned. Two facts make it so. The
    stricter setting sells nothing the simulated run did not: a position
    that reaches levels[i] at every check reaches levels[i0] too, and one
    with at least N days left has at least N0. And the bounds say every sale
    the simulated run made also reaches levels[i] at every check with at
    least N days left, so the stricter setting makes each of those sales
    too. Walking side by side from the same start, the two runs therefore
    decide alike at every checkpoint and position, and stay one walk. This
    needs nothing about how a position's days left change over time (an
    add-on to a lone leg can join a market that closes later).

    Args:
        sales (tuple[SaleCheck, ...]): Every sale of one selling run
            (SweepPoint.sales), at least one.
        levels (tuple[float, ...]): The sell levels, ascending.

    Returns:
        tuple[int, int]: (the fewest days_left among the sales, -1 when one
            is unknown; the index in levels of the highest level every
            sale's profits reach at every check (_reached_every_day), -1
            when not even the lowest is).

    Raises:
        ValueError: For a run that made no sale: it says nothing about any
            other setting (sold_grid never simulates one).
    """
    if not sales:
        raise ValueError("_sale_cover reads a run that sold at least once")
    days = [sale.days_left for sale in sales]
    fewest = -1 if any(d is None for d in days) else min(days)
    top = -1
    for i, level in enumerate(levels):
        if not all(_reached_every_day(level, list(sale.profits)) for sale in sales):
            # Nor any higher level
            break
        top = i
    return fewest, top


# ─── Eligibility prefilter ─────────────────────────────────────────────────────

def _parse_iso_date(value: str | None) -> date | None:
    """
    Parse an ISO 8601 timestamp string to a date, tolerating missing/bad input.

    Shared by _can_ever_enter() and _extract_pairs()'s close-time windowing so
    the "can't parse it → treat as unknown, not an error" behavior is written
    exactly once.

    Args:
        value (str | None): An ISO 8601 timestamp string (e.g. "close_time" or
            "open_time" from a market dict), or None/empty if absent.

    Returns:
        date | None: The parsed date, or None if value is falsy or fails to
            parse. Never raises.
    """
    if not value:
        return None
    try:
        return datetime.fromisoformat(value).date()
    except (ValueError, TypeError):
        return None


def _parse_iso_datetime(value: str | None) -> datetime | None:
    """
    Parse an ISO 8601 timestamp string to a datetime, tolerating missing/bad input.

    Sibling of _parse_iso_date for the callers that need the time-of-day
    component, which the date-only helper throws away: the candlestick fetch
    window is expressed in unix seconds, so truncating a close_time to midnight
    would silently move the window. Same "can't parse it → treat as unknown,
    not an error" contract as _parse_iso_date.

    Args:
        value (str | None): An ISO 8601 timestamp string (e.g. "close_time"
            from a market dict), or None/empty if absent.

    Returns:
        datetime | None: The parsed datetime (naive or aware, exactly as the
            string expressed it), or None if value is falsy or fails to parse.
            Never raises.
    """
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except (ValueError, TypeError):
        return None


def _can_ever_enter(m: dict, start_date: date) -> bool:
    """
    Prefilter: could this market ever be one leg of an entered pair, of either type?

    Run on each market before grouping, by the fetch and again in both of
    _prepare_candidates' passes. It must keep exactly the markets some
    checkpoint of _find_entry's scan could reach, and changing it (or
    CANDLESTICK_PERIOD_INTERVAL_MINUTES) requires a new
    config.SETTLED_PREFILTER_CACHE_TAG.

    _find_entry() enters only at a checkpoint dated from start_date to the
    day before the earlier close, where both markets have a candle at or
    before it. Kalshi is observed never to serve a candle ending at or before
    the start of the candle period a market opened in, so a market is kept
    exactly when some checkpoint from start_date to its close date minus a
    day has its FLOOR, the start of its candle period (_checkpoint_floor),
    after open_time. The one-year lookback and max_horizon_days are left to
    _find_entry (one cached list serves every horizon).

    Exact only while each checkpoint falls on its own UTC date, which
    _prepare_candidates checks first. An open_time with no UTC offset (only a
    hand-edited cache) or outside datetime's range, or a checkpoint floor
    outside that range, gets the looser DATE TEST (a checkpoint on the
    opening date counts at any hour). It never raises: it runs in the fetch's
    workers, where an exception would end the run.

    Args:
        m (dict): Market dict as produced by historical._market_to_dict().
        start_date (date): Backtest start date; no earlier checkpoint is scanned.

    Returns:
        bool: False only when its times prove no checkpoint can enter it; True
            when unsure too, e.g. a missing or unreadable open_time/close_time
            (older caches). Never raises.
    """
    open_dt = _parse_iso_datetime(m.get("open_time"))
    close_d = _parse_iso_date(m.get("close_time"))
    if open_dt is None or close_d is None:
        # Can't prove ineligibility — keep it rather than risk dropping a
        # market that could actually enter a pair.
        return True

    # Naive (no offset): no moment to compare, so the docstring's date test.
    open_utc = None
    open_d = open_dt.date()
    if open_dt.utcoffset() is not None:
        try:
            open_utc = open_dt.astimezone(UTC)
        except OverflowError:
            # Outside datetime's range in UTC (only a hand-edited cache): the
            # date test too, never an exception out of an assembly worker.
            pass
        else:
            open_d = open_utc.date()

    # Every step below is a DIFFERENCE of dates, never a date plus a
    # timedelta, so no date near either end of datetime's range can raise
    # OverflowError.
    # The scan starts at the later of the opening date and start_date ...
    first = max(open_d, start_date)
    # ... may reach any checkpoint dated up to close_time's date minus one
    # day, exactly as _find_entry builds scan_end ...
    room = (close_d - first).days - 1
    # ... and its first checkpoint is on the first run weekday on or after
    # `first`, the same date _monday_timestamps's loop reaches.
    ahead = (SCHEDULED_RUN.weekday - first.weekday()) % 7
    # A checkpoint dated after the opening date has its floor after the
    # opening (checkpoints fall on their own UTC date). Only one on the
    # opening date can have its floor at or before it; then the first
    # reachable checkpoint is next week's. A floor outside datetime's range
    # counts as reachable (looser, never tighter).
    if open_utc is not None and ahead == 0 and first == open_d:
        floor = _checkpoint_floor(SCHEDULED_RUN, first)
        if floor is not None and open_utc >= floor:
            ahead = 7
    return ahead <= room


# ─── Pair grouping (metadata only, no prices) ─────────────────────────────────

def _pair_key(m: dict) -> str:
    """
    Combined grouping key for a market dict — event title joined with market title.

    Mirrors scanner.pair_key() for the backtester's dict-based market representation.
    The event_title prefix prevents cross-event option-label collisions in MVE
    markets — e.g. two markets both titled "Trump" in unrelated events will have
    different event titles and therefore won't be grouped together.

    Falls back to the bare title when event_title is missing (older cache files
    or non-MVE markets).

    Args:
        m (dict): A market dict in the compact historical._market_to_dict form.

    Returns:
        str: "{event_title} | {title}" when event_title is present, otherwise
            just the title (falling back to subtitle, then ticker, if the
            market has no title).
    """
    event_title = m.get("event_title") or ""
    title = m.get("title") or m.get("subtitle") or m.get("ticker", "")
    if not event_title:
        return title
    return f"{event_title} | {title}"


def _identical_wording_dicts(mA: dict, mB: dict) -> bool:
    """
    Dict-world mirror of scanner._identical_wording over cached market records.

    Compares the RAW (title, subtitle, event_title) strings, so a pair whose
    two contracts are worded identically cannot be "the same question at two
    deadlines" — the deadline is not in the wording at all.

    Args:
        mA (dict): A market dict in the compact historical._market_to_dict form.
        mB (dict): A second market dict, same form.

    Returns:
        bool: True only when all three strings match exactly. Missing keys read
            as "" on both sides, exactly as the live helper reads a falsy
            attribute.
    """
    return (
        (mA.get("title") or "", mA.get("subtitle") or "", mA.get("event_title") or "")
        == (mB.get("title") or "", mB.get("subtitle") or "", mB.get("event_title") or "")
    )


def _same_series_dicts(mA: dict, mB: dict) -> bool:
    """
    Dict-world mirror of scanner._same_series over cached market records.

    Resolves the series through the same scanner.event_series the live path
    uses, so the collapse of every combo (KXMVE*) prefix onto one family
    applies here identically: two combo tickets share a series while sharing no
    literal prefix (DR-55).

    Fails CLOSED like the live helper: an absent or unreadable event_ticker on
    either side reads as the same series, so a pair whose fixture identity
    cannot be established is refused (DR-02, DR-54).

    Args:
        mA (dict): A market dict in the compact historical._market_to_dict form.
        mB (dict): A second market dict, same form.

    Returns:
        bool: True when both records resolve to the same series, or when either
            is unreadable.
    """
    sa, sb = event_series(mA.get("event_ticker")), event_series(mB.get("event_ticker"))
    return not sa or not sb or sa == sb


# The private key a pair market's record carries its scheduled close under
# (whole Unix seconds), written by _prepare_candidates only while the
# scheduled-close switch is on and its series' rule gives one; popped otherwise
_SCHEDULED_CLOSE_KEY = "_scheduled_close"


def _maturity_close(m: dict, *, as_date: bool = False,
                    scheduled_only: bool = False) -> datetime | date | None:
    """
    The close a live run would have read for a market: its scheduled close, else its realized one.

    With the switch off, records carry no scheduled close, so this is the
    realized close, as before. Used for days-to-maturity, ranking, and
    cross-event pair order, gap and horizon. The exchange's
    own timing (candle windows, scan end, prefilter, payouts) keeps the
    realized close.

    With scheduled_only, only a carried scheduled close is returned, never
    the realized close (close_time): _buy_rule_close reads it that way, so
    "Skip if closing within" never judges a market on the close Kalshi
    recorded, which for an event that happened early is when it happened.

    Known cost: a pair more than 31 days apart by realized close but within
    30 by scheduled close is never visited, so it can only miss trades.

    Args:
        m (dict): A market record (the compact historical._market_to_dict form).
        as_date (bool): Keyword-only. Return the UTC date (the realized
            close's date as _parse_iso_date reads it when no scheduled close
            is carried).
        scheduled_only (bool): Keyword-only. True returns the carried
            scheduled close (or its date with as_date) and None when no
            scheduled close is carried, without ever reading close_time.
            False (the default) falls back to the realized close.

    Returns:
        datetime | date | None: The moment (or its date). None when no
            scheduled close is carried and close_time cannot be read, and
            with scheduled_only whenever no scheduled close is carried.
    """
    epoch = m.get(_SCHEDULED_CLOSE_KEY) if isinstance(m, dict) else None
    if isinstance(epoch, int) and not isinstance(epoch, bool):
        try:
            moment = datetime.fromtimestamp(epoch, tz=UTC)
        except (OverflowError, OSError, ValueError):
            moment = None
        if moment is not None:
            return moment.date() if as_date else moment
    if scheduled_only:
        # No scheduled close carried, and the realized one is never read here
        return None
    raw = m.get("close_time") if isinstance(m, dict) else None
    return _parse_iso_date(raw) if as_date else _parse_iso_datetime(raw)


def _deadline_profile_dict(m: dict) -> tuple:
    """
    Dict-world mirror of scanner._market_deadline_profile over cached records.

    Only the FIELD EXTRACTION is mirrored — the classification itself is
    scanner.deadline_profile, called here, so the live finder and this one can
    never disagree about what counts as a cumulative-deadline market (pinned by
    AST in tests/test_strategy.py).

    Every key is read with `.get(...) or ""`, matching _identical_wording_dicts:
    a cached record legitimately carries subtitle=None (historical
    ._market_to_dict stores `subtitle or yes_sub_title`, which is None when the
    payload had neither), and old records predate `event_title` entirely.

    One divergence to know, which no AST pin can catch: `event_title` reaches
    essentially every LIVE market but only a small fraction of cached ones (see
    config.BACKTEST_OUTCOME_LABEL_WARN_FRACTION for the measured coverage), so
    a market whose DECIDING field is its event title (no marker in its subtitle
    or title) reads as its event title's verdict live (cumulative for a
    "by <date>" event title, snapshot for an "on <date>" one) and as unknown
    here. At the
    phrasing-rule level, where the cache carries subtitles, the backtest's
    profile equals the live one or is unknown: the spans come only from the
    field that decided the verdict (DR-69), so a blank event title cannot
    change a profile the subtitle or title decided. (Before DR-69 the live
    spans also folded in the event title's dates, so the two paths could
    differ in either direction.) That is not a pipeline guarantee: a blank
    cached event_title changes the time-series group key itself.

    Args:
        m (dict): A market dict in the compact historical._market_to_dict form.

    Returns:
        tuple[str, tuple[str, ...]]: The record's (verdict, deadline spans).
    """
    return deadline_profile(
        m.get("event_title") or "", m.get("title") or "", m.get("subtitle") or "",
    )


def _stated_deadline_dict(m: dict, profile: tuple) -> date | None:
    """
    Dict-world mirror of the field extraction scanner.stated_deadline() reads.

    The arithmetic itself is scanner.stated_deadline, called here, so the live
    finder and this path can never disagree about which calendar day a rung's
    deadline names (pinned by AST in tests/test_strategy.py) — only the field
    extraction differs, exactly as _deadline_profile_dict mirrors
    scanner._market_deadline_profile. Every key is read with `.get(...) or ""`
    for the same reason: a cached record legitimately carries subtitle=None,
    and old records predate `event_title` entirely.

    The profile is PASSED IN rather than recomputed, because _extract_pairs
    classifies each group member exactly once and compares the cheap results
    pairwise (DR-70). _find_entry's ladder branch, which holds no such memo,
    is a deliberate exemption — see its own comments: it reads both rungs
    of each same-event pair on every call, bounded by the ladder pair
    count. With "Skip if closing within" on, _buy_rule_close (through
    _wording_close) reads a market's wording once per market per entry
    pass: _entries_for_band hands every _find_entry call of its pass one
    dict of the closes read so far (_closes), and a direct caller that
    hands none reads it once per leg per call. A read costs about 30
    microseconds.

    Two cache-vs-live field divergences reach this reader, and NEITHER is the
    one-directional guarantee DR-69 gives deadline_profile — that rule holds
    because spans come only from the deciding field, while stated_deadline's
    CROSS-CHECK reads all three fields, so blanking one can DISARM a refusal
    the live path applies. Measured on the 2026-09-22 snapshot's 113,303
    actively-statused markets, and again as ladder PAIRS through
    _extract_pairs(..., same_event_ladders=True) on the same snapshot (378
    ladders live):

    * event_title, which reaches essentially every live market and only a
      small fraction of cached ones. Mostly the narrow direction: 71 markets
      read a date live and `unknown` from the cache shape, i.e. a missed
      ladder. But 1 goes the OTHER way — KXACAREPEAL-29-29JAN20, whose event
      title "before 2029" (2028-12-31) is disjoint from its own title and
      subtitle ("Before Jan 20, 2029"), so live REFUSES it for a field
      conflict and the blank-event_title cache dates it 2029-01-19. None reads
      a DIFFERENT day, and at pair level the two shapes agree exactly (378
      ladders either way, 0 extra, 0 missing).
    * subtitle, which a cached record legitimately carries as None, and which
      is the MATERIAL one because DR-69 makes it the deciding field: blanking
      it moves the decision to the TITLE, so the rung reads a different day
      rather than none. 649 markets live-only, 53 cache-only and 9 reading a
      DIFFERENT day (e.g. KXMEDIARELEASEPRISONBREAK-30JAN01-27JAN01, subtitle
      "Before Jan 1, 2027" live against the title's "before Jan 1, 2030" from
      the cache shape). At pair level the subtitle-blank shape forms 246
      ladders: 136 of the live 378 missed AND 4 admitted that the live finder
      REFUSES (KXALIENS, KXGROK-GROK5, KXLEAVEGROUPKATSEYE, KXNEWGLENN, each
      a Nov/Dec rung pair whose subtitle "Before November" states no year).

    So a ladder-enabled backtest's pair population is NOT a subset of the live
    one on a subtitle-blank corpus, and the k-hat of the rule the switch
    shipped behind (not met — see config.TIME_SERIES_SAME_EVENT_LADDERS) was
    measured on exactly such a corpus (see CLAUDE.md's DR-67 residual
    list and the plan's own "prove the corpus before spending on it" step).

    Args:
        m (dict): A market dict in the compact historical._market_to_dict form.
        profile (tuple): That record's (verdict, spans) from
            _deadline_profile_dict().

    Returns:
        date | None: The last calendar day this rung's deadline includes, or
            None when its wording states no single placeable day.
    """
    return stated_deadline(
        profile,
        m.get("event_title") or "", m.get("title") or "", m.get("subtitle") or "",
    )


def _wording_close(m: dict) -> datetime | None:
    """
    The start (00:00 UTC) of the last day a market's wording includes, or None.

    "By Nov 22" includes Nov 22, so this is Nov 22 00:00 UTC. Kalshi almost
    always closes such a market later than this moment (typically at the end
    of that day, US Eastern time, early on Nov 23 in UTC), so judging it on
    this moment is stricter than a live run reading the real close, by the
    gap from that midnight to the real close. The exception is a market
    Kalshi lists to close before its wording's last day (a "By Dec 26"
    market listed to close Dec 21, say): there the backtest can buy closer
    to the real close than a live run would have, so it can buy what a live
    run skipped. known-gotchas/backtest-entries.md has how often each
    happens. Read from the wording alone
    (scanner.stated_deadline, through _stated_deadline_dict, on the record's
    own deadline profile), so it is known the day the market is listed and
    says nothing about how or when it settled. _buy_rule_close falls back to
    it when no scheduled close is carried.

    Args:
        m (dict): A market record (the compact historical._market_to_dict form).

    Returns:
        datetime | None: That day at 00:00 UTC (tz-aware); None when the
            wording states no single day (scanner.stated_deadline gives none).
    """
    # The wording's last included day, by the one definition the live and
    # backtest ladder rules share (scanner.stated_deadline)
    last_day = _stated_deadline_dict(m, _deadline_profile_dict(m))
    if last_day is None:
        return None
    return datetime(last_day.year, last_day.month, last_day.day, tzinfo=UTC)


def _buy_rule_close(m: dict) -> datetime | None:
    """
    The close "Skip if closing within" judges a settled market on.

    The scheduled close where one is carried (_maturity_close with
    scheduled_only): what a live run read. Otherwise _wording_close, the
    start of the last day the market's wording includes. Never the close
    Kalshi recorded (close_time): a market whose event happened early closed
    early, so judging it on that close would read the outcome and skip a
    purchase a live run made. _find_entry reads it once per market per
    entry pass (through the pass's _closes; a direct caller with no such
    dict reads it once per leg per call) and hands both legs' to
    config.closes_far_enough at each Monday checkpoint.

    Args:
        m (dict): A market record (the compact historical._market_to_dict form).

    Returns:
        datetime | None: A tz-aware UTC moment; None when no scheduled close
            is carried and the wording states no single day, and then the
            pair is not bought.
    """
    scheduled = _maturity_close(m, scheduled_only=True)
    return scheduled if scheduled is not None else _wording_close(m)


def _ts_group_key(m: dict) -> str:
    """
    The time-series grouping key of one market dict — the single definition in
    this module.

    Read by BOTH _group_by_normalized_title, which groups on it, and
    _index_eligible_keys, which decides from it which eligible records are
    worth materializing at all (SS-1). One definition is what makes that
    decision exact: a key the index computed differently from the grouping
    would drop a record the grouping needs.

    The key itself is scanner.time_series_group_key — the same helper the live
    finder calls, pinned by AST in tests/test_strategy.py — over _pair_key
    (event_title + market title, so an option label shared across unrelated
    events does not collide) and the subtitle, which keeps two different
    OUTCOMES (two strikes of one daily family) out of one group (DR-01).

    Args:
        m (dict): A market dict in the compact historical._market_to_dict form.
            A cached `subtitle` of None reads as absent, exactly as `or ""`
            reads it everywhere else.

    Returns:
        str: The normalized key. An empty string means the market is not
            grouped for time-series detection at all (its title normalizes
            away).
    """
    # The live finder's own key helper, never a local copy: the backtester
    # once keyed on its own normalize_title call and so reproduced DR-01
    # instead of detecting it.
    return time_series_group_key(_pair_key(m), m.get("subtitle") or "")


def _ladder_keys_dict(m: dict, question_key: str | None = None) -> frozenset:
    """
    Return the ladder labels of one cached market, through scanner.ladder_keys.

    A cached market often has no event title, so its question label can
    match more markets than it would live.

    Args:
        m (dict): One cached market record.
        question_key (str | None): The market's question with its dates
            removed, if already known. None works it out (slower).

    Returns:
        frozenset: Up to two labels, one for the event and one for the question.
    """
    return ladder_keys(m.get("event_ticker"),
                       _ts_group_key(m) if question_key is None else question_key)


def _group_by_normalized_title(markets: Iterable[dict]) -> dict[str, list[dict]]:
    """
    Group markets by date-stripped combined key (event_title + title) plus the
    outcome label (subtitle), for time-series pair detection.

    Mirrors the live scanner exactly by calling the same helper,
    scanner.time_series_group_key, through this module's one definition of the
    key, _ts_group_key — the two-link chain is pinned by AST in
    tests/test_strategy.py.

    Args:
        markets (Iterable[dict]): Market dicts in the compact
            historical._market_to_dict form, walked once.

    Returns:
        dict[str, list[dict]]: Mapping of normalized (event_title + title +
            subtitle) key -> member markets, for groups with >= 2 members. A
            market whose key normalizes to an empty string is dropped.

    Note:
        Day slices cached before the 2026-08 subtitle fix carry subtitle=None,
        which time_series_group_key reads as absent — such records still group
        by title alone, so an old cache reproduces the pre-DR-01 grouping. See
        CLAUDE.md's subtitle-drift gotcha for how to refresh them.
    """
    groups: dict = defaultdict(list)
    for m in markets:
        # Same key as the live scanner, through the same helper: _pair_key
        # combines event_title + market title (so an option label shared across
        # unrelated events does not collide) and the subtitle keeps two
        # different OUTCOMES — two strikes of one daily family — out of one
        # group. This mirror reproduced DR-01 and so could never detect it.
        norm = _ts_group_key(m)
        if norm:
            groups[norm].append(m)
    return {k: v for k, v in groups.items() if len(v) >= 2}


def _extract_pairs(
    groups: dict, *, same_event_ladders: bool | None = None,
) -> list[tuple[dict, dict, str, str]]:
    """
    Return list of (market_a, market_b, canonical_title, group_key) tuples where
    the two markets have different event_tickers — or, with same-event deadline
    ladders enabled, are two dated cumulative rungs of ONE event — AND are not
    two events of one series worded identically, AND state two different
    cumulative deadlines. No price filtering at this stage.

    Every group is a time-series group: one question, date stripped, plus its
    outcome label, keyed by the normalized string _group_by_normalized_title
    builds (time_series_group_key, the live finder's own key).

    The one-series rule (DR-02, DR-54) mirrors the live time-series finder
    through _same_series_dicts / _identical_wording_dicts: two events
    resolving to one series are two instances of one recurring fixture, so
    identical wording across them is one question about two DIFFERENT events.
    Two combo tickets resolve to one series while sharing no literal prefix
    (DR-55). The test is the conjunct of the two, because the wording here is
    only date-stripped-equal and a genuine cumulative pair (deadline IN the
    wording) must survive.

    Both legs must also be CUMULATIVE-deadline markets ("will X happen BY
    <date>") stating two DIFFERENT deadlines — scanner.cumulative_deadline_pair
    over scanner.deadline_phrasing, the same helper find_time_series_pairs'
    item 4 calls, applied here through _deadline_profile_dict (DR-67). A
    snapshot family ("price ON <date>") groups here exactly as it does live —
    the grouping key is untouched — and is refused here exactly as it is live,
    a heuristic over wording rather than a proof.

    The pair type is NOT a parameter: every pair returned is a time-series
    pair, and _prepare_candidates attaches the "time_series" label to each
    returned tuple itself. Each group's key is returned as the pair's
    canonical title and as its group_key.

    Members are sorted ascending by close_time and swept with a two-pointer
    window bounded by MAX_DEADLINE_GAP_DAYS + 1 day of margin: _find_entry()
    unconditionally rejects any cross-event pair whose close dates differ by
    more than MAX_DEADLINE_GAP_DAYS, so pairs outside that window can never
    produce an entry and are skipped without ever being materialized as a
    candidate pair (they are counted, never enumerated — see below). The
    window reads the REALIZED close dates even with the scheduled close on,
    so a pair whose realized closes are beyond it but whose scheduled closes
    sit within MAX_DEADLINE_GAP_DAYS is never visited (a recorded residual;
    it can only miss trades — see _maturity_close). The +1 day margin
    is slack only (it can never cause a pair within the true limit to be
    skipped) — _find_entry() still applies the exact
    `.days > MAX_DEADLINE_GAP_DAYS` cutoff itself. Members with a missing or
    unparseable close_time are dropped from this sweep, and counted
    (group-local only), because _find_entry() unconditionally requires
    close_time on both legs and returns None immediately without it.

    EVERY PAIR OF A GROUP'S MEMBERS IS ACCOUNTED FOR (M10). Each count below
    is reported once, at the end of the call, on its own silent-at-zero INFO
    line, and together with the pairs returned they cover every pair of
    members of every group this call receives. A group first sets aside its
    members with no readable close_time (counted as MEMBERS, not pairs — no
    pair involving one is ever formed), then splits the pairs of the rest at
    the sweep's close-date window: the pairs beyond it are counted as never
    visited (no rule is evaluated on them — the window is a performance
    bound: _find_entry rejects a cross-event pair that far apart anyway, and
    a same-event one would be refused with the ladder switch off and is
    judged by the ladder sub-pass with it on), and each pair inside it is
    either returned or refused as both markets on one event ticker (counted
    only while the ladder switch is off; with it on the pair belongs to the
    ladder sub-pass, which counts it there), as two events of one series
    worded identically, or for one of the three DR-72 wording reasons. With
    the switch on, the sub-pass's own lines count every same-event pair of
    the group, INCLUDING those the sweep's window excludes, so its
    population overlaps the never-visited count by exactly the same-event
    pairs beyond the window.
    The one exception is the `seen` guard, an uncounted `continue` that can
    fire only on a ticker listed twice in one group — a corpus the assembly's
    first-wins ticker dedup never produces — and that cannot cause a zero
    even then, since `seen` holds only pairs already returned for the group
    and so refuses nothing but a repeat of one. And a grouping with NO group
    of two or more members reaches this function as an empty dict, so
    _prepare_candidates logs the grouping's size on every run before calling
    it; between that line and these, every zero "Potential pairs" count has a
    logged cause.

    Each refusal is counted where it fires, so a corpus whose candidates are
    all refused — the shape a combo-heavy window takes, where identically
    worded KXMVE tickets share a group key — still says why its "Potential
    pairs" count is 0 (DR-66). Counting moves no check and changes no pair
    returned. The one-series line mirrors the line find_time_series_pairs
    logs for its one-series conjunct (M10); the same-event line has no live
    twin that counts the same thing — the live finder's disabled-ladder count
    is unwindowed and over actively priced markets — and neither do the
    never-visited and no-close_time lines, since the live finder sweeps
    every pair of a group (its gap cap is a counted rule, applied after the
    wording check) and drops a market without a close_time before grouping,
    with its own WARNING.

    SAME-EVENT DEADLINE LADDERS (DR-73), when same_event_ladders resolves
    True, are the mirror of scanner.find_time_series_pairs' ladder branch: two
    dated cumulative rungs of ONE event ("... before Sep 23, 2026?" and
    "... by Oct 16, 2026?", both KXSPACEXSTARSHIP-14) are a time-series pair,
    ordered by STATED deadline (scanner.stated_deadline / same_event_ladder)
    and capped on the STATED gap, never on close_time. They come from a
    SEPARATE per-event sub-pass over the same sorted `dated` list, carrying
    POSITIONAL indexes because group_profiles is positional; the windowed
    cross-event sweep above is untouched and still skips every same-event
    candidate, so the two populations cannot overlap.

    That sub-pass is deliberately UNWINDOWED. The close-date window exists
    because _find_entry rejects a CROSS-EVENT pair on its close gap, but a
    ladder is capped on its stated gap instead, and the two disagree
    routinely: in the archive 681 of 1,821 dated same-event pairs have a close
    gap of ZERO days (on the 101-slice sub-corpus, 101 of 408 ladder pairs, 37
    of which close at the identical INSTANT — the weaker reading is the one
    that matters, because _find_entry's cross-event branch orders on close
    DATETIMES and a zero-day gap at two times of day is still orderable),
    13 are ordered the wrong way round by realized close, and 463
    would be admitted on their close gap with a stated gap beyond the cap —
    against exactly 1 the other way, a pair whose stated gap is inside the cap
    while its realized closes sit further apart, which a windowed sub-pass
    would silently drop.

    Complexity, stated honestly: the sub-pass is O(B^2) per event bucket,
    NOT the O(N * window) the sweep pays. Measured bucket sizes (2026-09-22):
    max 26 on the live snapshot's 113,303 markets (KXNHLHART-27, 3,704
    same-event candidate pairs in all) — counted over every actively-STATUSED
    market, which is what this function sees; the live funnel in the
    TIME_SERIES_SAME_EVENT_LADDERS comment in config.py quotes 3,354 and max
    bucket 21 for the same snapshot AFTER the live price filter
    (scanner._filter_active_markets), so the two pairs of numbers describe two
    populations rather than disagreeing. Also max 3 on
    live_days/2026-09-08.json.gz (391,609 records, 6 candidate pairs); max 75
    on the strike-blind legacy slices, where a blank subtitle collapses a
    whole daily strike family onto one key — archive_days/2026-05-01.json.gz
    reaches 615,266 candidate pairs that way. That last figure is why the
    sub-pass does NO pairwise work at all while the switch is off (not even
    the bucketing).

    The LARGE_GROUP_WARN_THRESHOLD-style canary below covers ONE runaway event
    bucket, and nothing more: it fires on a single same-event bucket past that
    threshold, so it would stay silent through an exact repeat of the 615,266
    figure above, whose largest bucket is 75. That is deliberate rather than
    an oversight — the AGGREGATE cost is bounded by measurement instead, and
    the measurement is small: on that same 2026-05-01 slice the whole
    615,266-pair sub-pass costs +0.3 to +0.5 s against a ~19 s switch-off call
    (measured 2026-09-23, two runs each way), and it is paid only with the
    switch on — every default run since the 2026-09-26 decision. A per-call aggregate guard
    is the alternative and is deliberately not built; if the cost ever stops
    being negligible, sum len(idxs)*(len(idxs)-1)//2 across buckets here and
    warn past a second threshold.

    Args:
        groups (dict): Mapping of group key -> list of market dicts (the
            compact historical._market_to_dict form): the normalized
            title+outcome strings and members _group_by_normalized_title
            returns.
        same_event_ladders (bool | None): Whether to run the same-event ladder
            sub-pass. None (the default) resolves THIS MODULE's
            TIME_SERIES_SAME_EVENT_LADDERS — the by-value binding of
            config.TIME_SERIES_SAME_EVENT_LADDERS taken at import — at CALL
            time, so a run-level override and a monkeypatch OF THAT NAME both
            take effect, which a def-time default would silently ignore.
            Patching config.TIME_SERIES_SAME_EVENT_LADDERS is a silent no-op
            here, exactly as it is for scanner: this is NOT the
            time_series_profit_prob(k=None) idiom, which works only because
            that helper lives in config.py and reads config's own global.

    Returns:
        list[tuple[dict, dict, str, str]]: One (market_a, market_b,
            canonical_title, group_key) tuple per candidate pair, in group
            iteration order — the cross-event sweep's pairs for a group first,
            then that group's ladder pairs. Empty if no group has two members
            on different event_tickers whose wording states two different
            cumulative deadlines (and that are not two events of one series
            worded identically), and no group holds an admissible ladder.
    """
    pairs = []

    # Resolved at CALL time, never bound as a def-time default: the constant
    # is what a test monkeypatches and what --same-event-ladders overrides for
    # one run, and a `same_event_ladders: bool = TIME_SERIES_SAME_EVENT_LADDERS`
    # default would freeze the import-time value and ignore both. Same idiom
    # config.time_series_profit_prob uses for k (DR-73c).
    ladders_on = (TIME_SERIES_SAME_EVENT_LADDERS if same_event_ladders is None
                  else same_event_ladders)
    # Time-series candidates refused as not one question at two cumulative
    # deadlines, split by REASON (DR-72) — the mirror of the live scanner's
    # split, over deadline_pair_refusal, the one shared definition. Reported
    # once at the end of the call (silent at zero) — this function previously
    # reported nothing at all about refused pairs, so a rule that can empty
    # the strategy had no signal on this path.
    snapshot_skips = 0
    no_deadline_skips = 0
    same_deadline_skips = 0
    # The one-series and same-event refusals (M10), counted where they fire,
    # per CANDIDATE pair, and reported beside the three above (silent at
    # zero), so a zero "Potential pairs" count always has a logged cause. A
    # counter is only ever incremented immediately before the `continue` it
    # explains, so no check moves and no pair changes.
    #
    # ts_same_event_skips counts ONLY while the ladder switch is off: with it
    # on, a same-event candidate is not refused here but handed to the ladder
    # sub-pass below, which counts every one of them (unwindowed) on its own
    # lines, so counting it here as well would report it twice.
    ts_same_event_skips = 0
    ts_series_skips = 0
    # The two things the time-series sweep drops BEFORE any candidate is
    # visited (M10), so that a zero caused by them has a cause in the log
    # too. ts_undated_members counts MEMBERS (a member without a readable
    # close_time forms no pair at all); ts_beyond_window counts the pairs of
    # dated members the close-date window excludes. Both are tallied once per
    # outer index or per group — never per candidate — so the sweep's
    # O(n * window) cost is unchanged: at the window's `break`, every later
    # index is also beyond it (the members are sorted by close date).
    ts_undated_members = 0
    ts_beyond_window = 0
    # DR-73's same-event ladder sub-pass keeps its OWN counters, for the same
    # reason the live branch does: they count candidates INSIDE one event, a
    # population the three above have never seen, and folding them in blurs
    # exactly the distinction DR-72 split apart. Each is silent at zero.
    #
    # Two of the live branch's counters have no mirror here, deliberately.
    # ladder_disabled_skips is live-only: counting the disabled population
    # here would mean enumerating every same-event pair just to feed a
    # counter, which is 615,266 pairs on one real strike-blind day slice — the
    # switch-off path must do no pairwise work at all. (ts_same_event_skips
    # above is not that census: it counts only the same-event candidates the
    # windowed sweep already visits, so it costs no pairwise work of its own,
    # and it is a windowed subset of that census, not the census itself.)
    # ladder_price_sum_skips has nothing to count: this function applies no
    # price filter of any kind.
    ladder_no_event_skips = 0
    ladder_identical_wording_skips = 0
    ladder_snapshot_skips = 0
    ladder_no_deadline_skips = 0
    ladder_same_deadline_skips = 0
    ladder_undated_skips = 0
    ladder_field_conflict_skips = 0
    ladder_same_day_skips = 0
    ladder_gap_cap_skips = 0
    ladder_pairs = 0
    # Whether this CALL saw any group at all. With no group the ladder
    # sub-pass never runs, so its always-logged count below stays silent
    # rather than logging a "ladder candidates: 0" that reads as the pass
    # having run and found nothing; _prepare_candidates' "Groups of two or
    # more markets" line explains an empty grouping instead.
    saw_time_series_group = False
    for key, members in groups.items():
        canon = key

        if len(members) > LARGE_GROUP_WARN_THRESHOLD:
            # Visibility only — not a cap. Confirms the prefilter/windowing
            # above are actually keeping group sizes tractable in practice.
            logging.warning(
                "Pair-extraction group %r has %d members after filtering — "
                "still large; verify the eligibility prefilter is firing as expected",
                canon, len(members),
            )

        seen: set[frozenset] = set()

        saw_time_series_group = True
        # Time-series: sort by close_time and sweep only the pairs within
        # the deadline-gap window (see docstring above) instead of the
        # naive O(n^2) double loop over the whole group.
        dated = [(_parse_iso_date(m.get("close_time")), m) for m in members]
        dated = [(d, m) for d, m in dated if d is not None]
        # Members the sweep cannot place (M10): counted, never paired.
        ts_undated_members += len(members) - len(dated)
        dated.sort(key=lambda pair: pair[0])
        margin = timedelta(days=MAX_DEADLINE_GAP_DAYS + 1)
        n = len(dated)
        # Classify each member's wording ONCE, positionally, then compare
        # the cheap results pairwise below. The sweep is O(n * window), so
        # classifying per CANDIDATE would re-run the regex tables about 60x
        # more often than per member (2 legs x ~31 in-window neighbours on
        # TestExtractPairsPerformanceSmoke's 50,000-member group). Scoped to
        # this group and dropped with it: a corpus-wide ticker->verdict map
        # would add residency in exactly the place TS-07 did work to
        # reduce it.
        group_profiles = [_deadline_profile_dict(m) for _d, m in dated]
        for i in range(n):
            close_a, mA = dated[i]
            # The first index the window excludes for this mA; n when the
            # window reaches the end of the group (M10's never-visited
            # count — set only at the `break`, so no candidate pays for it).
            stop = n
            for j in range(i + 1, n):
                close_b, mB = dated[j]
                if close_b - close_a > margin:
                    # Sorted ascending by close_time — every further j is
                    # at least this far from mA, so nothing later qualifies.
                    stop = j
                    break
                if mA["event_ticker"] == mB["event_ticker"]:
                    # Two markets of ONE event: refused here with the
                    # ladder switch off; with it on, the ladder sub-pass
                    # below judges (and counts) the candidate instead.
                    if not ladders_on:
                        ts_same_event_skips += 1
                    continue
                # Mirror of the scanner's time-series conjunct: identical
                # wording across two events of one series is two instances
                # of one recurring fixture, not one question at two
                # deadlines (DR-02, DR-54).
                if _identical_wording_dicts(mA, mB) and _same_series_dicts(mA, mB):
                    ts_series_skips += 1
                    continue
                # Mirror of the scanner's cumulative-deadline rule, through
                # the SAME scanner.cumulative_deadline_pair: the two legs
                # must be one question at two different "by <date>"
                # deadlines. A snapshot family ("price ON <date>") groups
                # here exactly as it does live — the grouping key is
                # untouched — and is refused here exactly as it is live.
                # Deliberately a separate check from the one-series
                # conjunct above, not fused into it: they refuse different
                # shapes for different reasons.
                if not cumulative_deadline_pair(
                    group_profiles[i], group_profiles[j]
                ):
                    # Same decision as cumulative_deadline_pair, re-asked
                    # for its REASON (DR-72) through the one shared
                    # deadline_pair_refusal, so the verdict here and the
                    # boolean just tested can never disagree.
                    reason = deadline_pair_refusal(
                        group_profiles[i], group_profiles[j]
                    )
                    if reason == REFUSED_SNAPSHOT:
                        snapshot_skips += 1
                    elif reason == REFUSED_NO_STATED_DEADLINE:
                        no_deadline_skips += 1
                    elif reason == REFUSED_SAME_DEADLINE:
                        same_deadline_skips += 1
                    continue
                pair_key = frozenset([mA["ticker"], mB["ticker"]])
                if pair_key in seen:
                    continue
                seen.add(pair_key)
                pairs.append((mA, mB, canon, key))
            # Indexes stop..n-1 were never visited for this mA.
            ts_beyond_window += n - stop

        # ── DR-73: the same-event deadline ladder sub-pass ────────────
        # A SEPARATE pass, not a relaxation of the sweep above, for two
        # reasons. The sweep's `continue` on equal event tickers stays
        # exactly as it was, so every cross-event count and every
        # cross-event pair is untouched; and this pass is deliberately
        # UNWINDOWED, because a ladder is capped on its STATED gap while
        # the window bounds the CLOSE gap, and the two disagree
        # routinely (see the docstring's measured 463-against-1).
        #
        # Gated on the resolved flag, and the gate wraps the BUCKETING as
        # well as the pairwise loops: on a strike-blind legacy slice one
        # event bucket reaches 75 members and a whole slice reaches
        # 615,266 same-event candidate pairs, so a disabled census here
        # would cost real time on every switch-off run to report a number
        # nobody asked for. The live finder keeps that census instead,
        # where its memoized profiles make it free.
        if ladders_on:
            # Positional indexes, NOT members: group_profiles is indexed
            # by position in `dated`, and the stated-deadline memo below
            # keys the same way.
            event_buckets: dict[str, list[int]] = defaultdict(list)
            for idx, (_d, m) in enumerate(dated):
                event_buckets[m.get("event_ticker") or ""].append(idx)

            for event_ticker, idxs in event_buckets.items():
                if len(idxs) < 2:
                    continue
                if not event_ticker:
                    # Two members sharing an EMPTY event ticker share no
                    # event at all, so nothing identifies the ladder they
                    # would belong to. Fails closed, exactly as it did
                    # before this pass existed; counted per CANDIDATE
                    # pair so the number means the same thing as the live
                    # finder's.
                    ladder_no_event_skips += len(idxs) * (len(idxs) - 1) // 2
                    continue
                if len(idxs) > LARGE_GROUP_WARN_THRESHOLD:
                    # Visibility only, not a cap — the
                    # LARGE_GROUP_WARN_THRESHOLD idiom applied to the one
                    # quadratic loop in this function that has no window
                    # bounding it. Measured maxima are 26 live and 75 on
                    # a strike-blind legacy slice, so this cannot fire on
                    # any corpus on disk today; it exists so a future one
                    # cannot reintroduce the blow-up silently.
                    logging.warning(
                        "Same-event ladder bucket %r in group %r holds %d dated "
                        "rungs — the ladder sub-pass is O(B^2) and unwindowed; "
                        "verify this event is a deadline ladder and not a "
                        "strike family grouped strike-blind",
                        event_ticker, canon, len(idxs),
                    )
                # Each rung's stated deadline, read ONCE per member and
                # only for the members that actually land in a >= 2
                # bucket (DR-70's rule: a group of N members yields
                # O(N^2) candidates, and one event's ladder is the
                # densest such group there is; an index appears in
                # exactly one bucket, so this whole map is one read per
                # member). Each value is a PAIR of readings — the
                # cross-checked deadline, and the same read with the
                # cross-check disarmed (stated_deadline consults only its
                # three FIELD arguments, so "" for all three leaves the
                # deciding field's own day) — which is what separates
                # "this rung states no placeable day" from "this rung's
                # own fields name irreconcilable days" when a refusal is
                # counted. Same two-value shape, and the same second
                # read, as the live finder's ladder_deadlines map.
                rung_deadlines = {
                    idx: (
                        _stated_deadline_dict(dated[idx][1], group_profiles[idx]),
                        stated_deadline(group_profiles[idx], "", "", ""),
                    )
                    for idx in idxs
                }
                for x, i in enumerate(idxs):
                    for j in idxs[x + 1:]:
                        # Fresh per-candidate locals, never the bucket
                        # entries: a ladder may SWAP its legs below, and
                        # the same index reappears in every later
                        # candidate of this bucket.
                        mA = dated[i][1]
                        mB = dated[j][1]
                        if _identical_wording_dicts(mA, mB):
                            # Same event AND identical wording: the
                            # deadline is not in the wording, so there is
                            # nothing here to order two rungs by (DR-02's
                            # reasoning, one level in).
                            # cumulative_deadline_pair below would refuse
                            # it too, but counting it here keeps the
                            # ladder counters about ladders — it is the
                            # largest single ladder refusal live.
                            ladder_identical_wording_skips += 1
                            continue
                        if not cumulative_deadline_pair(
                            group_profiles[i], group_profiles[j]
                        ):
                            # The same three DR-72 reasons as the sweep
                            # above, through the same one shared
                            # deadline_pair_refusal, on their own
                            # counters.
                            reason = deadline_pair_refusal(
                                group_profiles[i], group_profiles[j]
                            )
                            if reason == REFUSED_SNAPSHOT:
                                ladder_snapshot_skips += 1
                            elif reason == REFUSED_NO_STATED_DEADLINE:
                                ladder_no_deadline_skips += 1
                            elif reason == REFUSED_SAME_DEADLINE:
                                ladder_same_deadline_skips += 1
                            continue
                        deadline_a, deciding_a = rung_deadlines[i]
                        deadline_b, deciding_b = rung_deadlines[j]
                        ladder = same_event_ladder(deadline_a, deadline_b)
                        if ladder is None:
                            # Two findings with different remedies,
                            # counted apart: a rung whose wording states
                            # no placeable day (a parser gap — year-less
                            # wording, mostly) against one whose own
                            # fields name irreconcilable days (stale
                            # wording in one of them).
                            if (deadline_a is None and deciding_a is not None) or (
                                deadline_b is None and deciding_b is not None
                            ):
                                ladder_field_conflict_skips += 1
                            else:
                                ladder_undated_skips += 1
                            continue
                        if ladder is SAME_DAY:
                            # Both rungs name ONE calendar day — one
                            # deadline spelled two ways ("by Mar 31,
                            # 2027" beside "before Apr 1, 2027"), not a
                            # two-rung ladder. Compared with `is`, never
                            # truthiness: SAME_DAY is a non-empty string.
                            ladder_same_day_skips += 1
                            continue
                        swap, stated_gap = ladder
                        if stated_gap > MAX_DEADLINE_GAP_DAYS:
                            # The ladder's OWN cap, on the STATED gap.
                            # _find_entry re-applies it on the same
                            # arithmetic, so this is the sweep's
                            # window-plus-exact-cutoff contract mirrored
                            # for ladders.
                            ladder_gap_cap_skips += 1
                            continue
                        if swap:
                            # market_a must be the EARLIER contract,
                            # which for a ladder means the earlier STATED
                            # deadline: the close_time sort above cannot
                            # order rungs that close at one instant.
                            mA, mB = mB, mA
                        pair_key = frozenset([mA["ticker"], mB["ticker"]])
                        if pair_key in seen:
                            continue
                        seen.add(pair_key)
                        ladder_pairs += 1
                        pairs.append((mA, mB, canon, key))
    # What the time-series sweep set aside before visiting anything (M10),
    # each silent at zero: without these, a zero caused by an unreadable
    # close_time or by a group whose members all close too far apart logged
    # nothing at all. Neither has a live twin (see the docstring). Worded as
    # never VISITED, not refused, and without "gap cap": no rule was evaluated
    # on these pairs, and the live finder's gap-cap line counts something
    # else — pairs already worded as two cumulative deadlines.
    if ts_undated_members:
        logging.info(
            "Time-series group members without a readable close_time, left "
            "out of pair extraction (_find_entry cannot enter a pair without "
            "one; counted as markets, not pairs): %d",
            ts_undated_members,
        )
    if ts_beyond_window:
        # This window uses the realized close dates, so with the scheduled
        # close on a pair can be skipped here that its scheduled closes would
        # allow (it can only miss trades)
        logging.info(
            "Time-series candidate pairs the sweep never visits because their "
            "close dates are more than %d days apart (a performance bound, no "
            "rule evaluated — _find_entry rejects a cross-event pair past %d "
            "days; with same-event ladders on, the ladder sub-pass still judges "
            "the same-event ones): %d",
            MAX_DEADLINE_GAP_DAYS + 1, MAX_DEADLINE_GAP_DAYS, ts_beyond_window,
        )
    # The one-series and same-event refusals (M10), each silent at zero. They
    # say "within the deadline-gap window, before price filters" like the
    # DR-72 lines below, because the windowed sweep never visits a candidate
    # beyond that window.
    if ts_same_event_skips:
        # Backtest-only: the live finder's nearest line ("Same-event
        # candidates skipped because same-event deadline ladders are
        # disabled ...") counts EVERY same-event candidate of a group, while
        # this counts only those inside the sweep's window, over eligible
        # settled markets — two different numbers, so two different wordings.
        # Logged only with the switch off; with it on, the ladder sub-pass's
        # own lines below account for the same candidates.
        logging.info(
            "Time-series candidates skipped because both markets carry the "
            "same event ticker and same-event deadline ladders are off for "
            "this run (within the deadline-gap window, before price "
            "filters): %d",
            ts_same_event_skips,
        )
    if ts_series_skips:
        # Mirror of the line find_time_series_pairs logs for its one-series
        # conjunct (M10); the parenthesis differs as the DR-72 lines' does.
        logging.info(
            "Time-series candidates skipped as two instances of one event "
            "series (identical wording, different fixture; within the "
            "deadline-gap window, before price filters): %d",
            ts_series_skips,
        )
    # Mirror of the live scanner's three-way split (DR-72), each silent at
    # zero: within the deadline-gap window this sweep already restricted
    # itself to, before any price filter runs (this function does no price
    # filtering at all — see the docstring).
    if snapshot_skips:
        logging.info(
            "Time-series candidates refused because a leg's deciding field "
            "is snapshot wording (within the deadline-gap window, before "
            "price filters): %d",
            snapshot_skips,
        )
    if no_deadline_skips:
        logging.info(
            "Time-series candidates refused because a leg's deciding field "
            "carries no recognised deadline wording or no comparable date "
            "(within the deadline-gap window, before price filters): %d",
            no_deadline_skips,
        )
    if same_deadline_skips:
        logging.info(
            "Time-series candidates refused because the two deciding fields "
            "state the same deadline, or truncate to one (within the "
            "deadline-gap window, before price filters): %d",
            same_deadline_skips,
        )
    # DR-73's own reporting, the mirror of the live finder's. Every line below
    # counts candidates INSIDE one event — a population none of the counters
    # above has ever seen — and each is silent at zero, so a run with the
    # switch off adds no LADDER line to this function's output (the sweep's
    # own same-event line above is not a ladder line). They say
    # "same-event sub-pass" rather than "within the deadline-gap window",
    # because that sub-pass is deliberately unwindowed (see the docstring).
    if ladder_no_event_skips:
        logging.info(
            "Same-event ladder candidates refused because the shared event "
            "ticker is empty (same-event sub-pass, before price filters): %d",
            ladder_no_event_skips,
        )
    if ladder_identical_wording_skips:
        logging.info(
            "Same-event ladder candidates refused because the two rungs' "
            "wording is identical (the deadline is not in the wording): %d",
            ladder_identical_wording_skips,
        )
    if ladder_snapshot_skips:
        logging.info(
            "Same-event ladder candidates refused because a rung's deciding "
            "field is snapshot wording: %d",
            ladder_snapshot_skips,
        )
    if ladder_no_deadline_skips:
        logging.info(
            "Same-event ladder candidates refused because a rung's deciding "
            "field carries no recognised deadline wording or no comparable "
            "date: %d",
            ladder_no_deadline_skips,
        )
    if ladder_same_deadline_skips:
        logging.info(
            "Same-event ladder candidates refused because the two rungs' "
            "deciding fields state the same deadline, or truncate to one: %d",
            ladder_same_deadline_skips,
        )
    if ladder_undated_skips:
        logging.info(
            "Same-event ladder candidates refused because a rung's deadline "
            "states no placeable calendar day (year-less wording, mostly — "
            "see scanner._span_deadline): %d",
            ladder_undated_skips,
        )
    if ladder_field_conflict_skips:
        logging.info(
            "Same-event ladder candidates refused because a rung's own "
            "wording fields name irreconcilable days (stated_deadline's "
            "cross-check): %d",
            ladder_field_conflict_skips,
        )
    if ladder_same_day_skips:
        logging.info(
            "Same-event ladder candidates refused because both rungs name "
            "one calendar day (one deadline spelled two ways): %d",
            ladder_same_day_skips,
        )
    if ladder_gap_cap_skips:
        logging.info(
            "Same-event ladder candidates worded as two different cumulative "
            "deadlines, refused at the %d-day STATED gap cap (price not "
            "evaluated): %d",
            MAX_DEADLINE_GAP_DAYS,
            ladder_gap_cap_skips,
        )
    if ladders_on and saw_time_series_group:
        # ALWAYS logged while the switch is on and the call saw a group, zero
        # included: a switch that silently produces nothing must be
        # distinguishable from one that is working and finding nothing
        # (DR-66). The live finder's counterpart counts pairs that SURVIVED
        # its one-best-per-group contest; this one counts candidates, because
        # which rung of a ladder trades is decided later here, in
        # _simulate_at_discount.
        logging.info(
            "Same-event ladder candidates among the time-series candidates: %d",
            ladder_pairs,
        )
    return pairs


# ─── Entry point detection from candlestick data ──────────────────────────────

def _checkpoint_datetime(d: date) -> datetime:
    """
    The entry checkpoint on date `d`: SCHEDULED_RUN.instant(d), the backtest's weekly UTC moment.

    _find_entry's checkpoints and the prefilter both come from SCHEDULED_RUN,
    so they cannot disagree. Tests patch backtester.SCHEDULED_RUN, never
    config.*.

    Args:
        d (date): The checkpoint's date (a run weekday, for every caller).

    Returns:
        datetime: The run's moment on d, tz-aware in UTC.

    Raises:
        zoneinfo.ZoneInfoNotFoundError, ValueError, OSError: Unresolvable zone.
        OverflowError: The moment is outside datetime's range.
    """
    # The same definition the scheduler's startup check uses
    return SCHEDULED_RUN.instant(d)


@functools.lru_cache(maxsize=4096)
def _checkpoint_floor(run: ScheduledRun, d: date) -> datetime | None:
    """
    The checkpoint's FLOOR: the start of the candle period holding the run's moment on date `d`.

    Candle periods are CANDLESTICK_PERIOD_INTERVAL_MINUTES long, counted from
    the Unix epoch. _can_ever_enter keeps a market only if it opened before
    some checkpoint's floor; a candle-period change needs a new
    config.SETTLED_PREFILTER_CACHE_TAG. Cached per (schedule, date), so a
    patched SCHEDULED_RUN never reads another schedule's answer.

    Args:
        run (ScheduledRun): The schedule whose moment is rounded down.
        d (date): The checkpoint's date.

    Returns:
        datetime | None: The floor, tz-aware in UTC; None when the moment is
            outside datetime's range (the prefilter then counts it reachable).

    Raises:
        zoneinfo.ZoneInfoNotFoundError, ValueError, OSError: Unresolvable zone.
    """
    period_seconds = CANDLESTICK_PERIOD_INTERVAL_MINUTES * 60
    try:
        # The run's UTC moment on d (config.ScheduledRun.instant), rounded
        # down to a candle-period boundary as _candle_window_open does
        instant = run.instant(d)
        return instant - timedelta(seconds=int(instant.timestamp()) % period_seconds)
    except OverflowError:
        return None


def _prefilter_cache_tag() -> str:
    """
    Build the cache tag naming the prefilter a backtest market list is assembled under.

    config.SETTLED_PREFILTER_CACHE_TAG plus SCHEDULED_RUN.cache_slug(), read
    when called, so a changed or patched schedule renames the cache. The
    fetch puts it in the cached list's file name.

    Returns:
        str: e.g. "checkpoint-v3-mon0900-America-Los_Angeles".
    """
    # The schedule's file-name-safe slug (config.ScheduledRun.cache_slug)
    return f"{SETTLED_PREFILTER_CACHE_TAG}-{SCHEDULED_RUN.cache_slug()}"


def _monday_timestamps(start_date: date, end_date: date) -> list[int]:
    """
    Generate the Unix timestamp of every entry checkpoint in the given date range.

    One per SCHEDULED_RUN weekday (despite the name, Monday only on the
    shipped schedule), each _checkpoint_datetime of that date. _find_entry
    scans them; _prepare_candidates checks the window holds any.

    Args:
        start_date (date): First date of the scan range (inclusive). The function
            advances to the first run weekday on or after this date.
        end_date (date): Last date of the scan range (inclusive).

    Returns:
        list[int]: One timestamp per run weekday in range; [] if none.

    Raises:
        zoneinfo.ZoneInfoNotFoundError, ValueError, OSError: Unresolvable zone.
        OverflowError: A checkpoint or weekly step outside datetime's range.
    """
    d = start_date
    # Advance to the first run weekday if start_date is not already one
    while d.weekday() != SCHEDULED_RUN.weekday:
        d += timedelta(days=1)
    ts_list = []
    while d <= end_date:
        ts_list.append(int(_checkpoint_datetime(d).timestamp()))
        d += timedelta(weeks=1)
    return ts_list


def _checkpoint_utc_times(start_date: date, end_date: date) -> list[str]:
    """
    List the distinct UTC times of day the entry checkpoints in a date range fall at.

    For run_backtest_sweep's "Entry checkpoint (backtest)" log line.

    Args:
        start_date (date): First date (inclusive).
        end_date (date): Last date (inclusive).

    Returns:
        list[str]: Ascending "HH:MM" UTC times, e.g. ["16:00", "17:00"] for
            09:00 Los Angeles time across a clock change; [] when none.

    Raises:
        ZoneInfoNotFoundError, ValueError, OSError, OverflowError: As _monday_timestamps.
    """
    return sorted({datetime.fromtimestamp(ts, UTC).strftime("%H:%M")
                   for ts in _monday_timestamps(start_date, end_date)})


def _candle_at_or_before(candles: list[dict], ts: int) -> dict | None:
    """
    Find the most recent candlestick at or before a given Unix timestamp.

    Candles are assumed to be sorted ascending by their "ts" field. Returns the
    last candle whose "ts" is <= ts, or None if no such candle exists. ("ts" is
    derived from the API's end_period_ts when the candle is fetched — see
    historical.fetch_candlesticks — so this is equivalently "at or before the
    candle's period end", just read off the dict's own key rather than the
    wire field name.) Nothing in the pipeline calls it: _find_entry looks up
    all of a pair's Mondays at once through _candles_at_or_before, which
    gives the same answers in one pass. It is kept as the plain version the
    tests check that function against (TestCandlesAtOrBefore).

    Args:
        candles (list[dict]): List of candle dicts with a "ts" key (unix timestamp).
            Must be sorted ascending by "ts".
        ts (int): The target Unix timestamp to search at or before.

    Returns:
        Optional[dict]: The last candle dict with ts <= the target, or None if all
            candles are after the target timestamp or the list is empty.
    """
    result = None
    for c in candles:
        if c["ts"] <= ts:
            result = c
        else:
            # Candles are sorted ascending, so once we exceed ts we can stop
            break
    return result


def _candles_at_or_before(candles: list[dict], timestamps: list[int]) -> list[dict | None]:
    """
    For each of several moments, find a market's latest candle at or before it.

    A faster way to do what _candle_at_or_before does, for many moments at
    once; _find_entry and _leg_quotes call it. _find_entry checks a pair at the
    entry checkpoint of every Monday of the pair's window and records each
    Monday on which the pair passes its entry checks. To check a Monday it
    needs each market's prices as of that checkpoint: the market's latest
    candle at or before that moment. A candle is one hour of
    a market's price history: the hour's end time ("ts") and the YES and NO
    ask prices at the end of that hour (the NO ask estimated as 1 − the YES
    bid).

    Calling _candle_at_or_before once per Monday would re-read the candle
    list from the start every time. The Mondays come in date order, so here
    each lookup carries on from where the previous one stopped, and one walk
    through the list answers them all. The answers are exactly
    _candle_at_or_before's, even for candles out of order, and a moment
    earlier than the previous one restarts from the first candle
    (TestCandlesAtOrBefore checks both).

    Args:
        candles (list[dict]): One market's candles, each a dict with a "ts"
            key (Unix seconds), normally in time order.
        timestamps (list[int]): The moments to look up, in Unix seconds;
            _find_entry passes its entry checkpoints (one per run weekday,
            Monday on the shipped schedule), in date order.

    Returns:
        list[dict | None]: For each moment, in order, _candle_at_or_before's
            answer — for time-ordered candles, the latest candle at or before
            that moment (the dict itself, not a copy) — or None when there is
            none.
    """
    found: list[dict | None] = []
    i = 0
    n = len(candles)
    previous: int | None = None
    for ts in timestamps:
        if previous is not None and ts < previous:
            # Earlier than the previous moment: start again from the first candle
            i = 0
        # Step forward to the first candle after this moment; the one just before it is the answer
        while i < n and candles[i]["ts"] <= ts:
            i += 1
        found.append(candles[i - 1] if i else None)
        previous = ts
    return found


def _usable_ask(raw: Any, side: str) -> float:
    """
    Read one candle close as an ask that can value a leg, or NaN.

    An ask is usable when it reads as a number strictly between 0 and 1 —
    the rule live applies to a held pair's ask (scanner._held_leg_worth) —
    so a sub-cent ask on a fine grid counts, while a YES ask of 1.00 (no one
    offering YES) does not. A NO ask must also be below
    _CANDLE_NO_ASK_CEILING: the candle stores the NO ask as 1 - the YES bid,
    clamped to 0.99 at most, so 0.99 is also what a YES-bid book with no bids
    reads as. Each bound is held PRICE_EPSILON inside, so float noise on a
    price sitting on a bound reads as that bound.

    Args:
        raw: A candle's "yes_ask_close" or "no_ask_close" (normally a float).
        side (str): "yes" for a YES ask, "no" for a NO ask.

    Returns:
        float: The ask when usable; NaN otherwise, which _leg_quotes skips,
            so the side keeps its last usable ask.
    """
    # historical.usable_candle_ask, which live selling reads candles with too
    return usable_candle_ask(raw, side)


def _moved_ts(candle: dict | None) -> int:
    """
    When a candle says its market last moved: its "moved_ts", as an int; -1 for none.

    _project_candles writes every in-memory candle's moved_ts; a candle without
    one (a hand-built list), or with one that is not a whole number of
    seconds, counts as never having moved. -1 rather than None keeps the
    arrays of these times integer arrays that the stale-quote check can do
    arithmetic on, and since it lies before any real time, the quote reads as
    stale (fails closed).

    Args:
        candle (dict | None): A candle, or None for no candle.

    Returns:
        int: The moved_ts, or -1.
    """
    if candle is None:
        return -1
    moved = candle.get("moved_ts")
    if isinstance(moved, (bool, np.bool_)) or not isinstance(moved, numbers.Real):
        return -1
    if not math.isfinite(moved) or moved != int(moved) or moved < 0:
        return -1
    return int(moved)


def _volume_ahead(ordered: list[dict], checkpoint_timestamps: list[int],
                  window: float) -> list[float]:
    """
    The contracts traded in the window after each checkpoint: candles ending in (checkpoint, checkpoint + window].

    Args:
        ordered (list[dict]): One market's candles, ascending by "ts".
        checkpoint_timestamps (list[int]): The weekly entry checkpoints, in Unix seconds.
        window (float): The window's length in seconds.

    Returns:
        list[float]: One sum per moment; NaN when a candle in its window
            carries no readable volume (not a finite number at least 0).
    """
    candle_end_timestamps = [c["ts"] for c in ordered]
    out: list[float] = []
    for moment in checkpoint_timestamps:
        lo = bisect.bisect_right(candle_end_timestamps, moment)
        hi = bisect.bisect_right(candle_end_timestamps, moment + window)
        total = 0.0
        for candle in ordered[lo:hi]:
            volume = candle.get("volume")
            if (isinstance(volume, (bool, np.bool_)) or not isinstance(volume, numbers.Real)
                    or not math.isfinite(volume) or volume < 0):
                total = float("nan")
                break
            total += float(volume)
        out.append(total)
    return out


def _leg_quotes(market: dict, candles: list[dict], start_date: date,
                depth_model: DepthModel | None = None, *,
                stale_max_age: float | None = None,
                volume_share: float | None = None) -> tuple[LegQuotes | None, int]:
    """
    Sample one market's candles into the prices that value an open leg in it (a LegQuotes).

    Day-end samples run from first_day — the later of start_date and the day
    the first candle can be read at a day's end — through the market's
    settlement date (or its last candle's date when it has no readable
    settlement time), each side's latest usable ask (_usable_ask) on a candle
    ending at or before the next UTC midnight. Checkpoint samples run over
    the same days, one at each entry checkpoint (_monday_timestamps), each
    side's latest usable ask on a candle ending at or before it. Both use
    _candles_at_or_before, the one candle lookup _find_entry uses, over the
    candles whose ask on that side is usable — so a side keeps its last
    usable ask through an empty book or an unreadable candle, and a side
    with no usable ask yet is NaN. A sample at or after the settlement time
    is the market's payout when the result is known (from its "result":
    "yes" pays YES, "no" pays NO); with an unknown result the asks go on.

    At each checkpoint it also records what selling would fetch (read only
    when a sale is simulated, _simulate_at_discount's sell_at): each side's
    bid, 1 - the other side's usable ask on the latest candle at or before
    the checkpoint, when that candle ended at most one candle period before
    it (NaN otherwise, and never carried forward), and whether the market
    had paid out by then (its exact settlement time, with a known payout).
    It records the same once a day over the day-end samples' days, for the
    days the sell rule checks before a sale (TAKE_PROFIT_HOLD_DAYS): each
    day's check is at the moment of the next checkpoint on or after it, less
    whole days, and reads the latest candle that ended in the 24 hours
    before it.

    And at each checkpoint and each day's check, what a synthetic order book
    reads: the contracts traded in the 24 hours up to it
    (depth_model.volume_24h, the snapshot's own definition; NaN when
    unknown), beside the depth model itself.

    And at each checkpoint, when the market last moved: the "moved_ts" of
    the latest candle at or before it (_project_candles: the end of the
    latest hour in which it traded or either side's quote changed; -1 when
    there is no such candle or it carries none), beside the run's limit on
    how old that may be, which _quote_is_fresh reads.

    Args:
        market (dict): The market's cached record ("ticker", "settlement_ts", "result").
        candles (list[dict]): Its hourly candles ("ts", "yes_ask_close",
            "no_ask_close", "volume"), in time order.
        start_date (date): The backtest's first trading date.
        depth_model (DepthModel | None): The depth model the quotes carry;
            None means no synthetic book.
        stale_max_age (float | None): Keyword-only. The run's stale-quote
            limit in seconds, carried on the quotes; None (the default)
            checks nothing.
        volume_share (float | None): Keyword-only. The run's volume cap,
            carried on the quotes beside the volume traded in the window
            after each checkpoint (BACKTEST_VOLUME_SHARE_WINDOW_SECONDS, read
            when called); None (the default) caps nothing.

    Returns:
        tuple[LegQuotes | None, int]: The market's quotes, None when it has no
            candle; and how many day-end samples before its payout were read
            from a candle more than _STALE_QUOTE_DAYS days old (reporting only).
    """
    if not candles:
        return None, 0
    ticker = market.get("ticker") or ""
    settled = _parse_iso_datetime(market.get("settlement_ts"))
    settle_ts = None
    if settled is not None:
        # Kalshi's times end in "Z"; a naive one (a hand-edited cache) is read
        # as UTC, and one outside the representable range as unknown
        if settled.tzinfo is None:
            settled = settled.replace(tzinfo=UTC)
        try:
            settle_ts = settled.timestamp()
            settled = settled.astimezone(UTC)
        except (OverflowError, ValueError, OSError):
            settled, settle_ts = None, None
    result = market.get("result")
    paid_yes = (1.0 if result == "yes" else 0.0 if result == "no" else float("nan"))
    if settle_ts is None:
        # No payout without a known settlement time
        paid_yes = float("nan")
    paid_no = 1.0 - paid_yes
    # From this moment every sample is the payout; None when the payout is unknown
    pays_from = settle_ts if paid_yes == paid_yes else None
    first_ts = min(c["ts"] for c in candles)
    last_ts = max(c["ts"] for c in candles)
    # The first day whose end (the next UTC midnight) a candle has ended by
    first_day = max(start_date, datetime.fromtimestamp(first_ts - 1, UTC).date())
    last_day = (settled.date() if settled is not None
                else datetime.fromtimestamp(last_ts, UTC).date())
    last_day = max(first_day, last_day)
    # Day ends as Unix times: the UTC midnight after each day
    day_ends = [(first_day.toordinal() + 1 + i - _EPOCH_ORDINAL) * _DAY_SECONDS
                for i in range((last_day - first_day).days + 1)]
    # The entry checkpoints over the same days, and the first one's date
    first_checkpoint = first_day
    while first_checkpoint.weekday() != SCHEDULED_RUN.weekday:
        first_checkpoint += timedelta(days=1)
    checkpoints = _monday_timestamps(first_day, last_day)
    stale_limit = _STALE_QUOTE_DAYS * _DAY_SECONDS
    # Each side's candles with a usable ask, in the candles' own order, as
    # small {"ts", "ask"} dicts, so a lookup lands on the latest usable ask
    usable: dict[str, list[dict]] = {}
    for side, key in (("yes", "yes_ask_close"), ("no", "no_ask_close")):
        usable[side] = [{"ts": c["ts"], "ask": ask} for c in candles
                        if (ask := _usable_ask(c.get(key), side)) == ask]

    def sample(moments: list[int], count_stale: bool) -> tuple[list[float], list[float], int]:
        """
        Read each side's latest usable ask at each moment (the payout from settlement on).

        Args:
            moments (list[int]): Unix times, in time order.
            count_stale (bool): Whether to count samples read from an old candle.

        Returns:
            tuple: (YES asks, NO asks, how many samples came from a candle
                more than _STALE_QUOTE_DAYS days before their moment, on
                either side).
        """
        # The one candle lookup _find_entry reads prices through
        found_yes = _candles_at_or_before(usable["yes"], moments)
        found_no = _candles_at_or_before(usable["no"], moments)
        yes_out: list[float] = []
        no_out: list[float] = []
        stale = 0
        for moment, yes_candle, no_candle in zip(moments, found_yes, found_no, strict=True):
            if pays_from is not None and pays_from <= moment:
                yes_out.append(paid_yes)
                no_out.append(paid_no)
                continue
            yes_out.append(float("nan") if yes_candle is None else yes_candle["ask"])
            no_out.append(float("nan") if no_candle is None else no_candle["ask"])
            if count_stale and any(c is not None and moment - c["ts"] > stale_limit
                                   for c in (yes_candle, no_candle)):
                stale += 1
        return yes_out, no_out, stale

    def bids(moments: list[int], recent: Callable[[int], bool]
             ) -> tuple[list[float], list[float], list[bool]]:
        """
        What a sale would fetch at each moment, and whether the market had paid out by then.

        A side's bid is 1 - the other side's usable ask on the latest candle
        at or before the moment, read only when that candle is recent
        enough (`recent` of its age in seconds) and never carried forward.
        Used twice below, with one bid rule for both: at the weekly
        checkpoints, where a sale happens (a candle at most one candle
        period old), and at each day's check of the sell rule's days before
        a sale (TAKE_PROFIT_HOLD_DAYS: that day's last quote, a candle from
        the 24 hours before it). Only the `recent` test differs.

        Args:
            moments (list[int]): Unix times, in time order.
            recent (Callable[[int], bool]): Whether a candle that ended that
                many seconds before a moment may be read there.

        Returns:
            tuple: (YES bids, NO bids, paid-out markers), one per moment;
                NaN where there is no bid.
        """
        yes_out: list[float] = []
        no_out: list[float] = []
        paid_out: list[bool] = []
        for moment, candle in zip(moments, _candles_at_or_before(candles, moments),
                                  strict=True):
            # Paid out by then: its exact settlement time, with a known payout
            is_paid = pays_from is not None and pays_from <= moment
            paid_out.append(is_paid)
            if is_paid or candle is None or not recent(moment - candle["ts"]):
                yes_out.append(float("nan"))
                no_out.append(float("nan"))
                continue
            # historical.candle_sale_bids, which live selling reads candles with too
            yes_bid, no_bid = candle_sale_bids(candle)
            yes_out.append(yes_bid)
            no_out.append(no_bid)
        return yes_out, no_out, paid_out

    yes_days, no_days, stale_days = sample(day_ends, True)
    yes_checkpoints, no_checkpoints, _ = sample(checkpoints, False)
    # What a sale would fetch at each checkpoint: a bid from a candle that
    # ended at most one candle period before it
    period = CANDLESTICK_PERIOD_INTERVAL_MINUTES * 60
    yes_bids, no_bids, paid = bids(checkpoints, lambda age: age <= period)
    # ... and at one check a day, over the day-end samples' days, for the
    # days the sell rule reads before a sale: each at the moment of the next
    # checkpoint on or after that day, less whole days (so 24 hours apart,
    # a checkpoint's own date at the checkpoint), reading that day's last
    # quote — a candle that ended in the 24 hours before the check
    run_moments: dict[date, int] = {}
    day_checks: list[int] = []
    for offset in range((last_day - first_day).days + 1):
        day = first_day + timedelta(days=offset)
        ahead = (SCHEDULED_RUN.weekday - day.weekday()) % 7
        run_day = day + timedelta(days=ahead)
        if run_day not in run_moments:
            run_moments[run_day] = int(_checkpoint_datetime(run_day).timestamp())
        day_checks.append(run_moments[run_day] - ahead * _DAY_SECONDS)
    yes_daily, no_daily, paid_daily = bids(day_checks, lambda age: age < _DAY_SECONDS)
    # The 24-hour volume at each checkpoint and at each day's check, read the
    # way a depth snapshot reads it (depth_model.volume_24h needs the candles
    # in time order)
    ordered = sorted(candles, key=lambda c: c["ts"])

    def volumes_at(moments: list[int]) -> list[float]:
        """The contracts traded in the 24 hours up to each moment (NaN: unknown)."""
        return [float("nan") if (v := volume_24h(ordered, moment)) is None else v
                for moment in moments]

    volumes, volumes_daily = volumes_at(checkpoints), volumes_at(day_checks)
    # When the market last moved, as of the candle each checkpoint reads (the
    # latest at or before it, the lookup the bids above use); -1 for none
    moved = [_moved_ts(candle) for candle in _candles_at_or_before(candles, checkpoints)]
    # The contracts traded in the window after each checkpoint (the volume
    # cap's base); NaN when a candle there carries no readable volume
    ahead = _volume_ahead(ordered, checkpoints, BACKTEST_VOLUME_SHARE_WINDOW_SECONDS)
    quotes = LegQuotes(ticker, first_day, yes_days, no_days, first_checkpoint,
                       yes_checkpoints, no_checkpoints, paid_yes, paid_no,
                       yes_bids, no_bids, paid, yes_daily, no_daily, paid_daily,
                       volumes, volumes_daily, depth_model,
                       np.array(moved, dtype=np.int64), stale_max_age,
                       np.array(ahead, dtype=float), volume_share)
    return quotes, stale_days


def _attach_leg_quotes(records: Iterable[dict], candles_by_ticker: dict,
                       start_date: date, depth_model: DepthModel | None = None, *,
                       stale_max_age: float | None = None,
                       volume_share: float | None = None,
                       report_tickers: Collection[str] | None = None) -> None:
    """
    Give each entry record the prices that value its trades at market: the one writer of "leg_quotes".

    For each record whose two markets both have candles it sets
    rec["leg_quotes"] = {ticker_a: LegQuotes, ticker_b: LegQuotes} on the
    record itself (never on its entry dict, whose keys are the Monday's).
    One LegQuotes is built per ticker per call and shared by every record,
    band and tier setting that holds the market, and no candle list is kept
    alive by it. A record whose markets lack candles (every hand-built
    record) is left without the key, so its trades are valued at cost and
    filled at the top of the book. The quotes also carry the depth model,
    from which Pass 2 builds each trade's synthetic book.
    _simulate_at_discount's Pass 1b is the key's one reader. Called by
    _prepare_entries after its entry pass and by _sweep_from_candidates just
    before it releases the candles.

    Args:
        records (Iterable[dict]): Entry records (_entries_for_band output); a
            record may appear more than once.
        candles_by_ticker (dict): Ticker -> hourly candles, from _fetch_candles_parallel.
        start_date (date): The backtest's first trading date.
        depth_model (DepthModel | None): The depth model; None means every
            trade fills at the top of the book.
        stale_max_age (float | None): Keyword-only. The run's stale-quote
            limit in seconds (_resolve_stale_quote_max_age), carried on every
            quote built; None (the default) checks nothing.
        volume_share (float | None): Keyword-only. The run's volume cap
            (_resolve_max_volume_share), carried on every quote built; None
            (the default) caps nothing. With it on, one INFO line (silent at
            zero) counts the markets with no readable volume ahead at some
            checkpoint, which are not capped there.
        report_tickers (Collection[str] | None): Keyword-only. The markets
            the two report lines count (the INFO line above and a DEBUG line
            counting the legs valued on a quote more than _STALE_QUOTE_DAYS
            days old); every record still gets its quotes. None (the
            default) counts every market handed in. _sweep_from_candidates
            names its run's own records' markets, so the lines read as a run
            without the other "Skip if closing within" choices, or
            per-category k's own scan, would write them.
    """
    by_ticker: dict[str, LegQuotes | None] = {}
    by_pair: dict[tuple[str, str], dict] = {}
    stale_legs = 0
    for rec in records:
        entry = rec["entry"]
        tickers = (entry["mA"]["ticker"], entry["mB"]["ticker"])
        pair = by_pair.get(tickers)
        if pair is None:
            for m in (entry["mA"], entry["mB"]):
                ticker = m["ticker"]
                if ticker not in by_ticker:
                    quotes, stale_days = _leg_quotes(m, candles_by_ticker.get(ticker) or [],
                                                     start_date, depth_model,
                                                     stale_max_age=stale_max_age,
                                                     volume_share=volume_share)
                    by_ticker[ticker] = quotes
                    if stale_days and (report_tickers is None or ticker in report_tickers):
                        stale_legs += 1
            if by_ticker[tickers[0]] is None or by_ticker[tickers[1]] is None:
                continue
            pair = by_pair[tickers] = {tickers[0]: by_ticker[tickers[0]],
                                       tickers[1]: by_ticker[tickers[1]]}
        rec["leg_quotes"] = pair
    if volume_share is not None:
        # Markets the volume cap cannot read at some checkpoint, so it leaves
        # them uncapped there (silent at zero), of those the lines report on
        unread = sum(1 for ticker, quotes in by_ticker.items()
                     if (report_tickers is None or ticker in report_tickers)
                     and quotes is not None and np.isnan(quotes.volume_ahead_checkpoints).any())
        if unread:
            logging.info("Markets with no readable volume ahead, not capped: %d", unread)
    if stale_legs:
        # Reporting only: no quote is refused for its age
        logging.debug("Legs valued on a quote more than %d days old on some day before they "
                      "pay out: %d", _STALE_QUOTE_DAYS, stale_legs)


@dataclass
class _CloseRuleTally:
    """
    What "Skip if closing within" removed in one entry pass, counted for the run log.

    _find_entry adds to it, only when handed one and only with the rule on;
    _entries_for_band hands one to every call of the pass it is counting,
    and _log_close_rule_tally writes the one line. Reporting only: nothing
    decides a trade on it.

    Attributes:
        mondays (int): Qualifying Mondays the rule removed: each passed every
            other entry check and fell less than the minimum of days (24-hour
            spans) before a leg's close, or a leg's close could not be read.
        mondays_on_wording (int): Of those, the Mondays on which every leg
            that failed the rule was judged on a date read from its wording
            (it carried no scheduled close), so the removal rests on that
            date (_wording_close) rather than on a close a live run read.
        pairs (int): Pairs that lost every qualifying Monday to the rule, so
            that, without it, they would have entered this pass.
        pairs_unreadable (int): Of those, the pairs a leg of which had
            neither a scheduled close nor a readable date in its wording.
    """
    mondays: int = 0
    mondays_on_wording: int = 0
    pairs: int = 0
    pairs_unreadable: int = 0


def _log_close_rule_tally(tally: _CloseRuleTally, min_days: int,
                          band: tuple[float, float] | None) -> None:
    """
    Log what "Skip if closing within" removed in the run's own entry pass, as one line.

    Called once per run: by _prepare_entries after its pass, and by
    _sweep_from_candidates after the tier-on bands' passes, with the tally of
    the primary band's pass (or, when that pass only rescans the pairs the
    no-band pre-pass let through, of the pre-pass, the one that scanned every
    pair; the line names the band). Only with the rule on.

    Args:
        tally (_CloseRuleTally): The counts _find_entry added up.
        min_days (int): The run's minimum of days.
        band (tuple[float, float] | None): The band of the counted pass; None
            names the default band.

    Returns:
        None
    """
    logging.info(
        "Skip if closing within %d days (backtest), at band %s with the tier floors on: "
        "removed %d qualifying Monday(s), %d of them on a close read from a market's "
        "wording (no scheduled close known); %d pair(s) lost every qualifying Monday to "
        "it, %d of them because a market had neither a scheduled close nor a date in its "
        "wording",
        min_days,
        # None means the default band; label it the way the completion lines do
        _band_label(time_series_spread_band(band)),
        tally.mondays, tally.mondays_on_wording, tally.pairs, tally.pairs_unreadable)


def _find_entry(
    candles_a: list[dict],
    candles_b: list[dict],
    mA: dict,
    mB: dict,
    pair_type: str,
    start_date: date,
    max_horizon_days: int | None = None,
    same_event_ladders: bool | None = None,
    spread_band: tuple[float, float] | None = None,
    *,
    tier_floors: bool = True,
    min_days_to_close: int | None = None,
    _skips: _CloseRuleTally | None = None,
    _closes: dict | None = None,
) -> dict | None:
    """
    Find every Monday on which a potential pair was tradeable at the required threshold.

    Scans weekly Monday snapshots up to and including the day before the
    earlier of the two market close dates. The scan's start is the LATER of
    the backtest start date and one calendar year before that end point — the
    one-year figure bounds how far back the window can reach, it does not
    describe where the window ends. At each Monday, reads the candlestick
    prices, applies the price gap, price-sum, and fee filters from the live
    trading logic, then, with min_days_to_close, skips a Monday less than
    that many days before either leg's buy-rule close ("Skip if closing
    within"), and returns the first qualifying Monday's entry data with
    every later qualifying Monday listed under "later". It uses only price
    and date rules — no probability model — so it knows nothing about k or
    the size cap, and one pass per spread band (and tier setting) serves
    every k and cap; _simulate_at_discount decides, per k, which of them the
    pair may be traded on.
    Each leg's candles are read in one pass (_candles_at_or_before) up to
    just past the window's last Monday, so a malformed candle in that
    stretch can raise (KeyError, TypeError).

    It takes time-series pairs only, and its direction rules mirror the live
    time-series finder exactly:
      - time_series: market A is fixed as the EARLIER-closing contract —
        decided on the close DATETIMES, like scanner.find_time_series_pairs
        sorts its group members, so two contracts closing on the same UTC date
        at different times of day are ordered rather than tied. That parity is
        on the datetime-vs-date fix only, not on what close_time MEANS: live
        reads the SCHEDULED close of a still-open market, this function reads
        the REALIZED close Kalshi recorded for a settled one, which for an
        event that resolved early can sit before the original schedule — a
        later-deadline leg that resolved early is ordered first on the
        realized gap, a recorded pre-existing residual, not something this
        function's datetime ordering fixes (CLAUDE.md TS-06). With the
        scheduled close on (config.BACKTEST_SCHEDULED_CLOSE), the order, the
        gap and the max_horizon_days check read the close a live run would
        have read (_maturity_close: the scheduled close where the market's
        series has a learned rule), while the scan window (scan_end) keeps the
        realized close, since candles exist only until then. A SAME-EVENT
        DEADLINE LADDER is the one exception and is the point of DR-73: with
        same_event_ladders resolved True, two markets sharing a non-empty
        event_ticker are ordered and gapped on their STATED deadlines
        (scanner.stated_deadline / same_event_ladder) instead, because a
        settled event closes every rung at one instant — the realized-close
        residual above is not a residual there but the normal case. Such a
        pair returns None when either deadline cannot be read, or when both
        rungs name one day. An entry
        additionally requires pB − pA >= the deadline-gap-tiered threshold from
        min_price_diff_for_gap (15% for gaps <= 15 days, 30% for 16-30 days) —
        the LATER contract priced higher by at least the tier is the anomaly
        the strategy disputes (the market implies an outsized probability that
        the event first happens between the two deadlines). A pricier earlier
        contract is never a candidate. The legs are YES on A at pA and NO on B
        at nB, so the price-sum ceiling (pA + nB <= 1 − threshold) and the fee
        check are applied to those two leg prices — never to (nA, pB), which
        are not traded for this pair type (the Kelly gate in
        _simulate_at_discount reads all four quotes for the mid spread its
        forecast prices at). The deadline gap driving
        the tier (and the 30-day cutoff) is the ABSOLUTE timedelta.days on the
        two close_time datetimes, exactly as scanner.deadline_gap_days computes
        it (order-independent) — not calendar-date subtraction, which counts a
        day boundary the live path does not. For a same-event ladder it is the
        STATED deadline gap instead, exactly as scanner.same_event_ladder
        computes it and as scanner.pair_gap_days hands it to the live
        downstream sites; close_time is not consulted for the tier there at
        all.
    The two legs' top-of-the-book quotes come from _leg_prices_for, and both
    of them must be live [0.01, 0.99] quotes.

    The BACKTEST-only spread band (spread_band, resolved through
    config.time_series_spread_band) narrows the time-series rule and nothing
    else. Its floor is layered on the deadline-gap tier —
    threshold = min_price_diff_for_gap(gap_days, spread_min=floor), i.e.
    max(tier, floor) — and that raised threshold drives BOTH the gap test and
    the leg-price-sum ceiling (price_a + price_b <= 1 − threshold), so the sum
    ceiling stays tied to the floor exactly as it is tied to the tier live.
    Its ceiling refuses a Monday whose pB − pA exceeds it
    (config.time_series_spread_too_wide, the one place the ceiling's
    PRICE_EPSILON lives, on the keep side like the floor's) — that Monday
    only: the scan moves on, because a LATER Monday whose spread has come
    back inside the band can still be the entry. The default band,
    config.BACKTEST_DEFAULT_SPREAD_BAND = (0.0, 1.0), is no band at all — a
    floor of 0 is inert under every tier and no spread exceeds 1 — so the
    default reproduces the tier rule alone, and the live band and tier
    setting reproduce config.time_series_spread_refusal
    (TestLiveBacktestSpreadParity).

    tier_floors (BACKTEST-only, like the band) switches the deadline-gap tier
    itself off: the threshold is then the band floor alone, which drives the
    gap test and the leg-price-sum ceiling exactly as max(tier, floor) does,
    so the sum ceiling stays tied to the floor. Nothing else reads it — the
    30-day gap cap, the ceiling, the live-quote and fee checks and the ladder
    rule are the same either way. At a floor of 0
    what is left of the gap test is that pB must EXCEED pA: a time-series
    Monday whose spread is not strictly positive (pB − pA <= PRICE_EPSILON)
    is refused whatever the tiers, because a pair with no in-between mass
    has nothing to dispute, as the live spread rule refuses it
    (config.time_series_spread_refusal). That refusal is inert with the
    tiers on, where every tier already demands more; at a floor of 0 with
    them off it is the one gap condition left, beside a sum ceiling of 1 the
    fee check implies.

    Scanning stops at the earlier close date (not the later one) because after
    the first market closes, the pair is no longer open for entry.

    "Skip if closing within" (min_days_to_close) is the last test of each
    Monday, so it removes only Mondays that passed every other one: a Monday
    whose checkpoint falls less than min_days_to_close days (24-hour spans)
    before either leg's close is skipped, through config.closes_far_enough,
    the test live runs ask. `continue`, never `return None`: an earlier
    qualifying Monday still enters, and the "later" list keeps the Mondays
    the rule lets through. Each leg is judged on _buy_rule_close (the
    scheduled close where one is carried, else the start of the last day its
    wording includes; never the recorded close_time), read once per call, or
    once per entry pass through the pass's _closes; a
    leg with neither fails every Monday. Both must pass, so the earlier close
    decides, in whichever order the swap put the legs. The scan window
    (scan_end) stays on the realized closes: candles exist only until then.

    Args:
        candles_a (list[dict]): Market A's hourly price history, oldest first:
            one dict per hour of data with "ts" (the hour's end, Unix seconds)
            and the YES ask and NO ask at its close ("yes_ask_close",
            "no_ask_close"; the NO ask estimated as 1 − the YES bid).
            _entries_for_band passes the candles _fetch_candles_parallel
            fetched for mA's ticker.
        candles_b (list[dict]): The same for market B.
        mA (dict): Market A metadata dict (with "close_time", "result", etc.).
        mB (dict): Market B metadata dict (with "close_time", "result", etc.).
        pair_type (str): The pair's type, which must be "time_series": the
            backtest simulates no other, and _entries_for_band hands this
            function time-series pairs only.
        start_date (date): Backtest start date; no entry is recorded before this date.
        max_horizon_days (int | None): Optional cap on how far a checkpoint's Monday
            may be from the later-closing leg's close date. A Monday where
            (later close date − Monday) exceeds this is skipped (not rejected
            outright — a later Monday closer to the close dates may still
            qualify). None means no cap (default), matching live-path semantics.
        same_event_ladders (bool | None): Whether two markets of ONE event may
            be replayed as a time-series ladder, ordered and gapped on their
            stated deadlines. None (the default) resolves THIS MODULE's
            TIME_SERIES_SAME_EVENT_LADDERS (the by-value binding of
            config.TIME_SERIES_SAME_EVENT_LADDERS taken at import) at CALL
            time, so a run-level override and a monkeypatch of that name both
            take effect; patching the config attribute itself is a silent
            no-op here. Deliberately NOT triggered
            by event_ticker equality alone: _extract_pairs only proposes a
            same-event pair while the switch is on, but any other caller —
            a test, a harness, a future entry point — must not get ladder
            semantics from a pair it built itself while the switch is off.
        spread_band (tuple[float, float] | None): BACKTEST-only (floor,
            ceiling) band on the time-series spread pB − pA, dollars. None
            (the default) resolves config.BACKTEST_DEFAULT_SPREAD_BAND at call
            time — (0.0, 1.0), no band. Resolved and validated once per call,
            before anything else, so an invalid band is refused whatever the
            pair's data.
        tier_floors (bool): Keyword-only, BACKTEST-only. False enters
            time-series pairs at the band floor alone, the deadline-gap tier
            not applied (the band sweep's tier-floors-off family) — still
            only at a strictly positive spread; True (the default) layers
            the floor on the tier.
        min_days_to_close (int | None): Keyword-only. "Skip if closing
            within": the fewest days (24-hour spans) from a Monday's
            checkpoint to each leg's _buy_rule_close for that Monday to
            qualify. None (the default) is off; _entries_for_band hands the
            run's resolved value (_Candidates.buy_min_days_to_close).
        _skips (_CloseRuleTally | None): PRIVATE, keyword-only. A tally the
            call adds what the rule removed to, for the run log; None (the
            default) counts nothing. Never changes the result.
        _closes (dict | None): PRIVATE, keyword-only. One entry pass's
            ticker -> _buy_rule_close of that market, which this call reads
            each leg's close from and fills in for a leg it lacks, only with
            the rule on; _entries_for_band hands every call of its pass the
            same dict, so each market's close is worked out once per pass.
            None (the default) works out both legs' closes in this call.
            Never changes the result.

    The fee check charges each leg at its own market's fee multiplier
    (_charged_fee_multiplier: what _prepare_candidates wrote on the market
    dict, so the full fee unless confirmed), never anything from the band.

    Returns:
        Optional[dict]: A dict with keys "entry_date" (date), "pA" (float), "pB"
            (float), "nA" (float), "nB" (float), "mA" (dict), "mB" (dict),
            "gap_days" (int) for the first qualifying Monday, and
            "later" (tuple[dict, ...]). pA, pB, nA and nB are all four
            quotes of the ordered A and B (YES ask and NO ask of each),
            of which _leg_prices_for picks the two legs' quotes.
            "gap_days" is the loop-invariant deadline gap the price tier and
            the MAX_DEADLINE_GAP_DAYS cutoff were applied on, carried out for
            reporting so a report cannot bucket a pair under a gap it was not
            filtered by.
            "later" holds one dict per later qualifying Monday, earliest
            first, with every key above but "later": that Monday's date,
            prices and mA/mB (the same market dicts on every Monday, not
            copies) and the same gap_days. () when the pair qualified on one
            Monday only. Read them through _entry_mondays().
            Returns None if no qualifying Monday was found in the scan window
            (min_days_to_close may have removed every one), or if either
            leg's close_time is missing or unparseable (no scan window can be
            derived, so the pair is simply not enterable).

    Raises:
        ValueError: When pair_type is not "time_series" — a caller bug, since
            _entries_for_band hands this function time-series pairs only.
            Also from config.time_series_spread_band, when spread_band
            does not unpack to exactly two values or does not satisfy
            0 <= floor < ceiling <= 1 — a caller bug, not a data condition.
        TypeError: From config.time_series_spread_band, when spread_band is
            not iterable or an element cannot be compared with a float.
    """
    # Resolve the backtest spread band once, BEFORE any data-dependent early
    # return, so a caller bug surfaces on the first call rather than only on a
    # pair that happens to have a readable close_time. config owns the default
    # and the validation (time_series_spread_band); this module only applies
    # it. band_lo feeds the threshold below and band_hi the per-Monday ceiling.
    band_lo, band_hi = time_series_spread_band(spread_band)
    # The backtest simulates time-series pairs only, and _entries_for_band
    # hands this function no other type: any other is a caller bug, refused
    # here as a bad band is, before any data-dependent return
    if pair_type != "time_series":
        raise ValueError(
            f"_find_entry takes time-series pairs only, got pair_type {pair_type!r}")

    # Both markets must have a PARSEABLE close_time; without one we can't
    # determine the scan window. A malformed timestamp is treated exactly like
    # a missing one (the file-wide "can't parse it = unknown, not an error"
    # convention) rather than raising out of the caller's candidate loop.
    close_a = _parse_iso_date(mA.get("close_time"))
    close_b = _parse_iso_date(mB.get("close_time"))
    if close_a is None or close_b is None:
        return None
    # The close a live run would have read (_maturity_close: the scheduled
    # close when _prepare_candidates found one, else the realized close, so
    # these equal close_a/close_b whenever no scheduled close is carried).
    # They order and gap a cross-event pair and bound the horizon below; the
    # scan's window stays on the realized dates above.
    maturity_a = _maturity_close(mA, as_date=True)
    maturity_b = _maturity_close(mB, as_date=True)

    # Scan up to (but not including) the day the earlier market closes —
    # after that, the pair is no longer fully open for entry.
    #
    # close_time, NOT the stated deadline, even for a DR-73 ladder, and that
    # is deliberate rather than an oversight: this bounds the window in which
    # both rungs are still OPEN and have candles, which is an exchange fact
    # about the listing. The stated deadline bounds the ORDER and the TIER,
    # which is a fact about the question. min() is order-independent, so it is
    # unaffected by any swap below.
    scan_end   = min(close_a, close_b) - timedelta(days=1)
    # Look back at most 1 year from scan_end to keep the scan window manageable
    scan_start = max(start_date, scan_end - timedelta(days=365))

    # A single-day window (scan_start == scan_end) is still a valid scan window
    if scan_start > scan_end:
        return None

    # Market A is the EARLIER-closing contract, as in the live scanner; the
    # legs are never swapped by price. Cross-event pairs are ordered on the
    # close datetimes a live run would have read (_maturity_close), so two
    # markets closing on one day at different times still order correctly.
    # A same-event ladder is ordered and gapped on its rungs' stated
    # deadlines instead, and only while the ladder switch is on. The ladder
    # is classified here per pair, which is cheap (under 1,000 pairs).
    ladders_on = (TIME_SERIES_SAME_EVENT_LADDERS if same_event_ladders is None
                  else same_event_ladders)
    event_a = mA.get("event_ticker") or ""
    if ladders_on and event_a and event_a == (mB.get("event_ticker") or ""):
        ladder = same_event_ladder(
            _stated_deadline_dict(mA, _deadline_profile_dict(mA)),
            _stated_deadline_dict(mB, _deadline_profile_dict(mB)),
        )
        # Fails CLOSED, like every other step of the ladder rule: a rung
        # whose deadline cannot be read (None) gives no order and no gap,
        # and two rungs naming ONE day (SAME_DAY) are one deadline spelled
        # two ways rather than a ladder. Branch on `is`, never truthiness
        # — SAME_DAY is a non-empty string, so `if ladder:` is true for it
        # and unpacking it raises.
        if ladder is None or ladder is SAME_DAY:
            return None
        b_before_a, gap_days = ladder
    else:
        # The close a live run would have read (the scheduled close where
        # one is carried, else the realized one: _maturity_close)
        dt_a = _maturity_close(mA)
        dt_b = _maturity_close(mB)
        try:
            b_before_a = dt_b < dt_a
        except TypeError:
            b_before_a = maturity_b < maturity_a
        # Deadline gap is loop-invariant: a wider gap carries more genuine
        # in-between probability mass, so 16-30 day gaps demand the larger
        # tier and gaps beyond MAX_DEADLINE_GAP_DAYS are never disputed.
        # Measure it on the close_time DATETIMES parsed above, not on the
        # dates: timedelta.days floors, while calendar-date subtraction
        # counts day boundaries, so the two disagree by up to a day
        # whenever the closes straddle midnight (2026-02-01T23:00Z vs
        # 2026-02-17T01:00Z is gap 15 live but 16 by date). That one day
        # flips both the tier boundary and the 30-day cutoff, so a
        # backtest that is supposed to replay the live strategy must use
        # the live arithmetic. The gap is order-independent (abs), which
        # is why it is computed before the swap below rather than after —
        # the swap cannot change it, and dt_a/dt_b are read nowhere else.
        try:
            # Identical arithmetic to scanner.deadline_gap_days (used by
            # find_time_series_pairs / _pair_max_sum): absolute
            # timedelta.days on tz-aware datetimes, so the result is
            # order-independent
            gap_days = abs(dt_b - dt_a).days
        except TypeError:
            # A naive/aware mix (only reachable from a hand-edited cache)
            # can't be subtracted; fall back to the dates rather than
            # raising, per this file's "can't parse it = unknown, not an
            # error" convention
            gap_days = abs(maturity_b - maturity_a).days
    if b_before_a:
        mA, mB = mB, mA
        candles_a, candles_b = candles_b, candles_a
        close_a, close_b = close_b, close_a
        maturity_a, maturity_b = maturity_b, maturity_a
    if gap_days > MAX_DEADLINE_GAP_DAYS:
        return None
    # The least price gap (pB - pA) a Monday must show at this deadline
    # gap: config.min_price_diff_for_gap, the function the live spread rule
    # reads too (config.live_time_series_floor, at the saved live defaults'
    # band floor and tier setting), here at this pass's band floor
    # (band_lo) and tier setting. With the tier floors on it is the larger
    # of the deadline-gap tier (config's MIN_PRICE_DIFF_SHORT_GAP up to
    # SHORT_DEADLINE_GAP_DAYS apart, MIN_PRICE_DIFF_LONG_GAP beyond) and the
    # band's floor; with them off (backtest-only), the band's floor alone.
    # So the gap required depends on the band and tier setting a run uses,
    # not on the tiers alone. This one threshold drives BOTH the gap test
    # and the leg-price-sum ceiling below (1 - threshold), as the live
    # floor sets the live sum ceiling.
    threshold = min_price_diff_for_gap(gap_days, spread_min=band_lo,
                                       tier_floors=tier_floors)

    # Each market's fee multiplier, read once from its own dict (after the
    # swap above, so mA is the earlier contract)
    fee_mult_of_a = _charged_fee_multiplier(mA)
    fee_mult_of_b = _charged_fee_multiplier(mB)
    # "Skip if closing within": the close each leg is judged on, read only
    # with the rule on (_buy_rule_close: the scheduled close where carried,
    # else the start of the last day its wording names, never the recorded
    # close). Both must pass, so the earlier one decides, whatever order the
    # swap above chose. Reading a market's wording takes about 30
    # microseconds, so an entry pass hands in its own _closes and each
    # market is read once per pass, however many pairs it is in; a direct
    # caller hands none and each leg is read once per call
    if min_days_to_close is not None and _closes is not None:
        for m in (mA, mB):
            if m["ticker"] not in _closes:
                _closes[m["ticker"]] = _buy_rule_close(m)
    buy_closes = (() if min_days_to_close is None
                  else (_closes[mA["ticker"]], _closes[mB["ticker"]]) if _closes is not None
                  else (_buy_rule_close(mA), _buy_rule_close(mB)))
    # For the run log only: which legs' closes were read from their wording
    # (no scheduled close carried), and what the rule removed in this call
    from_wording = (tuple(close is not None and _maturity_close(m, scheduled_only=True) is None
                          for m, close in zip((mA, mB), buy_closes, strict=True))
                    if _skips is not None and buy_closes else ())
    removed = removed_on_wording = 0
    # Every qualifying Monday, earliest first (see Returns)
    mondays: list[dict] = []
    # The Mondays to test (SCHEDULED_RUN's weekday), each at its checkpoint
    checkpoints = _monday_timestamps(scan_start, scan_end)
    # candles_a is market A's hourly price history and candles_b market B's
    # (see Args). If the swap above put the two markets the other way round
    # so that A is the earlier contract, it swapped these lists too. For each
    # Monday, candles_at_a and candles_at_b hold that market's latest candle
    # at or before that Monday's checkpoint (its prices at that moment), or
    # None if it had no candle yet.
    candles_at_a = _candles_at_or_before(candles_a, checkpoints)
    candles_at_b = _candles_at_or_before(candles_b, checkpoints)
    for ts, ca, cb in zip(checkpoints, candles_at_a, candles_at_b, strict=True):
        # This Monday's checkpoint, the moment the backtest looks
        moment = datetime.fromtimestamp(ts, tz=UTC)
        entry_date = moment.date()

        # Optional horizon cap: skip a Monday when the later of the two closes
        # (as a live run would see them) is more than max_horizon_days away.
        # The later of the two, since a ladder is ordered by stated deadline.
        if max_horizon_days is not None and (max(maturity_a, maturity_b) - entry_date).days > max_horizon_days:
            continue

        # A leg with no candle at or before this Monday has no quote to test
        if ca is None or cb is None:
            continue

        try:
            p_a_raw = float(ca["yes_ask_close"])
            p_b_raw = float(cb["yes_ask_close"])
            n_a_raw = float(ca["no_ask_close"])
            n_b_raw = float(cb["no_ask_close"])
        except (ValueError, TypeError):
            continue

        # Skip settled or illiquid candles (prices at the extreme ends of the
        # range). Both YES asks are checked: pB is not a leg price, but it
        # still drives the gap and the profit model's mid spread, so a dead
        # quote there is just as disqualifying.
        if not (0.01 <= p_a_raw <= 0.99 and 0.01 <= p_b_raw <= 0.99):
            continue

        # A stays the earlier-closing market — no price canonicalization.
        # The anomaly is the LATER contract priced higher: gap = pB - pA.
        pA, pB, nA, nB = p_a_raw, p_b_raw, n_a_raw, n_b_raw
        gap = pB - pA
        # A spread that is not above zero has nothing to bet against (the
        # live rule refuses it too); the small tolerance refuses a zero
        # spread that float noise puts a hair above zero
        if gap <= PRICE_EPSILON:
            continue

        # Enforce the minimum price gap (directional — the gap above is
        # signed, never an absolute value).
        # PRICE_EPSILON mirrors scanner.find_time_series_pairs: candle
        # prices are floats too, so a gap sitting
        # exactly on the tier can evaluate a hair under it and be rejected for
        # representation noise. The AST parity pins do NOT check this constant,
        # so a missed mirror here is silent divergence (TS-09).
        if gap < threshold - PRICE_EPSILON:
            continue

        # The band's CEILING. `continue`, never `return None`: a LATER Monday
        # whose spread has come back inside the band can still be the entry,
        # exactly as a Monday under the floor does not end the scan.
        # config.time_series_spread_too_wide is the one place the ceiling's
        # PRICE_EPSILON lives (on the keep side, so 0.90 - 0.30 ==
        # 0.6000000000000001 is kept at a 0.60 ceiling) — no tolerance is
        # added here. The default ceiling of 1.0 can never fire,
        # since both YES asks are banded into [0.01, 0.99] above.
        if time_series_spread_too_wide(gap, spread_max=band_hi):
            continue

        # The two legs' top-of-the-book quotes — (pA, nB): YES on A, NO on
        # B — via the module's single leg mapping
        price_a, price_b = _leg_prices_for(pair_type, pA, nA, pB, nB)

        # Both traded leg prices must be live (0.01–0.99) quotes — mirrors the
        # live pipeline's (0, 1) price validation in compute_trade. This adds
        # the NO-leg check (nB) to the YES asks banded above. Note the candle
        # no_ask_close is already clamped into [0.01, 0.99] by
        # historical.fetch_candlesticks, so on candle data this cannot fire
        # for the NO leg — it is parity, not a filter.
        if not (0.01 <= price_a <= 0.99 and 0.01 <= price_b <= 0.99):
            continue

        # Live orderbook-depth parity: enrich_with_orderbook_prices only keeps
        # contracts whose combined LEG price leaves the required gap
        # (price_a + price_b <= 1 - threshold) — apply the same cut to candle
        # entries. `threshold` already carries the band's floor, so under a
        # raised floor this is 1 - max(tier, floor) (and 1 - floor with the
        # tier floors off).
        if price_a + price_b > 1.0 - threshold + PRICE_EPSILON:
            continue

        # Check that the gross spread on the leg prices exceeds the continuous
        # fee estimate, each leg at its own market's fee multiplier
        if (1.0 - price_a - price_b) <= fee_per_pair_approx(
                price_a, price_b, multiplier_a=fee_mult_of_a, multiplier_b=fee_mult_of_b):
            continue

        # "Skip if closing within", the last test, so it removes only Mondays
        # that passed every other one: skip this Monday when a leg closes
        # less than min_days_to_close 24-hour spans after its checkpoint, or
        # its close cannot be read. The one test live runs ask too
        # (config.closes_far_enough); always passes with the rule off.
        # `continue`, never `return None`, which would drop the earlier
        # qualifying Mondays already kept
        if not closes_far_enough(buy_closes, moment, min_days_to_close):
            if _skips is not None:
                removed += 1
                # On a wording date when every leg that failed was judged on
                # its wording (each leg asked the same test on its own)
                failed = [i for i, close in enumerate(buy_closes)
                          if not closes_far_enough((close,), moment, min_days_to_close)]
                if all(from_wording[i] for i in failed):
                    removed_on_wording += 1
            continue

        mondays.append({
            "entry_date": entry_date,
            "pA": pA, "pB": pB, "nA": nA, "nB": nB,
            # The pair's legs: the same market dicts on every Monday
            "mA": mA, "mB": mB,
            # The gap the tier above was selected from, carried out so the
            # calibration report buckets each pair under exactly the gap it
            # was filtered by. Reporting only — every decision this value
            # drives was already made above.
            "gap_days": gap_days,
        })

    if _skips is not None and removed:
        # What the rule removed, for the run log (reporting only)
        _skips.mondays += removed
        _skips.mondays_on_wording += removed_on_wording
        if not mondays:
            # The rule alone kept this pair out of the pass
            _skips.pairs += 1
            if None in buy_closes:
                _skips.pairs_unreadable += 1
    if not mondays:
        return None
    # The first qualifying Monday is the entry itself (the calibration and the
    # split date read only this one); the rest go under "later"
    entry = mondays[0]
    entry["later"] = tuple(mondays[1:])
    return entry


def _entry_mondays(entry: dict) -> tuple[dict, ...]:
    """
    Every qualifying Monday of one _find_entry() result, earliest first.

    The entry itself is the first Monday and its "later" list holds the rest
    (DR-75). An entry with no "later" key (tests build some by hand) counts
    as one Monday. _simulate_at_discount's Kelly gate, _ex_top_event,
    CapSweep.entry_events and _log_qualifying_mondays read the Mondays
    through this function; an AST test in tests/test_strategy.py checks that
    only _find_entry, this function and _split_halves use the "later" key.

    Args:
        entry (dict): A _find_entry() result — a record's "entry".

    Returns:
        tuple[dict, ...]: (entry, *entry["later"]); never empty. Each item
            carries "entry_date", "pA", "pB", "nA", "nB", "mA", "mB" and
            "gap_days" for its own Monday.
    """
    return (entry, *entry.get("later", ()))


def _log_qualifying_mondays(entries: list[dict], band: tuple[float, float] | None,
                            *, tier_floors: bool = True) -> None:
    """
    Log how many qualifying Mondays one entry pass recorded (DR-75).

    Called by _prepare_entries after its entry pass, and by
    _sweep_from_candidates once per band (tier floors on and off), right
    after that band's prepared-entries line. It logs even at zero, so the log
    always shows whether any pair qualified on more than one Monday (DR-66).
    The line starts differently from the log lines tests count ("Prepared ",
    "Spread band ", "Tier floors off", "Split-half check").

    Args:
        entries (list[dict]): One _entries_for_band() output — records
            carrying an "entry".
        band (tuple[float, float] | None): The band the pass ran at; None
            names the default band.
        tier_floors (bool): Keyword-only; False appends " with the tier
            floors off" after the band, as the completion lines do.

    Returns:
        None
    """
    counts = [len(_entry_mondays(rec["entry"])) for rec in entries]
    logging.info("Qualifying Mondays at band %s%s: %d over %d entries (%d qualify on more "
                 "than one)",
                 # None means the default band; label it the way the
                 # completion lines do
                 _band_label(time_series_spread_band(band)),
                 " with the tier floors off" if tier_floors is False else "",
                 sum(counts), len(counts), sum(1 for n in counts if n > 1))


# ─── Candlestick fetching ─────────────────────────────────────────────────────

def _candle_window_open(market: dict, window_open_ts: int, close_ts: int) -> int:
    """
    Pick where one market's candlestick request starts.

    The later of the backtest window's start and the market's own open_time,
    the latter floored onto the candle grid (CANDLESTICK_PERIOD_INTERVAL_MINUTES,
    so the top of the hour at hourly candles). Opening every request at the
    window's start instead asked for months of candles a market that opened
    later never had, which cost a request per 5,000 empty candles — and before
    historical.fetch_candlesticks paged a long window, it cost the whole
    series (HTTP 400, read as "no candles").

    Result-neutral by construction and by measurement. A market has no candles
    before it opens: across the DR-73 calibration corpus's 573 cached series
    whose request opened before the market did, not one candle ends at or
    before the start of the hour its market opened in. And the open is FLOORED
    because the endpoint's reading of a start_ts that falls mid-period is
    undocumented: a request that starts on the boundary gets the candle
    covering the opening hour under either reading. (58 of 1,093 cached
    series requested from an unfloored off-the-hour open_time start later than
    that hour — possibly no quote in the first hour, possibly the endpoint;
    flooring removes the doubt at the cost of one candle period.) The rest of
    the backtester already treats open_time as when the market opened:
    _can_ever_enter drops a market whose open_time leaves no entry checkpoint.

    A missing or unparseable open_time — every cache record written before
    historical._market_to_dict carried the field reads back None — keeps the
    window's start, as does an open_time that does not precede the request's
    end (a data defect; the old request is the only safe one to send), so this
    only ever moves a request's start LATER, and only for a market that
    demonstrably opened after the window began.

    Args:
        market (dict): The market dict (historical._market_to_dict shape);
            only "open_time" is read.
        window_open_ts (int): Unix timestamp of the backtest window's start
            (start_date midnight UTC), where every request used to open.
        close_ts (int): Unix timestamp the market's request ends at.

    Returns:
        int: Unix timestamp the market's candlestick request should start at:
            window_open_ts, or a later candle-period boundary.
    """
    open_dt = _parse_iso_datetime(market.get("open_time"))
    if open_dt is None:
        return window_open_ts
    period_seconds = CANDLESTICK_PERIOD_INTERVAL_MINUTES * 60
    market_open_ts = int(open_dt.timestamp())
    market_open_ts -= market_open_ts % period_seconds
    if market_open_ts >= close_ts:
        return window_open_ts
    return max(window_open_ts, market_open_ts)


def _settled_after(settled: datetime | None, cutoff_ts: int | None) -> bool:
    """
    Whether a market settled at or after Kalshi's archive cutoff (its candles are on the live API).

    Args:
        settled (datetime | None): The market's settlement time; a naive one
            is read as UTC.
        cutoff_ts (int | None): The archive cutoff, Unix seconds; None when
            not known.

    Returns:
        bool: True only when both are known and the settlement is at or after
            the cutoff.
    """
    if settled is None or cutoff_ts is None:
        return False
    if settled.tzinfo is None:
        settled = settled.replace(tzinfo=UTC)
    try:
        return settled.timestamp() >= cutoff_ts
    except (OverflowError, ValueError, OSError):
        return False


def _hour_moved(candle: dict, prev_ask: float | None, prev_bid: float | None) -> bool:
    """
    Whether one hourly candle shows any trading or any change of quote.

    Used by _project_candles to tell a live quote from one carried forward
    unchanged, for the stale-quote check. The hour moved when contracts traded in it, or when its YES ask (open, high,
    low or close) or its YES bid (open, high, low or close) differs, by more than
    PRICE_EPSILON, from the previous hour's closing ask or bid. A price the
    candle does not carry (no open/high/low, no bid) is not compared.

    Args:
        candle (dict): A candle from historical.fetch_candlesticks.
        prev_ask (float | None): The previous hour's YES ask close.
        prev_bid (float | None): The previous hour's YES bid close; None when
            unknown.

    Returns:
        bool: True when the hour moved.
    """
    volume = candle.get("volume")
    if isinstance(volume, (int, float)) and volume > 0:
        return True
    for prev, close_key, ohl_key in ((prev_ask, "yes_ask_close", "yes_ask_ohl"),
                                     (prev_bid, "yes_bid_close", "yes_bid_ohl")):
        if prev is None:
            continue
        seen = [candle.get(close_key), *(candle.get(ohl_key) or ())]
        if any(isinstance(v, (int, float)) and abs(v - prev) > PRICE_EPSILON
               for v in seen):
            return True
    return False


def _project_candles(candles: list[dict], *, window_open: int | None = None,
                     market_open: int | None = None) -> list[dict]:
    """
    Keep, for each hourly candle, only what the backtest reads, plus two derived numbers.

    Each candle keeps "ts", "yes_ask_close", "no_ask_close", "volume" and
    "open_interest", and gains "moved_ts". What is dropped, to save memory, is
    each side's open, high and low, the YES bid close and the traded-price
    block: they are read here only to work out moved_ts. Every candle is kept.

    "moved_ts" is the end of the latest hour, at or before this one, in which
    the market traded or its quote changed (_hour_moved); -1 when there is none
    yet. It is worked out from the request's own window (window_open), so a
    wider cached file gives the same answer: hours before the window read -1,
    and the window's first hour counts as moved only when it traded, its price
    moved within the hour, or the market opened in it. With no window_open
    (a test) the first hour counts as moved.

    Args:
        candles (list[dict]): One ticker's candles from fetch_candlesticks.
        window_open (int | None): Keyword-only. The request's start, Unix
            seconds; None for no window.
        market_open (int | None): Keyword-only. The market's open_time, Unix
            seconds; None when unknown (then no candle counts as its opening
            hour).

    Returns:
        list[dict]: New dicts, ascending by "ts" (the input is sorted first,
            stably). Empty for no candles.
    """
    out: list[dict] = []
    prev_ask: float | None = None
    prev_bid: float | None = None
    moved_ts: Any = None if window_open is None else -1
    opening_end = (None if market_open is None
                   else market_open + CANDLESTICK_PERIOD_INTERVAL_MINUTES * 60)
    first_in_window = True
    for candle in sorted(candles, key=lambda c: c["ts"]):
        if window_open is None:
            if not out or _hour_moved(candle, prev_ask, prev_bid):
                moved_ts = candle["ts"]
        elif candle["ts"] <= window_open:
            # Before the request's window: only a wider cached file holds it
            moved_ts = -1
        elif first_in_window:
            first_in_window = False
            # Judged on itself: traded, or a range off its own closes (both
            # sides), or the market's opening hour
            opening = opening_end is not None and candle["ts"] <= opening_end
            if opening or _hour_moved(candle, candle.get("yes_ask_close"),
                                      candle.get("yes_bid_close")):
                moved_ts = candle["ts"]
        elif _hour_moved(candle, prev_ask, prev_bid):
            moved_ts = candle["ts"]
        out.append({
            "ts": candle["ts"],
            "yes_ask_close": candle.get("yes_ask_close"),
            "no_ask_close": candle.get("no_ask_close"),
            "volume": candle.get("volume"),
            "moved_ts": moved_ts,
            "open_interest": candle.get("open_interest"),
        })
        prev_ask = candle.get("yes_ask_close")
        prev_bid = candle.get("yes_bid_close")
    return out


def _fetch_projected_candles(hist_client: Any, ticker: str, open_ts: int, close_ts: int,
                             use_cache: bool, *, check_out: dict | None = None,
                             anomaly_out: dict | None = None,
                             market_open: int | None = None,
                             **endpoint: Any) -> list[dict]:
    """
    Fetch one ticker's candles and cut them to what the backtest keeps.

    The full hourly records are checked (check_out) and then cut by
    _project_candles: each side's open, high and low, the YES bid close and the
    traded-price block are dropped once moved_ts is worked out from them. This
    runs on a worker thread of _fetch_candles_parallel, so the full records are
    dropped as soon as each ticker is done.

    Args:
        hist_client (Any): Historical KalshiClient.
        ticker (str): The market's ticker.
        open_ts (int): Window start, Unix seconds.
        close_ts (int): Window end, Unix seconds.
        use_cache (bool): Whether the candle cache may be read.
        check_out (dict | None): When given, the full records are checked
            (market_details.check_candles: the order of each hour's open, high,
            low and close) before they are cut, and a ticker with failures is
            entered as check_out[ticker] = (failure count, up to
            INTEGRITY_MAX_EXAMPLES sentences). Each worker writes its own key.
            A data anomaly in Kalshi's own records (a candle whose close bid
            sits above its close ask, market_details.ANOMALY_NAMES) is not a
            failure and is never entered here.
        anomaly_out (dict | None): Keyword-only. With check_out, a ticker with
            data anomalies is entered here the same way (count, examples).
        market_open (int | None): Keyword-only. The market's open_time, Unix
            seconds (None: unknown), for _project_candles' moved times.
        **endpoint: The series and live_first keywords for fetch_candlesticks, when any.

    Returns:
        list[dict]: _project_candles of what fetch_candlesticks returned,
            its moved times worked out from this request's window (open_ts).
    """
    full = fetch_candlesticks(hist_client, ticker, open_ts, close_ts, use_cache, **endpoint)
    if check_out is not None:
        # A crossed close is Kalshi's own data, not a bad parse: kept apart
        failures, anomalies = market_details.split_candle_findings(
            market_details.check_candles(full, ticker=ticker))
        if failures:
            check_out[ticker] = (len(failures), failures[:INTEGRITY_MAX_EXAMPLES])
        if anomalies and anomaly_out is not None:
            anomaly_out[ticker] = (len(anomalies), anomalies[:INTEGRITY_MAX_EXAMPLES])
    return _project_candles(full, window_open=open_ts, market_open=market_open)


def _fetch_candles_parallel(
    hist_client: Any,
    needed_tickers: dict[str, dict],
    start_date: date,
    use_cache: bool,
    *,
    cutoff_ts: int | None = None,
    check_out: dict | None = None,
    anomaly_out: dict | None = None,
) -> dict[str, list[dict]]:
    """
    Fetch the hourly candlestick series for every needed ticker, in parallel.

    One fetch per ticker (one HTTP request, or more for a window longer than
    one request serves — historical.fetch_candlesticks pages it), spread
    across CANDLESTICK_FETCH_MAX_WORKERS threads. Each ticker's request runs
    from _candle_window_open — the later of start_date and the market's own
    open_time, floored to a candle boundary — to one day past its close. Parallelism is result-neutral here for three reasons: the returned
    mapping is only ever read by key (never iterated), so completion order
    cannot matter; each ticker's disk cache path is derived from its ticker, so
    two workers can never write the same file (historical._save_json_cache is an
    atomic tmp+replace, but its tmp name is derived from the destination, so a
    shared path WOULD still collide — path uniqueness stays load-bearing); and
    each fetch is
    an independent read-only GET whose retry/backoff already lives per-call
    inside api_call_with_retry.

    Markets with no close_time get an empty series without any HTTP call, which
    is what the sequential version did — there is no window to request. A
    present-but-unparseable close_time is handled the same way (with a warning):
    it is a data defect in one market, not a reason to abort the whole run from
    the main thread before any worker starts (BS-07). No candidate pair
    carries such a market — the time-series sweep sets it aside — so this
    branch is defence in depth for a caller that hands one over directly.

    Worker exceptions are deliberately NOT caught: fetch_candlesticks already
    fail-softs network errors to an empty list internally, so anything that
    still escapes is a real defect (e.g. a market that should have been
    prefiltered out) and must surface rather than be silently degraded into
    "this ticker has no prices".

    Before returning, the tickers that resolved to an empty series are counted
    and reported in ONE summary WARNING (silent at zero) — the per-run signal
    that replaces reading hundreds of individual 404 lines (TS-02).

    Each ticker is handed its series (historical.series_ticker of its event
    ticker — the literal prefix, never scanner.event_series, which collapses
    the KXMVE* family), so fetch_candlesticks can ask Kalshi's live
    candlestick endpoint for a market the archive does not hold yet: one that
    settled at or after the archive cutoff, which is asked there first
    (live_first). The routing only saves requests — a 404 from the endpoint
    asked first asks the other one — so a cutoff that moved since cutoff_ts
    was read changes no result. A market with no event ticker is asked of the
    archive only, with exactly the call this function always made.

    Args:
        hist_client (Any): Historical KalshiClient, shared across worker
            threads (the same pattern historical.py's fetch pools use).
        needed_tickers (dict[str, dict]): Ticker -> market dict, for exactly
            the markets appearing in at least one candidate pair.
        start_date (date): Start of the backtest window; the earliest any
            ticker's request starts (a market that opened later starts at its
            own open — _candle_window_open).
        use_cache (bool): Passed through to fetch_candlesticks — whether the
            per-ticker disk cache may be reused.
        cutoff_ts (int | None): Keyword-only. Kalshi's archive cutoff (Unix
            seconds): a market that settled at or after it is asked of the
            live endpoint first. None (default, and any corpus with no
            recorded cutoff) asks the archive first.
        check_out (dict | None): Keyword-only. When given, each worker checks
            its ticker's full candle records before cutting them
            (_fetch_projected_candles) and enters the failures here. Nothing
            else changes: the candles returned are the same either way.
        anomaly_out (dict | None): Keyword-only. With check_out, the tickers
            whose records hold a data anomaly (_fetch_projected_candles).

    Returns:
        dict[str, list[dict]]: Ticker -> candle list (keys: ts, yes_ask_close,
        no_ask_close, volume, moved_ts, open_interest — see _project_candles). Every key of needed_tickers is present; the value is an
        empty list for markets with no usable (missing or unparseable) close_time.

    Raises:
        Exception: Whatever a worker's fetch_candlesticks call raises, after
            the pool has been torn down without draining its queue.
    """
    candles_by_ticker: dict[str, list[dict]] = {}

    # Start of the backtest window: the earliest any request opens. Depends
    # only on start_date, so it is computed once.
    window_open_ts = int(datetime(start_date.year, start_date.month, start_date.day,
                                  tzinfo=UTC).timestamp())

    # Split the work first: no-close_time markets resolve without any HTTP, so
    # they never occupy a worker slot.
    work: list[tuple[str, int, int, dict]] = []
    for ticker, m in needed_tickers.items():
        close_time = m.get("close_time")
        if not close_time:
            candles_by_ticker[ticker] = []
            continue
        close_dt = _parse_iso_datetime(close_time)
        if close_dt is None:
            # A malformed timestamp yields no requestable window, exactly like a
            # missing one — resolve the ticker to an empty series instead of
            # raising on the main thread and killing a multi-hour run. Logged
            # (not silent) because an empty series is otherwise indistinguishable
            # from "this market genuinely has no price history".
            logging.warning(
                "Unparseable close_time %r for %s — fetching no candles for it",
                close_time, ticker,
            )
            candles_by_ticker[ticker] = []
            continue
        # close_ts: one day past market close to include the final candle
        close_ts = int(close_dt.timestamp()) + _DAY_SECONDS
        # Open at the market's own open when it opened after the window began:
        # it has no candles before then, so asking for them only costs requests.
        open_ts = _candle_window_open(m, window_open_ts, close_ts)
        # Which endpoint to ask first: the live API for a market settled at or
        # after the archive cutoff (the archive answers 404 for it). Passed
        # only with a series, so a market with no event ticker gets exactly
        # the archive-only call it always got.
        series = series_ticker(m.get("event_ticker") or "")
        endpoint: dict = {}
        if series:
            settled = _parse_iso_datetime(m.get("settlement_ts"))
            endpoint = {"series": series, "live_first": _settled_after(settled, cutoff_ts)}
        # The market's own open, for the moved time of its opening hour
        opened = _parse_iso_datetime(m.get("open_time"))
        if opened is not None and opened.tzinfo is None:
            opened = opened.replace(tzinfo=UTC)
        try:
            market_open = None if opened is None else int(opened.timestamp())
        except (OverflowError, ValueError, OSError):
            market_open = None
        endpoint = dict(endpoint, market_open=market_open)
        work.append((ticker, open_ts, close_ts, endpoint))

    if work:
        with ThreadPoolExecutor(max_workers=CANDLESTICK_FETCH_MAX_WORKERS) as pool:
            # Returns list[dict] with keys: ts (unix int), yes_ask_close (float),
            # no_ask_close (float), volume (float or None), moved_ts, open_interest —
            # cut from the cached per-ticker record (so a second run is much faster)
            futures = {
                pool.submit(_fetch_projected_candles, hist_client, ticker,
                            open_ts, close_ts, use_cache, check_out=check_out,
                            anomaly_out=anomaly_out, **endpoint): ticker
                for ticker, open_ts, close_ts, endpoint in work
            }
            done = 0
            try:
                for future in as_completed(futures):
                    candles_by_ticker[futures[future]] = future.result()
                    done += 1
                    if done % 50 == 0:
                        # Denominator is len(work), not len(needed_tickers): tickers
                        # with a missing/unparseable close_time never enter `work`
                        # (they're resolved to [] above without a worker), so
                        # `done` can never reach len(needed_tickers) whenever any
                        # were skipped.
                        logging.info("  Candlestick progress: %d / %d",
                                     done, len(work))
            except BaseException:
                # Same tear-down as historical.py's fetch pools: without it the
                # executor's __exit__ drains every still-queued ticker (hours of
                # work) before the error ever reaches the caller.
                pool.shutdown(wait=False, cancel_futures=True)
                raise

    # Summarize the misses ONCE: the count is the useful signal, not one
    # warning per ticker (TS-02). A ticker neither endpoint serves is never
    # cached, so it is asked again on every run. Counted off the RESULT dict
    # rather than off caught exceptions, because fetch_candlesticks already
    # fail-softs a failure to [] internally; deliberately outside the `if work`
    # block so the tickers resolved to [] above for a missing or unparseable
    # close_time are counted too.
    empty = sum(1 for series in candles_by_ticker.values() if not series)
    if empty:
        logging.warning(
            "Candlestick fetch: %d of %d tickers returned no candles "
            "(neither Kalshi's archive nor its live candlestick endpoint served them; "
            "never cached, so asked again next run)",
            empty, len(candles_by_ticker),
        )
    # Tickers whose every candle lacks a traded-volume count: one line, so a
    # renamed API field shows up instead of passing as quiet markets.
    with_candles = [series for series in candles_by_ticker.values() if series]
    no_volume = sum(1 for series in with_candles
                    if all(c.get("volume") is None for c in series))
    if no_volume:
        logging.info(
            "Candlestick fetch: %d of %d tickers' candles carry no traded volume",
            no_volume, len(with_candles),
        )

    return candles_by_ticker


# ─── Main backtest loop ───────────────────────────────────────────────────────

@dataclass
class _OutcomeLabelTally:
    """
    The running counters of one outcome-label census, fed one record at a time.

    The COUNTING half of the census. _report_outcome_label_coverage is the
    logging half, and _log_outcome_label_coverage composes the two over any
    iterable. They are separable because _prepare_candidates must count inside
    its first pass over the corpus — the census may not cost a pass of its own,
    and since SS-1 _prepare_candidates walks the corpus rather than building
    an eligible list of its own to hand over —
    while the census's log lines must still appear where they always have:
    after the "Peak RSS before grouping" line and the RAM-budget warning, which
    can only be written once both of _prepare_candidates' passes are done.

    Holds counts only, never a record, so a tally kept across the two passes
    pins nothing alive (TS-07).

    Attributes:
        total (int): Records added.
        with_subtitle (int): Records carrying a non-blank `subtitle`.
        with_event_title (int): Records carrying a non-blank `event_title`.
        phrasing (defaultdict[str, int]): Records per deadline-phrasing
            verdict (DEADLINE_CUMULATIVE / DEADLINE_SNAPSHOT /
            DEADLINE_UNKNOWN), from scanner.deadline_profile.
    """
    total: int = 0
    with_subtitle: int = 0
    with_event_title: int = 0
    phrasing: defaultdict = field(default_factory=lambda: defaultdict(int))

    def add(self, m: dict) -> None:
        """
        Count one record.

        Blank/None/absent all read as "no label", the same falsiness the two
        grouping keys apply with `or ""`.

        Args:
            m (dict): An eligible market record in the compact
                historical._market_to_dict form. Read only; no reference to it
                is kept.

        Returns:
            None
        """
        self.total += 1
        if m.get("subtitle"):
            self.with_subtitle += 1
        if m.get("event_title"):
            self.with_event_title += 1
        # Folded into whatever pass feeds this tally rather than given its own.
        # The census's own cost is this classifier, not the walk (about 12 us
        # vs 0.3 us per record after DR-70, measured on 200,000 records of the
        # 2026-09-08 day slice, 2026-09-22), so a walk of its own would add
        # little; what bounds the census on a multi-million-record corpus is
        # the classifier's cost. Since SS-1 the pass that feeds it in a
        # backtest is _index_eligible_keys, which also computes the grouping
        # key per eligible record — and on a combo-heavy corpus the
        # time-series key dominates that pass (~135 us/record, normalize_title
        # on long combo titles, measured on the 2026-09-17 7-day window), so
        # there the census is the smaller share.
        self.phrasing[_deadline_profile_dict(m)[0]] += 1


def _report_outcome_label_coverage(tally: _OutcomeLabelTally) -> OutcomeLabelCoverage:
    """
    Log a finished outcome-label census and return exactly what it logged.

    The LOGGING half of the census: see _log_outcome_label_coverage for what
    the census measures and why it exists, and _OutcomeLabelTally for why the
    counting and the logging are separable. Every line this emits, in order,
    and the dataclass it returns are byte-for-byte what the census emitted and
    returned before SS-1 split it in two.

    Args:
        tally (_OutcomeLabelTally): The completed counts.

    Returns:
        OutcomeLabelCoverage: Scalars only (counts, fractions and one
            verdict) — the numbers this census just logged, with below_floor
            carrying the very comparison the WARNING branches on. On an empty
            corpus, total 0 with both fractions None (undefined, not zero),
            below_floor False and all three phrasing counts 0. Holds no
            reference to any record, so it is safe to keep past
            _prepare_candidates' release of the corpus and the groupable
            subset.
    """
    total = tally.total
    with_subtitle = tally.with_subtitle
    with_event_title = tally.with_event_title
    phrasing = tally.phrasing

    # An empty corpus has no coverage to report: the fraction is undefined,
    # not zero, so warning here would manufacture a drift alarm out of a corpus
    # that simply has no records — a cause the surrounding "Markets to
    # analyze" and "Eligibility prefilter" lines already name. The census still
    # emits one line, so its ABSENCE always means this helper did not run.
    if not total:
        logging.info("Outcome-label coverage: no eligible markets to census")
        # Fractions are None, not 0.0: undefined rather than zero, so a
        # renderer can say "nothing to census" instead of "0% coverage". The
        # three phrasing counts are passed explicitly (DR-71: they carry no
        # default) because an empty corpus is itself a measurement — zero
        # markets of every kind — not an omission.
        return OutcomeLabelCoverage(
            total=0, with_subtitle=0, with_event_title=0,
            subtitle_fraction=None, event_title_fraction=None,
            below_floor=False,
            cumulative_markets=0, snapshot_markets=0, unknown_deadline_markets=0,
        )

    subtitle_fraction = with_subtitle / total
    logging.info(
        "Outcome-label coverage over %d eligible markets: subtitle on %d "
        "(%.2f%%), event_title on %d (%.2f%%)",
        total, with_subtitle, subtitle_fraction * 100.0,
        with_event_title, with_event_title / total * 100.0,
    )
    # ALWAYS logged, never only on a shortfall: a rule that can empty the
    # time-series strategy must not be detectable solely by the absence of a
    # warning (DR-66's lesson). "cumulative 0" on a non-empty corpus is the
    # actionable reading — it says this run can produce no time-series trade,
    # whether because the corpus genuinely holds no deadline families or
    # because the phrasing tables stopped matching.
    logging.info(
        "Deadline phrasing over %d eligible markets: %d worded as a cumulative "
        "deadline, %d snapshot, %d with no deadline wording the classifier "
        "recognises",
        total,
        phrasing[DEADLINE_CUMULATIVE],
        phrasing[DEADLINE_SNAPSHOT],
        phrasing[DEADLINE_UNKNOWN],
    )

    # Evaluated ONCE and carried out on the dataclass. The dashboard branches
    # on this verdict rather than re-deriving it from the constant, so a
    # future `<` that becomes a `<=` cannot make the page and the log fire on
    # different conditions.
    below_floor = subtitle_fraction < BACKTEST_OUTCOME_LABEL_WARN_FRACTION

    if below_floor:
        # The "equivalently" clause names BOTH assembled-cache spellings: since
        # SS-1 the assembled cache is the streamed settled_markets_*.jsonl.gz,
        # and a legacy settled_markets_*.json may still sit beside it, so
        # naming the .json alone left the streamed cache to be served again.
        # dashboard._label_coverage_html renders the same remedy and must be
        # kept in step with this sentence.
        logging.warning(
            "Outcome-label coverage is %.2f%%, below the %.2f%% floor: most "
            "eligible markets carry no subtitle, so the time-series key falls "
            "back to the bare normalized title — the strike-blind grouping the "
            "live scanner no longer uses. Treat this run's potential-pair counts, "
            "trades, returns and empirical interval-discount recommendation as "
            "describing a different strategy from the shipped one. Remedy: "
            "delete backtest_cache/archive_days/ and backtest_cache/live_days/, "
            "then re-run with --no-cache (equivalently, also delete the "
            "assembled backtest_cache/settled_markets_*.jsonl.gz and any legacy "
            "settled_markets_*.json); --no-cache ALONE "
            "does not refresh the day slices, which are reused unconditionally",
            subtitle_fraction * 100.0,
            BACKTEST_OUTCOME_LABEL_WARN_FRACTION * 100.0,
        )

    return OutcomeLabelCoverage(
        total=total,
        with_subtitle=with_subtitle,
        with_event_title=with_event_title,
        subtitle_fraction=subtitle_fraction,
        event_title_fraction=with_event_title / total,
        below_floor=below_floor,
        cumulative_markets=phrasing[DEADLINE_CUMULATIVE],
        snapshot_markets=phrasing[DEADLINE_SNAPSHOT],
        unknown_deadline_markets=phrasing[DEADLINE_UNKNOWN],
    )


def _log_outcome_label_coverage(markets: Iterable[dict]) -> OutcomeLabelCoverage:
    """
    Census how many eligible markets carry an outcome label and how their
    deadline wording classifies, and warn when few carry a label.

    The backtest's grouping key is built from fields a stale cache may simply
    not have. `subtitle` is the outcome discriminator in the time-series key
    (scanner.time_series_group_key), and `event_title` the first part of the
    combined title it is built from (_pair_key). A record whose subtitle is
    blank keys by title alone — the pre-DR-01 strike-blind grouping the live
    scanner was fixed to stop using — and a blank event_title drops the
    event from the key, so two unrelated events' markets that share a title
    can land in one group (TS-11).

    The defect this closes is the SILENCE, not the grouping (DR-66). A backtest
    over a cache written before the 2026-08-14 yes_sub_title ingest fix reports
    potential-pair counts, trade counts, a return figure and an empirical k-hat
    recommendation for the real-money constant
    TIME_SERIES_INTERVAL_PROB_DISCOUNT, all describing a strategy the shipped
    code does not implement — and neither the backtest log nor the dashboard
    said so, making such a run indistinguishable in its own output from a run
    on a good cache. The live scanner's own "Distinct normalized title+outcome
    keys" counter cannot cover this: it lives in find_time_series_pairs, which
    the backtester never calls, and it moves the OTHER way here — it detects
    the one-leg-labelled case, where keys SPLIT, whereas a wholesale-blank
    cache makes keys MERGE.

    Only subtitle coverage escalates to WARNING. event_title coverage shares
    the INFO line but is never warned on, because it is legitimately near zero
    on a healthy cache; the reasoning and the measured coverages behind both
    decisions live in config.py beside BACKTEST_OUTCOME_LABEL_WARN_FRACTION, so
    that no figure from another run is baked into a string emitted on every run
    (TS-07).

    Advisory only: this reads the records and logs. No market, group, pair or
    entry is dropped, filtered or altered, and no count the run reports moves.

    It also RETURNS what it just measured, so the same figure can reach the
    dashboard (DR-66b): a run over a label-less cache used to log the warning
    and then render a bare "Pooled empirical k̂" card with no caveat anywhere on
    the page, while backtest.py's own closing line points the operator at that
    page. Measuring and reporting in one call is a deliberate departure from
    the check_shard_coverage / _log_shard_coverage pure-plus-loud split: the
    single pass is the memory-sensitive part and must not be duplicated, and
    the threshold must be evaluated exactly once so the log line and the page
    cannot disagree about where the floor sits.

    This function is the one-shot composition of the census's two halves —
    _OutcomeLabelTally counts, _report_outcome_label_coverage logs and returns
    — for a caller holding a whole iterable. _prepare_candidates uses the two
    halves directly instead (SS-1): it feeds the tally inside its FIRST pass
    over the corpus, so the census never costs a pass of its own, and reports
    at the position this census has always logged from. Both routes run the
    same counting and the same reporting code, so they cannot disagree.

    Args:
        markets (Iterable[dict]): The eligible market records, in the compact
            historical._market_to_dict form. Walked EXACTLY ONCE, counting
            `total` as it goes rather than asking for a length, so a one-shot
            iterator serves as well as a list and no second list is ever
            materialized, since this can be millions of records.

    Returns:
        OutcomeLabelCoverage: Scalars only (counts, fractions and one
            verdict) — the numbers this census just logged, with below_floor
            carrying the very comparison the WARNING branches on. On an empty
            corpus, total 0 with both fractions None (undefined, not zero),
            below_floor False and all three phrasing counts 0. Holds no
            reference to any record (see _report_outcome_label_coverage).
    """
    tally = _OutcomeLabelTally()
    for m in markets:
        tally.add(m)
    return _report_outcome_label_coverage(tally)


@dataclass(frozen=True)
class _EligibleKeyIndex:
    """
    What _prepare_candidates' first pass over the corpus learned, compactly.

    One entry per ELIGIBLE record (a record passing _can_ever_enter), in the
    order the corpus yielded them — the positional contract the second pass,
    _materialize_groupable, reads back. Holds no record, only fixed-width
    numbers per eligible record, which is the whole point on a corpus of
    millions (SS-1). While the first pass builds it, it holds two int64
    arrays and one flag byte per eligible record (about 17 bytes), and
    computing `keep` from those buffers adds a transient of about 74 bytes
    per record (np.unique inside _shared_key_mask; 515 MiB for 7,260,952
    eligible records, measured on synthetic keys on 2026-09-24). Once built
    it keeps only `keep` (1 byte) and `identities` (8 bytes) per eligible
    record.

    Attributes:
        total (int): Every record the first pass walked, eligible or not — the
            figure "Markets to analyze" reports.
        eligible (int): Records that passed _can_ever_enter.
        groupable (int): Eligible records whose time-series key hash is
            shared with another eligible record — how many the second pass
            will materialize.
        keep (bytes): One byte per eligible record, 1 when that record is
            groupable, else 0.
        identities (array): _corpus_identity() of each eligible record, int64
            — one hash over its ticker and every field the grouping key
            reads — which the second pass compares position by position, so a
            corpus that does not re-iterate identically in anything the keep
            flags were chosen from is refused rather than silently misaligned.
    """
    total: int
    eligible: int
    groupable: int
    keep: bytes
    identities: array


def _shared_key_mask(hashes: array, valid: bytearray) -> np.ndarray:
    """
    Flag every key hash that occurs at least twice among the VALID keys.

    A record can only ever land in a group of two or more — and the grouping
    function drops every single-member group — if some OTHER eligible record
    carries the same key. So "this record's key is shared" is exactly "this
    record can appear in a group", and a record whose time-series key is
    unshared can never appear in any pair.

    Hashes stand in for the keys to keep this compact (8 bytes per record
    instead of a multi-hundred-byte string; np.unique's sort, inverse and
    counts add a transient of about 74 bytes per position while this runs —
    see _EligibleKeyIndex for the measurement), which is safe in one direction
    only, and that is the direction that matters: equal keys ALWAYS hash equal,
    so a genuinely shared key is always flagged, and a 64-bit collision
    between two DIFFERENT keys can only flag extra records as shared. Those are
    then kept and grouped on their real keys, where the exact grouping drops
    them as the single-member groups they are — so a collision costs a few
    bytes of residency, never a changed result. hash() is salted per process
    (PYTHONHASHSEED), which is harmless: both passes and the grouping run in
    one process.

    Args:
        hashes (array): int64 ('q') key hashes, one per eligible record.
            Positions whose key is invalid hold a placeholder that is never
            read.
        valid (bytearray): One byte per position: 1 when that record has a
            key at all (a non-empty time-series key), else 0.

    Returns:
        np.ndarray: Boolean, one per position — True exactly when the position
            is valid and its hash occurs at least twice among valid positions.
    """
    h = np.frombuffer(hashes, dtype=np.int64)
    ok = np.frombuffer(valid, dtype=np.bool_)
    shared = np.zeros(len(h), dtype=np.bool_)
    if ok.any():
        # counts[inverse] is, for each valid position, how many valid
        # positions carry the same hash.
        _unique, inverse, counts = np.unique(
            h[ok], return_inverse=True, return_counts=True,
        )
        shared[ok] = counts[inverse] >= 2
    return shared


def _corpus_identity(m: dict) -> int:
    """
    One hash over a record's ticker and every field the grouping key reads.

    _materialize_groupable applies the first pass's keep flags BY POSITION, so
    it must be able to tell when the second walk is not the corpus the flags
    were chosen for. A ticker alone cannot: a corpus that repeats the same
    tickers in the same order but changes a grouping field between walks (a
    cache file re-read after another run replaced it with different event
    titles, say) would have the flags applied to records whose keys are not
    the ones the first pass hashed — dropping a record whose NEW key is shared
    — with nothing raised. So the identity covers exactly what the flags
    depend on: the ticker (position) plus event_title, title and subtitle,
    which are every field _ts_group_key reads (through _pair_key, whose last
    fallback is the ticker). Eligibility, the only
    other input, is re-applied by the second pass itself, and a change in it
    shifts the eligible sequence, which this comparison or the count check
    catches. No other field is compared: none can change which records are
    grouped.

    Raw values, not the `or ""`-normalized ones: a field that changes from
    None to "" did not iterate identically either, and refusing it costs
    nothing on a corpus that genuinely re-iterates. Being a 64-bit hash, a
    change could in principle slip through on a collision; the guard is
    against a corpus that drifts, not an adversarial one.

    Args:
        m (dict): A market record in the compact historical._market_to_dict
            form.

    Returns:
        int: hash((ticker, event_title, title, subtitle)) of the raw values.
    """
    return hash((m.get("ticker"), m.get("event_title"), m.get("title"), m.get("subtitle")))


def _index_eligible_keys(
    markets: Iterable[dict], start_date: date, census: _OutcomeLabelTally,
) -> _EligibleKeyIndex:
    """
    First pass over the corpus: count it, prefilter it, census it, and hash
    every eligible record's time-series grouping key.

    The key is the same _ts_group_key the grouping function groups on,
    computed once per eligible record here — the SAME per-record cost the
    grouping would pay over the whole eligible list (the normalize_title
    inside the key dominates it), so this pass adds a walk, not a second
    keying. Only hashes and flags are kept, never a record — about 17 bytes
    per eligible record while the pass runs, plus the transient of computing
    the keep flags (see _EligibleKeyIndex). The groupable subset this picks
    is every eligible record whose key another eligible record shares: every
    member of every time-series group of two or more, so every time-series
    group, its members, their order and every time-series pair are exactly
    those of the whole eligible list.

    Args:
        markets (Iterable[dict]): The settled-market corpus, in the compact
            historical._market_to_dict form. Walked once here and once more by
            _materialize_groupable, so it must re-iterate IDENTICALLY — a list,
            or any re-iterable that yields the same records in the same order
            on every walk (fresh dict objects each walk are fine).
        start_date (date): The backtest start date _can_ever_enter tests
            against.
        census (_OutcomeLabelTally): Fed every eligible record, in order, so
            the outcome-label census costs no pass of its own.

    Returns:
        _EligibleKeyIndex: The counts, the per-eligible-record keep flags and
            identity hashes (_corpus_identity). Holds no record.
    """
    total = 0
    identities = array("q")
    ts_hashes = array("q")
    ts_valid = bytearray()
    for m in markets:
        total += 1
        if not _can_ever_enter(m, start_date):
            continue
        census.add(m)
        identities.append(_corpus_identity(m))
        ts_key = _ts_group_key(m)
        # An empty time-series key is never grouped, so it is never "shared"
        # either; its placeholder hash is masked out by the validity flag.
        ts_hashes.append(hash(ts_key) if ts_key else 0)
        ts_valid.append(1 if ts_key else 0)
    keep = _shared_key_mask(ts_hashes, ts_valid)
    return _EligibleKeyIndex(
        total=total,
        eligible=len(identities),
        groupable=int(keep.sum()),
        keep=keep.tobytes(),
        identities=identities,
    )


def _materialize_groupable(
    markets: Iterable[dict], start_date: date, index: _EligibleKeyIndex,
) -> list[dict]:
    """
    Second pass over the corpus: keep exactly the eligible records the first
    pass flagged as groupable, in corpus order.

    The keep decision is read by POSITION among eligible records from the first
    pass's index — the expensive keys are never recomputed for the millions of
    records that are dropped. Because every member of every time-series group
    of two or more is kept, and kept in its original relative order, the
    grouping function returns the same keys, the same members in the same
    order and the same insertion order over this subset as it would over the
    whole eligible list, and so _extract_pairs returns the same pairs.

    Position is only meaningful if the corpus re-iterates identically, so this
    fails LOUDLY rather than misalign: each eligible record's _corpus_identity
    — its ticker and every field the grouping key reads — must match the
    one the first pass recorded at that position, and the eligible count must
    match in full. That covers everything the keep flags were chosen from;
    a field no key reads is not compared, because it cannot change which
    records are grouped.

    Args:
        markets (Iterable[dict]): The same corpus _index_eligible_keys walked.
        start_date (date): The same start date, re-applied through
            _can_ever_enter so the eligible positions line up.
        index (_EligibleKeyIndex): The first pass's result.

    Returns:
        list[dict]: The groupable records — every eligible record whose
            time-series key is shared with another eligible record — in
            corpus order.

    Raises:
        RuntimeError: When the corpus did not iterate identically twice — an
            eligible record's ticker or grouping fields (event_title, title,
            subtitle) differ from the first pass's at the same position, or the
            two passes found different eligible counts. Continuing would group
            a subset chosen for a different corpus.
    """
    groupable: list[dict] = []
    keep = index.keep
    identities = index.identities
    expected = index.eligible
    position = 0
    for m in markets:
        if not _can_ever_enter(m, start_date):
            continue
        if position < expected:
            if _corpus_identity(m) != identities[position]:
                raise RuntimeError(
                    f"The settled-market corpus did not iterate identically "
                    f"twice: eligible record {position} is {m.get('ticker')!r} "
                    f"on the second pass, but the first pass recorded a "
                    f"different ticker or different grouping fields "
                    f"(event_title, title, subtitle) at that position. The "
                    f"groupable subset is chosen by position, so it cannot be "
                    f"applied to this corpus; refusing to continue rather than "
                    f"group the wrong records"
                )
            if keep[position]:
                groupable.append(m)
        position += 1
    if position != expected:
        raise RuntimeError(
            f"The settled-market corpus did not iterate identically twice: the "
            f"first pass found {expected} eligible markets and the second "
            f"{position}. The groupable subset is chosen by position, so it "
            f"cannot be applied to this corpus; refusing to continue rather "
            f"than group the wrong records"
        )
    return groupable


def _log_corpus_prefilter(total: int, eligible: int,
                          provenance: CorpusProvenance | None) -> None:
    """
    Log what the corpus holds and what the eligibility prefilter did to it.

    The corpus is the settled markets the backtest analyses. The fetch
    already applied _can_ever_enter, so the first pass's re-check normally
    rejects nothing. The corpus's provenance decides the wording:

      * provenance present (the corpus came from fetch_all_settled_markets):
        N ELIGIBLE markets; the line names the cache tag and the prefilter's
        rejections, if the corpus recorded them. Anything the re-check
        rejects is a WARNING: _can_ever_enter changed without a
        config.SETTLED_PREFILTER_CACHE_TAG bump, or the cache was altered.
      * no provenance (a plain list: a test stub or a hand-built corpus): the
        re-check IS its prefilter, and the second line reads "Eligibility
        prefilter: skipping X/N ...".

    Both lines are logged on every run, healthy or not: the first
    always at INFO, the re-check at INFO when it rejects nothing and at
    WARNING otherwise. A zero-trade run's first question — did the prefilter
    leave anything? — is answered by the first line on its own, which on
    that WARNING path names both counts ("N assembled as eligible, E still
    eligible after the re-check below") rather than call all N eligible on
    the line above a WARNING that says some of them are not.

    Args:
        total (int): Every record the first pass walked.
        eligible (int): Those that passed _can_ever_enter in that pass.
        provenance (CorpusProvenance | None): The corpus's provenance, read by
            type before the corpus is released; None for a plain list.
    """
    rejected_here = total - eligible
    # The cache tag the fetch assembled this corpus under
    tag = _prefilter_cache_tag()
    if provenance is None:
        logging.info(
            "Markets to analyze: %d (no assembly record — whether a prefilter "
            "ran while this corpus was assembled is unknown)", total,
        )
        logging.info(
            "Eligibility prefilter: skipping %d/%d markets that cannot appear "
            "in any tradeable pair", rejected_here, total,
        )
        return
    counts = provenance.assembly_counts
    when = "at this cache's assembly" if provenance.from_cache else "by this run"
    # The corpus is N eligible markets only while the re-check agrees. When
    # it rejects anything (the WARNING below), name both counts: the line
    # above that WARNING must not call all N eligible.
    if rejected_here == 0:
        size, size_args = "%d eligible", (total,)
    else:
        size = "%d assembled as eligible, %d still eligible after the re-check below"
        size_args = (total, eligible)
    if counts is not None:
        logging.info(
            "Markets to analyze: " + size + " — the eligibility prefilter (%s) "
            "ran during assembly and rejected %d of the %d records settled in "
            "the window (%d more were duplicate or blank tickers; counted %s)",
            *size_args, tag, counts.rejected,
            counts.settled, counts.duplicates, when,
        )
    else:
        logging.info(
            "Markets to analyze: " + size + " — the eligibility prefilter (%s) "
            "ran during assembly, but this cache records no count of the "
            "records it rejected%s",
            *size_args, tag,
            # An extended cache drops its counts; its extension logged its own
            "" if provenance.full_assembly_at is None
            else " (it was extended since its full assembly; the extension's own "
                 "counts are on the line logged when it ran)",
        )
    if rejected_here == 0:
        logging.info(
            "Eligibility prefilter re-check: 0 of %d markets rejected — none "
            "expected, since it already ran during assembly", total,
        )
    else:
        logging.warning(
            "Eligibility prefilter re-check: %d of %d markets rejected, although "
            "the prefilter (%s) already ran during this corpus's assembly and "
            "should have left none — backtester._can_ever_enter has changed "
            "without a config.SETTLED_PREFILTER_CACHE_TAG bump, or the cache "
            "file was altered. They are dropped here; bump the tag so the cache "
            "is rebuilt under the current predicate",
            rejected_here, total, tag,
        )


def _audit_pair_markets(
    hist_client: Any,
    needed_tickers: dict[str, dict],
    details: dict[str, dict],
    candles_by_ticker: dict[str, list[dict]],
    trades_cutoff_ts: int | None,
) -> dict[str, dict]:
    """
    Load each pair market's trades, check them against its details and candles, and keep summaries.

    Used only for the report-only integrity checks: it compares each pair
    market's trades with its volume totals and candles.

    One worker per market on CANDLESTICK_FETCH_MAX_WORKERS threads
    (market_details.audit_market), paced like the candle fetch. Each market's
    trades are read from the cache or Kalshi, checked and dropped inside its
    worker, so only the small summaries are held. A worker that fails
    unexpectedly costs its market a summary marked incomplete and one WARNING;
    nothing here can change a candle, a pair or a trade.

    Args:
        hist_client (Any): Historical KalshiClient, or None to read caches only.
        needed_tickers (dict[str, dict]): Ticker -> market dict, the pair markets.
        details (dict[str, dict]): Ticker -> market_details record.
        candles_by_ticker (dict[str, list[dict]]): Ticker -> projected candles.
        trades_cutoff_ts (int | None): Kalshi's trades archive cutoff, Unix
            seconds; None when unknown (the archive endpoint is asked first).

    Returns:
        dict[str, dict]: Ticker -> market_details.audit_market's summary.
    """
    def _one(ticker: str) -> dict:
        settled = _parse_iso_datetime(needed_tickers[ticker].get("settlement_ts"))
        # The archive endpoint holds a market settled before the cutoff; with
        # no cutoff or no settlement time it is asked first and a 404 asks the other
        before = trades_cutoff_ts is None or settled is None or not _settled_after(
            settled, trades_cutoff_ts)
        try:
            return market_details.audit_market(
                hist_client, ticker, details.get(ticker), candles_by_ticker.get(ticker) or [],
                settled_before_trades_cutoff=before)
        except Exception as exc:  # side data must never end a backtest
            logging.warning("Trades check failed for %s: %s", ticker, type(exc).__name__)
            return {"trades": 0, "contracts": 0.0, "duplicates": 0, "price_failures": 0,
                    "complete": False, "from_cache": False, "bytes": 0,
                    "failure": f"the check raised {type(exc).__name__}", "failures": []}

    summaries: dict[str, dict] = {}
    if not needed_tickers:
        return summaries
    with ThreadPoolExecutor(max_workers=CANDLESTICK_FETCH_MAX_WORKERS) as pool:
        futures = {pool.submit(_one, ticker): ticker for ticker in needed_tickers}
        try:
            for done, future in enumerate(as_completed(futures), start=1):
                summaries[futures[future]] = future.result()
                if done % 200 == 0:
                    logging.info("  Trades progress: %d / %d", done, len(futures))
        except BaseException:
            pool.shutdown(wait=False, cancel_futures=True)
            raise
    return summaries


def _log_extra_data(
    full_stats: dict,
    pair_count: int,
    summaries: dict[str, dict],
    candle_failures: dict[str, tuple[int, list[str]]],
    candle_anomalies: dict[str, tuple[int, list[str]]] | None = None,
) -> tuple[tuple[tuple[str, int], ...], int, int]:
    """
    Report what the side data covers and what its integrity checks found.

    Logs the market-details coverage and the trades coverage (INFO), one
    WARNING when any pair market's trades could not be read to their end (the
    count and the first market's reason, one line; the per-market lines are
    DEBUG), and one INFO line per integrity check (market_details.CHECK_NAMES)
    that is always logged, zero included, so a healthy run shows it; a check
    with failures is followed by up to INTEGRITY_MAX_EXAMPLES example sentences.
    The candle check counts markets (a market is one failure however many of
    its hours fail); the others count the markets whose summary names them.
    Data anomalies in Kalshi's own records (market_details.ANOMALY_NAMES: a
    candle whose close bid sits above its close ask) are not failures: each
    has one INFO line of its own, always logged, counting markets and hours,
    with up to INTEGRITY_MAX_EXAMPLES examples.

    Args:
        full_stats (dict): load_market_details' stats for the pair markets.
        pair_count (int): How many pair markets there are.
        summaries (dict[str, dict]): _audit_pair_markets' result.
        candle_failures (dict): _fetch_candles_parallel's check_out.
        candle_anomalies (dict | None): Its anomaly_out; None reads as none.

    Returns:
        tuple: Each check's name and failing count (in CHECK_NAMES order),
            the markets with a candle anomaly and the hours they cover; what
            ExtraDataReport carries.
    """
    logging.info(
        "Market details: full records for %d of %d pair markets (%d from the cache)",
        full_stats.get("full", 0), pair_count, full_stats.get("from_cache", 0),
    )
    complete = [s for s in summaries.values() if s["complete"]]
    logging.info(
        "Trades: %d of %d pair markets read to their end (%d trades, %.0f contracts; "
        "%.1f MB cached)",
        len(complete), pair_count, sum(s["trades"] for s in complete),
        sum(s["contracts"] for s in complete), sum(s["bytes"] for s in complete) / 1e6,
    )
    unread = [(t, s["failure"]) for t, s in sorted(summaries.items()) if not s["complete"]]
    if unread:
        logging.warning(
            "Trades: %d of %d pair markets could not be read to their end (first: %s: %s); "
            "they are not cached and are asked again next run",
            len(unread), pair_count, unread[0][0], unread[0][1] or "unknown reason")
    failing: dict[str, list[str]] = {name: [] for name in market_details.CHECK_NAMES}
    for ticker in sorted(summaries):
        seen: set[str] = set()
        for sentence in summaries[ticker]["failures"]:
            name = market_details.failing_check(sentence)
            if name in failing and name not in seen:
                seen.add(name)
                failing[name].append(sentence)
    for ticker in sorted(candle_failures):
        failing[market_details.CHECK_CANDLE_RANGE].append(candle_failures[ticker][1][0])
    for name in market_details.CHECK_NAMES:
        logging.info("Integrity check %s over the pair markets: %d failing",
                     name, len(failing[name]))
        for sentence in failing[name][:INTEGRITY_MAX_EXAMPLES]:
            logging.info("  %s", sentence)
    anomalies = candle_anomalies or {}
    for name in market_details.ANOMALY_NAMES:
        found = [anomalies[t] for t in sorted(anomalies)]
        logging.info("Data anomaly %s in Kalshi's candles of the pair markets "
                     "(reported, not a failure): %d markets, %d hours",
                     name, len(found), sum(count for count, _ in found))
        for _, examples in found[:INTEGRITY_MAX_EXAMPLES]:
            logging.info("  %s", examples[0])
    found = [anomalies[t] for t in sorted(anomalies)]
    return (tuple((name, len(failing[name])) for name in market_details.CHECK_NAMES),
            len(found), sum(count for count, _ in found))


# The calendar and clock words a rules text states its window in: month names
# (full or short, with an optional day, ordinal and year), a day before a
# month, numeric and ISO dates, a bare 20xx year, weekdays and clock times.
# _rules_skeleton takes them out, so two rules texts that differ only in their
# window compare equal; every other number stays.
_RULES_MONTH = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?"
                r"|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?")
_RULES_WINDOW_WORDS = re.compile("|".join((
    rf"\b{_RULES_MONTH}(?:\s+\d{{1,2}}(?:st|nd|rd|th)?)?(?:,?\s+\d{{4}})?\b",
    rf"\b\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?{_RULES_MONTH}\b",
    r"\b\d{4}-\d{2}-\d{2}(?:t[\d:.]+z?)?\b",
    r"\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b",
    r"\b20\d{2}\b",
    r"\b(?:mon|tues|wednes|thurs|fri|satur|sun)day\b",
    r"\b\d{1,2}(?::\d{2})?\s*(?:am|pm|a\.m\.|p\.m\.)",
    r"\b(?:et|est|edt|ct|cst|cdt|pt|pst|pdt|utc)\b",
)))


def _rules_skeleton(text: str) -> str:
    """
    A rules text with its dates, times and weekdays taken out, for comparing two of them.

    Report only (_report_pair_facts): "after 10am ET December 8th and before
    Dec 15, 2025" and "after 8am ET December 15th and before Dec 22, 2025"
    give the same skeleton. Letter case, commas and runs of spaces are ignored.

    Args:
        text (str): A market's rules_primary.

    Returns:
        str: The skeleton.
    """
    words = _RULES_WINDOW_WORDS.sub(" ", text.lower()).replace(",", " ")
    return " ".join(words.split())


def _report_pair_facts(ts_pairs: list, details: dict, facts: dict) -> dict[str, int]:
    """
    Count the pairs whose structured fields disagree with what pairing assumed, and log them.

    Report only. Two counts, each logged on one INFO line whatever its value
    (zero included) and followed by up to INTEGRITY_MAX_EXAMPLES example lines
    naming both tickers: time-series pairs whose rules texts differ beyond
    their dates, and same-event ladder pairs whose event is a set of mutually
    exclusive options.

    Args:
        ts_pairs (list): The time-series candidate pairs (mA, mB, canon, key).
        details (dict): Ticker -> full market_details record.
        facts (dict): Event ticker -> historical.load_event_facts' facts.

    Returns:
        dict[str, int]: The counts and how many pairs each check could read,
            keyed by ExtraDataReport's field names.
    """
    found: dict[str, list[str]] = {"rules": [], "ladders": []}
    checked = {"rules": 0, "ladders": 0}
    for mA, mB, _, _ in ts_pairs:
        names = f"{mA.get('ticker')} / {mB.get('ticker')}"
        rules = [(details.get(m.get("ticker")) or {}).get("rules_primary") for m in (mA, mB)]
        if all(isinstance(r, str) and r.strip() for r in rules):
            checked["rules"] += 1
            # Their windows taken out: dates, times and weekdays
            if _rules_skeleton(rules[0]) != _rules_skeleton(rules[1]):
                found["rules"].append(names)
        event = mA.get("event_ticker") or ""
        if event and event == (mB.get("event_ticker") or ""):
            flag = (facts.get(event) or {}).get("mutually_exclusive")
            if flag is not None:
                checked["ladders"] += 1
                if flag:
                    found["ladders"].append(names)
    lines = (("rules", "time-series pairs whose rules texts differ beyond their dates"),
             ("ladders", "same-event ladder pairs whose event is a set of mutually "
                         "exclusive options"))
    for key, words in lines:
        logging.info("Report only — %s: %d of %d checked", words, len(found[key]), checked[key])
        for names in found[key][:INTEGRITY_MAX_EXAMPLES]:
            logging.info("  %s", names)
    return {"rules_differ": len(found["rules"]), "rules_checked": checked["rules"],
            "option_ladders": len(found["ladders"]), "ladders_checked": checked["ladders"]}


def _write_scheduled_close(m: dict, timing: tuple | None, rules: dict) -> int | None:
    """
    Write a market's scheduled close on its record, or pop the key when there is none.

    Args:
        m (dict): A pair market's record.
        timing (tuple | None): Its timing_epochs (market_details), or None
            when its details could not be read.
        rules (dict): The learned close rules.

    Returns:
        int | None: The scheduled close written (Unix seconds), or None.
    """
    # Cross-module: the series' rule applied to the market's own times
    epoch = market_details.scheduled_close(
        timing, rules, series_ticker(m.get("event_ticker") or ""))
    if epoch is None:
        # A record reused from an earlier call never keeps a stale close
        m.pop(_SCHEDULED_CLOSE_KEY, None)
    else:
        m[_SCHEDULED_CLOSE_KEY] = epoch
    return epoch


def _apply_scheduled_closes(needed_tickers: dict, details: dict, rules: dict | None,
                            ts_pairs: list, ladders_on: bool) -> int | None:
    """
    Write each pair market's scheduled close on its record (or pop it), and log what that changes.

    For each pair market, works out the close a live run would have seen and
    stores it on the record. A market with no learned rule for its series
    keeps its actual close. With the switch off (rules None), any stored
    scheduled close is removed. Logs how many markets got a scheduled close
    and how many pair orderings or gaps it changes.

    Args:
        needed_tickers (dict): Ticker -> record, every pair market.
        details (dict): Ticker -> full market_details record.
        rules (dict | None): The learned rules; None with the switch off.
        ts_pairs (list): The time-series candidate pairs.
        ladders_on (bool): The resolved same-event ladder switch (a ladder
            keeps its stated deadlines, so it is not counted).

    Returns:
        int | None: How many pair markets use a scheduled close; None with
            the switch off.
    """
    if rules is None:
        for m in needed_tickers.values():
            m.pop(_SCHEDULED_CLOSE_KEY, None)
        return None
    used = no_rule = mismatched = 0
    for ticker, m in needed_tickers.items():
        timing = market_details.timing_epochs(details.get(ticker))
        epoch = _write_scheduled_close(m, timing, rules)
        series = series_ticker(m.get("event_ticker") or "")
        if epoch is not None:
            used += 1
        elif series not in rules:
            no_rule += 1
        # Cross-module: the one test of whether a series' rule fits this market
        elif not market_details.close_rule_applies(timing, rules, series):
            mismatched += 1
    logging.info(
        "Scheduled close: %d of %d pair markets use it, %d keep their realized close "
        "(no rule for their series)", used, len(needed_tickers), no_rule)
    if mismatched:
        logging.info(
            "Scheduled close: %d pair markets of a series with a rule keep their realized "
            "close (their latest-minus-expected expiration gap is not one the rule was "
            "learned on)", mismatched)
    unusable = len(needed_tickers) - used - no_rule - mismatched
    if unusable:
        logging.info(
            "Scheduled close: %d pair markets whose series' rule fits them keep their "
            "realized close (no usable time, or the rule's answer falls before it)", unusable)
    ordered = gapped = 0
    for mA, mB, _, _ in ts_pairs:
        event = mA.get("event_ticker") or ""
        if ladders_on and event and event == (mB.get("event_ticker") or ""):
            continue
        if _SCHEDULED_CLOSE_KEY not in mA and _SCHEDULED_CLOSE_KEY not in mB:
            continue
        realized = (_parse_iso_datetime(mA.get("close_time")),
                    _parse_iso_datetime(mB.get("close_time")))
        maturity = (_maturity_close(mA), _maturity_close(mB))
        try:
            ordered += (realized[1] < realized[0]) != (maturity[1] < maturity[0])
            gapped += (abs(realized[1] - realized[0]).days
                       != abs(maturity[1] - maturity[0]).days)
        except TypeError:
            continue
    if ordered or gapped:
        logging.info(
            "Scheduled close: cross-event time-series pairs it orders differently from "
            "their realized closes: %d; whose deadline gap it changes: %d", ordered, gapped)
    return used


def _prepare_candidates(
    hist_client: Any,
    live_client,
    start_date: date,
    use_cache: bool,
    max_horizon_days: int | None,
    same_event_ladders: bool | None = None,
    *,
    fee_multipliers: dict | None = None,
    scheduled_close: bool | None = None,
    stale_quote_max_age: Any = None,
    max_volume_share: Any = None,
    buy_min_days_to_close: Any = None,
) -> _Candidates | None:
    """
    Run the half of the backtest that depends on neither the band nor k.

    The schedule and feasibility checks, the settled-market fetch, the
    prefilter, the outcome-label census, the grouping, pair extraction and
    the candlestick fetch depend only on which markets exist and when they
    traded, not on the spread band or k, so one call can feed an entry pass
    per band through _entries_for_band().

    It looks for time-series pairs only (one question at two deadlines):
    one grouping (_group_by_normalized_title) and one _extract_pairs call.

    The corpus (the settled markets the fetch returns, normally streamed off
    disk) is walked TWICE: _index_eligible_keys counts it, prefilters it,
    feeds the census and hashes each eligible record's time-series grouping
    key; _materialize_groupable then keeps only records whose key another
    shares (any other would be a single-member group, which the grouping
    drops), so every time-series group, its members, their order and every
    pair are exactly those of the whole eligible list.

    Args:
        hist_client (Any): Signed client for the historical archive/live endpoints.
        live_client: Client passed through to fetch_all_settled_markets, and
            the one each pair market's event fee override and event facts are
            read with (historical.load_event_fee_overrides,
            historical.load_event_facts).
        start_date (date): Earliest settlement date to include.
        use_cache (bool): Whether to reuse the disk-cached assembled market list.
        max_horizon_days (int | None): Optional opt-in bet-horizon cap. Not
            applied here — no pair is priced here — but carried on the result
            so every entry pass applies the cap the caller asked for. None
            applies no cap.
        same_event_ladders (bool | None): Whether two dated cumulative rungs
            of ONE event may pair. None (the default) resolves this
            module's TIME_SERIES_SAME_EVENT_LADDERS (bound from config at
            import) at call time; patching config itself is a silent no-op —
            see _extract_pairs' own entry. Handed verbatim to the
            _extract_pairs() call and stored UNRESOLVED on the result, where
            _entries_for_band() reads it for every _find_entry() call. That is
            load-bearing: the two must agree, or a pair this function proposes
            is replayed under the other rule's ordering.
        fee_multipliers (dict | None): Keyword-only. series ticker -> fee
            multiplier (historical.load_series_fee_multipliers); backtest.py
            hands in the copy it reads with the production client. None (the
            default) reads the cached copy only, with no request. Stored on
            the result, and each pair market's is written on its record
            (_LISTED_FEE_KEY), where every backtest fee reads it.
        scheduled_close (bool | None): Keyword-only. Whether to read each
            pair market's scheduled close (_maturity_close). None (the
            default) resolves THIS MODULE's BACKTEST_SCHEDULED_CLOSE at call
            time, like same_event_ladders. On, the rules are learned from the
            captures (market_details.load_close_rules), and every pair market
            whose series' rule gives a close carries it on its record
            (_SCHEDULED_CLOSE_KEY). Off, nothing is read and every record's
            key is popped.
        stale_quote_max_age (Any): Keyword-only. The stale-quote limit in
            seconds (_resolve_stale_quote_max_age): None (the default) reads
            THIS MODULE's BACKTEST_STALE_QUOTE_MAX_AGE_SECONDS at call time,
            False turns the check off, a positive number sets it. Resolved
            and checked before anything is fetched, and carried on the
            result (_Candidates.stale_quote_max_age) to every quote the
            entry passes attach.
        max_volume_share (Any): Keyword-only. The volume cap's share
            (_resolve_max_volume_share): None (the default) reads THIS
            MODULE's BACKTEST_MAX_VOLUME_SHARE at call time, False turns the
            cap off, a share in (0, 1] sets it. Resolved and checked before
            anything is fetched, and carried on the result to every quote
            the entry passes attach.
        buy_min_days_to_close (Any): Keyword-only. The "Skip if closing
            within" minimum in days (_resolve_buy_min_days_to_close): None
            (the default) reads THIS MODULE's BUY_MIN_DAYS_TO_CLOSE_DEFAULT
            at call time, False or 0 turns the rule off, 3, 7 or 14 (config's
            BUY_MIN_DAYS_TO_CLOSE_CHOICES) sets it. Resolved and checked
            before anything is fetched, and carried on the result
            (_Candidates.buy_min_days_to_close) to every entry pass.

    Returns:
        _Candidates | None: The candidate pairs (time-series, in scan
            order), their candle series, this run's
            OutcomeLabelCoverage, the corpus's provenance (None for a plain
            list corpus), and the start date / horizon / ladder flag every
            entry pass must reuse. None — the codebase's
            return-None-on-validation-failure convention — when the
            feasibility pre-check fails (no entry checkpoint in [start_date,
            today]), a "no simulation is possible in this window at all"
            signal distinct from "no pair was ever tradeable"; the fetch
            never ran on that path, so no census exists either.

    Raises:
        ValueError: Before any fetch, when SCHEDULED_RUN cannot place the
            entry checkpoints: an unresolvable zone, or a run date (from
            start_date to _SCHEDULE_CHECK_DAYS_AHEAD past today) that a clock
            change skips or repeats, or whose UTC moment is on another date or
            out of datetime's range. A configuration error, so it raises
            rather than returning None.
        KeyError: Propagates out of the candlestick-fetch pool
            (_fetch_candles_parallel) if a ticker needed by a candidate pair
            was not properly excluded by the eligibility prefilter — this is
            treated as a real defect (a market that should never have reached
            this stage), not degraded into "no price history".
        RuntimeError: Propagates out of _materialize_groupable when the
            corpus did not iterate identically on its two walks (a different
            eligible count, or a different ticker at some eligible position):
            the groupable subset is chosen by position, so continuing would
            group records chosen for a different corpus. Also propagates as
            historical.SettledCorpusError (a RuntimeError subclass) out of
            either walk over a streamed corpus whose cache file cannot be
            read, or whose complete walk yields a different record count.
        ValueError: Before any fetch, for a stale-quote limit that is not a
            positive, finite number of seconds, None or False, a volume cap
            that is not a share in (0, 1], None or False, or a "Skip if
            closing within" minimum that is not one of the choices, None or
            False.
    """

    # The stale-quote limit this run trades under, checked before any fetch
    stale_limit = _resolve_stale_quote_max_age(stale_quote_max_age)
    # ... and the volume cap
    volume_share = _resolve_max_volume_share(max_volume_share)
    # ... and the "Skip if closing within" minimum (None: off)
    buy_min_days = _resolve_buy_min_days_to_close(buy_min_days_to_close)
    # Feasibility pre-check, BEFORE any network call: if [start_date, today]
    # holds no run weekday, no trade can be entered, so skip the fetch. The
    # end is today, NOT yesterday (a market that settled early can still
    # carry a future close_time), and in UTC, not local (the local date lags
    # UTC for hours west of it): this guard must be strictly conservative.
    feasibility_end = datetime.now(UTC).date()
    # Every run date the backtest may scan must put the run's UTC moment on
    # that same UTC date, exactly once. A breach is a configuration error:
    # it raises before any fetch, never the None meaning "nothing to simulate".
    schedule_end = (date.max if (date.max - feasibility_end).days < _SCHEDULE_CHECK_DAYS_AHEAD
                    else feasibility_end + timedelta(days=_SCHEDULE_CHECK_DAYS_AHEAD))
    try:
        problems = SCHEDULED_RUN.date_problems(start_date, schedule_end)
    except (ZoneInfoNotFoundError, ValueError, OSError) as exc:
        raise ValueError(
            f"config.SCHEDULED_RUN ({SCHEDULED_RUN.label()}) cannot place the "
            f"backtest's entry checkpoints: its zone cannot be resolved "
            f"({type(exc).__name__}: {exc})"
        ) from exc
    if problems:
        raise ValueError(
            f"config.SCHEDULED_RUN ({SCHEDULED_RUN.label()}) cannot serve as the "
            f"backtest's entry checkpoint: {len(problems)} run date(s) in "
            f"[{start_date}, {schedule_end}] do not put the run at one UTC "
            f"instant on the same date, e.g. {'; '.join(problems[:3])}"
        )
    if not _monday_timestamps(start_date, feasibility_end):
        logging.warning(
            "No %s entry checkpoint (config.SCHEDULED_RUN) exists in [%s, %s] "
            "— no trade can ever be entered; skipping the fetch entirely",
            SCHEDULED_RUN.label(), start_date, feasibility_end,
        )
        # None rather than an empty _Candidates so the caller can tell "no
        # simulation is possible in this window" apart from "nothing was ever
        # tradeable". run_backtest (through _prepare_entries) and
        # run_backtest_sweep each turn it into the same empty-result shape the
        # zero-trade path already produces, so backtest.py / generate_dashboard
        # need no changes to handle this early-exit.
        #
        # No _Candidates at all, so no census either: the fetch never ran, so
        # no corpus was ever censused. _prepare_entries turns this into its
        # (None, None) pair and run_backtest_sweep into label_coverage=None,
        # which reads on the page as "not measured" — the truth, and distinct
        # from a corpus that WAS censused and held zero records.
        return None

    # Fetch all settled markets from start_date onward (uses disk cache if
    # available). The eligibility predicate below is handed to the fetch so
    # ineligible markets are dropped during assembly rather than materialized
    # and cached first — result-neutral, since both passes below would
    # discard exactly those records anyway, but it keeps peak memory and the
    # assembled cache proportional to what the backtest can actually use.
    # The cache tag names the prefilter's version and schedule; bump
    # config.SETTLED_PREFILTER_CACHE_TAG whenever _can_ever_enter changes.
    markets = fetch_all_settled_markets(
        hist_client, live_client, start_date, use_cache,
        prefilter=lambda m: _can_ever_enter(m, start_date),
        prefilter_tag=_prefilter_cache_tag(),
    )
    # What the corpus says about itself — assembly time, cache or fresh, and
    # the archive cutoff as of assembly — taken now, before `markets` is
    # released, for the dashboard header (DR-13).
    # Read by TYPE, never by attribute probing: a plain list (a test stub) has
    # no provenance, and a MagicMock would answer any attribute with nonsense.
    corpus_provenance = (
        markets.provenance if isinstance(markets, SettledCorpus) else None
    )
    # Pass 1 of the two walks the docstring describes; the corpus may be any
    # re-iterable of market dicts (a test stub's list is resident until the
    # `del markets` below). The prefilter is re-applied
    # although the fetch already applied it: it is idempotent, costs no extra
    # walk, and keeps the guarantee beside the O(n^2) pairing that needs it.
    census = _OutcomeLabelTally()
    key_index = _index_eligible_keys(markets, start_date, census)
    # What the corpus is (eligible markets, when the fetch prefiltered it) and
    # what the prefilter rejected — during assembly, as the corpus recorded
    # it, and in the re-check just run (M9)
    _log_corpus_prefilter(key_index.total, key_index.eligible, corpus_provenance)

    # Pass 2: materialize the groupable subset, in corpus order. Raises if the
    # corpus did not iterate identically twice, which would misalign the
    # positional keep flags.
    groupable = _materialize_groupable(markets, start_date, key_index)
    eligible_count = key_index.eligible
    logging.info(
        "Groupable subset: materializing %d of %d eligible markets — the rest "
        "share no grouping key with any other eligible market, so the "
        "grouping would drop them as single-member groups",
        len(groupable), eligible_count,
    )
    # Nothing below reads the corpus or the first pass's index: `groupable`
    # holds every record grouping needs, and the census has its counts. For a
    # corpus held as a list (a test stub) this is
    # what lets every eligible record that shares no key be collected BEFORE
    # the group maps are built, rather than after pair extraction; for a
    # streamed SettledCorpus it only drops a small handle.
    del markets, key_index

    # Logged BEFORE the RAM-budget warning below so the two read in causal
    # order: this line is what the fetch — or, on a cache hit, the cache load —
    # and the two passes have ALREADY cost, the groupable subset included, and
    # the warning that follows names that subset's share of it and what
    # grouping is about to add on top. Shared with the live run's memory lines
    log_peak_rss("before grouping")

    # Everything from here to the end of pair extraction is held live at once:
    # the groupable subset, the group map over it, and the candidate-pair
    # list referencing those same dicts. The subset is ALREADY resident when
    # this fires — the second pass has just materialized it — so this is a
    # budget line covering money already spent plus money about to be spent,
    # not a forecast issued ahead of the whole cost. It is keyed on the
    # GROUPABLE count, not the eligible one, because the subset is what stays
    # resident from here on: the corpus was released just above.
    #
    # A fetched corpus is never resident (a legacy settled_markets_*.json
    # cache, the one format handed over as a list, is no longer served), so
    # the groupable count is what this warning has to cover. It deliberately carries only THIS
    # run's numbers; the historical measurements live in config.py beside
    # BACKTEST_RECORD_BYTES_ESTIMATE, where a reader is prompted to keep them
    # current, rather than in a string emitted on every run (TS-07). Advisory
    # only: nothing is capped or dropped.
    if len(groupable) > BACKTEST_MARKETS_RAM_WARN:
        logging.warning(
            "%d groupable markets (of %d eligible) are materialized for "
            "grouping: their records alone are roughly %.1f GB and are already "
            "resident — the peak RSS line above covers them; grouping and pair "
            "extraction add the group maps and the pair lists on top of them",
            len(groupable), eligible_count,
            len(groupable) * BACKTEST_RECORD_BYTES_ESTIMATE / 1e9,
        )

    # Report the census of the two fields the grouping key below is built
    # from. It was COUNTED over every eligible record during pass 1 and is
    # only logged here, at the position it has always logged from. A cache
    # predating the 2026-08-14 yes_sub_title ingest fix carries subtitle=None
    # on nearly every record, which makes the time-series key collapse to the
    # pre-DR-01 strike-blind title-only form — silently, with the run's pair
    # counts, trades, return and empirical k-hat all still reported as if it
    # had grouped correctly (DR-66). Advisory: it logs and changes nothing.
    #
    # The measurement is carried out of this function (DR-66b) so the dashboard
    # can render the same caveat beside the k-hat card it recommends a
    # real-money constant from. It is scalars only (counts, fractions and one
    # verdict) with no reference to any record here, so holding it costs
    # nothing and the release of the subset below is unaffected.
    label_coverage = _report_outcome_label_coverage(census)

    # Group the groupable subset into potential time-series pairs using the
    # same key as the live scanner. Every member of every group of two or
    # more is in the subset, in its original relative order, so this map —
    # keys, members, member order and insertion order — is exactly the map
    # the whole eligible list would have produced.
    ts_groups    = _group_by_normalized_title(groupable)
    # The grouping's size, logged on EVERY run, zero included (M10). A
    # grouping with no group of two or more members reaches _extract_pairs as
    # an empty dict, and every per-candidate line there is silent at zero —
    # so without this line an empty grouping and one whose every candidate
    # was refused would read the same ("Potential pairs: 0 ..." and nothing
    # else), absence of a warning being the only signal (DR-66). Linear in
    # the number of groups; the groupable-subset line above counts the
    # markets that share a key, this one what those keys actually grouped.
    logging.info(
        "Groups of two or more markets: %d time-series (%d markets) — pairs "
        "form only inside a group",
        len(ts_groups), sum(len(v) for v in ts_groups.values()),
    )
    # Each series' fee multiplier, carried on the result and filed onto each
    # pair market's record below (with its event's override), where _find_entry,
    # the Kelly gate, the live sizer and every sale and trim fee read it
    if fee_multipliers is None:
        fee_multipliers = load_series_fee_multipliers(None)
    # The scheduled-close switch; on, the rules learned per series
    scheduled_on = bool(BACKTEST_SCHEDULED_CLOSE if scheduled_close is None
                        else scheduled_close)
    close_rules = market_details.load_close_rules(hist_client) if scheduled_on else {}
    # The ladder flag is passed on unresolved; the call resolves it at call
    # time, as every later _find_entry call does
    ts_pairs     = _extract_pairs(ts_groups, same_event_ladders=same_event_ladders)
    # Release the group map AND the groupable subset together, before the
    # candlestick pool spawns CANDLESTICK_FETCH_MAX_WORKERS threads rather than
    # at function exit. Nothing below reads either — the pair list carries the
    # market dicts it needs. Dropping the group map alone frees no record
    # dicts at all: `groupable` still references every one of them, so both
    # names have to go for the groupable records that landed in no candidate
    # pair to become collectable. (The corpus itself was released right after
    # the second pass, above.)
    #
    # This lowers RESIDENCY across the candlestick fetch and every later
    # _find_entry sweep (_entries_for_band). It does NOT lower the run's peak
    # RSS, which is a high-water mark already reached by the time this
    # statement runs.
    del ts_groups, groupable
    # Log the memory grouping and pair extraction have cost so far
    log_peak_rss("after pair extraction")

    logging.info("Potential pairs: %d time-series", len(ts_pairs))

    # Collect only the tickers that actually appear in a potential pair to avoid
    # fetching candlesticks for thousands of unrelated markets
    needed_tickers: dict[str, dict] = {}
    for mA, mB, _, _ in ts_pairs:
        needed_tickers[mA["ticker"]] = mA
        needed_tickers[mB["ticker"]] = mB
    # Each pair market's series' listed fee multiplier, written on its record
    # (only when not 1.0, so a market listing none is the record it always
    # was): every later fee on the market reads it there
    # (_charged_fee_multiplier), in this process and in a Sell worker's
    pair_markets = [m for mA, mB, _, _ in ts_pairs for m in (mA, mB)]
    # Cross-module: each pair market's event's fee override (cached; one
    # read-only GET per new event), the events of reduced series first, since
    # an override there can raise the fee back; an event not read is unknown
    fee_overrides = load_event_fee_overrides(
        live_client, {m.get("event_ticker") for m in pair_markets},
        first={m.get("event_ticker") for m in pair_markets
               if _fee_multiplier_of(m, fee_multipliers) != 1.0})
    listed_by_ticker: dict[str, float] = {}
    for m in pair_markets:
        # Cross-module: the event's override, else the series'; an override not
        # known is the full fee (scanner.listed_fee_multiplier)
        listed = listed_fee_multiplier(
            _fee_multiplier_of(m, fee_multipliers),
            fee_overrides.get(m.get("event_ticker"), EVENT_FEE_OVERRIDE_UNKNOWN))
        if listed != 1.0:
            m[_LISTED_FEE_KEY] = listed
        else:
            # A record reused from an earlier call never keeps a stale reduced key
            m.pop(_LISTED_FEE_KEY, None)
        listed_by_ticker[m["ticker"]] = listed
    listed_multipliers = list(listed_by_ticker.values())
    # Cross-module: one line naming the pair markets whose series lists a fee
    # multiplier that is not confirmed, so is charged in full (silent at zero)
    unconfirmed = unconfirmed_fee_multipliers_text(listed_multipliers)
    if unconfirmed is not None:
        logging.info(unconfirmed)

    logging.info("Fetching candlesticks for %d markets (cached per ticker)...", len(needed_tickers))

    # Fetch hourly candlestick price series for all needed tickers, in parallel
    # across tickers — one independent read-only GET each, cached per ticker so
    # a second run is much faster. Sequentially this loop dominated the whole
    # backtest (~4.3 tickers/sec live-measured).
    # The archive cutoff the corpus was assembled (or extended) under routes
    # each ticker to the endpoint that holds its candles; None (a corpus with
    # no recorded cutoff) asks the archive first and the live API on a 404
    cutoff = None if corpus_provenance is None else corpus_provenance.archive_cutoff
    # The candle worker also checks each ticker's full record (the order of each
    # hour's open, high, low and close); the failures come back through here
    candle_failures: dict = {}
    candle_anomalies: dict = {}
    candles_by_ticker = _fetch_candles_parallel(
        hist_client, needed_tickers, start_date, use_cache,
        cutoff_ts=None if cutoff is None else int(cutoff.timestamp()),
        check_out=candle_failures, anomaly_out=candle_anomalies,
    )

    logging.info("Candlestick fetch complete.")

    # Side data for the pair markets: the full record of each (numbers, strikes,
    # rules text), then each market's trades, read market by market, checked
    # against the details and the candles and dropped. Reported only
    full_stats: dict = {}
    details = market_details.load_market_details(
        hist_client, list(needed_tickers), full=frozenset(needed_tickers),
        stats_out=full_stats)
    trades_cutoff = None if hist_client is None else market_details.read_trades_cutoff(hist_client)
    trade_summaries = _audit_pair_markets(
        hist_client, needed_tickers, details, candles_by_ticker, trades_cutoff)
    integrity, anomaly_markets, anomaly_hours = _log_extra_data(
        full_stats, len(needed_tickers), trade_summaries, candle_failures, candle_anomalies)
    # Log the memory the candles and the side data have added
    log_peak_rss("after the side-data loads")

    # Each pair market's scheduled close on its record, or none (switch off,
    # no rule, no usable time): what _maturity_close reads from here on
    scheduled_markets = _apply_scheduled_closes(
        needed_tickers, details, close_rules if scheduled_on else None, ts_pairs,
        TIME_SERIES_SAME_EVENT_LADDERS if same_event_ladders is None
        else same_event_ladders)

    # Report only: what the pair markets' full records and their events say
    # against the wording rules pairing went by. Cross-module: each event's
    # settlement sources and mutually_exclusive flag (cached; one read-only
    # GET per new event), of which the ladder check reads the flag
    facts = load_event_facts(live_client, {m.get("event_ticker") for m in pair_markets})
    extra_data_report = ExtraDataReport(
        **_report_pair_facts(ts_pairs, details, facts),
        integrity_failures=integrity, anomaly_markets=anomaly_markets,
        anomaly_hours=anomaly_hours, pair_markets=len(needed_tickers),
        scheduled_close_markets=scheduled_markets)

    # Every pair, labelled with its type, in scan order — the order every
    # entry pass walks and therefore the order of _prepare_entries' output.
    all_pairs = [(p, "time_series") for p in ts_pairs]

    # The ladder flag is stored exactly as received (None included): every
    # entry pass hands _find_entry the same argument _extract_pairs was handed
    # above, which resolves the same module name at call time as long as it is
    # not rebound between the halves (DR-73c; see _Candidates).
    return _Candidates(
        all_pairs=all_pairs,
        candles_by_ticker=candles_by_ticker,
        label_coverage=label_coverage,
        start_date=start_date,
        max_horizon_days=max_horizon_days,
        same_event_ladders=same_event_ladders,
        corpus_provenance=corpus_provenance,
        details=details,
        trade_summaries=trade_summaries,
        candle_failures=candle_failures,
        fee_multipliers=fee_multipliers,
        scheduled_close=scheduled_on,
        close_rules=close_rules,
        stale_quote_max_age=stale_limit,
        max_volume_share=volume_share,
        extra_data_report=extra_data_report,
        buy_min_days_to_close=buy_min_days,
    )


def _exact_label(value: float, spec: str) -> str:
    """
    Format a float with a short spec, falling back to repr when that is lossy.

    The completion lines of one sweep must have unique prefixes (TS-21), and
    a prefix names the k and the band — so two DIFFERENT values must never
    print alike. A fixed spec alone cannot promise that: "%g" prints both 0.3
    and 0.3000001 as "0.3", and "%.3f" prints both 0.75 and 0.7500001 as
    "0.750", so an off-grid override within a rounding of a grid member (or
    one carrying float noise, 0.1 + 0.2) would repeat that member's prefix at
    every point it shares. The short form is kept whenever it reads back as
    exactly the value — every grid member does, so the familiar "0.3-0.6" and
    "k=0.750" are unchanged — and repr, the shortest string that round-trips,
    is used otherwise. The mapping is therefore injective: two strings are
    equal only if the floats they came from are.

    Args:
        value (float): The number to render.
        spec (str): The preferred format spec, e.g. "g" or ".3f".

    Returns:
        str: format(value, spec) when float() of it equals value, else
            repr(value).
    """
    short = format(value, spec)
    return short if float(short) == value else repr(value)


def _band_label(band: tuple[float, float]) -> str:
    """
    Render a resolved spread band as "floor-ceiling" (log lines, the dashboard's tier-off labels).

    One definition, so the Phase-1 announcement of a band sweep and the
    completion line of every simulation at that band spell it identically —
    a reader can match them by text. dashboard.py labels a band's
    tier-floors-off view with it too (that run was gated on its floor alone,
    so the page's own "max(tier,<floor>)" would misname it), so the page and
    the log name that run alike. Each bound is formatted with :g, which
    drops trailing zeros, so the default band reads "0-1" and the plan's
    30-60% band "0.3-0.6" — unless :g would lose precision, when the bound is
    printed exactly (_exact_label), so a primary band of (0.3000001, 0.6) is
    never announced or labelled as the grid band "0.3-0.6".

    Args:
        band (tuple[float, float]): A (floor, ceiling) already resolved by
            config.time_series_spread_band.

    Returns:
        str: "<floor>-<ceiling>" — distinct for every distinct band.
    """
    lo, hi = band
    return f"{_exact_label(lo, 'g')}-{_exact_label(hi, 'g')}"


# _sweep_from_candidates' default for live: read the saved live defaults there
# (a direct caller); None is a read run_backtest_sweep took that found none
# usable.
_LIVE_NOT_READ = object()


def _live_settings_for_report() -> LiveSettings | None:
    """
    Read the saved live defaults for this run's report and per-category k's cap, failing soft.

    The backtest's own points size at this module's own k and per-trade cap
    (config.py's, bound by value), never the saved defaults'; for them this
    read is reporting only. Per-category k's four runs alone
    (_category_k_results, with category_k_sweep) size at the per-trade cap
    read here (CategoryKResults.size_cap). With none saved it logs one INFO
    line, and with a refused file one WARNING, instead of aborting the run.

    Returns:
        LiveSettings | None: The saved defaults; None when none are saved or
            the saved file is refused.
    """
    try:
        # The file a live run starts from (config.LIVE_DEFAULTS_FILE)
        return live_defaults()
    except LiveDefaultsMissing:
        logging.info("No live defaults are saved, so live runs refuse to start — the "
                     "live rule is not recorded on this run's report")
        return None
    except LiveDefaultsError as e:
        logging.warning("The saved live defaults are refused (%s) — the live rule is "
                        "not recorded on this run's report", e)
        return None


def _live_rule_fields(live: LiveSettings | None) -> dict:
    """
    Name the BacktestSweep keywords that record the saved live defaults.

    Both production BacktestSweep constructions spread this, so the fourteen
    fields (one per live toggle, and where the defaults were read) are
    recorded together from one read or not at all.

    Args:
        live (LiveSettings | None): _live_settings_for_report()'s result.

    Returns:
        dict: The fourteen live_* keywords from live; {} when live is None.
    """
    if live is None:
        return {}
    return {"live_tier_floors": live.tier_floors, "live_spread_band": live.spread_band,
            "live_exclude_categories": live.exclude_categories, "live_exclude_tags": live.exclude_tags,
            "live_origin": live.origin, "live_interval_discount": live.interval_discount,
            "live_size_cap": live.size_cap,
            "live_rebalance": live.rebalance, "live_min_price_move": live.min_price_move,
            "live_rebalance_min_days_to_maturity": live.rebalance_min_days_to_maturity,
            "live_sell_at": live.sell_at, "live_sell_min_days": live.sell_min_days,
            "live_buy_min_days_to_close": live.buy_min_days_to_close,
            "live_category_k": live.category_k}


# The label a recorded live rule is named with, in the log line and page header
_LIVE_RULE_LABEL = "saved live defaults"
# The line and header when the run recorded none
_LIVE_RULE_NONE = ("none recorded — no usable live defaults were saved when this run "
                   "started, and live runs refuse to start without them")


def _live_sizing_note(sweep: BacktestSweep) -> str:
    """
    State how the saved defaults size (their k and cap, or their per-category table) when it differs from this run's primary.

    A backtest's own points size at config.py's k and cap (this module's
    by-value bindings), not the saved defaults', so its primary scenario can
    hold the live rule's band but not its sizing. The page adds where its filter bar
    shows the live sizing (dashboard._live_rule_html); the log line cannot
    know. When the saved defaults hold a per-category k table, a live run
    sizes each pair at its own k from that table and never at the saved k,
    so the note names the table by its digest (as the "Live settings:" line
    does) and says the saved k is unused, then the saved per-trade cap when
    the primary capped at another.

    Args:
        sweep (BacktestSweep): The run's sweep.

    Returns:
        str: A "; ..." clause, or "" when a value is unrecorded or both
            agree. Never "" when the saved defaults hold a table.

    Raises:
        Nothing. It only formats values the sweep already holds.
    """
    if sweep.live_category_k is not None:
        note = (f"; live runs size each pair from the saved per-category table "
                f"{sweep.live_category_k.digest}; its k is unused")
        caps = (sweep.live_size_cap, sweep.primary.size_cap)
        if None not in caps and caps[0] != caps[1]:
            note += (f", and the live defaults cap each trade at {_cap_text(caps[0], 'no cap')}, "
                     f"where this run's primary capped it at {_cap_text(caps[1], 'no cap')}")
        return note
    live = (sweep.live_interval_discount, sweep.live_size_cap)
    run = (sweep.primary.k, sweep.primary.size_cap)
    if None in live or None in run or live == run:
        return ""

    def sizing(k: float, cap: float) -> str:
        """
        Name one k and per-trade cap as the note words them.

        Args:
            k (float): An interval discount, printed exactly.
            cap (float): A per-trade cap as a fraction; 1.0 reads
                "100% (no cap)".

        Returns:
            str: "k X and per-trade cap Y".

        Raises:
            Nothing.
        """
        return f"k {_exact_number(k)} and per-trade cap {_cap_text(cap, 'no cap')}"

    return (f"; the live defaults size at {sizing(*live)}, where this run's primary sized "
            f"at {sizing(*run)}")


def _live_rebalance_note(sweep: BacktestSweep) -> str:
    """
    Say when the saved live defaults rebalance held pairs and this run's headline figures do not.

    Rebalancing adds to the pairs the account holds and sells part of one
    grown past its Kelly size (a Kelly trim). The backtest's own simulations
    (its primary scenario and every scenario it runs) do neither; only the
    dashboard's Rebalance view does, simulated when the page is built. So
    when the saved live defaults rebalance, the live-rule line ends with
    this clause, saying the primary differs from live there. A live run
    holds back its add-ons and its Kelly trims alike until the saved minimum
    price movement is reached, and while the position's later market is
    nearer its close than the saved "Rebalance until" days, so the clause
    names the minimum and the days limit for both.
    _live_rule_line and dashboard._live_rule_html add it to the line.

    Args:
        sweep (BacktestSweep): The run's sweep.

    Returns:
        str: "; the live defaults rebalance held pairs (only after a 10c
            price move, until 7 days before maturity), which this run's
            primary does not" (the parenthesis only with a minimum price
            movement or a days limit, naming each one set), or "" when
            live_rebalance is not True (off, or not recorded).
    """
    if sweep.live_rebalance is not True:
        return ""
    move = sweep.live_min_price_move
    days = sweep.live_rebalance_min_days_to_maturity
    # _move_label reads " only after a 10c price move"; _until_label, in the
    # live "Live settings:" line's words, ", until 7 days before maturity"
    parts = ([] if move is None else [_move_label(move).strip()]) + (
        [] if days is None else [_until_label(days).removeprefix(", ")])
    after = f" ({', '.join(parts)})" if parts else ""
    return (f"; the live defaults rebalance held pairs{after}, which this run's primary "
            "does not")


def _live_sell_note(sweep: BacktestSweep) -> str:
    """
    Say when the saved live defaults sell held positions and this run's headline figures do not.

    _live_rule_line and dashboard._live_rule_html add it to the live-rule line.

    Args:
        sweep (BacktestSweep): The run's sweep.

    Returns:
        str: "; the live defaults sell at 85% of potential profit (at least 3
            days before maturity), which this run's primary does not" (the
            parenthesis only with a minimum), or "" when live_sell_at is None.
    """
    level = sweep.live_sell_at
    if level is None:
        return ""
    days = sweep.live_sell_min_days
    after = ("" if days is None else
             f" (at least {days} day{'' if days == 1 else 's'} before maturity)")
    return (f"; the live defaults sell at {_cap_percent(level)}% of potential profit{after}, "
            "which this run's primary does not")


def _live_filter_text(exclude_categories: tuple[str, ...] | None,
                      exclude_tags: tuple[str, ...] | None) -> str:
    """
    Name a recorded category/tag filter as config.describe_trade_filter does.

    Same words from the two recorded fields, through config._names_text (pinned
    equal by tests/test_backtester.py::TestLiveRuleLine).

    Args:
        exclude_categories (tuple[str, ...] | None):
            BacktestSweep.live_exclude_categories.
        exclude_tags (tuple[str, ...] | None): BacktestSweep.live_exclude_tags.

    Returns:
        str: e.g. "exclude categories Politics, Sports; exclude tags none".
    """
    return (f"exclude categories {_names_text(exclude_categories)}; "
            f"exclude tags {_names_text(exclude_tags)}")


# _LiveRuleView.where: this run's primary scenario holds the saved live
# defaults' time-series rule, another cell of its grid does, or none does.
_LIVE_RULE_PRIMARY = "primary"
_LIVE_RULE_GRID = "grid"
_LIVE_RULE_NOT_SIMULATED = "not simulated"


@dataclass(frozen=True)
class _LiveRuleView:
    """
    Where a run's own grid holds the saved live defaults' time-series rule.

    Attributes:
        where (str): One of the three _LIVE_RULE_* constants.
        tier_floors (bool): The holding cell's Tier floors setting: the live
            one, except True where no tier binds (its on and off cells are one).
    """
    where: str
    tier_floors: bool


def _live_rule_view(sweep: BacktestSweep) -> _LiveRuleView | None:
    """
    Say where a run's own grid holds the saved live defaults' time-series rule.

    The one definition, shared by _live_rule_line and dashboard._live_rule_html
    and judged only on what the sweep RECORDED: the primary scenario when its
    band is the live band and the live tiers are on or never bind there; another
    cell when the live band was simulated and, tier-off at a binding band, the
    tier-off family covers every binding band (dashboard._tier_off_binds).

    Args:
        sweep (BacktestSweep): The run's sweep.

    Returns:
        _LiveRuleView | None: The verdict; None when no live rule is recorded.
    """
    tier_floors, band = sweep.live_tier_floors, sweep.live_spread_band
    if tier_floors is None or band is None:
        return None
    shown_on = bool(tier_floors) or not _tier_floors_bind(band)
    if shown_on and band == sweep.primary.spread_band:
        return _LiveRuleView(_LIVE_RULE_PRIMARY, True)
    bands = sweep.calibrations_by_band
    if band not in bands:
        reachable = False
    elif shown_on:
        reachable = True
    else:
        reachable = bool(sweep.tier_off_scenarios) and all(
            b is not None and (b in sweep.tier_off_calibrations_by_band
                               or not _tier_floors_bind(b))
            for b in bands)
    return _LiveRuleView(_LIVE_RULE_GRID if reachable else _LIVE_RULE_NOT_SIMULATED,
                         shown_on)


def _live_rule_ladder_note(sweep: BacktestSweep) -> str:
    """
    Qualify a live-rule verdict whose run departs from config.py's ladder switch.

    Which pairs exist is the ladder switch's (DR-73), not the entry rule's.

    Args:
        sweep (BacktestSweep): The run's sweep.

    Returns:
        str: A "; ..." clause, or "" when the two agree or either is unrecorded.
    """
    run, configured = sweep.same_event_ladders, sweep.config_same_event_ladders
    if run is None or configured is None or bool(run) == bool(configured):
        return ""
    return (f"; this run's same-event ladders are {'on' if run else 'off'} and "
            f"config.py's {'on' if configured else 'off'}, so its pairs are not the "
            "live bot's")


def _live_rule_line(sweep: BacktestSweep) -> str:
    """
    Word the "Live time-series rule (saved live defaults): ..." log line from a built sweep.

    Always a line, so a report never silently omits the live rule: with none
    recorded it says so (_LIVE_RULE_NONE). A recorded rule's line reads
    "<rule>[; category/tag filter (...)] — <where>", then, in this order,
    [; <filter-bar clause>] for a saved category/tag filter (what the
    filter bar's Exclude categories and Exclude tags menus tick to show it:
    the categories it excludes and any other in which it keeps no pair, and
    the tags it leaves out of each category it keeps only in part; the page's
    own Live rule line names the boxes), [; <ladder note>] when the run's
    ladder switch departs from config.py's, _live_sizing_note when the saved
    defaults size differently from this run's primary (always when they hold
    a per-category k table, which it names), then
    _live_rebalance_note and _live_sell_note when they rebalance held pairs
    or sell. A rule this run did not simulate has no filter-bar clause or
    ladder note.

    Args:
        sweep (BacktestSweep): The run's sweep.

    Returns:
        str: The line.
    """
    view = _live_rule_view(sweep)
    if view is None:
        return f"Live time-series rule: {_LIVE_RULE_NONE}"
    prefix = f"Live time-series rule ({_LIVE_RULE_LABEL}): "
    rule = describe_time_series_rule(sweep.live_tier_floors, sweep.live_spread_band)
    excluded, tags = sweep.live_exclude_categories, sweep.live_exclude_tags
    filtered = excluded is not None or tags is not None
    if filtered:
        rule += f"; category/tag filter ({_live_filter_text(excluded, tags)})"
    if view.where == _LIVE_RULE_NOT_SIMULATED:
        return (f"{prefix}{rule} — not simulated by this run{_live_sizing_note(sweep)}"
                f"{_live_rebalance_note(sweep)}{_live_sell_note(sweep)}")
    # Tier floors off at a band no tier binds at: the tier-on cell holds it
    never_binds = ("" if sweep.live_tier_floors or not view.tier_floors else
                   " (no tier floor binds at this band, so off and on are one rule)")
    if view.where == _LIVE_RULE_PRIMARY:
        tail = ("this run's primary scenario applies " + ("its time-series rule" if filtered
                                                          else "it") + never_binds)
        subject = "it"
    else:
        primary = sweep.primary.spread_band
        tail = (f"this run's primary scenario does not (tier floors on, band "
                f"{'not recorded' if primary is None else _band_label(primary)}); its "
                f"grid simulated the live rule as band {_band_label(sweep.live_spread_band)} "
                f"with the tier floors {'on' if view.tier_floors else 'off'}{never_binds}, "
                "which the dashboard's filter bar shows")
        subject = "that scenario"
    if filtered:
        # This line names no box: only the page knows which its menus offer, so
        # its own Live rule line names the categories to tick and the tags
        tail += ("; the dashboard's filter bar shows the live category/tag filter of "
                 f"{subject} when its Exclude categories menu ticks the categories the "
                 "filter excludes and every other category in which it keeps none of "
                 "this run's pairs and, in each category the filter keeps only in part, "
                 "its Exclude tags menu ticks the tags the filter leaves out (the page's "
                 "Live rule line names them)")
    return (f"{prefix}{rule} — {tail}{_live_rule_ladder_note(sweep)}"
            f"{_live_sizing_note(sweep)}{_live_rebalance_note(sweep)}{_live_sell_note(sweep)}")


def _tier_floors_bind(band: tuple[float, float]) -> bool:
    """
    Report whether a deadline-gap tier floor ever sits above a band's floor.

    With the tiers on, a time-series entry at this band must clear
    min_price_diff_for_gap(gap, spread_min=floor) = max(tier, floor); with
    them off, the floor alone. The two differ for some gap exactly when the
    floor is below a tier — on the shipped grid floors 0, 0.20 and 0.25 (both
    tiers at 0, the 0.30 tier alone at the other two). A band whose floor is
    at or above both tiers enters the same pairs on the same Mondays either
    way, so a tier-off sweep simulates only the binding bands again and the
    dashboard reuses the tier-on run for the rest (dashboard.py imports this
    one test to decide which bands may). Decided through
    min_price_diff_for_gap itself, over every gap _find_entry admits, so it
    cannot disagree with the rule it names.

    Args:
        band (tuple[float, float]): A (floor, ceiling) resolved by
            config.time_series_spread_band.

    Returns:
        bool: True when some gap in 0..MAX_DEADLINE_GAP_DAYS has a tier above
            the floor.
    """
    floor = band[0]
    # The one threshold helper, asked both ways at every admissible gap: the
    # tiers bind at this band exactly where the two answers differ
    return any(min_price_diff_for_gap(gap, spread_min=floor)
               != min_price_diff_for_gap(gap, spread_min=floor, tier_floors=False)
               for gap in range(MAX_DEADLINE_GAP_DAYS + 1))


def _is_ladder_pair(pair_type: str, mA: dict, mB: dict) -> bool:
    """
    Report whether a pair is a same-event deadline ladder (DR-73).

    A same-event ladder is a time-series pair whose two legs share one
    NON-EMPTY event ticker — the only same-event pair _extract_pairs ever
    proposes, and only while the ladder switch is on. A missing ticker on
    both legs ("" == "") must not read as one event: an unknown event cannot
    be shown to be one event, so emptiness fails the test. The single
    definition behind both BacktestTrade.same_event_ladder and a band sweep's
    "ladder"/"cross" populations, so a trade's label and the population it was
    simulated in can never disagree. Reporting only — nothing prices, sizes or
    settles on it.

    Args:
        pair_type (str): The record's pair type; only "time_series" can be a
            ladder.
        mA (dict): Market A's record (the earlier contract, as _find_entry
            ordered the legs).
        mB (dict): Market B's record.

    Returns:
        bool: True for a time-series pair whose legs share one non-empty
            event ticker; False otherwise, a pair of any other type included.
    """
    event_a = mA.get("event_ticker") or ""
    return (pair_type == "time_series" and bool(event_a)
            and event_a == (mB.get("event_ticker") or ""))


def _population_subsets(entries: list[dict]) -> list[tuple[str, list[dict]]]:
    """
    Split one band's entries into the band sweep's standalone time-series populations.

    The ONE definition of those subsets, read by both _sweep_from_candidates'
    eager loops (through _band_populations, tier-on and tier-off) and
    CapSweep.cell, so a size-cap cell simulates exactly the
    populations the eager scenarios did. Split on _is_ladder_pair — the rule
    each trade's same_event_ladder label follows — so a trade and the
    population it was simulated in always agree. "time_series" is ladders and
    cross-event together: the population the band and k act on. Every entry
    the backtest simulates is a time-series one, so it holds every entry.

    Args:
        entries (list[dict]): One band's entries, as entries_by_band holds
            them.

    Returns:
        list[tuple[str, list[dict]]]: ("time_series", ...), ("ladder", ...),
            ("cross", ...), in that order, each subset in entry order; any
            may be empty — a caller skips an empty one rather than simulating
            an empty scenario.
    """
    ladder_flags = [_is_ladder_pair(rec["pair_type"], rec["entry"]["mA"], rec["entry"]["mB"])
                    for rec in entries]
    return [
        ("time_series", [rec for rec in entries if rec["pair_type"] == "time_series"]),
        ("ladder", [rec for rec, is_ladder in zip(entries, ladder_flags, strict=True)
                    if is_ladder]),
        ("cross", [rec for rec, is_ladder in zip(entries, ladder_flags, strict=True)
                   if rec["pair_type"] == "time_series" and not is_ladder]),
    ]


def _entries_for_band(
    candidates: _Candidates,
    spread_band: tuple[float, float] | None = None,
    *,
    tier_floors: bool = True,
    _pairs: list | None = None,
    _skips: _CloseRuleTally | None = None,
    _close_days: int | None = None,
) -> list[dict]:
    """
    Locate each candidate pair's tradeable Mondays under one spread band.

    The Pass-1a sweep: one _find_entry() call per time-series pair in
    candidates.all_pairs (or in _pairs, when given), in scan order.
    _find_entry applies price,
    deadline and band thresholds only — it holds no probability model — so
    the result is identical at every interval discount; only the band (and
    the backtest-only tier_floors switch) can change it.

    The backtest simulates time-series pairs only. A pair labelled with any
    other type is refused before _find_entry is called: it produces no entry,
    and one WARNING per call names how many were refused, with up to
    INTEGRITY_MAX_EXAMPLES example ticker pairs. _prepare_candidates labels
    every pair it finds "time_series", so only a list a caller builds by hand
    can trip it.

    The start date, the bet-horizon cap and the ladder flag are read FROM
    candidates, never taken as arguments: they must be the values pair
    extraction and the candle fetch used, and a second copy passed here could
    disagree with them (for the ladder flag, that is the DR-73c inversion —
    a ladder admitted on stated deadlines and then entered on close_time).
    The run's "Skip if closing within" minimum is read from candidates too
    (buy_min_days_to_close, resolved once per run), so every pass of a run
    applies the one value the run resolved, unless _close_days names another
    of the menu's choices for this pass alone (the other choices'
    entries, _sweep_from_candidates' close_sweep, and per-category k's own
    scan there, at "off" as config.CATEGORY_K_FIXED_TOGGLES holds it, when
    no family already holds its entries). With the rule on, each
    market's close for it is worked out once per pass (a dict handed to
    every _find_entry call), not once per pair.
    The flag is carried UNRESOLVED, so this pass hands _find_entry the same
    ARGUMENT _extract_pairs was handed; when that argument is None each of
    them resolves this module's TIME_SERIES_SAME_EVENT_LADDERS at its own
    call time, and the two agree only if that name is not rebound between
    _prepare_candidates and this pass (see _Candidates).

    spread_band is validated up front, through config.time_series_spread_band,
    before any pair is scanned, so a pass that happens to scan no pair still
    refuses a band that could never apply rather than returning [] for it.

    Args:
        candidates (_Candidates): _prepare_candidates() output.
        spread_band (tuple[float, float] | None): BACKTEST-only (floor,
            ceiling) band on the time-series spread pB − pA, handed verbatim
            to every _find_entry() call. None (the default) resolves
            config.BACKTEST_DEFAULT_SPREAD_BAND there — (0.0, 1.0), no band.
        tier_floors (bool): Keyword-only, BACKTEST-only; handed to every
            _find_entry() call. False enters time-series pairs at the band
            floor alone, the deadline-gap tier not applied (the tier-off
            family of _sweep_from_candidates); True (the default) is the live
            rule.
        _pairs (list | None): PRIVATE, keyword-only. The
            [((mA, mB, canon, group_key), pair_type), ...] items to scan in
            place of candidates.all_pairs — in practice a subsequence of it,
            in its order, so the result keeps the full scan's order. None (the
            default, and what every caller but _sweep_from_candidates passes)
            scans candidates.all_pairs. It only ever NARROWS which pairs are
            looked at; the caller owns the proof that no pair it leaves out
            could have produced an entry at this band (see
            _sweep_from_candidates' no-band pre-pass). candidates.all_pairs
            itself is never mutated.
        _skips (_CloseRuleTally | None): PRIVATE, keyword-only. A tally every
            _find_entry call of this pass adds what "Skip if closing within"
            removed to, for the run log; None (the default) counts nothing.
            _prepare_entries and _sweep_from_candidates hand one to the
            run's own pass only, and only with the rule on.
        _close_days (int | None): PRIVATE, keyword-only. A "Skip if closing
            within" choice of the menu (config.BUY_MIN_DAYS_TO_CLOSE_CHOICES)
            to apply in this pass instead of the run's own: its days, or 0
            for off. None (the default, and what every caller but
            _sweep_from_candidates' other choices and per-category k's own
            scan passes) applies the run's own minimum,
            candidates.buy_min_days_to_close. Pair extraction
            and the candle fetch are never redone for a choice: they read
            nothing of the rule.

    Returns:
        list[dict]: One record per time-series pair that produced an entry,
            in scan order, each shaped {"pair_type": "time_series", "canon":
            str, "group_key": object, "entry": dict} where "entry" is
            _find_entry()'s return dict (which already carries the
            possibly-swapped mA/mB). Empty when no pair was ever tradeable
            under this band.

    Raises:
        ValueError: From config.time_series_spread_band, if spread_band does
            not unpack to exactly two values or does not satisfy
            0 <= floor < ceiling <= 1.
        TypeError: From config.time_series_spread_band, if spread_band is not
            iterable or an element cannot be compared with a float.
    """
    # Validation only — the resolved value is discarded and spread_band is
    # handed to _find_entry verbatim, which resolves it again per call. config
    # owns both the default and the rule (time_series_spread_band).
    time_series_spread_band(spread_band)

    # "Skip if closing within" for this pass: the run's own minimum, or the
    # choice the caller named (0 is off, which _find_entry reads as None)
    min_days = (candidates.buy_min_days_to_close if _close_days is None
                else _close_days or None)
    # Each market's close for the rule, worked out at most once in this pass
    # (filled by _find_entry, only with the rule on)
    closes: dict = {}
    raw_entries: list[dict] = []
    # Pairs of any type other than time-series: refused, never scanned, and
    # named on the WARNING after the loop
    refused: list[str] = []
    scan = candidates.all_pairs if _pairs is None else _pairs
    for (mA_orig, mB_orig, canon, group_key), pair_type in scan:
        if pair_type != "time_series":
            refused.append(f"{mA_orig.get('ticker')} / {mB_orig.get('ticker')} ({pair_type!r})")
            continue
        candles_a = candidates.candles_by_ticker.get(mA_orig["ticker"], [])
        candles_b = candidates.candles_by_ticker.get(mB_orig["ticker"], [])

        # Find every Monday where this pair was tradeable at the threshold
        # prices — max_horizon_days (if set) restricts entries to checkpoints
        # close enough to the legs' close dates, and spread_band narrows the
        # time-series spread rule for this pass only
        entry = _find_entry(
            candles_a, candles_b, mA_orig, mB_orig, pair_type,
            candidates.start_date,
            max_horizon_days=candidates.max_horizon_days,
            # Same unresolved flag _extract_pairs was handed: a same-event
            # pair it proposed must be ordered and tiered by the same rule
            # that admitted it (DR-73).
            same_event_ladders=candidates.same_event_ladders,
            spread_band=spread_band,
            # Backtest-only: False drops the deadline-gap tier for this pass
            tier_floors=tier_floors,
            # "Skip if closing within": the run's one resolved minimum, or
            # this pass's choice (None: off)
            min_days_to_close=min_days,
            # What the rule removed, counted for the run log (None: not counted)
            _skips=_skips,
            # This pass's closes for the rule, each market's worked out once
            _closes=closes,
        )
        if entry is None:
            continue

        # Carry the group identity alongside the entry: _simulate_at_discount
        # reads a time-series pair's group key as its markets' question.
        # mA/mB ride inside the entry.
        raw_entries.append({
            "pair_type": pair_type,
            "canon": canon,
            "group_key": group_key,
            "entry": entry,
        })
    if refused:
        # Silent at zero; one line per call, whatever the count
        logging.warning(
            "Refused %d candidate pair(s) that are not time-series pairs before their "
            "entry pass (the backtest simulates time-series pairs only): %s%s",
            len(refused), "; ".join(refused[:INTEGRITY_MAX_EXAMPLES]),
            "" if len(refused) <= INTEGRITY_MAX_EXAMPLES else "; ...")
    return raw_entries


def _prepare_entries(
    hist_client: Any,
    live_client,
    start_date: date,
    use_cache: bool,
    max_horizon_days: int | None,
    same_event_ladders: bool | None = None,
    *,
    depth_model: DepthModel | None = None,
    fee_multipliers: dict | None = None,
    scheduled_close: bool | None = None,
    stale_quote_max_age: Any = None,
    max_volume_share: Any = None,
    buy_min_days_to_close: Any = None,
) -> tuple[list[dict] | None, OutcomeLabelCoverage | None]:
    """
    Run the half of the backtest that does not depend on the interval discount.

    It is _prepare_candidates() plus one _entries_for_band() pass at the
    DEFAULT band, config's BACKTEST_DEFAULT_SPREAD_BAND (0.0, 1.0), i.e. no
    band. None of it uses a probability model, so _simulate_at_discount()
    can be re-run at many discounts k over this one expensive pass.
    run_backtest() is its one production caller (run_backtest_sweep() runs
    one entry pass per band itself). Output pinned by
    tests/test_backtester.py::TestPrepareEntriesGolden.

    Args:
        hist_client (Any): Signed client for the historical archive/live endpoints.
        live_client: Client passed through to _prepare_candidates(), which
            fetches the settled markets and each pair market's event fee
            override and event facts with it.
        start_date (date): Earliest settlement date to include.
        use_cache (bool): Whether to reuse the disk-cached assembled market list.
        max_horizon_days (int | None): Optional opt-in bet-horizon cap mirroring
            scanner.filter_markets_within_horizon on the live path, but relative
            to each simulated checkpoint rather than real-world now: at a given
            checkpoint, a pair can only enter if the later-closing leg
            closes within max_horizon_days of THAT checkpoint. None applies no
            cap. Passed straight through to _find_entry() for each pair.
        same_event_ladders (bool | None): Whether two dated cumulative rungs
            of ONE event may pair. None (the default) resolves this
            module's TIME_SERIES_SAME_EVENT_LADDERS (bound from config at
            import) at call time; patching config itself is a silent no-op —
            see _extract_pairs' own entry. Handed
            verbatim to _prepare_candidates(), which gives it to the
            _extract_pairs() call and carries it, unresolved, to every
            _find_entry() call of the entry pass — load-bearing: the two must
            agree, or a pair this function proposes is replayed under the
            other rule's ordering.
        depth_model (DepthModel | None): Keyword-only. The depth model the
            entries' quotes carry, so their trades walk synthetic books; None
            (default) fills every trade at the top of the book.
        fee_multipliers (dict | None): Keyword-only. series ticker -> fee
            multiplier, handed straight to _prepare_candidates(); None
            (default) reads the cached copy there.
        scheduled_close (bool | None): Keyword-only. Whether to read each
            market's scheduled close where a live run reads its close, handed
            straight to _prepare_candidates(); None (default) resolves
            BACKTEST_SCHEDULED_CLOSE there, at call time.
        stale_quote_max_age (Any): Keyword-only. The stale-quote limit in
            seconds, handed straight to _prepare_candidates(); None (default)
            resolves BACKTEST_STALE_QUOTE_MAX_AGE_SECONDS there, False turns
            the check off.
        max_volume_share (Any): Keyword-only. The volume cap's share, handed
            straight to _prepare_candidates(); None (default) resolves
            BACKTEST_MAX_VOLUME_SHARE there, False turns the cap off.
        buy_min_days_to_close (Any): Keyword-only. The "Skip if closing
            within" minimum in days, handed straight to
            _prepare_candidates(); None (default) resolves
            BUY_MIN_DAYS_TO_CLOSE_DEFAULT there, False or 0 turns the rule
            off. With the rule on, the entry pass's counts of what it
            removed are logged in one line (_log_close_rule_tally).

    Returns:
        tuple[list[dict] | None, OutcomeLabelCoverage | None]: The prepared
            entries and this run's outcome-label census.

            Element 0 is one record per pair that produced an entry, in scan
            order (every one a time-series pair), each shaped
            {"pair_type": str, "canon": str, "group_key": object, "entry": dict}
            where "entry" is _find_entry()'s return dict (which already carries
            the possibly-swapped mA/mB). An empty list means no pair was ever
            tradeable. It is None — the codebase's
            return-None-on-validation-failure convention — when the
            feasibility pre-check fails, a "no simulation is possible in this
            window at all" signal distinct from "nothing entered". The
            sentinel lives on element 0: a caller that forgets to unpack
            holds a 2-tuple, which is never None, so its
            `if raw_entries is None` guard would silently go false.

            Element 1 is the OutcomeLabelCoverage the census measured over the
            eligible-market corpus — carried out so the dashboard can render
            the same caveat the log warns about — and is None on
            exactly the feasibility-short-circuit path, where the fetch never
            ran and there was no corpus to census. That is distinct from a
            censused corpus of zero records, which carries total=0.

    Raises:
        ValueError: Before any fetch, from _prepare_candidates(), when
            SCHEDULED_RUN cannot place the entry checkpoints (a configuration
            error).
        KeyError: Propagates out of the candlestick-fetch pool
            (_fetch_candles_parallel) if a ticker needed by a candidate pair
            was not properly excluded by the eligibility prefilter — this is
            treated as a real defect (a market that should never have reached
            this stage), not degraded into "no price history".
    """
    # Everything through the candlestick fetch. None means the feasibility
    # pre-check failed and nothing was fetched — so no census either.
    candidates = _prepare_candidates(
        hist_client, live_client, start_date, use_cache, max_horizon_days,
        same_event_ladders=same_event_ladders,
        fee_multipliers=fee_multipliers, scheduled_close=scheduled_close,
        stale_quote_max_age=stale_quote_max_age, max_volume_share=max_volume_share,
        buy_min_days_to_close=buy_min_days_to_close,
    )
    if candidates is None:
        return None, None

    # ── Pass 1a: locate each pair's tradeable Mondays (k-independent) ──
    # _find_entry applies price and deadline thresholds only — it holds no
    # probability model — so this sweep yields identical entries at every
    # interval discount and is run exactly once, ahead of any sizing. At the
    # default spread band (spread_band=None, which _find_entry resolves to
    # config.BACKTEST_DEFAULT_SPREAD_BAND, i.e. no band), with the tier floors
    # on, it is the tier rule alone. With "Skip if closing within" on, what
    # it removed is counted for the run log
    skips = None if candidates.buy_min_days_to_close is None else _CloseRuleTally()
    raw_entries = _entries_for_band(candidates, spread_band=None, _skips=skips)
    # The prices that value each entry's trades at market while open, taken
    # from the candles before they are released with this function's locals,
    # with the depth model their synthetic books are built from
    _attach_leg_quotes(raw_entries, candidates.candles_by_ticker, candidates.start_date,
                       depth_model, stale_max_age=candidates.stale_quote_max_age,
                       volume_share=candidates.max_volume_share)

    logging.info("Prepared %d candidate entries for sizing", len(raw_entries))
    _log_qualifying_mondays(raw_entries, None)
    if skips is not None:
        # What "Skip if closing within" removed in this, the run's one pass
        _log_close_rule_tally(skips, candidates.buy_min_days_to_close, None)
    return raw_entries, candidates.label_coverage


# Why _size_trade refused a candidate whose walked book left no size worth buying
_NO_SIZE_FITS = "no size fits"
# Why _size_trade skipped a walked candidate the cash left cannot buy one
# contract pair of (the book did not cause it, so it is counted apart)
_NO_CASH = "no cash for one contract pair"
# Why _size_trade made no trade that it would have made without the volume cap
# (counted on the volume cap's own line, never as a book's refusal)
_VOLUME_CAP = "the volume cap allows no trade"
# What _size_trade hands back beside a trade the volume cap made smaller
_VOLUME_CUT = "cut by the volume cap"


def _volume_limit(c: dict, d: date) -> int | None:
    """
    The most contract pairs the volume cap lets one candidate buy at the checkpoint on `d`.

    The lower of its two markets' caps (LegQuotes.volume_cap_at); a market
    the cap cannot read (no volume ahead, or the cap off) does not limit it.

    Args:
        c (dict): A Pass 2 candidate.
        d (date): Its checkpoint date.

    Returns:
        int | None: The limit (0: no trade); None when neither market is capped.
    """
    marks = c["marks"]
    if marks is None:
        return None
    caps = [cap for cap in (marks[0].volume_cap_at(d), marks[1].volume_cap_at(d))
            if cap is not None]
    return min(caps) if caps else None


def _capped_at(pair: CandidatePair, limit: int) -> CandidatePair:
    """
    The pair as a one-level book at its own quotes holding `limit` contract pairs.

    With no synthetic book to walk, the volume cap still bounds the trade:
    the live sizer then takes its booked path over this one level, which, at
    the same prices, sizes what the top of the book sizes whenever the limit
    does not bind (tests/test_backtester.py pins that) and no more than the
    limit when it does.

    Args:
        pair (CandidatePair): The candidate's pair at its quotes (_candidate_pair).
        limit (int): The volume cap's limit, at least 1.

    Returns:
        CandidatePair: A copy with depth_levels ((leg price A, leg price B,
            limit),) and max_contracts limit.
    """
    price_a, price_b = leg_prices(pair)
    return replace(pair, depth_levels=((price_a, price_b, float(limit)),),
                   max_contracts=int(limit))


def _cents(dollars: float) -> int:
    """
    Dollars as whole cents, rounded down, as the live sizer takes them.

    Rounded to 6 decimals first (config.leg_cash_cents' idiom), so float
    noise such as 0.29 * 100 = 28.999999999999996 never costs a cent; a real
    fraction of a cent is dropped. The same rounding reads an amount a hair
    under a whole cent (0.09999999999999998) as that cent.

    Args:
        dollars (float): An amount in dollars, at least 0 up to float noise
            (a hair below 0 reads as 0).

    Returns:
        int: Whole cents.
    """
    return math.floor(round(dollars * 100, 6))


def _debug_log(level: int, msg: str, *args: Any) -> None:
    """
    Log one of the live enrichment's lines at DEBUG, whatever its own level.

    The backtest walks many books, so scanner._enrich_pair's lines are kept
    out of the INFO log; level is the line's own level, unused.

    Args:
        level (int): The level the live run logs the line at.
        msg (str): The message format.
        *args (Any): Its arguments.
    """
    logging.debug(msg, *args)


def _candidate_pair(c: dict, held: HeldPair | None, markets: dict) -> CandidatePair:
    """
    The live sizer's CandidatePair for one Pass 2 candidate, at that Monday's quotes.

    Each market is built from its cached record by the live parser
    (scanner._market_from_dict), once per record per simulation (`markets`),
    so the live code reads each market's own close time and price grid. A
    time-series pair carries the deadline gap _find_entry tiered it on as its
    stated gap (scanner.pair_gap_days reads it), so the walk applies the same
    tier, and its mid spread at that Monday's four quotes
    (config.time_series_mid_spread), the input the live sizer's forecast
    reads, as the Kelly gate does, never at the market records' own quotes,
    which are their last ones, from when they closed. The live enrichment
    writes the mid spread again from a walked book, whose top is those
    quotes. The candle fetch clamps every NO ask into 0.01-0.99, so a YES bid
    never reads below 0.01 here. Live enrichment reads an earlier market's
    YES bid as it is, a missing one as 0, so where that bid is under a cent
    or missing, the mid spread here can sit up to 0.005 below what live
    enrichment would read off the same book, and the chance of profit up to
    k x 0.005 above it.

    The pair carries the candidate's Kalshi category (its "kalshi_category":
    the category its earlier market's series is listed under, _record_category;
    None when the simulation had no listing or the listing lacks the
    series) as CandidatePair.category, where a live run's filing puts it,
    so the live sizer reads the pair's k at it (strategy.pair_k): with
    per-category k, that day's table's cell for the category in the band of
    the mid spread above; on a single-k run, the run's k whatever it holds.

    Args:
        c (dict): A Pass 2 candidate.
        held (HeldPair | None): What an add-on adds to; None for a new pair.
        markets (dict): id(market record) -> ApiMarket, the simulation's memo.

    Returns:
        CandidatePair: Tradeable, priced at the quotes, not yet walked.
    """
    built = []
    for m in (c["mA"], c["mB"]):
        market = markets.get(id(m))
        if market is None:
            market = markets[id(m)] = _market_from_dict(m, m.get("event_title") or "")
            # Its series' listed fee multiplier (1.0 when none), which the live
            # sizer prices the leg's fee at through scanner.leg_fee_multipliers
            market._fee_multiplier = _listed_fee_multiplier(m)
        built.append(market)
    gap = c["gap_days"]
    stated = (gap if c["pair_type"] == "time_series" and type(gap) is int else None)
    # The mid spread at that Monday's quotes, which the sizer's forecast
    # reads: the one definition live enrichment also writes it with; None for
    # any other pair type (the walk refuses such a record before it is scored)
    mid = (time_series_mid_spread(c["pA"], c["nA"], c["pB"], c["nB"])
           if c["pair_type"] == "time_series" else None)
    return CandidatePair(
        market_a=built[0], market_b=built[1], pA=c["pA"], pB=c["pB"], nA=c["nA"],
        nB=c["nB"], tradeable=True, canonical_title=str(c["canon"]),
        pair_type=c["pair_type"], stated_gap_days=stated, held=held, mid_spread=mid,
        category=c.get("kalshi_category"))


def _books_for(c: dict, d: date, *, volume_cap: bool = True) -> tuple[dict, dict] | None:
    """
    Both markets' synthetic books at the candidate's checkpoint, anchored at its quotes.

    Market A's book starts at its YES ask pA and YES bid 1 - nA, market B's at
    pB and 1 - nB, so the top of each book is the candle's own prices. With
    the volume cap (LegQuotes.volume_cap_at), each market's two sides are cut
    to hold at most its cap's contracts (_cut_levels), so a trade cannot buy
    more than that from it.

    Args:
        c (dict): A Pass 2 candidate.
        d (date): Its checkpoint date.
        volume_cap (bool): Keyword-only. False leaves the books uncut (only
            the walk's count of the trades the cap cut asks).

    Returns:
        tuple[dict, dict] | None: (market A's book, market B's), or None when
            either cannot be built (no quotes, no depth model, or no volume
            data that Monday).
    """
    marks = c["marks"]
    if marks is None:
        return None
    book_a = marks[0].book_at(d, c["pA"], 1.0 - c["nA"])
    book_b = marks[1].book_at(d, c["pB"], 1.0 - c["nB"])
    if book_a is None or book_b is None:
        return None
    if not volume_cap:
        return book_a, book_b
    books = []
    for quotes, book in ((marks[0], book_a), (marks[1], book_b)):
        cap = quotes.volume_cap_at(d)
        books.append(book if cap is None else
                     {side: _cut_levels(levels, cap) for side, levels in book.items()})
    return books[0], books[1]


def _size_trade(c: dict, d: date, checkpoint_value: float, cash: float,
                settings: LiveSettings, held: HeldPair | None,
                markets: dict, *, volume_cap: bool = True) -> tuple[TradeSpec | None, str | None]:
    """
    Size one Pass 2 candidate as the live bot would.

    With a synthetic book for both markets (_books_for), the live enrichment
    (scanner._enrich_pair) prices the pair off it; then the live sizer
    (strategy.compute_trade) picks the count, on the portfolio value and the
    cash in whole cents, so a trade bets its Kelly share of the value but
    never spends more than the cash. With no book it sizes at the candle
    prices, the top of the book. With the volume cap (_volume_limit), the
    candidate is first sized as if there were none; that trade stands when
    it buys no more contract pairs than the cap allows (so where the cap
    does not bind, the result is exactly the uncapped one). Only when the
    cap binds is it sized again, over the books cut to each market's cap
    (_books_for) or, with no book, over a one-level book at its quotes
    holding the limit (_capped_at); a limit of 0 makes no trade.

    Args:
        c (dict): A Pass 2 candidate.
        d (date): Its checkpoint date.
        checkpoint_value (float): The portfolio value at the checkpoint, in dollars.
        cash (float): The cash left, in dollars.
        settings (LiveSettings): The checkpoint's settings (the simulation's
            settings_on of that day): the simulation's own on a single-k
            run, or with that day's per-category k table, from which the
            live sizer reads the pair's k.
        held (HeldPair | None): What an add-on adds to; None for a new pair.
        markets (dict): The simulation's market memo (_candidate_pair).
        volume_cap (bool): Keyword-only. False sizes as if the volume cap
            were off (only the walk's count of the trades it cut asks).

    Returns:
        tuple[TradeSpec | None, str | None]: (the spec, None); (None, why)
            when a walked book refused it (an ENRICH_* or SPREAD_* code, or
            "no size fits"), _NO_CASH when the cash left, not the book,
            cannot buy one contract pair; (None, None) when the top of the
            book had no size worth buying. Where the volume cap binds:
            (the smaller spec, _VOLUME_CUT), or (None, _VOLUME_CAP) when the
            cap leaves no trade.
    """
    pair = _candidate_pair(c, held, markets)
    value_cents, cash_cents = _cents(checkpoint_value), _cents(cash)
    limit = _volume_limit(c, d) if volume_cap else None
    if limit is not None:
        # Sized as if there were no cap; it stands when the cap does not bind
        free, why = _size_trade(c, d, checkpoint_value, cash, settings, held, markets,
                                volume_cap=False)
        if free is None or free.x <= limit:
            return free, why
        if limit < 1:
            return None, _VOLUME_CAP
    books = _books_for(c, d, volume_cap=limit is not None)
    if books is None and limit is not None:
        # No book to walk: the cap is a one-level book at the quotes
        pair = _capped_at(pair, limit)
    if books is not None:
        # The live enrichment's own step, its lines at DEBUG
        pair, refusal = _enrich_pair(pair, *books, value_cents, settings=settings,
                                     cash_cents=cash_cents, log=_debug_log)
        if not pair.tradeable:
            if limit is not None:
                # The book cut to the cap holds no trade the uncapped book had
                return None, _VOLUME_CAP
            # The cash left, not the book, cannot buy one contract pair (the
            # test behind enrichment's "cash binds" note): counted apart from
            # the book's refusals
            if refusal == ENRICH_UNAFFORDABLE and _cash_binds(
                    value_cents, max_kelly_fraction(pair.pair_type, settings), cash_cents):
                return None, _NO_CASH
            return None, refusal or ENRICH_UNPROFITABLE
    # The live sizer, quiet: its "Trade computed" lines at DEBUG
    spec = compute_trade(pair, value_cents, settings=settings, cash_cents=cash_cents, quiet=True)
    if limit is not None:
        # The cap bound: a smaller trade, or none
        return (spec, _VOLUME_CUT) if spec is not None else (None, _VOLUME_CAP)
    if spec is None:
        return None, (_NO_SIZE_FITS if books is not None else None)
    return spec, None


def _held_pair(c: dict, stake: float, trades: list[BacktestTrade],
               lone_ticker: str | None) -> HeldPair:
    """
    What an add-on adds to, as the live sizer reads it.

    compute_trade reads only its stake (stake_dollars), here the backtest's
    own: the held pair's open trades at market plus the fees paid for them,
    or a lone leg's alone.

    Args:
        c (dict): The add-on's candidate.
        stake (float): The held stake, in dollars.
        trades (list[BacktestTrade]): The held trades.
        lone_ticker (str | None): The held market of a lone leg; None for an exact pair.

    Returns:
        HeldPair: Its sides (one for a lone leg), contracts held, what they
            cost with their fees, and the stake.
    """
    sides = dict(zip((c["mA"]["ticker"], c["mB"]["ticker"]), leg_sides(c["pair_type"]),
                     strict=True))
    if lone_ticker is None:
        held = sorted(sides.items())
        cost = sum(t.total_cost + t.fees for t in trades)
    else:
        held = [(lone_ticker, sides[lone_ticker])]
        # The held leg's own contracts and fee, in each trade
        cost = 0.0
        for t in trades:
            index = 0 if t.ticker_a == lone_ticker else 1
            price = _paid_prices(t)[index]
            cost += t.n * price + fee_leg_exact(
                t.n, price, multiplier=_trade_fee_multipliers(t)[index])
    return HeldPair(sides=tuple(held), count=float(sum(t.n for t in trades)),
                    cost_dollars=cost, value_dollars=stake, fees_dollars=0.0)


def _lone_leg_records(open_legs: dict, active_tickers: set, market_a: dict,
                      market_b: dict, day: date, pair_type: str) -> list[dict] | None:
    """
    Return the open leg records a new pair would add to as a lone leg, or None.

    The backtest's twin of live's lone held leg (scanner.held_pairs): exactly
    one of the pair's two markets is held, every open trade holding it has
    had its other market pay out by `day`, and each holds the side this pair
    buys there. The other market must be held by no open trade. Anything
    else is no lone leg (None), and the pair is refused as before.

    Args:
        open_legs (dict): ticker -> open leg records (see _simulate_at_discount).
        active_tickers (set): Tickers held by an open trade.
        market_a (dict): The pair's market A.
        market_b (dict): Its market B.
        day (date): The checkpoint date.
        pair_type (str): The pair's type; scanner.leg_sides says which side
            each leg buys.

    Returns:
        list[dict] | None: The held market's open leg records, or None.
    """
    tickers = (market_a["ticker"], market_b["ticker"])
    held = [index for index, ticker in enumerate(tickers) if ticker in active_tickers]
    # Exactly one held market, which only open legs hold
    if len(held) != 1 or tickers[held[0]] not in open_legs:
        return None
    index = held[0]
    legs = open_legs[tickers[index]]
    side = leg_sides(pair_type)[index]
    # Every trade on it has had its other market pay out, and holds the side bought here
    if all(leg["partner_paid_out"] <= day < leg["paid_out"] and leg["side"] == side
           for leg in legs):
        return legs
    return None


def _trade_report_fields(c: dict, mA: dict, mB: dict, n: int) -> dict:
    """
    The report-only fields of a trade the cash walk is about to record.

    Read from what the candidate already carries: each leg's close date as
    the trade reads it against its realized close, and its quotes'
    moved time and volume ahead at the entry checkpoint. Nothing here
    decides a trade; the fields are left out of BacktestTrade's equality.

    Args:
        c (dict): The candidate (its close dates, entry date and marks).
        mA (dict): Market A's record.
        mB (dict): Market B's record.
        n (int): The contract pairs the trade buys.

    Returns:
        dict: scheduled_close_a/_b, quote_age_hours_a/_b and
            next_day_volume_share, each None when it does not apply or is not
            known.
    """
    fields: dict = {}
    for suffix, market in (("a", mA), ("b", mB)):
        used = c.get(f"close_date_{suffix}")
        realized = _parse_iso_date(market.get("close_time"))
        fields[f"scheduled_close_{suffix}"] = (
            used if used is not None and realized is not None and used != realized else None)
    marks = c.get("marks")
    day = c.get("entry_date")
    ages: tuple = (None, None)
    share = None
    if marks is not None and day is not None:
        ages = (marks[0].quote_age_at(day), marks[1].quote_age_at(day))
        volumes = [marks[0].volume_ahead_at(day), marks[1].volume_ahead_at(day)]
        if None not in volumes and min(volumes) > 0:
            share = n / min(volumes)
    fields["quote_age_hours_a"], fields["quote_age_hours_b"] = ages
    fields["next_day_volume_share"] = share
    return fields


def _simulate_at_discount(
    raw_entries: list[dict],
    start_date: date,
    initial_balance: float,
    k: float | None = None,
    spread_band: tuple[float, float] | None = None,
    population: str = "all",
    *,
    tier_floors: bool = True,
    size_cap: float | None = None,
    quiet: bool = False,
    end_date: date | None = None,
    add_to_held: bool = False,
    sell_at: float | None = None,
    sell_min_days: int | None = None,
    trim_to_kelly: bool = False,
    min_move: float | None = None,
    rebalance_min_days_to_maturity: int | None = None,
    day_tables: Any = None,
    series_categories: Mapping | None = None,
    buy_min_days_to_close: int | None = None,
) -> SweepPoint:
    """
    Choose, size and settle trades from prepared entries at one interval
    discount k (the share of the market's implied in-between chance the model
    believes), or with per-category k at each pair's own k from the day's
    table, and build the equity curve.

    Scores each entry's Mondays with the Kelly rule (the formula that sets how
    much to bet) at the top of the book, a time-series pair's chance of paying
    read from that Monday's mid spread (config.time_series_mid_spread) at the
    pair's k (config.pair_interval_discount: the run's k, or with
    per-category k that Monday's table's cell for it), as live sizing reads
    it, and a Monday whose quotes are crossed on either
    market (a YES ask below its own YES bid) skipped and counted; so is a
    Monday where a market's quote had not moved or traded within the
    stale-quote limit its quotes carry (_quote_is_fresh), which never counts
    toward the peak Kelly fraction. It drops
    pairs with no usable pay-out, then walks the Mondays in date order. Each
    trade is sized by the live
    code (_size_trade): with a depth model and volume data that Monday, the
    live enrichment walks a synthetic order book and the live sizer
    (strategy.compute_trade) picks the count; otherwise the sizer fills at
    the candle prices. Either way a trade bets a share of that Monday's
    opening portfolio value (cash plus open trades at market, _open_value)
    but never spends more than the cash left, so a trade the cash cannot
    fully buy is shrunk to fit. One config.LiveSettings per simulation, built
    from the arguments, carries to the live code k, the cap, the band, the
    tier setting and whether the run rebalances (with per-category k, each
    day's table goes into a copy of it: see day_tables below). A pair that
    cannot be taken is tried again on its next
    passing Monday. At most one time-series pair is open per ladder (one
    question at several deadlines). The Kelly check runs before the pay-out
    checks, so keep that order: the count of impossible pay-outs covers only
    pairs that passed it.

    It simulates time-series pairs only. A record whose pair_type is anything
    else is refused before it is scored: never priced, sized, recorded or
    counted anywhere, and named on one WARNING after the scoring loop (how
    many, with up to INTEGRITY_MAX_EXAMPLES example ticker pairs; DEBUG when
    quiet). Records from _entries_for_band are all time-series, so only a
    record a caller builds by hand can be refused.

    spread_band and tier_floors must be the ones the entries were found
    under: a walked book applies the live spread rule with them. population
    only labels the log lines and the returned point. size_cap changes trade
    sizes, and so which trades find cash, but never which Mondays pass the
    Kelly check or peak_kelly_fraction (CapSweep relies on this); with a
    walked book it also bounds the live search, which cap_free_from accounts
    for.

    day_tables (None, the default: a single-k run) turns on per-category k
    (DR-80). It is any object with table_on(day), the config.KTable a day
    reads (None when that day has none), and all_time, the table built from
    every candidate (_DayTables has both). Every pair is then bought, added
    to and trimmed at its own k: the cell of the day's table for its Kalshi
    category in the band of its mid spread (config.pair_interval_discount,
    the rule live runs read), never the run's k.
      * Each day's settings are the simulation's own with that day's table
        in them (settings_on: one copy of the one LiveSettings below per
        table, kept for the run), so the run sizes and trims at its own
        cap and Rebalance choice whatever table a day reads;
      * each record is filed once by the category its earlier market's
        series is listed under in series_categories (_record_category).
        The tables file each k-hat observation by the same rule on the same
        event ticker (_observation_category), so a candidate and its
        observation land in one row. The candidate carries it, and so does
        each trade it makes (BacktestTrade.kalshi_category);
      * the Kelly gate prices each Monday at that Monday's table: a Monday
        with no table, or a pair the table gives no k (no category, or a mid
        spread in no band), does not pass there, and a later Monday still
        may;
      * each step of the walk (one per candidate, or one per checkpoint
        with no candidate) reads its date's settings once (settings_on)
        and hands that one object to the live sizer (_size_trade) and to
        every Kelly trim decision (_kelly_trim) it makes; a checkpoint's
        steps all get the same object while that day's table is the same
        one. A checkpoint with no table still pays out, frees and sells,
        but buys, adds to and trims nothing.
    Per-category k holds every other choice at one value, as a live run's
    LiveSettings does (config.CATEGORY_K_FIXED_TOGGLES): the entries must
    have been found with the tier floors off, in the band 0-1 and with
    "Skip if closing within" off (buy_min_days_to_close None), and the run
    never sells at a profit level or waits for a price move, so a run given
    tables under any other rule is refused before any work. Rebalancing
    (add_to_held, trim_to_kelly and "Rebalance until") and the size cap
    stay free. With no tables every Monday, checkpoint and trim reads the
    simulation's own settings, at the run's k.

    add_to_held lets the walk add to what it still holds, as live does, each
    add-on a new trade (BacktestTrade.add_on):
      * a pair with an open trade, neither market paid out, may trade again
        the same way round;
      * once one market of an open trade has paid out, a new pair may add to
        the other (a lone leg, _lone_leg_records) on its held side, beside a
        market no open trade holds.
    An add-on is refused when its markets share no ladder label or another
    open trade holds one. It is a rebalance, so it is then held back as a
    Kelly trim is: first, with rebalance_min_days_to_maturity set, while
    what it adds to is too near maturity (see trim_to_kelly below; for a
    lone leg, its own market's close date alone, not the new market's);
    then until REBALANCE_MIN_DAYS_SINCE_TRADE
    calendar days have passed since the last trade on what it adds to (the
    pair's latest purchase, add-on or trim; for a lone leg, the latest
    purchase or trim among the trades holding that market), and, with
    min_move set, until the price has moved that far, up or down,
    since then (the pair's total price, _held_pair_move; a lone leg's own
    market's price, _lone_leg_move), each hold-back counted on a line of its
    own. An add-on with no quotes to read a move from is held back by any
    minimum. Checkpoints are a week apart, so the shipped 7 days hold no
    add-on back here. It is then sized by config.held_pair_fraction on what
    is held (open trades at market plus their fees; a lone leg alone,
    _open_leg_stake), so it never stakes more than a new pair would, and is
    skipped when that is already a full share. Neither gate reads the cap,
    which reaches an add-on only through min(pair cap, f*) (and, with a
    walked book, the live search's bound), so cap_free_from still marks the
    cap above which the walk is the same. The move behind every add-on made
    is recorded on the returned point's moves, beside the trims'. Off
    by default: no add-on state is kept and no add-on line is logged. The
    one backtest family that adds to held pairs, RebalanceSweep, always
    turns trim_to_kelly on with it; the two are separate switches here so
    each step can be tested alone.

    sell_at sells a whole position before it pays out (None, the default,
    never sells, and the walk is then unchanged):
      * a position is an open trade with every open trade joined to it by a
        market (_positions): a pair with everything added to it;
      * at every entry checkpoint from the first candidate's to the last
        pay-out — including those with no candidate (_sale_stream) — after
        that day's pay-outs and before its valuation, a position sells when
        its realized profit has stayed at or above sell_at of its potential
        profit for TAKE_PROFIT_HOLD_DAYS days in a row: at the checkpoint and
        at a daily check on each day before it, 24 hours apart
        (_hold_readings, _reached_every_day). Realized profit is what
        selling returns at that check (_position_sale_value: each market's
        contracts sold down its modeled bid ladder from the bid of the side
        held, or at that bid with no ladder, less the taker fee on the sale;
        a leg whose market has paid out, at its payout) less its cost
        (contracts plus entry fees); potential profit is its contract pairs
        at CONTRACT_PAYOUT_DOLLARS less that cost;
      * a position with no quotes, or with a market still to pay out and no
        fresh bid at the checkpoint (or no quote in the 24 hours before an
        earlier check) or too few contracts on its ladder at some check, is
        not sold at that checkpoint;
      * each of its trades exits at the sale (_sold_copy), its markets and
        ladders are freed, and its pair may be bought again at a later
        checkpoint, never at the sale's (nor may a pair touching its markets
        be bought there);
      * sell_min_days (None, the default, sets no minimum) holds back the
        sale of a position with fewer than that many days left before it
        matures — the date its last market stops trading, the latest close
        date among its trades' markets, counted in calendar days from the
        checkpoint's date (_days_left). Such a position is not even valued
        there (_far_enough is asked first). Its days left only shrink at
        later checkpoints, so it is held until it pays out — unless, with
        add_to_held, an add-on brings in a market that closes later.
    Sales come before every purchase at a checkpoint: the walk pays out the
    day's settlements (release), then sells (sell), then values the
    portfolio, then takes the day's candidates, new pairs and add-ons alike.
    So a sale's proceeds are cash for that checkpoint's trades, and every
    trade there is sized on the portfolio value after the sales.
    A checkpoint with no candidate changes nothing unless a position sells
    there, so at a level no position reaches the walk is exactly the one
    that never sells (_sale_reach). The cap still reaches the walk
    only through the sizes, so CapSweep's reuse above cap_free_from holds
    with selling on. With add_to_held as well, a
    position not sold may still be added to; one sold at a checkpoint is not.
    Every position sold is recorded as a SaleCheck on the returned point's
    sales.

    trim_to_kelly sells part of a held pair when it has grown past its Kelly
    size (False, the default, never trims):
      * at every entry checkpoint from the first candidate's to the last
        pay-out, after the day's pay-outs and any take-profit sales and
        before the valuation the day's purchases are sized on, each open
        position is checked (_kelly_trim);
      * a pair may keep min(its size cap, Kelly's share) of the portfolio
        value, each contract pair counted at what selling it returns now (the
        bids, less the sale's fee), with the chance it pays read from that
        checkpoint's fresh quotes. What is beyond that is sold, the latest
        contracts bought first, down the modeled bid ladder (at the bid
        itself, in any size, where there is no ladder); a worse price or a
        thinner ladder sells fewer, never more (config.kelly_trim_count);
      * selling is priced at the bids and buying at the asks, so the size a
        pair is sold down to sits above the size add_to_held buys up to, and
        between the two nothing trades;
      * only one exact pair is trimmed: every open trade of the position the
        same two markets the same way round, with a fresh bid on both sides
        of each market still to pay out. Once the earlier market of a
        time-series pair has paid out $0 on the side held there, what is
        left is a lone leg, trimmed the same way with that market read at
        its settlement price (_lone_leg, _fresh_bids); its price move is the
        open market's alone. Any other position with a paid-out market (the
        later market paid out first, or the earlier market's side won), a
        position holding a third market, and a
        time-series pair whose chance of paying cannot be read (a crossed
        quote, or a mid spread not above zero) are left alone;
      * the part sold is a trade record of its own, exiting at the trim
        (_split_trade, _sold_copy), and the trade it came from keeps the
        rest. A position sold whole is freed as a take-profit sale frees it.
        Either way its markets are not bought or added to at that checkpoint;
      * a pair is looked at only once REBALANCE_MIN_DAYS_SINCE_TRADE
        calendar days (this module's binding) have passed since its last
        trade: its latest purchase, add-on or trim (_last_trade_day,
        config.rebalance_rested). Checkpoints are a week apart, so a wait
        of 7 days or fewer holds no trim back here. An add-on waits the
        same way (see add_to_held above); buying a new pair never waits;
      * rebalance_min_days_to_maturity ("Rebalance until": None, the
        default, or 0 sets no minimum; 1 or 7, config.REBALANCE_MATURITY_DAYS)
        holds back, before the wait, every exact pair whose later market
        closes fewer than that many whole days after the checkpoint's date
        (for a lone leg, its own market's close date: _rebalance_days_left),
        as live rebalancing holds one back (seller._too_near_maturity), with
        config.days_left_reached, the test a take-profit sale's minimum of
        days asks too (_far_enough). A position whose close date is unknown
        is held back under any minimum. It reads dates alone, so it holds at
        any trading frequency and never reads the cap. A position held back
        is asked for no trim decision, and an add-on held back is never
        sized. The days left behind every trim and add-on made are recorded
        on the returned point's rebalance_days_left;
      * min_move (None, the default, sets no minimum) makes a trim
        wait for a price move, up or down. A held pair is looked at only
        once its total price — the ask of the side held on each of its two
        markets, added (_pair_price); for a lone leg, its open market's ask
        alone — is at least that many dollars above
        or below where it stood at the checkpoint of the last trade on the
        pair: its latest purchase or add-on, or a later trim (_price_move,
        config.price_move_reached). Short of the minimum the pair is not
        asked for a trim decision at that checkpoint. A checkpoint where it
        is held back does not move the price it is measured from. With
        add_to_held, the same minimum holds back add-ons too (see above);
        which new pairs are bought, and how every trade is sized, follow
        the same rules.
    A checkpoint with no candidate changes nothing unless a position is
    trimmed or sold there, so a run in which nothing is trimmed makes exactly
    the trades of one that cannot trim. The size cap enters each trim, so
    the returned cap_free_from also covers the largest cap any trim decision
    depended on (KellyTrim.cap_free_from); a pair the wait or the minimum
    holds back is asked for no decision, so it adds nothing there. Every
    trim made is recorded on the returned point's moves, as how far the
    pair's price had moved since the last trade on it (negative for a
    fall), beside every add-on's move.

    Args:
        raw_entries (list[dict]): Prepared entries, one record per pair.
        start_date (date): First trading date of the window.
        initial_balance (float): Starting cash in dollars.
        k (float | None): The interval discount, in (0, 1]; None means config.py's
            (this module's copy of TIME_SERIES_INTERVAL_PROB_DISCOUNT, read here
            once). With day_tables it prices and sizes no pair: it is only
            checked and stamped on the returned point as its k.
        spread_band (tuple[float, float] | None): The band the entries were found under.
        population (str): Which entries these are (e.g. "all", "time_series"); a label.
        tier_floors (bool): Keyword-only. Whether the entries were found with the tier floors.
        size_cap (float | None): Keyword-only. Per-trade cap in (0, 1] on the 5% grid;
            None for BUDGET_FRACTION.
        quiet (bool): Keyword-only. True logs this run's lines at DEBUG.
        end_date (date | None): Keyword-only. Last day of the equity curve; None for today (UTC).
        add_to_held (bool): Keyword-only. Whether a pair still held may trade again (see
            above); True puts ", adding to held pairs" in the completion line's label
            (", rebalancing" with trim_to_kelly too).
        sell_at (float | None): Keyword-only. The share of potential profit, in (0, 1],
            at which a position is sold (see above); None never sells. Set, it ends the
            completion line's label with ", selling at <percent>% of potential profit".
        sell_min_days (int | None): Keyword-only. The fewest days a position must have
            left before its last market stops trading to be sold (see above): a whole
            number of at least 1, set only with sell_at; None sets no minimum. Set, it
            adds ", at least <N> day(s) before maturity" to the label.
        trim_to_kelly (bool): Keyword-only. Whether a held pair is sold down to its
            Kelly size (see above); True ends the completion line's label with
            ", trimming to Kelly" (", rebalancing", after the cap, with add_to_held
            too).
        min_move (float | None): Keyword-only. The least move, up or down, in a
            held pair's total price, in dollars in (0, 1], before it is added to or
            looked at for a trim (see above), set only with add_to_held or
            trim_to_kelly; None sets no minimum. Set, it adds " only after a <cents>c
            price move" to the label, after ", rebalancing", ", adding to held
            pairs" or ", trimming to Kelly".
        rebalance_min_days_to_maturity (int | None): Keyword-only. "Rebalance
            until": the fewest whole days a held position's later market must
            be from its close date for the walk to add to it or trim it (see
            above): 1 or 7, set only with add_to_held or trim_to_kelly; None
            or 0 sets no minimum (0 is recorded as None). Set, it adds
            ", until <N> day(s) before maturity" to the label, after the
            minimum price move or, with none, after what it holds back.
        day_tables (Any): Keyword-only. None (default) for a single-k run;
            otherwise an object with table_on(day) -> config.KTable | None
            and all_time, the all-time table, which must not be None
            (_DayTables has both): the per-category k tables each day reads
            (see above). Set, the completion line's label names
            "per-category k (table <all_time's digest>)" in place of the k.
        series_categories (Mapping | None): Keyword-only. Kalshi's /series
            listing (historical.load_series_categories' map) each record is
            filed by (_record_category); None (default) files none. On a
            single-k run a category is only recorded on the trades.
        buy_min_days_to_close (int | None): Keyword-only. The "Skip if
            closing within" days the entries were found under (_find_entry's
            rule); None (default) is off, the only value a run given
            day_tables takes. Read only to refuse such a run.

    Returns:
        SweepPoint: The trades and daily equity curve, stamped with the resolved
            k and size cap, the band, population, tier setting, the largest
            Kelly fraction seen, whether it could add to held pairs, the
            level it sold at and its minimum of days, whether it could trim
            to Kelly and its minimum price move, the cap it is the same at
            and above (cap_free_from), when it could sell early, a SaleCheck
            per position a take-profit sale sold (sales), and, when it could
            add to or trim held pairs, the price move behind each add-on and
            trim it made (moves), its "Rebalance until" minimum and the days
            left at each add-on and trim it made (rebalance_days_left), and,
            given per-category k tables, the digest of the all-time one
            (category_k_digest). Each trade records the k it was sized at
            and its Kalshi category.

    Raises:
        ValueError: For an unknown population, a bad spread band, a bad size
            cap, a bad sell_at, a sell_min_days without sell_at or not a
            whole number of at least 1, a min_move without
            add_to_held or trim_to_kelly or not a number in (0, 1], a
            rebalance_min_days_to_maturity not an int of
            config.REBALANCE_MATURITY_DAYS, or 1 or 7 without add_to_held or
            trim_to_kelly, a k
            outside (0, 1], with sell_at, a bad TAKE_PROFIT_HOLD_DAYS, or,
            with add_to_held or trim_to_kelly, a bad
            REBALANCE_MIN_DAYS_SINCE_TRADE; and with day_tables, entries
            found under any rules but per-category k's (tier floors on, a
            band other than 0-1, a "Skip if closing within" minimum, a sell
            level or a minimum of days to sell, a minimum price move: each
            one named) or no all-time table.
        TypeError: For a spread band that is not a pair of numbers.
    """
    if population not in _SIMULATION_LABELS:
        raise ValueError(
            f"population must be one of {_SIMULATION_LABELS}, got {population!r}"
        )
    # The band the entries were found under; it goes into the live spread
    # rule (the settings below). config.time_series_spread_band owns the
    # default and the validation; resolving here (once, before the loop)
    # also means a bad band fails before any work rather than after it.
    band_lo, band_hi = time_series_spread_band(spread_band)
    # The discount actually in force, recorded on the result so no caller has
    # to re-derive it from the None sentinel.
    effective_k = TIME_SERIES_INTERVAL_PROB_DISCOUNT if k is None else k
    # The per-trade cap in force — config.BUDGET_FRACTION unless a size-cap
    # sweep asks for another — resolved and validated before any entry.
    cap = _resolve_size_cap(size_cap)
    # The share of potential profit that sells a position (None: never sell),
    # and how many days in a row a position must stay at it (read only when
    # selling, so a run that never sells never reads it)
    sell_level = _resolve_sell_at(sell_at)
    hold_days = None if sell_level is None else _resolve_hold_days()
    # ...and the fewest days before maturity a sale needs (None: no minimum)
    min_days = _resolve_sell_min_days(sell_min_days, sell_level)
    # The least price move, up or down, an add-on or a Kelly trim needs
    # (None: any), refused on a run that does neither
    min_move = _resolve_min_move(min_move, add_to_held or trim_to_kelly)
    # "Rebalance until": the fewest days to maturity an add-on or a Kelly trim
    # needs (None: any, 0 included), refused on a run that does neither
    until_days = _resolve_rebalance_until(rebalance_min_days_to_maturity,
                                          add_to_held or trim_to_kelly)
    # Days a pair must go without a trade before an add-on or a trim (read
    # only on a run that does either)
    wait_days = _resolve_rebalance_min_days() if (add_to_held or trim_to_kelly) else 0
    # The live code's settings for this simulation: its k and cap, the band
    # and tier setting the entries were found under, and whether it
    # rebalances held pairs (adds to them or trims them, as a live run with
    # rebalance on does both); validated here, before any entry is scored.
    settings = LiveSettings(
        tier_floors=tier_floors is not False, spread_band=(band_lo, band_hi),
        interval_discount=effective_k, size_cap=cap,
        exclude_categories=None, exclude_tags=None, rebalance=bool(add_to_held or trim_to_kelly))
    if day_tables is not None:
        # Per-category k holds every choice but rebalancing and the cap at
        # one value (config.CATEGORY_K_FIXED_TOGGLES), so a run given tables
        # takes entries found under those values alone: anything else is
        # refused here, before any entry is scored, each rule broken named.
        # Each rule: (this function's argument, the value per-category k
        # holds it at, the value this run resolved it to)
        fixed = CATEGORY_K_FIXED_TOGGLES
        rules = (("tier_floors", fixed["tier_floors"], tier_floors is not False),
                 ("spread_band", fixed["spread_band"], (band_lo, band_hi)),
                 ("buy_min_days_to_close", fixed["buy_min_days_to_close"],
                  buy_min_days_to_close),
                 ("sell_at", fixed["sell_at"], sell_level),
                 ("sell_min_days", fixed["sell_min_days"], min_days),
                 ("min_move", fixed["min_price_move"], min_move))
        broken = [f"{name} must be {needed!r}, got {value!r}"
                  for name, needed, value in rules if value != needed]
        if day_tables.all_time is None:
            broken.append("day_tables.all_time must be a table, got None")
        if broken:
            raise ValueError("per-category k (day_tables) takes entries found under its own "
                             "rules only: " + "; ".join(broken))

    # Per-category k: each table a day has read, with the simulation's
    # settings holding it, by the table's id. The table itself is kept
    # beside them, so no other object can take its id while the run lasts.
    # Every table the Kelly gate or the walk reads lands here, which
    # cap_free_from reads after the walk
    table_settings: dict[int, tuple[KTable, LiveSettings]] = {}

    def settings_on(day: date) -> LiveSettings | None:
        """
        The settings the simulation buys, adds to and trims at on `day`.

        On a single-k run (no day_tables), the simulation's own settings
        every day. With per-category k, the same settings with that day's
        table in them (day_tables.table_on), built the first time a table
        is read and kept for every later day that reads it, so every day
        keeps this simulation's cap, band, tier setting and Rebalance choice.

        Args:
            day (date): A Monday the Kelly gate prices, or a checkpoint of the walk.

        Returns:
            LiveSettings | None: The settings; None when that day has no
                table (nothing is bought, added to or trimmed on it).
        """
        if day_tables is None:
            return settings
        # The caller's tables (a _DayTables in the package): the one that day reads
        table = day_tables.table_on(day)
        if table is None:
            return None
        known = table_settings.get(id(table))
        if known is None:
            # The simulation's own settings with the day's table in them,
            # never settings built elsewhere (LiveSettings checks the table
            # and the values per-category k holds fixed)
            known = table_settings[id(table)] = (table, replace(settings, category_k=table))
        return known[1]

    # ── Pass 1b: score the prepared entries and keep the tradeable ones ──
    candidates = []
    # Time-series candidates that settled earlier-YES/later-NO — impossible
    # for a cumulative-deadline pair, so the grouping admitted a
    # non-cumulative one. Counted here, reported once after the loop.
    #
    # This counter is k-DEPENDENT by construction: the Kelly gate below runs
    # BEFORE the premise check, so only candidates that already passed Kelly
    # reach it. That statement order is preserved exactly as it stood before
    # this function was extracted (a test pins the resulting count in the
    # WARNING) — do not reorder the two. Counted once per pair.
    premise_violations = 0
    # Time-series Mondays the Kelly gate skipped because a market's quote was
    # crossed (its YES ask below its own YES bid), once per pair per Monday;
    # reported once after the walk
    crossed_mondays = 0
    # Mondays the Kelly gate skipped because a market's quote had not moved
    # or traded within the stale-quote limit, once per pair per Monday, and
    # that limit; reported once after the walk
    stale_mondays = 0
    stale_limit: float | None = None
    # SweepPoint.peak_kelly_fraction: the largest uncapped fraction over
    # every Monday a pair may be traded on
    peak_kelly = 0.0
    # The pair types with a candidate whose Monday can walk a synthetic book,
    # read off the candidates (never the trades the cap lets a walk reach)
    walk_types: set[str] = set()
    # Records of any pair type other than time-series, refused before they
    # are scored and named on the WARNING after the loop
    refused: list[str] = []

    for pair_id, rec in enumerate(raw_entries):
        # Group identity and the _find_entry result, exactly as recorded by
        # _entries_for_band (inside _prepare_entries, or once per band in a
        # sweep) — mA/mB inside the entry may have been swapped there so that
        # market A is the earlier contract.
        pair_type = rec["pair_type"]
        if pair_type != "time_series":
            # The backtest simulates time-series pairs only: never priced,
            # sized, recorded or counted anywhere
            refused.append(f"{rec['entry']['mA'].get('ticker')} / "
                           f"{rec['entry']['mB'].get('ticker')} ({pair_type!r})")
            continue
        canon     = rec["canon"]
        group_key = rec["group_key"]
        entry     = rec["entry"]
        # Once per record: the Kalshi category its earlier market's series is
        # listed under (the rule live runs file market A by, and the tables
        # file this record's k-hat observation by); None with no listing
        kalshi_category = _record_category(entry, series_categories)
        # Each market's quotes (what _attach_leg_quotes wrote; None for a
        # hand-built record), read here for the stale-quote check and below
        # for the trade's marks
        quotes = rec.get("leg_quotes")

        # The pair's qualifying Mondays with a positive Kelly fraction at its
        # k on each, in date order: all of them.
        passing = []
        for monday in _entry_mondays(entry):
            # Unpack this Monday — mA/mB may have been swapped inside _find_entry
            # so that market A is the earlier contract
            mA = monday["mA"]
            mB = monday["mB"]
            pA, pB, nA, nB = monday["pA"], monday["pB"], monday["nA"], monday["nB"]
            entry_date = monday["entry_date"]

            # A market whose quote has not moved or traded within the
            # stale-quote limit (_quote_is_fresh) may no longer be on the book:
            # the Monday cannot trade, so it never passes the gate (and never
            # counts toward the peak Kelly fraction); the pair tries its next
            # qualifying Monday, as for a failing Kelly fraction. Cap-independent.
            if quotes is not None:
                quotes_a, quotes_b = quotes[mA["ticker"]], quotes[mB["ticker"]]
                if not (_quote_is_fresh(quotes_a, entry_date)
                        and _quote_is_fresh(quotes_b, entry_date)):
                    stale_mondays += 1
                    stale_limit = quotes_a.stale_max_age
                    continue

            # The two legs' top-of-the-book quotes — (pA, nB): YES on A, NO on
            # B — the backtester's mirror of scanner.leg_prices; Pass 2 finds
            # the prices actually paid
            price_a, price_b = _leg_prices_for(pair_type, pA, nA, pB, nB)

            # ── Kelly fraction (sizing happens in Pass 2 against the checkpoint) ──
            # Compute the net spread on the leg prices after the continuous fee
            # approximation, each leg at this Monday's own market's fee multiplier
            mult_a, mult_b = _charged_fee_multiplier(mA), _charged_fee_multiplier(mB)
            fee_approx = fee_per_pair_approx(price_a, price_b, multiplier_a=mult_a,
                                             multiplier_b=mult_b)
            net_spread = (1.0 - price_a - price_b) - fee_approx
            # REPORTED/RANKED return on the contracts' cost (feeds
            # entry_monthly_ratio, the ranking key — see the note above
            # expected_days) — the mirror of strategy.TradeSpec.profit_ratio,
            # fee-less denominator and all.
            profit_ratio_entry = net_spread / (price_a + price_b) if net_spread > 0 else 0.0
            # Kelly's "b": the SAME numerator over the dollars actually at risk,
            # which include the fee — a losing pair loses cost + fees, not cost
            # (DR-62). A DIFFERENT quantity from profit_ratio_entry above; mirrors
            # strategy._evaluate_size's kelly_b exactly, so live and backtest admit
            # the same pairs. Do not collapse the two back together.
            kelly_b_entry = (net_spread / (price_a + price_b + fee_approx)
                             if net_spread > 0 else 0.0)

            # Probability model: the discounted market-implied in-between
            # mass at the midpoints, 1 - k * the mid spread, from
            # config.time_series_profit_prob — the single definition
            # strategy._kelly_p_at and dashboard._kelly_fraction also call, so
            # the three can never drift (called directly by name here; a test
            # pins the two-link chain run_backtest -> _simulate_at_discount ->
            # the helper). The k is the pair's own on that Monday, read below
            # through config.pair_interval_discount, the rule live sizing
            # reads: the run's k (settings.interval_discount, this function's
            # k argument or, given None as run_backtest passes, this module's
            # copy of config.py's k, effective_k above),
            # or with per-category k that Monday's table's cell for the pair.
            # A quote whose YES ask sits below its own YES bid is a crossed
            # book: live enrichment drops it, and its midpoint could let
            # Kelly pass 1 - k (config.max_kelly_fraction relies on this)
            if pA + nA < 1.0 - PRICE_EPSILON or pB + nB < 1.0 - PRICE_EPSILON:
                crossed_mondays += 1
                continue
            # The market's in-between chance at the midpoints, the input
            # live sizing reads (config.time_series_mid_spread, DR-78). On
            # these uncrossed quotes a Monday that passes the fee check
            # has a mid spread above its fee less PRICE_EPSILON, so above
            # zero: the model's zero clamp, which would read a spread at
            # or below zero as riskless, never decides a Monday here
            spread = time_series_mid_spread(pA, nA, pB, nB)
            # The pair's k on this Monday: the run's k, or with per-category k
            # that Monday's table's k for its category and band (the rule live
            # sizing reads, config.pair_interval_discount)
            monday_settings = settings_on(entry_date)
            pair_k = (None if monday_settings is None else
                      pair_interval_discount(monday_settings, kalshi_category, spread))
            if pair_k is None:
                # No table that Monday, or no category or band: not bought
                # there, and a later Monday may still pass (DR-75)
                continue
            p = time_series_profit_prob(spread, k=pair_k)
            q = 1.0 - p

            # Kelly formula: f* = p - q/b; non-positive means no positive expected
            # value once the fee is counted on the losing side too (DR-62)
            kelly_f = (p - q / kelly_b_entry) if kelly_b_entry > 0 else -1.0
            if kelly_f > 0:
                passing.append((monday, kelly_f, profit_ratio_entry))
        if not passing:
            # No qualifying Monday has positive expected value at its k
            continue
        # Any passing Monday may be the one traded
        peak_kelly = max(peak_kelly, *(kelly_f for _m, kelly_f, _ratio in passing))
        # config.pair_size_cap: the one definition live sizing caps through
        size_cap_for_pair = pair_size_cap(pair_type, cap)

        # Checked once per pair: a time-series pair's markets are the same on
        # every Monday
        mA, mB = passing[0][0]["mA"], passing[0][0]["mB"]

        # Skip pairs where the settlement result is missing or non-binary
        outcome_a = mA.get("result", "")
        outcome_b = mB.get("result", "")
        if outcome_a not in ("yes", "no") or outcome_b not in ("yes", "no"):
            continue

        # Earlier YES with later NO cannot happen for a cumulative-deadline
        # pair (YES by the earlier deadline implies YES by the later one), so
        # this pair was not one: skip it — never traded, never paid — and
        # count it for the summary WARNING after the loop. _settlement_receipt
        # would raise on this cell; excluding it here keeps that guard
        # unreachable from the pipeline.
        if pair_type == "time_series" and outcome_a == "yes" and outcome_b == "no":
            premise_violations += 1
            continue

        # Determine the exit date as the later of the two settlement timestamps.
        # Belt-and-braces: fetch_all_settled_markets only keeps records that
        # carry a settlement_ts, so a miss here should be impossible — but an
        # unparseable value must not raise out of the candidate loop, and a
        # candidate with no exit date can't be cash-simulated at all (its
        # capital would be released on an invented day), so it is skipped.
        exit_date_a = _parse_iso_date(mA.get("settlement_ts"))
        exit_date_b = _parse_iso_date(mB.get("settlement_ts"))
        if exit_date_a is None or exit_date_b is None:
            logging.debug(
                "Skipping candidate %s/%s: missing or unparseable settlement_ts",
                mA.get("ticker"), mB.get("ticker"),
            )
            continue
        exit_date   = max(exit_date_a, exit_date_b)

        # Belt-and-braces again: _find_entry already required a parseable
        # close_time on both legs to derive its scan window, so neither guard
        # can fire in practice — but a bare [...] index plus an unguarded
        # fromisoformat would turn any future data drift into a mid-run crash.
        # These are the closes a live run would have read (_maturity_close:
        # the scheduled close where one is carried, else the realized one):
        # they set the ranking's days to the later close and the trade's close
        # dates, which the sell rule counts its days to maturity from.
        close_a_d = _maturity_close(mA, as_date=True)
        close_b_d = _maturity_close(mB, as_date=True)
        if close_a_d is None or close_b_d is None:
            logging.debug(
                "Skipping candidate %s/%s: missing or unparseable close_time",
                mA.get("ticker"), mB.get("ticker"),
            )
            continue

        maturity_moved = (close_a_d != _parse_iso_date(mA.get("close_time"))
                          or close_b_d != _parse_iso_date(mB.get("close_time")))

        # Use title > subtitle > ticker as the display label for each market
        title_a = mA.get("title") or mA.get("subtitle") or mA.get("ticker", "")
        title_b = mB.get("title") or mB.get("subtitle") or mB.get("ticker", "")

        # A time-series pair's group key is its markets' question, which
        # names the ladders both markets are on
        ladders_a = _ladder_keys_dict(mA, group_key)
        ladders_b = _ladder_keys_dict(mB, group_key)

        # Each leg's prices over time (the quotes read above), in this pair's
        # A/B order; None values its trades at cost
        marks = None if quotes is None else (quotes[mA["ticker"]], quotes[mB["ticker"]])

        # One candidate per passing Monday, priced and ranked on that Monday
        for monday, kelly_f, profit_ratio_entry in passing:
            entry_date = monday["entry_date"]
            holding_days = max(1, (exit_date - entry_date).days)

            # Ranking metric: the expected return at this Monday's prices per
            # 30 days to the later close. With no scheduled close carried, a
            # paid-out market's close time is when it actually closed, which
            # can be earlier than scheduled, so this can use something not
            # known on that Monday.
            expected_days = max(1, (max(close_a_d, close_b_d) - entry_date).days)
            entry_monthly_ratio = profit_ratio_entry * 30.0 / expected_days

            # Whether this Monday can walk a synthetic book (both markets
            # have one there): decides cap_free_from after the walk
            if (marks is not None and marks[0].has_book_at(entry_date)
                    and marks[1].has_book_at(entry_date)):
                walk_types.add(pair_type)

            candidates.append({
                "pair_type": pair_type,
                "canon": canon,
                "group_key": group_key,
                "mA": mA, "mB": mB,
                "pA": monday["pA"], "pB": monday["pB"],
                "nA": monday["nA"], "nB": monday["nB"],
                "entry_date": entry_date,
                "exit_date": exit_date,
                "outcome_a": outcome_a,
                "outcome_b": outcome_b,
                "kelly_f_capped": min(size_cap_for_pair, kelly_f),
                "entry_monthly_ratio": entry_monthly_ratio,
                "holding_days": holding_days,
                "title_a": title_a,
                "title_b": title_b,
                # Per-leg dates for the dashboard's trade tables (reporting only)
                "close_date_a": close_a_d, "close_date_b": close_b_d,
                # Whether either close date is the scheduled close rather than
                # the realized one (counted per simulation, reporting only)
                "maturity_moved": maturity_moved,
                "settled_date_a": exit_date_a, "settled_date_b": exit_date_b,
                # Carried straight from _find_entry so the recorded trade
                # reports the same gap the tier was chosen from
                "gap_days": entry["gap_days"],
                # So Pass 2 opens the pair at most once (and, adding to held
                # pairs, knows which open trade a later Monday adds to)
                "pair_id": pair_id,
                "ladder_keys_a": ladders_a, "ladder_keys_b": ladders_b,
                # How Pass 2 and the equity curve value the trade while open
                "marks": marks,
                # The Kalshi category the pair is filed under (_record_category):
                # the live sizer reads its k by it, and the trade records it
                "kalshi_category": kalshi_category,
            })

    if refused:
        # Silent at zero. Records from _entries_for_band are all time-series,
        # so only a hand-built record lands here; a quiet re-run (a size-cap
        # cell) repeats the primary-cap run's count, so it goes to DEBUG
        logging.log(
            logging.DEBUG if quiet else logging.WARNING,
            "Refused %d entry record(s) that are not time-series pairs; nothing was "
            "priced, sized or recorded for them (the backtest simulates time-series "
            "pairs only): %s%s",
            len(refused), "; ".join(refused[:INTEGRITY_MAX_EXAMPLES]),
            "" if len(refused) <= INTEGRITY_MAX_EXAMPLES else "; ...")

    if premise_violations:
        # Summary-warning idiom (silent at zero). This used to be the ONLY
        # signal that the grouping had admitted a non-cumulative pair; since
        # _extract_pairs screens both legs' wording, it is defence in depth
        # behind that heuristic, and a non-zero count is now itself a finding
        # — it means a pair whose wording read as two cumulative deadlines
        # settled as an apparently non-nesting pair. That is most likely a
        # wording false negative, but it is not the only mechanism: it can
        # also be a CROSS-EVENT pair whose legs were ordered on an early
        # REALIZED close (ranking them by scheduled close would have kept the
        # nesting) — cross-event only since DR-73, because a same-event ladder
        # is ordered on its two STATED deadlines and never on close_time — or
        # strike-blind grouping on a cache without subtitles.
        # DR-72 widens the named CAUSES beyond the single "mixed snapshot
        # family" guess this line used to make — see the cause list below,
        # and CLAUDE.md's strategy-change gotcha for what each one means.
        # A tier-floors-off simulation (its entries were found with the
        # deadline-gap tiers not applied) appends
        # " [tier floors off]", so a count from that backtest-only family is
        # never read as one from the run's tier-on scenarios; the tier-on
        # text is unchanged.
        # The count is cap-independent (taken after the Kelly gate, before any
        # sizing), so a quiet size-cap re-run only repeats what the
        # primary-cap run already warned: it goes to DEBUG, text unchanged.
        logging.log(
            logging.DEBUG if quiet else logging.WARNING,
            "Excluded %d time-series candidate(s) whose settlement violated the "
            "cumulative-deadline premise (earlier YES, later NO) — the "
            "pair passed the wording screen in _extract_pairs but still settled "
            "as a non-nesting pair. Most likely a wording false negative (e.g. "
            "snapshot markets, or recurring windows worded 'before <date>', "
            "read as cumulative); legs ordered on an early REALIZED close — a "
            "later-deadline leg that resolved YES before the earlier leg's "
            "deadline, which is possible for CROSS-EVENT pairs only, since a "
            "same-event ladder is ordered on its stated deadlines; or "
            "strike-blind grouping on a cache without subtitles (see the "
            "outcome-label coverage line)%s",
            premise_violations,
            " [tier floors off]" if tier_floors is False else "",
        )

    # Chronological order for the cash simulation; within one entry date, take
    # the best ENTRY-TIME expected return first (the sort is stable, so ties
    # keep scan order). The ladder rule in Pass 2 decides which rung of a
    # ladder trades
    candidates.sort(key=lambda c: (c["entry_date"], -c["entry_monthly_ratio"]))

    # ── Pass 2: chronological cash-constrained greedy selection ───────────────
    # Walk the candidates in date order with a running cash balance. Each date
    # is one checkpoint (the Monday-morning moment trades are entered, like one
    # live run). Each candidate is sized by the live code (_size_trade): a
    # share of the checkpoint's opening portfolio value (cash after that day's
    # pay-outs plus every open trade at market, _open_value), never more than
    # the cash left, walking a synthetic book when one can be built. A
    # candidate the cash cannot fully buy is shrunk to fit, and skipped if
    # not one contract pair fits or a win no longer pays after fees.
    #
    # Unlike a live run, an open trade is valued at the ask of the side each
    # leg holds (live reads Kalshi's own value of the positions), no extra
    # cash is held back for the orders' worst-case prices, and a shrunk trade
    # is not re-checked for a positive expected value.
    #
    # As live, a market is in the open trades of at most one pair (freed when
    # that pair pays out) and at most one time-series pair is open per ladder
    # (freed the day each market pays out). Nothing is sold before it pays
    # out unless sell_at or trim_to_kelly is set (see the docstring). With add_to_held, a pair
    # still held may trade again as a new trade of its own, and a new pair may
    # add to a held leg whose partner has paid out (see the docstring).
    trades: list[BacktestTrade] = []
    active_tickers: set[str] = set()
    cash = initial_balance
    # Portfolio value at the current checkpoint; each trade that day bets a share of it
    checkpoint_date: date | None = None
    checkpoint_value = cash
    # (exit_date, settlement receipt, trade); the trade lets a sale take its
    # receipt back, and every list below carries it for the same reason
    pending_exits: list[tuple[date, float, BacktestTrade]] = []
    # Every open trade, counted in the portfolio value (at market) until it pays out
    open_trades: list[BacktestTrade] = []
    # (exit_date, ticker, trade) for every leg of a still-open trade — the
    # release ledger for active_tickers, kept alongside pending_exits so cash
    # and ticker availability are always freed on exactly the same day.
    active_until: list[tuple[date, str, BacktestTrade]] = []
    traded_pairs: set[int] = set()
    # Open markets per ladder label, and when each market's labels free up
    open_ladders: dict = {}
    ladders_until: list[tuple[date, frozenset, BacktestTrade]] = []
    ladder_refusals = 0
    # Adding to held pairs (filled only when add_to_held, so the off path
    # records nothing new): each open pair's trades with what each one paid
    # (its contracts plus fees), the day it pays out, and how many ladder
    # holds its own trades have taken
    open_pairs: dict[int, dict] = {}
    # ...and each open leg by its market: the trade, the side it holds, its
    # ladder labels, the day its market pays out and the day its partner's
    # does — what a later add-on to a lone leg (its partner paid out) reads
    open_legs: dict[str, list[dict]] = {}
    add_ons = add_on_cap_skips = add_on_ladder_skips = 0
    # Add-ons held back because what they add to was too near maturity ("Rebalance
    # until"), because it traded too recently, and (with a minimum) because its
    # price had not moved far enough since
    adds_near_maturity = adds_waiting = adds_held_back = 0
    # Selling early or trimming (filled only when sell_at or trim_to_kelly
    # is set): each trade's pair, the sold copy that replaces a sold
    # trade in the results, the markets sold at the current checkpoint (not
    # bought again there), every pair ever sold, and the counts it logs
    pair_of: dict[int, int] = {}
    sold_copies: dict[int, BacktestTrade] = {}
    sold_here: set[str] = set()
    sold_pairs: set[int] = set()
    positions_sold = bought_again = 0
    # One SaleCheck per position sold, in the order sold (SweepPoint.sales)
    sale_checks: list[SaleCheck] = []
    # Trimming to Kelly: whether it is on, the counts it logs, and the largest
    # size cap any trim decision depended on (KellyTrim.cap_free_from)
    trimming = bool(trim_to_kelly)
    positions_trimmed = pairs_trimmed = 0
    trim_floor = 0.0
    # Rebalancing only after a price move: the checkpoint each pair was last
    # trimmed at (by its two tickers), how many times the minimum kept a held
    # pair from being looked at for a trim, and the move behind each trim and
    # each add-on made (SweepPoint.moves; negative after a fall)
    last_trim: dict[tuple[str, str], date] = {}
    held_back = 0
    moves: list[float] = []
    # "Rebalance until": how many times a held position was too near maturity
    # to be looked at for a trim (once per position per checkpoint), and the
    # days left behind each trim and each add-on made, beside moves
    # (SweepPoint.rebalance_days_left; None where a close date is unknown)
    trims_near_maturity = 0
    rebalance_days_left: list[int | None] = []
    # Times an exact pair was skipped for trading too recently (once per pair
    # per checkpoint)
    pairs_waiting = 0
    # The stale-quote check's limit, as the candidates' quotes carry it (None:
    # off, or no quoted candidate), and the sales and the Kelly trims it held
    # back: a position (or pair) counted once per checkpoint where it would
    # have sold (or been trimmed) with the check skipped. Counting only: the
    # counterfactual valuations below change no state, and with the check off
    # none is made
    stale_on = next((c["marks"][0].stale_max_age for c in candidates
                     if c["marks"] is not None and c["marks"][0].stale_max_age is not None),
                    None)
    stale_sales = stale_trims = 0
    # The volume cap's share, as the candidates' quotes carry it (None: off),
    # the trades it cut (sized smaller, or not made; _size_trade says which)
    # and the sales it alone held back (from valuations made again with the
    # cap skipped, only where it may have bound, which change no state)
    volume_on = next((c["marks"][0].volume_share for c in candidates
                      if c["marks"] is not None and c["marks"][0].volume_share is not None),
                     None)
    volume_cut = volume_not_made = volume_sales = volume_trims = 0
    # Selling of either kind visits every checkpoint, and needs each trade's pair
    selling = sell_level is not None or trimming
    # The live code's market objects, built once per record (_candidate_pair),
    # trades filled at the top of the book, walked books' refusals by reason,
    # and walked candidates the cash left could not buy one contract pair of
    markets: dict[int, Any] = {}
    top_of_book = 0
    # Trades whose close dates are the scheduled closes, not the realized ones
    # (silent at zero: only a market carrying a scheduled close can count)
    maturity_moved_trades = 0
    walk_refusals: Counter = Counter()
    cash_skips = 0

    def release(d: date) -> None:
        """
        Pay out every trade that paid out by `d`, and free its markets and ladders.

        Args:
            d (date): The checkpoint date.
        """
        nonlocal cash, pending_exits, open_trades, active_until, ladders_until
        # Release settlement receipts from trades that exited on or before this entry
        cash += sum(amt for ed, amt, _trade in pending_exits if ed <= d)
        pending_exits = [row for row in pending_exits if row[0] > d]
        # ...and stop counting them in the portfolio value
        open_trades = [t for t in open_trades if t.exit_date > d]
        # Release the tickers of those same settled trades — the position is
        # closed, so (as live) the ticker is no longer blocked. Set difference
        # is safe because the conflict filter below guarantees a ticker is in
        # the open trades of at most one pair, which share one exit date.
        # NOTE the `<= d` (not `< d`): a trade exiting ON date d frees its
        # tickers for a later candidate entering that same date d. This is a
        # deliberate symmetry with the cash rule directly above, which likewise
        # returns that trade's settlement receipt on d — both resources are
        # freed on exactly the same day, so a same-day re-entry is funded and
        # unblocked together rather than one without the other.
        active_tickers.difference_update(tk for ed, tk, _trade in active_until if ed <= d)
        active_until = [row for row in active_until if row[0] > d]
        # Free the ladders of markets paid out by this day
        if ladders_until:
            still_held = []
            for row in ladders_until:
                ed, keys, _trade = row
                if ed > d:
                    still_held.append(row)
                    continue
                for key in keys:
                    open_ladders[key] -= 1
                    if not open_ladders[key]:
                        del open_ladders[key]
            ladders_until = still_held
        if add_to_held:
            # Release the open-pair record of trades paid out by this day, on
            # the same schedule as their cash
            for pid in [pid for pid, rec in open_pairs.items() if rec["until"] <= d]:
                del open_pairs[pid]
            # ...and every leg whose own market has paid out
            for ticker in [t for t, legs in open_legs.items()
                           if any(leg["paid_out"] <= d for leg in legs)]:
                legs = [leg for leg in open_legs[ticker] if leg["paid_out"] > d]
                if legs:
                    open_legs[ticker] = legs
                else:
                    del open_legs[ticker]

    def drop(sold_ids: set[int]) -> None:
        """
        Take sold trades out of every record the walk keeps of its open trades.

        A sold trade pays out no more and holds no market or ladder. A sale
        can leave other trades of the same pair open (only part of a position
        was sold): a market one of those still holds stays taken, and the
        pair's add-on record keeps them.

        Args:
            sold_ids (set[int]): id() of each trade sold whole.
        """
        nonlocal pending_exits, open_trades, active_until, ladders_until
        pending_exits = [row for row in pending_exits if id(row[2]) not in sold_ids]
        open_trades = [t for t in open_trades if id(t) not in sold_ids]
        freed = {tk for _ed, tk, t in active_until if id(t) in sold_ids}
        active_until = [row for row in active_until if id(row[2]) not in sold_ids]
        # A market another open trade of the pair still holds is not freed
        active_tickers.difference_update(freed - {tk for _ed, tk, _t in active_until})
        still_held = []
        for row in ladders_until:
            if id(row[2]) not in sold_ids:
                still_held.append(row)
                continue
            # Its pair's add-on record, if it has one, gives up the same holds
            record = open_pairs.get(pair_of[id(row[2])]) if add_to_held else None
            for key in row[1]:
                open_ladders[key] -= 1
                if not open_ladders[key]:
                    del open_ladders[key]
                if record is not None:
                    record["ladders"][key] -= 1
        ladders_until = still_held
        if add_to_held:
            # Each pair's record keeps only its trades still open, and goes
            # when none is; so does each market's list of open legs
            for pid in list(open_pairs):
                kept = [row for row in open_pairs[pid]["trades"] if id(row[0]) not in sold_ids]
                if kept:
                    open_pairs[pid]["trades"] = kept
                else:
                    del open_pairs[pid]
            for ticker in list(open_legs):
                legs = [leg for leg in open_legs[ticker] if id(leg["trade"]) not in sold_ids]
                if legs:
                    open_legs[ticker] = legs
                else:
                    del open_legs[ticker]

    def sell(d: date) -> None:
        """
        Sell, whole, every open position that has stayed at sell_at of its potential profit for hold_days days.

        A position with fewer than min_days days left before it matures is
        skipped before it is valued (_far_enough). Each sold trade's proceeds
        come in now, its record is replaced by its sold copy (_sold_copy),
        its pay-out, markets and ladder labels are freed (drop), and its pair
        may be bought again at a later checkpoint (never at this one: its
        markets go into sold_here). Each position sold adds a SaleCheck to
        sale_checks.

        Args:
            d (date): The checkpoint date, after its pay-outs.
        """
        nonlocal cash, positions_sold
        sold_here.clear()
        sold_ids: set[int] = set()
        unsold: list[list[BacktestTrade]] = []
        for position in _positions(open_trades):
            if not _far_enough(position, d, min_days):
                # Too near maturity: held to pay out, never valued
                continue
            # The checkpoint and the daily checks before it (_hold_readings)
            readings = _hold_readings(position, d, hold_days, level=sell_level)
            if readings is None or not _reached_every_day(sell_level, readings[1]):
                if readings is None:
                    unsold.append(position)
                continue
            per_trade = readings[0][0]
            positions_sold += 1
            # What the sale had: its days left and its profit at every check
            sale_checks.append(SaleCheck(_days_left(position, d), tuple(readings[1])))
            for trade, sale in zip(position, per_trade, strict=True):
                # The sale's proceeds, trade by trade
                cash += sale[0]
                sold_copies[id(trade)] = _sold_copy(trade, d, sale)
                sold_ids.add(id(trade))
                sold_here.update((trade.ticker_a, trade.ticker_b))
                # Free to trade again, at a later checkpoint only
                traded_pairs.discard(pair_of[id(trade)])
                sold_pairs.add(pair_of[id(trade)])
        # Whether the stale-quote check alone kept any of them unsold (counting only)
        count_stale_sales(d, unsold)
        if sold_ids:
            # A position is all the trades sharing its markets, so no open
            # trade still holds any of a sold position's
            drop(sold_ids)

    def count_stale_sales(d: date, positions: list[list[BacktestTrade]]) -> None:
        """
        Count the positions the stale-quote check, or the volume cap, alone kept from selling at the checkpoint on `d`.

        A position counts when it is not sold at `d` and would have been with
        the check (or the cap) skipped (_hold_readings with stale_check=False,
        or volume_cap=False, reaching sell_at at every check), asked only of a
        position with a stale leg (_stale_unpaid_leg) or a market over its
        cap (_volume_capped_leg). Counting only; nothing else changes.

        Args:
            d (date): The checkpoint date.
            positions (list[list[BacktestTrade]]): The positions not sold there.
        """
        nonlocal stale_sales, volume_sales
        if stale_on is None and volume_on is None:
            return
        for position in positions:
            if not _far_enough(position, d, min_days):
                continue
            if stale_on is not None and _stale_unpaid_leg(position, d):
                readings = _hold_readings(position, d, hold_days, level=sell_level,
                                          stale_check=False)
                if readings is not None and _reached_every_day(sell_level, readings[1]):
                    stale_sales += 1
            # ... and the volume cap: a market the position sells more of than
            # its cap allows (the stale-quote check still applies)
            if volume_on is not None and _volume_capped_leg(position, d):
                readings = _hold_readings(position, d, hold_days, level=sell_level,
                                          volume_cap=False)
                if readings is not None and _reached_every_day(sell_level, readings[1]):
                    volume_sales += 1

    def planned_trims(d: date, value: float, open_now: list[BacktestTrade],
                      day_settings: LiveSettings) -> list:
        """
        The Kelly trim's decision for every open position at the checkpoint on `d`.

        Each decision (_kelly_trim) reads the pair's k from day_settings,
        the checkpoint's settings the walk read once for `d`: the run's k,
        or that day's per-category k table.

        A pair is skipped, with no decision asked, when its later market (a
        lone leg's own) closes fewer than until_days days after `d`
        ("Rebalance until", checked first, counted in trims_near_maturity),
        or else when it traded fewer than wait_days days before `d`
        (counted in pairs_waiting), or else, with a minimum price move,
        when its price has not moved that far, up or down, since (counted
        in held_back). Each sale planned adds the pair's move to moves and
        its days left to rebalance_days_left; the caller hands every plan
        to trim.

        Args:
            d (date): The checkpoint date.
            value (float): The portfolio value there, after its pay-outs and
                take-profit sales, in dollars.
            open_now (list[BacktestTrade]): The trades open there.
            day_settings (LiveSettings): The checkpoint's settings (settings_on
                of `d`), never None: a checkpoint with no table plans no trim.

        Returns:
            list: (position, its sale) for each position that sells something
                (_kelly_trim); empty when none does.
        """
        nonlocal trim_floor, held_back, pairs_waiting, stale_trims, volume_trims
        nonlocal trims_near_maturity
        planned = []
        for position in _positions(open_now):
            # "Rebalance until": whole days from d to the close date of the
            # position's later market — for a lone leg (market A paid out $0,
            # _lone_leg), its own market B's — worked out once, so a trim
            # records the very days its gate tested
            left = _rebalance_days_left(
                position, d, position[0].ticker_b if _lone_leg(position[0], d) else None)
            # Skip a pair too near maturity (config.days_left_reached)
            if _exact_pair(position) and not days_left_reached(left, until_days):
                trims_near_maturity += 1
                continue
            # Skip a pair that traded too recently (config.rebalance_rested)
            if _exact_pair(position) and not rebalance_rested(
                    _last_trade_day(position, last_trim), d, wait_days):
                pairs_waiting += 1
                continue
            # How far the pair's price has moved since the last trade on it
            # (None for a position that is never trimmed); short of the
            # minimum either way (config.price_move_reached), the pair is not
            # looked at
            move = _price_move(position, d, last_trim)
            if move is not None and not price_move_reached(move, min_move):
                held_back += 1
                continue
            decision, sale = _kelly_trim(position, d, value, day_settings, cap)
            # Kept for every position looked at, trimmed or not: at another
            # cap this one might have been
            trim_floor = max(trim_floor, decision.cap_free_from)
            if (sale is None and stale_on is not None and _stale_unpaid_leg(position, d)
                    and _kelly_trim(position, d, value, day_settings, cap,
                                    stale_check=False)[1] is not None):
                # Trimmed with the stale-quote check skipped: the check held
                # it back (counting only; the decision above stands)
                stale_trims += 1
            if volume_on is not None and _volume_capped_leg(position, d):
                # Sells more with the volume cap skipped: the cap cut the trim
                # or held it back (counting only; the decision above stands)
                free = _kelly_trim(position, d, value, day_settings, cap,
                                   volume_cap=False)[1]
                if free is not None and sum(free[0]) > (0 if sale is None else sum(sale[0])):
                    volume_trims += 1
            if sale is not None:
                planned.append((position, sale))
                # One entry per trim made, since every plan is carried out.
                # A position with no move to measure is one _kelly_trim
                # leaves alone, so the 0.0 only keeps this a list of numbers
                moves.append(0.0 if move is None else move)
                # ... and the days left its "Rebalance until" gate tested
                rebalance_days_left.append(left)
        return planned

    def trim(d: date, planned: list) -> None:
        """
        Sell what the Kelly trim decided at the checkpoint on `d`.

        Each trade's proceeds come in now. A trade sold whole is replaced by
        its sold copy and dropped from the walk's records, as a take-profit
        sale's is; a trade sold in part is split (_split_trade): the part
        sold is recorded as a trade of its own, and what is left pays out
        less and stakes less of its pair. The position's markets go into
        sold_here, so nothing is bought or added on them at this checkpoint.
        Each pair trimmed is noted in last_trim, so its wait and its price
        move count from this checkpoint, for a later trim and a later add-on
        alike. With nothing planned it changes
        nothing.

        Args:
            d (date): The checkpoint date.
            planned (list): planned_trims' result.
        """
        nonlocal cash, pending_exits, positions_trimmed, pairs_trimmed
        if not planned:
            return
        sold_ids: set[int] = set()
        for position, (sold, per_trade) in planned:
            positions_trimmed += 1
            # The pair's wait and price move now count from this trim
            last_trim[(position[0].ticker_a, position[0].ticker_b)] = d
            whole = sum(sold) == sum(trade.n for trade in position)
            for trade, pairs, sale in zip(position, sold, per_trade, strict=True):
                if not pairs:
                    continue
                pairs_trimmed += pairs
                cash += sale[0]
                sold_here.update((trade.ticker_a, trade.ticker_b))
                if pairs == trade.n:
                    sold_copies[id(trade)] = _sold_copy(trade, d, sale)
                    sold_ids.add(id(trade))
                    continue
                before = trade.n
                trades.append(_sold_copy(_split_trade(trade, pairs), d, sale))
                # What is left pays out its own, smaller receipt...
                pending_exits = [(ed, t.actual_payoff if t is trade else amount, t)
                                 for ed, amount, t in pending_exits]
                # ...and stakes that much less of what its pair paid
                record = open_pairs.get(pair_of[id(trade)])
                if record is not None:
                    record["trades"] = [(t, paid * t.n / before if t is trade else paid)
                                        for t, paid in record["trades"]]
            if whole:
                # Nothing of the pair is held: free to trade again, at a later checkpoint
                traded_pairs.discard(pair_of[id(position[0])])
                sold_pairs.add(pair_of[id(position[0])])
        if sold_ids:
            drop(sold_ids)

    # Without selling or trimming, the candidates alone; with either, every
    # other checkpoint too, up to the last pay-out (_sale_stream), so a
    # position can be sold or trimmed on a Monday nothing is bought
    stream = (_sale_stream(candidates) if selling
              else ((c["entry_date"], c) for c in candidates))
    for d, c in stream:
        # The settings this step (one candidate, or a checkpoint with none)
        # buys, adds and trims at, read once and handed to every sizing and
        # trim decision below: the simulation's own on a single-k run, or
        # with that day's per-category k table (settings_on, the same object
        # for every step of a day while its table is the same). None when
        # the day has no table: it still pays out, frees and sells, but
        # buys, adds to and trims nothing
        day_settings = settings_on(d)
        if c is None:
            # A checkpoint with no candidate, visited only to sell or trim.
            # Nothing changes here unless a position sells or is trimmed, so
            # a run in which none is makes exactly the moves of one that
            # cannot (_sale_reach)
            open_now = [t for t in open_trades if t.exit_date > d]
            sells = sell_level is not None and any(
                _position_sells(sell_level, position, d, hold_days, min_days)
                for position in _positions(open_now))
            if sell_level is not None and not sells:
                # sell() is not called here: count what the stale-quote check
                # alone kept from selling (counting only)
                count_stale_sales(d, _positions(open_now))
            planned = []
            if trimming and not sells and day_settings is not None:
                # The portfolio value a trim here is sized on: the cash after
                # the day's pay-outs plus every open trade at market, as
                # release() and then the valuation would make it
                value = ((cash + sum(amount for ed, amount, _t in pending_exits if ed <= d))
                         + sum(_open_value(t, d) for t in open_now))
                planned = planned_trims(d, value, open_now, day_settings)
            if not sells and not planned:
                continue
            release(d)
            sold_here.clear()
            if sells:
                sell(d)
                if trimming and day_settings is not None:
                    # Decided after the sales, on what they left
                    value_before_trims = cash + sum(_open_value(t, d) for t in open_trades)
                    planned = planned_trims(d, value_before_trims, open_trades, day_settings)
            trim(d, planned)
            continue
        release(d)

        if d != checkpoint_date:
            sold_here.clear()
            if sell_level is not None:
                # Sales come after the day's pay-outs and before its valuation
                # and every candidate (new pairs and add-ons alike), so a
                # sale's cash funds this checkpoint's trades
                sell(d)
            if trimming and day_settings is not None:
                # Trims come after the sales and before the valuation the
                # day's purchases are sized on, so their cash funds those too
                value_before_trims = cash + sum(_open_value(t, d) for t in open_trades)
                trim(d, planned_trims(d, value_before_trims, open_trades, day_settings))
            # New checkpoint: value the portfolio as cash plus every open trade
            # at market (_open_value, the one valuation; a trade with no
            # quotes counts at its cost)
            checkpoint_date = d
            checkpoint_value = cash + sum(_open_value(t, d) for t in open_trades)

        if day_settings is None:
            # No per-category k table this day: having paid out and sold,
            # it buys and adds nothing, so none of its candidates is sized,
            # and none is counted on any line (a ladder or a cash refusal)
            continue

        held = None
        # Set instead of held for an add-on to a lone leg: that leg's open records
        lone_legs = None
        mA, mB = c["mA"], c["mB"]
        ladders_a, ladders_b = c["ladder_keys_a"], c["ladder_keys_b"]
        if sold_here and (mA["ticker"] in sold_here or mB["ticker"] in sold_here):
            # Sold at this checkpoint: not bought or added to again here
            continue
        if c["pair_id"] in traded_pairs:
            # Traded before: only an add-on to its still-open trade may follow,
            # and only while neither of its markets has paid out (live finds a
            # held pair only while it holds both)
            held = open_pairs.get(c["pair_id"]) if add_to_held else None
            if held is None or not (c["settled_date_a"] > d and c["settled_date_b"] > d):
                continue
        elif add_to_held and c["settled_date_a"] > d and c["settled_date_b"] > d:
            # A new pair on one held market whose partner has paid out may add
            # to that lone leg (live, scanner.held_pairs finds it alone)
            lone_legs = _lone_leg_records(open_legs, active_tickers, mA, mB, d,
                                          c["pair_type"])

        # Skip if either ticker is still committed to a trade that hasn't
        # settled; an add-on's own trade holds its tickers, and the conflict
        # filter kept every other trade off them while it is open
        if held is None and lone_legs is None and (mA["ticker"] in active_tickers
                                                   or mB["ticker"] in active_tickers):
            continue

        if lone_legs is not None:
            # The lone leg's own trades still hold its ladder labels (their
            # other legs' labels were freed when those paid out); any more
            # holds on a label of either market belong to another open trade,
            # which refuses it, as live adds only beside no other held ladder
            own = Counter(key for leg in lone_legs for key in leg["ladders"])
            if not (ladders_a & ladders_b) or any(
                    open_ladders.get(key, 0) > own[key]
                    for key in (*ladders_a, *ladders_b)):
                add_on_ladder_skips += 1
                continue
        elif held is not None:
            # As live: its two markets must share a ladder, and a hold by any
            # other open trade (beyond its own, held["ladders"]) refuses it,
            # counted on its own line. A real record can fail only the second
            # test: a time-series pair's two markets ask its one question, so
            # they always share that question's ladder (the first test is a
            # guard). The second refuses, for example, more of a pair first
            # bought as an add-on to a lone leg while the earlier trade still
            # holds that leg
            if not (ladders_a & ladders_b) or any(
                    open_ladders.get(key, 0) > held["ladders"][key]
                    for key in (*ladders_a, *ladders_b)):
                add_on_ladder_skips += 1
                continue
        elif any(key in open_ladders for key in (*ladders_a, *ladders_b)):
            # At most one open time-series pair per ladder
            ladder_refusals += 1
            continue

        # How far the price of what an add-on adds to has moved since its
        # last trade (None: no add-on, or no quotes to read a move from), and
        # the days to its later market's close (None: no add-on, or unknown)
        add_move = add_left = None
        if held is not None or lone_legs is not None:
            # "Rebalance until": whole days from d to the close date of what it
            # adds to — a pair's later market, or a lone leg's own market (not
            # its paid-out partner's, nor the new market's: live judges the
            # held leg) — worked out once, so an add-on records the very days
            # its gate tested (config.days_left_reached); held back first,
            # before anything else is read for it, as live holds one back
            add_left = (_rebalance_days_left([t for t, _paid in held["trades"]], d)
                        if lone_legs is None else
                        _rebalance_days_left([leg["trade"] for leg in lone_legs], d,
                                             lone_legs[0]["ticker"]))
            if not days_left_reached(add_left, until_days):
                adds_near_maturity += 1
                continue
            # An add-on is a rebalance: it waits as long after the last trade
            # as a trim does (config.rebalance_rested) and, with a minimum,
            # until the price has moved that far, up or down, since then
            # (config.price_move_reached): the pair's total price, or a lone
            # leg's own market's. Neither test reads the cap, and a held-back
            # add-on changes nothing, so CapSweep's sharing across caps stays exact
            last_day, add_move = (
                _held_pair_move([t for t, _paid in held["trades"]], d, last_trim)
                if lone_legs is None else _lone_leg_move(lone_legs, d, last_trim))
            if not rebalance_rested(last_day, d, wait_days):
                adds_waiting += 1
                continue
            if min_move is not None and (
                    add_move is None or not price_move_reached(add_move, min_move)):
                adds_held_back += 1
                continue

        fraction = c["kelly_f_capped"]
        # What an add-on adds to, as the live sizer reads it (None: a new pair)
        held_pair = None
        if held is not None or lone_legs is not None:
            if lone_legs is not None:
                # A lone leg's stake: that one leg, at market plus its fee, in
                # each of its open trades (_open_leg_stake); its partner's
                # payout is already cash
                stake = sum(_open_leg_stake(leg["trade"], leg["ticker"], d)
                            for leg in lone_legs)
            else:
                # The pair's stake: what each of its open trades paid
                # (contracts plus fees), moved by what its contracts have
                # gained or lost since (_open_value less their cost, zero for
                # a trade with no quotes) — their value at market plus the
                # fees paid for them
                stake = 0.0
                for held_trade, paid in held["trades"]:
                    stake += paid + (_open_value(held_trade, d) - held_trade.total_cost)
            # Kelly sizes the whole position: buy what the pair is missing of
            # its Kelly share of the portfolio value (config.held_pair_fraction,
            # the live sizer's own rule). Checked here, at the top of the book,
            # so a pair already at its share is counted on its own line
            fraction = held_pair_fraction(fraction, stake, checkpoint_value)
            if fraction <= 0:
                add_on_cap_skips += 1
                continue
            held_pair = (_held_pair(c, stake, [t for t, _paid in held["trades"]], None)
                         if lone_legs is None else
                         _held_pair(c, stake, [leg["trade"] for leg in lone_legs],
                                    lone_legs[0]["ticker"]))

        # Sized by the live code: a share of the portfolio value, never more
        # than the cash left, over a walked synthetic book when there is one
        spec, refusal = _size_trade(c, d, checkpoint_value, cash, day_settings, held_pair, markets)
        if spec is None:
            if refusal == _NO_CASH:
                cash_skips += 1
            elif refusal == _VOLUME_CAP:
                # A trade the volume cap alone left unmade
                volume_not_made += 1
            elif refusal is not None:
                walk_refusals[refusal] += 1
            continue
        if refusal == _VOLUME_CUT:
            # Made smaller by the volume cap
            volume_cut += 1
        n = spec.x
        # The average price each leg pays, the fees there and the cash spent
        # (the spec's own figures); every dollar figure below reads these
        fill_a, fill_b = leg_prices(spec.pair)
        # Whether it walked a modeled book (a one-level book the volume cap
        # made at the quotes is the top of the book, not a walk)
        walked = c["marks"] is not None and all(q.has_book_at(d) for q in c["marks"])
        # Each leg's fee at the multiplier the sizer priced it at (market order)
        mult_a, mult_b = spec.fee_multipliers
        fee_a = fee_leg_exact(n, fill_a, multiplier=mult_a)
        fee_b = fee_leg_exact(n, fill_b, multiplier=mult_b)
        total_cost = spec.total_cost
        # Exact ceiling-rounded taker fees for both legs, charged at entry
        fees = fee_a + fee_b
        invested = spec.total_cost_with_fees
        # Win-scenario NET profit after exact fees (the profit of either win
        # cell); the sizer already refused a trade whose fees ate it
        expected_payoff = n * (1.0 - fill_a - fill_b) - fees
        if expected_payoff <= 0:
            continue
        # Safety check only: the sizer never spends more than the cash it was
        # handed, in whole cents (a float cash a hair below a cent reads as
        # that cent, as live's cash does)
        if invested > _cents(cash) / 100.0:
            continue

        # Realized P&L from the settlement outcomes — n per leg whose market
        # resolved to the side bought (the time-series sides, from leg_sides)
        receipt      = _settlement_receipt(n, c["outcome_a"], c["outcome_b"], c["pair_type"])
        profit       = receipt - total_cost - fees
        profit_ratio = profit / invested if invested > 0 else 0.0
        # Normalize realized return to a 30-day equivalent (reporting only)
        monthly_profit_ratio = profit_ratio * 30.0 / c["holding_days"]
        # Slippage = realized profit vs. the win-scenario payoff (net vs. net)
        slippage = profit - expected_payoff

        # Reporting-only population labels: market A's event ticker, and
        # whether the pair is a same-event ladder — through _is_ladder_pair,
        # the one definition a band sweep's "ladder"/"cross" populations also
        # split on. Named is_ladder, not same_event_ladder: that name is
        # scanner's imported ladder helper, which a local would shadow for
        # this whole function.
        event_a = mA.get("event_ticker") or ""
        is_ladder = _is_ladder_pair(c["pair_type"], mA, mB)
        report = _trade_report_fields(c, mA, mB, n)

        trade = BacktestTrade(
            pair_type=c["pair_type"],
            ticker_a=mA["ticker"],
            ticker_b=mB["ticker"],
            title_a=c["title_a"],
            title_b=c["title_b"],
            # infer_category maps the event_ticker prefix to a human-readable label (e.g. "Crypto")
            category=infer_category(mA.get("event_ticker", "")),
            entry_date=c["entry_date"],
            exit_date=c["exit_date"],
            entry_pA=c["pA"],
            entry_pB=c["pB"],
            entry_nA=c["nA"],
            entry_nB=c["nB"],
            n=n,
            total_cost=total_cost,
            fees=fees,
            outcome_a=c["outcome_a"],
            outcome_b=c["outcome_b"],
            actual_payoff=receipt,
            profit=profit,
            profit_ratio=profit_ratio,
            monthly_profit_ratio=monthly_profit_ratio,
            # The capped Kelly fraction the sizer sized at; on an add-on, the
            # share of the portfolio value held_pair_fraction allowed
            kelly_fraction=spec.kelly_fraction,
            expected_payoff=expected_payoff,
            slippage=slippage,
            holding_days=c["holding_days"],
            balance_at_entry=checkpoint_value,
            deadline_gap_days=c["gap_days"],
            event_ticker=event_a,
            same_event_ladder=is_ladder,
            subtitle_a=mA.get("subtitle") or "",
            subtitle_b=mB.get("subtitle") or "",
            close_date_a=c["close_date_a"],
            close_date_b=c["close_date_b"],
            settled_date_a=c["settled_date_a"],
            settled_date_b=c["settled_date_b"],
            add_on=held is not None or lone_legs is not None,
            marks=c["marks"],
            fill_price_a=fill_a,
            fill_price_b=fill_b,
            book_walked=walked,
            # The multiplier each leg was charged at; a later sale or trim of
            # the leg reads its own
            fee_multiplier_a=mult_a,
            fee_multiplier_b=mult_b,
            # The Kalshi category the pair was filed under (its per-category
            # k table row) and the k the sizer sized it at, the spec's own
            kalshi_category=c.get("kalshi_category"),
            interval_discount=spec.interval_discount,
            # Report only, for the dashboard's trade rows (left out of equality)
            scheduled_close_a=report["scheduled_close_a"],
            scheduled_close_b=report["scheduled_close_b"],
            quote_age_hours_a=report["quote_age_hours_a"],
            quote_age_hours_b=report["quote_age_hours_b"],
            next_day_volume_share=report["next_day_volume_share"],
        )
        trades.append(trade)
        if not walked:
            top_of_book += 1
        if c.get("maturity_moved"):
            maturity_moved_trades += 1

        # Cash out the door: contracts plus fees; the receipt comes back at exit
        cash -= invested
        pending_exits.append((c["exit_date"], receipt, trade))
        # Counted in the portfolio value (at market) until it pays out
        open_trades.append(trade)

        # Mark both tickers as active so no OVERLAPPING pair is added later;
        # the release ledger frees them again on this trade's exit date.
        active_tickers.add(mA["ticker"])
        active_tickers.add(mB["ticker"])
        active_until.append((c["exit_date"], mA["ticker"], trade))
        active_until.append((c["exit_date"], mB["ticker"], trade))

        if selling:
            # Which pair the trade belongs to, for a sale to free; a new trade
            # (not an add-on) of a pair sold before is it bought again
            pair_of[id(trade)] = c["pair_id"]
            if not trade.add_on and c["pair_id"] in sold_pairs:
                bought_again += 1

        if add_to_held:
            if trade.add_on:
                add_ons += 1
                # Beside the trims' moves, so a run's record holds the move
                # behind every rebalance it made (a move it could not read
                # counts as 0.0, which no minimum lets through)
                moves.append(0.0 if add_move is None else add_move)
                # ... and the days left its "Rebalance until" gate tested
                rebalance_days_left.append(add_left)
            # Add this trade, with what it paid (its contracts plus fees), and
            # its ladder holds to its pair's record (a new record for a new
            # pair, an add-on to a lone leg included)
            if held is None:
                held = open_pairs[c["pair_id"]] = {"trades": [], "until": c["exit_date"],
                                                   "ladders": Counter()}
            held["trades"].append((trade, invested))
            held["ladders"].update((*ladders_a, *ladders_b))
            # ...and each leg to its market's record, for a later add-on once
            # the other leg has paid out
            side_a, side_b = leg_sides(c["pair_type"])
            for market, side, keys, paid_out, partner in (
                    (mA, side_a, ladders_a, c["settled_date_a"], c["settled_date_b"]),
                    (mB, side_b, ladders_b, c["settled_date_b"], c["settled_date_a"])):
                open_legs.setdefault(market["ticker"], []).append(
                    {"trade": trade, "ticker": market["ticker"], "side": side,
                     "ladders": keys, "paid_out": paid_out, "partner_paid_out": partner})

        # Each market holds its ladders until it pays out
        traded_pairs.add(c["pair_id"])
        for keys, paid_out in ((ladders_a, c["settled_date_a"]),
                               (ladders_b, c["settled_date_b"])):
            for key in keys:
                open_ladders[key] = open_ladders.get(key, 0) + 1
            ladders_until.append((paid_out, keys, trade))

    if sold_copies:
        # Each trade sold whole is recorded as its sold copy, in the trade's
        # own place (a part a trim sold was appended when it was sold)
        trades = [sold_copies.get(id(t), t) for t in trades]

    # The cap at and above which no purchase here depends on the cap (a
    # trim's own dependence on it, trim_floor, is added at the return). A
    # walked book is also averaged only as deep as config.max_kelly_fraction
    # allows, which stops moving once the cap reaches the pair type's own
    # ceiling (its value with no per-trade cap). With per-category k that
    # ceiling reads the smallest k of the day's table, so the run's is read
    # at the table with the smallest k of every table the run read
    if day_tables is None:
        uncapped = replace(settings, size_cap=1.0)
    elif table_settings:
        lowest = min((table for table, _held in table_settings.values()),
                     key=lambda table: table.smallest_k)
        uncapped = replace(settings, size_cap=1.0, category_k=lowest)
    else:
        # No table was read, so no Monday passed and no book was walked
        uncapped = None
    cap_free_from = max([peak_kelly, *(max_kelly_fraction(pair_type, uncapped)
                                       for pair_type in sorted(walk_types))])

    # Named with the RESOLVED discount, the resolved band and the population.
    # A default run emits this line once per swept k, and a band sweep once
    # per (band, k, population) plus its split-half and ex-top runs, so
    # without all three a reader could not tell which simulation a trade
    # count belonged to (TS-21); every prefix up to the ':' is unique within
    # one sweep — k and band are printed through _exact_label, so an off-grid
    # value that rounds onto a grid member still prints distinctly.
    # effective_k and the resolved band, never the arguments, so the None
    # sentinels are never printed. A tier-off sweep's simulation carries
    # " with the tier floors off" after the band, so the two families never
    # share a prefix — no colon in it (the prefix ends at the first ':'). A
    # cap other than BUDGET_FRACTION is named after the population, BEFORE
    # the colon (", cap 35%" / ", no cap" — injective, so the prefix stays
    # unique across caps too); the default cap adds nothing, so every pre-cap
    # line is byte-identical and the population stays the last ", "-separated
    # field of a default-cap prefix that does not add to held pairs. A run
    # that adds to and trims held pairs (the Rebalance family's) names it
    # ", rebalancing" after the cap; one that only adds ends on ", adding to
    # held pairs" there, and one that only trims names ", trimming to Kelly"
    # after the sell level — so no two of them share a prefix. A minimum
    # price move (" only after a 10c price move", _move_label) follows
    # whichever of the three the run has, so it always sits beside what
    # waits for it, and "Rebalance until" (", until 7 days before maturity",
    # _until_label) follows that. The lazy size-cap runs are quiet (DEBUG).
    move_label = (("" if min_move is None else _move_label(min_move))
                  + ("" if until_days is None else _until_label(until_days)))
    if add_to_held and trimming:
        held_label, trim_label = ", rebalancing" + move_label, ""
    elif add_to_held:
        held_label, trim_label = ", adding to held pairs" + move_label, ""
    elif trimming:
        held_label, trim_label = "", ", trimming to Kelly" + move_label
    else:
        held_label = trim_label = ""
    # A run given per-category k tables names its all-time table in place of
    # the k, which sized none of its pairs
    k_label = ("k=" + _exact_label(effective_k, ".3f") if day_tables is None
               else f"per-category k (table {day_tables.all_time.digest})")
    run_label = "{}, band {}{}, {}{}{}{}{}".format(
        k_label,
        _band_label((band_lo, band_hi)),
        " with the tier floors off" if tier_floors is False else "",
        population,
        "" if cap == BUDGET_FRACTION else f", {_cap_label(cap)}",
        held_label,
        "" if sell_level is None else f", {_sale_label(sell_level, min_days)}",
        trim_label,
    )
    # Once per pair per Monday the Kelly gate skipped for a stale quote
    # (silent at zero)
    if stale_mondays:
        logging.log(
            logging.DEBUG if quiet else logging.INFO,
            "Mondays skipped because a market's quote had not moved or traded for "
            "over %s hours (%s): %d",
            _stale_hours_text(stale_limit), run_label, stale_mondays,
        )
    # Once per position per checkpoint a stale quote held a sale back, and
    # once per pair per checkpoint a Kelly trim (silent at zero)
    if stale_sales:
        logging.log(
            logging.DEBUG if quiet else logging.INFO,
            "Sales held back because a market's quote had not moved or traded for "
            "over %s hours (%s): %d",
            _stale_hours_text(stale_on), run_label, stale_sales,
        )
    if volume_cut or volume_not_made:
        logging.log(
            logging.DEBUG if quiet else logging.INFO,
            "Fills cut to %s of the next day's volume (%s): %d trades (%d not made)",
            _share_text(volume_on), run_label, volume_cut + volume_not_made, volume_not_made,
        )
    if volume_sales:
        logging.log(
            logging.DEBUG if quiet else logging.INFO,
            "Sales held back by the volume cap (%s): %d",
            run_label, volume_sales,
        )
    if volume_trims:
        logging.log(
            logging.DEBUG if quiet else logging.INFO,
            "Kelly trims cut or held back by the volume cap (%s): %d",
            run_label, volume_trims,
        )
    if stale_trims:
        logging.log(
            logging.DEBUG if quiet else logging.INFO,
            "Kelly trims held back because a market's quote had not moved or traded for "
            "over %s hours (%s): %d",
            _stale_hours_text(stale_on), run_label, stale_trims,
        )
    # Once per pair per Monday the Kelly gate skipped for a crossed quote
    # (silent at zero)
    if crossed_mondays:
        logging.log(
            logging.DEBUG if quiet else logging.INFO,
            "Time-series Mondays skipped because a market's YES ask sat below its "
            "own YES bid (a crossed book) (%s): %d",
            run_label, crossed_mondays,
        )
    # Once per pair per Monday a busy ladder held it back (silent at zero)
    if ladder_refusals:
        logging.log(
            logging.DEBUG if quiet else logging.INFO,
            "Time-series pairs skipped on a Monday because we still held a trade on "
            "the same ladder (%s): %d",
            run_label, ladder_refusals,
        )
    # Adding to held pairs: what was added, and why an add was refused (each
    # silent at zero, and never logged with add_to_held off)
    if add_ons:
        logging.log(
            logging.DEBUG if quiet else logging.INFO,
            "Trades that added to a held pair (%s): %d",
            run_label, add_ons,
        )
    if add_on_cap_skips:
        logging.log(
            logging.DEBUG if quiet else logging.INFO,
            "Adds skipped because the held pair is already at its target size (%s): %d",
            run_label, add_on_cap_skips,
        )
    if add_on_ladder_skips:
        logging.log(
            logging.DEBUG if quiet else logging.INFO,
            "Adds skipped because another open trade is on the same ladder, or the "
            "two markets share no ladder (%s): %d",
            run_label, add_on_ladder_skips,
        )
    # Adds "Rebalance until", the wait after a trade, and the minimum price
    # move held back (each silent at zero). Real trades fall on weekly
    # checkpoints, so at a wait of a week or less the wait's counts only
    # hand-built entries
    if adds_near_maturity:
        logging.log(
            logging.DEBUG if quiet else logging.INFO,
            "Adds skipped because the held position's later market matures within "
            "%d day(s) (%s): %d",
            until_days, run_label, adds_near_maturity,
        )
    if adds_waiting:
        logging.log(
            logging.DEBUG if quiet else logging.INFO,
            "Adds skipped because the held pair traded fewer than %d days before (%s): %d",
            wait_days, run_label, adds_waiting,
        )
    if adds_held_back:
        logging.log(
            logging.DEBUG if quiet else logging.INFO,
            "Adds skipped because the held pair's price had not moved %sc since its "
            "last trade (%s): %d",
            _cap_percent(min_move), run_label, adds_held_back,
        )
    # Selling early: positions a take-profit sale sold, and pairs bought
    # again after being sold whole, by such a sale or by a Kelly trim (each
    # silent at zero)
    if positions_sold:
        logging.log(
            logging.DEBUG if quiet else logging.INFO,
            "Positions sold before they paid out (%s): %d",
            run_label, positions_sold,
        )
    if bought_again:
        logging.log(
            logging.DEBUG if quiet else logging.INFO,
            "Pairs bought again after a sale (%s): %d",
            run_label, bought_again,
        )
    # Trimming to Kelly: how many times a position was sold down, and the
    # contract pairs that sold (silent at zero)
    if positions_trimmed:
        logging.log(
            logging.DEBUG if quiet else logging.INFO,
            "Positions trimmed to their Kelly size (%s): %d (contract pairs sold: %d)",
            run_label, positions_trimmed, pairs_trimmed,
        )
    # "Rebalance until": once per held position per checkpoint its later
    # market was too near maturity for it to be looked at for a trim, whether
    # or not it was past its Kelly size there (silent at zero, and never
    # logged with no minimum)
    if trims_near_maturity:
        logging.log(
            logging.DEBUG if quiet else logging.INFO,
            "Held positions not checked for a trim because their later market matures "
            "within %d day(s) (%s): %d",
            until_days, run_label, trims_near_maturity,
        )
    # Pairs skipped for trading too recently (silent at zero). Real entries
    # and trims fall on weekly checkpoints, so at a wait of a week or less
    # only a hand-built entry dated between checkpoints is counted
    if pairs_waiting:
        logging.log(
            logging.DEBUG if quiet else logging.INFO,
            "Exact pairs the Kelly trim left alone because they traded fewer than %d "
            "days before (%s): %d",
            wait_days, run_label, pairs_waiting,
        )
    # Trimming only after a price move: once per held pair per checkpoint the
    # minimum kept it from being looked at, whether or not it was past its
    # Kelly size there (silent at zero, and never logged with no minimum)
    if held_back:
        logging.log(
            logging.DEBUG if quiet else logging.INFO,
            "Held pairs not checked for a trim, a pair counted each week its price "
            "had not moved %sc either way since its last trade (%s): %d",
            _cap_percent(min_move), run_label, held_back,
        )
    # How trades were sized: at the top of the book (no depth model, or no
    # volume data for a leg that Monday), walked books' refusals by reason,
    # and walked candidates skipped for want of cash (each silent at zero)
    if top_of_book:
        logging.log(
            logging.DEBUG if quiet else logging.INFO,
            "Trades sized at the top of the book (no depth data) (%s): %d",
            run_label, top_of_book,
        )
    if maturity_moved_trades:
        logging.log(
            logging.DEBUG if quiet else logging.INFO,
            "Scheduled close: trades whose days to maturity count from the scheduled "
            "close, not the realized one (%s): %d",
            run_label, maturity_moved_trades,
        )
    for reason in sorted(walk_refusals):
        logging.log(
            logging.DEBUG if quiet else logging.INFO,
            "Trades refused when their book was walked (%s) (%s): %d",
            reason, run_label, walk_refusals[reason],
        )
    if cash_skips:
        logging.log(
            logging.DEBUG if quiet else logging.INFO,
            "Trades skipped with no cash left for one contract pair (%s): %d",
            run_label, cash_skips,
        )
    logging.log(
        logging.DEBUG if quiet else logging.INFO,
        "Backtest complete at %s: %d trades, %d profitable",
        run_label,
        len(trades),
        sum(1 for t in trades if t.profit > 0),
    )

    # end_date is None on every eager call (today, UTC); a lazy size-cap run
    # pins its eager point's last day so neighbouring caps share one span
    equity_df = _build_equity_curve(trades, start_date, initial_balance, end_date=end_date)
    return SweepPoint(
        k=effective_k, trades=trades, equity_df=equity_df,
        # The resolved tuple when a band was given, so (0, 1) and (0.0, 1.0)
        # stamp the same scenario; None stays None ("given no band").
        spread_band=None if spread_band is None else (band_lo, band_hi),
        population=population,
        # Only an explicit False marks a tier-off point
        tier_floors=tier_floors is not False,
        size_cap=cap, peak_kelly_fraction=peak_kelly,
        add_to_held=bool(add_to_held), sell_at=sell_level,
        # A trim reads the cap too, so the cap the walk stops depending on
        # is at least the largest any trim decision depended on
        cap_free_from=max(cap_free_from, trim_floor), sell_min_days=min_days,
        # Recorded only by a run that could sell
        sales=None if sell_level is None else tuple(sale_checks),
        trim_to_kelly=trimming,
        min_move=min_move,
        # Recorded only by a run that could add to or trim held pairs
        moves=tuple(moves) if (trimming or add_to_held) else None,
        rebalance_min_days_to_maturity=until_days,
        rebalance_days_left=(tuple(rebalance_days_left) if (trimming or add_to_held)
                             else None),
        # The run given per-category k tables is named by its all-time table
        category_k_digest=None if day_tables is None else day_tables.all_time.digest,
    )


# ─── Interval-discount calibration ────────────────────────────────────────────

def _calibration_bucket(
    label: str,
    tier: float,
    observations: Sequence[CalibrationObservation],
) -> IntervalCalibrationBucket:
    """
    Reduce a set of time-series observations to one calibration report row.

    Computes the realised in-between rate, the mean market-implied in-between
    mass (the mean mid spread, CalibrationObservation.implied), and their
    ratio — the empirical interval discount k_hat, i.e. how much of the mass
    the market priced actually materialized. The one
    definition of that arithmetic: _interval_calibration builds every row of
    its report here, dashboard._khat_band, which regroups
    IntervalCalibration.observations by category, tag and spread band,
    reduces each group here too (through dashboard._khat_stat), and
    _category_k_table reduces each cell, each band and the whole of a
    per-category k table here. Reducing the
    carried tuple itself reproduces the pooled row exactly — the same
    observations in the same order through the same arithmetic — while a
    group, or a reordered or reassembled copy of the whole, agrees with it
    only to float rounding.

    Args:
        label (str): Row label for the bucket ("0-7d", "POOLED", ...).
        tier (float): Price tier for the bucket, or 0.0 for the pooled row,
            which spans every tier (see IntervalCalibrationBucket.tier).
        observations (Sequence[CalibrationObservation]): The bucket's
            candidates, a list or a tuple. May be empty, which yields a
            zeroed row rather than a division error.

    Returns:
        IntervalCalibrationBucket: The row. empirical_k is None whenever
            mean_implied is not strictly positive — with a zero or negative
            mean mid spread (only entries whose earlier quote is crossed can
            pull it there; see CalibrationObservation.implied) the ratio is
            undefined, and reporting it as 0.0 would read as "the market
            overstated everything" rather than "not measurable".
    """
    n = len(observations)
    if n == 0:
        # Reachable only for the pooled row (empty gap bands are dropped by
        # the caller), when every time-series candidate was a premise
        # violation. Report the shape rather than dividing by zero.
        return IntervalCalibrationBucket(
            label=label, tier=tier, n=0,
            realised_rate=0.0, mean_implied=0.0, empirical_k=None,
        )

    realised_rate = sum(1 for o in observations if o.in_between) / n
    mean_implied  = sum(o.implied for o in observations) / n
    empirical_k   = realised_rate / mean_implied if mean_implied > 0 else None
    return IntervalCalibrationBucket(
        label=label, tier=tier, n=n,
        realised_rate=realised_rate, mean_implied=mean_implied,
        empirical_k=empirical_k,
    )


def _in_between_forecast(implied: float, k: float) -> float:
    """
    The forecast chance that a time-series candidate settles in between, as the scores read it.

    The strategy's chance of profit is config.time_series_profit_prob (1 − k
    × the mid spread), so its forecast of the in-between outcome, the one
    loss, is 1 minus that. The scores need a chance strictly between 0 and 1
    (log loss takes its logarithm), so it is held inside
    [FORECAST_SCORE_PROB_FLOOR, 1 − FORECAST_SCORE_PROB_FLOOR].

    Args:
        implied (float): The candidate's mid spread at entry, in dollars
            (CalibrationObservation.implied).
        k (float): The interval discount scored, in [0, 1]: a run's k is
            above 0, while a per-category k table's cell can be 0
            (_category_k_results scores each cell's k).

    Returns:
        float: The held forecast, in [FORECAST_SCORE_PROB_FLOOR,
            1 − FORECAST_SCORE_PROB_FLOOR].
    """
    forecast = 1.0 - time_series_profit_prob(implied, k)
    return min(max(forecast, FORECAST_SCORE_PROB_FLOOR), 1.0 - FORECAST_SCORE_PROB_FLOOR)


def _forecast_score_sums(
    observations: Sequence[CalibrationObservation],
    k: float | None,
) -> tuple[float, float] | None:
    """
    Add up how far the forecast k × mid spread fell from what happened, two ways.

    The one definition of the backtest's forecast scores: the Brier score and
    the log loss the dashboard shows are these sums divided by the number of
    observations (_forecast_scores). They are sums, not means, so the
    dashboard can pool several groups (several tags) by adding their sums
    and dividing by their combined count. Each observation's forecast is
    _in_between_forecast(o.implied, k) and its outcome 1 when it settled in
    between, else 0.

    Args:
        observations (Sequence[CalibrationObservation]): The candidates
            scored, the same population k-hat is measured over.
        k (float | None): The interval discount the forecast uses. None when
            it is not known.

    Returns:
        tuple[float, float] | None: (sum of squared errors, sum of log
            losses): each squared error is (forecast − outcome)², each log
            loss −ln(forecast) for one that settled in between and
            −ln(1 − forecast) for one that did not. None when k is None.
    """
    if k is None:
        return None
    squared = logs = 0.0
    for o in observations:
        forecast = _in_between_forecast(o.implied, k)
        outcome = 1.0 if o.in_between else 0.0
        squared += (forecast - outcome) ** 2
        logs -= math.log(forecast if o.in_between else 1.0 - forecast)
    return squared, logs


def _forecast_scores(
    observations: Sequence[CalibrationObservation],
    k: float | None,
) -> tuple[float, float] | None:
    """
    The Brier score and the log loss of the forecast k × mid spread over a group of candidates.

    Both score each candidate's forecast chance of settling in between
    against what happened and average over the group; lower is better for
    both. The Brier score is the mean squared error (0 is perfect, and a
    forecast of 0.5 for every candidate scores 0.25); the log loss punishes
    a confident miss far more. Unlike k-hat, which compares only the
    average forecast with the average outcome, they score each candidate on
    its own, so a forecast that is right on average but wrong pair by pair
    scores worse.

    Args:
        observations (Sequence[CalibrationObservation]): The candidates.
        k (float | None): The interval discount the forecast uses.

    Returns:
        tuple[float, float] | None: (Brier score, log loss). None with no
            observation or no k.
    """
    return _mean_forecast_scores(_forecast_score_sums(observations, k), len(observations))


def _mean_forecast_scores(sums: tuple[float, float] | None, n: int) -> tuple[float, float] | None:
    """
    Turn _forecast_score_sums' sums over n candidates into the two scores.

    Args:
        sums (tuple | None): (sum of squared errors, sum of log losses), or
            None when there is no k.
        n (int): The candidates the sums run over.

    Returns:
        tuple[float, float] | None: (Brier score, log loss): each sum divided
            by n. None with no sums or no candidate.
    """
    if sums is None or n <= 0:
        return None
    return sums[0] / n, sums[1] / n


def _record_event_ticker(entry: dict) -> str:
    """
    The event ticker a k-hat observation of this entry is filed under.

    Market A's event ticker as the entry carries it: the earlier leg, as
    _find_entry ordered the pair, and the one BacktestTrade.event_ticker
    records for a traded pair, so a report files an observation under the
    same series its trade would be filed under. _interval_calibration reads
    every observation's event ticker here, and _record_category reads every
    candidate's here too: the per-category k tables file an observation by
    its event ticker (_observation_category) and the simulation files the
    candidate by the same one, so a candidate and its observation always
    land in one row of a table.

    Args:
        entry (dict): One prepared record's "entry" (_find_entry's result),
            whose "mA" is the earlier market's record.

    Returns:
        str: The event ticker. "" when the record carries none, or carries
            one that is not a string (only a hand-edited cache can hold one):
            read as absent rather than raising out of infer_category and
            ending the whole sweep, the fail-safe reading
            scanner.event_series gives the same field.
    """
    raw_event = entry["mA"].get("event_ticker")
    return raw_event if isinstance(raw_event, str) else ""


def _record_category(entry: dict, series_categories: Mapping | None) -> str | None:
    """
    Name the Kalshi category a prepared record's pair is filed under; None when it has none.

    historical.listed_category of the record's event ticker
    (_record_event_ticker: market A's, the earlier market's), the category
    Kalshi's /series listing gives its series. It is the rule live runs file
    a pair by (main._with_categories, seller._trim_one), and the tables file
    this record's k-hat observation by the same rule on the same event
    ticker (_observation_category), so the candidate reads its k from the
    row its own observation counts in. _simulate_at_discount calls it once
    per record.

    Args:
        entry (dict): One prepared record's "entry" (_find_entry's result),
            whose "mA" is the earlier market's record.
        series_categories (Mapping | None): Kalshi's /series listing
            (historical.load_series_categories' map), or None.

    Returns:
        str | None: The listed category ("Uncategorised" for a series listed
            with a blank one); None when the listing is missing or empty,
            lacks the series, or the event ticker is blank.
    """
    # The one filing rule, shared with live runs; never a guess from the ticker
    return listed_category(_record_event_ticker(entry), series_categories)


def _settled_utc_date(value: object) -> date | None:
    """
    The UTC date of a market's settlement time, for the day its outcome became known.

    _interval_calibration reads each market's "settlement_ts" here to set a
    k-hat observation's known_on. A time written with an offset is moved to
    UTC first; one written with none is read as UTC already (Kalshi writes
    its settlement times in UTC, ending in "Z"). So the date is the UTC day
    the market settled on, whatever offset the time was written in.
    _parse_iso_date, which the simulation reads a trade's exit date with,
    takes the date in the time's own offset instead. The two agree on every
    time whose own date is its UTC date, Kalshi's "Z" times among them. They
    differ only when the offset carries the time across midnight, and then
    the own-offset date can be too early for a table: a time written with an
    offset below about -16:00 can name a date before the Monday whose 09:00
    Pacific checkpoint it settled after, and a table for that Monday would
    then count an outcome that was not yet known there.

    Args:
        value (object): A market record's "settlement_ts": an ISO 8601 time
            such as "2026-03-02T02:00:00Z", or whatever else the record holds.

    Returns:
        date | None: The UTC date. None when the value is missing, empty,
            not a string or cannot be read as a time, or when moving it to
            UTC would pass the first or last date Python can hold. Never
            raises.
    """
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value)
        # Moved to UTC when an offset is written; read as UTC when none is
        return (moment.astimezone(UTC) if moment.tzinfo is not None else moment).date()
    except (ValueError, OverflowError):
        return None


def _interval_calibration(
    raw_entries: list[dict],
    spread_min: float | None = None,
    *,
    tier_floors: bool = True,
) -> IntervalCalibration | None:
    """
    Measure the empirical interval discount k over the prepared entries.

    The time-series bet loses exactly one settlement cell: the event first
    happens BETWEEN the two deadlines (earlier NO, later YES). The market's
    price of that cell is the mid spread: the later market's midpoint minus
    the earlier one's, a market's midpoint being halfway between its YES ask
    and its YES bid (config.time_series_mid_spread, DR-78). The forecast
    (config.time_series_profit_prob) believes only
    TIME_SERIES_INTERVAL_PROB_DISCOUNT of that price; this function measures
    the fraction that actually materialized:

        k_hat = P(earlier NO, later YES) / mean(mid spread)

    pooled and per deadline-gap band, so an operator can compare the hand-set
    constant against what the history did. k_hat and the forecast's k are
    fractions of the same quantity, so they compare directly.

    The population is deliberately k-INDEPENDENT: it reads the prepared
    entries directly (_prepare_entries()' output, or one spread band's
    _entries_for_band() output inside a sweep), NOT _simulate_at_discount()'s
    surviving candidates, so it is NOT filtered by the Kelly gate. Filtering
    by Kelly would make the estimate circular — the in-between rate would be
    measured only among the pairs the CURRENT k already liked, so a wrong k
    would confirm itself. Being k-independent also means one computation is
    valid for every k at one band, which is why BacktestSweep holds one of
    these per band rather than each SweepPoint holding its own. It is not
    band-independent: a band decides which pairs enter at all. It reads each
    pair's mid spread at its first qualifying Monday's quotes (the entry's own
    pA, nA, pB and nB), never at the Monday a simulation trades it on: that
    Monday depends on k, so using it would bring back the circularity
    described above. A first Monday whose quote is crossed (a market's YES
    ask below its own YES bid) is measured like any other, at its mid
    spread, though the Kelly gate never trades a crossed Monday.

    Two properties of the population to keep in mind when reading the number:

      - Premise violations (earlier YES, later NO) are excluded from the
        denominator entirely. Such a pair is most likely not a cumulative-
        deadline pair at all (a wording false negative), though a genuinely
        nested pair ordered on an early REALIZED close, or strike-blind
        grouping on a cache without subtitles, can also land here (DR-72).
        Either way it is neither a clean in-between event nor a valid
        non-event, and leaving it in would bias the rate in an arbitrary
        direction, so it is excluded regardless of which cause produced it.
        They are counted separately on the result. That count is NOT the
        same quantity
        as _simulate_at_discount()'s `premise_violations`, whose WARNING is
        emitted per simulated discount: that counter sits AFTER the Kelly
        gate, so it sees only Kelly-passing candidates and is generally
        SMALLER than this one. Two different populations, two different names,
        neither a bug in the other.
      - It is conditional on the strategy's own entry filters — only pairs
        whose YES-ask gap already cleared its tier ever produced an entry.
        That is a feature, not a sampling flaw: it is exactly the conditional
        distribution the live sizer faces under the same entry rule, so k_hat
        is measured on the population TIME_SERIES_INTERVAL_PROB_DISCOUNT is
        applied to, and against the quantity it multiplies. One pair's mid
        spread can still be zero or negative, but only when its earlier
        market's quote is crossed (see CalibrationObservation.implied), so a
        bucket's mean can be too, and then it reports no k_hat
        (_calibration_bucket).

    Args:
        raw_entries (list[dict]): Prepared entries (_prepare_entries() output,
            or one band's _entries_for_band() output) — one record per pair
            that produced an entry. A record of any pair type other than
            time-series is ignored: only a time-series pair has an in-between
            cell and a deadline gap, and the backtest refuses any other.
        spread_min (float | None): The backtest spread band's FLOOR the
            entries were detected under, handed to
            config.min_price_diff_for_gap so each gap band's `tier` is the
            floor its entries actually cleared — max(tier, spread_min). None
            (default) labels the deadline-gap tiers alone, which is also what
            the default band's floor of 0.0 labels. Labelling only: it filters
            nothing, since the band already acted inside _find_entry.
        tier_floors (bool): Keyword-only, labelling only, like spread_min:
            whether the entries were detected with the deadline-gap tiers
            applied. False (a tier-off sweep's calibrations) labels each gap
            band with the floor alone — the only floor those entries cleared —
            so at a floor of 0.0 every bucket's tier is 0.0. A renderer that
            follows IntervalCalibrationBucket.tier's `tier <= 0` sentinel —
            _log_interval_calibration's "-", the dashboard's calibration
            tables — would print such a bucket's tier like the pooled row's,
            because there is no floor to print: that is the documented
            reading of the sentinel. No tier-off calibration is logged today
            (only the primary band's tier-on calibration is). True (default)
            labels max(tier, spread_min).

    Returns:
        IntervalCalibration | None: The report — carrying, on `observations`,
            the candidates its pooled row was computed over, so a report can
            regroup them — or None when there is nothing
            to report — no time-series candidate produced a usable
            observation AND none was excluded as a premise violation (the
            codebase's return-None-on-nothing-to-say convention). Unlike most
            such conventions here, this None is NOT silent at the caller
            (DR-72): _log_interval_calibration logs one explanatory line for
            it rather than nothing at all.
    """
    observations: list[CalibrationObservation] = []
    excluded = 0

    for rec in raw_entries:
        # Only a time-series record has an in-between cell and a deadline
        # gap; the backtest refuses any other type, so none is measured.
        if rec["pair_type"] != "time_series":
            continue

        entry = rec["entry"]
        mA, mB = entry["mA"], entry["mB"]
        outcome_a = mA.get("result", "")
        outcome_b = mB.get("result", "")

        # A missing or non-binary settlement cannot be classified as
        # in-between or not, so it can be neither numerator nor denominator.
        if outcome_a not in ("yes", "no") or outcome_b not in ("yes", "no"):
            continue

        # Earlier YES with later NO is impossible for a cumulative-deadline
        # pair: most likely the grouping admitted a non-cumulative one (a
        # wording false negative), though a genuinely nested pair inverted by
        # early-REALIZED-close leg ordering can land here too (DR-72).
        # Excluded from the denominator and counted for the report either way.
        if outcome_a == "yes" and outcome_b == "no":
            excluded += 1
            continue

        # Market A's event ticker, so a report files the observation under
        # the series its trade would be filed under ("" when it is missing,
        # and when it is not a string, which would otherwise raise out of
        # infer_category)
        event_ticker = _record_event_ticker(entry)
        # The UTC date each market settled on (None when its settlement time
        # cannot be read): the outcome was known once both had settled
        settled_a = _settled_utc_date(mA.get("settlement_ts"))
        settled_b = _settled_utc_date(mB.get("settlement_ts"))
        observations.append(CalibrationObservation(
            # Carried out of _find_entry rather than recomputed, so a
            # candidate is always bucketed under the very gap its price tier
            # and the MAX_DEADLINE_GAP_DAYS cutoff were applied on.
            gap_days=entry["gap_days"],
            # The market's in-between chance at the midpoints, from the first
            # qualifying Monday's four quotes: the input the forecast's k
            # multiplies (config.time_series_mid_spread, DR-78), so k-hat and
            # k are fractions of one quantity
            implied=time_series_mid_spread(entry["pA"], entry["nA"],
                                           entry["pB"], entry["nB"]),
            in_between=(outcome_a == "no" and outcome_b == "yes"),
            event_ticker=event_ticker,
            # The ticker-prefix label BacktestTrade.category carries, which a
            # report falls back to when the series has no Kalshi category
            category=infer_category(event_ticker),
            # The later of the two settlement dates, or None when either is
            # unreadable; it changes no k-hat figure here
            known_on=(None if settled_a is None or settled_b is None
                      else max(settled_a, settled_b)),
            # The first qualifying Monday, the one whose quotes implied was
            # measured at
            entry_on=entry["entry_date"],
        ))

    if not observations and not excluded:
        # Nothing measurable and nothing excluded — an empty run (or one
        # holding no time-series record). None keeps the caller from printing
        # an all-zero table
        # (the caller itself is no longer silent on None — DR-72 — it logs
        # one explanatory line instead).
        return None

    buckets: list[IntervalCalibrationBucket] = []
    for lo, hi in _CALIBRATION_GAP_BANDS:
        band = [o for o in observations
                if o.gap_days is not None and lo <= o.gap_days <= hi]
        if not band:
            # Omit empty bands rather than emitting an all-zero row.
            continue
        buckets.append(_calibration_bucket(
            f"{lo}-{hi}d",
            # Never hardcode the 0.15/0.30 tiers: read them from the same
            # helper _find_entry and the live scanner select with. A band
            # never straddles the tier boundary (see _CALIBRATION_GAP_BANDS),
            # so its upper edge names the whole band's tier. spread_min is the
            # same band floor _find_entry layered on that tier, so the label
            # is the floor these entries were actually detected under — the
            # floor alone when they were detected with the tiers off.
            min_price_diff_for_gap(hi, spread_min=spread_min, tier_floors=tier_floors),
            band,
        ))

    # 0.0 tier: the pooled row spans every band, so it has no single tier.
    pooled = _calibration_bucket(_CALIBRATION_POOLED_LABEL, 0.0, observations)
    return IntervalCalibration(
        pooled=pooled,
        buckets=buckets,
        excluded_premise_violations=excluded,
        # The very list the pooled row was reduced from, in measurement
        # order: reducing it again reproduces the pooled row exactly (a
        # regrouped or reordered copy agrees only to float rounding)
        observations=tuple(observations),
    )


def _log_interval_calibration(calibration: IntervalCalibration | None) -> None:
    """
    Log the interval-discount calibration report.

    Split from _interval_calibration() the same way scanner.check_shard_coverage
    (pure comparison) is split from main._log_shard_coverage (decides how
    loudly to report): the measurement stays testable and reusable without log
    noise, and this decides the presentation. Follows the file's summary-line
    idiom for its SUB-counts — the premise-violation line is silent at zero —
    but the top-level None case is no longer silent (DR-72): absence of a
    warning must never be the only signal (the DR-66 lesson), and a truly
    empty log line here read exactly like "nothing was logged because this
    run has not gotten here yet", indistinguishable from a hang or a crash
    upstream. calibration is None precisely when no time-series candidate
    produced a usable observation and none was excluded as a premise
    violation — see _interval_calibration's Returns — and that fact is now
    stated explicitly rather than implied by silence.

    The report is a RECOMMENDATION ONLY. Nothing in the backtester writes
    config.py or the saved live defaults, and the live sizer keeps reading
    the saved live defaults' k (or main.py's --interval-discount) whatever
    this prints.

    Args:
        calibration (IntervalCalibration | None): _interval_calibration()'s
            result. None logs one explanatory line and returns.

    Returns:
        None
    """
    if calibration is None:
        logging.info(
            "Interval-discount calibration: no time-series candidate entry "
            "with a readable settlement in this window — empirical k_hat is "
            "not measurable"
        )
        return

    logging.info(
        "Interval-discount calibration (k_hat = realised in-between rate / "
        "market-implied gap at the midpoints)"
    )
    logging.info("  %-14s%4s%9s%12s%11s%10s",
                 "bucket", "tier", "n", "realised", "implied", "k_hat")

    for b in [*calibration.buckets, calibration.pooled]:
        # tier <= 0 marks a row with no floor to print: the pooled row, which
        # spans every tier, or a tier-off bucket at a band floor of 0
        # (IntervalCalibrationBucket.tier).
        tier_txt = "-" if b.tier <= 0 else f"{b.tier:.2f}"
        k_txt = "-" if b.empirical_k is None else f"{b.empirical_k:.3f}"
        logging.info("  %-14s%4s%9d%12.4f%11.4f%10s",
                     b.label, tier_txt, b.n, b.realised_rate, b.mean_implied, k_txt)

    pooled_k = calibration.pooled.empirical_k
    logging.info(
        "  Configured k = %.3f (config.TIME_SERIES_INTERVAL_PROB_DISCOUNT) | "
        "pooled empirical k_hat = %s",
        # The CONFIG constant, not any sweep point's override: this line
        # compares the measurement against config.py's k, the one this
        # backtest defaults to (a live run sizes at the saved live defaults' k)
        TIME_SERIES_INTERVAL_PROB_DISCOUNT,
        "-" if pooled_k is None else f"{pooled_k:.3f}",
    )
    logging.info("  Recommendation only — config.py is never written by the backtester.")

    if calibration.excluded_premise_violations:
        # Summary-line idiom: silent at zero.
        logging.info(
            "  Excluded %d premise violation(s) (earlier YES / later NO) from "
            "the denominator.",
            calibration.excluded_premise_violations,
        )


# ─── Per-category k tables (DR-80) ────────────────────────────────────────────


def _table_observations(
    observations: Iterable[CalibrationObservation],
) -> list[CalibrationObservation]:
    """
    Keep the k-hat observations a per-category k table counts: those with a band and a known_on.

    An observation's band is config.category_k_band of its mid spread at its
    first qualifying Monday (CalibrationObservation.implied); a mid spread
    of PRICE_EPSILON or less has none, so it belongs in no cell. Its
    known_on is the UTC date by which both of its markets had settled; one
    with none (a settlement time that cannot be read) cannot be placed
    before or after any day, so it enters no table, the all-time one
    included. _category_k_table counts only this list, and _DayTables counts
    it to decide when the walk-forward tables start
    (CATEGORY_K_MIN_TABLE_CANDIDATES), so the two always count the same
    candidates.

    Args:
        observations (Iterable[CalibrationObservation]): The k-hat
            observations (_interval_calibration's), in any order.

    Returns:
        list[CalibrationObservation]: Those with a band and a known_on, in
            the order given.
    """
    # The band rule live runs read a pair's cell by: no band, no cell
    return [o for o in observations
            if category_k_band(o.implied) is not None and o.known_on is not None]


def _observation_category(observation: CalibrationObservation,
                          series_categories: Mapping | None) -> str | None:
    """
    Name the Kalshi category a k-hat observation is filed under; None when it has none.

    historical.listed_category of the observation's event ticker (market A's,
    the earlier market's): the category Kalshi's /series listing gives its
    series. It is the rule live runs file a pair by (main._with_categories,
    seller._trim_one), so a backtest candidate counts in the row of the
    table that a live pair of the same series reads its k from. It is the
    one way an observation is filed: _category_k_table files each one here.
    The simulation files each candidate by the same rule on the same event
    ticker (_record_category), so a candidate and its observation land in
    one row.

    Args:
        observation (CalibrationObservation): The observation.
        series_categories (Mapping | None): Kalshi's /series listing
            (historical.load_series_categories' map), or None.

    Returns:
        str | None: The listed category ("Uncategorised" for a series listed
            with a blank one); None when the listing is missing or empty,
            lacks the series, or the event ticker is blank.
    """
    # The one filing rule, shared with live runs; never a guess from the ticker
    return listed_category(observation.event_ticker, series_categories)


def _table_order(observation: CalibrationObservation) -> tuple:
    """
    Give the sort key that puts k-hat observations in the one order a per-category k table reduces them in.

    The key holds every field of the observation, so two observations that
    tie on it are equal in every field, and the same observations in any
    order sort into one list. A sum of floats can differ in its last digits
    with the order it adds in, so reducing each group of a table in this
    order gives the same observations the same table, bit for bit, whatever
    order they came in. It reads only observations _table_observations
    keeps, whose known_on is a date.

    Args:
        observation (CalibrationObservation): One kept observation.

    Returns:
        tuple: (known_on, entry_on, event_ticker, implied, in_between,
            gap_days, category), with -1 for a gap_days of None (no pair's
            deadline gap is negative).
    """
    o = observation
    return (o.known_on, o.entry_on, o.event_ticker, o.implied, o.in_between,
            -1 if o.gap_days is None else o.gap_days, o.category)


def _can_name_a_row(category: str) -> bool:
    """
    Say whether a per-category k table can hold this listed category as the name of a row.

    The rule config.KTable checks each row's name by: text that is not
    blank and that config.check_filter_name (the rule excluded categories'
    names follow) takes, which is one printable line with no spaces around
    it and never two spaces in a row. Kalshi's /series listing is kept as
    Kalshi sends it, and historical.listed_category reads only a blank
    category as "Uncategorised", so a listed category can break the rule (a
    name with a space after it, say). _category_k_table leaves such a
    category out of the rows rather than let KTable refuse the whole table;
    KTable.lookup gives a pair filed under that exact name its band's cell,
    as it does any pair of a category the table lacks, in the backtest
    (_simulate_at_discount's tables) and in live runs alike.

    Args:
        category (str): A category, as _observation_category filed one.

    Returns:
        bool: True when a row can be named so.
    """
    if not category.strip():
        # KTable refuses a blank name before check_filter_name, which takes ""
        return False
    try:
        # The rule excluded categories' names follow, which KTable checks
        # each row's name by
        check_filter_name(category, "a category's name")
    except ValueError:
        # check_filter_name's refusal of this one name, the only error it raises
        return False
    return True


def _k_table_warning(warned: set[str] | None, kind: str, message: str, *args: object) -> None:
    """
    Log one of _category_k_table's WARNINGs, at DEBUG instead once its kind has been logged for the same tables.

    _DayTables builds many tables from one set of observations and hands
    each build one set of the kinds logged, so one _DayTables logs each kind
    of WARNING once however many tables it builds; the repeats go to the
    DEBUG log. A backtest run makes one _DayTables (_category_k_results), so
    the run logs each kind at most once.

    Args:
        warned (set[str] | None): The kinds already logged at WARNING for
            these tables; a kind logged at WARNING here is added. None logs
            at WARNING every time.
        kind (str): "names" (categories left out of the rows) or "size" (a
            table too large to keep).
        message (str): The log line's format string.
        *args (object): Its arguments.
    """
    if warned is not None and kind in warned:
        logging.debug(message, *args)
        return
    logging.warning(message, *args)
    if warned is not None:
        warned.add(kind)


def _category_k_table(
    observations: Iterable[CalibrationObservation],
    series_categories: Mapping | None,
    *,
    built_from: str,
    warned: set[str] | None = None,
) -> KTable | None:
    """
    Build the per-category k table from these observations.

    Only the observations _table_observations keeps are counted: those with
    a band (config.category_k_band of the mid spread at their first
    qualifying Monday) and a known_on date. _DayTables counts that same
    list, so this table's overall count is the count its start at
    CATEGORY_K_MIN_TABLE_CANDIDATES reads. Each is filed by
    _observation_category, which is historical.listed_category of its event
    ticker (the rule live runs file pairs by); one whose series the listing
    lacks counts toward its band's and the overall k only. Each cell's,
    band's and the overall k-hat come from _calibration_bucket, the one
    k-hat definition, bounded to 0-1: a k-hat above 1 gives a k of 1, and a
    k-hat of 0 gives a k of 0. A cell whose count is strictly below the
    30th percentile (CATEGORY_K_MIN_COUNT_PERCENTILE, numpy.percentile,
    linear) of the counts of the category cells that hold any observation
    takes its band's k; a band with no observation takes the overall k.

    Each group is reduced in one order (_table_order), so the same
    observations in any order give the same table, bit for bit.

    A listed category that cannot name a row (_can_name_a_row: blank, spaces
    around it, two spaces in a row, or not printable) forms no row: its
    observations count toward their band's and the overall k, and a pair
    filed under it reads its band's k (KTable.lookup finds no row of that
    name), in the backtest and in live runs alike. One WARNING names such
    categories once the table is built.

    Args:
        observations (Iterable[CalibrationObservation]): The k-hat
            observations (_interval_calibration's), in any order.
        series_categories (Mapping | None): Kalshi's /series listing
            (historical.load_series_categories' map); None or empty when it
            could not be read.
        built_from (str): One printable line naming what the table was
            measured on (KTable.built_from).
        warned (set[str] | None): The kinds of WARNING already logged for
            the tables this build is one of (_k_table_warning): a kind in it
            is logged at DEBUG instead. A _DayTables hands every build it
            makes the same set. None (the default) logs every WARNING.

    Returns:
        KTable | None: The table. None when series_categories is None or
            empty (Kalshi's listing could not be read: a table filed by
            guesses would not match what live runs look up; nothing is
            logged here, since _category_k_results checks the listing first
            and logs the run's one WARNING for it), when no observation is
            kept, and when the table's compact JSON would be over
            config.K_TABLE_MAX_BYTES (KTable's config.KTableTooLarge; one
            WARNING names its size and the limit). When the all-time table
            is None, _category_k_results does not run the per-category k
            option; a walk-forward table that is None leaves its days with
            no table, on which nothing is bought, added to or trimmed.

    Raises:
        ValueError: If built_from is not one printable line (KTable's
            refusal), when a table is built.
    """
    if not series_categories:
        return None
    # One order for every group, whatever order the observations came in
    kept = sorted(_table_observations(observations), key=_table_order)
    if not kept:
        return None
    by_band: list[list[CalibrationObservation]] = [[] for _ in range(CATEGORY_K_BAND_COUNT)]
    by_category: dict[str, list[list[CalibrationObservation]]] = {}
    left_out: Counter[str] = Counter()
    for o in kept:
        # Every kept observation has a band (_table_observations)
        band = category_k_band(o.implied)
        by_band[band].append(o)
        # The rule live runs file a pair by: a series the listing lacks has
        # no category, and counts toward its band's and the overall k only
        category = _observation_category(o, series_categories)
        if category is None:
            continue
        if not _can_name_a_row(category):
            left_out[category] += 1
            continue
        by_category.setdefault(
            category, [[] for _ in range(CATEGORY_K_BAND_COUNT)])[band].append(o)

    # Every k-hat through the one definition, read as the cell's measured
    # k-hat; a cell that uses its own k-hat holds it at 1 at most
    overall_khat = _calibration_bucket("all", 0.0, kept).empirical_k
    overall = KCell(count=len(kept), measured=overall_khat, k=min(1.0, overall_khat),
                    source="own")
    bands: list[KCell] = []
    for band, group in enumerate(by_band):
        if group:
            khat = _calibration_bucket(f"band {band}", 0.0, group).empirical_k
            bands.append(KCell(count=len(group), measured=khat, k=min(1.0, khat),
                               source="own"))
        else:
            # A band with no observation reads the overall k
            bands.append(KCell(count=0, measured=None, k=overall.k, source="overall"))
    # The fewest observations a category cell needs to use its own k-hat:
    # the 30th percentile of the counts of the category cells holding any
    counts = [len(group) for row in by_category.values() for group in row if group]
    min_count = (float(np.percentile(counts, CATEGORY_K_MIN_COUNT_PERCENTILE, method="linear"))
                 if counts else 0.0)
    rows = []
    for name in sorted(by_category):
        row = []
        for band, group in enumerate(by_category[name]):
            khat = (_calibration_bucket(f"{name} band {band}", 0.0, group).empirical_k
                    if group else None)
            if group and len(group) >= min_count:
                row.append(KCell(count=len(group), measured=khat, k=min(1.0, khat),
                                 source="own"))
            else:
                # Too few observations, or none: the band's k
                row.append(KCell(count=len(group), measured=khat, k=bands[band].k,
                                 source="band"))
        rows.append((name, tuple(row)))

    try:
        # KTable checks every rule a table must keep and measures its JSON
        table = KTable(cells=tuple(rows), bands=tuple(bands), overall=overall,
                       min_count=min_count, built_from=built_from)
    except KTableTooLarge as exc:
        # The table is built and its size refusal caught, rather than its
        # JSON measured first, so the size is measured by KTable's own rule.
        # Only that refusal is caught: every other rule KTable checks holds
        # here by construction (each row's name passed _can_name_a_row,
        # KTable's own rule), so any other refusal (a built_from that is not
        # one printable line, say) is a plain ValueError and is raised,
        # never taken for a table too large to keep
        _k_table_warning(warned, "size", "Per-category k: no table built from %s: %s",
                         built_from, exc)
        return None
    if left_out:
        _k_table_warning(
            warned, "names",
            "Per-category k: %d Kalshi categor%s formed no row of the table built from %s, "
            "since a row's name must be one printable line, not blank, with no spaces around "
            "it and never two spaces in a row: %s. Their candidates count toward their band's "
            "and the overall k, and a pair filed under one reads its band's k",
            len(left_out), "y" if len(left_out) == 1 else "ies", built_from,
            ", ".join(f"{name!r} ({count} candidate{'' if count == 1 else 's'})"
                      for name, count in sorted(left_out.items())))
    return table


class _DayTables:
    """
    The per-category k table each day reads: once 100 candidates have settled, the one built from those settled before it.

    Holds _table_observations' list sorted by known_on (a stable sort), and
    the all-time table built from that whole list. table_on(day) counts
    those with known_on < day (bisect). Below CATEGORY_K_MIN_TABLE_CANDIDATES
    (100) it returns the all-time table (None when there is none); from
    there on, the table built from exactly those observations, once per
    distinct count: a walk-forward table is built the first time a day asks
    for its count, and every day with that count gets that one table. So a
    walk-forward table never counts an outcome known on its day or after
    it, while the all-time table, read before 100 are known, counts every
    outcome, later ones included. Defined for every day, so no day a caller
    asks for is missing. It hands out tables only: a simulation given it
    (_simulate_at_discount's day_tables) reads table_on and all_time alone,
    and builds each day's settings from its own (its Kelly gate, its sizing
    and its Kelly trims read each pair's k from the day's table), so a test
    can hand a simulation any object with those two.

    first_walk_forward_day is the first day that reads a walk-forward table
    (the day after the 100th known_on in that order), or None when fewer
    than 100 are known (or when the 100th's known_on is the last date
    Python can hold, which has no day after it); walk_forward_on(day) says
    whether a day reads one.

    Every table here files its observations through the one listing handed
    in, and all of them share one record of the WARNINGs logged
    (_category_k_table's warned), so together they log at most one WARNING
    about categories left out of the rows and one about a table too large
    to keep, however many tables are built. _category_k_results makes the
    run's one _DayTables and reads its counts (candidate_count, observations
    and known_before), so the counts it reports are the ones the tables were
    built from. When the all-time table exists and 100 candidates settled
    before the run's last Monday, it also hands it to each of per-category
    k's four runs, and reads walk_forward_on and table_on at each
    candidate's pricing Monday to score the table's forecast.
    """

    def __init__(self, observations: Iterable[CalibrationObservation],
                 series_categories: Mapping | None, *, built_from: str) -> None:
        """
        Keep the observations the tables count, in the order their outcomes became known, and build the all-time table.

        Args:
            observations (Iterable[CalibrationObservation]): The k-hat
                observations (_interval_calibration's), in any order.
            series_categories (Mapping | None): Kalshi's /series listing;
                None or empty when it could not be read, and then no day
                gets a table.
            built_from (str): One printable line naming what the backtest
                measured: the all-time table's KTable.built_from, which each
                walk-forward table's extends with the count it was built
                from and the last known_on it counted.

        Raises:
            ValueError: If built_from is not one printable line (KTable's
                refusal), when the all-time table is built.
        """
        # A stable sort by the day each outcome became known, so the
        # observations known before any day are the list's first ones
        self._kept = sorted(_table_observations(observations), key=lambda o: o.known_on)
        self._known_on = [o.known_on for o in self._kept]
        self._built_from = built_from
        # Every table files through the one listing, handed on whole, and
        # each kind of WARNING is logged once for all of them
        self._build = functools.partial(_category_k_table, series_categories=series_categories,
                                        warned=set())
        self._all_time = self._build(self._kept, built_from=built_from)
        # Each walk-forward table built so far, by the count it was built from
        self._walk_forward: dict[int, KTable | None] = {}

    @property
    def all_time(self) -> KTable | None:
        """
        The table built from every kept observation, which each day reads before the walk-forward tables start.

        Returns:
            KTable | None: The table; None when there is none (no listing,
                no kept observation, or one too large to keep).
        """
        return self._all_time

    @property
    def candidate_count(self) -> int:
        """
        How many observations the tables count: those with a band and a known_on (_table_observations).

        Returns:
            int: The count; the all-time table's overall count when there is
                one.
        """
        return len(self._kept)

    @property
    def observations(self) -> tuple[CalibrationObservation, ...]:
        """
        The observations the tables count (_table_observations'), in the order their outcomes became known.

        Returns:
            tuple[CalibrationObservation, ...]: candidate_count observations,
                sorted by known_on (a stable sort).
        """
        return tuple(self._kept)

    def known_before(self, day: date) -> int:
        """
        Count the observations the tables count whose outcome was known before a day.

        The count table_on reads a day's table by: those with known_on < day,
        an outcome known on the day itself not counted.

        Args:
            day (date): Any day.

        Returns:
            int: The count, from 0 to candidate_count.
        """
        # The list is in known_on order, so the ones known before the day come first
        return bisect.bisect_left(self._known_on, day)

    @property
    def first_walk_forward_day(self) -> date | None:
        """
        The first day that reads a walk-forward table: the day after the 100th known_on.

        Returns:
            date | None: The day; None when fewer than
                CATEGORY_K_MIN_TABLE_CANDIDATES observations are kept, or
                when the 100th's known_on is the last date Python can hold
                (9999-12-31, which no real settlement falls on), which has
                no day after it.
        """
        if len(self._kept) < CATEGORY_K_MIN_TABLE_CANDIDATES:
            return None
        last_needed = self._known_on[CATEGORY_K_MIN_TABLE_CANDIDATES - 1]
        return None if last_needed == date.max else last_needed + timedelta(days=1)

    def walk_forward_on(self, day: date) -> bool:
        """
        Say whether a day reads a walk-forward table rather than the all-time one.

        Args:
            day (date): The day.

        Returns:
            bool: True from first_walk_forward_day on; False before it, and
                on every day when it is None.
        """
        first = self.first_walk_forward_day
        return first is not None and day >= first

    def table_on(self, day: date) -> KTable | None:
        """
        Return the per-category k table a day reads.

        Counts the kept observations known before the day (known_on < day).
        Below CATEGORY_K_MIN_TABLE_CANDIDATES that is the all-time table;
        from there on, the table built from exactly those observations,
        built the first time a day asks for that count and kept for every
        later day with the same count.

        Args:
            day (date): Any day.

        Returns:
            KTable | None: The table; None when there is none (no listing,
                no kept observation, or one too large to keep).
        """
        # How many outcomes were known before the day (an outcome known on
        # the day itself is not)
        count = self.known_before(day)
        if count < CATEGORY_K_MIN_TABLE_CANDIDATES:
            return self._all_time
        if count not in self._walk_forward:
            # Named by its count and the last day it counted, never by the
            # day asked, so every day with this count reads one table
            last = self._known_on[count - 1]
            self._walk_forward[count] = self._build(
                self._kept[:count],
                built_from=(f"{self._built_from}; walk-forward: the {count:,} candidates "
                            f"settled by {last.isoformat()}"))
        return self._walk_forward[count]


def _category_k_results(
    entries: list[dict],
    *,
    start_date: date,
    initial_balance: float,
    end_date: date | None,
    series_categories: Mapping | None,
    live_cap: float | None,
    run_cap: float,
    single_k: float,
) -> CategoryKResults | None:
    """
    Build per-category k's tables from the backtest's own candidates, run its four runs and score its forecast.

    Per-category k (DR-80) sizes, adds to and trims each pair at the k
    measured on its own Kalshi category's candidates in the band of its mid
    spread, rather than at one k for every pair. _sweep_from_candidates
    calls this once per run with category_k_sweep on, after the primary
    point, handing it the entries found under per-category k's own rules
    (config.CATEGORY_K_FIXED_TOGGLES: tier floors off, spread band 0-1,
    "Skip if closing within" off), each already carrying its quotes.

      1. The k-hat observations of those entries (_interval_calibration)
         go into the run's one _DayTables, which builds the all-time table
         from every one with a band and a settlement day, and a
         walk-forward table for each Monday once
         CATEGORY_K_MIN_TABLE_CANDIDATES (100) have settled before it.
      2. When fewer than 100 settled before the run's last Monday (the last
         config.SCHEDULED_RUN weekday from start_date to the day the
         curves end, listed by _sale_checkpoints, as the simulation lists
         its checkpoints), no Monday would read a walk-forward table, so
         every figure would rest on outcomes that came later: nothing is run
         or scored, and the result keeps the all-time table and its counts.
      3. Otherwise four runs, each a direct _simulate_at_discount call
         handed the _DayTables, at the fixed rules, with no selling and no
         minimum price move: Rebalance no, and Rebalance yes (adding to and
         trimming held pairs) until maturity and until each other "Rebalance
         until" choice of config.REBALANCE_MATURITY_DAYS (1 and 7 days).
         They run at the saved live defaults' per-trade cap when the run
         read them (live_cap), otherwise at the run's own (run_cap), and
         their curves end on end_date, the day the run's primary curve ends.
      4. The forecast scores, over the scored set (see CategoryKResults):
         each candidate's k is config.pair_interval_discount under the
         table of the Monday that priced it (its entry_on), at its listed
         category (_observation_category, never
         CalibrationObservation.category, a label guessed from the ticker)
         and its mid spread. The table's forecast is summed one group per k
         through _forecast_score_sums, and the single k's over the same set.

    The four runs' points are kept on the result alone, and nothing else of
    the sweep reads them: the families and checks that re-simulate a point
    at its k (a CapSweep cell, the split-half and excluding-top-event
    checks) would re-simulate one at the run's single k, which sized no pair
    of these runs.

    Logs one INFO line with the table, its counts, the cap, each run's
    return and the scores; one INFO line instead when the option is not run
    or no table is built; one WARNING when Kalshi's category listing could
    not be read.

    Args:
        entries (list[dict]): The records found under per-category k's
            rules, each carrying its quotes (_attach_leg_quotes).
        start_date (date): The backtest's start date.
        initial_balance (float): The balance each run starts from, in dollars.
        end_date (date | None): The day every run's curve ends on (the run's
            primary curve's last day); None reads today (UTC), as a
            simulation does.
        series_categories (Mapping | None): Kalshi's /series listing
            (historical.load_series_categories' map); None or empty when it
            could not be read.
        live_cap (float | None): The saved live defaults' per-trade cap, as
            a fraction; None when the run read no saved defaults.
        run_cap (float): The run's own per-trade cap (its primary point's).
        single_k (float): The run's own k (its primary point's resolved k),
            in (0, 1]: stamped on each run's point and scored against the
            table.

    Returns:
        CategoryKResults | None: The results; their runs and score sums are
            None when the option was not run. None when no table could be
            built: the listing could not be read, no candidate had a band and
            a settlement day, or the all-time table was too large to keep.

    Raises:
        ValueError: From _simulate_at_discount for a bad cap or k, or from
            _resolve_maturity_days for a bad REBALANCE_MATURITY_DAYS.
    """
    if not series_categories:
        # A table filed by guesses would not match the category a live pair
        # reads its k by, so none is built
        logging.warning("Per-category k: no table was built because Kalshi's category listing "
                        "could not be read; the option is not run")
        return None
    # Every candidate the option measures: the k-hat observations of its own
    # entries (labelled with the tier floors off, the rule they were found under)
    calibration = _interval_calibration(entries, tier_floors=False)
    observations = () if calibration is None else calibration.observations
    # The last day the runs cover; a simulation handed none reads today (UTC)
    last_day = datetime.now(UTC).date() if end_date is None else end_date
    fixed = CATEGORY_K_FIXED_TOGGLES
    built_from = (f"backtest candidates from {start_date.isoformat()} to {last_day.isoformat()}, "
                  f"tier floors off, spread band {_band_label(fixed['spread_band'])}, "
                  "Skip if closing within off")
    # The run's one set of tables: the all-time table now, each walk-forward
    # table the first time a day asks for it
    day_tables = _DayTables(observations, series_categories, built_from=built_from)
    table = day_tables.all_time
    if table is None:
        if day_tables.candidate_count:
            # _category_k_table's WARNING has named the table's size and the limit
            logging.info("Per-category k: not run: the table built from %s is too large to keep",
                         _counted(day_tables.candidate_count, "candidate", "candidates"))
        elif observations:
            logging.info("Per-category k: no table was built: none of the %s has a mid-spread "
                         "band and a settlement day the backtest can read",
                         _counted(len(observations), "candidate", "candidates"))
        else:
            logging.info("Per-category k: no table was built: its rules found no candidate "
                         "whose outcome can be measured")
        return None

    # Of the candidates the tables count (the tables' own list, never a
    # second count), those Kalshi's listing files under no category
    no_category = sum(1 for o in day_tables.observations
                      if _observation_category(o, series_categories) is None)
    # The run's Monday checkpoints, as the simulation's walk lists them, and
    # how many read the all-time table
    mondays = _sale_checkpoints(start_date, last_day)
    last_monday = mondays[-1] if mondays else None
    first_walk_forward = day_tables.first_walk_forward_day
    # Settled before the last Monday: the count a table that Monday would be built from
    settled_before = 0 if last_monday is None else day_tables.known_before(last_monday)
    category_cells = [cell for _name, row in table.cells for cell in row]
    cap, cap_source = ((live_cap, _LIVE_RULE_LABEL) if live_cap is not None
                       else (run_cap, "the run's own"))
    results = CategoryKResults(
        table=table, runs=None, first_walk_forward_day=first_walk_forward,
        last_monday=last_monday,
        all_time_mondays=sum(1 for day in mondays if not day_tables.walk_forward_on(day)),
        candidates=len(observations), table_candidates=day_tables.candidate_count,
        no_category=no_category,
        settled_before_last_monday=settled_before,
        # k is held to 0-1, so these are the two ends
        cells_at_zero=sum(1 for cell in category_cells if cell.k <= 0.0),
        cells_at_one=sum(1 for cell in category_cells if cell.k >= 1.0),
        size_cap=cap, cap_source=cap_source, single_k=single_k)
    if (first_walk_forward is None or last_monday is None
            or first_walk_forward > last_monday):
        # The walk-forward tables would never start: every figure would rest
        # on outcomes that came later
        logging.info("Per-category k: not run: %d candidate%s settled before the last Monday, "
                     "and the walk-forward table needs %d; %s is kept, with no run and no score",
                     settled_before, "" if settled_before == 1 else "s",
                     CATEGORY_K_MIN_TABLE_CANDIDATES, _category_k_table_text(results))
        return results

    # The four runs: Rebalance no, then yes until maturity and until each
    # other "Rebalance until" choice, keyed as the page keys them
    choices = [("no", False, None), ("maturity", True, None),
               *((str(days), True, days) for days in _resolve_maturity_days())]
    runs: dict[str, SweepPoint] = {}
    for key, rebalance, until in choices:
        # Called directly, never through _sim_options' forwarding callers,
        # so the tables, the listing and the fixed "Skip if closing within"
        # reach the simulation; each pair is bought, added to and trimmed at
        # its own k from the day's table
        runs[key] = _simulate_at_discount(
            entries, start_date, initial_balance, k=single_k,
            spread_band=fixed["spread_band"], population="all",
            tier_floors=fixed["tier_floors"], size_cap=cap, quiet=True, end_date=last_day,
            add_to_held=rebalance, trim_to_kelly=rebalance,
            rebalance_min_days_to_maturity=until, day_tables=day_tables,
            series_categories=series_categories,
            buy_min_days_to_close=fixed["buy_min_days_to_close"])
    results.runs = runs

    # The scored set: each candidate priced on a Monday that reads a
    # walk-forward table, which gives it a k. Every other candidate is
    # counted once, under the first reason that applies
    base = LiveSettings(**fixed, interval_discount=single_k, size_cap=cap)
    # One copy of the settings per table, by the table's id (the table is
    # kept beside it, so no other object can take its id meanwhile)
    settings_by_table: dict[int, tuple[KTable, LiveSettings]] = {}
    groups: dict[float, list[CalibrationObservation]] = {}
    scored: list[CalibrationObservation] = []
    for o in observations:
        if category_k_band(o.implied) is None:
            results.left_no_band += 1
            continue
        if not day_tables.walk_forward_on(o.entry_on):
            # The all-time table counts this candidate's own outcome
            results.left_all_time += 1
            continue
        filed_under = _observation_category(o, series_categories)
        if filed_under is None:
            results.left_no_category += 1
            continue
        day_table = day_tables.table_on(o.entry_on)
        if day_table is None:
            results.left_no_table += 1
            continue
        known = settings_by_table.get(id(day_table))
        if known is None:
            # LiveSettings checks the table and the values per-category k holds fixed
            known = settings_by_table[id(day_table)] = (day_table,
                                                        replace(base, category_k=day_table))
        # The one rule a pair's k is read by; with a band and a category, the
        # table always gives one (KTable.lookup)
        k = pair_interval_discount(known[1], filed_under, o.implied)
        groups.setdefault(k, []).append(o)
        scored.append(o)
    results.scored = len(scored)
    if scored:
        # One forecast definition: each group's sums at its own k, added up
        sums = [_forecast_score_sums(group, k) for k, group in groups.items()]
        results.table_score_sums = (sum(s[0] for s in sums), sum(s[1] for s in sums))
        results.single_k_score_sums = _forecast_score_sums(scored, single_k)

    logging.info("Per-category k: %s", _category_k_line(results, initial_balance))
    return results


def _category_k_table_text(results: CategoryKResults) -> str:
    """
    Name per-category k's all-time table and the candidates it was built from, for the run's log.

    Args:
        results (CategoryKResults): The results.

    Returns:
        str: E.g. "table 0123456789abcdef from 4,812 candidates in 9
            categories (61 with no listed category)".
    """
    rows = len(results.table.cells)
    return (f"table {results.table.digest} from "
            f"{_counted(results.table_candidates, 'candidate', 'candidates')} in "
            f"{_counted(rows, 'category', 'categories')} ({results.no_category:,} with no "
            "listed category)")


def _counted(count: int, one: str, many: str) -> str:
    """
    Write a count with its noun, singular for 1 and plural otherwise, for a log line.

    Args:
        count (int): The count, 0 or more.
        one (str): The noun for one, e.g. "candidate".
        many (str): The noun for any other count, e.g. "candidates".

    Returns:
        str: E.g. "1 candidate" or "4,812 candidates".
    """
    return f"{count:,} {one if count == 1 else many}"


def _category_k_line(results: CategoryKResults, initial_balance: float) -> str:
    """
    Word per-category k's results for the run's log, after "Per-category k: ".

    Args:
        results (CategoryKResults): Results whose four runs exist.
        initial_balance (float): The balance each run started from, in
            dollars, which each run's return is measured against.

    Returns:
        str: The table and its counts, the walk-forward start, the cap, each
            run's total return and the two forecasts' scores, e.g. "table
            0123456789abcdef from 4,812 candidates in 9 categories (61 with
            no listed category); 23 of 45 cells use their own k; 3 cells at
            k = 0 and 1 at k = 1; walk-forward tables from 2024-02-26, once
            100 had settled (7 Mondays used the all-time table); size cap
            10% (saved live defaults); Rebalance no +12.4%, Rebalance until
            maturity +9.1%, until 1 day before maturity +9.0%, until 7 days
            before maturity +8.7%; forecast over 3,980 candidates: Brier score
            0.0912 and log loss 0.3101, against 0.0950 and 0.3222 at the
            single k 0.8; left out: 700 priced by the all-time table, 61
            with no listed category, 71 with no band, 0 with no table that
            day".
    """
    table = results.table
    cells = [cell for _name, row in table.cells for cell in row]
    own = sum(1 for cell in cells if cell.source == "own")
    returns = []
    for key, point in (results.runs or {}).items():
        # "Rebalance no", "Rebalance until maturity", then "until 1 day before maturity", ...
        label = ("Rebalance no" if key == "no" else "Rebalance until maturity"
                 if key == "maturity" else f"until {_rebalance_until_text(int(key))}")
        returns.append(f"{label} {_total_return(point, initial_balance):+.1%}")
    table_scores, single_scores = results.table_scores, results.single_k_scores
    if table_scores is None or single_scores is None:
        # Every candidate was left out, for one of the reasons counted after this
        scores = ("no forecast is scored, since no candidate priced by a walk-forward table "
                  "had a band, a listed category and a table that day")
    else:
        scores = (f"forecast over {_counted(results.scored, 'candidate', 'candidates')}: "
                  f"Brier score {table_scores[0]:.4f} and log loss {table_scores[1]:.4f}, "
                  f"against {single_scores[0]:.4f} and {single_scores[1]:.4f} at the single k "
                  f"{_exact_number(results.single_k)}")
    left = (f"left out: {results.left_all_time:,} priced by the all-time table, "
            f"{results.left_no_category:,} with no listed category, {results.left_no_band:,} "
            f"with no band, {results.left_no_table:,} with no table that day")
    uses = "uses its own k" if own == 1 else "use their own k"
    return (f"{_category_k_table_text(results)}; {own} of "
            f"{_counted(len(cells), 'cell', 'cells')} {uses}; "
            f"{_counted(results.cells_at_zero, 'cell', 'cells')} at k = 0 and "
            f"{results.cells_at_one} at k = 1; walk-forward tables from "
            f"{results.first_walk_forward_day.isoformat()}, once "
            f"{CATEGORY_K_MIN_TABLE_CANDIDATES} had settled "
            f"({_counted(results.all_time_mondays, 'Monday', 'Mondays')} used the all-time "
            f"table); size cap {_cap_text(results.size_cap, 'no cap')} "
            f"({results.cap_source}); {', '.join(returns)}; {scores}; {left}")


def run_backtest(
    hist_client: Any,
    live_client,
    start_date: date = date(2024, 1, 1),
    initial_balance: float = 10_000.0,
    use_cache: bool = True,
    max_horizon_days: int | None = None,
    *,
    fee_multipliers: dict | None = None,
    scheduled_close: bool | None = None,
    stale_quote_max_age: Any = None,
    max_volume_share: Any = None,
    buy_min_days_to_close: Any = None,
) -> tuple[list[BacktestTrade], pd.DataFrame]:
    """
    Replay the time-series pair strategy on all settled Kalshi markets from start_date.

    Thin composition of the backtest's two halves, at the interval discount
    config.TIME_SERIES_INTERVAL_PROB_DISCOUNT (config.py's k, the backtest's
    default; a live run prices at the saved live defaults' k):
    _prepare_entries() does the k-independent work and
    _simulate_at_discount(..., k=None) does the k-dependent work.

    Algorithm (the step split between the two helpers is noted):
      1. Fetch all settled markets since start_date.                [prepare]
      2. Drop markets that provably can never enter (_can_ever_enter). [prepare]
      3. Group into potential time-series pairs.                    [prepare]
      4. Fetch hourly candlesticks for every ticker appearing in a
         potential pair, in parallel across CANDLESTICK_FETCH_MAX_WORKERS
         threads.                                                   [prepare]
      5. Find every entry checkpoint (config.SCHEDULED_RUN's weekly moment) where
         the pair was tradeable at the threshold (with "Skip if closing
         within" on, only those at least that many days before both
         markets close).                                            [prepare]
      6. Keep each pair's qualifying Mondays that pass the Kelly gate;
         exclude (and count, with one summary WARNING) any candidate whose
         settlement was earlier-YES/later-NO — impossible for a
         cumulative-deadline pair, so a premise violation rather than a
         payout.                                                   [simulate]
      7. Walk the entries in date order with a running cash balance: each
         trade bets a share of that Monday's portfolio value (cash plus open
         trades at market) but spends at most the cash left, shrinking to fit;
         at most one open time-series trade per ladder; each pair trades at
         most once (only run_backtest_sweep's Rebalance family, through
         _simulate_at_discount(add_to_held=True, trim_to_kelly=True), adds to
         a pair it still holds); record the actual profit or loss.  [simulate]
      8. Build an equity curve from the trade timeline.             [simulate]

    Args:
        hist_client (Any): Signed client for the historical archive/live endpoints.
        live_client: Client handed through _prepare_entries() to
            _prepare_candidates(), which fetches the settled markets and each
            pair market's event fee override and event facts with it.
        start_date (date): Earliest settlement date to include.
        initial_balance (float): Simulated starting cash balance in dollars.
        use_cache (bool): Whether to reuse the disk-cached assembled market list.
        max_horizon_days (int | None): Optional opt-in bet-horizon cap mirroring
            scanner.filter_markets_within_horizon on the live path, but relative
            to each simulated checkpoint rather than real-world now: at a given
            checkpoint, a pair can only enter if the later-closing leg
            closes within max_horizon_days of THAT checkpoint. None (default)
            applies no cap. Passed straight through to _find_entry().
        fee_multipliers (dict | None): Keyword-only. series ticker -> fee
            multiplier, handed through _prepare_entries() to
            _prepare_candidates(); None (default) reads the cached copy
            there. Carried only; no fee reads it yet.
        scheduled_close (bool | None): Keyword-only. Whether to read each
            market's scheduled close where a live run reads its close, handed
            straight to _prepare_candidates(); None (default) resolves
            BACKTEST_SCHEDULED_CLOSE there, at call time.
        stale_quote_max_age (Any): Keyword-only. The stale-quote limit in
            seconds, handed through _prepare_entries() to
            _prepare_candidates(); None (default) resolves
            BACKTEST_STALE_QUOTE_MAX_AGE_SECONDS there, False turns it off.
        max_volume_share (Any): Keyword-only. The volume cap's share, handed
            through _prepare_entries() to _prepare_candidates(); None
            (default) resolves BACKTEST_MAX_VOLUME_SHARE there, False turns
            it off.
        buy_min_days_to_close (Any): Keyword-only. The "Skip if closing
            within" minimum in days, handed through _prepare_entries() to
            _prepare_candidates(), which resolves and checks it before
            anything is fetched; None (default) reads
            BUY_MIN_DAYS_TO_CLOSE_DEFAULT there, False or 0 turns it off.

    Returns:
        tuple[list[BacktestTrade], pd.DataFrame]: (trades, equity_df).
            trades is one BacktestTrade per purchase, in entry-date order
            (empty if none were ever entered). equity_df has columns
            [date, portfolio_value, daily_return], one row per day from
            start_date - 1 day (the untouched initial balance) through today,
            flat at initial_balance if trades is empty. portfolio_value is cash
            plus open positions at market (see _build_equity_curve), so
            deploying capital moves it only by the fees.

    Raises:
        ValueError: Before any fetch, from _prepare_candidates(), when
            SCHEDULED_RUN cannot place the entry checkpoints (a configuration
            error), or for a stale-quote limit, volume cap or "Skip if
            closing within" minimum it refuses.
        KeyError: Propagates out of the candlestick-fetch pool
            (_fetch_candles_parallel) if a ticker needed by a candidate pair
            was not properly excluded by the eligibility prefilter — this is
            treated as a real defect (a market that should never have reached
            this stage), not degraded into "no price history".

    Note:
        Before any network call, _prepare_entries() checks whether [start_date,
        today] holds at least one entry checkpoint (a SCHEDULED_RUN weekday).
        If not, no trade can ever be entered regardless of what the fetch would return,
        so the fetch is skipped entirely, that helper returns None, and this
        returns the same empty-result shape as the zero-trade path ([], an
        equity curve flat at initial_balance — for a future start_date, its
        leading row plus start_date's own) with a WARNING logged.
    """
    logging.info("Starting backtest from %s with $%.2f", start_date, initial_balance)

    # The k-independent half: fetch, group, pair and locate each pair's
    # tradeable Mondays. None means the feasibility pre-check failed.
    #
    # The outcome-label census rides out alongside the entries (DR-66b), but
    # this entry point returns the historical two-tuple and feeds no dashboard,
    # so it is discarded here — the census has already logged itself.
    #
    # No same_event_ladders argument, deliberately: this function takes no
    # ladder parameter (every existing caller passes none), and omitting the
    # keyword leaves _prepare_entries' None sentinel to resolve this module's
    # TIME_SERIES_SAME_EVENT_LADDERS (bound from config at import) at call
    # time — the value the live finder uses. A harness that wants ladders on or
    # off here (they follow the switch, on by the 2026-09-26 decision) must patch
    # backtester.TIME_SERIES_SAME_EVENT_LADDERS, not the config attribute, which
    # this module never reads; the supported lever is
    # run_backtest_sweep(same_event_ladders=...), which needs no patching.
    raw_entries, _ = _prepare_entries(
        hist_client, live_client, start_date, use_cache, max_horizon_days,
        fee_multipliers=fee_multipliers,
        scheduled_close=scheduled_close, stale_quote_max_age=stale_quote_max_age,
        max_volume_share=max_volume_share, buy_min_days_to_close=buy_min_days_to_close,
    )
    if raw_entries is None:
        # Same empty-result shape the zero-trade path produces, so backtest.py
        # and generate_dashboard need no special case for this early-exit.
        return [], _build_equity_curve([], start_date, initial_balance)

    # The k-dependent half, at the config discount: k=None is the "no override"
    # sentinel the simulation resolves to this module's copy of
    # TIME_SERIES_INTERVAL_PROB_DISCOUNT, config.py's k, the one this backtest
    # defaults to
    point = _simulate_at_discount(raw_entries, start_date, initial_balance, k=None)
    return point.trades, point.equity_df


def _total_return(point: SweepPoint, initial_balance: float) -> float:
    """
    Return a simulated point's total return off its equity curve's last row.

    The same (final − initial) / initial the dashboard's performance card
    computes from equity_df, so a split-half or excluding-top-event figure is
    on exactly the footing of the scenario's own return beside it.

    Args:
        point (SweepPoint): A simulation's result.
        initial_balance (float): The balance that simulation started from, in
            dollars.

    Returns:
        float: The fractional total return — 0.0 for a point with no trades,
            and 0.0 when initial_balance is 0 (nothing can be sized from it),
            the same guard the dashboard's per-k table applies to its opening
            balance, so a zero-balance band sweep cannot raise
            ZeroDivisionError after its fetch.
    """
    if not initial_balance:
        return 0.0
    final_value = float(point.equity_df["portfolio_value"].iloc[-1])
    return (final_value - initial_balance) / initial_balance


def _split_date(entries: list[dict], start_date: date) -> date:
    """
    Choose the date a band sweep's split-half check splits entries at.

    It uses each pair's first qualifying Monday (entry_date), never the
    Monday a simulation trades it on, which depends on k: every scenario of
    the sweep must split at the same date.

    statistics.median_low of the entry dates, never statistics.median: median
    AVERAGES the two middle values of an even-length list, which raises
    TypeError on dates, while median_low returns one of them. The fallback,
    for a band with no entry at all, is the midpoint of the backtest window
    [start_date, today UTC] — a date that splits nothing, since there is
    nothing to split, but one that keeps BacktestSweep.split_date a date.

    median_low is always one of the dates, so H2 (on or after it) is never
    empty when there is an entry — but H1 (strictly before it) IS empty
    whenever at least half of the entries share the earliest entry date (one
    of two is enough); _sweep_from_candidates warns when that happens at the
    primary band.

    Args:
        entries (list[dict]): The entries to split — _sweep_from_candidates
            hands it the primary band's TIME-SERIES entries only.
        start_date (date): The backtest's start date.

    Returns:
        date: The split date. H1 is every entry strictly before it, H2 every
            entry on or after it.
    """
    dates = [rec["entry"]["entry_date"] for rec in entries]
    if dates:
        return statistics.median_low(dates)
    # UTC for the same reason _build_equity_curve and the feasibility check
    # use it (TS-13): the window the backtest simulates ends on today's UTC date.
    today = datetime.now(UTC).date()
    return start_date + timedelta(days=max((today - start_date).days, 0) // 2)


def _split_halves(entries: list[dict], split_date: date) -> tuple[list[dict], list[dict]]:
    """
    Split entries at a band sweep's one split date, keeping their order.

    Each pair goes to the half its first qualifying Monday falls in. A
    first-half (H1) pair keeps only its Mondays before the split, so the H1
    simulation cannot enter it on a Monday from the second period, and it is
    not copied into the second half (H2), so each pair is simulated in one
    half only. So each half's candidates are a subset of the full run's and
    its peak Kelly fraction is never higher, which lets CapSweep reuse the
    halves. The cost: an H1 pair the full run can only take after the split
    trades in neither half.

    Trimming a pair's Mondays builds a new record rather than editing the
    old one, because records are shared (by a band's populations, checks and
    CapSweep). Records that lose nothing are returned unchanged.

    Args:
        entries (list[dict]): Prepared entry records (each with
            ["entry"]["entry_date"], the first qualifying Monday).
        split_date (date): BacktestSweep.split_date.

    Returns:
        tuple[list[dict], list[dict]]: (every entry whose first qualifying
            Monday is before split_date, with its later Mondays cut to those
            before it; every other entry, unchanged) — either may be empty.
    """
    first_half: list[dict] = []
    second_half: list[dict] = []
    for rec in entries:
        entry = rec["entry"]
        if entry["entry_date"] >= split_date:
            # Every Monday of this pair is on or after the split
            second_half.append(rec)
            continue
        # Keep only this H1 pair's Mondays before the split
        later = entry.get("later", ())
        kept = tuple(m for m in later if m["entry_date"] < split_date)
        # A new record and entry dict — never entry["later"] = kept, which
        # would truncate the entry everywhere it is shared
        first_half.append(rec if len(kept) == len(later)
                          else {**rec, "entry": {**entry, "later": kept}})
    return first_half, second_half


def _half_split(
    halves: tuple[list[dict], list[dict]],
    start_date: date,
    initial_balance: float,
    k: float,
    band: tuple[float, float],
    population: str = "all",
    *,
    tier_floors: bool = True,
    size_cap: float | None = None,
    quiet: bool = False,
    end_date: date | None = None,
    add_to_held: bool = False,
    sell_at: float | None = None,
    sell_min_days: int | None = None,
    trim_to_kelly: bool = False,
    min_move: float | None = None,
    rebalance_min_days_to_maturity: int | None = None,
) -> HalfSplit:
    """
    Simulate each half of one scenario's entries alone and keep three numbers each.

    Both halves are simulated at the scenario's own size cap, tier-floor
    setting, add-on setting, sell level, minimum of days before maturity,
    Kelly-trim setting, minimum price move before an add-on or a trim and
    "Rebalance until" days, forwarded through _sim_options — which
    forwards NOTHING on a default call, so the eager tier-on band sweep calls
    _simulate_at_discount with only the k, band and population named here
    and series_categories=None (a single-k simulation files no candidate).

    Args:
        halves (tuple[list[dict], list[dict]]): The scenario's entries as
            _split_halves splits them at BacktestSweep.split_date — (before
            it, on or after it), with each first-half pair's later Mondays
            cut at the split.
        start_date (date): The backtest's start date.
        initial_balance (float): The balance EACH half starts from, in dollars
            — the halves are two independent runs, never one run's two parts.
        k (float): The scenario's resolved interval discount.
        band (tuple[float, float]): The scenario's resolved band, the one its
            entries were found under; it goes into the live spread rule.
        population (str): The checked population the halves belong to —
            "all" (default) or "time_series" — which names the two runs
            "<population>/H1" and "<population>/H2" on their completion lines,
            so the two populations' split-half runs never share a prefix.
        tier_floors (bool): Keyword-only. The scenario's tier-floor setting,
            the one its entries were found under, handed to both halves'
            simulations (it goes into the live spread rule, and names a
            tier-off scenario's halves as tier-off runs).
        size_cap (float | None): Keyword-only. The scenario's per-trade size
            cap; None (default) or BUDGET_FRACTION for the run's own.
        quiet (bool): Keyword-only. Log both halves' completion lines (and
            any premise WARNING) at DEBUG — the lazy size-cap runs.
        end_date (date | None): Keyword-only. The day both halves' equity
            curves end on (a lazy size-cap run pins its eager point's); None
            (default) for today (UTC), forwarded only when given.
        add_to_held (bool): Keyword-only. Whether both halves may add to a
            pair they still hold, as the scenario did; forwarded only when
            True. Default False.
        sell_at (float | None): Keyword-only. The share of potential profit
            at which both halves sell a position, as the scenario did;
            forwarded only when set. Default None.
        sell_min_days (int | None): Keyword-only. The fewest days before
            maturity at which both halves sell a position, as the scenario
            did; forwarded only when set. Default None.
        trim_to_kelly (bool): Keyword-only. Whether both halves sell held
            pairs down to their Kelly size, as the scenario did; forwarded
            only when True. Default False.
        min_move (float | None): Keyword-only. The least move, up or
            down, in a held pair's total price before both halves add to it
            or look at it for a trim, as the scenario did; forwarded only
            when set. Default None.
        rebalance_min_days_to_maturity (int | None): Keyword-only. The fewest
            days a held position's later market must be from its close for
            both halves to add to it or trim it, as the scenario did;
            forwarded only when set. Default None.

    Returns:
        HalfSplit: Each half's total return, trade count and entry count. An
            entry count counts that half's time-series records only: the
            simulation refuses a record of any other kind (only a hand-built
            list can hold one), so it is not counted; for a list of
            time-series records alone the count is the list's length. The
            halves' equity curves are dropped; an entry count of 0 marks a
            half whose 0.0 return is not a measurement.
    """
    first, second = halves
    # Only the options that differ from the defaults, so a default call
    # carries no option keyword; series_categories=None is named by hand
    # (a single-k simulation files no candidate)
    options = _sim_options(size_cap, quiet, end_date=end_date, tier_floors=tier_floors,
                           add_to_held=add_to_held, sell_at=sell_at,
                           sell_min_days=sell_min_days, trim_to_kelly=trim_to_kelly,
                           min_move=min_move,
                           rebalance_min_days_to_maturity=rebalance_min_days_to_maturity)
    h1 = _simulate_at_discount(first, start_date, initial_balance, k=k,
                               spread_band=band, population=f"{population}/H1",
                               series_categories=None, **options)
    h2 = _simulate_at_discount(second, start_date, initial_balance, k=k,
                               spread_band=band, population=f"{population}/H2",
                               series_categories=None, **options)
    return HalfSplit(
        h1_return=_total_return(h1, initial_balance),
        h2_return=_total_return(h2, initial_balance),
        h1_trades=len(h1.trades),
        h2_trades=len(h2.trades),
        # Time-series records only: the simulation refuses a record of any
        # other kind without scoring it, so such a record is no entry of either half
        h1_entries=sum(1 for rec in first if rec["pair_type"] == "time_series"),
        h2_entries=sum(1 for rec in second if rec["pair_type"] == "time_series"),
    )


def _ex_top_event(
    point: SweepPoint,
    entries: list[dict],
    start_date: date,
    initial_balance: float,
    band: tuple[float, float],
    population: str = "all",
    *,
    tier_floors: bool = True,
    quiet: bool = False,
    end_date: date | None = None,
) -> tuple[str, float] | None:
    """
    Measure how much of one scenario's result a single event carried.

    Finds the event whose trades made the most profit on the point (by market
    A's event ticker, skipping trades without one; ties go to the
    alphabetically first), then re-runs the simulation without every pair
    whose market A is in that event on any of its qualifying Mondays, at the
    same starting balance, k, band and size cap. It re-runs rather than
    subtracting that event's profit, because the other trades would have been
    sized differently without it. The re-run also adds to held pairs exactly
    when the point did (point.add_to_held), and sells early at the point's
    level and minimum of days before maturity (point.sell_at,
    point.sell_min_days), and trims to Kelly when the point did
    (point.trim_to_kelly), after the point's minimum price move
    (point.min_move) and until its "Rebalance until" days
    (point.rebalance_min_days_to_maturity).

    Args:
        point (SweepPoint): The scenario's "all" or "time_series" point.
        entries (list[dict]): The entries that point was simulated from.
        start_date (date): The backtest's start date.
        initial_balance (float): The balance the re-run starts from.
        band (tuple[float, float]): The scenario's band, the one its entries
            were found under.
        population (str): The point's population, used to name the re-run's log line.
        tier_floors (bool): Keyword-only. The point's tier-floor setting, the
            one its entries were found under.
        quiet (bool): Keyword-only. Log the re-run's lines at DEBUG.
        end_date (date | None): Keyword-only. Last day of the re-run's equity curve; None for today.

    Returns:
        tuple[str, float] | None: (event ticker, total return without it); None when no trade
            names an event.
    """
    pnl_by_event: dict[str, float] = defaultdict(float)
    for t in point.trades:
        if t.event_ticker:
            pnl_by_event[t.event_ticker] += t.profit
    if not pnl_by_event:
        return None
    # Largest summed profit first; the ticker breaks exact ties.
    top = min(pnl_by_event, key=lambda ev: (-pnl_by_event[ev], ev))
    # Drop every entry whose market A names the event on any qualifying
    # Monday (see the docstring)
    rest = [rec for rec in entries
            if all((monday["mA"].get("event_ticker") or "") != top
                   for monday in _entry_mondays(rec["entry"]))]
    without = _simulate_at_discount(rest, start_date, initial_balance, k=point.k,
                                    spread_band=band, population=f"{population}/ex-top",
                                    series_categories=None,
                                    **_sim_options(point.size_cap, quiet,
                                                   end_date=end_date,
                                                   tier_floors=tier_floors,
                                                   add_to_held=point.add_to_held,
                                                   sell_at=point.sell_at,
                                                   sell_min_days=point.sell_min_days,
                                                   trim_to_kelly=point.trim_to_kelly,
                                                   min_move=point.min_move,
                                                   rebalance_min_days_to_maturity=(
                                                       point.rebalance_min_days_to_maturity)))
    return top, _total_return(without, initial_balance)


def _entered_pairs(candidates: _Candidates, entries: list[dict]) -> list:
    """
    The time-series candidate pairs that produced one of these entries.

    The rescan list of a band sweep's no-band pre-pass (the tier-on one, or
    the tier-floors-off family's own — the subset holds per tier setting,
    never across them): every band's accepted Mondays are a subset of the
    no-band band's at the same tier setting (see _sweep_from_candidates),
    so a pair that entered nowhere there can enter at no band of that
    setting, and every other band of it rescans only what this returns.
    Matched on the legs' TICKERS,
    not on object identity: whatever _find_entry hands back (the legs it was
    given, possibly swapped), the two tickers name the pair, and a ticker
    pair can only ever OVER-include a pair here (a duplicate is rescanned,
    never lost).

    Args:
        candidates (_Candidates): The sweep's candidates, before its pair
            list is released.
        entries (list[dict]): A pre-pass's _entries_for_band() output.

    Returns:
        list: The time-series items of candidates.all_pairs whose ticker pair
            produced one of the entries, in all_pairs' order. A new list;
            all_pairs is never mutated.
    """
    entered = {frozenset((rec["entry"]["mA"]["ticker"], rec["entry"]["mB"]["ticker"]))
               for rec in entries}
    return [item for item in candidates.all_pairs
            if item[1] == "time_series"
            and frozenset((item[0][0]["ticker"], item[0][1]["ticker"])) in entered]


def _close_choice_label(days: int) -> str:
    """
    Name one "Skip if closing within" choice for a log line: "off" or "N days".

    Args:
        days (int): The choice, 0 for off.

    Returns:
        str: "off" for 0, else e.g. "7 days".
    """
    return "off" if days == 0 else f"{days} days"


def _close_choice_entries(
    candidates: _Candidates,
    close_days: tuple[int, ...],
    bands: Sequence[tuple[float, float]],
    *,
    tier_floors: bool = True,
    free_scan: tuple[list[dict], list] | None = None,
) -> tuple[dict[int, dict[tuple[float, float], list[dict]]], list]:
    """
    Find the entries of "Skip if closing within" choices other than the run's own, at every band of one Tier floors setting.

    _sweep_from_candidates calls it with close_sweep on a band sweep, once
    per Tier floors setting (a single-band run scans each choice in full
    there instead). The no-band band (0, 1) is scanned once over every
    time-series pair with no minimum; then each choice rescans only the
    pairs that entered there, at every band in `bands`. That is exact. The rule is a per-Monday test
    that reads no band and only removes Mondays, so at one Tier floors
    setting a choice's accepted Mondays at a band are a subset of the same
    band's with no minimum, and those are a subset of the no-band band's
    (the pre-pass argument in _sweep_from_candidates). A pair that never
    enters at the no-band band with no minimum therefore enters at no band
    with any minimum. The run's own pre-pass cannot serve as this scan
    unless the run's own choice is off: at 7 days it leaves out a pair whose
    only qualifying Monday is 5 days before a close, which "off" and 3 days
    enter. The off choice's no-band entries ARE the no-minimum scan's, so
    that band is not scanned twice.

    Args:
        candidates (_Candidates): The sweep's candidates, before its pair
            list and candles are released.
        close_days (tuple[int, ...]): The choices to find, ascending, 0 for
            off (_resolve_close_choices).
        bands (Sequence[tuple[float, float]]): The resolved bands to find each
            choice's entries at: the run's bands (tier floors on) or the
            tier-floors-off family's binding bands.
        tier_floors (bool): Keyword-only. The Tier floors setting of every
            pass here (False: the tier-floors-off family's).
        free_scan (tuple[list[dict], list] | None): Keyword-only. The no-band
            band's entries with no minimum at this tier setting and the pairs
            that produced them (_entered_pairs), when the caller already has
            them: the run's own pre-pass, when the run's own choice is off.
            None (the default) scans every pair here.

    Returns:
        tuple: (by_days, rescan). by_days maps each choice to band -> its
            entries, in the order of `bands`; rescan is the list of pairs the
            no-minimum scan let through, which the caller releases with the
            candles.
    """
    no_band = time_series_spread_band((0.0, 1.0))
    setting = "" if tier_floors else " with the tier floors off"
    if free_scan is None:
        n_ts_pairs = sum(1 for _, pair_type in candidates.all_pairs
                         if pair_type == "time_series")
        logging.info("Other \"Skip if closing within\" choices%s: scanning all %d time-series "
                     "pairs at %s with no minimum", setting, n_ts_pairs, _band_label(no_band))
        # The one full scan of this setting with no minimum: it bounds every
        # choice at every band
        free_entries = _entries_for_band(candidates, no_band, tier_floors=tier_floors,
                                         _close_days=0)
        # The pairs that entered there, matched on the legs' tickers (a new
        # list; candidates.all_pairs is never mutated)
        rescan = _entered_pairs(candidates, free_entries)
        logging.info("Other \"Skip if closing within\" choices%s: %d of %d time-series pairs "
                     "produced an entry with no minimum; each choice rescans only those",
                     setting, len(rescan), n_ts_pairs)
    else:
        free_entries, rescan = free_scan
    by_days: dict[int, dict[tuple[float, float], list[dict]]] = {}
    for days in close_days:
        by_band: dict[tuple[float, float], list[dict]] = {}
        for band in bands:
            if days == 0 and band == no_band:
                # Off at the no-band band IS the no-minimum scan: never run it twice
                by_band[band] = free_entries
            else:
                # This choice at this band, over the pairs that can enter at all
                by_band[band] = _entries_for_band(candidates, band, tier_floors=tier_floors,
                                                  _pairs=rescan, _close_days=days)
        by_days[days] = by_band
        logging.info("Other \"Skip if closing within\" choices%s: %s: %d entries over %d "
                     "band(s)", setting, _close_choice_label(days),
                     sum(len(entries) for entries in by_band.values()), len(by_band))
    return by_days, rescan


def _band_populations(
    entries: list[dict],
    split_date: date,
) -> tuple[list[tuple[str, list[dict]]], dict[str, tuple[list[dict], list[dict]]]]:
    """
    Split one band's entries into its standalone populations and their halves.

    The populations are k-independent subsets, so a band sweep splits them
    once per band through _population_subsets — the ONE definition of the
    split, on _is_ladder_pair, the same rule that labels each trade's
    same_event_ladder, so a trade and the population it was simulated in
    always agree, and a lazy CapSweep cell simulates exactly these subsets.
    "time_series" is ladders + cross-event together: the population the band
    and k act on, and the one the dashboard's heatmap and fragility banner
    read. The two checked populations' halves are split at the ONE split
    date.

    Args:
        entries (list[dict]): One band's entries.
        split_date (date): BacktestSweep.split_date.

    Returns:
        tuple: (populations, halves_by_population). populations is
            [("time_series", ...), ("ladder", ...), ("cross", ...)], each an
            ordered subset of entries (possibly empty — the caller skips an
            empty one rather than simulating an empty scenario);
            halves_by_population maps "all" and "time_series" to their
            _split_halves at split_date.
    """
    # The one split CapSweep.cell also reads, so an eager band sweep cell and
    # a lazy size-cap cell always simulate the same populations
    populations = _population_subsets(entries)
    ts_only = populations[0][1]

    # Both checked populations' halves, at the ONE split date.
    halves_by_population = {"all": _split_halves(entries, split_date),
                            "time_series": _split_halves(ts_only, split_date)}
    return populations, halves_by_population


def _band_sweep_cell(
    point: SweepPoint,
    entries: list[dict],
    populations: list[tuple[str, list[dict]]],
    halves_by_population: dict[str, tuple[list[dict], list[dict]]],
    start_date: date,
    initial_balance: float,
    point_k: float,
    band: tuple[float, float],
    *,
    tier_floors: bool = True,
) -> list[SweepPoint]:
    """
    Run one band x k cell's robustness checks and population simulations.

    The two robustness checks are set on the "all" point itself (the primary
    included — same object everywhere it is held) and on the "time_series"
    point: the dashboard reads the latter's, and keeps the former's for its
    own "All" row. Every other population gets a standalone simulation from
    the initial balance, never a slice of the "all" run, so its return,
    drawdown and Sharpe are defined. A population with no entry at this band
    is skipped rather than simulated as an empty scenario.

    Args:
        point (SweepPoint): The cell's "all" point, already simulated.
            MUTATED: its halves and ex_top_event are set here.
        entries (list[dict]): The entries the "all" point was simulated from.
        populations (list[tuple[str, list[dict]]]): _band_populations' first
            element for this band.
        halves_by_population (dict[str, tuple[list[dict], list[dict]]]):
            _band_populations' second element for this band.
        start_date (date): The backtest's start date.
        initial_balance (float): The balance every simulation here starts
            from, in dollars.
        point_k (float): The cell's resolved interval discount.
        band (tuple[float, float]): The cell's resolved band, the one its
            entries were found under; it goes into the live spread rule.
        tier_floors (bool): Keyword-only. The cell's tier-floor setting, the
            one its entries were found under, handed to every
            simulation here through _sim_options — so only an explicit False
            is ever forwarded. The tier-on sweep never passes it.

    Returns:
        list[SweepPoint]: [point, *population points] — the order
            BacktestSweep.scenarios has always held them in.
    """
    cell = [point]
    point.halves = _half_split(halves_by_population["all"], start_date,
                               initial_balance, point_k, band, population="all",
                               tier_floors=tier_floors)
    point.ex_top_event = _ex_top_event(point, entries, start_date,
                                       initial_balance, band, population="all",
                                       tier_floors=tier_floors)
    for label, subset in populations:
        if not subset:
            continue
        # tier_floors through _sim_options: forwarded only when False, so a
        # tier-on cell calls the simulator with no option keyword beside
        # series_categories=None (a single-k simulation files no candidate)
        pop_point = _simulate_at_discount(
            subset, start_date, initial_balance, k=point_k,
            spread_band=band, population=label, series_categories=None,
            **_sim_options(None, False, tier_floors=tier_floors),
        )
        if label in _CHECKED_POPULATIONS:
            pop_point.halves = _half_split(
                halves_by_population[label], start_date, initial_balance,
                point_k, band, population=label, tier_floors=tier_floors)
            pop_point.ex_top_event = _ex_top_event(
                pop_point, subset, start_date, initial_balance, band,
                population=label, tier_floors=tier_floors)
        cell.append(pop_point)
    return cell


def _sweep_from_candidates(
    candidates: _Candidates,
    initial_balance: float,
    *,
    interval_discount: float | None,
    sweep: bool,
    spread_band: tuple[float, float] | None,
    band_sweep: bool,
    tier_off_sweep: bool = False,
    cap_sweep: bool = False,
    sell_sweep: bool = False,
    live: LiveSettings | None | object = _LIVE_NOT_READ,
    depth_model: DepthModel | None = None,
    rebalance_sweep: bool = False,
    move_sweep: bool = False,
    maturity_sweep: bool = False,
    close_sweep: bool = False,
    category_k_sweep: bool = False,
    series_categories: Mapping | None = None,
) -> BacktestSweep:
    """
    Run every entry pass and every simulation of one backtest over one fetch.

    The second half of run_backtest_sweep(): everything after
    _prepare_candidates(). It runs in two phases so the candle series are
    held no longer than a single-band run holds them.

    Phase 1 — entries. For every band, the time-series entries at that
    band, announced as "Spread band i/N: <floor>-<ceiling>" with
    " (primary)" on the primary band, in the _entries_for_band() call's scan
    order. On a band sweep the no-band band (0.0, 1.0) is scanned FIRST, over
    every time-series pair, and every other band rescans only the pairs that
    produced an entry there — each band's accepted Mondays are a subset of
    the no-band band's (see the comment at the pre-pass), so this changes no
    band's entries and turns every other band's full scan into a rescan of
    the few pairs that can enter at all. Every one of those passes applies
    the run's "Skip if closing within" minimum
    (candidates.buy_min_days_to_close), and with the rule on, one line logs
    what it removed in the run's own pass (_log_close_rule_tally); only the
    passes close_sweep adds for the other choices (below) apply another.
    Then the candles and the pair list
    are released (candidates.candles_by_ticker and candidates.all_pairs are
    deleted) before any simulation runs: nothing after Phase 1 reads either,
    and the simulations are where a band sweep spends its time.

    Phase 2 — simulations. The primary band's calibration is measured and
    logged exactly as a single-band run always logged it, and the primary
    (band, k) point is simulated first, so its resolved k can be read back
    off the point and unioned into the k grid (one resolution — the grid can
    never disagree with the point it contains). Every band then gets its own
    calibration (labelled with its own floor) and one "all" simulation per k
    on the SAME k grid, so a band x k table is rectangular. On a band sweep
    each (band, k) also gets a standalone "time_series" (ladders and
    cross-event together), "ladder" and "cross" simulation for each of those
    populations that is non-empty at that band
    (standalone, never sliced out of the "all" run, so return, drawdown and
    Sharpe are defined for each), and both the "all" and the "time_series"
    point get the split-half check (SweepPoint.halves, split at ONE date,
    the median_low of the primary band's time-series entry dates — a WARNING
    names it when it leaves a half of those entries empty, since the check
    is then not measurable) and the excluding-top-event check
    (SweepPoint.ex_top_event).

    The primary point is reused, never re-simulated: it is the same object in
    points and scenarios. With band_sweep False this is exactly the pre-band
    single-band sweep — one calibration, one simulation per k, scenarios []
    and no split_date — and it logs what that sweep logged, plus the "Spread
    band 1/1" announcement (run_backtest_sweep adds
    the band-source line), with the band and population on each completion
    line.

    The tier-off family (tier_off_sweep, backtest-only; a band sweep is
    required) runs every band where a deadline-gap tier floor binds
    (_tier_floors_bind — on the shipped grid the 18 bands with a floor below
    0.30) a second time with the tiers not applied, so that band's floor
    alone gates the spread and sets the leg-price-sum ceiling (1 − floor).
    In Phase 1, after the tier-on band loop and before the candles are
    released, it runs its own no-band pre-pass at (0, 1) with the tiers off
    and rescans only the pairs that entered there at every other binding
    band (17 of them on the shipped grid) — the pre-pass argument holds
    unchanged, since with the tiers off the threshold is the floor alone,
    which still only rises from the no-band band's 0.0, the ceiling still
    only drops, and the refusal of a spread that is not strictly positive
    reads no band. The tier-ON pre-pass cannot serve here: a pair the tiers
    refuse everywhere can still enter with them off. In Phase 2, after
    the tier-on bands, every binding band gets its own tier-off
    calibration (labelled with the floor alone) and, at every k of the same
    grid, the same scenario block as the tier-on sweep (_band_sweep_cell:
    populations, halves at the ONE split date, the excluding-top-event
    check), returned as BacktestSweep.tier_off_scenarios and
    tier_off_calibrations_by_band. A band whose floor sits at or above both
    tiers enters the same pairs on the same Mondays either way, so it is
    neither entered nor simulated twice. The tier-on payload — primary,
    points, scenarios, every calibration, split_date — is
    exactly what the run returns without it. Its announcement lines begin
    "Tier floors off", never "Spread band " or "Split-half check: split
    date"; its simulations' completion lines carry " with the tier floors
    off" after the band, and a premise-violation WARNING from one of them
    ends " [tier floors off]".

    With cap_sweep, every TIER-ON point simulated above (never a
    tier_off_scenarios point) is recorded as the eager seed of its (band, k,
    population) as it is simulated — the "all" point before the
    band-sweep-only work, so a single-band run records its points too, then
    each population point of _band_sweep_cell — and a CapSweep over the same
    entries is returned on
    BacktestSweep.cap_sweep. It simulates NOTHING here: every other size cap
    is simulated only when a reader asks for a cell, so this function's cost
    and every point it returns are unchanged by the flag. Its seeds are
    TIER-ON points only: a tier-off point (tier_floors False) is never
    recorded as one, because
    the CapSweep's entries are the tier-on entries_by_band and a tier-off
    seed would stand in for a simulation of different entries. With
    tier_off_sweep too (and at least one binding band), every point of the
    tier-off family's cells is recorded instead as a seed of a SECOND
    CapSweep (tier_floors False, over the binding bands' tier-off entries),
    returned on
    BacktestSweep.tier_off_cap_sweep and announced by one INFO line
    ("Tier floors off: size-cap sweep: …") — so every tier x band x k x cap
    scenario is a real simulation, and neither sweep ever holds the other's
    seeds. It too simulates nothing here.

    With sell_sweep, a SellSweep is returned (BacktestSweep.sell_sweep) over
    the same entries, bands and k grid, the size-cap grid's caps (the run's
    own cap alone without the size-cap sweep), tier floors on and off,
    announced by one INFO line. No eager run sells, so it holds no eager
    point; each cell ends its curves on the day its eager twin's ended,
    which is recorded here as each eager "all" point is simulated (the
    tier-on loop's and the tier-off loop's, in separate maps). It simulates
    nothing here: the run's simulations, log lines and every figure are
    those of a run without the flag, and none of its simulations adds to
    held pairs or trims. It keeps entries_by_band and tier_off_entries alive
    for the reader, as the size-cap sweeps do.

    With rebalance_sweep, a RebalanceSweep is returned
    (BacktestSweep.rebalance_sweep) the same way: the same entries, caps,
    bands, k grid and end-date maps, announced by one INFO line, nothing
    simulated here, every one of its simulations adding to and trimming
    held pairs together. With move_sweep as well it carries the minimum
    price movements the dashboard offers (RebalanceSweep.min_moves, from
    _resolve_min_moves), which are simulated only when a report reads
    RebalanceSweep.move_grid. With maturity_sweep it carries the "Rebalance
    until" choices besides "maturity" (RebalanceSweep.maturity_days, from
    _resolve_maturity_days), simulated only when a report reads
    RebalanceSweep.maturity_grid.

    With close_sweep, Phase 1 also finds the entries of every "Skip if
    closing within" choice of the menu besides the run's own
    (_resolve_close_choices: 0 for off, 3, 7 or 14 days), at every band and,
    with the tier-off family, at every binding band with the tier floors
    off. It runs after the tier-on band loop and the tier-off loop. On a
    band sweep each Tier floors setting gets one full scan with no minimum
    at the no-band band (the run's own pre-pass when the run's own choice
    is off, else one more), and every choice rescans only the pairs that
    entered there (_close_choice_entries: exact, since the rule only
    removes Mondays and reads no band); a single-band run scans every pair
    at its one band per choice. Every choice's records get their quotes in
    the one _attach_leg_quotes call, before the candles are released, and
    that call's two report lines count only the run's own records' markets
    (report_tickers). So the run's own passes, entries, log lines and tally
    are those of a run without it. Phase 2 then returns a CloseSweep
    (BacktestSweep.close_sweep) over those entries, the same bands and k
    grid, the size-cap sweep's caps (every cap of SIZE_CAP_SWEEP and the
    run's own; the run's own cap alone without the size-cap sweep), tier
    floors on and off. It simulates nothing here: no eager run applies
    another choice, so each cell ends its curves on the day its eager
    twin's ended, recorded in the end-date maps above as for the sell and
    Rebalance families, and every one of its simulations neither adds to
    held pairs, trims nor sells. The family's own INFO lines each begin
    "Other \"Skip if closing within\" choices": two for each extra
    no-minimum scan (what it scans, then how many pairs entered), then one
    per choice and Tier floors setting (its entries over its bands), then
    one naming the family's grid once it is built.

    With category_k_sweep, Phase 1 also takes the entries per-category k's
    own rules find (config.CATEGORY_K_FIXED_TOGGLES: tier floors off,
    spread band 0-1, "Skip if closing within" off) from the first source
    that holds them: the close family's tier-off no-band entries at "off"
    (a run whose own choice is on, with the close and tier-off families);
    the tier-off family's no-band entries when the run's own choice is off;
    otherwise one more full entry pass, whose records join the one
    _attach_leg_quotes call (its report lines still count only the run's
    own records' markets). Every one of those records carries its quotes.
    After the families, Phase 2 hands them to _category_k_results, which
    builds the tables, runs per-category k's four runs (at the saved live
    defaults' per-trade cap when the run read them, else the primary's,
    their curves ending where the primary's ends) and scores its forecast
    against the primary's k: BacktestSweep.category_k. Those four runs are
    kept there alone, never among the points, scenarios or any family.

    Args:
        candidates (_Candidates): _prepare_candidates() output. CONSUMED: its
            candles_by_ticker and all_pairs attributes are deleted after
            Phase 1, so one _Candidates feeds one sweep.
        initial_balance (float): Simulated starting cash balance in dollars;
            every scenario, half and re-simulation starts from it.
        interval_discount (float | None): The primary k, in (0, 1]. None means
            no override, which _simulate_at_discount resolves to this
            module's copy of TIME_SERIES_INTERVAL_PROB_DISCOUNT.
        sweep (bool): When True, every band is simulated at every k of
            config.INTERVAL_DISCOUNT_SWEEP unioned with the primary k; when
            False, at the primary k alone.
        spread_band (tuple[float, float] | None): The primary band.
            run_backtest_sweep() has already resolved and validated it before
            the fetch; it is resolved again here only so a direct caller (a
            harness handing in its own _Candidates) gets the same default and
            validation — a no-op on an already-resolved tuple.
        band_sweep (bool): When True, sweep every band of
            config.SPREAD_BAND_SWEEP_FLOORS x SPREAD_BAND_SWEEP_CEILINGS
            (unioned with the primary band) and compute the population,
            split-half and concentration scenarios; when False, the primary
            band alone and none of those.
        tier_off_sweep (bool): When True (a band sweep required), also run
            the tier-off family described above. False (default) runs none
            of it: tier_off_scenarios is [] and tier_off_calibrations_by_band
            is {}.
        cap_sweep (bool): When True, return a lazy CapSweep over
            SIZE_CAP_SWEEP (unioned with the run's own cap) on
            BacktestSweep.cap_sweep, seeded from every TIER-ON point
            simulated here (the primary, each swept k and each band-sweep
            scenario; never a tier_off_scenarios
            point) and keeping entries_by_band alive for it; its cells carry the
            populations and checks this run computed (all four populations
            and the checks with band_sweep, "all" alone without). With
            tier_off_sweep as well, also a tier-floors-off CapSweep on
            BacktestSweep.tier_off_cap_sweep, seeded from the family's own
            points only and keeping its entries alive. False (default)
            returns cap_sweep=None and tier_off_cap_sweep=None.
        sell_sweep (bool): When True, also return the sell family described
            above on BacktestSweep.sell_sweep (the caps of the size-cap grid
            with cap_sweep, the run's own cap alone without). False
            (default) returns None.
        live (LiveSettings | None): Keyword-only. run_backtest_sweep's read of
            the saved live defaults (None: none saved, or the file refused);
            left out, read here.
        depth_model (DepthModel | None): Keyword-only. The depth model every
            entry's quotes carry, so every simulation's trades walk synthetic
            books; None (default) fills every trade at the top of the book.
        rebalance_sweep (bool): Keyword-only. When True, also return the
            Rebalance family described above on BacktestSweep.rebalance_sweep
            (the same caps as the sell family). False (default) returns None.
        move_sweep (bool): Keyword-only. When True (rebalance_sweep
            required), the Rebalance family also carries the minimum price
            movements of this module's MIN_PRICE_MOVES
            (RebalanceSweep.min_moves). False (default) leaves them empty.
        maturity_sweep (bool): Keyword-only. When True (rebalance_sweep
            required), the Rebalance family also carries the "Rebalance
            until" choices of this module's REBALANCE_MATURITY_DAYS besides
            "maturity" (RebalanceSweep.maturity_days). False (default)
            leaves them empty.
        close_sweep (bool): Keyword-only. When True, Phase 1 also finds the
            entries of every other "Skip if closing within" choice, and the
            close family described above is returned on
            BacktestSweep.close_sweep. False (default) finds none and returns
            None: the run's passes and log lines are exactly those of a run
            without it.
        category_k_sweep (bool): Keyword-only. When True, per-category k's
            entries are taken in Phase 1 and its results returned on
            BacktestSweep.category_k, as described above. False (default)
            takes none and returns None: the run is exactly a run without
            it.
        series_categories (Mapping | None): Keyword-only. Kalshi's /series
            listing, which files each candidate for the per-category k
            tables (_category_k_results); None (default) or an empty listing
            builds no table. Read only with category_k_sweep.

    Returns:
        BacktestSweep: primary, points (the primary band's k sweep),
            calibration (the primary band's), label_coverage (carried from
            candidates), scenarios, calibrations_by_band,
            same_event_ladders (resolved), split_date, corpus_provenance
            (carried from candidates), config_same_event_ladders (the
            configured switch, read beside same_event_ladders's
            resolution), tier_off_scenarios, tier_off_calibrations_by_band,
            cap_sweep, tier_off_cap_sweep, the fourteen
            live_* fields, entry_checkpoint, sell_sweep, depth_model,
            rebalance_sweep, the run's settings (scheduled_close,
            stale_quote_max_age, max_volume_share, buy_min_days_to_close,
            carried from candidates), close_sweep and category_k — see
            BacktestSweep.

    Raises:
        ValueError: If tier_off_sweep is set without band_sweep (the tier-off
            family is a band-sweep family: its split date, rescans and cells
            are the band sweep's), checked first; if move_sweep is set
            without rebalance_sweep (the minimum price movements are part of
            the Rebalance family), checked next, and so is maturity_sweep
            without rebalance_sweep; from
            config.time_series_spread_band for an invalid band; with
            move_sweep, from _resolve_min_moves for a bad
            MIN_PRICE_MOVES; with maturity_sweep, from
            _resolve_maturity_days for a bad REBALANCE_MATURITY_DAYS; or,
            with close_sweep, from _resolve_close_choices for a bad
            BUY_MIN_DAYS_TO_CLOSE_CHOICES.
        AttributeError: If candidates has already fed a sweep (its
            all_pairs and candles_by_ticker were deleted) — loud rather than
            a silent sweep with no pairs and therefore no entries.
    """
    if tier_off_sweep and not band_sweep:
        raise ValueError("tier_off_sweep needs band_sweep: the tier-off family "
                         "re-runs the band sweep's binding bands")
    if move_sweep and not rebalance_sweep:
        raise ValueError("move_sweep needs rebalance_sweep: the minimum price movements "
                         "are part of the Rebalance family")
    if maturity_sweep and not rebalance_sweep:
        raise ValueError("maturity_sweep needs rebalance_sweep: the \"Rebalance until\" "
                         "choices are part of the Rebalance family")
    # The other "Skip if closing within" choices, checked before any pass
    # runs (0 is off; empty without close_sweep)
    close_days = (_resolve_close_choices(candidates.buy_min_days_to_close)
                  if close_sweep else ())
    start_date = candidates.start_date
    primary_band = time_series_spread_band(spread_band)
    # The saved live defaults: run_backtest_sweep's read, or our own for a
    # direct caller
    if live is _LIVE_NOT_READ:
        live = _live_settings_for_report()
    # The ladder setting this sweep's pairs were extracted under, resolved the
    # way _extract_pairs and _find_entry resolve the unresolved flag carried on
    # candidates (see _Candidates for when those can disagree), for the report.
    ladders = bool(TIME_SERIES_SAME_EVENT_LADDERS if candidates.same_event_ladders is None
                   else candidates.same_event_ladders)
    # The configured switch this run is judged against — read beside the
    # resolution above so one pass reads both (see BacktestSweep.config_same_event_ladders).
    config_ladders = bool(TIME_SERIES_SAME_EVENT_LADDERS)
    if band_sweep:
        # Each grid band through config.time_series_spread_band, so it is
        # validated and normalised exactly like the primary and a grid band
        # equal to the primary is the SAME tuple — the union adds no duplicate.
        grid_bands = {time_series_spread_band((lo, hi))
                      for lo in SPREAD_BAND_SWEEP_FLOORS
                      for hi in SPREAD_BAND_SWEEP_CEILINGS}
        bands = sorted(grid_bands | {primary_band})
    else:
        bands = [primary_band]

    # ── Phase 1: every band's entries, then release the candles ─────────────
    # ── The no-band pre-pass (band sweep only) ──────────────────────────────
    # Every band's accepted Mondays are a SUBSET of the no-band band's, pair by
    # pair, because a band only ever tightens _find_entry's per-Monday tests:
    #   * the floor only rises — threshold = min_price_diff_for_gap(gap,
    #     spread_min=floor) = max(tier, floor) >= tier, the no-band threshold
    #     (floor 0.0 is inert under every tier);
    #   * the leg-price-sum ceiling, 1 - threshold, therefore only falls;
    #   * the spread ceiling only drops (1.0, the no-band ceiling, never fires:
    #     both YES asks are banded into [0.01, 0.99]);
    #   * everything else — the leg order, the deadline gap and its cap, the
    #     horizon, the candle lookups, the refusal of a spread that is not
    #     strictly positive, the live-quote checks, the fee check and "Skip
    #     if closing within" (one minimum for every pass compared here: the
    #     run's own) — never reads the band.
    # Float arithmetic keeps each comparison monotone in the threshold, so no
    # float edge can admit at a band what no band refused. A pair that
    # produced NO entry at (0.0, 1.0) therefore produces none at any band, and
    # rescanning only the pairs that did enter there gives every band exactly
    # the entries a full scan gives it — in the same order, since the subset
    # keeps all_pairs' order (pinned against a full scan per band by
    # TestBandSweepPhaseOneSubset). A single-band run keeps its one full scan.
    # The same argument covers the other "Skip if closing within" choices
    # (close_sweep, below): the rule is a per-Monday test that reads no band
    # and only removes Mondays, so a pair that never enters at (0.0, 1.0)
    # with NO minimum enters at no band with any minimum, at that Tier
    # floors setting. Their rescans therefore start from a no-minimum scan,
    # never from this pre-pass, which applies the run's own minimum.
    no_band = time_series_spread_band((0.0, 1.0))
    no_band_entries: list[dict] | None = None
    rescan: list | None = None
    # With "Skip if closing within" on, what it removed in the run's own pass
    # is counted for one log line: the primary band's pass, tier floors on,
    # when it scans every pair (a single-band run, or a primary band that is
    # the no-band band), else the no-band pre-pass, the one pass that does
    # (a rescan leaves out the pairs the rule kept from entering there)
    skips = None if candidates.buy_min_days_to_close is None else _CloseRuleTally()
    skips_band = no_band if band_sweep else primary_band
    if band_sweep:
        n_ts_pairs = sum(1 for _, pair_type in candidates.all_pairs
                         if pair_type == "time_series")
        logging.info("No-band pre-pass: scanning all %d time-series pairs at %s",
                     n_ts_pairs, _band_label(no_band))
        no_band_entries = _entries_for_band(candidates, no_band, _skips=skips)
        # The pairs that entered at the no-band band, matched on the legs'
        # TICKERS (a duplicate is rescanned, never lost) — a new list;
        # candidates.all_pairs itself is never mutated.
        rescan = _entered_pairs(candidates, no_band_entries)
        logging.info(
            "No-band pre-pass: %d of %d time-series pairs produced an entry; every "
            "other band rescans only those", len(rescan), n_ts_pairs)

    entries_by_band: dict[tuple[float, float], list[dict]] = {}
    for i, band in enumerate(bands, start=1):
        # Announced BEFORE the pass, so a slow band is attributable while it runs
        logging.info("Spread band %d/%d: %s%s", i, len(bands), _band_label(band),
                     " (primary)" if band == primary_band else "")
        if no_band_entries is not None and band == no_band:
            # This band's full scan IS the pre-pass — never run it twice.
            ts_entries = no_band_entries
        elif rescan is None:
            # A single-band run: the one full time-series _find_entry pass,
            # exactly as before the pre-pass existed.
            ts_entries = _entries_for_band(candidates, band, _skips=skips)
        else:
            # The time-series _find_entry pass at this band — the only
            # per-band cost of Phase 1 — narrowed to the pairs the pre-pass
            # proved can enter at all, in the full scan's order.
            ts_entries = _entries_for_band(candidates, band, _pairs=rescan)
        entries_by_band[band] = ts_entries
        # One wording for every band and for a single-band run
        logging.info("Prepared %d candidate entries for sizing", len(entries_by_band[band]))
        # How many Mondays this band's entries qualified on (DR-75), zero included
        _log_qualifying_mondays(entries_by_band[band], band)
    if skips is not None:
        # What "Skip if closing within" removed in the run's own pass, once
        _log_close_rule_tally(skips, candidates.buy_min_days_to_close, skips_band)

    # ── Tier floors off (tier_off_sweep): the bands where a deadline-gap tier
    # binds, entered again with the tiers not applied. A band whose floor is
    # at or above both tiers enters the same pairs on the same Mondays either
    # way (_tier_floors_bind), so it is not entered twice; the dashboard reuses
    # its tier-on run. The pre-pass argument above holds unchanged with the
    # tiers off — the threshold is the floor alone, which still only rises from
    # the no-band band's 0.0, and the ceiling still only drops — so the tier-off
    # no-band band's entries bound every tier-off band's. They need a pre-pass
    # of their OWN: the tier-on one cannot serve, since a pair the tiers refuse
    # at every band can still enter with them off (off_rescan, never rescan).
    tier_off_bands = [band for band in bands if _tier_floors_bind(band)] if tier_off_sweep else []
    tier_off_entries: dict[tuple[float, float], list[dict]] = {}
    off_rescan = off_no_band_entries = None
    if tier_off_bands:
        logging.info(
            "Tier floors off (backtest only): %d of %d spread bands have a floor below a "
            "deadline-gap tier and are entered again without the tiers; the other %d enter "
            "the same pairs either way", len(tier_off_bands), len(bands),
            len(bands) - len(tier_off_bands))
        logging.info("Tier floors off: no-band pre-pass: scanning all %d time-series pairs at %s",
                     n_ts_pairs, _band_label(no_band))
        # The one full tier-off scan, at (0, 1): with the tiers off its
        # threshold is 0.0, no higher than any other band's floor
        off_no_band_entries = _entries_for_band(candidates, no_band, tier_floors=False)
        off_rescan = _entered_pairs(candidates, off_no_band_entries)
        logging.info("Tier floors off: no-band pre-pass: %d of %d time-series pairs produced an "
                     "entry; every other tier-off band rescans only those",
                     len(off_rescan), n_ts_pairs)
        for i, band in enumerate(tier_off_bands, start=1):
            logging.info("Tier floors off: spread band %d/%d: %s", i, len(tier_off_bands),
                         _band_label(band))
            tier_off_entries[band] = (off_no_band_entries if band == no_band
                                      else _entries_for_band(candidates, band, tier_floors=False,
                                                             _pairs=off_rescan))
            logging.info("Tier floors off: prepared %d candidate entries for sizing",
                         len(tier_off_entries[band]))
            _log_qualifying_mondays(tier_off_entries[band], band, tier_floors=False)

    # ── "Skip if closing within": the other choices' entries (close_sweep) ──
    # Every choice of the menu besides the run's own (0 is off), found at
    # every band the run covers, tier floors on and, with the tier-off
    # family, off, after the run's own passes above, which do not change.
    # On a band sweep each Tier floors setting gets ONE full scan with no
    # minimum at the no-band band, and every choice rescans only the pairs
    # that entered there (exact: _close_choice_entries says why). When the
    # run's own choice is off, its own pre-pass IS that scan. The reuse above
    # of the run's own pre-pass as the no-band band's entries stays tied to
    # the run's own choice: that scan applied the run's minimum, which bounds
    # no smaller one. A single-band run scans every pair at its one band per
    # choice (the tier-off family needs a band sweep).
    # days -> band -> that choice's entries, tier floors on and off
    close_entries: dict[int, dict[tuple[float, float], list[dict]]] = {}
    close_off_entries: dict[int, dict[tuple[float, float], list[dict]]] = {}
    # The no-minimum scans' rescan lists: pair tuples, released below with the candles
    close_rescan = close_off_rescan = None
    own_off = candidates.buy_min_days_to_close is None
    if close_days and not band_sweep:
        for days in close_days:
            # The one full time-series pass at the primary band, at this choice
            close_entries[days] = {primary_band: _entries_for_band(
                candidates, primary_band, _close_days=days)}
            logging.info("Other \"Skip if closing within\" choices: %s: %d entries over 1 "
                         "band(s)", _close_choice_label(days),
                         len(close_entries[days][primary_band]))
    elif close_days:
        # Tier floors on, rescanning from the run's own pre-pass when that
        # had no minimum, else from a scan of its own
        close_entries, close_rescan = _close_choice_entries(
            candidates, close_days, bands,
            free_scan=(no_band_entries, rescan) if own_off else None)
        if tier_off_bands:
            # Tier floors off, at the family's binding bands only, the same way
            close_off_entries, close_off_rescan = _close_choice_entries(
                candidates, close_days, tier_off_bands, tier_floors=False,
                free_scan=(off_no_band_entries, off_rescan) if own_off else None)

    # ── Per-category k (category_k_sweep): the entries its own rules find ──
    # Tier floors off, spread band 0-1 and "Skip if closing within" off
    # (config.CATEGORY_K_FIXED_TOGGLES), from the first source that already
    # holds them, else one more full scan. Kept under this name, which the
    # release step below leaves alone, for _category_k_results in Phase 2
    category_k_entries: list[dict] = []
    # Whether they come from a scan of their own, whose records no other
    # list hands to the quotes step
    category_k_scanned = False
    if category_k_sweep:
        if 0 in close_off_entries and no_band in close_off_entries[0]:
            # The close family's tier-off no-band entries at "off": a run
            # whose own choice is on, with the close and tier-off families
            category_k_entries = close_off_entries[0][no_band]
        elif own_off and no_band in tier_off_entries:
            # The tier-off family's no-band entries, found under the run's
            # own choice, which is off
            category_k_entries = tier_off_entries[no_band]
        else:
            logging.info("Per-category k: scanning every time-series pair at %s with the tier "
                         "floors off and \"Skip if closing within\" off", _band_label(no_band))
            category_k_entries = _entries_for_band(candidates, no_band, tier_floors=False,
                                                   _close_days=0)
            category_k_scanned = True

    # The prices that value every entry's trades at market while open (every
    # band's records, tier floors on and off, every closing choice's and
    # per-category k's included), taken from the candles before they are
    # released, with the depth model their synthetic books are built from.
    # Each market's LegQuotes is shared by every record that holds it. The
    # call's two report lines (markets with no readable volume, stale legs)
    # count the run's own records' markets only, so they read as they would
    # in a run without the other closing choices or per-category k.
    own_records = [rec for entries in (*entries_by_band.values(), *tier_off_entries.values())
                   for rec in entries]
    choice_entries = [entries for by_band in (*close_entries.values(), *close_off_entries.values())
                      for entries in by_band.values()]
    _attach_leg_quotes(
        [*own_records, *(rec for entries in choice_entries for rec in entries),
         *(category_k_entries if category_k_scanned else ())],
        candidates.candles_by_ticker, candidates.start_date, depth_model,
        stale_max_age=candidates.stale_quote_max_age,
        volume_share=candidates.max_volume_share,
        report_tickers={rec["entry"][leg]["ticker"] for rec in own_records
                        for leg in ("mA", "mB")})
    # Nothing below reads a candle or the pair list. Releasing both here keeps
    # the peak at a single-band run's entry-pass peak and, like the
    # single-band path (whose pair list dies with _prepare_entries' locals),
    # holds no pair tuple through the simulations: the entry dicts carry the
    # market records they need (mA/mB) and never a candle, and the records'
    # quotes keep only small sampled arrays. Only the scalar fields —
    # label_coverage, start_date, same_event_ladders, corpus_provenance — are
    # read after this point. The pre-passes' rescan lists are lists of pair
    # tuples too, so they go with them (their entries already live on in
    # entries_by_band and tier_off_entries, the other closing choices' in
    # close_entries and close_off_entries, and per-category k's in
    # category_k_entries).
    del candidates.candles_by_ticker, candidates.all_pairs
    del rescan, no_band_entries, off_rescan, off_no_band_entries
    del close_rescan, close_off_rescan, choice_entries, own_records

    # ── Phase 2: simulations ───────────────────────────────────────────────
    primary_entries = entries_by_band[primary_band]
    # Measured from the k-independent entries of the primary band, so it is
    # valid for every k there and is never filtered by any point's Kelly gate.
    # Its floor labels the tiers it applied (a no-op at the default floor 0.0).
    calibration = _interval_calibration(primary_entries, spread_min=primary_band[0])
    # Reported here rather than inside the measurement, mirroring the
    # check_shard_coverage / _log_shard_coverage split. Sub-counts inside the
    # report stay silent at zero, but calibration is None is itself reported
    # with one explanatory line rather than nothing at all (DR-72). Only the
    # primary band's is logged: 36 tables would bury it.
    _log_interval_calibration(calibration)

    # The run's actual result. interval_discount is handed over verbatim —
    # including the None sentinel — so a no-override run prices identically to
    # run_backtest(). Announced before it runs, like every swept point below —
    # its slot used to be unnumbered, so "Sweeping 2/13" was the FIRST counter
    # a reader saw and slot 1 appeared to be missing (TS-21).
    logging.info("Simulating the primary interval discount: k = %s",
                 "config default" if interval_discount is None
                 else f"{interval_discount:.2f}")
    primary = _simulate_at_discount(
        primary_entries, start_date, initial_balance, k=interval_discount,
        spread_band=primary_band, population="all",
    )
    # Read the RESOLVED discount back off the point rather than re-deriving it
    # from the sentinel: one resolution, so the grid membership below cannot
    # disagree with the point it is supposed to contain.
    effective_k = primary.k

    # Union rather than "nearest point": the primary must be an exact member,
    # so an override that is not on the standard grid still gets its own
    # entry. sorted() gives the ascending order BacktestSweep.points promises.
    # The SAME grid for every band, so the band x k table is rectangular.
    grid = sorted(set(INTERVAL_DISCOUNT_SWEEP) | {effective_k}) if sweep else [effective_k]
    if band_sweep:
        logging.info(
            "Re-simulating prepared entries at %d interval discount(s) across %d "
            "spread band(s) (primary k = %.3f, primary band %s)",
            len(grid), len(bands), effective_k, _band_label(primary_band),
        )
    elif len(grid) > 1:
        # A single-band run keeps the pre-band wording byte-for-byte.
        logging.info(
            "Re-simulating %d prepared entries at %d interval discounts (primary k = %.3f)",
            len(primary_entries), len(grid), effective_k,
        )

    # One split date for every scenario, from the PRIMARY band's entries, so
    # every cell's halves cover the same two stretches of history — its
    # TIME-SERIES entries only (every entry the backtest simulates), whose
    # population's halves the dashboard's banner and heatmap read.
    # Each entry's date is its pair's first qualifying Monday, which no k moves
    split_date = None
    if band_sweep:
        primary_ts = [rec for rec in primary_entries if rec["pair_type"] == "time_series"]
        split_date = _split_date(primary_ts, start_date)
        logging.info("Split-half check: entries before %s vs on or after it", split_date)
        # median_low is one of the dates, so H1 (strictly before it) is empty
        # whenever at least half of the entries share the earliest date — and
        # an empty half's 0.0 return is not a measurement. Said here, once,
        # for the band every other band is compared against (another band's,
        # or an "all" point's, halves can also come out empty at this one
        # date, unwarned); the dashboard blanks each such half and leaves it
        # out of its correlation.
        n_h1, n_h2 = (len(half) for half in _split_halves(primary_ts, split_date))
        empty = " and ".join(name for name, n in (("H1", n_h1), ("H2", n_h2)) if n == 0)
        if empty:
            logging.warning(
                "Split-half check: split date %s leaves %s empty; the split-half check "
                "is not measurable for this window (primary band %s: %d time-series "
                "entries before it, %d on or after it)",
                split_date, empty, _band_label(primary_band), n_h1, n_h2)

    points: list[SweepPoint] = []
    scenarios: list[SweepPoint] = []
    calibrations_by_band: dict[tuple[float, float], IntervalCalibration | None] = {}
    # (band, k, population) -> the point simulated here at the run's own cap —
    # the seed a size-cap sweep reuses (CapSweep). Filled only with cap_sweep;
    # it holds references to points already kept above, never a copy.
    eager: dict[tuple, SweepPoint] = {}
    # (band, k, "all") -> the last day the eager "all" point's curve ends on.
    # The sell, Rebalance and close families end every cell's curves there
    # too, so a cell and its eager twin cover one span. Filled only with one
    # of those families (the tier-off loop fills its own map, since the two
    # share keys).
    lazy_end_dates: dict[tuple, date | None] = {}
    lazy_off_end_dates: dict[tuple, date | None] = {}
    lazy_families = sell_sweep or rebalance_sweep or close_sweep
    for bi, band in enumerate(bands, start=1):
        entries = entries_by_band[band]
        # The primary's is the object already measured and logged above.
        calibrations_by_band[band] = (
            calibration if band == primary_band
            else _interval_calibration(entries, spread_min=band[0])
        )
        if band_sweep:
            # Standalone populations, split once per band (they are
            # k-independent subsets) through _population_subsets — the one
            # definition, shared with CapSweep.cell — and both checked
            # populations' halves at the ONE split date. A population with no
            # entry at this band is skipped rather than simulated as an empty
            # scenario.
            populations, halves_by_population = _band_populations(entries, split_date)
            if len(bands) > 1:
                logging.info("Simulating spread band %d/%d: %s%s (%d entries)",
                             bi, len(bands), _band_label(band),
                             " (primary)" if band == primary_band else "", len(entries))

        for ki, point_k in enumerate(grid, start=1):
            if band == primary_band and point_k == effective_k:
                # Already simulated; reuse the object so BacktestSweep.primary
                # and its entries in points and scenarios are one point.
                point = primary
            else:
                # Each non-primary "all" point announces itself here. Its own
                # completion line — and, on a band sweep, those of its
                # split-half, ex-top and population runs, which follow it
                # unannounced — name the k, band and population, so every
                # completion line is self-describing (TS-21).
                logging.info("Sweeping interval discount %d/%d: k = %.2f", ki, len(grid), point_k)
                point = _simulate_at_discount(
                    entries, start_date, initial_balance, k=point_k,
                    spread_band=band, population="all",
                )
            if band == primary_band:
                points.append(point)
            if cap_sweep:
                # Recorded BEFORE the band-sweep-only work below, so a
                # single-band run (band_sweep False) still seeds its cells
                eager[(band, point_k, "all")] = point
            if lazy_families:
                # Keyed by the exact band and k objects the sell, Rebalance
                # and close cells are read with (the tuples this loop and
                # CapSweep.bands/.ks hold)
                lazy_end_dates[(band, point_k, "all")] = _curve_end_date(point)
            if not band_sweep:
                continue

            # The robustness checks on the "all" point (the primary included —
            # same object everywhere it is held), then its population
            # simulations with theirs: [point, *population points], the
            # order scenarios has always held them in
            cell = _band_sweep_cell(
                point, entries, populations, halves_by_population, start_date,
                initial_balance, point_k, band)
            scenarios.extend(cell)
            if cap_sweep:
                # Each population point is its (band, k, population) cell's
                # size-cap seed; cell[0] is the "all" point, recorded above
                for pop_point in cell[1:]:
                    eager[(band, point_k, pop_point.population)] = pop_point

    # ── Tier floors off: every binding band at every k of the SAME grid, the
    # same scenario block as above — populations, halves at the ONE split date,
    # the excluding-top-event check — so the dashboard can swap a tier-off cell
    # in for a tier-on one like for like.
    tier_off_scenarios: list[SweepPoint] = []
    tier_off_calibrations: dict[tuple[float, float], IntervalCalibration | None] = {}
    # (band, k, population) -> the family's own point at the run's own cap —
    # the seed of the TIER-OFF size-cap sweep below. Kept apart from `eager`
    # (the tier-on seeds) because the two share keys: a tier-off point filed
    # there would stand in for a simulation of the tier-on entries. Filled
    # only with cap_sweep; references to points already kept, never copies.
    off_eager: dict[tuple, SweepPoint] = {}
    for bi, band in enumerate(tier_off_bands, start=1):
        entries = tier_off_entries[band]
        # Labelled with the floor alone: the only floor these entries cleared
        tier_off_calibrations[band] = _interval_calibration(entries, spread_min=band[0],
                                                            tier_floors=False)
        populations, halves_by_population = _band_populations(entries, split_date)
        logging.info("Tier floors off: simulating spread band %d/%d: %s (%d entries)",
                     bi, len(tier_off_bands), _band_label(band), len(entries))
        for point_k in grid:
            point = _simulate_at_discount(entries, start_date, initial_balance, k=point_k,
                                          spread_band=band, population="all", tier_floors=False)
            if lazy_families:
                lazy_off_end_dates[(band, point_k, "all")] = _curve_end_date(point)
            # Never recorded in eager: the tier-on CapSweep below re-simulates
            # the TIER-ON entries_by_band, so a tier-off seed would stand in
            # for a simulation of different entries. Recorded in off_eager
            # instead, the seeds of the tier-off CapSweep over these entries.
            cell = _band_sweep_cell(
                point, entries, populations, halves_by_population, start_date,
                initial_balance, point_k, band, tier_floors=False)
            tier_off_scenarios.extend(cell)
            if cap_sweep:
                # Every point of the cell — "all" first — seeds its own
                # (band, k, population), exactly as the tier-on loop records
                for off_point in cell:
                    off_eager[(band, point_k, off_point.population)] = off_point

    # The size caps the grid offers: the run's own cap (every point above
    # carries it, resolved at simulation time) unioned into SIZE_CAP_SWEEP, as
    # the k grid unions its primary, so the eager points are always exact
    # members. Read by the size-cap sweeps and, with the size-cap sweep on, by
    # the sell, Rebalance and close families; a run without the size-cap
    # sweep never reads a point's stamped cap here.
    caps = (tuple(sorted(set(SIZE_CAP_SWEEP) | {primary.size_cap}))
            if cap_sweep else ())
    capped = None
    if cap_sweep:
        # Every other cap, simulated only when a reader asks for a cell. Built
        # after the tier-off family and over the tier-on entries and seeds
        # alone (the family gets its own, below).
        capped = CapSweep(caps=caps, primary_cap=primary.size_cap, bands=tuple(bands),
                          ks=tuple(grid), primary_k=effective_k, start_date=start_date,
                          initial_balance=initial_balance, split_date=split_date,
                          checks=band_sweep, entries_by_band=entries_by_band,
                          eager=eager)
        logging.info("Size-cap sweep: %d caps (%s) x %d band(s) x %d k, simulated on "
                     "demand, one (band, k) cell at a time, when a report reads them",
                     len(caps),
                     ", ".join(_cap_label(c) for c in caps), len(bands), len(grid))

    off_capped = None
    if cap_sweep and tier_off_bands:
        # The same caps over the tier-floors-off family: its binding bands'
        # tier-off entries, seeded from the family's own points only, with
        # the band sweep's checks (the family exists only on one). It keeps
        # tier_off_entries alive for the reader — see CapSweep's retention
        # note.
        off_capped = CapSweep(caps=caps, primary_cap=primary.size_cap,
                              bands=tuple(tier_off_bands), ks=tuple(grid), primary_k=effective_k,
                              start_date=start_date, initial_balance=initial_balance,
                              split_date=split_date, checks=True,
                              entries_by_band=tier_off_entries, eager=off_eager,
                              tier_floors=False)
        logging.info("Tier floors off: size-cap sweep: %d caps x %d binding band(s) x %d k, "
                     "simulated on demand, one (band, k) cell at a time, when a report "
                     "reads them", len(caps), len(tier_off_bands), len(grid))

    sold = None
    if sell_sweep:
        # Every sell level and minimum of days over the same grid, tier floors
        # on and off: the size-cap sweep's caps when it ran, else the run's own
        # cap. Every one of its simulations neither adds to held pairs nor
        # trims, and no eager point exists to start from, so each cell takes
        # its curves' last day from the end-date maps built above; nothing
        # simulated here
        sell_caps = caps if cap_sweep else (primary.size_cap,)
        sold = SellSweep(
            levels=_resolve_sell_levels(), min_days=_resolve_min_days_options(),
            caps=sell_caps, primary_cap=primary.size_cap, bands=tuple(bands),
            off_bands=tuple(tier_off_bands), ks=tuple(grid), primary_k=effective_k,
            start_date=start_date, initial_balance=initial_balance,
            entries_by_band=entries_by_band, off_entries_by_band=tier_off_entries,
            end_dates=lazy_end_dates, off_end_dates=lazy_off_end_dates)
        logging.info("Selling early: %d level(s) x %d minimum-days option(s) x %d size cap(s) "
                     "x %d band(s) (%d with the tier floors off) x %d k, each simulated "
                     "when the dashboard reads it",
                     len(sold.levels), len(sold.min_days), len(sell_caps), len(bands),
                     len(tier_off_bands), len(grid))

    rebalanced = None
    if rebalance_sweep:
        # Every scenario again with held pairs rebalanced — topped up to and
        # sold down to their Kelly size, the two together — over the same grid
        # as the sell family, tier floors on and off, and, when asked for, with
        # each minimum price movement an add-on or a trim can be made to wait
        # for and each "Rebalance until" choice that holds one back near
        # maturity; nothing simulated here
        rebalance_caps = caps if cap_sweep else (primary.size_cap,)
        rebalanced = RebalanceSweep(
            caps=rebalance_caps, primary_cap=primary.size_cap, bands=tuple(bands),
            off_bands=tuple(tier_off_bands), ks=tuple(grid), primary_k=effective_k,
            start_date=start_date, initial_balance=initial_balance,
            entries_by_band=entries_by_band, off_entries_by_band=tier_off_entries,
            end_dates=lazy_end_dates, off_end_dates=lazy_off_end_dates,
            min_moves=_resolve_min_moves() if move_sweep else (),
            maturity_days=_resolve_maturity_days() if maturity_sweep else ())
        logging.info("Rebalancing: %d size cap(s) x %d band(s) (%d with the tier floors off) "
                     "x %d k, each simulated when the dashboard reads it",
                     len(rebalance_caps), len(bands), len(tier_off_bands), len(grid))

    closed = None
    if close_sweep:
        # Every other "Skip if closing within" choice over the same grid,
        # tier floors on and off, from the entries Phase 1 found for each:
        # the size-cap sweep's caps when it ran, else the run's own cap. No
        # eager run applies another choice, so each cell takes its curves'
        # last day from the end-date maps built above; nothing simulated here
        close_caps = caps if cap_sweep else (primary.size_cap,)
        closed = CloseSweep(
            days=close_days, own_days=candidates.buy_min_days_to_close or 0,
            caps=close_caps, primary_cap=primary.size_cap, bands=tuple(bands),
            off_bands=tuple(tier_off_bands), ks=tuple(grid), primary_k=effective_k,
            start_date=start_date, initial_balance=initial_balance,
            entries_by_days=close_entries, off_entries_by_days=close_off_entries,
            end_dates=lazy_end_dates, off_end_dates=lazy_off_end_dates)
        logging.info("Other \"Skip if closing within\" choices: %s x %d size cap(s) x %d "
                     "band(s) (%d with the tier floors off) x %d k, each simulated when a "
                     "report reads it",
                     ", ".join(_close_choice_label(days) for days in close_days) or "none",
                     len(close_caps), len(bands), len(tier_off_bands), len(grid))

    category_k = None
    if category_k_sweep:
        # Per-category k's tables, four runs and scores, from its own
        # entries: at the saved live defaults' per-trade cap when the run read
        # them, else the primary's, every curve ending where the primary's
        # ends, the forecast scored against the primary's k. Its runs stay on
        # the result alone: no point, scenario or family above holds them
        category_k = _category_k_results(
            category_k_entries, start_date=start_date, initial_balance=initial_balance,
            end_date=_curve_end_date(primary), series_categories=series_categories,
            live_cap=live.size_cap if isinstance(live, LiveSettings) else None,
            run_cap=primary.size_cap, single_k=effective_k)

    return BacktestSweep(
        primary=primary, points=points, calibration=calibration,
        label_coverage=candidates.label_coverage,
        scenarios=scenarios,
        calibrations_by_band=calibrations_by_band,
        same_event_ladders=ladders,
        split_date=split_date,
        # One fact about the one corpus, like label_coverage: the header's
        # corpus line and the run's closing line read it (DR-13)
        corpus_provenance=candidates.corpus_provenance,
        config_same_event_ladders=config_ladders,
        tier_off_scenarios=tier_off_scenarios,
        tier_off_calibrations_by_band=tier_off_calibrations,
        cap_sweep=capped,
        tier_off_cap_sweep=off_capped,
        # The saved live defaults' rule, filter, k, per-trade cap, rebalance
        # and sell settings, from the one read above
        **_live_rule_fields(live),
        # For the dashboard header: the schedule every entry pass scanned at
        entry_checkpoint=SCHEDULED_RUN.label(),
        sell_sweep=sold,
        # Where every trade's synthetic book came from, for the page's header
        depth_model=depth_model,
        rebalance_sweep=rebalanced,
        # Whether every market's close was read as a live run reads it
        scheduled_close=candidates.scheduled_close,
        # The stale-quote limit every entry, sale and trim was held to (False: off)
        stale_quote_max_age=(False if candidates.stale_quote_max_age is None
                             else candidates.stale_quote_max_age),
        # The volume cap every buy and sale was held to (False: off)
        max_volume_share=(False if candidates.max_volume_share is None
                          else candidates.max_volume_share),
        # "Skip if closing within": the days every entry pass applied (False: off)
        buy_min_days_to_close=(False if candidates.buy_min_days_to_close is None
                               else candidates.buy_min_days_to_close),
        # What the side data says about the pairs, as counts (report only)
        extra_data_report=candidates.extra_data_report,
        # The other "Skip if closing within" choices, lazy (None: not asked for)
        close_sweep=closed,
        # Per-category k's results (None: not asked for, or no table built)
        category_k=category_k,
    )


def run_backtest_sweep(
    hist_client: Any,
    live_client,
    start_date: date = date(2024, 1, 1),
    initial_balance: float = 10_000.0,
    use_cache: bool = True,
    max_horizon_days: int | None = None,
    interval_discount: float | None = None,
    sweep: bool = True,
    same_event_ladders: bool | None = None,
    spread_band: tuple[float, float] | None = None,
    band_sweep: bool = False,
    tier_off_sweep: bool = False,
    cap_sweep: bool = False,
    sell_sweep: bool = False,
    *,
    depth_model: DepthModel | None = None,
    rebalance_sweep: bool = False,
    move_sweep: bool = False,
    maturity_sweep: bool = False,
    fee_multipliers: dict | None = None,
    scheduled_close: bool | None = None,
    stale_quote_max_age: Any = None,
    max_volume_share: Any = None,
    buy_min_days_to_close: Any = None,
    close_sweep: bool = False,
    category_k_sweep: bool = False,
    series_categories: Mapping | None = None,
) -> BacktestSweep:
    """
    Replay the time-series pair strategy at one interval discount, or at a grid
    of them — and, optionally, across a grid of time-series spread bands.

    The richer sibling of run_backtest(): same simulation, but it also returns
    the empirical-discount calibration and, by default, one full re-simulation
    per discount on config.INTERVAL_DISCOUNT_SWEEP so a report can offer a k
    selector without a re-run. With band_sweep it additionally crosses every
    band of config.SPREAD_BAND_SWEEP_FLOORS x SPREAD_BAND_SWEEP_CEILINGS with
    that k grid and simulates the time-series (ladders + cross-event),
    ladder and cross-event populations, a split-half check and an
    excluding-top-event check per cell (on the "all" and "time_series"
    points) — the backtest-only scenario explorer. run_backtest() remains the
    two-tuple entry point; this is what backtest.py calls when it needs the
    sweep payload.

    It is the composition _prepare_candidates() + _sweep_from_candidates().
    The expensive half runs ONCE: _prepare_candidates() (fetch, prefilter,
    grouping, pair extraction, candlesticks) depends on neither the band nor
    k. Only the _find_entry pass is repeated per band (the band acts there and
    nowhere else), and only _simulate_at_discount() — Kelly gate,
    Pass 2, equity curve — per simulated scenario; it must be a full
    re-simulation rather than a re-score: k decides which candidates exist,
    and they then compete for the same simulated cash and ladders.
    _interval_calibration() is computed once per band.

    The primary point is simulated at the primary band with the caller's
    interval_discount passed through verbatim, sentinel included, so with no
    override (and the default band) it prices exactly as run_backtest() does
    (k=None is resolved inside _simulate_at_discount, to this module's copy
    of TIME_SERIES_INTERVAL_PROB_DISCOUNT).
    Its resolved k is then read back off the point and unioned into the sweep
    grid, so the primary is always an EXACT grid member — an
    --interval-discount 0.62 run gets a grid entry at exactly 0.62 rather than
    the nearest standard point — and it is the same object in points (and
    scenarios), never a re-simulated copy. The primary band is likewise
    unioned into the band grid.

    With tier_off_sweep (a band sweep required) every band where a
    deadline-gap tier floor binds — on the shipped grid the 18 bands with a
    floor below 0.30 — is entered and simulated a second time with the tiers
    not applied: that band's floor alone gates pB − pA (which must still be
    strictly positive) and sets the leg-price-sum ceiling (1 − floor), and
    nothing else moves (the 30-day gap cap, the band ceiling, the live-quote
    and fee checks, the Kelly gate, ladders and the primary scenario). The
    family comes back as BacktestSweep.tier_off_scenarios and
    tier_off_calibrations_by_band — backtest-only reporting data, like the
    band sweep's own — and leaves every tier-on figure exactly as it is
    without it. It is opt-in here (False by default, the band_sweep
    pattern); backtest.py turns it on together with the band sweep.

    This function never writes config.py or the saved live defaults. The
    calibration it reports, and the per-category k table it builds, are for
    a human to act on: live sizing keeps reading the saved live defaults' k
    or per-category k table (or main.py's --interval-discount or
    --category-k) whatever is passed here; no band, tier setting or table
    here reaches live.

    It reports the saved live defaults' time-series rule, category/tag
    filter, k, caps, add-to-held, sell and trim settings: one fail-soft read
    before the fetch, recorded on the live_* fields and, worded by
    _live_rule_line, logged last ("none recorded" when no usable defaults
    are saved).

    With sell_sweep, the result also carries the dashboard's "Sell" family
    (BacktestSweep.sell_sweep): every level of config.TAKE_PROFIT_LEVELS, each
    with every minimum of days before maturity of config.TAKE_PROFIT_MIN_DAYS,
    over the same grid, tier floors on and off, with no adding to held pairs
    and no trimming, simulated only when the dashboard reads it. The run logs
    one setting line for it and, from _sweep_from_candidates, one summary line.

    With rebalance_sweep, the result also carries the dashboard's
    "Rebalance" family (BacktestSweep.rebalance_sweep): every scenario of the
    same grid with held pairs rebalanced at each weekly checkpoint — topped
    up to their Kelly size when they have room and sold down to it when
    they have grown past it (_simulate_at_discount's add_to_held and
    trim_to_kelly, always together) — tier floors on and off, simulated only
    when the dashboard reads it. With move_sweep as well, it also covers
    every minimum price movement of config.MIN_PRICE_MOVES
    (RebalanceSweep.min_moves); with maturity_sweep, every "Rebalance until"
    choice of config.REBALANCE_MATURITY_DAYS besides "maturity"
    (RebalanceSweep.maturity_days). The run logs a setting line for the family
    (naming the wait after a trade, REBALANCE_MIN_DAYS_SINCE_TRADE), one
    saying whether the minimum price movements are on, and, from
    _sweep_from_candidates, one summary line.

    With close_sweep, the result also carries the other "Skip if closing
    within" choices (BacktestSweep.close_sweep): every choice of
    config.BUY_MIN_DAYS_TO_CLOSE_CHOICES besides the run's own, each with
    its own entries (found during the run, after the run's own) and its
    results over the same grid, tier floors on and off, simulated only when
    a report reads them, with no adding to held pairs, no trimming and no
    selling. _sweep_from_candidates logs what it found and one summary line.

    With category_k_sweep, the result also carries per-category k's results
    (BacktestSweep.category_k, _category_k_results): the table built from
    the run's own candidates, filed by Kalshi's /series listing
    (series_categories), its four runs (Rebalance no, and yes until
    maturity, 1 day and 7 days before maturity) and the forecast scores,
    logged in one line. They are None when the listing could not be read
    (one WARNING says so), no candidate could build a table, or the all-time
    table was too large to keep (config.K_TABLE_MAX_BYTES), and the runs
    and scores are left out when fewer than
    config.CATEGORY_K_MIN_TABLE_CANDIDATES candidates settled before the
    run's last Monday (one line says so).

    Args:
        hist_client (Any): Signed client for the historical archive/live endpoints.
        live_client: Client passed through to _prepare_candidates(), which
            fetches the settled markets and each pair market's event fee
            override and event facts with it.
        start_date (date): Earliest settlement date to include.
        initial_balance (float): Simulated starting cash balance in dollars.
        use_cache (bool): Whether to reuse the disk-cached assembled market list.
        max_horizon_days (int | None): Optional opt-in bet-horizon cap, passed
            straight through to _prepare_candidates(), which carries it to
            every entry pass. None applies no cap.
        interval_discount (float | None): Interval discount for the primary
            point, in (0, 1]. None (default) means "no override", which
            resolves to config.TIME_SERIES_INTERVAL_PROB_DISCOUNT (config.py's
            k, not necessarily the saved live defaults' k live sizing reads).
        sweep (bool): When True (default), also simulate every discount in
            config.INTERVAL_DISCOUNT_SWEEP. When False, points holds the
            primary alone (and a band sweep simulates each band at the
            primary k only) — the escape hatch for a full-history run where
            the extra passes are not worth their time.
        same_event_ladders (bool | None): Whether two dated cumulative rungs
            of ONE event may pair for this run. None (the default)
            resolves this module's TIME_SERIES_SAME_EVENT_LADDERS (bound from
            config at import) at call time — the value the live finder uses.
            Passing it here is the SUPPORTED way to flip ladders for one
            backtest and needs no monkeypatching at all; patching
            config.TIME_SERIES_SAME_EVENT_LADDERS would be a silent no-op.
            Passed straight through to _prepare_candidates(), which hands it
            to pair extraction and carries it, unresolved, to every entry
            pass, so it is band- and k-INDEPENDENT like everything else
            there: it changes which pairs exist, not how any of them is
            priced, and therefore applies identically to every scenario.
            Like --interval-discount, it never reaches live sizing: nothing
            here writes config.py. Its resolved value is recorded on
            BacktestSweep.same_event_ladders, alongside the configured switch
            itself (BacktestSweep.config_same_event_ladders) — the ladder log
            line below names whether this run's resolved value replays that
            switch or departs from it.
        spread_band (tuple[float, float] | None): The primary scenario's
            BACKTEST-only time-series spread band (floor, ceiling) on pB − pA.
            None (default) resolves config.BACKTEST_DEFAULT_SPREAD_BAND —
            (0.0, 1.0), no band. Resolved and validated at the
            TOP of this function, before anything is logged or fetched, so a
            bad band fails in milliseconds rather than after the fetch.
        band_sweep (bool): When True, also sweep every band of the config
            grid and compute BacktestSweep.scenarios, split_date and every
            band's calibration. False (default) sweeps
            k at the primary band alone.
        tier_off_sweep (bool): When True (band_sweep required), also compute
            the tier-off family above — BacktestSweep.tier_off_scenarios and
            tier_off_calibrations_by_band. False (default) computes none of
            it. Validated at the TOP of this function, beside the band,
            before anything is logged or fetched.
        cap_sweep (bool): When True, also return BacktestSweep.cap_sweep — a
            lazy CapSweep over SIZE_CAP_SWEEP (the per-trade Kelly size caps
            5%..95% and no cap) that simulates each other cap
            only when a reader asks for a (band, k) cell. Every point this function
            returns is still sized at the run's own cap
            (config.BUDGET_FRACTION), and the flag adds no simulation to the
            run itself. With tier_off_sweep too, also
            BacktestSweep.tier_off_cap_sweep — the same over the
            tier-floors-off family, seeded from its own points. False
            (default) returns cap_sweep=None and tier_off_cap_sweep=None, as
            does the infeasible window. Backtest-only: live sizing never reads
            either.
        sell_sweep (bool): When True, also return BacktestSweep.sell_sweep —
            a lazy SellSweep over every level of config.TAKE_PROFIT_LEVELS and
            every minimum of days of config.TAKE_PROFIT_MIN_DAYS. The flag
            adds no simulation to the run itself. False (default)
            returns None, as does the infeasible window. Backtest-only: live
            selling never reads it.
        rebalance_sweep (bool): Keyword-only. When True, also return
            BacktestSweep.rebalance_sweep — a lazy RebalanceSweep over the
            same grid (every cap of SIZE_CAP_SWEEP with cap_sweep, the run's
            own cap alone without), every simulation adding to and trimming
            held pairs. The flag adds no simulation to the run itself. False
            (default) returns None, as does the infeasible window. A live
            run rebalances by its own saved settings, never by this family.
        move_sweep (bool): Keyword-only. When True (rebalance_sweep
            required), BacktestSweep.rebalance_sweep also carries every
            minimum price movement of config.MIN_PRICE_MOVES
            (RebalanceSweep.min_moves). The flag adds no simulation to the
            run itself. False (default) leaves min_moves empty. Validated at
            the TOP of this function, before anything is logged or fetched.
            Backtest-only.
        maturity_sweep (bool): Keyword-only. When True (rebalance_sweep
            required), BacktestSweep.rebalance_sweep also carries every
            "Rebalance until" choice of config.REBALANCE_MATURITY_DAYS
            besides "maturity" (RebalanceSweep.maturity_days). The flag adds
            no simulation to the run itself. False (default) leaves
            maturity_days empty. Validated at the TOP of this function, with
            move_sweep. Backtest-only: a live run holds its rebalancing back
            near maturity by its own saved rebalance_min_days_to_maturity.
        depth_model (DepthModel | None): Keyword-only. The depth model every
            trade's synthetic order book is built from
            (depth_model.load_depth_model()); None (default) fills every trade
            at the top of the book. Recorded on BacktestSweep.depth_model and
            named on one log line.
        fee_multipliers (dict | None): Keyword-only. series ticker -> fee
            multiplier (historical.load_series_fee_multipliers), handed
            straight to _prepare_candidates(); backtest.py passes the copy it
            read with the production client. None (default) reads the cached
            copy there. Carried only; no fee reads it yet.
        scheduled_close (bool | None): Keyword-only. Whether to read each
            market's scheduled close where a live run reads its close, handed
            straight to _prepare_candidates(); None (default) resolves
            BACKTEST_SCHEDULED_CLOSE there, at call time.
        stale_quote_max_age (Any): Keyword-only. The stale-quote limit in
            seconds (_resolve_stale_quote_max_age): None (default) resolves
            this module's BACKTEST_STALE_QUOTE_MAX_AGE_SECONDS at call time,
            False turns the check off, a positive number sets it. Logged on
            one setting line and recorded on the result
            (BacktestSweep.stale_quote_max_age).
        max_volume_share (Any): Keyword-only. The volume cap's share
            (_resolve_max_volume_share): None (default) resolves this
            module's BACKTEST_MAX_VOLUME_SHARE at call time, False turns the
            cap off, a share in (0, 1] sets it. Logged on one setting line
            and recorded on the result (BacktestSweep.max_volume_share).
        buy_min_days_to_close (Any): Keyword-only. The "Skip if closing
            within" minimum in days (_resolve_buy_min_days_to_close): None
            (default) resolves this module's BUY_MIN_DAYS_TO_CLOSE_DEFAULT at
            call time, False or 0 turns the rule off, another of config's
            BUY_MIN_DAYS_TO_CLOSE_CHOICES sets it. Applied in _find_entry,
            logged with what it removed, and recorded on the result
            (BacktestSweep.buy_min_days_to_close); a max_horizon_days at or
            below it logs a WARNING.
        close_sweep (bool): Keyword-only. When True, also return
            BacktestSweep.close_sweep — a lazy CloseSweep over every other
            choice of this module's BUY_MIN_DAYS_TO_CLOSE_CHOICES
            (_resolve_close_choices, checked before any fetch), over the same
            grid (with cap_sweep, every cap of SIZE_CAP_SWEEP and the run's
            own cap; without, the run's own cap alone). It adds a few entry
            passes to the run and no simulation. False (default) returns
            None, as does the infeasible window. Backtest-only: a live run
            applies its own saved choice.
        category_k_sweep (bool): Keyword-only. When True, also return
            BacktestSweep.category_k, per-category k's results, built after
            the run's primary point from the entries per-category k's own
            rules find (tier floors off, spread band 0-1, "Skip if closing
            within" off): taken from the close family or the tier-off family
            when either already holds them, else found by one more entry
            pass. False (default) returns None, as does the infeasible
            window, and the run is exactly a run without it.
        series_categories (Mapping | None): Keyword-only. Kalshi's /series
            listing (historical.load_series_categories' map), which files
            each candidate by the category live runs file a pair by. Read
            only with category_k_sweep; None (default) or an empty listing
            builds no table.

    Returns:
        BacktestSweep: primary (the effective-discount, primary-band result),
            points (the primary band's k sweep, ascending, always containing
            primary), calibration (the primary band's; None when no
            time-series candidate was measurable), label_coverage (the run's
            outcome-label census, None when the feasibility short-circuit
            skipped the fetch), and the band-sweep payload — scenarios,
            calibrations_by_band, split_date — plus the
            resolved same_event_ladders, the configured switch it is judged
            against (config_same_event_ladders), the corpus's provenance,
            None when not recorded, the tier-off family, empty unless
            tier_off_sweep, the lazy cap_sweep and tier_off_cap_sweep,
            the live_* fields, entry_checkpoint, the
            lazy sell_sweep, depth_model, the lazy rebalance_sweep, the
            run's settings (scheduled_close, stale_quote_max_age,
            max_volume_share, buy_min_days_to_close), the lazy close_sweep
            and category_k — see BacktestSweep.

    Raises:
        ValueError: Before any fetch or log line, if tier_off_sweep is set
            without band_sweep, if move_sweep or maturity_sweep is set
            without rebalance_sweep, if interval_discount is not a number in
            (0, 1], if this module's REBALANCE_MIN_DAYS_SINCE_TRADE
            is not a whole number from 0 to
            config.REBALANCE_MIN_DAYS_SINCE_TRADE_MAX (checked on every
            run), if sell_sweep is set and this module's
            TAKE_PROFIT_HOLD_DAYS is not a whole number from 1 to
            _HOLD_DAYS_MAX, its TAKE_PROFIT_LEVELS is not a non-empty
            collection of distinct real numbers in (0, 1] or its
            TAKE_PROFIT_MIN_DAYS is not a non-empty collection of distinct
            whole numbers of at least 1, if move_sweep is set and this
            module's MIN_PRICE_MOVES is not a non-empty collection of
            distinct real numbers in (0, 1], if maturity_sweep is set and
            this module's REBALANCE_MATURITY_DAYS is not a tuple, holds a
            value that is not an int or names one twice, if
            stale_quote_max_age (or,
            with None, this module's BACKTEST_STALE_QUOTE_MAX_AGE_SECONDS) is
            not a positive, finite number of seconds, None or False, if
            max_volume_share (or, with None, this module's
            BACKTEST_MAX_VOLUME_SHARE) is not a share in (0, 1], None or
            False, if buy_min_days_to_close (or, with None, this module's
            BUY_MIN_DAYS_TO_CLOSE_DEFAULT) is not one of config's
            BUY_MIN_DAYS_TO_CLOSE_CHOICES, None or False, if close_sweep is
            set and this module's BUY_MIN_DAYS_TO_CLOSE_CHOICES is not a
            tuple of distinct whole numbers of days of at least 0, or if
            spread_band is not a valid band; and,
            before any fetch, from _prepare_candidates() when SCHEDULED_RUN
            cannot place the entry checkpoints (a configuration error).
        TypeError: From config.time_series_spread_band, before any fetch, if
            spread_band is not a pair of numbers.
        KeyError: Propagates out of the candlestick-fetch pool
            (_fetch_candles_parallel) if a ticker needed by a candidate pair
            was not properly excluded by the eligibility prefilter — a real
            defect rather than a ticker with no price history.

    Note:
        When _prepare_candidates()'s feasibility pre-check fails, no
        simulation is possible at any discount or band: the result is a sweep
        holding one empty point (built by the same _simulate_at_discount()
        call every other point comes from, over an empty entry list, so its
        shape, its resolved k and its band stamp cannot drift from a real
        one), calibration=None, label_coverage=None, scenarios=[],
        calibrations_by_band={}, an empty tier-off family and the resolved
        same_event_ladders, with the configured switch
        (config_same_event_ladders), the entry checkpoint
        and, when usable live defaults are saved, the live_* fields recorded,
        and the live-rule line logged either way, so callers need no special
        case. No sell, Rebalance or close family is built there (all are None).

        Before the fetch, one INFO line names the entry checkpoint and its UTC
        times over [start_date, today]; it never raises. _prepare_candidates
        then raises ValueError for a bad schedule, or OverflowError for a
        start_date whose next run weekday is past date.max.
    """
    # Resolved and validated FIRST — before anything is logged or fetched: an
    # invalid band is a caller bug, and it must surface in milliseconds, not
    # after a multi-hour fetch. config owns the default and the rule.
    primary_band = time_series_spread_band(spread_band)
    # The same for the tier-off family, a band-sweep family: without the band
    # sweep there is no grid, split date or rescan for it to re-run
    if tier_off_sweep and not band_sweep:
        raise ValueError("tier_off_sweep needs band_sweep: the tier-off family "
                         "re-runs the band sweep's binding bands")
    # ... and for the minimum price movements, which are part of the
    # Rebalance family: without that family there is nothing for a minimum to
    # hold back
    if move_sweep and not rebalance_sweep:
        raise ValueError("move_sweep needs rebalance_sweep: the minimum price movements "
                         "are part of the Rebalance family")
    # ... and so are its "Rebalance until" choices
    if maturity_sweep and not rebalance_sweep:
        raise ValueError("maturity_sweep needs rebalance_sweep: the \"Rebalance until\" "
                         "choices are part of the Rebalance family")
    # ... and for the wait after a trade before an add-on or a trim, on every
    # run, since the dashboard names it on every page
    wait_days = _resolve_rebalance_min_days()
    # ... and, when the sell family rides the result, for the sell rule's day
    # count, the sell levels and the minimum-days options, which the
    # dashboard otherwise reads only after the run
    hold_days = _resolve_hold_days() if sell_sweep else None
    if sell_sweep:
        _resolve_sell_levels()
        _resolve_min_days_options()
    # ... and, when the Rebalance family carries them, for the minimum price
    # movements, which the dashboard likewise reads only after the run
    min_moves = _resolve_min_moves() if move_sweep else ()
    # ... and for its "Rebalance until" choices, the same way
    if maturity_sweep:
        _resolve_maturity_days()
    # ... and for the stale-quote limit (None: the check is off)
    stale_limit = _resolve_stale_quote_max_age(stale_quote_max_age)
    # ... and for the volume cap (None: off)
    volume_share = _resolve_max_volume_share(max_volume_share)
    # ... and for "Skip if closing within" (None: off)
    buy_min_days = _resolve_buy_min_days_to_close(buy_min_days_to_close)
    # ... and, when the close family rides the result, for the menu's other
    # choices, which the run finds entries for after its own
    if close_sweep:
        _resolve_close_choices(buy_min_days)
    # And for k: every simulation hands it to the live sizer, whose
    # LiveSettings takes only a k in (0, 1]
    if interval_discount is not None and (
            isinstance(interval_discount, bool)
            or not isinstance(interval_discount, numbers.Real)
            or not 0.0 < interval_discount <= 1.0):
        raise ValueError(f"interval_discount (k) must be in (0, 1], got {interval_discount!r}")

    logging.info("Starting backtest from %s with $%.2f", start_date, initial_balance)

    # Logged with its SOURCE, not just its value: a run that reads the config
    # and one that was handed the same value on the command line are different
    # facts about what produced the numbers below, and DR-73's switch is the
    # one input here that changes which PAIRS exist rather than how they are
    # priced. Resolved for the log (and the infeasible return) only —
    # _prepare_candidates takes the sentinel verbatim and resolves it itself,
    # so there is exactly one resolution that the run actually depends on.
    ladders = (TIME_SERIES_SAME_EVENT_LADDERS if same_event_ladders is None
               else same_event_ladders)
    # ... and judged against the switch this checkout's live finder runs with:
    # an override the other way does not replay that rule, and the line says so.
    config_ladders = bool(TIME_SERIES_SAME_EVENT_LADDERS)
    if same_event_ladders is None:
        source = "config.TIME_SERIES_SAME_EVENT_LADDERS"
    elif bool(ladders) == config_ladders:
        source = "run-level override, same as this checkout's config"
    else:
        source = ("run-level override; config.TIME_SERIES_SAME_EVENT_LADDERS is "
                  f"{'on' if config_ladders else 'off'} in this "
                  "checkout, so this run does not replay its live rule")
    logging.info(
        "Same-event deadline ladders (DR-73): %s (%s)",
        "on" if ladders else "off", source,
    )
    # The same idiom for the band: the resolved value and where it came from,
    # so a report can never be read as the default band when it was not.
    logging.info(
        "Time-series spread band (backtest only): %s (%s); band sweep %s",
        _band_label(primary_band),
        "config.BACKTEST_DEFAULT_SPREAD_BAND" if spread_band is None
        else "run-level override",
        "on" if band_sweep else "off",
    )
    # And for the per-trade size cap: the cap every point below is sized
    # under (this module's BUDGET_FRACTION, resolved at call time, so a
    # monkeypatched value is the one printed), and whether the lazy size-cap
    # sweep rides the result.
    run_cap = _resolve_size_cap(None)
    logging.info(
        "Per-trade size cap (backtest): %s%% (config.BUDGET_FRACTION); size-cap sweep %s",
        _cap_percent(run_cap),
        "on" if cap_sweep else "off",
    )
    # And the entry checkpoint, with its UTC times over [start_date, today].
    # This line never raises (it reports the times as not computable);
    # _prepare_candidates just below refuses a bad schedule.
    try:
        times = _checkpoint_utc_times(start_date, datetime.now(UTC).date())
    except (ZoneInfoNotFoundError, ValueError, OSError, OverflowError) as exc:
        where = f"UTC times not computable ({type(exc).__name__})"
    else:
        where = (f"{'/'.join(times)} UTC in this window" if times
                 else "no checkpoint in this window")
    logging.info(
        "Entry checkpoint (backtest): %s (config.SCHEDULED_RUN, once a week; the live "
        "scheduler runs at config.SCHEDULER_RUN_TIMES instead): %s",
        SCHEDULED_RUN.label(), where,
    )
    # And for the sell family: it is simulated when the dashboard reads it,
    # never during the run, so the line says whether it rides the result,
    # naming when a position is sold
    logging.info(
        "Selling early (backtest): %s",
        f"on — a position is sold {_hold_days_text(hold_days)} "
        "(config.TAKE_PROFIT_HOLD_DAYS); the dashboard's Sell select is simulated "
        "when the dashboard is built"
        if sell_sweep else "off — the dashboard's Sell select stays disabled",
    )
    # And for the Rebalance family, the same way, naming its wait after a trade
    logging.info(
        "Rebalancing (backtest): %s",
        f"on — a held pair is added to or trimmed {_rebalance_wait_text(wait_days)} "
        "(config.REBALANCE_MIN_DAYS_SINCE_TRADE); the dashboard's Rebalance select is "
        "simulated when the dashboard is built"
        if rebalance_sweep else "off — the dashboard's Rebalance select stays disabled",
    )
    # ... and, on a run with that family, whether it also carries the minimum
    # price movements an add-on or a trim can be made to wait for, named by
    # the range they span
    if rebalance_sweep:
        logging.info(
            "Rebalancing (backtest): minimum price movements %s",
            f"on — the dashboard's Min. price movement select ({_moves_span(min_moves)}, "
            "config.MIN_PRICE_MOVES) is simulated when the dashboard is built"
            if move_sweep else
            "off — the dashboard's Min. price movement select stays disabled",
        )
    # And the depth model this run builds every trade's synthetic book from
    # (load_depth_model's own line says it was loaded)
    if depth_model is None:
        logging.info("Depth model: none — every trade fills at the top of the book")
    else:
        logging.info("Depth model: %d snapshot(s), %d ladders, taken %s to %s",
                     depth_model.snapshots, depth_model.ladders,
                     depth_model.first_taken or "unknown", depth_model.last_taken or "unknown")
    # And whether each market's close is read as a live run reads it (the
    # scheduled close, by a rule learned per series) or as it actually was.
    # Resolved for the log and the infeasible return; _prepare_candidates
    # takes the sentinel and resolves it itself, as it does the ladder flag
    scheduled_on = bool(BACKTEST_SCHEDULED_CLOSE if scheduled_close is None
                        else scheduled_close)
    logging.info(
        "Scheduled close (backtest): %s (%s)",
        "on — a market's days to maturity, a cross-event pair's order and gap and "
        "the horizon read its scheduled close where its series has a rule"
        if scheduled_on else
        "off — every market's close is its realized close",
        "config.BACKTEST_SCHEDULED_CLOSE" if scheduled_close is None
        else "run-level override",
    )
    # And whether an entry, a sale or a Kelly trim needs each market's quote
    # to have moved, or traded, recently (_quote_is_fresh)
    logging.info(
        "Stale-quote check (backtest): %s (%s)",
        f"on — an entry, a sale or a Kelly trim at a checkpoint needs each of its "
        f"markets to have traded, or moved its quote, within {_stale_hours_text(stale_limit)} "
        f"hours before it" if stale_limit is not None else
        "off — a quote is traded on however long it has been unchanged",
        "config.BACKTEST_STALE_QUOTE_MAX_AGE_SECONDS" if stale_quote_max_age is None
        else "run-level override",
    )
    # And how much of a market's next-day volume a buy or a sale may take
    logging.info(
        "Volume cap (backtest): %s (%s)",
        f"on — a buy or a sale at a checkpoint may take at most {_share_text(volume_share)} "
        f"of the contracts that traded in each of its markets over the next "
        f"{_stale_hours_text(BACKTEST_VOLUME_SHARE_WINDOW_SECONDS)} hours (it reads hours "
        f"a live run cannot see, and only ever makes a trade smaller)"
        if volume_share is not None else
        "off — a trade is held only to the modeled book",
        "config.BACKTEST_MAX_VOLUME_SHARE" if max_volume_share is None
        else "run-level override",
    )
    # And whether a purchase is held back near its markets' close, and what
    # close the backtest judges each market on
    logging.info(
        "Skip if closing within (backtest): %s (%s)",
        f"{buy_min_days} days — a pair is bought, or added to, only at a Monday checkpoint "
        f"at least {buy_min_days} days (24-hour spans) before each of its markets closes; "
        "a market's close is its scheduled close where one is known, else the start "
        "(00:00 UTC) of the last day its wording names, never the close Kalshi recorded"
        if buy_min_days is not None else
        "off — a pair is bought however soon its markets close",
        "config.BUY_MIN_DAYS_TO_CLOSE_DEFAULT" if buy_min_days_to_close is None
        else "run-level override",
    )
    if (max_horizon_days is not None and buy_min_days is not None
            and max_horizon_days <= buy_min_days):
        # The horizon keeps a Monday only when its markets close within its
        # days of that Monday; "Skip if closing within" keeps one only when
        # they close at least its days after the checkpoint. Below, only a
        # market Kalshi closed before the date in its wording can pass both
        # (the horizon reads the close Kalshi recorded where no schedule is
        # carried, the rule the wording); at equal, also one closing on the
        # horizon's last day after the checkpoint's hour. A warning, not a
        # refusal, as in a live run
        if max_horizon_days < buy_min_days:
            why = (f"is below this run's \"Skip if closing within\" of {buy_min_days} days: "
                   f"a Monday is kept only when its markets close within {max_horizon_days} "
                   f"days of it and also at least {buy_min_days} days after it, which only a "
                   "market that closed before the date in its wording can do, so the "
                   "backtest buys next to nothing")
        else:
            why = (f"equals this run's \"Skip if closing within\" of {buy_min_days} days: a "
                   f"Monday is kept only when its markets close within {max_horizon_days} "
                   f"days of it and also at least {buy_min_days} days after its checkpoint, "
                   "so the backtest buys next to nothing")
        logging.warning("--max-horizon-days %d %s", max_horizon_days, why)
    # The saved live defaults (never main.py's per-run overrides), read ONCE
    # before the fetch, so a refused file warns at the top of the run
    live = _live_settings_for_report()

    # The band- and k-independent half — one fetch, one pairing, one candle
    # fetch, reused by every band and every point below. None means the
    # feasibility pre-check failed. The ladder flag rides through unresolved
    # and is carried on the result to every entry pass (DR-73c).
    candidates = _prepare_candidates(
        hist_client, live_client, start_date, use_cache, max_horizon_days,
        same_event_ladders=same_event_ladders,
        fee_multipliers=fee_multipliers, scheduled_close=scheduled_close,
        stale_quote_max_age=stale_quote_max_age, max_volume_share=max_volume_share,
        buy_min_days_to_close=buy_min_days_to_close,
    )
    if candidates is None:
        # Nothing can be simulated at any discount or band. Build the empty
        # point through the normal path (an empty entry list yields no trades
        # and a flat curve) so it resolves the discount sentinel, stamps the
        # band and shapes its equity curve exactly as every other point does.
        empty = _simulate_at_discount(
            [], start_date, initial_balance, k=interval_discount,
            spread_band=primary_band,
        )
        # label_coverage is None on this path by construction — the fetch was
        # skipped, so nothing was censused. The dashboard renders that as "not
        # measured" rather than as healthy coverage, and it is what tells an
        # empty scenarios list here apart from a band sweep that was off. No
        # corpus was fetched either, so there is no provenance to report: the
        # header says "not recorded" rather than inventing one.
        result = BacktestSweep(primary=empty, points=[empty], calibration=None,
                               label_coverage=None, scenarios=[],
                               calibrations_by_band={},
                               same_event_ladders=bool(ladders),
                               corpus_provenance=None,
                               config_same_event_ladders=config_ladders,
                               # For the dashboard header (config.ScheduledRun.label)
                               entry_checkpoint=SCHEDULED_RUN.label(),
                               depth_model=depth_model,
                               scheduled_close=scheduled_on,
                               stale_quote_max_age=(False if stale_limit is None
                                                    else stale_limit),
                               max_volume_share=(False if volume_share is None
                                                 else volume_share),
                               buy_min_days_to_close=(False if buy_min_days is None
                                                      else buy_min_days),
                               # No entries were found, so no other choice either
                               close_sweep=None,
                               # ... and no candidate to build a per-category k table from
                               category_k=None,
                               **_live_rule_fields(live))
    else:
        # Every entry pass and simulation. It deletes the candles and pair list
        # after the last entry pass, so holding `candidates` pins neither
        result = _sweep_from_candidates(
            candidates, initial_balance,
            interval_discount=interval_discount, sweep=sweep,
            spread_band=primary_band, band_sweep=band_sweep,
            tier_off_sweep=tier_off_sweep, cap_sweep=cap_sweep,
            sell_sweep=sell_sweep, live=live,
            depth_model=depth_model, rebalance_sweep=rebalance_sweep,
            move_sweep=move_sweep, maturity_sweep=maturity_sweep,
            close_sweep=close_sweep, category_k_sweep=category_k_sweep,
            # Kalshi's category listing, which files each candidate for the
            # per-category k tables as live runs file a pair
            series_categories=series_categories,
        )
    # On every path, "none recorded" included, so the report never omits it
    logging.info("%s", _live_rule_line(result))
    return result


# ─── Equity curve construction ────────────────────────────────────────────────

def _open_value_path(trade: BacktestTrade) -> np.ndarray | None:
    """
    What an open trade is worth at the end of each day it is held: the one day-end path.

    One value per UTC day from the entry day to the day before its pay-out
    day, each n x (the day-end value of each leg): the latest usable ask of
    the side it holds at that day's end, its payout once its market has paid
    out, or the price it paid (_paid_prices) before that side has had any
    usable ask (LegQuotes.day_values). _carry_steps and
    _value_steps are built from it, so the equity curve, the dashboard's
    per-type lines and its risk-free hurdle all read the same path.

    Args:
        trade (BacktestTrade): A completed trade.

    Returns:
        np.ndarray | None: One float per held day; None for a trade with no
            quotes (valued at cost) or one that pays out on its entry day.
    """
    if trade.marks is None:
        return None
    held_days = (trade.exit_date - trade.entry_date).days
    if held_days <= 0:
        return None
    quotes_a, quotes_b = trade.marks
    # Which side each leg holds (scanner.leg_sides) and what it paid
    side_a, side_b = leg_sides(trade.pair_type)
    price_a, price_b = _paid_prices(trade)
    last = trade.exit_date - timedelta(days=1)
    return trade.n * (quotes_a.day_values(trade.entry_date, last, side_a, price_a)
                      + quotes_b.day_values(trade.entry_date, last, side_b, price_b))


def _path_steps(trade: BacktestTrade, values: list[float], first: float,
                last: float) -> tuple[tuple[date, float], ...]:
    """
    Turn a day-end path into dated steps: `first` on entry, each day's change, `last` on exit.

    A day whose value did not change adds no step.

    Args:
        trade (BacktestTrade): The trade the path belongs to.
        values (list[float]): Its day-end values (_open_value_path), entry day first.
        first (float): The step on the entry day.
        last (float): The step on the exit day.

    Returns:
        tuple[tuple[date, float], ...]: (day, amount) pairs in date order.
    """
    steps = [(trade.entry_date, first)]
    for i in range(1, len(values)):
        change = values[i] - values[i - 1]
        if change:
            steps.append((trade.entry_date + timedelta(days=i), change))
    steps.append((trade.exit_date, last))
    return tuple(steps)


def _carry_steps(trade: BacktestTrade) -> tuple[tuple[date, float], ...]:
    """
    What the portfolio carries in an open trade, as dated steps: its position on the curve.

    The steps add up, day by day, to the trade's day-end value while it is
    open (_open_value_path) and to zero from its pay-out day on. With no
    quotes they are exactly ((entry_date, total_cost), (exit_date,
    -total_cost)): the trade carried at its cost.

    Args:
        trade (BacktestTrade): A completed trade.

    Returns:
        tuple[tuple[date, float], ...]: (day, amount) pairs in date order.
    """
    path = _open_value_path(trade)
    if path is None:
        return ((trade.entry_date, trade.total_cost), (trade.exit_date, -trade.total_cost))
    values = path.tolist()
    return _path_steps(trade, values, values[0], -values[-1])


def _value_steps(trade: BacktestTrade) -> tuple[tuple[date, float], ...]:
    """
    What an open trade adds to the portfolio value each day, as dated steps.

    Cash falls by total_cost + fees on the entry day while the position
    enters at its day-end value; each later day adds the change in that
    value; the pay-out day adds the receipt less the last value. The steps
    sum to the trade's profit. With no quotes they are exactly ((entry_date,
    -fees), (exit_date, actual_payoff - total_cost)).

    Args:
        trade (BacktestTrade): A completed trade.

    Returns:
        tuple[tuple[date, float], ...]: (day, amount) pairs in date order.
    """
    path = _open_value_path(trade)
    if path is None:
        return ((trade.entry_date, -trade.fees),
                (trade.exit_date, trade.actual_payoff - trade.total_cost))
    values = path.tolist()
    return _path_steps(trade, values, (values[0] - trade.total_cost) - trade.fees,
                       trade.actual_payoff - values[-1])


def _build_equity_curve(
    trades: list[BacktestTrade],
    start_date: date,
    initial_balance: float,
    *,
    end_date: date | None = None,
) -> pd.DataFrame:
    """
    Construct a daily equity curve DataFrame from the list of backtest trades.

    "portfolio_value" is a PORTFOLIO VALUE, not a cash balance: it is cash plus
    the value of every position still open at that day's end. An open trade
    is valued AT MARKET: each leg at the latest usable ask of the side it
    holds at the end of the day (on a candle ending at or before the next UTC
    midnight; LegQuotes), at its payout once its market has paid out, and at
    the price it paid before that side has had any usable ask — the same
    valuation Pass 2 sizes on, read at the
    day's end rather than at the checkpoint (_open_value_path, through
    _carry_steps). A trade with no quotes (trade.marks is None, every
    hand-built trade) is carried at its COST, which leaves it exactly two
    moves:
      * entry_date: -fees. Cash falls by total_cost + fees while the contracts
        bought with it enter the portfolio at total_cost, so the net step is the
        taker fee alone. Fees are deliberately NOT capitalised into the carrying
        value — they buy nothing that can be sold on, they are realized the
        moment the order fills, and capitalising them would make the trade look
        free on the day it was actually charged.
      * exit_date: +(actual_payoff - total_cost). The position is written off at
        cost and the gross settlement receipt credited, so the step is exactly
        the realized P&L before fees. Summed over both dates a trade moves the
        curve by actual_payoff - total_cost - fees, i.e. its own `profit`.
    A quoted trade moves the curve on every day its value changes as well,
    but its steps still sum to its own profit, so the curve's endpoints — the
    start plus every trade's profit — do not depend on the marks.

    The value at market is the ask, which overstates what a leg would sell
    for by the spread; a leg that stops trading keeps its last quote (there
    is no age limit) until it pays out, so it shows a flat line and then a
    jump. Swings inside a day are not seen.

    This matters because the curve is the sole input to every risk figure on the
    dashboard: the "Max Drawdown" KPI, the "Drawdown (%)" chart, _sharpe and
    _sortino (which read the derived "daily_return" column), the per-k sweep
    table's drawdown and Sharpe columns, and the benchmark row that sits in the
    same column as ^GSPC's own daily drawdown. Carrying an open position at
    zero (a cash-only curve) would read every trade's deployment as a loss.

    The curve opens one day before start_date at the untouched initial balance,
    so a trade entering on start_date itself shows its day-0 cost as a real
    pct_change and a real decline from the cummax peak, and the performance
    card and the per-k sweep table both divide by that same untouched opening.

    Args:
        trades (list[BacktestTrade]): Completed backtest trades with entry_date,
            exit_date, total_cost, fees and actual_payoff populated.
        start_date (date): The first TRADING date of the window; the curve opens
            one row earlier, on start_date - 1 day, at the untouched initial
            balance.
        initial_balance (float): Starting portfolio value in dollars.
        end_date (date | None): Keyword-only. The day the curve runs to in
            place of today (UTC). None (default) reads today at call time.
            CapSweep passes the last day of the eager point a lazy size-cap
            run belongs to, which is today (UTC) as it stood when that eager
            point was simulated, or start_date itself for a future window —
            either way the same axis the eager curve has.

    Returns:
        pd.DataFrame: DataFrame with one leading row for start_date - 1 day at
            the initial balance, followed by one row per calendar day from
            start_date to today (UTC), or to end_date when one is given — and,
            when start_date is itself after that day, exactly those two rows —
            with columns:
            - "date" (date): Calendar date.
            - "portfolio_value" (float): Cash plus open positions at market
              (at cost for a trade with no quotes), in dollars (see above).
            - "daily_return" (float): Fractional daily return (pct_change of portfolio_value).
            Never zero rows: a column-less DataFrame would violate this contract
            and crash the "daily_return" assignment below, as well as every
            .iloc[0]/.iloc[-1] read in dashboard.py.
    """
    # entry_date and exit_date come from UTC-derived timestamps, so use UTC today
    # here as well — otherwise `date.today()` in a non-UTC timezone can drop or add
    # a day around the boundary and misalign the equity curve. A caller may pin
    # the day instead (CapSweep's lazy runs pin their eager point's), so a
    # simulation that runs after UTC midnight ends where its sibling did.
    today = datetime.now(UTC).date() if end_date is None else end_date
    # Floored at 1: a start_date after today (reachable through run_backtest /
    # run_backtest_sweep, whose Monday-feasibility short-circuit builds an empty
    # curve for whatever window it was handed) makes the raw span zero or
    # negative. The leading row below already keeps the frame from being the
    # column-less pd.DataFrame([]), so the floor is what guarantees start_date
    # itself is on the axis — the documented future-window shape is exactly the
    # leading row plus start_date.
    span_days = max((today - start_date).days + 1, 1)
    # The curve opens one day BEFORE start_date at the untouched initial
    # balance. start_date can carry an entry (when it is a run weekday), and
    # that day's charges must land on a row after the first, or pct_change and
    # cummax never see them. No trade can enter before start_date, so the
    # leading row is always flat.
    dates = [start_date - timedelta(days=1)] + [
        start_date + timedelta(days=i) for i in range(span_days)
    ]

    # Two accumulators, because a portfolio is cash PLUS whatever is still
    # open. Tracking cash alone would carry every open position at zero,
    # which makes the curve dive on entry and recover at settlement whether
    # the trade won or lost — deployment reported as drawdown.
    cash_changes: dict[date, float] = defaultdict(float)
    position_changes: dict[date, float] = defaultdict(float)
    for t in trades:
        # Cash leaves the portfolio on entry day (contract cost + taker fees)
        # and the gross receipt comes back on the pay-out day
        cash_changes[t.entry_date] -= t.total_cost + t.fees
        cash_changes[t.exit_date]  += t.actual_payoff
        # ...while the contracts it bought are an ASSET held until then: they
        # enter the portfolio at their day-end value, move with it each day
        # and leave it on the pay-out day (at cost, entry and exit only, for
        # a trade with no quotes). Fees are never part of that value: they
        # are gone the moment the order fills.
        for when, amount in _carry_steps(t):
            position_changes[when] += amount

    rows = []
    cash = initial_balance
    open_positions = 0.0
    for d in dates:
        # Apply any net change for this day (may be zero if nothing entered/exited)
        cash           += cash_changes.get(d, 0.0)
        open_positions += position_changes.get(d, 0.0)
        rows.append({"date": d, "portfolio_value": cash + open_positions})

    df = pd.DataFrame(rows)
    # Compute fractional daily returns; the leading initial-balance row has no
    # prior day so it gets 0.0, and start_date's own row is the first one that
    # can show a day-0 charge as a real return.
    df["daily_return"] = df["portfolio_value"].pct_change().fillna(0.0)
    return df
