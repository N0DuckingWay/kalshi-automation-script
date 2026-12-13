"""
File: dashboard.py
Author: Zachary Hoffman
Last edited by: Zachary Hoffman

Purpose:
    Generates an interactive HTML performance dashboard from the results of a
    backtest run: one page, plus the folder of chunk files beside it that the
    page's filter bar loads other scenarios from. Assembles nine sections —
    portfolio performance (equity curve, Sharpe, drawdown, and the
    selection's empirical k-hat and k-hat − k), returns decomposition (by
    month, category,
    entry price), calibration analysis (the time-series entry mid spread —
    the later market's midpoint minus the earlier one's, a midpoint being
    halfway between a market's YES ask and its YES bid — against the rate
    settled A = NO, B = YES: Brier score, reliability diagram),
    interval-discount (k) calibration (the pooled empirical k-hat, and the
    equity curve and per-k table at the filter bar's k and size cap, at the
    primary spread band),
    empirical k-hat broken down by Kalshi category, tag and spread band (a bar
    chart and a table with a "Group by" <select> of their own), a
    scenario explorer (a fragility banner, a spread-band x k heatmap with a
    eleven-metric <select> — Sharpe, k-hat − k and the forecast's Brier score
    and log loss among them — and a
    per-population KPI table over every band x k x per-trade size cap
    scenario — and, when the run carries the band sweep's tier-floors-off
    family, over the same grid with the deadline-gap tier floors off — with
    band, Tier floors (only with that family), k and size-cap <select>s and a
    short inline script driving Plotly.update — a native updatemenus
    dropdown cannot express independent axes of selection), trade-level
    diagnostics
    (distribution, slippage, best/worst trades), risk metrics (Kelly sizing
    scatter, capital deployment), and benchmark comparison (S&P 500 via
    yfinance) — into a single HTML file with embedded Plotly charts. The file
    is written to PROJECT_ROOT and can be opened directly in any browser;
    DASHBOARD_FILES_DIRNAME beside it must be kept with it.
    A small Terms link under the title jumps to a Terms section after the
    last of them: the backtest page's share of the dictionary of scores in
    glossary.py (the Data page renders its own share of the same text).

    A sticky filter bar at the top of the page — Spread band, Tier floors, k,
    Size cap, Skip if closing within, Rebalance, Min. price movement,
    Rebalance until, Sell, Min. days to maturity, Exclude categories,
    Exclude tags — re-scopes every
    trade-derived section (performance, decomposition, calibration,
    diagnostics, risk, the benchmark's strategy row) to the run at another
    spread band, with the deadline-gap tier floors on (the run as simulated)
    or off (the band sweep's tier-floors-off run of that band), interval
    discount k and per-trade size cap, at another "Skip if closing within"
    choice, with or without rebalancing the pairs
    the run still holds, holding every position to its pay-out or selling it at
    a share of its potential profit (no nearer to maturity than a number of
    days), and/or to the trades left after excluding some Kalshi categories
    and some tags of others (the Exclude categories and Exclude tags menus are
    check-box dropdowns: a category ticked in the first is left out of the
    figures the bar re-scopes, and a "Category · Tag" ticked in the second
    leaves out that tag's trades in its category, every other tag counting
    in full; names that differ only in letter case are one name to the live
    filter, so the page ticks and unticks such tags, and leaves out or keeps
    such categories, together, _case_twins. What is left is what the live
    filter's rule, config.trade_filter_for, keeps when it excludes the
    categories ticked and each "Category · Tag" ticked, which is what the
    bar tells the live dashboard's Trading tab; what a view shows is those
    trades' contribution to the run, not a run of their own),
    and moves the k-hat breakdown and the performance section's k-hat cards
    to the same band, tier setting and selection (the breakdown's reference
    line to the same k), the interval-discount section to the same k and
    size cap (at the primary spread band, tier floors on), and the scenario
    explorer's band, Tier floors, k and size-cap selects to the same
    scenario (they stay usable on their own). Every figure of a scenario,
    of one category of it and of one category · tag of it is computed here
    in Python by the helpers the sections themselves render with, packed
    into gzip + base64 data blocks — one base block (_filter_payload) and
    one chunk per distinct scenario trade list (_ChunkVisitor) — and swapped
    in by an inline script (_FILTER_JS) that inflates a scenario's chunk
    only when a reader chooses it: the page holds the run's own scenario's
    chunk, and every other chunk is a file beside the page that the script
    loads when that scenario is chosen. A set of ticks that covers exactly
    one of those views draws that view. Any other set is a mix, and there are far
    too many mixes to ship a view of each, so the script works a mix out
    itself (its mixView) from the category · tag views it covers, following
    the Python helpers step by step, with Python's constants, markup and
    words; tests/test_dashboard.py::TestMixedSelection holds what it draws
    to what _view_payload computes for the same trades. A chunk whose
    category · tag views cannot be combined ("m" left out, below) refuses a
    mix: the ticks go back and the summary line says so.

    A chunk holds a view for the whole list, for each category and for each
    category · tag. The category · tag views partition the list's trades,
    and each also carries what several of them can be combined from: its
    curve as running dollars per trade type ("m", shipped in place of each
    of "eq", "total", "types" and "dd" — the same curve — that the script
    works out from it to exactly Python's values, _curve_series_from_m; and
    only when it can be relied on, _mix_curve) and its row of the category
    table ("row"); the chunk carries per-trade
    arrays (_mix_trade_arrays) and the base block the constants and markup
    Python renders with (_mix_base, "mix") and each tag group's raw k-hat
    counts.

    The bar's Rebalance choice is "no" (the page as rendered) or "yes": the
    same scenario re-simulated so that, at each weekly run, every held pair
    is brought back to its Kelly size (the share of the portfolio the Kelly
    rule gives it) — topped up when it has room below that size
    (backtester._simulate_at_discount's add_to_held) and sold down when it
    has grown past it at that day's sale prices, or past the size cap
    (trim_to_kelly) — but only once backtester.REBALANCE_MIN_DAYS_SINCE_TRADE
    calendar days have passed since its last trade (at weekly runs the
    shipped 7 days never hold anything back; the select's hover text says
    so, _rebalance_select_title). Every rebalancing run does both: the run
    itself simulates none of them, the sweep carries a lazy family
    (BacktestSweep.rebalance_sweep), and this module simulates every cell as
    the page is built, the "all" population only (_with_rebalance,
    _walk_rebalance_cells). The choice changes the trade sections and the
    header's trade count only; the k-hat figures are measured before sizing,
    so they do not change, and the Scenario Explorer and the Interval
    Discount section never follow it (their visitors have no `rebalance`
    method). While it is yes, Sell is set to "no selling" and shut (a sell
    level is not simulated together with rebalancing). A page whose sweep
    has no such family, or whose family does not fit the grid, keeps the
    select disabled with a short note.

    When that family carries minimum price movements
    (backtester.RebalanceSweep.min_moves: add to or trim a held pair only
    once its total price has moved that far, up or down, since the last
    trade on it), the walk then reads every Rebalance scenario at each of
    them (_walk_move_cells, through RebalanceSweep.move_grid, which
    simulates only the runs that differ). A run of its own is packed as a
    chunk; a run that repeats another stores that run's chunk id. The base
    block carries the minimums ("moves") and, per scenario, each minimum's
    chunk id ("grid_move" and its tier-floors-off twin), where a null cell
    means every minimum shows the rebalancing cell itself. The bar's "Min.
    price movement" select, right after Rebalance, picks one: "any" (no
    minimum: the rebalancing run itself) or one of the minimums ("5c",
    "10c", ...). It is on every page and open only while Rebalance is yes, on
    a page that carries the minimums; a page that shows Rebalance without
    them says why in a short note beside it. Like Rebalance it changes the
    trade sections and the header's trade count only, and Sell stays shut at
    any minimum.

    When the family also carries "Rebalance until" choices
    (backtester.RebalanceSweep.maturity_days: add to or trim a held position
    only while its later market closes at least that many days after the
    run), the walk then reads every Rebalance scenario at each
    choice and each minimum (_walk_maturity_cells, through
    RebalanceSweep.maturity_grid, which starts from the runs already read
    and simulates only the runs that differ). A run of its own is packed as
    a chunk; a run that repeats another stores that run's chunk id. The
    base block carries the choices ("maturity") and, per scenario, a chunk
    id per choice and minimum ("grid_maturity" and its tier-floors-off
    twin), where a null cell means every choice shows the movement view's
    cell. The bar's "Rebalance until" select, right after Min. price
    movement, picks one: "maturity" (no days limit: the movement view's run)
    or a choice ("1 day before", "7 days before"). It is on every page and
    open only while Rebalance is yes, on a page that carries the choices; a
    choice that changes nothing for a scenario shows the movement view's
    chunk, and a page that shows Rebalance without the choices says why in
    a short note beside it. Like Rebalance it changes the trade sections and
    the header's trade count only.

    The run's own "Skip if closing within" choice (the backtest buys a pair
    only when both its contracts close at least that many days after the
    weekly checkpoint; 7 days unless the run says otherwise) is the page as
    rendered. When the sweep also carries the other choices of that menu
    (BacktestSweep.close_sweep, a lazy backtester.CloseSweep: off, 3, 7 and
    14 days but the run's own), the walk's last phase reads every scenario
    the bar's first four selects reach — band, Tier floors, k and size cap —
    at each of those choices, one choice at a time (_with_close,
    _walk_close_cells: each cell simulated as it is read, the "all"
    population only). A run of its own is packed as a chunk, a list equal
    to one already packed shares that chunk, and the base block carries the
    choices ("close", "close_own") and each choice's chunk ids per scenario
    ("grid_close" and its tier-floors-off twin, with "close_state" and the
    words the script needs, "close_text"). The bar's "Skip if closing
    within" select, right after Size cap, picks one: the run's own choice
    (marked primary) or another, whose chunk at the scenario on screen is
    read from that choice's own grid, never from another choice's or the
    main grid (a choice that trades the very list another scenario does
    shares that scenario's chunk, as any two equal lists do). Those runs
    neither rebalance nor sell, so at any choice but the run's own the
    Rebalance, Min. price movement, "Rebalance until", Sell and Min. days to
    maturity selects are shut, keeping their values for the run's own
    choice, and a grey note says so; the Scenario Explorer, the k-hat
    section and cards and the Interval Discount section always show the run's
    own choice. The bar's Exclude menus list a category or tag only another
    choice traded (at 0 trades), as they do one only a Rebalance, Sell or
    tier-floors-off run traded. A choice whose results cannot be read or
    simulated costs that choice alone, with one WARNING naming it: its
    option is shut and says it is not available. A page whose run worked
    out no other choice (or none the page could read) offers the run's own
    alone, shut, with a grey note saying why.

    The bar's Sell choice is "no selling" (the page as rendered) or one of the
    sell family's levels (backtester.SellSweep; config.TAKE_PROFIT_LEVELS,
    every 1% from 80% to 100%), and the "Min. days to maturity" select
    beside it picks one of config.TAKE_PROFIT_MIN_DAYS (1 to 7, 14 or 21
    days; shut while Sell says "no selling"): the same scenario re-simulated
    so each position (a pair) is sold whole at
    the first weekly checkpoint where its realized profit (what selling it
    at the bids would return, after the sale's fees, less what it cost) has
    stayed at or above that share of its potential profit for
    config.TAKE_PROFIT_HOLD_DAYS days in a row, checked once a day, and at
    least that many days remain before its last market stops trading
    (backtester._simulate_at_discount's sell_at and sell_min_days). It
    covers every scenario the bar shows with Rebalance no: every band, Tier
    floors choice, k and size cap. Sell is set to "no selling" and shut
    while Rebalance is yes, so no sell run adds to or trims a held pair. The
    run simulates none of it, and
    neither does the page's walk: after the walk, _build_sell_grid reads
    every (level, minimum) of every cell the page shows through
    SellSweep.sold_grid, in worker processes (one task per spread band and
    Tier floors setting, at most generate_dashboard's sell_workers,
    spawned), which simulates only the runs that differ — a setting at which
    no position of the cell's run without selling would sell IS that run,
    and shows the page's own chunk; one that makes exactly the sales of a
    run already read is that run — and writes each new trade list as a
    chunk file in this build's folder beside the page
    (config.DASHBOARD_FILES_DIRNAME/<build id>/chunk-<id>.js: one call to
    window.__dashChunk with the packed block, the same kind of file every
    scenario chunk but the page's first is), which the script loads
    through a <script src> element when a reader chooses that setting (a
    page opened from disk may load a script beside it, where fetch() is
    refused). Which chunk each setting shows is not in the base block: each
    task's ids are one packed block of the page ("dash-sell-<i>"), which the
    script inflates only when a level is first chosen at that band and Tier
    floors setting, and the base block names which block holds which band
    under each setting (sell_blocks). The page
    and its folder are kept, copied and moved together; each build deletes
    the folders of earlier builds once it has replaced the page
    (_publish_page, under a lock, and never a folder another build is still
    writing). The two choices change the
    trade sections and the header's trade count; the k-hat figures do not
    depend on them, and the Scenario Explorer and the Interval Discount
    section never follow them. The Trading tab follows the level and
    minimum shown, for live runs to sell at ("no selling" turns it off). A
    page whose sweep has no Sell family, or whose family does not fit the
    grid or cannot be built, keeps the select disabled with a short note.

    Shown in the live dashboard (live_dashboard.py's Backtest tab, a frame
    of its tab page), the filter bar and the dashboard's Trading tab (the
    defaults server's trading page, kalshi_betting.defaults_server, where
    the live defaults are saved and live runs are started) always show the
    same settings, wherever this page can show them. The two pages talk
    through the browser's postMessage, by way of the tab page
    (config.LIVE_DASHBOARD_ORIGINS, the only senders this page listens to
    and the only receivers it tells). After each choice a reader makes on
    the bar has been drawn (or shown as a scenario the run never
    simulated), the page tells the tab page the bar's settings as the
    trading page's query (kalshi-bar): its spread band, Tier floors choice,
    k and size cap, its Rebalance choice and Min. price movement (only from
    a page that simulated rebalancing, always together, so a minimum is
    never sent with Rebalance no), its "Rebalance until" choice (only from
    a page that carries the choices: the choice's days, or 0, no days
    limit, at maturity and with Rebalance no), its Sell level and Min. days
    to maturity (only from a page that simulated selling), its "Skip if
    closing within" choice (off, or the choice's days, only from a page
    that shows the other choices and only once the reader picked it, or
    after a proposal the page could not draw; otherwise as the Trading tab
    has it, or left out while the bar knows no proposal that names it),
    each category
    ticked in the Exclude categories menu as a category live runs exclude
    (and so each kept category every one of whose tags is ticked, with its
    letter-case twins, each ticked or with every tag ticked too), and each
    other "Category · Tag" ticked as a tag live runs exclude in that
    category (letter-case twins included) — never the Scenario Explorer's
    own selects. Only the settings the reader chose since the Trading tab's
    proposal was last shown go as the bar shows them; every other goes as
    the Trading tab has it, so a choice changes there only what the reader
    changed, and never a setting the bar cannot show (a value off its
    grids, a setting of a view it lacks, a category or tag it does not
    list, a sell level beside rebalancing). At a "Skip if closing within"
    choice other than the run's own, the shut Rebalance and Sell selects
    are never sent as the reader set them: those fields go as the Trading
    tab has them, or are left out while the bar knows no proposal that
    names them (the defaults server then keeps the saved values). Once such
    a choice is told, the shut selects show the Trading tab's values where
    the bar knows them, and a field it left out stays out of what the bar
    tells until the reader picks it or a proposal names it. The tab page
    points the Trading
    tab at that proposal; the trading page compares it with the live
    defaults in force and acts only when one of its buttons is pressed
    (Confirm and save saves it, Confirm and trade saves it and runs the
    live bot with it, Dry run runs the bot with it without placing
    orders); this page writes nothing there. A
    choice the Trading tab cannot take is not sent, and a red note on the
    bar (flt-sync-note) says why, in Python's words: ticks that keep none
    of the scenario's trades, a name the defaults server would refuse,
    every tag of a category ticked while a letter-case twin of it still
    keeps a tag, more names or a longer query than the trading page's
    address may carry, or a band, k or size cap the run did not record (or
    a k or cap not above zero). The other way, the tab page tells this
    page the Trading tab's proposal (kalshi-apply), and the bar shows it:
    every setting the page can show is chosen and drawn as a reader's
    choice would be, but not sent back (one the tab page sent before the
    bar's latest choice reached it, which its number says, is set aside), and the note names each setting
    it cannot show (a value off its grids, a
    category or tag it does not
    list, rebalancing or selling on a page without that view,
    rebalancing together with a sell level, a "Skip if closing within"
    choice the page has no results for, or, at a "Skip if closing within"
    choice other than the run's own, rebalancing or a sell level, which its
    shut selects keep for the run's own choice). A proposal that arrives while
    a reader's choice is still loading is shown once that choice settles,
    and one the page cannot draw (a chunk file that cannot be loaded) leaves
    the bar on the scenario before it, which the note says. The page tells
    the tab page once, when its bar is first ready (kalshi-ready), so the
    tab page answers with the proposal and both open on the live defaults
    in force.
    Opened on its own, outside the dashboard, the page sends nothing and
    listens to nothing. Grey notes beside the menus say what the Trading
    tab will propose instead of the saved live defaults from the bar's
    first view (turning saved rebalancing, its days limit or selling off,
    or replacing the saved exclusions the menus list). Each build whose bar
    was built also writes, beside the page, the names its two Exclude menus
    list (config.BACKTEST_FILTER_NAMES_FILENAME), so the Trading tab's own
    Exclude menus list the same ones.

Dependencies:
    Imports PAGE_BACKTEST, terms_link_html and terms_section_html from
    glossary.py (the Terms link and section), BacktestSweep, BacktestTrade, CorpusProvenance (historical.py's,
    re-exported by backtester.py), IntervalCalibration, OutcomeLabelCoverage
    and SweepPoint from backtester.py, plus its _calibration_bucket() (the one
    definition of the k-hat arithmetic, which the k-hat breakdown runs over
    each category's, tag's or band's observations), _exact_label() — the
    injective float formatter its completion lines use, reused so no two
    scenario-explorer labels can collide — _build_equity_curve() (the one
    definition of an equity curve, which the page-wide filter runs over a
    category's or tag's trades alone for that slice's attributed curve),
    _value_steps() and _carry_steps() (a trade's day-by-day moves and what
    the curve carries in it while open, both built from the backtester's one
    day-end path, so the per-type return lines and the risk-free hurdle read
    the curve's own valuation), _paid_prices() (what each leg of a trade paid, which
    the trade rows and the Kelly scatter read), _cap_percent() (the injective size-cap
    formatter the completion lines use, so no two Size cap options can read
    alike), _band_label() (the bare "floor-ceiling" a tier-floors-off run is
    labelled with, since its floor alone gated it) and _tier_floors_bind()
    (the one test of whether a deadline-gap tier sits above a band's floor:
    for a band ABSENT from the tier-off family it decides whether that
    band's tier-on run may stand in for its tier-floors-off view, or the
    whole off view is withheld — the family's calibration keys, never this
    test, decide which bands were simulated again), _live_rule_view() with
    its _LIVE_RULE_* verdicts, _live_rule_ladder_note(), _live_filter_text(),
    _live_sizing_note(), _live_rebalance_note(), _live_sell_note(),
    _LIVE_RULE_LABEL and _LIVE_RULE_NONE (the live-rule
    line's pieces, shared with the run's log line, which names the saved
    live defaults) — and reads
    BacktestSweep.cap_sweep and tier_off_cap_sweep (each a
    backtester.CapSweep), sell_sweep (a backtester.SellSweep) and
    rebalance_sweep (a backtester.RebalanceSweep, whose move_grid hands back
    a backtester.SameMove for a minimum price movement that repeats another
    run, and whose maturity_grid a backtester.SameMaturity for a "Rebalance
    until" choice that does) and close_sweep (a backtester.CloseSweep, whose
    sweep() builds one choice's lazy CapSweep) by their attributes, with
    _close_choice_label() to word a "Skip if closing within" choice as the
    run's log lines do; imports backtester itself to
    read, and in a worker process install, its SCHEDULED_RUN and
    TAKE_PROFIT_HOLD_DAYS (_run_sell_task, which installs config's
    CONFIRMED_FEE_MULTIPLIERS beside them; TAKE_PROFIT_HOLD_DAYS also names
    the Sell select's rule, _sell_select_title), to read its
    REBALANCE_MIN_DAYS_SINCE_TRADE (named in the Rebalance select's hover
    text, _rebalance_select_title), and to word a minimum price movement and
    a "Rebalance until" choice as a run's label does (_move_label,
    _until_label) — and
    BACKTEST_OUTCOME_LABEL_WARN_FRACTION, PROJECT_ROOT, DASHBOARD_FILENAME (the
    page's file name, which live_dashboard serves as its Backtest tab),
    DASHBOARD_FILES_DIRNAME and DASHBOARD_BUILD_STALE_SECONDS (the folder of
    chunk files beside it, and when a build folder still marked as being
    written, or a parking folder whose process cannot be told, is
    abandoned),
    CONTRACT_PAYOUT_DOLLARS (named in the Sell select's title),
    LIVE_DASHBOARD_ORIGINS (the tab page's two addresses, the only ones the
    bar talks to), TRADING_QUERY_MAX_BYTES (the longest query the Trading
    tab carries), DEFAULTS_SERVER_MAX_FILTER_NAMES,
    DEFAULTS_SERVER_MAX_REQUEST_BYTES, DEFAULTS_SERVER_CONFIRM_FORM_EXTRA_BYTES
    and DASHBOARD_SAVE_HEADROOM_BYTES (the defaults server's other limits on
    one proposal), BACKTEST_FILTER_NAMES_FILENAME,
    BACKTEST_FILTER_NAMES_FORMAT and BACKTEST_FILTER_NAMES_MAX_BYTES (the
    names file written beside the page, and the most the defaults server
    reads of it),
    LIVE_DEFAULTS_SOURCE_PATTERN (the note shapes that server accepts, which
    the bar's source note is checked against),
    CALENDAR_DAYS_PER_YEAR, TRADING_DAYS_PER_YEAR,
    RISK_FREE_BILL_TERM and RISK_FREE_RATE_FIELD (named in the header),
    MIN_PRICE_DIFF_SHORT_GAP, MIN_PRICE_DIFF_LONG_GAP, SHORT_DEADLINE_GAP_DAYS
    and MAX_DEADLINE_GAP_DAYS (so the filter bar and the scenario explorer's
    tier-off banner name the tier floors and their deadline-gap bounds from
    config, never as literals), describe_time_series_rule(), fee_per_pair_approx(),
    time_series_mid_spread() and time_series_profit_prob() from config.py —
    the last two are the single definitions of the time-series forecast's
    input (the mid spread, which scanner.py and backtester.py work out too
    and strategy.py reads off the pair through scanner.pair_mid_spread) and
    of its Kelly probability (which strategy.py and backtester.py call too),
    so the Kelly scatter here shows the same fraction the live sizer
    computes. Imports historical.series_labels (as _series_labels),
    the one category/tag filing rule, shared with main.py's live filter,
    scanner.leg_sides, and RiskFreeRates, SOURCE_CACHE and day_numbers from
    treasury.py. Uses plotly, numpy, pandas, and yfinance (all external).
    Called by backtest.py after run_backtest_sweep() completes;
    live_portfolio.py imports its _sharpe and _sortino, so the Live trading
    tab's ratios are this page's own.

Notes:
    The HTML file loads Plotly.js from the CDN (cdn.plot.ly), pinned by its
    hash (config.LIVE_DASHBOARD_PLOTLY_SRI, as the dashboard's tab page and
    the Data page load it), so an internet connection is required to view
    the charts. If yfinance fails to fetch S&P 500
    data (e.g. network unavailable), the benchmark section degrades gracefully
    and shows only the strategy equity curve.

    _sharpe/_sortino annualize on whatever periodicity the caller names. The
    strategy equity curve is CALENDAR-daily (backtester._build_equity_curve),
    so every call on that curve takes their CALENDAR_DAYS_PER_YEAR default; the
    ^GSPC benchmark row is the one TRADING-day series on the page and is the
    single site that passes TRADING_DAYS_PER_YEAR explicitly. The two must never
    share a factor — at rf = 0 the mismatch is exactly sqrt(365/252) = 1.2035 of
    magnitude (at rf != 0 it is not a constant rescale).

    Every Sharpe and Sortino on the page subtracts the 8-week Treasury bill's
    yield in force on each row's date (generate_dashboard's risk_free), per
    period, as a POSITIONAL array: a date-indexed Series would align on the
    index and turn every ratio into NaN. A strategy curve is charged it only
    on its capital in open trades (_rf_hurdle), so every strategy site passes
    the curve's own trades and rates without trades raise; the ^GSPC row is
    fully invested (_rf_hurdle_invested). Every function and visitor between
    generate_dashboard and a ratio takes risk_free keyword-only and passes it
    on — a dropped pass-through would silently compute 0%
    (TestRiskFreeIsThreaded). None subtracts 0% and reads no date or trade.
    A flat curve's ratios read 0.0 (_varies). The header names the rate, or
    its absence, on every page (_risk_free_html).

    Every section but the scenario explorer is rendered at the run's primary
    scenario — its primary k (the CLI's --interval-discount, or
    config.TIME_SERIES_INTERVAL_PROB_DISCOUNT when it was not passed), its
    primary spread band (--spread-min/--spread-max, or
    config.BACKTEST_DEFAULT_SPREAD_BAND when neither was passed) and its own
    per-trade size cap — until the page-wide filter bar re-scopes it (the
    k-hat breakdown is k-independent: the k is only its reference line). The
    interval-discount section has no selector of its own: it draws ONE
    equity trace (div id "kd-equity") and a per-k table
    (tbody "kd-rows"), both at the primary spread band, and the filter bar's
    k and size cap move them (_KdVisitor's data, "kd" in the base block) —
    its category and tag never do, since the section's k-hat population and
    per-k runs are the whole primary band's. The scenario-explorer section
    (below) has band, k and size-cap selectors of its own — and a Tier
    floors selector when the run carries the tier-floors-off family — which
    the bar moves but which never move the bar.

    The page-wide filter bar (_filter_bar_html) is a third, separate set of
    controls, and the only one that reaches beyond its own section. Its
    spread band, k and size cap choices pick a SCENARIO — that band's own run
    at that k and per-trade cap, a standalone simulation, so every figure is
    genuine: the band sweep's "all" point at the run's own cap, or, for any
    other cap, the lazy size-cap sweep's (BacktestSweep.cap_sweep) point,
    simulated as the page is built. Its Tier floors choice switches every
    band between that run (on: the deadline-gap tier floors applied, as the
    run simulated it) and, when the run carries the band sweep's
    tier-floors-off family (BacktestSweep.tier_off_scenarios), the band's
    run with the tier floors NOT applied (off: the band's own floor alone —
    its tier-off "all" point, also a standalone simulation, named with the
    bare floor-ceiling since that floor alone gated it; _tier_off_where). A
    band whose floor sits at or above both tiers is never simulated again,
    because the tiers never bind there (backtester._tier_floors_bind): its
    off view IS its tier-on run (the same chunk), and the summary line says
    so. At the run's own size cap a binding band's off view is the family's
    eager point; at any other cap it is the tier-floors-off size-cap sweep's
    (BacktestSweep.tier_off_cap_sweep) point, simulated as the page is built,
    so every tier x band x k x cap scenario is a genuine simulation. Only a
    run without that sweep (a hand-built one) — or one the page could not
    use, which the header's run-settings line says — leaves a binding band's
    off view at another cap a scenario the run never simulated, and the
    summary line then says that too. A run without the family, or with
    one missing a binding band, has no off view at all — never a relabelled
    tier-on run: the select stays disabled, with a note beside it
    (_tier_off_binds). Its Exclude categories and Tag choices show a
    SLICE of that run, whose figures drawn from an equity curve (return,
    drawdown, Sharpe, Sortino, the median monthly return, the benchmark's
    strategy row) come from the attributed curve — the starting balance
    plus the slice's P&L as the run booked it, its open trades valued as the
    run's curve values them (backtester._build_equity_curve over the slice)
    — i.e. its contribution, not a standalone simulation, and the bar's
    summary line says so. The header's trade count follows the
    selection too. A tag is Kalshi's FIRST tag of the series (_series_labels),
    so every breakdown partitions. Its k and size cap also move the
    interval-discount section (at the primary spread band, always with the
    tier floors on); its band, Tier floors choice, Rebalance choice,
    Exclude categories and Tag choices never do. Its band, Tier floors
    choice, k and size cap move the scenario explorer's selects
    (window.dashScenarioSelect(band, k, cap, tier), which the explorer's own script defines and the bar's calls
    after every redraw, matched by option label and, for the tier, by "on" /
    "off") — each axis only when the bar's label on it changes, so a choice
    made in the explorer survives a bar change on another axis, and an axis
    the explorer refused (a size cap it holds no tier-floors-off block for,
    or a block it could not unpack) is applied again on the bar's next
    change to any axis; its Rebalance choice, Exclude categories and Tag
    choices never do. The bar's summary line says what it reaches on THIS page
    (_bar_reach: _BAR_REACH when both follow it, a band-and-k variant when
    the explorer shows the run's own size cap only,
    _BAR_REACH_NO_EXPLORER_TIERS' sentences when the explorer renders no
    Tier floors select of its own — every page whose run carries no complete
    tier-floors-off family — and other sentences when the interval-discount
    section cannot follow the bar or the page has no explorer grid — each
    saying that the Interval Discount section does not follow the Tier
    floors choice). The performance section's two k-hat cards (_khat_kpis)
    follow the bar's band, Tier floors choice, Exclude categories and Tag
    choices and k: they read the k-hat breakdown's own group for what the
    bar shows (or its tags' groups pooled), and the card
    rendered for the primary view comes from the primary calibration itself,
    so it is there even when the bar cannot be built. Every view is computed
    by the same helpers the sections render with (_performance_kpis,
    _performance_series, _decomposition_aggregates, _category_table,
    _reliability, _best_and_worst, _kelly_points, _capital_deployed,
    _strategy_row), so the script only draws what Python computed.

    The scenarios are one grid (_grid_source: bands x ks x caps, from the
    sweep's eager points, or from its size-cap sweep when it carries one),
    walked ONCE (_walk_grid) — one (band, k) cell at a time, primary cell and
    primary cap first, then the tier-floors-off cells of the bands the tiers
    bind at (_GridSource.off_cell, handed to the visitors that define an
    `off` method; a band the tiers never bind at reuses its tier-on chunks,
    so nothing is simulated twice), then the Rebalance cells
    (_GridSource.rebalance_cell and rebalance_off_cell, handed to the
    visitors that define a `rebalance` method: the chunk visitor), their
    minimum price movements (move_cell, to the visitors with a `move`
    method), their "Rebalance until" choices (maturity_cell, to the
    visitors with a `maturity` method) and, last, each other "Skip if
    closing within" choice in turn (_GridSource.close_sweeps, to the
    visitors with a `close` method: the chunk visitor) — by
    visitors that keep only what they
    build (the Sell select's cells are not walked: _build_sell_grid simulates
    them afterwards, in worker processes, over the grid the walk walked):
    the chunk
    visitor packs one chunk per distinct (k, trade list), sharing it between
    the scenarios that traded equal lists at one k (every cap at or above a
    cell's sharing floor, backtester._sharing_floor, does), the
    interval-discount visitor keeps the primary band's per-k table rows and
    equity curves at every k and cap (_KdVisitor — a visitor that fails
    costs only that section's k and cap selection, with a notice in the
    section), and the scenario explorer's visitor keeps every scenario's
    per-population figures and headline curve as JSON text — the
    tier-floors-off cells too, through its `off` method — and packs a block
    per size cap, plus a tier-floors-off block per size cap the grid has off
    cells at — every cap, with the tier-floors-off size-cap sweep
    (_ExplorerVisitor — one that fails costs only the
    explorer's cap axis: it is rebuilt from the sweep's own eager points,
    tier-floors-off family included, and a notice replaces it only if even
    that fails). Only one cell's
    points are ever alive, so a cap grid's points are never held in memory
    together; nor are the chunks: the page's first is held as a packed
    string until it is written into the page, and every other is parked on
    disk the moment it is packed (_ChunkParking: a private folder under
    DASHBOARD_FILES_DIRNAME, its file exactly the chunk file it becomes,
    memory keeping only a small _ParkedChunk), then renamed into the build's
    folder as the page is written — or read back into the page when that
    folder cannot be made. The page is streamed to disk piece by piece, never
    joined into one string or encoded whole. A size-cap cell (or the size-cap sweep
    itself) that cannot be read costs the cap axis (the eager points are
    walked instead, with one WARNING, and the header's run-settings line says
    the sweep could not be used); a tier-floors-off size-cap cell that
    cannot be read costs only the off view's other caps (its off cells are
    walked again from the family's eager points at the run's own cap, one
    WARNING, the header saying so, the tier-on cap axis kept); an Add to
    held pairs cell that cannot be simulated costs only that choice (one
    WARNING, the select shut with a note, every other chunk kept), and so
    does a "Skip if closing within" choice whose results cannot be read or
    simulated (one WARNING naming it, every other chunk kept), and a Sell
    band whose simulations fail (one WARNING naming the band,
    its cells shown as never simulated) or a Sell build that cannot run at
    all (one WARNING, the select shut); a chunk that
    cannot be built,
    or a base block that cannot be, costs the bar, never the page: the page
    is written without it, with a notice in its place and a WARNING in the
    log. The page as rendered IS the primary scenario's unfiltered view with
    the tier floors on, the run's own "Skip if closing within" choice,
    Rebalance no and no selling: the
    script inflates the base block and the primary scenario's chunk as the
    page loads, sets the bar back to that view (a browser can restore a stale
    choice on reload) and keeps its selects disabled until both are ready,
    and redraws only when a <select> changes — each chart from its layout as
    Python drew it, so a zoom never carries over into another selection. A
    scenario's chunk is inflated when it is first chosen — the primary
    scenario's is read from the page, every other (an id at or past the base
    block's inline_chunks) loaded from its file in the build's folder beside
    the page — and the last ones used are kept; a choice made while a chunk
    is still loading supersedes it.

    The k-hat breakdown (_section_khat) is the one chart that follows the
    filter bar without describing trades. It regroups each band's carried
    k-hat population — IntervalCalibration.observations: every time-series
    candidate ENTRY at the band, measured before the Kelly gate and
    independent of k, so it covers entries the run never traded — through
    backtester._calibration_bucket, the one definition of k-hat, filed on
    market A's event ticker by _series_labels, the rule trades are filed by,
    so a category's k-hat and its trades describe the same events. Its own
    "Group by" <select> picks the axis (category, tag or spread band); the
    filter bar picks the band, its tier floors setting (a tier-off band
    regroups its tier-off run's calibration) and the categories excluded
    and tags ticked; grouping by category or tag shows every value of it
    (only the one category's tags, when every other is excluded), with what
    the bar shows highlighted. Each bar
    states its entries and the distinct events behind them. Every figure and
    word it shows comes from Python (_khat_stat's pre-formatted cells, bar
    labels and hover figures, the _KHAT_TEXT templates), so neither the script
    nor Plotly's hover can round or word one differently. A band whose calibration does not carry its population
    (len(observations) != pooled.n — a hand-built one) offers its pooled row
    alone (_khat_band), since there is nothing to break down.

    The scenario-explorer section's band x k x size-cap grid is too large,
    and its axes of selection too independent, for a native-dropdown idiom:
    a Plotly `updatemenus` button can only toggle trace VISIBILITY or REPLACE
    a trace's data wholesale from a fixed list baked in at render time, not
    combine independently-chosen indices into one lookup — nor follow a size
    cap its matrices were never baked for. It therefore carries its own
    small inline vanilla-JS script (_SCENARIO_EXPLORER_JS) that unpacks
    gzip-packed data blocks — a base block ("scn-data") and, only when that
    cap is chosen, one block per size cap ("scn-cap-<i>"), and, only when
    the tier floors are chosen off there, that cap's tier-floors-off block
    ("scn-off-cap-<i>", present at every cap the grid has tier-off cells at
    — every cap of a run with the tier-floors-off size-cap sweep, the run's
    own alone without it; a cap without one is refused with the tiers off on
    the section's status line) — and drives Plotly.update (the
    heatmap: metric, matrix, colour scale, title, and its band labels when
    the Tier floors setting changes; the equity curve, autoranged and
    titled for the setting on every redraw), the display of the two k-hat
    tables Python drew (tier floors on, and off) and plain HTML table
    re-renders — no new dependency, and no hand-rolled charting: Plotly
    still owns every pixel that gets drawn. With the tier floors off, a band
    they bind at reads its own tier-off cells and calibration and every
    other band its tier-on ones (the tiers never bind there, so that run IS
    its off view), so no cell ships twice.

    Directly under the Period line the header says what settled-market corpus
    the run read (BacktestSweep.corpus_provenance): when it was assembled or
    extended — the Period runs to today, the corpus only to that moment —
    whether it was served from an earlier run's cache, and the archive
    cutoff as of that assembly
    (information only: a market settled after the cutoff is priced from
    Kalshi's live candlestick endpoint). It renders on every run, "not
    recorded" included, never as a silence.

    The page header also names the run's primary spread band, its same-event
    ladder setting and its per-trade size cap (and whether the
    size-cap sweep ran) under the Period line, or "not recorded" when the
    run passed no sweep: the ladder setting decides which pairs exist, the
    band which of them are ever entered and the cap how big each trade is,
    so, like the notice for a corpus missing outcome labels, they qualify
    every section rather than only the explorer. The ladder reading is
    itself read against the configured switch the run recorded
    (BacktestSweep.config_same_event_ladders), naming a departure from this
    checkout's config rather than rendering a bare on/off. The line under it
    names the entry checkpoint (BacktestSweep.entry_checkpoint), the weekly
    moment (config.SCHEDULED_RUN) at which every simulated trade was opened,
    and, when the run applied "Skip if closing within"
    (BacktestSweep.buy_min_days_to_close), that it bought only contracts
    closing at least that many days after it. The
    fills line after it says how many of the primary scenario's trades walked
    a modeled order book and how many filled at the top of the book, and, with
    no depth model, that every trade did (_fills_html). Trade rows read what
    each trade paid (backtester._paid_prices); the Kelly scatter prices each
    trade's legs at what it paid and its forecast at its entry quotes' mid
    spread (_entry_mid_spread); the entry-price buckets stay on the entry
    quotes, and the spread calibration scores their mid spread
    (_entry_mid_spread again), never the prices paid.

    The scenario explorer's heatmap, fragility banner and equity curve read
    the "time_series" population — every time-series entry simulated alone —
    never the "all" one, which keeps its own labelled KPI row. The backtest
    simulates time-series pairs only, so the two hold the same entries.
"""
import base64
import contextlib
import dataclasses
import fcntl
import gzip
import hashlib
import html
import json
import logging
import math
import multiprocessing
import os
import re
import secrets
import shutil
import time
from array import array
from collections import defaultdict
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import yfinance as yf
from plotly.subplots import make_subplots

from . import backtester as _backtester
from . import config as _config
from .backtester import (
    _LIVE_RULE_LABEL,
    _LIVE_RULE_NONE,
    _LIVE_RULE_NOT_SIMULATED,
    _LIVE_RULE_PRIMARY,
    BacktestSweep,
    BacktestTrade,
    CorpusProvenance,
    IntervalCalibration,
    OutcomeLabelCoverage,
    SameMaturity,
    SameMove,
    SameSale,
    SweepPoint,
    _band_label,
    _build_equity_curve,
    _calibration_bucket,
    _cap_percent,
    _carry_steps,
    _close_choice_label,
    _exact_label,
    _forecast_score_sums,
    _forecast_scores,
    _live_filter_text,
    _live_rebalance_note,
    _live_rule_ladder_note,
    _live_rule_view,
    _live_sell_note,
    _live_sizing_note,
    _mean_forecast_scores,
    _paid_prices,
    _tier_floors_bind,
    _value_steps,
)
from .config import (
    BACKTEST_FILTER_NAMES_FILENAME,
    BACKTEST_FILTER_NAMES_FORMAT,
    BACKTEST_FILTER_NAMES_MAX_BYTES,
    BACKTEST_OUTCOME_LABEL_WARN_FRACTION,
    BUY_MIN_DAYS_TO_CLOSE_CHOICES,
    CALENDAR_DAYS_PER_YEAR,
    CONTRACT_PAYOUT_DOLLARS,
    DASHBOARD_BUILD_STALE_SECONDS,
    DASHBOARD_FILENAME,
    DASHBOARD_FILES_DIRNAME,
    DASHBOARD_SAVE_HEADROOM_BYTES,
    DEFAULTS_SERVER_CONFIRM_FORM_EXTRA_BYTES,
    DEFAULTS_SERVER_MAX_FILTER_NAMES,
    DEFAULTS_SERVER_MAX_REQUEST_BYTES,
    FLAT_RETURN_TOLERANCE,
    KHAT_CONFIDENCE_LEVEL,
    LIVE_DASHBOARD_ORIGINS,
    LIVE_DASHBOARD_PLOTLY_SRI,
    LIVE_DASHBOARD_PLOTLY_URL,
    LIVE_DEFAULTS_SOURCE_PATTERN,
    MAX_DEADLINE_GAP_DAYS,
    MIN_PRICE_DIFF_LONG_GAP,
    MIN_PRICE_DIFF_SHORT_GAP,
    PRICE_EPSILON,
    PROJECT_ROOT,
    RISK_FREE_BILL_TERM,
    RISK_FREE_RATE_FIELD,
    SHORT_DEADLINE_GAP_DAYS,
    TAG_SCOPE_SEPARATOR,
    TRADING_DAYS_PER_YEAR,
    TRADING_QUERY_MAX_BYTES,
    describe_time_series_rule,
    fee_per_pair_approx,
    filter_name_refusal,
    live_setting_text,
    split_tag,
    time_series_mid_spread,
    time_series_profit_prob,
    trade_filter_for,
)
from .glossary import PAGE_BACKTEST, terms_link_html, terms_section_html
from .historical import series_labels as _series_labels
from .scanner import leg_sides
from .treasury import SOURCE_CACHE, RiskFreeRates, day_numbers

# ─── Metric computation ───────────────────────────────────────────────────────

def _varies(returns: pd.Series) -> bool:
    """
    Whether a curve's daily returns actually move (missing values ignored).

    Sharpe and Sortino divide the average return by how much the returns
    swing. If a curve never moves (a run with no trades), there is no swing
    to divide by, so neither ratio means anything; both functions check this
    first and report 0.0 instead.

    Skipping the ratio outright, rather than letting the division run, matters
    because of how computers store decimals. Subtract a nonzero risk-free
    rate from a flat curve and every day becomes the same small negative
    number, whose swing should be exactly zero but can come out as a tiny
    rounding error (around 0.00000000000000000001). Dividing by that would
    report a nonsensical Sharpe of minus several quadrillion.

    "Moves" means the largest and smallest returns differ by more than
    config.FLAT_RETURN_TOLERANCE, so float noise alone never counts.

    Args:
        returns (pd.Series): Per-period returns.

    Returns:
        bool: False for a flat, empty or all-missing series.
    """
    # A NaN range (empty or all-missing) compares False
    return bool(returns.max() - returns.min() > FLAT_RETURN_TOLERANCE)


def _sum_on_days(keys: np.ndarray, values: np.ndarray, days: np.ndarray) -> np.ndarray:
    """
    Sum values by day number, then read each row's day's sum (0.0 on a day with none).

    np.add.at accumulates in input order, so each day's values are added in
    the order given (TestCapitalDeployedParity relies on it).

    Args:
        keys (np.ndarray): One int64 day number per value.
        values (np.ndarray): The float values to sum.
        days (np.ndarray): The rows' day numbers, positional.

    Returns:
        np.ndarray: One float per row: the sum of the values keyed exactly on
            that row's day, or 0.0.
    """
    if not len(keys) or not len(days):
        return np.zeros(len(days))
    unique, inverse = np.unique(keys, return_inverse=True)
    sums = np.zeros(len(unique))
    np.add.at(sums, inverse, values)
    pos = np.minimum(np.searchsorted(unique, days), len(unique) - 1)
    return np.where(unique[pos] == days, sums[pos], 0.0)


# The day number no row can carry (date.toordinal() is at least 1): the key
# of a trade date that is not a datetime.date, so it matches no row
_NO_DAY = -1


def _trade_day(value) -> int:
    """
    A trade's entry or exit date as a day number, or _NO_DAY when it is not a date.

    A datetime (pd.Timestamp included) is a date and reads as its calendar
    day, as treasury.day_numbers reads a row; anything else (None on a
    hand-built trade) gets _NO_DAY, never raising.

    Args:
        value: A BacktestTrade's entry_date or exit_date (a datetime.date).

    Returns:
        int: date.toordinal() of it, or _NO_DAY.
    """
    return value.toordinal() if isinstance(value, date) else _NO_DAY


def _deployed_on_days(trades: list[BacktestTrade], days: np.ndarray, *,
                      include_fees: bool) -> np.ndarray:
    """
    The capital tied up in open trades on each row, for rows given as day numbers.

    The one definition of capital in open trades AT COST: with fees for the
    Risk section's chart (_capital_deployed), which shows everything a trade
    cost; without them for the risk-free hurdle, through _carried_on_days,
    which reads it for every trade with no quotes (and for the whole list
    when nothing is quoted). The hurdle asks what the money sitting in open
    trades could have earned in T-bills instead. A fee is not sitting
    anywhere: it left the account on the entry day and is already a loss in
    the curve, and the portfolio value (the hurdle's denominator) no longer
    holds it. Charging the yield on it too would count it twice, and could
    push the charged share above 100% of the account. A row counts every
    trade with entry <= its date < exit.
    Dates are matched EXACTLY against the rows' days: an entry or exit on no
    row never adds or subtracts, and a non-date matches no row (_trade_day).
    Each row is floored at 0 but the running sum is not, so a trade entered
    before the curve's first row (its exit still subtracted) masks later
    trades — unreachable in production, where a curve opens on
    start_date - 1, before any entry, and is only ever cut at its end.

    With include_fees it matches a per-row dict loop bit for bit on
    datetime.date trade dates (TestCapitalDeployedParity): per-day sums in
    trade order, a sequential cumsum, and a floor keeping only values > 0.0
    (a NaN reads 0.0).

    Args:
        trades (list[BacktestTrade]): Completed trades (entry_date and
            exit_date are datetime.date; a None one matches no row); may be
            empty.
        days (np.ndarray): The rows' day numbers (treasury.day_numbers of the
            curve's "date" column), positional.
        include_fees (bool): Keyword-only and required, so each caller says
            which: True for the chart's fee-inclusive stake (TS-12), False
            for the cost alone (what the curve carries in a trade with no
            quotes, _carried_on_days).

    Returns:
        np.ndarray: One float per row.
    """
    if not trades:
        return np.zeros(len(days))
    count = len(trades)
    entries = np.fromiter((_trade_day(t.entry_date) for t in trades), np.int64, count)
    exits = np.fromiter((_trade_day(t.exit_date) for t in trades), np.int64, count)
    # The chart's fee-inclusive stake (TS-12), or the cost alone (the hurdle's,
    # for a trade with no quotes)
    costs = (np.fromiter((t.total_cost + t.fees for t in trades), float, count)
             if include_fees else np.fromiter((t.total_cost for t in trades), float, count))
    running = np.cumsum(_sum_on_days(entries, costs, days) - _sum_on_days(exits, costs, days))
    return np.where(running > 0.0, running, 0.0)


def _carried_on_days(trades: list[BacktestTrade], days: np.ndarray) -> np.ndarray:
    """
    What the equity curve carries in open trades on each row, for rows given as day numbers.

    The value the portfolio holds in its open positions at each day's end,
    as backtester._build_equity_curve books it: a trade with quotes at its
    value at market (backtester._carry_steps, built from the backtester's
    one day-end path), a trade without at its cost WITHOUT fees
    (_deployed_on_days). When no trade is quoted it is exactly
    _deployed_on_days(trades, days, include_fees=False), bit for bit. Each
    part is summed day by day in trade order, run as a sequential cumsum and
    floored at 0, as _deployed_on_days is; a step dated on no row adds
    nothing.

    Args:
        trades (list[BacktestTrade]): Completed trades; may be empty.
        days (np.ndarray): The rows' day numbers (treasury.day_numbers of the
            curve's "date" column), positional.

    Returns:
        np.ndarray: One float per row.
    """
    if not any(t.marks is not None for t in trades):
        return _deployed_on_days(trades, days, include_fees=False)
    plain = [t for t in trades if t.marks is None]
    # Each quoted trade's carried value as dated steps (backtester's one path)
    steps = [step for t in trades if t.marks is not None for step in _carry_steps(t)]
    keys = np.fromiter((_trade_day(when) for when, _ in steps), np.int64, len(steps))
    values = np.fromiter((amount for _, amount in steps), float, len(steps))
    running = np.cumsum(_sum_on_days(keys, values, days))
    return (_deployed_on_days(plain, days, include_fees=False)
            + np.where(running > 0.0, running, 0.0))


def _rf_hurdle(risk_free: RiskFreeRates | None, equity_df: pd.DataFrame,
               trades: list[BacktestTrade] | None) -> float | np.ndarray:
    """
    The annual risk-free rate a strategy curve's Sharpe and Sortino subtract, row by row.

    Idle cash is taken to earn the bill's yield (the backtester books it at
    0%), so only the capital in open trades is charged: row t's hurdle is
    annual_t x open[t-1] / portfolio_value[t-1] (0 on row 0), annual_t being
    the yield in force on row t's date and open what the curve carries in
    every trade with entry <= date < exit (_carried_on_days: its value at
    market for a trade with quotes, its cost WITHOUT fees for one without).
    Fees were paid out on the entry day and are already a loss in the curve,
    so they hold no money that could have earned the yield. The portfolio
    value is the cash plus that same carried value, so a trade is charged
    for exactly exit - entry days (a same-day trade nothing), and the share
    is at most 1 wherever cash >= 0, i.e. on every simulated curve; a
    category or tag slice whose cash goes negative is charged above 1, as
    borrowing. A row whose previous value is not positive is charged
    nothing.

    The result is POSITIONAL (element i belongs to row i): _sharpe/_sortino
    subtract it by position, since a date-indexed Series would align on the
    index and turn every ratio into NaN. Each caller computes it once per
    curve and hands it to both ratios.

    Args:
        risk_free (RiskFreeRates | None): The page's rates. None subtracts
            nothing and reads neither equity_df nor trades.
        equity_df (pd.DataFrame): The curve's "date" and "portfolio_value"
            columns, one row per return row.
        trades (list[BacktestTrade] | None): The trades the curve was booked
            from (a slice's own, for a category or tag view); [] is charged
            nothing.

    Returns:
        float | np.ndarray: 0.0 without rates; else one annual rate per row.

    Raises:
        TypeError: If rates are given without trades — never silently a
            full-balance or a zero hurdle in their place.
    """
    if risk_free is None:
        return 0.0
    if trades is None:
        raise TypeError("_rf_hurdle: rates were given without the curve's trades, whose "
                        "open capital the yield is charged on")
    if not trades:
        # Nothing ever deployed: charged nothing, with no date to convert
        return np.zeros(len(equity_df))
    # Converted once, for both lookups
    days = day_numbers(equity_df["date"])
    # What the portfolio value carries in open trades: at market, or at cost
    # without fees for a trade with no quotes (fees are already spent)
    open_value = _carried_on_days(trades, days)
    value = equity_df["portfolio_value"].to_numpy(dtype=float)
    share = np.zeros(len(days))
    # The share in open trades at the previous close; 0 where it is not positive
    np.divide(open_value[:-1], value[:-1], out=share[1:], where=value[:-1] > 0.0)
    # The latest auction on or before each day; zeros when unavailable
    return risk_free.annual_on_days(days) * share


def _rf_hurdle_invested(risk_free: RiskFreeRates | None, dates) -> float | np.ndarray:
    """
    The annual risk-free rate a FULLY INVESTED series subtracts: the whole yield, every day.

    For the ^GSPC benchmark row; a strategy curve uses _rf_hurdle.
    Positional, like _rf_hurdle.

    Args:
        risk_free (RiskFreeRates | None): The page's rates. None subtracts
            nothing.
        dates: The series' dates, one per return row (the ^GSPC series'
            trading-day index).

    Returns:
        float | np.ndarray: 0.0 without rates; else the yield in force on each
            date (zeros when unavailable).
    """
    # The latest auction on or before each date
    return 0.0 if risk_free is None else risk_free.annual_on(dates)


def _sharpe(daily_returns: pd.Series, rf: float | np.ndarray = 0.0, *,
            periods_per_year: int = CALENDAR_DAYS_PER_YEAR) -> float:
    """
    Compute the annualized Sharpe ratio from a series of per-period returns.

    Annualizes by multiplying the RATIO of the mean per-period excess return to
    its standard deviation by sqrt(periods_per_year) — not the mean alone, as
    an earlier version of this docstring claimed.

    `periods_per_year` governs BOTH halves of the annualization: it converts the
    annual `rf` hurdle into a per-period hurdle AND supplies the sqrt scaling
    factor. It must therefore match the actual periodicity of the series passed.
    Use CALENDAR_DAYS_PER_YEAR (365) for a backtester._build_equity_curve()
    output, which has one row per calendar day, and TRADING_DAYS_PER_YEAR (252)
    for a trading-day series such as the ^GSPC benchmark's pct_change. Mixing
    the two scales the calendar-day series' MAGNITUDE down by exactly
    sqrt(365/252) = 1.2035 at rf = 0, leaving the sign alone (at rf != 0 it is
    not a constant rescale, since the per-period hurdle moves too).

    The default is the CALENDAR base because every call to this helper and
    _sortino in this module but one consumes _build_equity_curve output; the
    single trading-day consumer (_section_benchmark's ^GSPC row) passes
    TRADING_DAYS_PER_YEAR explicitly. The parameter is keyword-only so it can
    never be passed positionally into `rf`'s slot. Every call on the page
    passes `rf` (_rf_hurdle, or _rf_hurdle_invested on the ^GSPC row).
    live_portfolio.period_stats (the live dashboard's Live trading tab) calls
    it too, over whole days, passing CALENDAR_DAYS_PER_YEAR explicitly and,
    as `rf`, the yield on the share of the account held in positions.

    Args:
        daily_returns (pd.Series): Series of per-period fractional returns
            (e.g. 0.01 for 1%).
        rf (float | np.ndarray): Annual hurdle rate as a decimal (0.05 for
            5%): a scalar, or one per period, POSITIONALLY aligned with
            daily_returns. Defaults to 0.0.
        periods_per_year (int): Periods per year in `daily_returns`. Must be
            positive; not validated, since every value that reaches it is a
            config constant — every in-module call site but one takes the
            CALENDAR_DAYS_PER_YEAR default, the other (_section_benchmark's
            ^GSPC row) passes TRADING_DAYS_PER_YEAR explicitly, and
            live_portfolio.period_stats passes CALENDAR_DAYS_PER_YEAR.
            Defaults to CALENDAR_DAYS_PER_YEAR (365).

    Returns:
        float: Annualized Sharpe ratio; 0.0 when daily_returns never varies
            (_varies) or the excess return's standard deviation is zero.

    Raises:
        ValueError: If rf is an array whose length is neither
            len(daily_returns) nor 1 (only on a series that varies: a flat one
            returns 0.0 before rf is read).
    """
    if not _varies(daily_returns):
        return 0.0
    # Positional: rf is one scalar or one value per row, never index-aligned
    excess = daily_returns - np.asarray(rf, dtype=float) / periods_per_year
    std = excess.std()
    return float(excess.mean() / std * np.sqrt(periods_per_year)) if std > 0 else 0.0


def _sortino(daily_returns: pd.Series, rf: float | np.ndarray = 0.0, *,
             periods_per_year: int = CALENDAR_DAYS_PER_YEAR) -> float:
    """
    Compute the annualized Sortino ratio from a series of per-period returns.

    Like the Sharpe ratio but uses only downside (negative) deviations in the
    denominator, avoiding penalization for upside volatility. Annualizes by
    multiplying that RATIO by sqrt(periods_per_year).

    `periods_per_year` governs BOTH the conversion of the annual `rf` hurdle to
    a per-period hurdle AND the sqrt annualization factor, so it must match the
    actual periodicity of the series passed: CALENDAR_DAYS_PER_YEAR (365) for a
    backtester._build_equity_curve() output, TRADING_DAYS_PER_YEAR (252) for a
    trading-day series such as the ^GSPC benchmark. It defaults to the calendar
    base for the same reason _sharpe does — every in-module caller of this
    helper consumes the calendar-day equity curve — and is keyword-only so it
    can never land in `rf`'s positional slot. live_portfolio.period_stats (the
    Live trading tab) calls it too, over whole days, as it calls _sharpe.

    Args:
        daily_returns (pd.Series): Series of per-period fractional returns.
        rf (float | np.ndarray): Annual hurdle rate as a decimal: a scalar,
            or one per period, POSITIONALLY aligned with daily_returns.
            Defaults to 0.0.
        periods_per_year (int): Periods per year in `daily_returns`. Must be
            positive; not validated, since both of its in-module call sites
            take the default and live_portfolio.period_stats passes
            CALENDAR_DAYS_PER_YEAR. Defaults to CALENDAR_DAYS_PER_YEAR (365).

    Returns:
        float: Annualized Sortino ratio; 0.0 when daily_returns never varies
            (_varies) or there are no negative excess returns.

    Raises:
        ValueError: If rf is an array whose length is neither
            len(daily_returns) nor 1 (only on a series that varies: a flat one
            returns 0.0 before rf is read).
    """
    if not _varies(daily_returns):
        return 0.0
    # Positional: rf is one scalar or one value per row, never index-aligned
    excess = daily_returns - np.asarray(rf, dtype=float) / periods_per_year
    # Standard downside deviation: RMS of the negative excess returns over ALL
    # periods (positives clipped to 0). Using the sample std of only the
    # negative values returns NaN with a single loss and is not Sortino.
    downside = np.minimum(excess, 0.0)
    dd = float(np.sqrt(np.mean(np.square(downside))))
    return float(excess.mean() / dd * np.sqrt(periods_per_year)) if dd > 0 else 0.0


def _max_drawdown(equity: pd.Series) -> tuple[float, date | None]:
    """
    Compute the maximum peak-to-trough drawdown for an equity curve.

    Args:
        equity (pd.Series): Time-indexed series of portfolio values.

    Returns:
        tuple[float, date | None]: A pair of (max_drawdown, trough_date) where
            max_drawdown is the largest fractional decline from any prior peak
            (expressed as a negative number, e.g. -0.15 for a 15% drawdown),
            and trough_date is the index label at the trough. Returns (0.0, None)
            if equity is empty or entirely NaN, if the drawdown series itself
            is entirely NaN (e.g. an all-zero equity curve, where every point
            divides 0 by a running peak of 0), or if the curve never falls
            below a prior peak (a flat curve — the page-wide filter's view of
            a selection with no trade) — there is no trough to report.
    """
    # idxmin() raises ValueError on an empty or all-NaN Series rather than
    # returning None, so that case must be handled before calling it.
    if equity.empty or equity.isna().all():
        return 0.0, None
    rolling_max = equity.cummax()
    dd = (equity - rolling_max) / rolling_max
    # An all-zero (or zero-peaked) curve makes every element 0/0 → NaN, so the
    # emptiness check above is not sufficient: re-check AFTER the division so
    # this function is total for any numeric input.
    if dd.isna().all():
        return 0.0, None
    max_dd = float(dd.min())
    # idxmin() of an all-zero series is its FIRST date, which is no trough
    when = None if max_dd == 0 else dd.idxmin()
    return max_dd, when


# Trade-type lines of the performance chart, in display order: (label, colour).
# The two kinds of time-series pair: two rungs of one event's deadline ladder,
# and two events asking one question at two deadlines.
_TRADE_TYPE_LINES = (
    ("Time-series: ladder", "#FB8C00"),
    ("Time-series: cross-event", "#43A047"),
)

# How every trade-type line is drawn beside the solid total-return line; the
# page's filter script draws a type line from this too, so the two can never
# disagree.
_TYPE_LINE_WIDTH = 1.5
_TYPE_LINE_DASH = "dot"


def _trade_type_label(trade: BacktestTrade) -> str:
    """
    Name the trade-type line a trade belongs to.

    Every trade the page is handed is a time-series pair (the backtest
    simulates no other kind, and the saved results the page is rebuilt from
    hold no other), so the line is chosen by whether its two markets are
    rungs of one event's deadline ladder. A trade of any other pair type has
    no line: it raises rather than being drawn on one.

    Args:
        trade (BacktestTrade): A completed trade.

    Returns:
        str: "Time-series: ladder" when BacktestTrade.same_event_ladder is
            set, otherwise "Time-series: cross-event".

    Raises:
        ValueError: For a trade whose pair type is not "time_series".
    """
    if trade.pair_type != "time_series":
        # Reached only by a bug: a fresh run and the saved results both hold
        # time-series trades only
        raise ValueError(f"not a time-series pair type: {trade.pair_type!r}")
    return "Time-series: ladder" if trade.same_event_ladder else "Time-series: cross-event"


def _return_by_trade_type(
    trades: list[BacktestTrade], equity_df: pd.DataFrame, initial_balance: float,
    *, dollars_out: dict[str, np.ndarray] | None = None,
) -> list[tuple[str, str, list[float]]]:
    """
    Attribute the equity curve's cumulative return to each trade type.

    Books every trade exactly as backtester._build_equity_curve does, through
    backtester._value_steps — for a trade with no quotes, minus its fees on
    the entry date and plus (actual_payoff - total_cost) on the exit date;
    for a quoted one, also each day's change in its value at market — so
    each type's line is that type's share of the curve and the lines sum to
    the total return on every date (up to float noise). A step dated outside
    the curve's own dates is booked on the first curve date on or after it,
    or dropped if there is none, the same days the curve itself would have
    seen it.

    Args:
        trades (list[BacktestTrade]): The run's completed trades.
        equity_df (pd.DataFrame): The run's equity curve (_build_equity_curve).
        initial_balance (float): Starting balance the percentages divide by.
        dollars_out (dict[str, np.ndarray] | None): Keyword-only. When given,
            it receives each type's running P&L in DOLLARS on the curve's
            rows (label -> array), the figures the percent lines are made
            from: a category · tag view of the page-wide filter ships them
            (its "m"), so the page can add several tags' curves together.
            Left untouched when nothing is returned. None (default) keeps none.

    Returns:
        list[tuple[str, str, list[float]]]: (label, colour, cumulative return in
            percent per curve date), in _TRADE_TYPE_LINES order, for the types
            that have at least one trade. Empty when there are no trades, the
            curve is empty, or initial_balance is not positive.
    """
    if not trades or equity_df.empty or initial_balance <= 0:
        return []
    dates = pd.to_datetime(equity_df["date"]).to_numpy()
    steps: dict[str, np.ndarray] = {}
    # Each step date's row, looked up once per date
    rows_by_date: dict = {}
    for t in trades:
        label = _trade_type_label(t)
        row = steps.setdefault(label, np.zeros(len(dates)))
        # What the trade adds to the portfolio value each day (backtester's
        # one definition, the curve's own booking)
        for when, amount in _value_steps(t):
            i = rows_by_date.get(when)
            if i is None:
                i = rows_by_date[when] = int(np.searchsorted(
                    dates, np.datetime64(pd.Timestamp(when)), side="left"))
            if i < len(dates):
                row[i] += amount
    running = {label: np.cumsum(steps[label]) for label, _ in _TRADE_TYPE_LINES
               if label in steps}
    if dollars_out is not None:
        dollars_out.update(running)
    return [(label, color, list(running[label] / initial_balance * 100))
            for label, color in _TRADE_TYPE_LINES if label in running]


def _median_monthly_return(equity_df: pd.DataFrame | None) -> float | None:
    """
    Compute the median calendar-month return of an equity curve.

    Each month's return is its last portfolio value over the previous month's
    last value, minus one; the first month is measured against the curve's
    opening row, which _build_equity_curve always sets to the untouched
    initial balance (DR-03), so the months chain from the same base every
    other figure on the page uses. Every calendar month the curve spans counts,
    including months with no trade in them (a 0.0 return): the median describes
    the run's months as lived, not only its active ones.

    Args:
        equity_df (pd.DataFrame | None): Daily equity curve with columns
            [date, portfolio_value, ...] as produced by _build_equity_curve().

    Returns:
        float | None: The median monthly return as a fraction (e.g. 0.012 for
            +1.2%). None when the curve is absent or empty, or its opening
            value is not a positive number (no return is defined from it).
    """
    if equity_df is None or equity_df.empty:
        return None
    values = equity_df["portfolio_value"].set_axis(pd.to_datetime(equity_df["date"]))
    opening = float(values.iloc[0])
    if not math.isfinite(opening) or opening <= 0:
        return None
    month_end = values.groupby(values.index.to_period("M")).last().to_numpy(dtype=float)
    previous = np.concatenate(([opening], month_end[:-1]))
    returns = month_end / previous - 1.0
    returns = returns[np.isfinite(returns)]
    return float(np.median(returns)) if returns.size else None


def _spread_observations(trades: list[BacktestTrade]) -> list[tuple[float, int]]:
    """
    The time-series spread calibration's observations, one per time-series trade.

    The prediction is the entry mid spread: the later market's midpoint minus
    the earlier one's at the four entry quotes (_entry_mid_spread; a market's
    midpoint is halfway between its YES ask and its YES bid), never the prices
    paid — the market-implied probability that the event first happens
    between the two deadlines, and the input the forecast reads. The outcome
    is 1 when the pair settled A = NO, B = YES (the in-between cell, where
    both legs lose) and 0 otherwise. A trade of any other pair type has no
    mid spread (_entry_mid_spread) and is left out; the page is handed
    time-series trades only.

    Args:
        trades (list[BacktestTrade]): Completed trades.

    Returns:
        list[tuple[float, int]]: (mid spread, in_between) per time-series
            trade, in list order; empty when there is none.
    """
    # The same mid spread the backtest's Kelly gate forecast the trade at
    return [(_entry_mid_spread(t),
             1 if (t.outcome_a, t.outcome_b) == ("no", "yes") else 0)
            for t in trades if t.pair_type == "time_series"]


def _brier_score(obs: list[tuple[float, int]]) -> float | None:
    """
    Mean Brier score (squared error between prediction and binary outcome).

    Lower scores indicate better calibration.

    Args:
        obs (list[tuple[float, int]]): (predicted probability, outcome 0/1)
            pairs, as _spread_observations returns them.

    Returns:
        float | None: Mean Brier score in [0, 1]. Returns None if obs is empty.
    """
    if not obs:
        return None
    return float(np.mean([(prob - actual) ** 2 for prob, actual in obs]))


# How far from 0 and 1 the log loss keeps a prediction (the log of 0 has no
# value); the base block's "mix" carries it for the page's script.
_LOG_LOSS_CLIP = 1e-7


def _log_loss(obs: list[tuple[float, int]]) -> float | None:
    """
    Mean binary cross-entropy (log loss) of predictions against outcomes.

    Probabilities are clipped to [1e-7, 1-1e-7] (_LOG_LOSS_CLIP) to avoid
    log(0).

    Args:
        obs (list[tuple[float, int]]): (predicted probability, outcome 0/1)
            pairs, as _spread_observations returns them.

    Returns:
        float | None: Mean log loss; lower is better calibrated. Returns None
            if obs is empty.
    """
    if not obs:
        return None
    eps = _LOG_LOSS_CLIP
    losses = []
    for prob, actual in obs:
        p = max(eps, min(1 - eps, prob))
        losses.append(-(actual * np.log(p) + (1 - actual) * np.log(1 - p)))
    return float(np.mean(losses))


def _score_text(value: float | None) -> str:
    """
    Format a calibration score for a card or the filter payload.

    Args:
        value (float | None): A Brier score or log loss, or None when there
            was nothing to score.

    Returns:
        str: The value to four decimals, or "—" for None.
    """
    return "—" if value is None else f"{value:.4f}"


def _kelly_fraction(pA: float, nA: float, pB: float, nB: float, pair_type: str,
                    k: float | None = None, *, spread: float | None = None,
                    multiplier_a: float = 1.0, multiplier_b: float = 1.0) -> float:
    """
    Uncapped Kelly fraction f* = p - (1-p)/b for one time-series pair trade.

    Mirrors strategy._kelly_p_at and strategy.compute_trade so the dashboard
    scatter shows the same theoretical Kelly the live sizer would compute
    (before the per-pair cap, config.pair_size_cap) — including the
    fee-inclusive Kelly denominator b = net_spread / (price_a + price_b + fee),
    since the losing cell loses the fee too (DR-62). The legs are mapped
    exactly as scanner.leg_prices maps a time-series pair: it costs pA + nB
    (YES on the earlier contract A, NO on the later contract B) and is priced
    on config.time_series_profit_prob of its mid spread
    (config.time_series_mid_spread: the later market's midpoint minus the
    earlier one's, a midpoint being halfway between a market's YES ask and its
    YES bid) — one minus the discounted market-implied probability of the
    single loss cell (A=NO, B=YES; the event first happens between the
    deadlines). The two win cells are event by A (A=YES, hence B=YES) and never
    by B (A=NO, B=NO); A=YES/B=NO is impossible for a cumulative-deadline pair,
    a premise both pair-finders screen for in the legs' wording
    (scanner.deadline_phrasing). Returns 0.0 when there is no edge.

    A pair of any other type gets 0.0 too, no edge: the page shows
    time-series trades only (the backtest simulates no other kind), and this
    function has no forecast for another kind, so it never prices one on the
    time-series forecast.

    The optional k must be whatever interval discount the plotted trades were
    actually SIZED at (backtester.SweepPoint.k). Leaving it None on a run that
    passed --interval-discount would plot the config-constant Kelly against
    trades sized at the override — a wrong chart, not merely a missing feature.

    Args:
        pA (float): YES ask price of market A at entry (the YES leg's price).
        nA (float): NO ask price of market A at entry (gives market A's YES bid
            in the mid spread).
        pB (float): YES ask price of market B at entry (feeds the mid spread).
        nB (float): NO ask price of market B at entry (the NO leg's price).
        pair_type (str): The pair's type: "time_series" is priced, and any
            other gets 0.0.
        k (float | None): Interval-discount override in [0, 1] handed straight to
            config.time_series_profit_prob. None (default) means "no override",
            which that helper resolves at call time to
            config.TIME_SERIES_INTERVAL_PROB_DISCOUNT (config.py's k, which
            the backtest defaults to; live sizing reads the saved live
            defaults' k).
        spread (float | None): Keyword-only. The mid spread to forecast at;
            None (default) reads it from the four quotes given. A caller
            whose four hold fills in place of quotes hands in the entry
            quotes' own (_entry_mid_spread), as the live sizer prices its legs
            at the fills and its forecast at the book's tops.
        multiplier_a (float): Keyword-only. Market A's fee multiplier, the one
            the trade was priced at (BacktestTrade.fee_multiplier_a).
        multiplier_b (float): Keyword-only. Market B's.

    Returns:
        float: Uncapped Kelly fraction, clamped to be >= 0; 0.0 for any pair
            type other than "time_series".
    """
    if pair_type != "time_series":
        # The page shows time-series trades only, and there is no forecast
        # here for any other kind: no edge, never the time-series forecast
        return 0.0
    price_a, price_b = pA, nB
    # The forecast's input (DR-78): these four quotes' mid spread, unless
    # the caller hands in the entry quotes' own (its four may hold fills)
    spread = time_series_mid_spread(pA, nA, pB, nB) if spread is None else spread
    # Shared definition with strategy._kelly_p_at / backtester._simulate_at_discount
    # so the dashboard can never show a Kelly the live sizer would not compute
    p = time_series_profit_prob(spread, k=k)
    cost = price_a + price_b
    # Each leg at its own market's fee multiplier (market order, as price_a, price_b)
    fee_approx = fee_per_pair_approx(price_a, price_b, multiplier_a=multiplier_a,
                                     multiplier_b=multiplier_b)
    net_spread = (1.0 - price_a - price_b) - fee_approx
    if cost <= 0 or net_spread <= 0:
        return 0.0
    # Kelly's "b" divides by the dollars AT RISK, which include the fee — a
    # losing pair loses cost + fees (DR-62). Mirrors strategy._evaluate_size's
    # kelly_b and backtester._simulate_at_discount's kelly_b_entry; if this kept
    # the fee-less denominator the Risk section would plot a model the live
    # sizer no longer uses.
    b = net_spread / (cost + fee_approx)
    q = 1.0 - p
    return max(0.0, p - q / b)


def _entry_mid_spread(t: BacktestTrade) -> float | None:
    """
    A time-series trade's mid spread at its entry quotes; None for any other trade.

    The forecast's input on the Monday the trade was entered: the later
    market's midpoint minus the earlier one's over entry_pA, entry_nA,
    entry_pB and entry_nB (config.time_series_mid_spread), the quotes the
    backtest's Kelly gate priced it at, whatever the trade then paid. The
    Kelly scatter (_kelly_points) forecasts each trade at it, and the spread
    calibration (_spread_observations) scores it. Only a time-series pair has
    a mid spread to forecast at; the page is handed no other kind.

    Args:
        t (BacktestTrade): A trade.

    Returns:
        float | None: The mid spread in dollars; None when the trade's pair
            type is not "time_series".
    """
    if t.pair_type != "time_series":
        return None
    # The one definition the live sizer's forecast and the Kelly gate read
    return time_series_mid_spread(t.entry_pA, t.entry_nA, t.entry_pB, t.entry_nB)


# ─── Section builders ─────────────────────────────────────────────────────────

_COLORS = {
    "strategy": "#2196F3",
    "sp500":    "#FF9800",
    "naive":    "#9E9E9E",
    "profit":   "#4CAF50",
    "loss":     "#F44336",
    "dd":       "#F44336",
    "cash":     "#66BB6A",
    "invested": "#42A5F5",
}

_SECTION_STYLE = """
<div style="margin:40px 0 0 0; padding:0 0 8px 0;
            border-bottom:2px solid #E0E0E0; font-size:22px;
            font-weight:700; color:#212121; font-family:sans-serif;">
{title}
</div>
"""

_KPI_TEMPLATE = """
<div style="display:inline-block; margin:12px 16px 12px 0; padding:16px 24px;
            background:#F5F5F5; border-radius:10px; min-width:140px;
            font-family:sans-serif;">
  <div style="font-size:12px; color:#757575; text-transform:uppercase;
              letter-spacing:0.5px;">{label}</div>
  <div{value_attr} style="font-size:26px; font-weight:700; color:{color};">{value}</div>{note}
</div>
"""

# A short grey line under a KPI card's value (_kpi's note). Its id is
# "kpi-<key>_note" on a keyed card, so the page's filter script can rewrite it,
# and its title is the hover text that explains it.
_KPI_NOTE_TEMPLATE = ('\n  <div{note_attr} title="{title}" style="font-size:12px; '
                      'color:#757575; margin-top:4px;">{note}</div>')


# The default colour of a KPI card's value, spelled once: _kpi's default, and
# what a card list names for the cards that take it, so both render alike.
_KPI_DEFAULT_COLOR = "#212121"


def _kpi(label: str, value: str, color: str = _KPI_DEFAULT_COLOR,
         key: str | None = None, note: str | None = None, note_title: str = "") -> str:
    """
    Render a single KPI card as an HTML snippet using the _KPI_TEMPLATE.

    Args:
        label (str): Short label displayed above the value (e.g. "Total Return").
        value (str): Pre-formatted value string to display (e.g. "+12.3%").
        color (str): CSS hex color for the value text. Defaults to near-black "#212121".
        key (str | None): When given, the value element carries id="kpi-<key>",
            so the page's filter script can rewrite it for another selection.
            None (default) renders the card exactly as before, with no id.
        note (str | None): A short grey line shown under the value
            (_KPI_NOTE_TEMPLATE), with id="kpi-<key>_note" when the card has
            a key. None (default) adds nothing, so the card's HTML is exactly
            what it is without a note.
        note_title (str): The note's hover text (escaped here).

    Returns:
        str: Rendered HTML string for one KPI card block.
    """
    value_attr = f' id="kpi-{key}"' if key else ""
    note_html = "" if note is None else _KPI_NOTE_TEMPLATE.format(
        note_attr=f' id="kpi-{key}_note"' if key else "",
        title=html.escape(note_title, quote=True), note=html.escape(note, quote=False))
    return _KPI_TEMPLATE.format(label=label, value=value, color=color,
                                value_attr=value_attr, note=note_html)


def _filterable_body(prefix: str, has_trades: bool, body: str) -> str:
    """
    Wrap a trade-derived section's body so the filter script can show it or a
    "No trades." line in its place.

    The body is always rendered — with no trades its charts are simply empty —
    because a selection the filter bar offers (another spread band, say) can
    have trades where the run's primary scenario has none, and the script can
    only redraw a chart that exists.

    Args:
        prefix (str): Id prefix: the elements are "<prefix>-empty" and
            "<prefix>-body".
        has_trades (bool): Whether the rendered (primary) view has any trade;
            decides which of the two starts visible.
        body (str): The section's HTML below its title.

    Returns:
        str: The "No trades." paragraph followed by the body's wrapper, exactly
            one of them visible.
    """
    hidden = ' style="display:none"'
    return (f'<p id="{prefix}-empty"{hidden if has_trades else ""}>No trades.</p>'
            f'<div id="{prefix}-body"{"" if has_trades else hidden}>{body}</div>')


def _fig_html(fig: go.Figure, height: int = 400, div_id: str | None = None) -> str:
    """
    Apply a standard layout to a Plotly figure and return it as an inline HTML string.

    Configures common layout properties (height, margins, background colors, font,
    legend position) then serializes to HTML without the full Plotly.js bundle
    (assumes the CDN script tag is already present in the page <head>).

    Args:
        fig (go.Figure): Plotly figure to render.
        height (int): Desired figure height in pixels. Defaults to 400.
        div_id (str | None): Optional fixed id for the figure's wrapping <div>,
            passed straight through to Plotly's own to_html(). None (default)
            lets Plotly generate its usual random UUID id — the same behaviour
            every pre-existing caller of this helper still gets. A caller that
            needs to drive the figure from separate client-side JS (the
            scenario-explorer section's Plotly calls on its curve and
            heatmaps, the page-wide filter's redraws) passes a fixed id here
            instead of scraping a random one out of the rendered HTML.

    Returns:
        str: HTML string fragment (no <html>/<body> wrapper, no Plotly.js script tag).
    """
    fig.update_layout(
        height=height,
        margin={"l": 60, "r": 20, "t": 40, "b": 40},
        plot_bgcolor="white",
        paper_bgcolor="white",
        font={"family": "sans-serif", "size": 12},
        legend={"orientation": "h", "yanchor": "bottom", "y": 1.02},
    )
    kwargs = {"full_html": False, "include_plotlyjs": False}
    if div_id is not None:
        kwargs["div_id"] = div_id
    return fig.to_html(**kwargs)


# ─── Section 1: Portfolio Performance ────────────────────────────────────────

def _performance_kpis(
    equity_df: pd.DataFrame,
    trades: list[BacktestTrade],
    initial_balance: float,
    *,
    risk_free: RiskFreeRates | None = None,
) -> list[tuple[str, str, str, str]]:
    """
    Compute the Portfolio Performance KPI cards, formatted, in render order.

    The one definition of every figure on those cards, read both by
    _section_performance and by any other view of the same page that shows
    them for a different set of trades — so no second copy of a metric or of
    its formatting can drift from this one.

    Args:
        equity_df (pd.DataFrame): Daily equity curve with columns [date,
            portfolio_value, daily_return] as produced by _build_equity_curve().
        trades (list[BacktestTrade]): The trades the win rate and the per-trade
            returns are taken over.
        initial_balance (float): Starting portfolio value in dollars, the base
            of the total return.
        risk_free (RiskFreeRates | None): Keyword-only. The rates the Sharpe
            and Sortino cards subtract, on the capital `trades` hold open
            (_rf_hurdle). None (default) subtracts nothing.

    Returns:
        list[tuple[str, str, str, str]]: (key, label, value, colour) per card:
            total return, Sharpe, Sortino, max drawdown (with its trough date),
            win rate, mean and median return per trade, median monthly return
            and the trade count. The key is a stable identifier for the card.
    """
    final_value  = float(equity_df["portfolio_value"].iloc[-1])
    total_return = (final_value - initial_balance) / initial_balance
    daily_ret    = equity_df["daily_return"]
    # On these trades' open capital; shared by both ratios
    hurdle       = _rf_hurdle(risk_free, equity_df, trades)
    sharpe       = _sharpe(daily_ret, rf=hurdle)
    sortino      = _sortino(daily_ret, rf=hurdle)
    # _max_drawdown reports the trough via the Series' index, so it must be
    # indexed by date rather than equity_df's default RangeIndex — otherwise
    # the KPI shows a meaningless row number instead of a calendar date.
    max_dd, dd_when = _max_drawdown(
        equity_df["portfolio_value"].set_axis(equity_df["date"])
    )
    win_rate     = sum(1 for t in trades if t.profit > 0) / len(trades) if trades else 0
    avg_ret      = np.mean([t.profit_ratio for t in trades]) if trades else 0
    med_ret      = np.median([t.profit_ratio for t in trades]) if trades else 0
    med_month    = _median_monthly_return(equity_df)

    dd_str = f" ({dd_when})" if dd_when else ""
    med_month_str = "—" if med_month is None else f"{med_month:+.1%}"

    return [
        ("total_return", "Total Return", f"{total_return:+.1%}", "#2196F3"),
        ("sharpe", "Sharpe Ratio", f"{sharpe:.2f}", _KPI_DEFAULT_COLOR),
        ("sortino", "Sortino Ratio", f"{sortino:.2f}", _KPI_DEFAULT_COLOR),
        ("max_drawdown", "Max Drawdown", f"{max_dd:.1%}{dd_str}", "#F44336"),
        ("win_rate", "Win Rate", f"{win_rate:.1%}", "#4CAF50"),
        ("avg_return", "Avg Return/Trade", f"{avg_ret:.1%}", _KPI_DEFAULT_COLOR),
        ("median_return", "Median Return/Trade", f"{med_ret:.1%}", _KPI_DEFAULT_COLOR),
        ("median_monthly", "Median Monthly Return", med_month_str, _KPI_DEFAULT_COLOR),
        ("trades", "Total Trades", str(len(trades)), _KPI_DEFAULT_COLOR),
    ]


def _performance_series(
    equity_df: pd.DataFrame,
    trades: list[BacktestTrade],
    initial_balance: float,
    *,
    dollars_out: dict[str, np.ndarray] | None = None,
) -> tuple[pd.Series, list[tuple[str, str, list[float]]], pd.Series]:
    """
    Compute the Portfolio Performance charts' series, on equity_df's rows.

    Args:
        equity_df (pd.DataFrame): Daily equity curve (_build_equity_curve).
        trades (list[BacktestTrade]): The trades the per-type lines attribute.
        initial_balance (float): Starting balance the percentages divide by.
        dollars_out (dict[str, np.ndarray] | None): Keyword-only. Handed to
            _return_by_trade_type, which fills it with each type's running
            P&L in dollars. None (default) keeps none.

    Returns:
        tuple: (total, type_lines, drawdown) — the cumulative return in percent
            of the starting balance, the per-trade-type lines
            (_return_by_trade_type: label, colour, percent series; they sum to
            the total), and the drawdown from the running peak, in percent.
    """
    # Cumulative return, total and per trade type: one line each, in percent of
    # the starting balance. The per-type lines attribute each trade exactly as
    # _build_equity_curve books it, so they add up to the total line.
    total = (equity_df["portfolio_value"] / initial_balance - 1.0) * 100
    type_lines = _return_by_trade_type(trades, equity_df, initial_balance,
                                       dollars_out=dollars_out)
    rolling_max = equity_df["portfolio_value"].cummax()
    drawdown = (equity_df["portfolio_value"] - rolling_max) / rolling_max * 100
    return total, type_lines, drawdown


def _section_performance(
    equity_df: pd.DataFrame,
    trades: list[BacktestTrade],
    start_date: date,
    initial_balance: float,
    *,
    extra_kpis: list[tuple[str, str, str, str]] | None = None,
    kpi_notes: dict[str, tuple[str, str]] | None = None,
    risk_free: RiskFreeRates | None = None,
) -> str:
    """
    Build the "Portfolio Performance" HTML section.

    Renders the summary KPIs (_performance_kpis: total return, Sharpe,
    Sortino, max drawdown, win rate, mean and median return per trade, median
    monthly return) and two charts (_performance_series): cumulative return as
    a series of lines — the total plus one per trade type (which sum to the
    total) — and a drawdown percentage plot. The median per
    trade sits beside the mean because a few large wins or total losses can
    carry the mean on their own; the two disagreeing is the signal.

    Args:
        equity_df (pd.DataFrame): Daily equity curve with columns [date, portfolio_value,
            daily_return] as produced by _build_equity_curve().
        trades (list[BacktestTrade]): Completed backtest trades for win rate and avg return.
        start_date (date): Backtest start date for display context.
        initial_balance (float): Starting portfolio value in dollars.
        extra_kpis (list | None): Keyword-only. More (key, label, value,
            colour) cards appended after the performance cards, followed by
            their caption (_KHAT_CARDS_CAPTION) — generate_dashboard's two
            k-hat cards (_khat_kpis). None (default) renders the section
            exactly as it was before those cards existed: no card and no
            caption.
        kpi_notes (dict | None): Keyword-only. A grey line under some of the
            extra_kpis cards, keyed by the card's key: (note, hover text) —
            generate_dashboard's k-hat confidence interval under "Empirical
            k̂". None (default), or a key it does not name, adds no line.
        risk_free (RiskFreeRates | None): Keyword-only. The rates the Sharpe
            and Sortino cards subtract (_performance_kpis). None (default)
            subtracts nothing.

    Returns:
        str: Self-contained HTML section string including KPI cards and two Plotly charts.
    """
    # Keyed, so the filter script can rewrite each card for another selection
    kpis = "".join(_kpi(label, value, color, key=key) for key, label, value, color
                   in _performance_kpis(equity_df, trades, initial_balance,
                                        risk_free=risk_free))
    if extra_kpis is not None:
        # Keyed too: the filter script rewrites the k-hat cards for the band,
        # category or tag and k on screen (renderKhatCards)
        notes = kpi_notes or {}
        kpis += "".join(_kpi(label, value, color, key=key,
                             note=notes[key][0] if key in notes else None,
                             note_title=notes[key][1] if key in notes else "")
                        for key, label, value, color in extra_kpis)
        kpis += _KHAT_CARDS_CAPTION
    total, type_lines, drawdown = _performance_series(equity_df, trades, initial_balance)

    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=equity_df["date"], y=total,
        name="Total return", line={"color": _COLORS["strategy"], "width": 3},
    ))
    for label, color, series in type_lines:
        fig.add_trace(go.Scatter(
            x=equity_df["date"], y=series, name=label,
            line={"color": color, "width": _TYPE_LINE_WIDTH, "dash": _TYPE_LINE_DASH},
        ))
    fig.update_layout(title="Cumulative Return by Trade Type (% of starting balance)",
                      yaxis_title="Cumulative return (%)", xaxis_title="Date",
                      legend={"orientation": "h", "y": -0.2})

    # Drawdown chart
    fig2 = go.Figure(go.Scatter(
        x=equity_df["date"], y=drawdown,
        fill="tozeroy", name="Drawdown %",
        line={"color": _COLORS["dd"]}, fillcolor="rgba(244,67,54,0.2)",
    ))
    fig2.update_layout(title="Drawdown (%)", yaxis_title="Drawdown (%)", xaxis_title="Date")

    return (
        _SECTION_STYLE.format(title="Portfolio Performance")
        + kpis
        + _fig_html(fig, div_id="perf-cum")
        + _fig_html(fig2, height=280, div_id="perf-dd")
    )


# ─── Section 2: Returns Decomposition ────────────────────────────────────────

def _trade_category(
    trade: BacktestTrade,
    series_categories: dict[str, tuple[str, tuple[str, ...]]] | None,
) -> tuple[str, str]:
    """
    File a trade under Kalshi's official category and its first tag.

    Looks up market A's series in historical.load_series_categories' map,
    through _series_labels. Market A speaks for the pair: a same-event
    ladder's legs share one event, and a cross-event pair's legs ask one
    question at two deadlines — usually within one series, and when not, the
    earlier leg (A) is the one filed. Without a map, or for a series missing
    from it, it falls back to BacktestTrade.category (the ticker-prefix
    label) so the breakdown still renders.

    Args:
        trade (BacktestTrade): A completed trade.
        series_categories (dict | None): series ticker -> (category, tags), or
            None when the listing was not loaded.

    Returns:
        tuple[str, str]: (category, "category · tag"). The tag reads "General"
            when the series has none; the category "Uncategorised" when Kalshi
            gives it none.
    """
    category, tag = _series_labels(trade.event_ticker, trade.category, series_categories)
    return category, f"{category} · {tag}"


# One row of the "Returns by category · tag" table and the table around its
# rows, as templates: _category_table fills them, and so does the page's
# filter script for a mix of categories and tags (the base block's "mix"
# carries them), so both write the same markup.
_CATEGORY_ROW = (
    "<tr style='border-bottom:1px solid #E0E0E0'>"
    "<td style='padding:4px 12px;'>{name}</td>"
    "<td style='padding:4px 12px;'>{trades}</td>"
    "<td style='padding:4px 12px;'>{win}</td>"
    "<td style='padding:4px 12px;color:{color};'>{pnl}</td>"
    "<td style='padding:4px 12px;'>{share}</td>"
    "<td style='padding:4px 12px;'>{mean}</td>"
    "<td style='padding:4px 12px;'>{median}</td></tr>"
)
_CATEGORY_TABLE_HEAD = (
    "<div style='font-family:sans-serif;font-size:13px;margin:8px 0 16px;'>"
    "<b>Returns by category · tag</b> ({groups} groups, Kalshi's own series "
    "categories and tags)"
    "<table style='border-collapse:collapse;margin-top:8px;width:auto;'>"
    "<tr style='background:#E8F5E9;font-weight:bold;'>"
    "<th style='padding:6px 12px;'>Category · tag</th><th style='padding:6px 12px;'>Trades</th>"
    "<th style='padding:6px 12px;'>Win rate</th><th style='padding:6px 12px;'>P&amp;L</th>"
    "<th style='padding:6px 12px;'>Share of P&amp;L</th>"
    "<th style='padding:6px 12px;'>Mean/trade</th><th style='padding:6px 12px;'>Median/trade</th>"
    "</tr>"
)
_CATEGORY_TABLE_FOOT = "</table></div>"
# What a figure that cannot be worked out reads as (a share of a zero total)
_NO_FIGURE = "—"


def _compensated_sum(values) -> float:
    """
    Add a group's values with a running correction for lost low digits.

    For finite values this is the compensated (Kahan) sum pandas' group
    kernel used for every group sum and mean through pandas 3.0, and the sum
    the page script's groupSum repeats in the same order, so a mix of
    categories and tags draws the bars Python draws. pandas 3.1 adds those
    values with numpy's reduceat instead when the rows are already sorted by
    group, which can differ in the last bit, so this module adds them itself
    rather than leave it to pandas.

    Args:
        values: The group's values, in row order (a Series or any iterable of
            floats).

    Returns:
        float: Their compensated sum; 0.0 for no values.
    """
    total = 0.0
    lost = 0.0
    for value in values:
        y = float(value) - lost
        t = total + y
        lost = (t - total) - y
        total = t
    return total


def _compensated_mean(values) -> float:
    """
    Average a group's values as pandas' group mean did, for finite values, through pandas 3.0.

    Args:
        values: The group's values, in row order; at least one.

    Returns:
        float: _compensated_sum of them divided by how many there are.
    """
    return _compensated_sum(values) / len(values)


def _group_sums(grouped) -> pd.Series:
    """
    Sum each group of a grouped column with _compensated_sum.

    Args:
        grouped: A pandas SeriesGroupBy.

    Returns:
        pd.Series: grouped.sum() (its index, name and dtype) with each value
            replaced by that group's _compensated_sum.
    """
    sums = grouped.sum()
    if not len(sums):
        return sums
    # One pass over the rows in their order, a running total and correction
    # per group (the group number of a dropped row is -1)
    ids = grouped.ngroup().fillna(-1).astype(int).to_numpy().tolist()
    values = grouped.obj.to_numpy(dtype=float).tolist()
    totals = [0.0] * len(sums)
    lost = [0.0] * len(sums)
    for group, value in zip(ids, values, strict=True):
        if group < 0:
            continue
        y = value - lost[group]
        t = totals[group] + y
        lost[group] = (t - totals[group]) - y
        totals[group] = t
    return pd.Series(totals, index=sums.index, name=sums.name, dtype=sums.dtype)


def _category_groups(df: pd.DataFrame) -> pd.DataFrame:
    """
    Sum the decomposition frame per category · tag, largest P&L first.

    The P&L adds with _compensated_sum, the sum the page script repeats, and
    the mean return is _compensated_mean, so neither depends on pandas'
    version; the median is pandas' own.

    Args:
        df (pd.DataFrame): One row per trade with columns subcategory, profit
            and profit_ratio.

    Returns:
        pd.DataFrame: Indexed by subcategory, with trades, wins, pnl, mean_ret
            and median_ret, sorted by pnl descending; groups with equal pnl
            stay in name order (a stable sort), the order the page's script
            gives a mix of categories and tags.
    """
    return df.groupby("subcategory").agg(
        trades=("profit", "size"),
        wins=("profit", lambda p: int((p > 0).sum())),
        pnl=("profit", _compensated_sum),
        mean_ret=("profit_ratio", _compensated_mean),
        median_ret=("profit_ratio", "median"),
    ).sort_values("pnl", ascending=False, kind="stable")


def _category_row_cells(name, r) -> dict[str, str]:
    """
    Format one category · tag row's cells, all but its share of the total P&L.

    Args:
        name: The group's "category · tag" label.
        r: Its row of _category_groups (trades, wins, pnl, mean_ret, median_ret).

    Returns:
        dict[str, str]: _CATEGORY_ROW's fields but "share": "name" (escaped),
            "trades", "win" (win rate), "color" (profit or loss colour),
            "pnl", "mean" and "median".
    """
    return {
        "name": html.escape(str(name)),
        "trades": str(int(r.trades)),
        "win": f"{r.wins / r.trades:.0%}",
        "color": _COLORS["profit"] if r.pnl >= 0 else _COLORS["loss"],
        "pnl": f"${r.pnl:+,.2f}",
        "mean": f"{r.mean_ret:+.1%}",
        "median": f"{r.median_ret:+.1%}",
    }


def _category_table(df: pd.DataFrame, *, grouped: pd.DataFrame | None = None) -> str:
    """
    Tabulate returns per category · tag, largest P&L first.

    Args:
        df (pd.DataFrame): One row per trade with columns subcategory, profit
            and profit_ratio.
        grouped (pd.DataFrame | None): Keyword-only. _category_groups(df)
            when the caller already holds it; None (default) computes it.

    Returns:
        str: An HTML table: trades, win rate, P&L, share of total P&L, and the
            mean and median return per trade (each trade's profit over its own
            fee-inclusive stake).
    """
    total = df["profit"].sum()
    if grouped is None:
        grouped = _category_groups(df)
    rows = "".join(
        _CATEGORY_ROW.format(
            share=_NO_FIGURE if total == 0 else f"{r.pnl / total:.0%}",
            **_category_row_cells(name, r))
        for name, r in grouped.iterrows()
    )
    return _CATEGORY_TABLE_HEAD.format(groups=len(grouped)) + rows + _CATEGORY_TABLE_FOOT


# Entry-price buckets of the decomposition's price chart: right-closed bins
# over market A's YES ask at entry, and the label each one renders under.
_PRICE_BUCKET_BINS = [0, 0.20, 0.40, 0.60, 0.80, 1.01]
_PRICE_BUCKET_LABELS = ["<20¢", "20–40¢", "40–60¢", "60–80¢", ">80¢"]


def _pnl_colors(values) -> list[str]:
    """
    Colour each P&L bar by its sign: profit colour at or above zero, loss below.

    Args:
        values: An iterable of dollar amounts, one per bar.

    Returns:
        list[str]: One CSS colour per value.
    """
    return [_COLORS["profit"] if v >= 0 else _COLORS["loss"] for v in values]


# The "P&L by Category · Tag" chart's height: (minimum, pixels per bar, room
# for the axes) — read by _subcategory_chart_height and, through the base
# block's "mix", by the page's script for a mix of categories and tags.
_SUBCATEGORY_HEIGHT = (350, 28, 120)


def _subcategory_chart_height(rows: int) -> int:
    """
    Height of the "P&L by Category · Tag" chart for a given number of bars.

    Args:
        rows (int): Bars (category · tag groups) the chart draws.

    Returns:
        int: Pixels — at least 350, and 28 per bar plus room for the axes
            (_SUBCATEGORY_HEIGHT).
    """
    least, per_row, axes = _SUBCATEGORY_HEIGHT
    return max(least, per_row * rows + axes)


# The decomposition frame's columns, named so an EMPTY trade list still yields
# a frame with them (a list of no dicts would carry no columns at all).
_DECOMPOSITION_COLUMNS = ["entry_date", "exit_date", "profit_ratio", "profit", "category",
                          "subcategory", "holding_days", "entry_pA", "n", "pair_type"]


def _decomposition_frame(
    trades: list[BacktestTrade],
    series_categories: dict[str, tuple[str, tuple[str, ...]]] | None,
) -> pd.DataFrame:
    """
    Build the Returns Decomposition's one-row-per-trade frame.

    Args:
        trades (list[BacktestTrade]): The trades to decompose; may be empty,
            which yields an empty frame with every column.
        series_categories (dict | None): historical.load_series_categories'
            map, handed to _trade_category; None files each trade under its
            ticker-prefix category.

    Returns:
        pd.DataFrame: Columns entry_date, exit_date, profit_ratio, profit,
            category, subcategory ("category · tag"), holding_days, entry_pA,
            n, pair_type and month (the entry date's "YYYY-MM").
    """
    df = pd.DataFrame([{
        "entry_date":    t.entry_date,
        "exit_date":     t.exit_date,
        "profit_ratio":  t.profit_ratio,
        "profit":        t.profit,
        "category":      _trade_category(t, series_categories)[0],
        "subcategory":   _trade_category(t, series_categories)[1],
        "holding_days":  t.holding_days,
        "entry_pA":      t.entry_pA,
        "n":             t.n,
        "pair_type":     t.pair_type,
    } for t in trades], columns=_DECOMPOSITION_COLUMNS)

    df["month"] = pd.to_datetime(df["entry_date"]).dt.to_period("M").astype(str)
    return df


def _decomposition_aggregates(df: pd.DataFrame) -> dict:
    """
    Sum the decomposition frame's P&L four ways, for the section's bar charts.

    Each group is added with _compensated_sum, the sum the page script repeats
    for a mix of categories and tags.

    Entry price buckets read entry_pA, market A's YES ask at entry. It is a
    quote, not what the trade paid: the YES leg a trade buys on market A paid
    its own fill price.

    Args:
        df (pd.DataFrame): _decomposition_frame's output. Not modified.

    Returns:
        dict: "monthly" — a frame of [month, profit] by entry month, in month
            order; "category" and "subcategory" — P&L per Kalshi category and
            per category · tag, ascending, equal sums in name order (a stable
            sort, the order the page's script gives a mix of categories and
            tags); "price" — P&L per entry-price bucket
            (_PRICE_BUCKET_LABELS), buckets with no trade omitted.
    """
    buckets = pd.cut(df["entry_pA"], bins=_PRICE_BUCKET_BINS, labels=_PRICE_BUCKET_LABELS)
    return {
        "monthly": _group_sums(df.groupby("month")["profit"]).reset_index(),
        "category": _group_sums(df.groupby("category")["profit"]).sort_values(kind="stable"),
        "subcategory": _group_sums(df.groupby("subcategory")["profit"]).sort_values(
            kind="stable"),
        "price": _group_sums(df.assign(price_bucket=buckets)
                             .groupby("price_bucket", observed=True)["profit"]),
    }


def _section_decomposition(
    trades: list[BacktestTrade],
    series_categories: dict[str, tuple[str, tuple[str, ...]]] | None = None,
) -> str:
    """
    Build the "Returns Decomposition" HTML section.

    Shows a monthly P&L bar chart, P&L by Kalshi's official market category,
    P&L by category · tag (the finer breakdown) with a table of trades, win
    rate, P&L and mean/median return per category · tag, P&L by entry price
    bucket, and a holding-period histogram.

    Args:
        trades (list[BacktestTrade]): Completed backtest trades to decompose.
        series_categories (dict | None): historical.load_series_categories'
            series ticker -> (category, tags) map. None (default) files every
            trade under its ticker-prefix BacktestTrade.category instead.

    Returns:
        str: Self-contained HTML section string. With no trades it shows a
            "No trades." line, its (empty) body rendered but hidden for the
            page's filter script (_filterable_body).
    """
    df = _decomposition_frame(trades, series_categories)
    agg = _decomposition_aggregates(df)

    # Monthly returns bar chart
    monthly = agg["monthly"]
    fig_monthly = go.Figure(go.Bar(
        x=monthly["month"], y=monthly["profit"],
        marker_color=_pnl_colors(monthly["profit"]),
    ))
    fig_monthly.update_layout(title="Monthly P&L ($)", xaxis_title="Month", yaxis_title="P&L ($)")

    # Category breakdown
    cat = agg["category"]
    fig_cat = go.Figure(go.Bar(
        y=cat.index, x=cat.values, orientation="h",
        marker_color=_pnl_colors(cat.values),
    ))
    fig_cat.update_layout(title="P&L by Category ($)", xaxis_title="P&L ($)")

    # The finer breakdown: category · tag, same colouring
    sub = agg["subcategory"]
    fig_sub = go.Figure(go.Bar(
        y=sub.index, x=sub.values, orientation="h",
        marker_color=_pnl_colors(sub.values),
    ))
    fig_sub.update_layout(title="P&L by Category · Tag ($)", xaxis_title="P&L ($)")

    # Entry price bucket (see _decomposition_aggregates for what entry_pA means)
    price_grp = agg["price"]
    fig_price = go.Figure(go.Bar(
        x=price_grp.index.astype(str), y=price_grp.values,
        marker_color=_pnl_colors(price_grp.values),
    ))
    fig_price.update_layout(title="P&L by Entry Price Bucket", xaxis_title="Price Bucket",
                            yaxis_title="P&L ($)")

    # Holding duration histogram
    fig_dur = go.Figure(go.Histogram(
        x=df["holding_days"], nbinsx=20,
        marker_color=_COLORS["strategy"],
    ))
    fig_dur.update_layout(title="Holding Period Distribution", xaxis_title="Days",
                           yaxis_title="Count")

    body = (
        _fig_html(fig_monthly, div_id="dec-monthly")
        + _fig_html(fig_cat, height=350, div_id="dec-cat")
        + _fig_html(fig_sub, height=_subcategory_chart_height(len(sub)), div_id="dec-sub")
        # Wrapped so the filter script can replace the table for a selection
        + f'<div id="dec-table">{_category_table(df) if trades else ""}</div>'
        + _fig_html(fig_price, div_id="dec-price")
        + _fig_html(fig_dur, div_id="dec-hold")
    )
    return (_SECTION_STYLE.format(title="Returns Decomposition")
            + _filterable_body("dec", bool(trades), body))


# ─── Section 3: Calibration Analysis ─────────────────────────────────────────

def _reliability(trades: list[BacktestTrade]) -> dict:
    """
    Compute the spread-calibration figures: Brier score, log loss and the
    reliability diagram's points.

    Each time-series trade contributes one prediction — its entry mid spread,
    the market-implied probability that the event lands between the two
    deadlines — against whether the pair settled A = NO, B = YES
    (_spread_observations). A trade of any other pair type contributes
    nothing. The diagram bins the predictions into 10 equal-width probability
    bins and keeps the non-empty ones.

    Args:
        trades (list[BacktestTrade]): Completed trades; may be empty.

    Returns:
        dict: "brier" and "log_loss" (_brier_score / _log_loss, None with no
            time-series trade), and per non-empty bin, in ascending order:
            "mean_pred" (mean mid spread), "mean_act" (share that settled in
            between), "counts" (trades in the bin), "labels" ("0.3–0.4"), and
            how the diagram draws each bin: "sizes" (marker px) and "texts"
            (hover).
    """
    obs = _spread_observations(trades)
    probs = [p for p, _ in obs]
    actuals = [a for _, a in obs]

    # Reliability diagram — 10 equal-width bins
    bins   = np.linspace(0, 1, _CALIBRATION_BINS + 1)
    labels = []
    mean_pred, mean_act = [], []
    counts = []
    for i in range(len(bins) - 1):
        mask = [(bins[i] <= p < bins[i + 1]) for p in probs]
        if sum(mask) == 0:
            continue
        bin_probs = [p for p, m in zip(probs, mask, strict=True) if m]
        bin_acts  = [a for a, m in zip(actuals, mask, strict=True) if m]
        mean_pred.append(np.mean(bin_probs))
        mean_act.append(np.mean(bin_acts))
        counts.append(len(bin_probs))
        labels.append(f"{bins[i]:.1f}–{bins[i+1]:.1f}")

    return {
        "brier": _brier_score(obs), "log_loss": _log_loss(obs),
        "mean_pred": mean_pred, "mean_act": mean_act, "counts": counts, "labels": labels,
        # How the diagram draws each bin: a marker growing with its count
        # (never below 6 px) and "n=<count>" on hover
        "sizes": [max(_CALIBRATION_MARKER[0], c // _CALIBRATION_MARKER[1]) for c in counts],
        "texts": [_CALIBRATION_TEXT["cal_bin"].format(n=c) for c in counts],
    }


# The reliability diagram's words, as templates: its title with the two scores
# ({brier} and {log_loss}, each a _score_text), its title with no time-series
# trade, and a bin's hover text. _reliability and _calibration_title fill
# them, and so does the page's filter script for a mix of categories and tags
# (D.text), so both read the same.
_CALIBRATION_TEXT = {
    "cal_title": "Calibration Curve (Brier={brier}, LogLoss={log_loss})",
    "cal_title_none": "Calibration Curve (no time-series trades)",
    "cal_bin": "n={n}",
}
# The diagram's bins (10 equal-width probability bins) and how a bin's marker
# grows with its count: never below the first number of pixels, one more for
# every second number of trades. The base block's "mix" carries both.
_CALIBRATION_BINS = 10
_CALIBRATION_MARKER = (6, 2)


def _calibration_title(brier: float | None, log_loss: float | None) -> str:
    """
    Title of the reliability diagram, which states the two scores.

    Args:
        brier (float | None): The Brier score; None with no time-series trade.
        log_loss (float | None): The log loss; None with no time-series trade.

    Returns:
        str: "Calibration Curve (Brier=0.1234, LogLoss=0.5678)", or
            "Calibration Curve (no time-series trades)" when either is None.
    """
    if brier is None or log_loss is None:
        return _CALIBRATION_TEXT["cal_title_none"]
    return _CALIBRATION_TEXT["cal_title"].format(brier=_score_text(brier),
                                                 log_loss=_score_text(log_loss))


_CALIBRATION_CAPTION = (
    '<p style="color:#666;font-size:13px">Time-series trades only: the entry mid '
    "spread (B's midpoint minus A's; a midpoint is halfway between a market's YES ask "
    "and its YES bid) — the market-implied probability that the event lands between the "
    "two deadlines — against how often the pair settled A = NO, B = YES.</p>"
)


def _section_calibration(trades: list[BacktestTrade]) -> str:
    """
    Build the "Calibration Analysis" HTML section.

    Computes Brier score and log loss KPIs and renders a reliability diagram
    of the time-series entry mid spread (_entry_mid_spread) against the rate
    the pairs settled A = NO, B = YES, per bin (_reliability); a selection
    without a time-series trade shows "—" cards and an empty diagram.

    Args:
        trades (list[BacktestTrade]): Completed backtest trades with entry prices
            and settlement outcomes.

    Returns:
        str: Self-contained HTML section string with KPIs and calibration curve.
            With no trades it shows a "No trades." line, its (empty) body
            rendered but hidden for the page's filter script
            (_filterable_body).
    """
    rel = _reliability(trades)
    brier, ll = rel["brier"], rel["log_loss"]

    fig_cal = go.Figure()
    fig_cal.add_trace(go.Scatter(x=[0, 1], y=[0, 1], name="Perfect calibration",
                                 line={"dash": "dash", "color": "#9E9E9E"}))
    fig_cal.add_trace(go.Scatter(
        x=rel["mean_pred"], y=rel["mean_act"], mode="lines+markers",
        name="Actual", line={"color": _COLORS["strategy"]},
        marker={"size": rel["sizes"]},
        text=rel["texts"], hoverinfo="text+x+y",
    ))
    fig_cal.update_layout(
        title=_calibration_title(brier, ll),
        xaxis_title="Predicted probability: mid spread",
        yaxis_title="Actual rate settled A = NO, B = YES",
        xaxis={"range": [0, 1]}, yaxis={"range": [0, 1]},
    )

    kpis = "".join([
        _kpi("Brier Score", _score_text(brier), "#2196F3", key="brier"),
        _kpi("Log Loss",    _score_text(ll),    "#2196F3", key="log_loss"),
    ])

    return (
        _SECTION_STYLE.format(title="Calibration Analysis")
        + _filterable_body("cal", bool(trades), _CALIBRATION_CAPTION + kpis
                           + _fig_html(fig_cal, div_id="cal-curve"))
    )


# ─── Section 4: Interval Discount (k) Calibration ────────────────────────────

def _deadline_phrasing_html(coverage: OutcomeLabelCoverage | None) -> str:
    """
    Render how this run's eligible markets are worded: cumulative, snapshot, or
    no deadline wording the classifier recognises.

    A time-series pair is only formed between two CUMULATIVE-deadline markets
    ("will X happen BY <date>"), because only there does the earlier deadline's
    event nest inside the later one's. This line is what makes the size of that
    filter visible on the page rather than only in the log.

    DESCRIPTIVE, with no floor and no banner — deliberately unlike the
    outcome-label census above. The cumulative FRACTION has no healthy
    baseline: most Kalshi markets are not deadline markets at all, so any
    threshold would be arbitrary and would fire on every run, training the
    operator to ignore it. The reading that IS actionable needs no threshold —
    zero cumulative markets on a non-empty corpus means this run could not have
    produced a time-series trade whatever else the page says — so that case
    gets its own sentence, but ONLY when the three counts actually add up to
    the corpus (DR-71): a hand-built or stale coverage whose counts don't sum
    to `total` is not a measurement this line can vouch for, so it reports the
    raw counts and says so rather than asserting the verdict.

    The two refusal reasons are reported separately (DR-71), because they are
    refused for different reasons: a snapshot probability need not nest inside
    another's ("after <date>" nests the wrong way; a shared-start "after X and
    before Y" window CAN nest — a known, accepted over-refusal), while
    unrecognised wording is refused because nesting simply cannot be shown.

    Args:
        coverage (backtester.OutcomeLabelCoverage | None): The census carried
            on the sweep. None or an empty corpus renders nothing, because the
            block above has already said why there is nothing to report.

    Returns:
        str: One grey HTML line, or "" when there is no corpus to describe.
    """
    if coverage is None or not coverage.total:
        # The outcome-label block above already states which of these it was;
        # a second "nothing to report" line would only add noise.
        return ""

    total = coverage.total
    cumulative = coverage.cumulative_markets
    snapshot = coverage.snapshot_markets
    unknown = coverage.unknown_deadline_markets
    # The three counts are a fresh census on a genuine run, so they always sum
    # to total — but a hand-built or stale coverage (a test fixture, a carrier
    # from before DR-71) can disagree, and reporting a verdict off numbers that
    # don't even add up would be worse than saying nothing.
    consistent = (cumulative + snapshot + unknown == total)

    body = (
        f"Deadline phrasing: {cumulative:,} of {total:,} eligible markets are "
        f"worded as a cumulative &ldquo;by &lt;date&gt;&rdquo; deadline "
        f"({cumulative / total * 100.0:.2f}%), {snapshot:,} are snapshots "
        f"(&ldquo;on &lt;date&gt;&rdquo;, &ldquo;in &lt;month&gt;&rdquo;, "
        f"&ldquo;after &lt;date&gt;&rdquo;), and {unknown:,} carry no deadline "
        "wording the classifier recognises. "
        "Only a pair of cumulative markets can become a time-series candidate: "
        "snapshot wording is refused because such probabilities need not nest "
        "(&ldquo;after &lt;date&gt;&rdquo; nests the wrong way; shared-start "
        "&ldquo;after X and before Y&rdquo; windows can nest and are a known "
        "over-refusal), and unrecognised wording because nesting cannot be "
        "shown."
    )
    if cumulative == 0 and consistent:
        body += (
            " <strong>No eligible market was read as cumulative, so this run "
            "could not have produced a time-series trade at all.</strong>"
        )
    if not consistent:
        body += " (counts do not sum to the corpus — not a verdict)"
    return (
        "<p style='font-family:sans-serif;font-size:13px;color:#616161;'>"
        f"{body}</p>"
    )


def _label_coverage_html(coverage: OutcomeLabelCoverage | None) -> str:
    """
    Render the outcome-label census as a line, or as a banner when it is low.

    The figure this prints is the one backtester's outcome-label census
    already logged (backtester._report_outcome_label_coverage(), which
    _log_outcome_label_coverage() and _prepare_candidates both report through)
    — the SAME measurement from the same single pass over the same corpus,
    carried through BacktestSweep.label_coverage — so the page and
    the log can never report two different numbers. The below-floor verdict is
    likewise the carried one, never re-derived here: the constant is imported
    only to PRINT where the floor sits.

    Rendered even when coverage is healthy (DR-66b). Absence of a warning must
    not be the only signal a run was clean, because that is indistinguishable
    from the check not existing — which is precisely the silence DR-66 closed
    on the log side.

    The population is the run's ELIGIBLE-MARKET CORPUS, not the far smaller
    subset the empirical k-hat is measured over, so every string here is
    phrased over "eligible markets" and never over "the pairs behind k̂". The
    one claim that legitimately spans both populations is the banner's
    consequence sentence, which says what a strike-blind corpus does to the
    cards beside it.

    Every number is this run's own count, its own percentage, or the
    configured floor — no measurement from another run is baked in (TS-07) —
    and the text is static prose besides, with no Kalshi-controlled free text,
    so it needs no html.escape (unlike _crow's bucket label).

    Args:
        coverage (backtester.OutcomeLabelCoverage | None): The census carried
            on the sweep. None means no census was taken (the Monday
            feasibility short-circuit skipped the fetch, or the sweep was hand
            built), which is rendered as "not measured" rather than as either
            healthy or low coverage.

    Returns:
        str: One HTML block — a red banner when the census fell below the
            floor, otherwise a single grey line. Never the empty string, so the
            section always says something about this run's corpus.
    """
    if coverage is None:
        return ("<p style='font-family:sans-serif;font-size:13px;color:#616161;'>"
                "Outcome-label coverage was not measured for this run.</p>")

    if not coverage.total:
        return ("<p style='font-family:sans-serif;font-size:13px;color:#616161;'>"
                "Outcome-label coverage: no eligible markets to census.</p>")

    # Both fractions are non-None whenever total is non-zero (the carrier's own
    # contract), so these format calls are safe and no "None%" can render.
    subtitle_pct = coverage.subtitle_fraction * 100.0
    event_pct = coverage.event_title_fraction * 100.0
    figures = (
        f"subtitle on {coverage.with_subtitle:,} of {coverage.total:,} "
        f"eligible markets ({subtitle_pct:.2f}%), event_title on "
        f"{coverage.with_event_title:,} ({event_pct:.2f}%)"
    )

    if not coverage.below_floor:
        # The floor applies to SUBTITLE coverage alone, and the event_title
        # figure beside it is not merely uninformative — it runs the WRONG WAY.
        # Measured full-file on the two assembled caches: 12.11% event_title on
        # the label-BLIND 2026-05-01 corpus against 2.87% on the healthy
        # 2026-09-07 one, because event titles are resolved separately by
        # historical._load_or_build_event_titles under a capped per-ticker
        # fallback over an overwhelmingly MVE corpus. So a reader who takes the
        # lower number as the worse one reads a clean run as broken and a
        # broken run as clean. config.py records why it never escalates; that
        # comment reaches a codebase reader, and this clause reaches the
        # operator this page exists for.
        return ("<p style='font-family:sans-serif;font-size:13px;color:#616161;'>"
                f"Outcome-label coverage: {figures}. The floor applies to "
                "subtitle coverage only — near-zero event_title coverage is "
                "normal on an MVE-heavy corpus, does not escalate, and is not "
                "a health signal in either direction.</p>")

    # Below the floor: the same consequence and remedy the WARNING carries,
    # placed where a reader of the k-hat card cannot miss it.
    return (
        "<div style=\"font-family:sans-serif;font-size:14px;color:#B71C1C;"
        "background:#FFEBEE; border-left:6px solid #F44336; border-radius:6px;"
        "padding:14px 18px; margin:16px 0;\">"
        f"<b>Outcome-label coverage is {subtitle_pct:.2f}%, below the "
        f"{BACKTEST_OUTCOME_LABEL_WARN_FRACTION * 100.0:.2f}% floor</b> "
        f"({figures}). Most eligible markets carry no subtitle, so the "
        "time-series grouping key fell back to the bare normalized title — the "
        "strike-blind grouping the live scanner no longer uses. The pairs behind the "
        "k&#770; below, the per-k table and every other strategy-derived "
        "section of this page (the &#94;GSPC benchmark trace, having no pair "
        "population behind it, is unaffected) "
        "were therefore formed from a different pair population than the "
        "shipped scanner would produce: treat this run's potential-pair "
        "counts, trades, returns and empirical k&#770; as describing a "
        "different strategy. "
        "<b>Remedy:</b> delete <code>backtest_cache/archive_days/</code> and "
        "<code>backtest_cache/live_days/</code>, then re-run with "
        # Names BOTH assembled-cache spellings (the streamed .jsonl.gz SS-1
        # writes and any legacy .json beside it), in step with the WARNING
        # backtester._report_outcome_label_coverage logs for the same verdict.
        "<code>--no-cache</code> (equivalently, also delete the assembled "
        "<code>backtest_cache/settled_markets_*.jsonl.gz</code> and any legacy "
        "<code>settled_markets_*.json</code>); "
        "<code>--no-cache</code> ALONE does not refresh the day slices, which "
        "are reused unconditionally."
        "</div>"
    )


# The interval-discount section's words, as templates Python fills for every
# (k, size cap) the page offers (_kd_assemble) — the page's script draws the
# titles Python filled and composes none of its own. {k} is a _k_text ("k =
# 0.75"), {cap} a _cap_text ("20% cap per trade"). "no_bar" and "failed" are
# the grey lines a section that cannot follow the filter bar shows instead.
_KD_TEXT = {
    "title": "Equity Curve at interval discount {k}, {cap}",
    "missing": "Equity Curve at interval discount {k}, {cap}: not simulated by this run",
    "no_bar": ("The k and size-cap selection needs the page's filter bar, which could not "
               "be built for this run."),
    "failed": ("This section could not follow the filter bar's k and size cap for this run "
               "(the log names the error): it shows the run's own k and size cap."),
}

# The grey caption under the interval-discount section's calibration table:
# what its "Mean implied gap" column holds — the mid spread, the quantity the
# forecast's k multiplies, so the table's k-hat compares with k directly
_KD_GAP_CAPTION = (
    "<p style='font-family:sans-serif;font-size:13px;color:#616161;'>"
    "k&#770; = realised in-between rate ÷ mean implied gap, where a pair's implied "
    "gap is its mid spread (B's midpoint minus A's).</p>")

# What live trading reads for k and for the tier floors, as the page's captions
# name it: the saved live defaults, which a main.py flag overrides for one run
_LIVE_K_READ = ("the saved live defaults' k (main.py --interval-discount overrides it for "
                "one run)")
_LIVE_TIER_FLOORS_READ = ("the saved live defaults' tier floors (main.py --tier-floors / "
                          "--no-tier-floors overrides them for one run)")

# The k-hat and forecast-score cards' caption, under the Portfolio Performance
# cards (_section_performance's extra_kpis): what the four figures are, and
# that they follow the filter bar.
_KHAT_CARDS_CAPTION = (
    "<p style='font-family:sans-serif;font-size:13px;color:#616161;'>"
    "Empirical k&#770; = realised in-between rate ÷ mean market-implied gap at the midpoints "
    "(a market's midpoint is halfway between its YES ask and its YES bid), "
    "over every time-series candidate entry at the spread band shown, for what the filter "
    "bar shows (the categories and tags it does not exclude, pooled) — "
    "measured before the Kelly gate, so it depends on neither k nor the "
    "size cap. k&#770; − k is that figure minus the k shown: positive means the in-between "
    "outcome landed more often than the sizer assumed, i.e. it sized too big. The Empirical "
    "k&#770; section below breaks the same figure down by category, tag and spread band. "
    f"The small line under Empirical k&#770; is its {KHAT_CONFIDENCE_LEVEL * 100:g}% "
    "confidence interval, counting each event once (— when there is no k&#770;, fewer than "
    "two events, or none settled in between). "
    "The Brier score and the log loss score the forecast itself, candidate by candidate, "
    "over the same entries: each candidate's forecast chance of settling in between "
    "(k × its mid spread, at the k shown) against whether it did. The Brier score is the "
    "mean squared miss and the log loss punishes a confident miss far more; lower is "
    "better for both. k&#770; − k can be zero while the forecast is wrong pair by pair, "
    "too high on some and too low on others; these two scores show that. They differ "
    "from the Calibration Analysis section's Brier score and log loss, which score the "
    "mid spread itself (no k) on the trades made. "
    f"Recommendation only: live sizing reads {_LIVE_K_READ}.</p>")


def _khat_delta_value(khat: float | None, k: float | None) -> float | None:
    """
    The "k̂ − k" figure as a number, rounded to the three decimals shown.

    The one arithmetic behind every k-hat − k on the page: _khat_delta formats
    it for the KPI cards and the k-hat breakdown, and the scenario explorer's
    "k̂ − k" heatmap metric shows it as a cell value (its hover prints the same
    three decimals), so a card and a heatmap cell of one band and k can never
    differ by a rounding.

    Args:
        khat (float | None): The empirical k-hat; None when not measurable.
        k (float | None): The interval discount compared with; None when not
            recorded.

    Returns:
        float | None: round(khat - k, 3), a rounded -0.0 folded to 0.0; None
            when either value is unknown.
    """
    if khat is None or k is None:
        return None
    # round() and "{:.3f}" round the same binary value the same way, so the
    # figure is what the unrounded difference printed, bar the sign of zero:
    # a -0.0 is folded to 0.0, never printed "-0.000"
    return round(khat - k, 3) or 0.0


# The colours of a "k̂ − k" figure: red above zero (the sizer sized too big),
# green at or below it. _khat_delta colours every such figure Python formats,
# and the page's filter script the one it works out for a mix (the base
# block's "mix" carries them).
_KHAT_DELTA_COLORS = ("#F44336", "#4CAF50")


def _khat_delta(khat: float | None, k: float | None) -> tuple[str, str]:
    """
    Format an empirical k-hat against a k, as a KPI card's value and colour.

    The one definition of the "k̂ − k" figure on the page: the
    interval-discount section's card (_kd_assemble), the performance
    section's card (_khat_kpis) and every group of the k-hat breakdown the
    filter script reads it from (_khat_band's "delta") all go through here,
    and its number is _khat_delta_value's — the scenario explorer's k-hat − k
    heatmap cells' too — so no two can round or colour it differently.

    p = 1 − k·(the mid spread), so a LARGER k is the more conservative belief: a
    k-hat above k means the in-between cell landed more often than the sizer
    assumed — it sized too big — which is red; zero or below is green. Both
    are fractions of the mid spread: k-hat is the realised in-between rate
    divided by it (backtester._interval_calibration) and the sizer's k
    multiplies it, so the two compare directly.

    The difference is rounded to the three decimals shown BEFORE its sign
    and colour are read, so the text and the colour always describe the same
    number: an unrounded difference a float's width below zero printed
    "-0.000", and one a hair above it a red "+0.000" (sized too big, for a
    difference shown as zero).

    Args:
        khat (float | None): The empirical k-hat; None when not measurable.
        k (float | None): The interval discount compared with; None when not
            recorded.

    Returns:
        tuple[str, str]: ("+0.125", red) / ("-0.150", green) — three decimals,
            signed, a difference that rounds to zero reading "+0.000" in
            green — or ("—", the default KPI colour) when either value is
            unknown.
    """
    delta = _khat_delta_value(khat, k)
    if delta is None:
        return "—", _KPI_DEFAULT_COLOR
    return f"{delta:+.3f}", (_KHAT_DELTA_COLORS[0] if delta > 0 else _KHAT_DELTA_COLORS[1])


def _khat_card_color(tainted: bool) -> str:
    """
    The colour of a known empirical k-hat on a KPI card.

    Args:
        tainted (bool): Whether the run's outcome-label census fell below
            its floor (the carried OutcomeLabelCoverage.below_floor): the
            k-hat then describes a strike-blind pair population.

    Returns:
        str: The warning red when tainted, else the strategy blue.
    """
    return "#F44336" if tainted else "#2196F3"


def _coverage_tainted(sweep: BacktestSweep | None) -> bool:
    """
    Whether the run's outcome-label census fell below its floor.

    The carried verdict (OutcomeLabelCoverage.below_floor), never re-derived,
    so the page's caveats and the backtest log's WARNING fire on one
    condition.

    Args:
        sweep (BacktestSweep | None): The run's sweep, or None.

    Returns:
        bool: True only when the sweep carries a census that is below the
            floor; False with no sweep or no census.
    """
    coverage = None if sweep is None else sweep.label_coverage
    return coverage is not None and coverage.below_floor


def _pooled_k(sweep: BacktestSweep | None) -> float | None:
    """
    The pooled empirical k-hat the interval-discount section reports.

    Args:
        sweep (BacktestSweep | None): The run's sweep, or None.

    Returns:
        float | None: sweep.calibration's pooled k-hat; None with no sweep,
            no calibration, or a pooled row whose k-hat is undefined.
    """
    if sweep is None or sweep.calibration is None:
        return None
    return sweep.calibration.pooled.empirical_k


def _kd_k_text(k: float | None) -> str:
    """
    The "k selected" card's value for one k.

    Args:
        k (float | None): A resolved interval discount, or None.

    Returns:
        str: Three decimals ("0.750"), printed exactly when three decimals
            would read two different ks alike (backtester._exact_label, the
            injective formatter the completion lines use); "not recorded"
            for None.
    """
    # backtester's injective formatter: an off-grid override beside a grid
    # member (0.7501 by 0.750) never reads as that member on the card
    return "not recorded" if k is None else _exact_label(k, ".3f")


def _kd_cells(point: SweepPoint, is_primary: bool, *,
              risk_free: RiskFreeRates | None = None) -> list[str]:
    """
    One row of the interval-discount section's per-k table, as its cells.

    Computes total return, max drawdown and Sharpe from the point's OWN
    equity curve, using this module's existing helpers exactly as
    _section_performance calls them (_max_drawdown needs the date axis and
    returns a (drawdown, trough_date) pair, not a scalar). The return base
    is the curve's opening value, which is always the run's initial balance:
    _build_equity_curve opens every curve one day before start_date, before
    any trade can have entered.

    The one formatting of these figures: the section's Python table renders
    these cells (_kd_row_html), and the base block ships them for the page's
    script, which writes them as they are (textContent), so the two can
    never round a figure differently.

    Args:
        point (backtester.SweepPoint): One simulated interval discount at
            one size cap.
        is_primary (bool): True for the run's own k — its label is marked
            " (primary)".
        risk_free (RiskFreeRates | None): Keyword-only. The rates the Sharpe
            cell subtracts, on the point's own open capital (_rf_hurdle). None
            (default) subtracts nothing.

    Returns:
        list[str]: The k label (_k_label), the trade count, total return,
            final balance, max drawdown and Sharpe — the last four "—" when
            the point's equity curve is empty.
    """
    eq = point.equity_df
    label = _k_label(point.k) + (" (primary)" if is_primary else "")
    trades = str(len(point.trades))
    if eq is None or eq.empty:
        # Four unmeasurable cells: return, final balance, drawdown, Sharpe.
        return [label, trades, "—", "—", "—", "—"]
    # iloc[0] is the curve's leading pre-start_date row, i.e. the untouched
    # initial balance — the same base _section_performance divides by — so
    # this row's total return and the performance card's agree exactly. It
    # used to be the post-outflow balance whenever a trade entered on
    # start_date, which reported one run two ways on one page (DR-03).
    opening = float(eq["portfolio_value"].iloc[0])
    final = float(eq["portfolio_value"].iloc[-1])
    total_return = (final - opening) / opening if opening else 0.0
    # Same call shape as _section_performance: the date axis is what makes
    # the trough label a calendar date, and the result is a 2-tuple.
    max_dd, _ = _max_drawdown(eq["portfolio_value"].set_axis(eq["date"]))
    # A one-row curve has no pct_change to speak of; _sharpe returns 0.0 on
    # a curve that never moves, so no extra guard is needed here.
    sharpe = (_sharpe(eq["daily_return"], rf=_rf_hurdle(risk_free, eq, point.trades))
              if "daily_return" in eq else 0.0)
    return [label, trades, f"{total_return:+.1%}", f"${final:,.2f}", f"{max_dd:.1%}",
            f"{sharpe:.2f}"]


def _kd_row_html(cells: list[str], bold: bool) -> str:
    """
    Render one per-k table row from its cells (_kd_cells).

    Args:
        cells (list[str]): The row's cells.
        bold (bool): Whether the row is the k shown — its label bold.

    Returns:
        str: A <tr> whose label cell is bold (700) or not (400) — the row the
            page's script builds for the same cells (kdRow).
    """
    weight = "700" if bold else "400"
    label, *rest = cells
    return ("<tr style='border-bottom:1px solid #E0E0E0'>"
            f"<td style='padding:6px 16px; font-weight:{weight}'>{html.escape(label)}</td>"
            + "".join(f"<td style='padding:6px 16px;'>{html.escape(c)}</td>" for c in rest)
            + "</tr>")


def _kd_curve(point: SweepPoint, axis: pd.DatetimeIndex) -> list[list]:
    """
    One point's equity curve on a date axis, as change points.

    Args:
        point (backtester.SweepPoint): A simulated point.
        axis (pd.DatetimeIndex): The axis to place it on.

    Returns:
        list[list]: _sparse_on_axis's [[axis index, dollars], ...].
    """
    eq = point.equity_df
    return _sparse_on_axis(list(eq["date"]), eq["portfolio_value"], axis, 2)


def _expand_sparse(sparse: list[list], n: int) -> list:
    """
    A change-point series back onto every date of an n-date axis.

    Python's copy of the filter script's expand(): each value holds until
    the next change point. The interval-discount section draws its curve
    through it, so the chart Python draws and the one the script redraws for
    the same scenario hold the same values.

    Args:
        sparse (list[list]): [[axis index, value], ...] ascending
            (_sparse_on_axis).
        n (int): The axis length.

    Returns:
        list: n values.
    """
    out, j, cur = [], 0, None
    for i in range(n):
        while j < len(sparse) and sparse[j][0] <= i:
            cur = sparse[j][1]
            j += 1
        out.append(cur)
    return out


def _kd_assemble(ks: tuple, caps: tuple, primary: tuple[int, int], rows: list,
                 curves: list, axis: pd.DatetimeIndex, pooled_k: float | None) -> dict:
    """
    Assemble the interval-discount section's data for every (k, size cap).

    Built once for the section's own render and, when it comes from the
    filter's walk (_KdVisitor), shipped in the base block for the page's
    script (without "dates", which the base block already carries as the
    page's axis) — so the section Python renders and the one the script
    redraws for the same k and cap are the same.

    Args:
        ks (tuple): The interval discounts, by k index.
        caps (tuple): The per-trade size caps, by cap index (None when not
            recorded).
        primary (tuple[int, int]): The run's own (k index, cap index).
        rows (list): rows[cap][k] -> _kd_cells, or None for a (k, cap) the
            run never simulated at the primary band.
        curves (list): curves[k][cap] -> _kd_curve, or None likewise.
        axis (pd.DatetimeIndex): The dates the curves were placed on.
        pooled_k (float | None): The pooled empirical k-hat the section
            compares every k with.

    Returns:
        dict: "dates" (ISO), "primary" ([k, cap]), "k_text" (_kd_k_text per
            k), "delta" ([text, colour] per k — _khat_delta of pooled_k),
            "rows", "curves" and "titles" (titles[cap][k], the chart's title
            — _KD_TEXT's "title", or its "missing" for a (k, cap) never
            simulated).
    """
    titles = [[(_KD_TEXT["title"] if curves[ki][ci] is not None else _KD_TEXT["missing"])
               .format(k=_k_text(k), cap=_cap_text(cap))
               for ki, k in enumerate(ks)] for ci, cap in enumerate(caps)]
    return {
        "dates": [d.date().isoformat() for d in axis],
        "primary": list(primary),
        "k_text": [_kd_k_text(k) for k in ks],
        "delta": [list(_khat_delta(pooled_k, k)) for k in ks],
        "rows": rows,
        "curves": curves,
        "titles": titles,
    }


def _kd_from_points(sweep: BacktestSweep, *,
                    risk_free: RiskFreeRates | None = None) -> dict:
    """
    The interval-discount section's data from a sweep's own points alone.

    The section's static form — the golden's direct call, a run whose
    filter bar could not be built, and one whose section data could not be
    (_KdVisitor failed) — at the primary point's size cap, one row per point of
    sweep.points in their order. The primary is matched by identity: points
    always holds it as the SAME object (BacktestSweep), but a hand-built
    sweep may hold an equal copy, so it falls back to matching on k, and to
    the first point if even that fails. Each point's figures are computed
    once (one _sharpe call per point).

    Args:
        sweep (BacktestSweep): A sweep with at least one point.
        risk_free (RiskFreeRates | None): Keyword-only. The rates each row's
            Sharpe subtracts (_kd_cells). None (default) subtracts nothing.

    Returns:
        dict: _kd_assemble's data over (the points' ks) x (the primary's
            cap), on the primary point's own dates.
    """
    points = sweep.points
    primary_idx = next(
        (i for i, pt in enumerate(points)
         if pt is sweep.primary or pt.k == sweep.primary.k),
        0,
    )
    eq = points[primary_idx].equity_df
    axis = pd.DatetimeIndex(pd.to_datetime(list(eq["date"]) if eq is not None else []))
    rows = [[_kd_cells(pt, i == primary_idx, risk_free=risk_free)
             for i, pt in enumerate(points)]]
    curves = [[_kd_curve(pt, axis)] for pt in points]
    return _kd_assemble(tuple(pt.k for pt in points), (sweep.primary.size_cap,),
                        (primary_idx, 0), rows, curves, axis, _pooled_k(sweep))


def _section_interval_discount(
    sweep: BacktestSweep | None,
    kd: dict | None = None,
    *,
    bar: bool = True,
    kd_failed: bool = False,
    risk_free: RiskFreeRates | None = None,
) -> str:
    """
    Build the "Interval Discount (k) Calibration" HTML section.

    Reports how the hand-set time-series interval discount k compares with what
    the replayed history actually did, and shows the run at the primary spread
    band at the k and per-trade size cap the page-wide filter bar shows. Four
    parts:

      0. The outcome-label coverage of the run's eligible-market corpus — a
         grey line when healthy, and a red banner ABOVE the KPI cards when it
         fell below config.BACKTEST_OUTCOME_LABEL_WARN_FRACTION (DR-66b). The
         k-hat beside it is a recommendation for the real-money constant
         TIME_SERIES_INTERVAL_PROB_DISCOUNT, and a label-less cache makes it
         describe a strategy the shipped scanner does not implement; the
         backtest log has warned about that since DR-66 while this page said
         nothing at all. The banner sits with the cards, and the k-hat card is
         recoloured and its label suffixed, so the caveat travels with the
         number even in a screenshot of the cards alone.
      1. KPI cards — the k selected ("k selected", id kpi-kd_k: the run's own
         as rendered, the filter bar's k once one is chosen), the pooled
         empirical k-hat (the primary band's; it depends on neither k nor the
         size cap), and their delta ("k̂ − k (primary band, pooled)", id
         kpi-kd_delta, _khat_delta).
      2. The calibration table — one row per deadline-gap bucket plus the
         pooled row, showing n, the realised in-between rate, the mean
         market-implied gap at the midpoints (the mean mid spread), and that
         bucket's k-hat — with a grey caption under it saying k-hat is the
         realised in-between rate divided by that mean (_KD_GAP_CAPTION).
      3. ONE equity curve (div id "kd-equity"), at the k and size cap shown,
         followed by a table of each k's trade count, total return, final
         balance, max drawdown and Sharpe at that size cap (tbody "kd-rows",
         _kd_cells), the k shown in bold and the run's own marked
         " (primary)". There is no selector here any more: the section used
         to carry a native Plotly `updatemenus` dropdown over one trace per
         swept k, and the page-wide filter bar's k select replaces it — the
         filter script redraws the curve, the table and the two cards for the
         bar's k and size cap from `kd` (renderKd). The bar's band, category
         and tag never reach this section.

    Deliberately named for the interval discount rather than "calibration"
    alone: _section_calibration already exists and calibrates the TRADED
    time-series pairs' entry spreads (Brier / log loss and a reliability
    diagram), which is a different population: k-hat pools every candidate
    entry, before the Kelly gate.

    Takes the BacktestSweep whole rather than its parts — it already carries
    .calibration, .points, .primary.k and .label_coverage, and passing those
    separately would create copies that could disagree with each other. That
    is why carrying the census needed no signature change here.

    Args:
        sweep (BacktestSweep | None): The sweep payload from
            backtester.run_backtest_sweep(). None (or a sweep with no points)
            renders the same short placeholder every other builder emits for
            empty input — the case where the caller ran the plain
            run_backtest() path and has no sweep to show.
        kd (dict | None): The section's data for every k and size cap the
            filter bar offers, at the primary band (_KdVisitor.payload, with
            its "dates", which the section draws its curve on — the base
            block ships the same data as "kd" without them). None (default)
            builds it from sweep.points at the primary point's size cap
            (_kd_from_points) — the golden's call, and generate_dashboard's
            when the bar or the section's data could not be built.
        bar (bool): Keyword-only. False when the page's filter bar could not
            be built: the section then renders the primary scenario from
            sweep.points, ignoring kd, with one grey line saying the k and
            size-cap selection needs the bar (_KD_TEXT["no_bar"]).
        kd_failed (bool): Keyword-only. True when the bar was built but this
            section's data could not be (_KdVisitor failed): the section
            renders statically from sweep.points and says so
            (_KD_TEXT["failed"]), so the bar's k select visibly does not move
            it rather than silently.
        risk_free (RiskFreeRates | None): Keyword-only. The rates the static
            form's Sharpe column subtracts (_kd_from_points); a kd from the
            walk already carries them. None (default) subtracts nothing.

    Returns:
        str: Self-contained HTML section string.
    """
    if sweep is None or not sweep.points:
        return (_SECTION_STYLE.format(title="Interval Discount (k) Calibration")
                + "<p>No interval-discount sweep for this run.</p>")

    notice_style = "font-family:sans-serif;font-size:13px;color:#616161;"
    notice = ""
    if not bar:
        notice = f"<p style='{notice_style}'>{html.escape(_KD_TEXT['no_bar'])}</p>"
    elif kd_failed:
        notice = f"<p style='{notice_style}'>{html.escape(_KD_TEXT['failed'])}</p>"
    if kd is None or not bar:
        # The static form: the sweep's own points, at the run's own cap
        kd = _kd_from_points(sweep, risk_free=risk_free)
    pk, pc = kd["primary"]
    cal = sweep.calibration
    # The outcome-label census, carried k-independently on the sweep exactly as
    # the calibration is. None means no census was taken, not healthy coverage.
    coverage = sweep.label_coverage
    coverage_html = _label_coverage_html(coverage) + _deadline_phrasing_html(coverage)
    # One verdict, read off the carrier rather than re-derived from the
    # constant, so this page and the backtest log fire on the same condition.
    tainted = _coverage_tainted(sweep)

    # ── KPI cards ────────────────────────────────────────────────────────────
    pooled_k = _pooled_k(sweep)
    # The k shown, labelled for the page, not for config.py: the run's own
    # as rendered (on an --interval-discount run the override, which config.py
    # never receives), the filter bar's k once one is chosen. Keyed, so the
    # filter script rewrites it (renderKd).
    kpi_parts = [_kpi("k selected", kd["k_text"][pk], "#2196F3", key="kd_k")]
    # On a label-less corpus the k-hat is arithmetically correct for the pairs
    # it was handed and those are not the pairs the shipped scanner forms, so
    # the card itself carries the caveat: a reader who screenshots the cards,
    # or who reads only the number, must not see a bare recommendation. The
    # label is SUFFIXED, never replaced — "Pooled empirical k̂" stays intact.
    khat_label = "Pooled empirical k̂" + (" (see caveat above)" if tainted else "")
    if pooled_k is None:
        kpi_parts.append(_kpi(khat_label, "—"))
    else:
        kpi_parts.append(_kpi(khat_label, f"{pooled_k:.3f}", _khat_card_color(tainted)))
    # _khat_delta's text and colour (red when k-hat is above the k shown: the
    # sizer sized too big), for the k shown — the filter script rewrites both
    delta_text, delta_color = kd["delta"][pk]
    kpi_parts.append(_kpi("k̂ − k (primary band, pooled)", delta_text, delta_color,
                          key="kd_delta"))
    kpis = "".join(kpi_parts)

    # ── Calibration table ────────────────────────────────────────────────────
    if cal is None:
        cal_table = ("<p style='font-family:sans-serif;font-size:14px;color:#616161;'>"
                     "No time-series candidate was measurable in this window, so there "
                     "is no empirical k̂ to report.</p>")
    else:
        def _crow(b) -> str:
            """
            Render one HTML table row for an IntervalCalibrationBucket.

            Args:
                b (backtester.IntervalCalibrationBucket): Bucket to display.

            Returns:
                str: An HTML <tr>...</tr> string with the bucket label, its
                    price tier ("-" for the pooled row, which spans every
                    band), candidate count, realised in-between rate, mean
                    market-implied gap, and empirical k-hat ("-" when it could
                    not be computed).
            """
            # label is the only free-text field rendered here; escape it the
            # same way _trow escapes a Kalshi-controlled market title, so no
            # future producer of a bucket can inject markup into the page.
            safe_label = html.escape(b.label)
            # tier <= 0 marks the pooled row: it spans every band and so has no
            # single tier (backtester.IntervalCalibrationBucket.tier).
            tier_txt = "-" if b.tier <= 0 else f"{b.tier:.2f}"
            k_txt = "-" if b.empirical_k is None else f"{b.empirical_k:.3f}"
            return (f"<tr style='border-bottom:1px solid #E0E0E0'>"
                    f"<td style='padding:6px 16px;'>{safe_label}</td>"
                    f"<td style='padding:6px 16px;'>{tier_txt}</td>"
                    f"<td style='padding:6px 16px;'>{b.n}</td>"
                    f"<td style='padding:6px 16px;'>{b.realised_rate:.4f}</td>"
                    f"<td style='padding:6px 16px;'>{b.mean_implied:.4f}</td>"
                    f"<td style='padding:6px 16px;'>{k_txt}</td>"
                    f"</tr>")

        cal_table = """
<table style="font-family:sans-serif;font-size:14px;border-collapse:collapse;
              margin:16px 0; width:auto;">
<tr style="background:#E3F2FD; font-weight:bold;">
  <th style="padding:8px 16px;">Gap bucket</th>
  <th style="padding:8px 16px;">Tier</th>
  <th style="padding:8px 16px;">n</th>
  <th style="padding:8px 16px;">Realised in-between rate</th>
  <th style="padding:8px 16px;">Mean implied gap</th>
  <th style="padding:8px 16px;">k&#770;</th>
</tr>
""" + "".join(_crow(b) for b in [*cal.buckets, cal.pooled]) + "</table>"
        # Under the table: what the "Mean implied gap" column is
        cal_table += _KD_GAP_CAPTION

        if cal.excluded_premise_violations:
            # Summary-line idiom, silent at zero — mirrors _log_interval_calibration.
            cal_table += (
                f"<p style='font-family:sans-serif;font-size:13px;color:#616161;'>"
                f"Excluded {cal.excluded_premise_violations} premise violation(s) "
                f"(earlier YES / later NO) from the denominator.</p>"
            )

    cal_table += (
        "<p style='font-family:sans-serif;font-size:13px;color:#616161;'>"
        "Recommendation only — the backtester never writes config.py or the saved "
        f"live defaults, and live sizing reads {_LIVE_K_READ}.</p>"
    )

    # ── The equity curve at the k and cap shown: one trace, no selector ─────
    # Drawn from the same change points the filter script redraws it from
    # (kd's curves, expanded here as expand() does there), so the chart Python
    # renders and the script's redraw of the same scenario hold the same values
    dates = kd["dates"]
    curve = kd["curves"][pk][pc]
    fig = go.Figure(go.Scatter(
        x=dates if curve is not None else [],
        y=_expand_sparse(curve, len(dates)) if curve is not None else [],
        # Named for what it is, not for its k: the script redraws this trace
        # for every other k, and a k in its name would then be wrong
        name="Portfolio value",
        line={"color": _COLORS["strategy"], "width": 2},
    ))
    fig.update_layout(title=kd["titles"][pc][pk],
                      yaxis_title="Portfolio Value ($)", xaxis_title="Date")

    # ── Sweep metrics table at the cap shown ─────────────────────────────────
    rows = "".join(_kd_row_html(cells, ki == pk)
                   for ki, cells in enumerate(kd["rows"][pc]) if cells is not None)
    sweep_table = """
<table style="font-family:sans-serif;font-size:14px;border-collapse:collapse;
              margin:16px 0; width:auto;">
<tr style="background:#E8F5E9; font-weight:bold;">
  <th style="padding:8px 16px;">Interval discount</th>
  <th style="padding:8px 16px;">Trades</th>
  <th style="padding:8px 16px;">Total Return</th>
  <th style="padding:8px 16px;">Final Balance</th>
  <th style="padding:8px 16px;">Max Drawdown</th>
  <th style="padding:8px 16px;">Sharpe</th>
</tr>
<tbody id="kd-rows">""" + rows + "</tbody></table>"

    return (
        _SECTION_STYLE.format(title="Interval Discount (k) Calibration")
        # Above the cards, so the caveat is read before the number it qualifies.
        + coverage_html
        + notice
        + kpis
        + cal_table
        + _fig_html(fig, height=450, div_id="kd-equity")
        + sweep_table
    )


# ─── Section 4b: Empirical k-hat by category, tag and spread band ───────────

# The k-hat chart's "Group by" choices, in menu order: (value, label).
_KHAT_GROUPS = (("category", "Category"), ("tag", "Tag"), ("band", "Spread band"))

# The two deadline-gap tier floors as the page names them ("0.15/0.30"), read
# from config — never a literal — so the page cannot name a tier the backtest
# did not apply: the filter bar's tier-floors-off views (_tier_off_where), the
# k-hat chart's title for them (_KHAT_TEXT) and the scenario explorer's
# tier-off banner (_SCENARIO_TIER_OFF_LEAD) all read it.
_TIER_FLOORS = (f"{_exact_label(MIN_PRICE_DIFF_SHORT_GAP, '.2f')}/"
                f"{_exact_label(MIN_PRICE_DIFF_LONG_GAP, '.2f')}")

# The k-hat chart's words — its title, its "whole population" rows and the
# notice shown when there is nothing to draw — as templates the page's script
# fills too (D.text), like the filter bar's summary line, so the chart Python
# renders and the chart the script redraws for the same view read the same.
_KHAT_TEXT = {
    "khat_title": "Empirical k̂ by {group} — {scope}",
    "khat_group_words": {"category": "category", "tag": "tag", "band": "spread band"},
    "khat_all_categories": "All categories",
    "khat_all_tags": "All tags",
    "khat_all_in": "All {category}",
    "khat_every_category": "all categories",
    # Grouped by spread band with the tier floors off, the title's scope says
    # so (grouped by category or tag, its scope is a tier-off band's own
    # _tier_off_where phrase, which already does)
    "khat_scope_tier_off": f"{{scope}}, with the {_TIER_FLOORS} tier floors off",
    "khat_none": ("No time-series candidate entry counts toward k̂ for this selection: "
                  "none was entered at this band, or every one settled in the excluded "
                  "earlier-YES / later-NO cell. With same-event ladders off, a run can form "
                  "none at all."),
    # No calibration behind the band: either the run measured none there
    # (backtester._interval_calibration returns None when no time-series
    # candidate entry at the band had a readable settlement), or the page has
    # no sweep to read one from
    "khat_not_recorded": ("k̂ was not recorded for this spread band: the run carries no "
                          "calibration for it — either no time-series candidate entry at the "
                          "band had a readable settlement to measure, or the dashboard was "
                          "built without a sweep (or from a hand-built one)."),
    # The reference line's label: {k} is a _k_label ("k = 0.75"). The line
    # marks the k the page is showing — the run's own on the page as
    # rendered, the filter bar's k after a choice.
    "khat_sized_at": "sized at {k}",
    # The label on a bar: its entries and its distinct events (_khat_bar_text)
    "khat_bar": "n={n} · {events} ev",
    # The line under the "Empirical k̂" card: k-hat's confidence interval
    # (_khat_ci_text), or a dash where there is none
    "khat_ci": f"{KHAT_CONFIDENCE_LEVEL * 100:g}% CI: {{lo}}–{{hi}}",
    "khat_ci_blank": f"{KHAT_CONFIDENCE_LEVEL * 100:g}% CI: —",
}

# The hover text on that line: what the range means, in plain words
_KHAT_CI_TITLE = (
    f"A range built to hold the true k about {KHAT_CONFIDENCE_LEVEL * 100:g} times out of "
    "100 (less often when there are few events). Each event counts once, since the rungs "
    "of one ladder settle together, so few events give a wide range. Shows — when there "
    "are fewer than two events or none settled in between.")

# The k-hat chart's reference line, as drawn: a dashed vertical line and its
# label above the plot, with no x (the k) and no label text — _section_khat
# and the page's script both add those to these same dicts, so the line the
# script redraws for a k is exactly the one Python drew for it.
_KHAT_REF_LINE = {
    "shape": {"type": "line", "yref": "paper", "y0": 0, "y1": 1,
              "line": {"dash": "dash", "color": "#616161"}},
    "annotation": {"y": 1, "yref": "paper", "yanchor": "bottom", "showarrow": False},
}

# The k-hat chart's height: (minimum, pixels per bar, room for the axes) —
# read by _khat_chart_height and, through the payload, by the page's script.
_KHAT_HEIGHT = (300, 26, 120)


def _khat_cells(stat: dict | None) -> list[str]:
    """
    Format one group's k-hat figures as the table's cells.

    The one formatting of these figures on the page: Python's table uses it,
    and the payload ships its output for the page's script, so the two can
    never round one figure differently (JavaScript's toFixed rounds a binary
    tie away from zero where Python rounds it to even).

    Args:
        stat (dict | None): A _khat_stat, or None for a group with none.

    Returns:
        list[str]: Entries, events, realised rate (4 dp), mean implied gap
            (4 dp) and k-hat (3 dp) — "—" wherever a figure is undefined.
    """
    def fmt(value, spec: str) -> str:
        return "—" if value is None else format(value, spec)
    st = stat or {}
    return [fmt(st.get("n"), "d"), fmt(st.get("events"), "d"), fmt(st.get("rate"), ".4f"),
            fmt(st.get("implied"), ".4f"), fmt(st.get("k"), ".3f")]


def _khat_bar_text(stat: dict | None) -> str:
    """
    The label on one k-hat bar: its entries and distinct events.

    Args:
        stat (dict | None): A _khat_stat's figures, or None.

    Returns:
        str: "n=12 · 3 ev" ("?" events when unknown), or "" for no stat.
    """
    if stat is None:
        return ""
    events = "?" if stat["events"] is None else stat["events"]
    return _KHAT_TEXT["khat_bar"].format(n=stat["n"], events=events)


def _khat_finish(stat: dict) -> dict:
    """
    Add a group's rendered forms — its bar label and table cells — to its figures.

    Args:
        stat (dict): "n", "events", "rate", "implied" and "k".

    Returns:
        dict: The same dict, with "text" (_khat_bar_text) and "cells"
            (_khat_cells) added, so both renderers show Python's strings.
    """
    stat["text"] = _khat_bar_text(stat)
    stat["cells"] = _khat_cells(stat)
    return stat


def _khat_t_quantile(df: int) -> float:
    """
    The Student-t quantile a KHAT_CONFIDENCE_LEVEL two-sided interval uses.

    scipy is imported here, when a page is built, rather than at the top of
    the module: the live dashboard imports this module for its Sharpe and
    Sortino and never needs scipy.

    Args:
        df (int): Degrees of freedom (events − 1), at least 1.

    Returns:
        float: t such that a Student-t variable with df degrees of freedom
            lies within ±t with probability KHAT_CONFIDENCE_LEVEL.
    """
    from scipy.stats import t as student_t
    return float(student_t.ppf(0.5 + KHAT_CONFIDENCE_LEVEL / 2, df))


def _khat_cluster_sums(observations) -> list[float]:
    """
    The per-event sums a k-hat confidence interval is built from.

    For each event (market A's event ticker; a missing ticker is one ""
    event, as _khat_stat counts it), Y is its entries that settled in
    between and X the sum of their mid spreads. Returned are ΣY², ΣY·X and
    ΣX² over the events. These add across groups whose events do not
    overlap, which is how the page's script works out the interval for a
    mix of several tags (each event sits in exactly one tag).

    Args:
        observations: backtester.CalibrationObservation records.

    Returns:
        list[float]: [ΣY², ΣY·X, ΣX²] over the events, in the order each
            event first appears.
    """
    per_event: dict[str, list[float]] = {}
    for o in observations:
        event = per_event.setdefault(o.event_ticker, [0.0, 0.0])
        event[0] += 1.0 if o.in_between else 0.0
        event[1] += o.implied
    syy = sxy = sxx = 0.0
    for y, x in per_event.values():
        syy += y * y
        sxy += y * x
        sxx += x * x
    return [syy, sxy, sxx]


def _khat_interval(k: float | None, gaps: float, sums: list[float],
                   events: int | None) -> tuple[float, float] | None:
    """
    The KHAT_CONFIDENCE_LEVEL confidence interval around k-hat, counting each
    event as one piece of evidence.

    k-hat is Y / X: entries that settled in between over the sum of their
    mid spreads. The rungs of one ladder settle together, so they are not
    independent; each event is treated as one cluster. The spread of k-hat
    is then sqrt(G / (G − 1) · Σ (Y_e − k̂·X_e)²) / X over the G events, and
    the interval is k-hat ± the Student-t quantile with G − 1 degrees of
    freedom times that spread, its lower end held at 0. Σ (Y_e − k̂·X_e)² is
    worked out from the three sums of _khat_cluster_sums. When it is 0 — no
    entry settled in between, so k-hat is 0 and every Y_e is 0 — the range
    would have no width, which reads as certainty, so there is no interval.
    The page's script (khatCiText) uses the same formula in the same order,
    from the tag groups' sums added together, so a mix's line can differ
    from Python's only by float rounding at a three-decimal tie, as every
    figure of a mix can.

    Args:
        k (float | None): k-hat, or None when it is not known.
        gaps (float): X, the sum of the mid spreads.
        sums (list[float]): [ΣY², ΣY·X, ΣX²] over the events.
        events (int | None): G, the number of events (None when not known).

    Returns:
        tuple[float, float] | None: (low, high), or None with no k-hat,
            fewer than two events, no positive sum of mid spreads, or a
            Σ (Y_e − k̂·X_e)² that is not above 0 (none settled in between).
    """
    if k is None or events is None or events < 2 or not gaps > 0:
        return None
    syy, sxy, sxx = sums
    spread = max(0.0, syy - 2.0 * k * sxy + k * k * sxx)
    if not spread > 0:
        return None
    half = _khat_t_quantile(events - 1) * (math.sqrt(events / (events - 1) * spread) / gaps)
    return (max(0.0, k - half), k + half)


def _khat_t_table(bands: list) -> list:
    """
    The Student-t quantiles the page's script needs for k-hat intervals.

    A mix of several tags never holds more events than its band's whole
    population, so the table runs up to the most events any band's "all"
    group holds.

    Args:
        bands (list): _khat_band results (None for a band with none).

    Returns:
        list: [None, t(1), t(2), …] — index d is _khat_t_quantile(d) — up
            to one less than the largest event count; [None] when no band
            has two events.
    """
    most = max((b["groups"]["all"]["events"] or 0 for b in bands
                if b is not None and b["groups"].get("all")), default=0)
    return [None] + [_khat_t_quantile(df) for df in range(1, most)]


def _khat_ci_text(interval: tuple[float, float] | None) -> str:
    """
    The line under the "Empirical k̂" card, for an interval.

    Args:
        interval (tuple | None): A _khat_interval, or None.

    Returns:
        str: "95% CI: 0.690–1.160" (three decimals, the level from
            KHAT_CONFIDENCE_LEVEL), or "95% CI: —" with no interval.
    """
    if interval is None:
        return _KHAT_TEXT["khat_ci_blank"]
    return _KHAT_TEXT["khat_ci"].format(lo=format(interval[0], ".3f"),
                                        hi=format(interval[1], ".3f"))


def _khat_stat(observations) -> dict:
    """
    Reduce a group of k-hat observations to the figures the chart shows.

    The arithmetic is backtester._calibration_bucket's — the one definition of
    k-hat — so a group holding a band's whole carried population, in its
    carried order, reproduces that band's pooled row exactly.

    Args:
        observations: backtester.CalibrationObservation records, a list or
            the carried tuple itself (the "all" group passes the tuple, so its
            sums run in the pooled row's own order).

    Returns:
        dict: "n" (entries), "events" (distinct market-A event tickers; a
            missing ticker counts as one "" event), "rate" (realised
            in-between rate), "implied" (mean market-implied gap at the
            midpoints, the mean mid spread), "k" (k-hat, None when the
            implied gap is not positive), plus "text"
            and "cells" (_khat_finish). The event count is a better guide
            to how much evidence a bar holds than the entry count — the
            rungs of one ladder share one event and settle together — but it
            is not a count of independent outcomes: one question listed as
            several events (Oct, Nov, Dec) still counts each. Also "ci":
            the line under the "Empirical k̂" card, k-hat's confidence
            interval counting each event once (_khat_interval,
            _khat_ci_text).
    """
    bucket = _calibration_bucket("", 0.0, observations)
    events = len({o.event_ticker for o in observations})
    stat = _khat_finish({"n": bucket.n, "events": events,
                         "rate": bucket.realised_rate, "implied": bucket.mean_implied,
                         "k": bucket.empirical_k})
    gaps = sum(o.implied for o in observations)
    stat["ci"] = _khat_ci_text(_khat_interval(bucket.empirical_k, gaps,
                                              _khat_cluster_sums(observations), events))
    return stat


def _calibration_khat_stat(calibration: IntervalCalibration | None) -> dict | None:
    """
    Reduce a band's whole k-hat population to the figures the page shows.

    The one definition of a band's "whole population" group: _khat_band's
    "all" group, and the k-hat card generate_dashboard renders for the
    primary view (which reads the primary calibration itself, never the
    filter's data, so the card is there even when the bar cannot be built)
    — so the two cannot disagree.

    Args:
        calibration (IntervalCalibration | None): The band's measurement.

    Returns:
        dict | None: None without a calibration. Otherwise _khat_stat of
            the carried observations — the tuple itself, never its groups
            put back together: only it reproduces the pooled row to the last
            bit — or, for a calibration that does not carry its population
            (len(observations) != pooled.n — a hand-built one), its pooled
            row, with "events" None and no confidence interval ("ci" the
            blank line), since there are no events to count.
    """
    if calibration is None:
        return None
    observations = calibration.observations
    if len(observations) != calibration.pooled.n:
        pooled = calibration.pooled
        stat = _khat_finish({"n": pooled.n, "events": None, "rate": pooled.realised_rate,
                             "implied": pooled.mean_implied, "k": pooled.empirical_k})
        stat["ci"] = _khat_ci_text(None)
        return stat
    return _khat_stat(observations)


def _khat_with_deltas(stat: dict, ks) -> dict:
    """
    Add a group's k-hat − k, for every k the page offers, to its figures.

    Args:
        stat (dict): A _khat_stat (its "k" may be None).
        ks: The interval discounts, by the filter bar's k index (None for
            one not recorded).

    Returns:
        dict: The same dict, with "delta": [[text, colour], ...] — one
            _khat_delta per k, so the page's script reads the k shown's
            figure and colour by index and computes none.
    """
    stat["delta"] = [list(_khat_delta(stat["k"], k)) for k in ks]
    return stat


def _carried_observations(calibration: IntervalCalibration | None) -> tuple | None:
    """
    A band's whole k-hat population, when its calibration carries it.

    Args:
        calibration (IntervalCalibration | None): The band's measurement.

    Returns:
        tuple | None: calibration.observations, or None without a
            calibration or for one that does not carry its population
            (len(observations) != pooled.n — a hand-built one), which has
            nothing to score.
    """
    if calibration is None or len(calibration.observations) != calibration.pooled.n:
        return None
    return calibration.observations


def _forecast_score_texts(scores: tuple[float, float] | None) -> list[str]:
    """
    Format a group's Brier score and log loss as the cards show them.

    The one formatting of the two scores on the page: the cards Python
    renders and the figures the page's script writes for every other
    selection (shipped as these strings, or, for a mix of tags, formatted by
    the script's fixed(), which rounds as Python's format does) all read
    four decimals, as _score_text writes the Calibration Analysis section's
    scores.

    Args:
        scores (tuple | None): backtester._forecast_scores' (Brier score,
            log loss), or None when the group has none.

    Returns:
        list[str]: [Brier score, log loss], four decimals each, or the dash
            the k-hat cards show for an unknown figure.
    """
    if scores is None:
        return [_score_text(None)] * 2
    return [_score_text(scores[0]), _score_text(scores[1])]


def _khat_with_scores(stat: dict, observations, ks, *, raw: bool = False) -> dict:
    """
    Add a group's Brier score and log loss, for every k the page offers, to its figures.

    Both score the forecast k × mid spread (backtester._forecast_scores) over
    the same candidates its k-hat is measured on, so, like k-hat − k, they
    change with the k shown.

    Args:
        stat (dict): A _khat_stat.
        observations: The group's backtester.CalibrationObservation records,
            or None when it has none to score (a calibration that does not
            carry its population): every score is then the dash.
        ks: The interval discounts, by the filter bar's k index (None for
            one not recorded).
        raw (bool): Keyword-only. Also add "score_raw": per k, the
            [sum of squared errors, sum of log losses]
            (backtester._forecast_score_sums), or None, which the page's
            script adds up across the tags of a mix and divides by their
            entries. Only the category · tag groups need it.

    Returns:
        dict: The same dict, with "scores": [[Brier score, log loss], ...] —
            one _forecast_score_texts per k.
    """
    if observations is None:
        stat["scores"] = [_forecast_score_texts(None) for _ in ks]
        return stat
    # Score at each k once: the card text and the mix's sums come from it
    sums = [_forecast_score_sums(observations, k) for k in ks]
    stat["scores"] = [_forecast_score_texts(_mean_forecast_scores(s, len(observations)))
                      for s in sums]
    if raw:
        stat["score_raw"] = [None if s is None else list(s) for s in sums]
    return stat


def _khat_kpis(stat: dict | None, ki: int, tainted: bool) -> list[tuple[str, str, str, str]]:
    """
    The Portfolio Performance section's k-hat and forecast-score cards, formatted.

    "Empirical k̂" is the group's k-hat (its table cell, three decimals),
    "k̂ − k (this selection)" its _khat_delta against the k at index ki, and
    "Brier score (k × mid)" and "Log loss (k × mid)" how well the forecast
    k × mid spread at that k scored candidate by candidate
    (_khat_with_scores) — the figures the filter script writes into the same
    cards (renderKhatCards) for every other band, category or tag and k, from
    the same group of the base block's k-hat breakdown. The two scores have
    no good or bad side of zero, so they keep the default colour.

    Args:
        stat (dict | None): A _khat_stat carrying "delta"
            (_khat_with_deltas) and "scores" (_khat_with_scores), or None
            when the selection has no k-hat population (no calibration, or
            no entry in its category or tag).
        ki (int): The index of the k compared with, in stat["delta"].
        tainted (bool): Whether the run's outcome-label census fell below
            its floor (_coverage_tainted): the k-hat card's label is then
            suffixed " (see caveat in Interval Discount)" — suffixed, never
            replaced — and its value recoloured, as the interval-discount
            section's own card is.

    Returns:
        list[tuple[str, str, str, str]]: (key, label, value, colour) for the
            cards "khat", "khat_delta", "khat_brier" and "khat_log_loss" —
            "—" in the default colour for a figure that is not known.
    """
    suffix = " (see caveat in Interval Discount)" if tainted else ""
    known = stat is not None and stat["k"] is not None
    khat_text = stat["cells"][4] if stat is not None else _khat_cells(None)[4]
    khat_color = _khat_card_color(tainted) if known else _KPI_DEFAULT_COLOR
    deltas = stat.get("delta") if stat is not None else None
    delta_text, delta_color = deltas[ki] if deltas else _khat_delta(None, None)
    scores = stat.get("scores") if stat is not None else None
    brier_text, log_text = scores[ki] if scores else _forecast_score_texts(None)
    return [
        ("khat", "Empirical k̂" + suffix, khat_text, khat_color),
        ("khat_delta", "k̂ − k (this selection)", delta_text, delta_color),
        ("khat_brier", "Brier score (k × mid)", brier_text, _KPI_DEFAULT_COLOR),
        ("khat_log_loss", "Log loss (k × mid)", log_text, _KPI_DEFAULT_COLOR),
    ]


def _khat_band(
    calibration: IntervalCalibration | None,
    series_categories: dict[str, tuple[str, tuple[str, ...]]] | None,
    cat_index: dict[str, int],
    sub_index: dict[tuple[str, str], int],
    ks: tuple = (),
) -> dict | None:
    """
    Break one band's k-hat population down by Kalshi category and first tag.

    Observations are filed by _series_labels — the rule trades are filed by
    — on market A's event ticker, which is the leg BacktestTrade.event_ticker
    records, so a category's k-hat and its trades describe the same events.
    Each group is reduced by _khat_stat.

    Args:
        calibration (IntervalCalibration | None): The band's measurement.
        series_categories (dict | None): The series-category map.
        cat_index (dict[str, int]): Category -> its index in the payload.
        sub_index (dict[tuple[str, str], int]): (category, tag) -> its index.
        ks (tuple): The interval discounts the filter bar offers. When given,
            every group also carries "delta" (_khat_with_deltas: its k-hat
            − k per k) and "scores" (_khat_with_scores: its Brier score and
            log loss per k), which the performance section's cards read,
            and each "s<i>" group "score_raw" (the sums a mix of tags is
            pooled from); empty (default) adds nothing.

    Returns:
        dict | None: None when the band has no calibration; otherwise
            "carried" and "groups" (view key -> _khat_stat, keys as the
            filter's: "all", "c<i>", "s<i>"; each "s<i>" group also carries
            "raw": [entries settled in between, sum of implied gaps] and
            "ci_raw" (_khat_cluster_sums of its observations), which the page
            pools for a mix of several tags). A calibration that does not
            carry its population (len(observations) != pooled.n — a
            hand-built one) keeps only "all", taken from its pooled row, with
            "events" None, since there is nothing to break down.
    """
    if calibration is None:
        return None
    observations = calibration.observations
    # The whole population: the same group the primary view's k-hat card shows
    stats = {_ALL_VIEW: _calibration_khat_stat(calibration)}
    carried = len(observations) == calibration.pooled.n
    # Each group's own candidates, which its forecast scores are computed
    # over (the whole population: none to score when it is not carried)
    groups: dict[str, list] = {}
    if carried:
        for o in observations:
            category, tag = _series_labels(o.event_ticker, o.category, series_categories)
            groups.setdefault(f"c{cat_index[category]}", []).append(o)
            groups.setdefault(f"s{sub_index[(category, tag)]}", []).append(o)
        stats.update((key, _khat_stat(members)) for key, members in groups.items())
        for key, members in groups.items():
            if key.startswith("s"):
                # A category · tag group's raw counts, which the page pools
                # for a mix of several: entries that settled in between, and
                # the sum of the implied gaps (k-hat is their ratio)
                stats[key]["raw"] = [sum(1 for o in members if o.in_between),
                                     sum(o.implied for o in members)]
                # And its per-event sums, from which the page works out the
                # mix's confidence interval: each event sits in one tag, so
                # a mix's sums are its tags' sums added
                stats[key]["ci_raw"] = _khat_cluster_sums(members)
    if ks:
        for key, stat in stats.items():
            _khat_with_deltas(stat, ks)
            # A tag group also carries its score sums, which the page adds
            # up for a mix of several tags
            _khat_with_scores(stat, _carried_observations(calibration) if key == _ALL_VIEW
                              else groups[key], ks, raw=key.startswith("s"))
    return {"carried": carried, "groups": stats}


def _khat_chart_height(rows: int) -> int:
    """
    Height of the k-hat bar chart for a number of bars.

    Args:
        rows (int): Bars drawn.

    Returns:
        int: Pixels, from _KHAT_HEIGHT: at least its minimum, and its pixels
            per bar plus room for the axes.
    """
    least, per_row, axes = _KHAT_HEIGHT
    return max(least, per_row * rows + axes)


def _khat_row_html(label: str, stat: dict | None) -> str:
    """
    One row of the k-hat table.

    Args:
        label (str): The group's name (Kalshi-controlled — escaped here).
        stat (dict | None): Its _khat_stat, or None.

    Returns:
        str: A <tr> with the group and its _khat_cells.
    """
    cells = stat["cells"] if stat else _khat_cells(None)
    return ("<tr style='border-bottom:1px solid #E0E0E0'>"
            f"<td style='padding:4px 12px;'>{html.escape(label)}</td>"
            + "".join(f"<td style='padding:4px 12px;'>{c}</td>" for c in cells)
            + "</tr>")


def _khat_customdata(stat: dict | None) -> list[str]:
    """
    One bar's hover figures: the table's own cells, already formatted.

    The hover shows these strings as they are (no Plotly number format), so
    it can never round a figure differently from the table beside it.

    Args:
        stat (dict | None): A _khat_stat, or None.

    Returns:
        list[str]: _khat_cells — entries, events, realised rate, mean
            implied gap, k-hat.
    """
    return stat["cells"] if stat else _khat_cells(None)


def _section_khat(payload: dict | None, k_used: float | None) -> str:
    """
    Build the "Empirical k̂ by Category, Tag and Spread Band" section.

    k-hat is the realised in-between rate divided by the mean market-implied
    gap at the midpoints (the mid spread, which the forecast's k multiplies
    too), over every time-series candidate ENTRY at a band — the
    population backtester._interval_calibration pools (k-independent, before
    the Kelly gate, premise violations excluded), regrouped here. One chart
    and one table, driven by the page-wide filter bar — its band, its Tier
    floors choice (with the tiers off, each band's tier-off calibration, or
    its own where the tiers never bind), the categories and tags it leaves
    out — and a "Group by" <select>: by Category
    shows every category at the selected band, by Tag every tag at the
    selected band (only the one category's, when every other one is left
    out), and by Spread band every band for what the bar shows — the
    grouping's own filter is ignored, and what the bar shows is highlighted.
    Each bar states the entries it pools and the distinct events behind
    them, and a dashed line marks the k the page shows (the run's own here;
    the filter bar's k once one is chosen). Rendered here for the default
    (by category, primary band, no filter, tier floors on); the filter
    script redraws it for every other choice from the same payload. The
    "Group by" <select> sits outside the chart's body, so it stays reachable
    when a selection has nothing to draw. The Portfolio Performance
    section's two k-hat cards (_khat_kpis) show the figure of what the bar
    shows — one category's or one tag's group of the same payload, or the
    tags' groups pooled — with its k-hat − k per k (_khat_band's "delta"),
    so a card and this chart's highlighted bar are one figure grouped by
    spread band always, grouped by category whenever the bar shows one
    whole category, and grouped by tag whenever it shows one tag. With one
    tag shown, grouping by category highlights the tag's category, whose
    figure the cards do not show (the table has no row for the tag at all).

    Args:
        payload (dict | None): _filter_payload's output — the base block: its
            "khat" per band, "bands", "categories", "primary" ([band, k,
            cap] indexes; the band index is read) and "styles" (the bars'
            colours and the reference line, "khat_ref") — or None when it
            could not be built; the section then says so and draws nothing.
        k_used (float | None): The run's interval discount, drawn as the
            reference line; None draws none.

    Returns:
        str: Self-contained HTML section string.
    """
    title = _SECTION_STYLE.format(title="Empirical k̂ by Category, Tag and Spread Band")
    intro = (
        "<p style='font-family:sans-serif;font-size:13px;color:#616161;'>"
        "k&#770; = realised in-between rate ÷ mean market-implied gap at the midpoints, over "
        "every time-series candidate entry at the band — measured before the Kelly gate, "
        "so it covers entries the run never traded, and independent of k; premise "
        "violations (earlier YES, later NO) are excluded. Follows the filter bar above, "
        "its Tier floors choice included: "
        "grouping by category shows every category at the selected band, by tag every "
        "tag (only the shown category's, when every other one is excluded), by spread "
        "band every band for the categories and tags the bar shows — what it shows is "
        "highlighted. The dashed line marks the k the bar shows. The Portfolio "
        "Performance section's k&#770; and k&#770; − k cards show the figure for what "
        "the bar shows, its categories and tags pooled. It equals the highlighted bar "
        "when this chart is grouped by spread band, grouped by category while the bar "
        "shows one whole category, or grouped by tag while it shows one tag; with one "
        "tag shown and this chart grouped by category, the highlighted bar is the tag's "
        "category, whose figure the cards do not show. A bar rests on its entries, but "
        "entries of one event (a ladder's rungs) settle together, so its event count is "
        "the better measure of how much evidence it holds. Recommendation only: live "
        f"sizing reads {_LIVE_K_READ}.</p>"
    )
    notice_style = "font-family:sans-serif;font-size:14px;color:#616161;"
    if payload is None:
        return (title + intro + f'<p style="{notice_style}">This breakdown reads the '
                "page-wide filter's data, which could not be built for this run (the log "
                "names the error).</p>")

    # The primary scenario's band: the k-hat population depends on the band
    # alone, never on k or the size cap
    primary = payload["primary"][0]
    band = payload["khat"][primary]
    rows = []
    if band is not None:
        rows.append((_KHAT_TEXT["khat_all_categories"], band["groups"].get(_ALL_VIEW), "all"))
        rows += [(name, band["groups"][f"c{ci}"], "bar")
                 for ci, name in enumerate(payload["categories"])
                 if f"c{ci}" in band["groups"]]
    has = any(st is not None and st["n"] > 0 for _, st, _ in rows)
    colors = payload["styles"]["khat"]

    fig = go.Figure(go.Bar(
        orientation="h",
        y=[label for label, _, _ in rows],
        x=[None if st is None else st["k"] for _, st, _ in rows],
        text=[_khat_bar_text(st) for _, st, _ in rows],
        # Outside the bar, and never clipped, so a zero or tiny k-hat still
        # shows its entries and events
        textposition="outside",
        cliponaxis=False,
        customdata=[_khat_customdata(st) for _, st, _ in rows],
        # Python's cells, unformatted here: the hover reads as the table does
        hovertemplate=("%{y}<br>k̂=%{customdata[4]}<br>entries=%{customdata[0]}"
                       " · events=%{customdata[1]}<br>realised=%{customdata[2]}"
                       " · implied=%{customdata[3]}<extra></extra>"),
        marker_color=[colors[kind] for _, _, kind in rows],
    ))
    layout = {
        "title": _KHAT_TEXT["khat_title"].format(
            group=_KHAT_TEXT["khat_group_words"]["category"],
            scope=payload["bands"][primary]["where"]),
        "xaxis_title": "Empirical k̂ (realised in-between rate ÷ mean implied gap)",
        # The first row (the whole population) on top, like the table below
        "yaxis": {"autorange": "reversed"},
    }
    if k_used is not None:
        # From the payload's own line (_KHAT_REF_LINE), which the script
        # redraws for every other k: the two can never draw it differently
        ref = payload["styles"]["khat_ref"]
        layout["shapes"] = [{**ref["shape"], "x0": k_used, "x1": k_used}]
        layout["annotations"] = [{**ref["annotation"], "x": k_used,
                                  "text": _KHAT_TEXT["khat_sized_at"].format(
                                      k=_k_label(k_used))}]
    fig.update_layout(**layout)

    group_opts = "".join(f'<option value="{value}">{label}</option>'
                         for value, label in _KHAT_GROUPS)
    # Disabled until the page's script has its data, and never restored by
    # the browser on reload — the same rules as the filter bar's selects
    group_by = (
        "<div style='font-family:sans-serif;font-size:14px;margin:12px 0;'>"
        '<label>Group by: <select id="khat-group" disabled autocomplete="off">'
        f"{group_opts}</select></label></div>"
    )
    body = (
        _fig_html(fig, height=_khat_chart_height(len(rows)), div_id="khat-fig")
        + "<table style='font-family:sans-serif;font-size:13px;border-collapse:collapse;"
          "margin:8px 0 16px;width:auto;'>"
          "<tr style='background:#E3F2FD;font-weight:bold;'>"
          "<th style='padding:6px 12px;'>Group</th><th style='padding:6px 12px;'>Entries</th>"
          "<th style='padding:6px 12px;'>Events</th>"
          "<th style='padding:6px 12px;'>Realised in-between rate</th>"
          "<th style='padding:6px 12px;'>Mean implied gap</th>"
          "<th style='padding:6px 12px;'>k&#770;</th></tr>"
          '<tbody id="khat-rows">'
          + "".join(_khat_row_html(label, st) for label, st, _ in rows)
          + "</tbody></table>"
    )
    notice = _KHAT_TEXT["khat_none"] if band is not None else _KHAT_TEXT["khat_not_recorded"]
    # The body is always rendered — its chart empty when there is nothing to
    # show — so the filter script can reveal it for a view that has entries
    empty_style = notice_style + ("display:none;" if has else "")
    body_style = "" if has else ' style="display:none"'
    return (
        title + intro + group_by
        + f'<p id="khat-empty" style="{empty_style}">{html.escape(notice)}</p>'
        + f'<div id="khat-body"{body_style}>{body}</div>'
    )


# ─── Section 5: Scenario Explorer ────────────────────────────────────────────

# Above this many rows, a scenario's equity curve is embedded at one point per
# calendar week instead of one per day (see _equity_axis). The scenario
# explorer embeds one curve per band x k x size-cap scenario (as change
# points, _explorer_curve), so on a multi-year window the curves, not the
# metrics, are what decides its blocks' size.
_EQUITY_DAILY_MAX_ROWS = 400

# The standalone populations one band x k cell can carry, in the ORDER the
# page's data block indexes them by (it ships this tuple as "populations", and
# the inline script resolves names through it rather than hard-coding
# positions — so this order is an index, not a display order).
_SCENARIO_POPULATIONS = ("all", "ladder", "cross", "time_series")

# The population the heatmap, the fragility banner and the equity curve read:
# every time-series entry (ladders + cross-event) simulated alone, the
# entries the band and k act on. The backtest simulates time-series pairs
# only, so the "all" population holds the same entries; it keeps its own
# labelled KPI row.
_HEADLINE_POPULATION = "time_series"

# Every population's label on the page, spelled once so the KPI rows, the
# banner, the heatmap title and the curve title can never name one
# population two ways.
_POPULATION_LABELS = {
    "time_series": "Time-series (ladders + cross-event)",
    "all": "All trades",
    "ladder": "Ladders (same-event)",
    "cross": "Cross-event",
}

# The scenario explorer's heatmap hovers, one per kind of figure. A percent
# and a Sharpe cell name the trades behind them (customdata: the "trades"
# matrix); a k-hat cell names the entries its band's calibration pooled
# (customdata: "empirical_k_n"). "k̂ − k" is printed to the three decimals its
# cell value was rounded to (_khat_delta_value), so the hover reads exactly
# what the k-hat cards print for that band and k.
_EXPLORER_PCT_HOVER = ("band=%{y}<br>%{x}<br>value=%{z:.2%}<br>trades=%{customdata}"
                       "<extra></extra>")
_EXPLORER_SHARPE_HOVER = ("band=%{y}<br>%{x}<br>Sharpe=%{z:.2f}<br>trades=%{customdata}"
                          "<extra></extra>")
_EXPLORER_COUNT_HOVER = "band=%{y}<br>%{x}<br>trades=%{z}<extra></extra>"
_EXPLORER_KHAT_HOVER = ("band=%{y}<br>k̂=%{z:.3f} (the same at every k)"
                        "<br>entries pooled=%{customdata}<extra></extra>")
_EXPLORER_KHAT_DELTA_HOVER = ("band=%{y}<br>%{x}<br>k̂ − k=%{z:+.3f}"
                              "<br>entries pooled=%{customdata}<extra></extra>")
# The forecast scores' hovers: four decimals, as the cards print them
# (_forecast_score_texts), over the same entries k-hat pools
_EXPLORER_BRIER_HOVER = ("band=%{y}<br>%{x}<br>Brier score=%{z:.4f}"
                         "<br>entries pooled=%{customdata}<extra></extra>")
_EXPLORER_LOG_LOSS_HOVER = ("band=%{y}<br>%{x}<br>log loss=%{z:.4f}"
                            "<br>entries pooled=%{customdata}<extra></extra>")

# The scenario explorer's heatmap metrics, in the order its "Heatmap metric"
# <select> offers them: (matrix key, label, colour scale NAME, centre, hover,
# customdata matrix key). A centre of None lets the scale auto-range (a trade
# count is never negative, so centring it on zero would spend half the scale
# on values that cannot occur); "primary k" centres the k-hat metric on the
# run's own k, so the colour says which side of the discount the sizing
# assumed each band's evidence falls on. Every scale is shipped as the list
# plotly.py coerces the NAME to (_explorer_metric_specs), never as the name:
# plotly.py and plotly.js define "RdBu" in OPPOSITE directions, so a named
# scale switched in the browser would flip the colours. In plotly.py "RdBu"
# runs red (low) to blue (high), which the return metrics use (a loss red);
# "k̂ − k" uses "RdBu_r", so a POSITIVE difference — the in-between cell
# landed more often than the sizer assumed, it sized too big — is red, as on
# the k-hat − k cards (_khat_delta), and "Empirical k̂" uses "RdBu_r" too,
# centred on the run's k, so the one fact both views show (k-hat above k) is
# red in both rather than red in one and blue in the other. The heatmap's
# negative side is blue where a card is green. The Brier score and the log
# loss of the forecast k × mid spread use "Reds" with no centre: lower is
# better, so the worse cells are the darker red. The
# first seven depend on the trades, so each size cap ships its own matrix
# (the "scn-cap-<i>" blocks); the two k-hat metrics and the two forecast
# scores are measured before the Kelly gate, per band, and ship once (the
# "scn-data" block). Sharpe is None
# on a cell with no trade, where _point_kpis' 0.0 of a flat curve is not a
# measurement (the matrix only: the KPI table keeps _point_kpis' figure).
_EXPLORER_METRICS = (
    ("mean_per_trade", "Mean per trade (equal stake)", "RdBu", 0, _EXPLORER_PCT_HOVER,
     "trades"),
    ("median_per_trade", "Median per trade (equal stake)", "RdBu", 0, _EXPLORER_PCT_HOVER,
     "trades"),
    ("total_return", "Total return", "RdBu", 0, _EXPLORER_PCT_HOVER, "trades"),
    ("sharpe", "Sharpe ratio (365-day base)", "RdBu", 0, _EXPLORER_SHARPE_HOVER, "trades"),
    ("h1_return", "H1 return", "RdBu", 0, _EXPLORER_PCT_HOVER, "trades"),
    ("h2_return", "H2 return", "RdBu", 0, _EXPLORER_PCT_HOVER, "trades"),
    ("trades", "Trade count", "Blues", None, _EXPLORER_COUNT_HOVER, "trades"),
    ("empirical_k", "Empirical k̂ (pooled per band)", "RdBu_r", "primary k",
     _EXPLORER_KHAT_HOVER, "empirical_k_n"),
    ("khat_minus_k", "k̂ − k (pooled per band, minus the column's k)", "RdBu_r", 0,
     _EXPLORER_KHAT_DELTA_HOVER, "empirical_k_n"),
    ("brier", "Brier score of k × mid spread (pooled per band)", "Reds", None,
     _EXPLORER_BRIER_HOVER, "empirical_k_n"),
    ("log_loss", "Log loss of k × mid spread (pooled per band)", "Reds", None,
     _EXPLORER_LOG_LOSS_HOVER, "empirical_k_n"),
)

# The metrics whose matrix depends on the trades, hence on the size cap: the
# ones each "scn-cap-<i>" block carries (the rest ship in "scn-data")
_EXPLORER_CAP_METRICS = ("mean_per_trade", "median_per_trade", "total_return", "sharpe",
                         "h1_return", "h2_return", "trades")


def _row_label(band: tuple[float, float]) -> str:
    """
    Render a resolved spread band as a heatmap row / band <select> label.

    Spells the floor as "max(tier,<floor>)" rather than the bare floor,
    because on a run simulated with the deadline-gap tier floors applied —
    every run's primary scenario and every point of BacktestSweep.scenarios —
    the band's floor only ever applies ON TOP OF the tier
    (config.min_price_diff_for_gap(gap_days, spread_min=...)): a floor at or
    below both tiers (0.15, 0.30) is inert for every pair, and a bare
    "0.2-0.6" would hide that. A tier-floors-off run
    (BacktestSweep.tier_off_scenarios) is gated on the floor alone, so the
    page labels its bands with backtester._band_label's bare "0.2-0.6"
    instead (the filter bar's tier-floors-off band options and summary
    phrase, _tier_off_where), never with this. Each bound goes through
    backtester._exact_label — the same injective formatter the completion
    lines use — so two DIFFERENT bands can never share a label. That matters
    here more than in a log: the heatmap's y axis is categorical, and Plotly
    merges equal category labels into one row.

    Args:
        band (tuple[float, float]): A (floor, ceiling) already resolved by
            config.time_series_spread_band.

    Returns:
        str: "max(tier,<floor>)-<ceiling>", e.g. "max(tier,0.3)-0.6".
    """
    lo, hi = band
    return f"max(tier,{_exact_label(lo, 'g')})-{_exact_label(hi, 'g')}"


def _k_label(k: float) -> str:
    """
    Render an interval discount as a heatmap column / k <select> label.

    Two decimals for every grid member ("k = 0.65"), but through
    backtester._exact_label, so an off-grid primary within a rounding of a
    grid member (--interval-discount 0.651 beside the grid's 0.65) prints
    exactly ("k = 0.651") instead of repeating the member's label. The
    heatmap's x axis is categorical: two equal labels would merge two columns,
    shift every later column under the wrong label and drop the last one.

    Args:
        k (float): A resolved interval discount.

    Returns:
        str: "k = <k>", distinct for every distinct k.
    """
    return f"k = {_exact_label(k, '.2f')}"


def _spearman(xs: list[float], ys: list[float]) -> float | None:
    """
    Spearman rank correlation of two paired samples, ties at average rank.

    Computed as the Pearson correlation of the two samples' average ranks,
    which is Spearman's definition with ties — the same value
    scipy.stats.spearmanr returns (tests/test_dashboard.py checks it against
    scipy directly). Done by hand only so a constant sample yields None here
    rather than scipy's NaN plus a ConstantInputWarning.

    Args:
        xs (list[float]): First sample.
        ys (list[float]): Second sample, paired positionally with xs.

    Returns:
        float | None: The correlation in [-1, 1], or None when the lengths
            disagree, fewer than two pairs have BOTH values finite (pairs with
            a non-finite member are dropped, never ranked), either sample is
            constant over those pairs (its ranks have zero variance, so the
            ratio is undefined), or the result is itself non-finite.
    """
    if len(xs) != len(ys):
        return None
    pairs = [(x, y) for x, y in zip(xs, ys, strict=True)
             if x is not None and y is not None and math.isfinite(x) and math.isfinite(y)]
    if len(pairs) < 2:
        return None
    rx = pd.Series([x for x, _ in pairs]).rank()
    ry = pd.Series([y for _, y in pairs]).rank()
    if rx.std() == 0 or ry.std() == 0:
        return None
    corr = rx.corr(ry)
    return float(corr) if corr is not None and math.isfinite(corr) else None


def _json_safe(obj):
    """
    Recursively replace non-finite floats with None so a payload can be
    serialised with json.dumps(..., allow_nan=False).

    A browser's JSON.parse() has no representation for NaN/Infinity — Python's
    json module emits the bare (invalid-JSON) tokens NaN/Infinity/-Infinity
    for them unless allow_nan=False, which then RAISES instead of silently
    emitting unparseable output. This walks the payload first so the raise
    never fires on a legitimately non-finite metric (a NaN in an equity curve,
    a zero-variance Sharpe denominator, ...) — those render as JS `null`, which
    every reader in the inline script renders as an em dash.

    Args:
        obj: Any JSON-serialisable structure (nested dicts/lists/tuples of
            str/int/float/bool/None).

    Returns:
        The same structure with every non-finite float replaced by None.
    """
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_json_safe(v) for v in obj]
    return obj


def _equity_axis(eq: pd.DataFrame | None) -> pd.DatetimeIndex:
    """
    Decide, ONCE, the date axis every scenario's curve is embedded on.

    Called on the primary scenario's curve — the scenario explorer's axis
    (_ExplorerVisitor). Every scenario of one run spans
    the same calendar (backtester._build_equity_curve always runs from
    start_date - 1 to "today"), so one axis serves them all and the page ships
    one shared date array — but "today" is read per simulation, so a band
    sweep that crosses 00:00 UTC hands later scenarios one more row than the
    primary. Deciding the axis here, and placing every curve on it by DATE
    (_curve_on_axis for the primary curve Python draws, _explorer_curve's
    change points for every scenario the script draws), is what keeps such a
    cell from being drawn against the
    wrong dates — including across the downsampling threshold, where a
    per-curve decision would put a weekly curve on a daily axis.

    At or below _EQUITY_DAILY_MAX_ROWS rows the axis is every date. Above it,
    it is the LAST OBSERVED date of each calendar week, plus the curve's
    opening row (the untouched initial balance DR-03 anchors every curve on),
    so no point is dated past the curve's real end — a 2,459-row curve
    becomes 353 points, about a seventh.

    Args:
        eq (pd.DataFrame | None): The primary scenario's equity curve, columns
            [date, portfolio_value, daily_return], or None / empty.

    Returns:
        pd.DatetimeIndex: The axis, ascending; empty when eq is None or empty.
    """
    if eq is None or eq.empty:
        return pd.DatetimeIndex([])
    idx = pd.DatetimeIndex(pd.to_datetime(eq["date"])).unique().sort_values()
    if len(idx) <= _EQUITY_DAILY_MAX_ROWS:
        return idx
    positions = pd.Series(np.arange(len(idx)), index=idx)
    week_ends = positions.groupby(idx.to_period("W")).max().to_numpy()
    keep = np.union1d([0], week_ends)
    return idx[keep]


def _curve_on_axis(eq: pd.DataFrame | None, axis: pd.DatetimeIndex) -> list[float | None]:
    """
    Place one scenario's equity curve on the shared axis, by date, in cents.

    Values are rounded to cents: a portfolio value is a dollar amount, the
    curve is display-only, and a full-precision float (~19 characters) instead
    of a cents one (~8) roughly doubles the page's dominant term on a long
    band sweep. A date the curve does not have — or a non-finite value — is
    None (a gap in the line, JS null), never a neighbour's value shifted into
    its slot.

    Built as the change points every scenario's curve ships as
    (_sparse_on_axis, the rounding _explorer_curve uses) expanded back onto
    every date (_expand_sparse, Python's copy of the script's expand()): the
    curve Python draws for the primary scenario and the one the explorer's
    script draws when a reader returns to it are one rounding, never a cent
    apart on a value that sits a hair above a half cent (Python's round()
    and numpy's disagree there).

    Args:
        eq (pd.DataFrame | None): One scenario's equity curve, or None / empty.
        axis (pd.DatetimeIndex): The shared axis from _equity_axis.

    Returns:
        list[float | None]: One value per axis date; [] when eq is None or
            empty or the axis is empty.
    """
    if eq is None or eq.empty or len(axis) == 0:
        return []
    return _expand_sparse(_sparse_on_axis(list(eq["date"]), eq["portfolio_value"], axis, 2),
                          len(axis))


def _point_kpis(point: SweepPoint, *, risk_free: RiskFreeRates | None = None) -> dict:
    """
    Compute one standalone SweepPoint's KPI-table row.

    Every field is derived from the point's OWN trades and OWN equity curve,
    never sliced out of a joint run: a band sweep's "time_series", "ladder"
    and "cross" points are each their own simulation from the initial
    balance, and only a simulation that ran alone has a return, a
    drawdown or a Sharpe of its own — slicing the joint "all" run's trades by
    population would give a P&L sum with no curve behind it.

    Args:
        point (SweepPoint): One simulated scenario, band sweep or not.
        risk_free (RiskFreeRates | None): Keyword-only. The rates the Sharpe
            and Sortino subtract, on the point's own open capital
            (_rf_hurdle). None (default) subtracts nothing.

    Returns:
        dict: {trades, win_rate, mean_per_trade, median_per_trade,
            total_return, final_balance, max_drawdown, sharpe, sortino}.
            win_rate counts trades with profit STRICTLY above zero.
            mean_per_trade is the mean of BacktestTrade.profit_ratio, which
            the backtester defines as profit / (total_cost + fees) — the
            return on each trade's own fee-inclusive stake, equal-weighted
            across trades; median_per_trade is the median of the same
            quantity, which a few outsized trades cannot move. Sharpe and
            Sortino are annualised on the calendar-day base (365), like every
            other figure computed on a strategy curve, net of risk_free's
            per-day yield on the capital in open trades. Every value is None
            where the underlying quantity is undefined (no trades, or an
            empty/absent equity curve) rather than a misleading 0.0.
    """
    trades = point.trades
    n = len(trades)
    win_rate = (sum(1 for t in trades if t.profit > 0) / n) if n else None
    mean_per_trade = float(np.mean([t.profit_ratio for t in trades])) if n else None
    median_per_trade = float(np.median([t.profit_ratio for t in trades])) if n else None
    eq = point.equity_df
    if eq is None or eq.empty:
        total_return = final_balance = max_dd = sharpe = sortino = None
    else:
        # Same base as the interval-discount section's per-k rows
        # (_kd_cells): the curve's OWN opening row, always the untouched
        # initial balance (DR-03), so this figure never disagrees with the
        # run's own performance card.
        opening = float(eq["portfolio_value"].iloc[0])
        final_balance = float(eq["portfolio_value"].iloc[-1])
        total_return = (final_balance - opening) / opening if opening else None
        max_dd, _ = _max_drawdown(eq["portfolio_value"].set_axis(eq["date"]))
        if "daily_return" in eq:
            # On the point's own open capital; shared by both ratios
            hurdle = _rf_hurdle(risk_free, eq, trades)
            sharpe = _sharpe(eq["daily_return"], rf=hurdle)
            sortino = _sortino(eq["daily_return"], rf=hurdle)
        else:
            sharpe = sortino = None
    return {
        "trades": n, "win_rate": win_rate, "mean_per_trade": mean_per_trade,
        "median_per_trade": median_per_trade, "total_return": total_return, "final_balance": final_balance,
        "max_drawdown": max_dd, "sharpe": sharpe, "sortino": sortino,
    }


def _measured_half(half_return: float, half_entries: int | None) -> float | None:
    """
    Return a split-half return, or None when that half had no entries.

    An empty half's simulation enters nothing, so its return reads 0.0 —
    indistinguishable from a half that traded and broke even. Rendering that
    0.0 would put a non-measurement into the heatmap and, worse, into the
    split-half rank correlation, where a column of tied zeros is scored as if
    it were data. HalfSplit carries the entry counts precisely so this can be
    told apart.

    Args:
        half_return (float): HalfSplit.h1_return or h2_return.
        half_entries (int | None): The matching h1_entries / h2_entries. None
            (not recorded — a hand-built HalfSplit) keeps the return, since
            nothing says the half was empty.

    Returns:
        float | None: half_return, or None when half_entries is exactly 0.
    """
    return None if half_entries == 0 else half_return


def _robustness_extras(point: SweepPoint) -> dict:
    """
    Compute the split-half and concentration fields a checked point carries.

    A band sweep runs both checks on its "all" and "time_series" points
    (backtester._sweep_from_candidates); every other population carries
    neither.

    Args:
        point (SweepPoint): An "all" or "time_series" point (band sweep or
            not).

    Returns:
        dict: {h1_return, h2_return} read off point.halves — None when halves
            was never computed (a run without the band sweep) and, for each
            half on its own, None when that half had NO entries
            (_measured_half), since an empty half's 0.0 is not a return — and
            {top_event, top_event_share, ex_top_return}. top_event and
            ex_top_return are read straight off point.ex_top_event — the event
            and the return of a RE-SIMULATION without its entries — never
            re-derived. top_event_share is that event's summed profit divided
            by the sum of every event's POSITIVE summed profit: that
            denominator stays positive, and the share stays in (0, 1], even
            when the run as a whole lost money (a raw net-P&L denominator
            would be negative or near zero there). None when no event has
            positive P&L. All three are None when ex_top_event is None (not
            a band-sweep point, or no trade on the point names an event).
    """
    h1 = h2 = None
    if point.halves is not None:
        h1 = _measured_half(point.halves.h1_return, point.halves.h1_entries)
        h2 = _measured_half(point.halves.h2_return, point.halves.h2_entries)
    top_name = top_share = ex_top_return = None
    if point.ex_top_event is not None:
        top_name, ex_top_return = point.ex_top_event
        # Same grouping _ex_top_event itself uses (BacktestTrade.event_ticker,
        # market A's event as traded), recomputed here only for the SHARE this
        # carrier does not keep.
        pnl_by_event: dict[str, float] = defaultdict(float)
        for t in point.trades:
            if t.event_ticker:
                pnl_by_event[t.event_ticker] += t.profit
        positive_sum = sum(v for v in pnl_by_event.values() if v > 0)
        top_pnl = pnl_by_event.get(top_name, 0.0)
        top_share = (top_pnl / positive_sum) if positive_sum > 0 else None
    return {
        "h1_return": h1, "h2_return": h2,
        "top_event": top_name, "top_event_share": top_share,
        "ex_top_return": ex_top_return,
    }


# The inline script the scenario explorer drives its selects with. A raw
# string, so the — escapes reach the browser as JS escapes. It reads a base
# block (id="scn-data": the axes and their labels, the calibration per band,
# the heatmap metrics and their size-cap-independent matrices) and, when a
# size cap is chosen, that cap's block (id="scn-cap-<i>": every cell's
# figures, the banner, the cap's matrices and the heatmap
# titles), all packed by _packed_json_script and unpacked here by unpack(el)
# — the primary cap's as the page loads, any other only when chosen — and,
# on a page with a tier-floors-off view, when that setting is chosen at a cap
# the page has it at (every cap, with a tier-floors-off size-cap sweep;
# id="scn-off-cap-<i>": the binding bands' rows and
# that grid's banner, matrices and titles; every other band reads its
# tier-on row there). A cap the run never simulated with the tier floors off
# (the base block's "off_caps") is refused: every select goes back on the
# scenario shown and the status line says so, in Python's words. It draws
# nothing of its own: it writes only through textContent-escaped HTML,
# Python's own escaped fragments (the banner), option texts from the base
# block, Plotly.update (the heatmap, at the metric, cap and setting chosen —
# its band labels too when the setting changes — and the equity curve, which
# every redraw autoranges and titles for the setting) and the display of the
# two k-hat tables Python drew. The blocks are packed by _packed_json_script
# (the base block) and _packed_text_script (each cap's and each off block,
# built as text) — one encoding. It also defines
# window.dashScenarioSelect(band, k, cap, tier), which the page-wide filter
# bar's script calls after every redraw with the option labels of the
# scenario it shows (Python's _band_option, _k_option and _cap_option name
# both grids) and its Tier floors choice ("on" / "off", the values of this
# section's own Tier floors select), so the explorer's selects follow the
# bar: an axis moves only when the bar's label on it CHANGED since the bar's
# last call (the first call is measured against the run's primary scenario
# with the tier floors on, which the bar shows on load), so a redraw for a
# category or tag — or a bar change on another axis — never throws away a
# choice the reader made in the explorer itself. A label this grid does not
# carry (or a setting on a page whose explorer has no Tier floors select)
# leaves that select as it is, and a call made before the explorer's data is
# unpacked is applied once it is. A move the explorer refuses (a cap never
# simulated with the tier floors off) or cannot load leaves the bar's label
# on each axis it moved pending: the bar's next call that changes any axis
# applies it again, so the two never stay apart after a refusal, while a
# call that changes no axis re-attempts nothing.
_SCENARIO_EXPLORER_JS = r"""
<script>
(function() {
  var dataEl = document.getElementById('scn-data');
  var bandSel = document.getElementById('scn-band-select');
  var kSel = document.getElementById('scn-k-select');
  var capSel = document.getElementById('scn-cap-select');
  var metricSel = document.getElementById('scn-metric');
  if (!dataEl || !bandSel || !kSel || !capSel || !metricSel) { return; }
  // The Tier floors select, which Python renders only when the section has a
  // view with the tiers off — read once the base block says so (D.tier_labels),
  // so a page without that view never reaches for it
  var tierSel = null;
  var SELECTS = [bandSel, kSel, capSel, metricSel];
  // D: the base block. P: population name -> its index in every cell's
  // array. CAPS: each size cap's block, by cap index, unpacked or unpacking;
  // OFFS: each cap's block with the tiers off, likewise. SHOWN: the [band, k,
  // cap, tier] on screen (tier "on" or "off"). SEQ numbers the choices, so a
  // block arriving after a later choice is never drawn over it. READY: the
  // base block and the primary cap's block are unpacked and the selects
  // enabled. WANTED: the filter bar's last call made before that. LAST: the
  // [band, k, cap, tier] labels of the bar's last call — the run's primary
  // scenario's, tiers on, until it first calls (the bar shows that scenario
  // on load) — so a call moves only the axes whose label changed. PENDING:
  // per axis, whether the explorer refused (or could not load) the bar's
  // label on it, so the bar's next call that changes any axis applies it
  // again — without it LAST would name a label the explorer never showed,
  // and the two would stay apart for good.
  var D = null, P = {}, CAPS = {}, OFFS = {}, SHOWN = null, SEQ = 0, READY = false;
  var WANTED = null, LAST = null, PENDING = [false, false, false, false];

  function byId(id) { return document.getElementById(id); }
  function isNum(x) { return typeof x === 'number' && isFinite(x); }
  function fmtPct(x) { return isNum(x) ? (x * 100).toFixed(1) + '%' : '—'; }
  function fmtFixed(x, d) { return isNum(x) ? x.toFixed(d) : '—'; }
  function fmtInt(x) { return isNum(x) ? String(x) : '—'; }
  function fmtMoney(x) {
    return isNum(x)
      ? '$' + x.toLocaleString(undefined, {minimumFractionDigits: 2, maximumFractionDigits: 2})
      : '—';
  }
  // Every data-sourced STRING goes through this before innerHTML: the top
  // event's ticker is Kalshi-controlled (BacktestTrade.event_ticker), and
  // escaping the backtester's own bucket labels too costs nothing.
  function esc(s) {
    var d = document.createElement('div');
    d.textContent = s;
    return d.innerHTML;
  }
  var TD = '<td style="padding:6px 16px;">';

  function kpiRow(label, k) {
    k = k || {};
    return '<tr style="border-bottom:1px solid #E0E0E0">' + TD + label + '</td>'
      + TD + fmtInt(k.trades) + '</td>' + TD + fmtPct(k.win_rate) + '</td>'
      + TD + fmtPct(k.mean_per_trade) + '</td>' + TD + fmtPct(k.median_per_trade) + '</td>'
      + TD + fmtPct(k.total_return) + '</td>'
      + TD + fmtMoney(k.final_balance) + '</td>' + TD + fmtPct(k.max_drawdown) + '</td>'
      + TD + fmtFixed(k.sharpe, 2) + ' / ' + fmtFixed(k.sortino, 2) + '</td></tr>';
  }

  // A checked row's split-half and concentration figures, on a sub-row of it
  // (the time-series row and the All row carry them; H1/H2 read "—" for a
  // half that had no entries, since its 0.0 would not be a return).
  function extrasRow(a) {
    var line = '—';
    if (a) {
      line = 'H1 return: ' + fmtPct(a.h1_return) + ' | H2 return: ' + fmtPct(a.h2_return);
      if (a.top_event) {
        line += ' | Top event: ' + esc(a.top_event) + ' (' + fmtPct(a.top_event_share)
          + ' of positive event P&amp;L) | return re-simulated without it: '
          + fmtPct(a.ex_top_return);
      }
    }
    return '<tr style="border-bottom:1px solid #E0E0E0;font-size:13px;color:#616161;">'
      + TD + '</td><td colspan="7" style="padding:4px 16px 8px;">' + line + '</td></tr>';
  }

  function calRows(rows) {
    if (!rows || !rows.length) {
      return '<p style="font-family:sans-serif;font-size:14px;color:#616161;">'
        + 'No time-series candidate was measurable at this band.</p>';
    }
    var th = '<th style="padding:8px 16px;">';
    var t = '<table style="font-family:sans-serif;font-size:14px;border-collapse:collapse;'
      + 'margin:16px 0; width:auto;"><tr style="background:#E3F2FD; font-weight:bold;">'
      + th + 'Gap bucket</th>' + th + 'Tier</th>' + th + 'n</th>'
      + th + 'Realised in-between rate</th>' + th + 'Mean implied gap</th>'
      + th + 'k&#770;</th></tr>';
    rows.forEach(function(r) {
      t += '<tr style="border-bottom:1px solid #E0E0E0">'
        + TD + esc(r.label) + '</td>' + TD + fmtFixed(r.tier, 2) + '</td>'
        + TD + fmtInt(r.n) + '</td>' + TD + fmtFixed(r.realised_rate, 4) + '</td>'
        + TD + fmtFixed(r.mean_implied, 4) + '</td>' + TD + fmtFixed(r.empirical_k, 3) + '</td>'
        + '</tr>';
    });
    return t + '</table>';
  }

  // A sparse curve ([[axis index, dollars], ...], one point wherever the
  // value changes, always from index 0 — _sparse_on_axis) back onto every
  // date of the explorer's axis.
  function expand(sparse) {
    var n = D.dates.length, out = new Array(n), j = 0, cur = null;
    for (var i = 0; i < n; i++) {
      while (j < sparse.length && sparse[j][0] <= i) { cur = sparse[j][1]; j++; }
      out[i] = cur;
    }
    return out;
  }
  function bandIndex() { return parseInt(bandSel.value, 10); }
  function kIndex() { return parseInt(kSel.value, 10); }
  function capIndex() { return parseInt(capSel.value, 10); }
  // The Tier floors setting the select names: "on" on a page without one
  function tierValue() { return tierSel ? tierSel.value : 'on'; }
  function offShown() { return SHOWN[3] === 'off'; }
  // The cap's block on screen, and the block the setting on screen is drawn
  // from — with the tiers off, that cap's off block (its banner, matrices,
  // titles and the binding bands' rows)
  function capData() { return CAPS[SHOWN[2]].data; }
  function view() { return offShown() ? OFFS[SHOWN[2]].data : capData(); }
  // Whether a band reads its own row with the tiers off: only where they
  // bind (D.tier_binds) — every other band's off view IS its tier-on one
  function ownOff(bi) { return offShown() && D.tier_binds[bi]; }
  function cellAt(bi, ki) {
    var row = (ownOff(bi) ? view() : capData()).cells[bi];
    return (row && row[ki]) || [];
  }
  function calAt(bi) {
    return ownOff(bi) ? D.calibration_by_band_off[bi] : D.calibration_by_band[bi];
  }
  // A cap and setting in the status line's words: the cap's text, then the
  // setting's phrase (Python's, from the base block; none with the tiers on)
  function blockText(ci, tier) {
    return D.cap_text[ci] + (D.tier_phrases ? D.tier_phrases[tier] : '');
  }
  function setStatus(text) { var el = byId('scn-status'); if (el) { el.textContent = text; } }

  // The KPI table, the band's calibration table and the curve, for the band,
  // k, cap and setting ON SCREEN. The headline (time-series) population
  // first — the one the heatmap and banner read — then its two parts, then
  // All, each row named by its own label so no two populations can be
  // mistaken. A cell the run never simulated at this cap reads "—".
  function renderTables() {
    var cell = cellAt(SHOWN[0], SHOWN[1]);
    var L = D.labels;
    var ts = cell[P.time_series];
    byId('scn-kpi-body').innerHTML =
      kpiRow(esc(L.time_series), ts) + extrasRow(ts)
      + kpiRow(esc(L.ladder), cell[P.ladder]) + kpiRow(esc(L.cross), cell[P.cross])
      + kpiRow(esc(L.all), cell[P.all]) + extrasRow(cell[P.all]);
    byId('scn-cal-body').innerHTML = calRows(calAt(SHOWN[0]));
    // The headline population's curve, like the heatmap, on the explorer's
    // own date axis (D.dates). An update, not a restyle: both axes are
    // autoranged on every redraw, so a reader's zoom on one scenario's curve
    // never carries into another's, and the title names the setting drawn
    var values = (ts && ts.equity && ts.equity.length) ? expand(ts.equity) : [];
    if (window.Plotly && byId('scn-equity')) {
      Plotly.update('scn-equity', {x: [values.length ? D.dates : []], y: [values]},
                    {'xaxis.autorange': true, 'yaxis.autorange': true,
                     'title.text': D.curve_titles[offShown() ? 1 : 0]});
    }
  }
  // A metric's matrix: the view's own (a figure of the trades) or the base
  // block's (k-hat, measured before the Kelly gate, the same at every cap —
  // with the tiers off, over the tier-off calibrations where they bind)
  function matrix(name) {
    var M = view().matrices;
    return (name in M) ? M[name] : (offShown() ? D.matrices_off : D.matrices)[name];
  }
  // The heatmap at the metric chosen and the cap and setting on screen: its
  // matrix, colour scale, centre, hover, hover data and title, all Python's;
  // with rows, the band labels too (they change with the setting)
  function renderHeatmap(rows) {
    if (!window.Plotly || !byId('scn-heatmap')) { return; }
    var mi = parseInt(metricSel.value, 10), m = D.metrics[mi];
    var trace = {z: [matrix(m.key)], colorscale: [m.colorscale], zmid: [m.zmid],
                 hovertemplate: [m.hover], customdata: [matrix(m.custom)]};
    if (rows) { trace.y = [offShown() ? D.band_labels_off : D.band_labels]; }
    Plotly.update('scn-heatmap', trace, {'title.text': view().titles[mi]});
  }
  // The banner is the view's own, as Python wrote (and escaped) it
  function renderBanner() {
    var el = byId('scn-banner');
    if (el) { el.innerHTML = view().banner; }
  }
  // The setting on screen changed: the band options named for it and the
  // k-hat table Python drew for it shown (every text Python's)
  function showTier() {
    var off = offShown(), names = off ? D.band_options_off : D.band_options;
    for (var i = 0; i < bandSel.options.length; i++) {
      bandSel.options[i].text = names[parseInt(bandSel.options[i].value, 10)];
    }
    var on = byId('scn-khat-on'), offBox = byId('scn-khat-off');
    if (on) { on.style.display = off ? 'none' : ''; }
    if (offBox) { offBox.style.display = off ? '' : 'none'; }
  }
  // Draw what the selects name: the banner and the heatmap only when the cap
  // or the setting changed (they do not depend on the band or k), the tables
  // always
  function draw() {
    var capChanged = SHOWN[2] !== capIndex(), tierChanged = SHOWN[3] !== tierValue();
    SHOWN = [bandIndex(), kIndex(), capIndex(), tierValue()];
    setStatus('');
    if (tierChanged) { showTier(); }
    if (capChanged || tierChanged) { renderBanner(); renderHeatmap(tierChanged); }
    renderTables();
  }

  // A block is gzip-compressed JSON in base64 (_packed_json_script /
  // _packed_text_script), unpacked by the browser's own DecompressionStream.
  function unpack(el) {
    var bin = atob(el.textContent.trim());
    var bytes = new Uint8Array(bin.length);
    for (var i = 0; i < bin.length; i++) { bytes[i] = bin.charCodeAt(i); }
    var stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream('gzip'));
    return new Response(stream).text().then(function(text) { return JSON.parse(text); });
  }
  // One block, unpacked once and kept (a page has one per cap, and one per
  // cap with the tiers off where the run simulated them). Started from a
  // resolved promise, so a synchronous throw (a damaged block, a missing
  // element) lands in the rejection handler; a failed entry is dropped, so a
  // later choice can try again.
  function block(store, prefix, ci) {
    var entry = store[ci];
    if (!entry) {
      entry = store[ci] = {data: null};
      entry.promise = Promise.resolve().then(function() {
        return unpack(byId(prefix + ci));
      }).then(function(data) {
        entry.data = data;
        return data;
      }, function(err) { delete store[ci]; throw err; });
    }
    return entry.promise;
  }
  // The blocks a cap and setting are drawn from: the cap's, and with the
  // tiers off its off block too
  function loaded(ci, tier) {
    return !!(CAPS[ci] && CAPS[ci].data && (tier !== 'off' || (OFFS[ci] && OFFS[ci].data)));
  }
  function load(ci, tier) {
    var wanted = [block(CAPS, 'scn-cap-', ci)];
    if (tier === 'off') { wanted.push(block(OFFS, 'scn-off-cap-', ci)); }
    return Promise.all(wanted);
  }
  // Every select back on the scenario still shown
  function revert() {
    bandSel.value = String(SHOWN[0]);
    kSel.value = String(SHOWN[1]);
    capSel.value = String(SHOWN[2]);
    if (tierSel) { tierSel.value = SHOWN[3]; }
  }
  // The bar's labels on these axes were not applied: the bar's next call
  // that changes any axis applies them again (see follow)
  function pend(axes) {
    (axes || []).forEach(function(axis) { PENDING[axis] = true; });
  }
  // The band, k, cap or setting changed: draw it — at once when its blocks
  // are unpacked, else once they are; a later choice supersedes it. A cap
  // the run never simulated with the tiers off (D.off_caps) is refused, and
  // a block that cannot be unpacked too: every select goes back on the
  // scenario still shown, and the status line says why. `axes`, given only
  // by follow, names the axes the filter bar moved: a refusal marks them
  // PENDING, so the explorer follows the bar again on its next move.
  function choose(axes) {
    var seq = ++SEQ, ci = capIndex(), tier = tierValue();
    if (tier === 'off' && !D.off_caps[ci]) {
      var missing = blockText(ci, tier);
      revert();
      pend(axes);
      setStatus(D.off_missing.split('{failed}').join(missing)
        .split('{shown}').join(blockText(SHOWN[2], SHOWN[3])));
      return;
    }
    if (loaded(ci, tier)) { draw(); return; }
    setStatus('Loading ' + blockText(ci, tier) + '…');
    load(ci, tier).then(function() {
      if (seq === SEQ) { draw(); }
    }, function(err) {
      if (seq !== SEQ) { return; }
      var failed = blockText(ci, tier);
      revert();
      pend(axes);
      setStatus('The explorer could not load ' + failed + ' (' + err
        + '); it still shows ' + blockText(SHOWN[2], SHOWN[3]) + '.');
    });
  }
  function labelIndex(labels, label) {
    for (var i = 0; i < labels.length; i++) { if (labels[i] === label) { return i; } }
    return -1;
  }
  // The filter bar's scenario, by its option labels and its Tier floors
  // choice ("on" / "off", the values of this section's own Tier floors
  // select): a select moves only when the bar's label on its axis changed
  // since the bar's last call (LAST), so a redraw that kept the bar's band,
  // k, cap and setting — a category or tag change — moves nothing, and a
  // band change moves the band alone, leaving a k, cap or setting the reader
  // chose here as it is; a label this grid does not carry (or a setting on a
  // page with no Tier floors select) leaves that select as it is. A call
  // that changes any axis also applies the bar's label on every axis the
  // explorer refused before (PENDING) — so after a refused tier-off move the
  // bar's next band, k, cap or setting change brings the two back together
  // — while a call that changes none re-attempts nothing. Drawn only when
  // something moved.
  function follow(band, k, cap, tier) {
    var moved = false, axes = [], labels = [band, k, cap, tier];
    var changed = labels.some(function(label, axis) { return label !== LAST[axis]; });
    if (!changed) { return; }
    [[bandSel, D.band_labels], [kSel, D.k_labels], [capSel, D.cap_labels],
     [tierSel, D.tier_labels]].forEach(function(t, axis) {
      if (!t[0] || !t[1] || (labels[axis] === LAST[axis] && !PENDING[axis])) { return; }
      var i = labelIndex(t[1], labels[axis]);
      // The Tier floors select's values are its labels; every other's its index
      var value = axis === 3 ? labels[axis] : String(i);
      if (i >= 0 && t[0].value !== value) { t[0].value = value; moved = true; axes.push(axis); }
    });
    LAST = labels;
    PENDING = [false, false, false, false];
    if (moved) { choose(axes); }
  }
  // The explorer cannot work: its base block, or the primary cap's, could
  // not be unpacked. Its selects stay disabled and its table says why; the
  // heatmap, the banner and the curve stay as Python drew them.
  function unavailable(reason) {
    SELECTS.forEach(function(s) { s.disabled = true; });
    byId('scn-kpi-body').innerHTML = '<tr><td colspan="9" style="padding:6px 16px;'
      + 'color:#B71C1C;">' + esc('The Scenario Explorer could not load its data ('
      + reason + '); the heatmap, the banner and the equity curve show the run\'s '
      + 'primary scenario only, and its selects are disabled.') + '</td></tr>';
  }

  // A browser can restore a <select>'s last choice on a reload; the page as
  // rendered is the primary scenario at the first metric, tiers on, so every
  // select is set back to it. Python renders them disabled: they are enabled
  // once the base block and the primary cap's block are unpacked.
  function reset(s) {
    s.selectedIndex = 0;
    for (var i = 0; i < s.options.length; i++) {
      if (s.options[i].defaultSelected) { s.selectedIndex = i; }
    }
  }
  SELECTS.forEach(reset);
  if (!window.DecompressionStream || !window.Response || !window.Blob) {
    unavailable('this browser cannot decompress it');
    return;
  }
  window.dashScenarioSelect = function(band, k, cap, tier) {
    if (!READY) { WANTED = [band, k, cap, tier]; return; }
    follow(band, k, cap, tier);
  };
  Promise.resolve().then(function() { return unpack(dataEl); }).then(function(data) {
    D = data;
    D.populations.forEach(function(name, i) { P[name] = i; });
    if (D.tier_labels) {
      // Disabled, like the rest, until the primary cap's block is unpacked
      tierSel = byId('scn-tier-select');
      reset(tierSel);
      SELECTS.push(tierSel);
      tierSel.addEventListener('change', function() { if (READY) { choose(); } });
    }
    // What the bar shows on load: the run's primary scenario with the tiers
    // on, which both grids name by the same option labels
    LAST = [D.band_labels[D.primary[0]], D.k_labels[D.primary[1]],
            D.cap_labels[D.primary[2]], 'on'];
    return block(CAPS, 'scn-cap-', D.primary[2]);
  }).then(function() {
    SHOWN = D.primary.concat(['on']);
    renderTables();
    SELECTS.forEach(function(s) { s.disabled = false; });
    READY = true;
    if (WANTED) { var w = WANTED; WANTED = null; follow(w[0], w[1], w[2], w[3]); }
  }, function(err) { unavailable(String(err)); });

  [bandSel, kSel, capSel].forEach(function(sel) {
    sel.addEventListener('change', function() { if (READY) { choose(); } });
  });
  metricSel.addEventListener('change', function() { if (READY) { renderHeatmap(false); } });
})();
</script>
"""


def _scenario_explorer_empty_reason(sweep: BacktestSweep) -> str:
    """
    Name why a non-None sweep still has no scenarios to show.

    Args:
        sweep (BacktestSweep): A sweep whose .scenarios is empty.

    Returns:
        str: One of two causes, told apart by label_coverage. It is None only
            on the Monday-feasibility short-circuit (run_backtest_sweep()'s
            infeasible-window branch, which censuses nothing) or on a
            hand-built sweep that never had one; every FEASIBLE run carries a
            real census, even over an empty corpus (OutcomeLabelCoverage with
            total=0), so a present census means the window was fine and the
            band sweep was simply not requested. The band-sweep cause names
            both the operator's CLI switch and the keyword it sets.
    """
    if sweep.label_coverage is None:
        return "infeasible window (no trades and no census)"
    return "band sweep off (--no-band-sweep / band_sweep=False)"


def _run_settings_html(sweep: BacktestSweep | None, *,
                       cap_sweep_unused: bool = False,
                       tier_off_cap_sweep_unused: bool = False) -> str:
    """
    Render the page-header line naming the run's primary spread band, ladder setting and size cap.

    Both settings shape the population every section reports on — the
    same-event ladder switch (DR-73) decides which pairs exist, admitting or
    refusing a whole pair population, and the band decides which of them are
    ever entered (it acts inside backtester._find_entry, after pair
    extraction) — so, like DR-66b's strike-blind notice,
    they taint every section of the page, not only the scenario explorer, and
    belong in the header a reader sees before any figure. The per-trade size
    cap sizes every trade on the page as rendered, and whether the size-cap
    sweep ran — and whether the filter bar could use it — decides whether
    the bar's Size cap select offers any other cap, so a single-option
    select always has its reason on the page: generate_dashboard renders
    this line AFTER the filter's walk and passes cap_sweep_unused when the
    run carried a size-cap sweep but the bar fell back to the run's own cap
    (a cell or the sweep itself could not be read — the log's WARNING names
    why), and tier_off_cap_sweep_unused when the tier-on cap axis was used
    but the tier-floors-off size-cap sweep (BacktestSweep.tier_off_cap_sweep)
    was not, so the bar's Tier floors off view offers the run's own cap
    only — the tier-on fallback's clause already covers every cap, so the
    tier-off one is said only when it alone was lost; a healthy run's line
    is unchanged. "not recorded" is printed rather than a guess whenever the sweep
    does not carry the value (no sweep at all — the four-positional
    generate_dashboard call — or a hand-built sweep). The sweep reads "off,
    --no-cap-sweep" only when the run carries a census (label_coverage):
    without one it may be the infeasible-window short-circuit, which carries
    no cap sweep either (the rule _scenario_explorer_empty_reason applies to
    the band sweep).

    A run's resolved ladder setting can depart from the switch this
    checkout's config sets (a --same-event-ladders/--no-same-event-ladders
    override the other way), and that departure means the run does not
    replay what the live finder trades. When both the resolved setting and
    the configured switch (BacktestSweep.config_same_event_ladders) are
    carried as real bools, the ladders reading is suffixed to say whether
    they agree or, naming the configured value, that they do not; a sweep
    that carries no configured value (an older caller, a hand-built sweep)
    renders the bare on/off/not-recorded reading unchanged.

    Args:
        sweep (BacktestSweep | None): The run's sweep payload, or None.
        cap_sweep_unused (bool): Keyword-only. The sweep carries a size-cap
            sweep but the filter bar offers the run's own cap only (the walk
            fell back to the eager points). Ignored without a size-cap sweep.
        tier_off_cap_sweep_unused (bool): Keyword-only. The sweep carries a
            tier-floors-off size-cap sweep but the bar's off view offers the
            run's own cap only (it could not be read, or an off cell could
            not be simulated). Ignored without one, and when
            cap_sweep_unused already says every cap was lost.

    Returns:
        str: One <p> line: "Primary spread band: <label> | same-event
            ladders: on / off / not recorded | per-trade cap: <cap>
            (size-cap sweep on / on, but it could not be used — … / on, but
            its tier-floors-off half could not be used — … / off,
            --no-cap-sweep / not recorded)", the cap as the bar's Size cap
            select names it (_cap_option), and an on/off ladder reading
            suffixed " (same as this checkout's config)", or " (departs from
            this checkout's config.TIME_SERIES_SAME_EVENT_LADDERS, which was
            on|off: not a replay of its live rule)", whenever both
            same_event_ladders and config_same_event_ladders are real bools.
    """
    band = ladders = cap = cap_sweep = "not recorded"
    if sweep is not None:
        if sweep.primary.spread_band is not None:
            band = _row_label(sweep.primary.spread_band)
        if sweep.same_event_ladders is True:
            ladders = "on"
        elif sweep.same_event_ladders is False:
            ladders = "off"
        config_ladders = sweep.config_same_event_ladders
        # By TYPE: both must be real bools, or there is nothing to compare
        if type(sweep.same_event_ladders) is bool and type(config_ladders) is bool:
            if sweep.same_event_ladders == config_ladders:
                ladders += " (same as this checkout's config)"
            else:
                ladders += (" (departs from this checkout's "
                            "config.TIME_SERIES_SAME_EVENT_LADDERS, which was "
                            f"{'on' if config_ladders else 'off'}: not a replay of its "
                            "live rule)")
        cap = _cap_option(sweep.primary.size_cap)
        if sweep.cap_sweep is not None and cap_sweep_unused:
            cap_sweep = ("on, but it could not be used — the filter bar offers the "
                         "run's own cap only; the log names why")
        elif (sweep.cap_sweep is not None and tier_off_cap_sweep_unused
              and getattr(sweep, "tier_off_cap_sweep", None) is not None):
            cap_sweep = ("on, but its tier-floors-off half could not be used — with the "
                         "tier floors off the filter bar offers the run's own cap only; "
                         "the log names why")
        elif sweep.cap_sweep is not None:
            cap_sweep = "on"
        elif sweep.label_coverage is not None:
            cap_sweep = "off, --no-cap-sweep"
    return (
        '<p style="color:#616161; font-size:14px;">'
        f"Primary spread band: {html.escape(band)} | same-event ladders: {ladders}"
        f" | per-trade cap: {cap} (size-cap sweep {cap_sweep})</p>"
    )


@dataclass(frozen=True)
class _MenuTicks:
    """
    What to tick in the filter bar's two menus to show a live category/tag filter.

    Built by _live_filter_ticks and worded by _tick_phrase. Both menus leave
    out what is ticked, and the live filter lists what not to trade, so the
    boxes to tick are what the filter does not keep: the categories and tags
    it lists, and any category every tag of which it excludes (a tag it
    lists that no pair of the bar carries needs no box). Each name stands for its
    letter-case twins too: it is the first of them in the bar's order, and
    the page ticks and unticks a box's twins with it, so a reader who
    clicked every twin in turn would undo the first click with the second.

    Attributes:
        excluded (tuple[str, ...]): The categories to tick in the Exclude
            categories menu, in the bar's order: those in which the filter
            keeps no pair.
        kept (tuple[str, ...]): The categories the filter keeps, in the bar's
            order: the ones to untick after ticking All categories, the way
            the exclusions are said when that takes fewer clicks, each group
            of letter-case twins counted once. Empty when the filter keeps no
            pair this run filed.
        tags (tuple[str, ...]): The tags to tick in the Exclude tags menu, in
            the bar's order: in each category the filter keeps only in part,
            the tags it leaves out. Each is named as that menu names it once
            the categories are set: "Category · Tag", or the tag alone while
            exactly one box of the Exclude categories menu is left unticked
            (the menu then leaves the category's name out).
        tags_kept (tuple[str, ...]): The tags the filter keeps that the Exclude
            tags menu shows once the categories are set: the ones to untick
            after ticking All tags. Named like `tags`.
    """

    excluded: tuple[str, ...]
    kept: tuple[str, ...]
    tags: tuple[str, ...]
    tags_kept: tuple[str, ...]


def _one_per_twin_group(items: list, key: Callable) -> tuple:
    """
    Keep the first of each group of items whose keys are equal, in the order given.

    Args:
        items (list): The items, in the bar's order.
        key (Callable): The group key of an item: equal for names the live
            filter reads as one (letter case ignored), as _case_twins groups
            them.

    Returns:
        tuple: The first item of each group, in the order given.
    """
    seen: set = set()
    out = []
    for item in items:
        if key(item) not in seen:
            seen.add(key(item))
            out.append(item)
    return tuple(out)


def _live_filter_ticks(exclude_categories: tuple[str, ...] | None,
                       exclude_tags: tuple[str, ...] | None,
                       bar: dict) -> _MenuTicks:
    """
    Name what to tick in the filter bar's two menus to show the live filter.

    The live filter lists the categories and the tags not to trade, and both
    menus leave out what is ticked (a category ticked in the Exclude
    categories menu, a "Category · Tag" ticked in the Exclude tags menu), so
    the boxes to tick are what the filter does not keep. Every (category,
    tag) the bar offers is asked of config.trade_filter_for, the one rule the
    live run keeps a pair by (letter case ignored), so an excluded category,
    a plain tag (excluded under every category) and a tied "Category · Tag"
    (excluded in its own category alone) all read as the live run reads
    them. A category the filter keeps with every tag the bar offers for it
    needs nothing. One it keeps with only some of them needs the others
    ticked in the Exclude tags menu. One it keeps with none is excluded,
    whether the filter excludes it or excludes every tag of it this run
    filed a pair under.

    Categories whose names differ only in letter case are one category to
    the filter, and the page leaves them out together (_case_twins), so they
    are decided together, over all their tags; tags whose categories and
    names differ only in letter case are one tag to it, and the page ticks
    them together. Each such group is named once, by its first member in the
    bar's order, since the page ticks a box's twins with it. The categories
    kept, and the tags the menu still shows that the filter keeps, are named
    too, for the shorter ways of saying a long list (_tick_phrase). A
    category with no tag on the bar (never on a built page, whose categories
    all come from its pairs) is kept or excluded as a whole.

    Args:
        exclude_categories (tuple[str, ...] | None):
            BacktestSweep.live_exclude_categories; None = none excluded.
        exclude_tags (tuple[str, ...] | None): BacktestSweep.live_exclude_tags,
            the saved excluded tags; None = none excluded.
        bar (dict): _filter_payload's base block ("categories", "subcats").

    Returns:
        _MenuTicks: The categories to exclude and the categories kept, and the
            tags to tick and the shown tags to leave unticked, each
            letter-case group named once, in the bar's order. No category is
            excluded and no tag ticked when the filter keeps every pair the
            bar offers; none is kept when it keeps none.
    """
    # Cross-module: the same rule the live run decides every pair by
    keeps = trade_filter_for(exclude_categories, exclude_tags)
    names = bar["categories"]
    pairs = [(names[ci], tag) for ci, tag in bar["subcats"]]
    tagged = {name for name, _ in pairs}
    # Each category's (category, tag) pairs, grouped with its letter-case
    # twins' under their case-folded name (the fold category_twins is built
    # with)
    by_name: dict[str, list[tuple[str, str]]] = {}
    # A category with no tag on the bar is kept or excluded whole: one pair
    # with no tag
    for name, tag in pairs + [(name, "") for name in names if name not in tagged]:
        by_name.setdefault(name.casefold(), []).append((name, tag))
    excluded_keys: set[str] = set()
    dropped: set[tuple[str, str]] = set()
    for key, members in by_name.items():
        kept_members = [pair for pair in members if keeps(*pair)]
        if not kept_members:
            excluded_keys.add(key)
        elif len(kept_members) < len(members):
            dropped.update(pair for pair in members if pair not in kept_members)
    kept_names = [name for name in names if name.casefold() not in excluded_keys]
    # While one category alone is kept of several, the Exclude tags menu names its
    # tags without the category's name (the page script's lone)
    lone = len(kept_names) == 1 and len(names) > 1

    def named(chosen: list[tuple[str, str]]) -> tuple[str, ...]:
        """Each twin group of these tags once, as the Exclude tags menu names it."""
        firsts = _one_per_twin_group(chosen, lambda pair: (pair[0].casefold(),
                                                           pair[1].casefold()))
        return tuple(tag if lone else f"{name}{TAG_SCOPE_SEPARATOR}{tag}"
                     for name, tag in firsts)

    # The tag rows the menu shows once the categories are set: those of the
    # categories kept
    shown = [pair for pair in pairs if pair[0].casefold() not in excluded_keys]
    return _MenuTicks(
        excluded=_one_per_twin_group(
            [name for name in names if name.casefold() in excluded_keys], str.casefold),
        kept=_one_per_twin_group(kept_names, str.casefold),
        tags=named([pair for pair in shown if pair in dropped]),
        tags_kept=named([pair for pair in shown if pair not in dropped]))


def _tick_phrase(ticks: _MenuTicks, *, as_instruction: bool) -> str:
    """
    Word what _live_filter_ticks returned, as the live-rule line says it.

    The menus are named by their labels in the bar (_MENU_CAT_LABEL,
    _MENU_TAG_LABEL), and the words a menu shows by its own constants
    (_MENU_CAT_ALL, _MENU_CAT_NONE, _MENU_TAG_ALL, _MENU_TAG_NONE). Each list
    of names is joined by commas alone, in the bar's order (a Kalshi category
    can hold "and"). When it takes fewer clicks than ticking each one
    excluded (1 + the categories kept < the categories excluded), the
    exclusions are said the short way: All categories ticked, then the ones
    kept unticked. A box unticked takes its twins with it, as a box ticked
    does, so the count here is of groups of letter-case twins, each counted
    once, as the reader clicks them. The summary line counts every name
    instead (_selection_name's "only ..."), so the two can say one selection
    different ways. The tags are said the short way by the same rule, All
    tags ticked and then the tags kept unticked: All tags ticks every tag the
    menu shows, which once the categories are set is every tag of the
    categories kept, so unticking the ones the filter keeps leaves exactly
    the others.

    As an instruction and as a description alike, the line names only boxes
    to click, one per group of twins, in the order to click them (the
    categories first, since a category ticked takes its tags' ticks away),
    so a reader who clicks exactly the boxes named gets the page the line
    describes. That is why the short way names the "All" box and the boxes
    to untick after it, and never says "every category but ...": a reader
    who ticked every other box by hand would tick a kept category's
    letter-case twin, and with it the kept category ("health" ticks
    "Health"), so every category would be left out.

    Args:
        ticks (_MenuTicks): The categories to exclude and keep and the tags to
            tick and to leave unticked. The caller guarantees that at least
            one category is kept.
        as_instruction (bool): Keyword-only. True for the clause after "choose
            ... in the filter bar", which says what to do next; False for the
            one after "this run's primary", which says what the page then has.

    Returns:
        str: e.g. "then tick Politics in the Exclude categories menu and tick
            Sports · Hockey, Sports · Golf in the Exclude tags menu" (as an
            instruction), or "with Politics ticked in the Exclude categories
            menu and Sports · Hockey, Sports · Golf ticked in the Exclude tags
            menu"; said the short way, "then tick All categories in the
            Exclude categories menu, untick Sports there, tick All tags in the
            Exclude tags menu and untick Basketball there", or "with All
            categories ticked in the Exclude categories menu and Sports
            unticked there, and All tags ticked in the Exclude tags menu and
            Basketball unticked there". A part that names nothing is left out.
            With nothing to tick, 'then leave the Exclude categories menu
            showing "None" and the Exclude tags menu showing "None" (the live
            category/tag filter keeps every category and tag this run filed a
            pair under)', or the same after "with" in place of "then leave".
    """
    cat_menu = f"the {_MENU_CAT_LABEL} menu"
    tag_menu = f"the {_MENU_TAG_LABEL} menu"
    if not ticks.excluded and not ticks.tags:
        state = (f'{cat_menu} showing "{_MENU_CAT_NONE}" and {tag_menu} showing '
                 f'"{_MENU_TAG_NONE}" (the live category/tag filter keeps every category '
                 "and tag this run filed a pair under)")
        return f"then leave {state}" if as_instruction else f"with {state}"
    excluded, kept = ", ".join(ticks.excluded), ", ".join(ticks.kept)
    tags, tags_kept = ", ".join(ticks.tags), ", ".join(ticks.tags_kept)
    # All categories (or All tags) and then each one kept, only when that is
    # fewer clicks than ticking each one left out, and only with one to untick
    short = (bool(ticks.excluded) and bool(ticks.kept)
             and 1 + len(ticks.kept) < len(ticks.excluded))
    short_tags = (bool(ticks.tags) and bool(ticks.tags_kept)
                  and 1 + len(ticks.tags_kept) < len(ticks.tags))
    if as_instruction:
        if short:
            steps = [f"tick {_MENU_CAT_ALL} in {cat_menu}", f"untick {kept} there"]
        else:
            steps = [f"tick {excluded} in {cat_menu}"] if ticks.excluded else []
        if short_tags:
            steps += [f"tick {_MENU_TAG_ALL} in {tag_menu}", f"untick {tags_kept} there"]
        elif ticks.tags:
            steps.append(f"tick {tags} in {tag_menu}")
        # The last step after "and", any before it after commas
        said = steps[0] if len(steps) == 1 else f"{', '.join(steps[:-1])} and {steps[-1]}"
        return f"then {said}"
    # The clicks the instruction names, in the order a reader makes them
    # (categories first, then tags; never "every category but ...", which a reader would follow by
    # ticking a kept category's twin)
    parts = []
    if short:
        parts.append(f"{_MENU_CAT_ALL} ticked in {cat_menu} and {kept} unticked there")
    elif ticks.excluded:
        parts.append(f"{excluded} ticked in {cat_menu}")
    if short_tags:
        parts.append(f"{_MENU_TAG_ALL} ticked in {tag_menu} and {tags_kept} unticked there")
    elif ticks.tags:
        parts.append(f"{tags} ticked in {tag_menu}")
    # A part said the short way holds an "and" of its own, so a comma before
    # the next part keeps the two menus apart
    joiner = ", and " if short or short_tags else " and "
    return "with " + joiner.join(parts)


def _live_sizing_bar_clause(sweep: BacktestSweep, bar: dict | None,
                            shown: tuple[int | None, bool] | None) -> str:
    """
    Say how this page's filter bar shows the saved defaults' sizing, or what it cannot show.

    Added to the live-rule line only after backtester._live_sizing_note, i.e.
    when the saved defaults' k or per-trade cap differs from this run's
    primary, and only where the line says this page shows the live rule:
    choosing a k and a cap in the bar's k and Size cap selects then shows
    that rule at them.

    Args:
        sweep (BacktestSweep): The run's sweep, its live_* sizing recorded.
        bar (dict | None): _filter_payload's base block ("ks" and "caps", each
            [{label, value}], "primary", and "grid" / "grid_off", each
            [band][k][cap] -> chunk id or null), or None when the page has no
            filter bar.
        shown (tuple[int | None, bool] | None): Where the bar holds the live
            rule: its band's index in the bar (None when there is no bar) and
            whether the tier-on grid holds it (False: the tier-floors-off
            grid). None when this page does not show the live rule at all,
            which the line has already said.

    Returns:
        str: "" when shown is None; "; choose <k option> and Size cap <cap
            option> in the filter bar to see it" when the bar offers both
            values and holds a scenario of the live rule there; otherwise a
            "; ..." clause naming what the bar cannot show.

    Raises:
        Nothing. It only reads the sweep and the bar's entries.
    """
    if shown is None:
        return ""
    if bar is None:
        return "; this page's filter bar could not be built, so it does not show that sizing"
    band, tier_on = shown
    k, cap = sweep.live_interval_discount, sweep.live_size_cap
    pk, pc = (bar.get("primary") or [None, None, None])[1:3]

    def offered(entries: list | None, value: float,
                chosen: int | None) -> tuple[int, str] | None:
        """
        Find the bar's option for a value.

        Args:
            entries (list | None): The bar's [{label, value}] entries ("ks"
                or "caps").
            value (float): The saved value to find.
            chosen (int | None): The index the page was rendered at, whose
                option the bar marks " (primary)".

        Returns:
            tuple[int, str] | None: The entry's index and the option text it
                shows (its label, plus " (primary)" on the rendered one);
                None when the bar does not offer the value.

        Raises:
            Nothing.
        """
        for i, entry in enumerate(entries or []):
            if entry.get("value") == value:
                return i, entry["label"] + (" (primary)" if i == chosen else "")
        return None

    k_found = offered(bar.get("ks"), k, pk)
    cap_found = offered(bar.get("caps"), cap, pc)
    if k_found is not None and cap_found is not None:
        # The bar's scenario at that band, k and cap: a chunk id, or null where
        # the run simulated none (a tier-floors-off cell at a cap the page could
        # not simulate it at)
        grid = bar.get("grid") if tier_on else bar.get("grid_off")
        cell = None if grid is None else grid[band][k_found[0]][cap_found[0]]
        if cell is None:
            return (f"; this page's filter bar offers {k_found[1]} and Size cap "
                    f"{cap_found[1]} but holds no scenario of the live rule there")
        return (f"; choose {k_found[1]} and Size cap {cap_found[1]} in the filter bar "
                "to see it")
    # One of the two at least is not offered: name each one missing
    missing = [text for found, text in ((k_found, _k_option(k)),
                                        (cap_found, f"size cap {_cap_option(cap)}"))
               if found is None]
    return f"; this page's filter bar does not offer {' or '.join(missing)}"


def _sell_choice_in_bar(sweep: BacktestSweep, bar: dict | None, band_index: int | None,
                        tier_on: bool) -> str | None:
    """
    Name the filter bar's Sell options that show the saved defaults' sell rule at one band.

    Args:
        sweep (BacktestSweep): The run's sweep (live_sell_at, live_sell_min_days).
        bar (dict | None): _filter_payload's base block ("sell_blocks":
            [tier on/off][band] -> block or null; "sell_levels", "sell_days":
            [{label, value}]), or None without a filter bar.
        band_index (int | None): The band's index in the bar (None with no bar).
        tier_on (bool): True for the Tier floors on blocks, False for the off ones.

    Returns:
        str | None: e.g. 'Sell "sell at 85% of potential profit" and Min. days to
            maturity "3 days"'; with no saved minimum, the smallest option followed by
            " (the nearest to no minimum)"; None when the page cannot show that level
            and minimum.

    Raises:
        Nothing.
    """
    level = sweep.live_sell_at
    if bar is None or band_index is None or level is None:
        return None
    blocks = bar.get("sell_blocks")
    if not blocks:
        return None
    row = blocks[0 if tier_on else 1]
    if not 0 <= band_index < len(row) or row[band_index] is None:
        return None
    # Levels are the page's own floats; the saved level sits on the same 1% grid
    level_entry = next((e for e in bar.get("sell_levels") or []
                        if abs(e["value"] - level) <= PRICE_EPSILON), None)
    options = bar.get("sell_days") or []
    if level_entry is None or not options:
        return None
    days = sweep.live_sell_min_days
    days_entry = options[0] if days is None else next(
        (e for e in options if e["value"] == days), None)
    if days_entry is None:
        return None
    return (f'Sell "{level_entry["label"]}" and Min. days to maturity '
            f'"{days_entry["label"]}"' + (" (the nearest to no minimum)" if days is None else ""))


# The live-rule line's clause for a page whose filter bar holds no
# rebalancing run at the band it names (_rebalance_choice_in_bar)
_NO_REBALANCE_VIEW = "this page has no Rebalance view"


def _rebalance_choice_in_bar(bar: dict | None, band_index: int | None, tier_on: bool,
                             min_move: float | None, *, min_days: int | None) -> str:
    """
    Say how the filter bar shows the saved defaults' rebalancing at one band, or why it cannot.

    Part of the live-rule line, at the band and Tier floors setting where it
    says the bar shows the rule, for saved defaults that rebalance (add to
    held pairs and trim them, together, as the bar shows them). It reads the
    grids the page script reads (gridAt, moveGridAt, untilGridAt). A minimum
    counts as shown when some k and cap of the band has a chunk for it: its
    own entry, or the rebalancing chunk where the cell is null (no minimum
    changes that run), as chunkAt picks. A "Rebalance until" days limit
    counts as shown likewise, at that minimum: its own entry, or the
    movement chunk where its cell is null.

    Args:
        bar (dict | None): _filter_payload's base block (the
            "grid_rebalance*", "grid_move*" and "grid_maturity*" grids,
            "moves" and "maturity"), or None without a filter bar.
        band_index (int | None): The band's index in the bar (None with no bar).
        tier_on (bool): True for the Tier floors on grids, False for the off ones.
        min_move (float | None): The saved minimum price movement in dollars,
            or None for no minimum.
        min_days (int | None): Keyword-only. The saved "Rebalance until" days
            limit (BacktestSweep.live_rebalance_min_days_to_maturity), or None
            for none ("maturity").

    Returns:
        str: 'choose Rebalance yes and Min. price movement "10c" in the
            filter bar to see it' ("any" with no minimum) on a page without
            the "Rebalance until" choices; on a page with them, 'choose
            Rebalance yes, Min. price movement "10c" and Rebalance until "7
            days before" in the filter bar to see it' ("maturity" with no
            days limit); "this page has no Rebalance view" when the grid
            holds no chunk at the band; "this page cannot show that minimum
            price movement"; or 'this page cannot show that "Rebalance until"
            choice' for a days limit the page does not offer or holds no
            chunk of at the band.

    Raises:
        Nothing. It only reads the bar's entries.
    """
    # The grids the script reads for this setting
    suffix = "" if tier_on else "_off"
    grid = None if bar is None else bar.get("grid_rebalance" + suffix)
    row = (grid[band_index] if grid is not None and band_index is not None
           and 0 <= band_index < len(grid) else None)
    if row is None or not any(cid is not None for cells in row for cid in cells):
        return _NO_REBALANCE_VIEW
    # The minimum's place in the bar's moves (None for no minimum) and the
    # band's row of the minimums' grid
    place, move_row = None, None
    if min_move is None:
        label = _MOVE_OPTION_ANY
    else:
        # The page's minimums are floats on the 5c grid, as the saved one is
        place = next((i for i, entry in enumerate(bar.get("moves") or [])
                      if abs(entry["value"] - min_move) <= PRICE_EPSILON), None)
        moves = bar.get("grid_move" + suffix)
        move_row = moves[band_index] if moves is not None and band_index < len(moves) else None
        if place is None or move_row is None or not any(
                (ids is None and cid is not None)
                or (ids is not None and place < len(ids) and ids[place] is not None)
                for cells, move_cells in zip(row, move_row, strict=False)
                for cid, ids in zip(cells, move_cells, strict=False)):
            return "this page cannot show that minimum price movement"
        label = bar["moves"][place]["label"]
    choices = f'Min. price movement "{label}"'
    if min_days is not None:
        choice = next((i for i, entry in enumerate(bar.get("maturity") or [])
                       if entry["value"] == min_days), None)
        until = bar.get("grid_maturity" + suffix)
        until_row = until[band_index] if until is not None and band_index < len(until) else None
        # The minimum's place in a cell's [choice] row: 0 for no minimum
        at = 0 if place is None else place + 1

        def movement(cid, ids):
            """
            The movement view's chunk of one scenario at the saved minimum, as chunkAt picks it.

            Args:
                cid (int | None): The scenario's rebalancing chunk id.
                ids (list | None): Its cell of the minimums' grid (None:
                    every minimum shows `cid`).

            Returns:
                int | None: The chunk id, or None where the page holds none.
            """
            if place is None or ids is None:
                return cid
            return ids[place] if place < len(ids) else None

        def until_id(cid, ids, cell):
            """
            One scenario's chunk at the saved days limit and minimum, as chunkAt picks it.

            Args:
                cid (int | None): The scenario's rebalancing chunk id.
                ids (list | None): Its cell of the minimums' grid.
                cell (list | None): Its cell of the "Rebalance until" grid
                    (None: every choice shows the movement chunk).

            Returns:
                int | None: The chunk id, or None where the page holds none.
            """
            if cell is None:
                return movement(cid, ids)
            entries = cell[choice] if choice < len(cell) else None
            return entries[at] if entries is not None and at < len(entries) else None

        # Without a minimum the minimums' grid is not read: every cell shows its own
        move_cells = (move_row if move_row is not None
                      else [[None] * len(cells) for cells in row])
        if choice is None or until_row is None or not any(
                until_id(cid, ids, cell) is not None
                for cells, mcells, ucells in zip(row, move_cells, until_row, strict=False)
                for cid, ids, cell in zip(cells, mcells, ucells, strict=False)):
            return 'this page cannot show that "Rebalance until" choice'
        until_label = bar["maturity"][choice]["label"]
    else:
        # No days limit is "maturity", named only where the page offers the
        # choices (elsewhere the select stays shut at it)
        until_label = (_UNTIL_OPTION_MATURITY if bar.get("grid_maturity") is not None
                       else None)
    if until_label is None:
        return f"choose Rebalance yes and {choices} in the filter bar to see it"
    return (f'choose Rebalance yes, {choices} and Rebalance until "{until_label}" in the '
            "filter bar to see it")


def _live_close_note(sweep: BacktestSweep, bar: dict | None,
                     shown: tuple[int | None, bool] | None, *, held_back: str) -> str:
    """
    Name the saved defaults' "Skip if closing within" choice, and how the filter bar shows it.

    "Skip if closing within" holds back every purchase (a new pair, or an
    add-on to a held one) when either market stops trading within that many
    days of the moment the bot looks. The run applied its own choice
    (BacktestSweep.buy_min_days_to_close) to every figure the page opens on;
    the bar's Skip if closing within menu shows the other choices the run
    worked out (the base block's "close" list), each at every band, Tier
    floors setting, k and size cap its grids hold ("grid_close" and, with
    the tiers off, "grid_close_off"), but with no rebalancing or selling:
    the bar shows those at the run's own choice only.

    The note is said only when the run recorded its own choice, as every run
    of run_backtest_sweep does. A hand-built sweep that recorded neither
    field gets none, since there a missing saved value
    (live_buy_min_days_to_close None) cannot be told from "off".

    Args:
        sweep (BacktestSweep): The run's sweep (live_buy_min_days_to_close,
            buy_min_days_to_close).
        bar (dict | None): _filter_payload's base block ("close" and the
            "grid_close" grids when the run carried the other choices), or
            None when the page has no filter bar.
        shown (tuple[int | None, bool] | None): Where the bar holds the live
            rule: its band's index in the bar (None when there is no bar) and
            whether the tier-on grid holds it. None when the page does not
            show the live rule, which the line has already said; then the
            note names the two choices and nothing more.
        held_back (str): Keyword-only. What the saved defaults also do that
            the page shows only at the run's own choice: "rebalancing",
            "selling", "rebalancing and selling", or "" for neither.

    Returns:
        str: "; the live defaults' Skip if closing within is 7 days, this
            run's own choice"; or, at another choice, "; the live defaults'
            Skip if closing within is 3 days, where this run's own choice is
            7 days" followed, where the line shows the rule, by ' — choose Skip
            if closing within "3 days" in the filter bar to see it' (then ",
            without the rebalancing, which the filter bar never shows at
            another choice" when held_back names something) or by why the
            page cannot show it; "" when the run recorded no choice of its own.

    Raises:
        Nothing. It only reads the sweep and the bar's entries.
    """
    own = sweep.buy_min_days_to_close
    if own is None:
        return ""
    # Both as the menu's own values: whole days, 0 for off (the run records
    # off as False, the saved defaults as None)
    own_days = 0 if own is False else own
    live_days = sweep.live_buy_min_days_to_close or 0
    note = f"; the live defaults' Skip if closing within is {_close_choice_label(live_days)}"
    if live_days == own_days:
        return f"{note}, this run's own choice"
    note += f", where this run's own choice is {_close_choice_label(own_days)}"
    if shown is None:
        return note
    if bar is None:
        return (f"{note} — this page's filter bar could not be built, so it does not show "
                "that choice")
    band, tier_on = shown
    choices = bar.get("close") or []
    grid = None
    if live_days in choices:
        place = choices.index(live_days)
        # The choice's [band][k][cap] grid: the tier-floors-off twin is null
        # without that view, and a choice's grid is null when its results
        # could not be read or simulated
        grids = bar.get("grid_close") if tier_on else bar.get("grid_close_off")
        grid = grids[place] if grids is not None and place < len(grids) else None
    row = (grid[band] if grid is not None and band is not None and 0 <= band < len(grid)
           else None)
    if row is None or not any(cid is not None for cells in row for cid in cells):
        return f"{note} — this page does not show that choice"
    without = (f", without the {held_back}, which the filter bar never shows at another "
               "choice" if held_back else "")
    return (f'{note} — choose Skip if closing within "{_close_choice_label(live_days)}" in '
            f"the filter bar to see it{without}")


def _live_rule_html(sweep: BacktestSweep | None, *, bar: dict | None) -> str:
    """
    Render the page-header line naming the saved live defaults' rule, and where this page shows it.

    Its own <p> under _run_settings_html's, never appended to it (tests pin that
    line's "</p>" suffix). It reads the BacktestSweep.live_* fields the run
    recorded from the saved live defaults before its fetch, never main.py's
    per-run overrides, and takes where the grid holds the rule from
    backtester._live_rule_view, as the run's log line does. For a saved
    category/tag filter (the categories and tags not to trade) it names what to tick in
    the bar's Exclude categories and Exclude tags menus to show it: the
    categories it keeps no pair of, and the tags it leaves out of each
    category it keeps only in part, or why the page cannot
    (_live_filter_ticks, _tick_phrase). When the saved defaults
    size at a k or per-trade cap other than this run's primary, it says so
    (backtester._live_sizing_note) and, where the page shows the rule, how
    its filter bar shows it at that sizing (_live_sizing_bar_clause). When
    the saved defaults rebalance held pairs or sell, which no primary does,
    it says so too, in that order (backtester._live_rebalance_note and
    _live_sell_note) and, where the page shows the rule, how the filter bar
    shows each: the Rebalance, Min. price movement and (on a page with
    those choices) "Rebalance until" choices that show the rebalancing, or
    why they cannot (_rebalance_choice_in_bar), and the Sell
    options that show the selling, if any (_sell_choice_in_bar). The page
    never shows selling together with rebalancing (Sell is shut while
    Rebalance is yes), so when the defaults do both, the rebalancing clause
    says so (or, on a page with no Rebalance view, that it has none), and
    the Sell clause offers the selling alone. Between the sizing note and
    the rebalancing one (the filter bar's order: Size cap, then Skip if
    closing within, then Rebalance) it names the saved "Skip if closing
    within" choice: whether it is this run's own, and otherwise where the
    bar shows it, or why the page cannot (_live_close_note).

    Args:
        sweep (BacktestSweep | None): The run's sweep payload, or None.
        bar (dict | None): Keyword-only, required. _filter_payload's base block, whose
            option texts the line names; None when the page has no filter bar.

    Returns:
        str: One <p>, its text escaped: the rule, any live filter and where (or
            whether) the page shows the rule, plus any ladder-departure,
            sizing, "Skip if closing within", rebalancing and selling
            notes; "Live rule: not
            recorded" when sweep is None, and backtester._LIVE_RULE_NONE's words when
            the run recorded no live rule.
    """
    style = '<p style="color:#616161; font-size:14px;">'
    if sweep is None:
        # No run's sweep reached this page, so there is nothing to say about one
        return style + "Live rule: not recorded</p>"
    view = _live_rule_view(sweep)
    if view is None:
        return style + html.escape(f"Live rule: {_LIVE_RULE_NONE}", quote=False) + "</p>"
    rule = describe_time_series_rule(sweep.live_tier_floors, sweep.live_spread_band)
    excluded, tags = sweep.live_exclude_categories, sweep.live_exclude_tags
    filtered = excluded is not None or tags is not None
    if filtered:
        rule += f"; category/tag filter ({_live_filter_text(excluded, tags)})"

    # What to tick in the bar's two menus to show a live filter
    # (ticks); when the bar cannot show it, why not (slices)
    ticks: _MenuTicks | None = None
    slices = ""
    if filtered and bar is None:
        slices = ("; this page's filter bar could not be built, so the live category/tag "
                  "filter cannot be shown")
    elif filtered:
        ticks = _live_filter_ticks(excluded, tags, bar)
        if not ticks.kept:
            # Every category excluded: the filter keeps no pair this run filed
            ticks = None
            slices = ("; no scenario of this run has a pair filed under the live "
                      "category/tag filter")
    # Tier floors off at a band no tier binds at: the tier-on cell holds it
    never_binds = ("" if sweep.live_tier_floors or not view.tier_floors else
                   " (no tier floor binds at this band, so off and on are one rule)")
    ladders = _live_rule_ladder_note(sweep)
    # Where the bar holds the live rule, for the sizing clause: (the band's index
    # in the bar, whether the tier-on grid holds it); None where the page does
    # not show the rule
    shown = None
    if view.where == _LIVE_RULE_NOT_SIMULATED:
        tail = "not simulated by this run"
    elif view.where == _LIVE_RULE_PRIMARY:
        chosen = "" if ticks is None else ", " + _tick_phrase(ticks, as_instruction=False)
        tail = f"this run's primary{never_binds}{chosen}{slices}{ladders}"
        # The primary is a tier-on cell, at the band the page was rendered at
        shown = (None if bar is None else bar["primary"][0], True)
    elif bar is None:
        tail = "not shown: this page's filter bar could not be built"
    else:
        # The bar relabels its bands when the tier floors go off (bands_off), so off is
        # named first
        band = sweep.live_spread_band
        label = _band_option(band) if view.tier_floors else _band_label(band)
        entries = bar["bands"] if view.tier_floors else (bar.get("bands_off") or [])
        index = next((i for i, e in enumerate(entries) if e["label"] == label), None)
        if index is None:
            tail = "not shown: this page's filter bar does not offer that scenario"
        else:
            option = entries[index]["option"]
            choices = ([f"Spread band {option}", f"Tier floors on{never_binds}"]
                       if view.tier_floors else ["Tier floors off", f"Spread band {option}"])
            tick_clause = ("" if ticks is None else
                           ", " + _tick_phrase(ticks, as_instruction=True))
            tail = (f"choose {', '.join(choices[:-1])} and {choices[-1]} in the filter bar"
                    f"{tick_clause}{slices}{ladders}")
            shown = (index, view.tier_floors)
    # The saved defaults' own sizing when it is not this run's, and where the bar shows it
    note = _live_sizing_note(sweep)
    sizing = f"{note}{_live_sizing_bar_clause(sweep, bar, shown)}" if note else ""
    # Rebalancing and selling, which no primary does: each said whenever the
    # saved defaults do it, with where the bar shows it only where the line
    # shows the rule at all
    rebalance_note = _live_rebalance_note(sweep)
    sell_note = _live_sell_note(sweep)
    # The saved "Skip if closing within" choice, and where the bar shows it;
    # at another choice than the run's own the bar shows no rebalancing or
    # selling, so the note says which of the two it leaves out
    held_back = " and ".join(name for name, said in (("rebalancing", rebalance_note),
                                                     ("selling", sell_note)) if said)
    close_note = _live_close_note(sweep, bar, shown, held_back=held_back)
    if rebalance_note and shown is not None:
        clause = _rebalance_choice_in_bar(
            bar, *shown, sweep.live_min_price_move,
            min_days=sweep.live_rebalance_min_days_to_maturity)
        # The bar never shows rebalancing together with selling (Sell is shut
        # while Rebalance is yes): with selling saved too, a page that holds
        # rebalancing runs still cannot show them beside it; a page with none
        # says so
        if sell_note and clause != _NO_REBALANCE_VIEW:
            clause = "this page cannot show rebalancing together with selling"
        rebalance_note += " — " + clause
    # Selling, likewise. With rebalancing saved too, the Sell options show the
    # selling alone
    if sell_note and shown is not None:
        choice = _sell_choice_in_bar(sweep, bar, *shown)
        seen = "the selling alone" if rebalance_note else "it"
        sell_note += (f" — choose {choice} in the filter bar to see {seen}" if choice is not None
                      else " — this page cannot show that Sell level and minimum of days")
    text = (f"Live rule ({_LIVE_RULE_LABEL}): {rule} — {tail}{sizing}{close_note}"
            f"{rebalance_note}{sell_note}")
    return f"{style}{html.escape(text, quote=False)}</p>"


def _risk_free_html(risk_free: RiskFreeRates | None, equity_df: pd.DataFrame) -> str:
    """
    Render the page-header line naming the risk-free rate every Sharpe and Sortino subtracts.

    Always renders a line (DR-66). Grey when the yields were downloaded this
    run, or none were supplied (0%); amber when a saved earlier download
    stands in; red when neither was available (0%). With rates it says what
    the yield is charged on (_rf_hurdle, _rf_hurdle_invested). Never raises
    on the download stamp: one with no UTC instant reads "at a time not
    recorded".

    Args:
        risk_free (RiskFreeRates | None): generate_dashboard's risk_free.
        equity_df (pd.DataFrame): The page's curve: the window the average
            yield (unscaled by the capital in open trades) is taken over.

    Returns:
        str: One <p> line.
    """
    term = RISK_FREE_BILL_TERM.lower()
    grey = "color:#616161; font-size:14px;"
    if risk_free is None:
        return (f'<p style="{grey}">Risk-free rate: none supplied — every Sharpe and '
                "Sortino ratio on this page subtracts 0%.</p>")
    if risk_free.latest is None:
        return ('<p style="color:#B71C1C; font-size:14px; font-weight:700;">'
                "Risk-free rate unavailable: the download from the Treasury's Fiscal Data "
                "API failed and no usable earlier download is saved, so every Sharpe and "
                f"Sortino ratio on this page subtracts 0% instead of the {term} bill's "
                "yield.</p>")
    first_day = risk_free.auctions[0][0]
    last_day, last_rate = risk_free.latest
    dates = list(equity_df["date"]) if len(equity_df) else []
    text = (f"Risk-free rate: the {term} Treasury bill's auction yield "
            f"({RISK_FREE_RATE_FIELD}, Treasury Fiscal Data) in force on each day — the "
            "latest auction on or before it — is subtracted in every Sharpe and Sortino "
            "ratio on this page, charged on the capital in open trades at each previous "
            "close: idle cash is taken to earn the same yield. The S&P 500 row, when "
            "shown, is fully invested and is charged the whole yield.")
    if dates:
        # The same per-day yields the ratios scale, averaged over the curve
        text += (f" The yield averaged {float(np.mean(risk_free.annual_on(dates))):.2%} "
                 "over this window.")
        # Timestamps on both sides: a hand-built curve may carry Timestamps,
        # which do not compare with a datetime.date
        if pd.to_datetime(dates).min() < pd.Timestamp(first_day):
            text += (f" The {term} bill was first auctioned on {first_day}; earlier days "
                     "use that auction's yield.")
    fetched_at = risk_free.fetched_at
    stamp = "at a time not recorded"
    if fetched_at is not None:
        try:
            # Labelled UTC, so shown in UTC whatever offset it was stamped in
            if fetched_at.tzinfo is not None:
                fetched_at = fetched_at.astimezone(UTC)
            stamp = fetched_at.strftime("%Y-%m-%d %H:%M UTC")
        except (OverflowError, ValueError):
            # No UTC instant (astimezone overflows): the page is still written
            pass
    if risk_free.source == SOURCE_CACHE:
        return ('<p style="color:#E65100; font-size:14px; font-weight:700;">'
                + html.escape(text + " The download failed: these are the yields "
                              f"downloaded {stamp}, whose latest auction ({last_day}, "
                              f"{last_rate:.3%}) stands for every day after it.",
                              quote=False) + "</p>")
    return (f'<p style="{grey}">' + html.escape(
        text + f" Latest auction {last_day}: {last_rate:.3%} (downloaded {stamp}).",
        quote=False) + "</p>")


def _starting_balance_text(initial_balance: float, source: str | None) -> str:
    """
    Render the header's starting balance, with where it came from when that is known.

    The starting balance is the amount the simulation starts with; the
    page's total return and cumulative-return charts are measured from it.
    backtest.py passes one of three sources: the Kalshi account's value when
    the run started ("the account's value at <time> UTC: cash $X + open
    positions $Y"), its cash alone when Kalshi's positions value could not be
    read ("the account's cash at <time> UTC; its open positions' value could
    not be read"), or "set by --balance". Anything but a non-empty str (a
    test, or another script calling generate_dashboard) shows the amount
    alone.

    Args:
        initial_balance (float): The starting balance in dollars.
        source (str | None): Where the amount came from, or None.

    Returns:
        str: The text with &, < and > escaped for the page, such as
            "$211.42 (the account's value at 2026-10-02 21:30 UTC: cash
            $116.15 + open positions $95.27)", or "$10,000.00" with no source.
    """
    text = f"${initial_balance:,.2f}"
    if isinstance(source, str) and source:
        text += f" ({source})"
    # Page text, not an attribute value: quotes need no escaping
    return html.escape(text, quote=False)


def _entry_checkpoint_html(sweep: BacktestSweep | None) -> str:
    """
    Render the page-header line naming the weekly moment at which the run opened its trades.

    That moment is config.SCHEDULED_RUN, recorded as
    BacktestSweep.entry_checkpoint; the live bot runs at other times
    (config.SCHEDULER_RUN_TIMES), so the line says so. generate_dashboard()
    prints this line under the run-settings line. Anything but a non-empty
    str (no sweep, a hand-built sweep, a test stand-in) reads "not recorded".
    When the run applied "Skip if closing within"
    (BacktestSweep.buy_min_days_to_close holds its days), the line adds that
    the run bought only contracts closing at least that many days after the
    checkpoint; with the rule off or not recorded it adds nothing.

    Args:
        sweep (BacktestSweep | None): The run's sweep payload, or None.

    Returns:
        str: One grey <p> line: "Entry checkpoint: <label>, once a week (live
            runs are at other times)", or "Entry checkpoint: not recorded".
            With the rule on, the first is followed by "; buys only
            contracts closing at least N days after it" and the second by
            ". Buys only contracts closing at least N days after the
            checkpoint."
    """
    label = None if sweep is None else getattr(sweep, "entry_checkpoint", None)
    recorded = isinstance(label, str) and bool(label)
    if recorded:
        text = f"{html.escape(label)}, once a week (live runs are at other times)"
    else:
        text = "not recorded"
    # "Skip if closing within": a number of days when the run applied it,
    # False when it was off, None when not recorded (a bool is not a number here)
    days = None if sweep is None else getattr(sweep, "buy_min_days_to_close", None)
    if isinstance(days, int) and not isinstance(days, bool) and days > 0:
        span = f"{days} day{'' if days == 1 else 's'}"
        # With no checkpoint named, "it" would point at nothing, so the
        # clause is a sentence of its own that names the checkpoint
        text += (f"; buys only contracts closing at least {span} after it" if recorded
                 else f". Buys only contracts closing at least {span} after the checkpoint.")
    return f'<p style="color:#616161; font-size:14px;">Entry checkpoint: {text}</p>'


def _snapshot_day(stamp: object) -> str | None:
    """
    The calendar day of a depth snapshot's ISO UTC time.

    Args:
        stamp (object): A snapshot time such as "2026-10-02T21:30:00Z".

    Returns:
        str | None: "2026-10-02", or None when stamp is not a string that
            starts with a real date.
    """
    if not isinstance(stamp, str):
        return None
    try:
        return date.fromisoformat(stamp[:10]).isoformat()
    except ValueError:
        return None


def _fills_html(sweep: BacktestSweep | None) -> str:
    """
    Render the page-header line saying how the run's trades filled.

    Reads the run's primary scenario: how many of its trades walked a modeled
    order book (BacktestTrade.book_walked) and how many filled at the top of
    the book for want of depth data, beside the snapshots the book's depth
    came from (BacktestSweep.depth_model). A run with no depth model gets a
    red line, since every trade then filled at the top of the book, in any
    size. The count follows the primary scenario only: the filter bar's
    other scenarios fill their own trades.

    Args:
        sweep (BacktestSweep | None): The run's sweep payload, or None.

    Returns:
        str: One <p> line. "Fills: not recorded" with no sweep; a red
            "Fills: no usable depth snapshot ..." line with no depth model;
            otherwise a grey "Fills: N of T trades walked a modeled order
            book (S snapshots, taken <first> to <last>); K at the top of the
            book (no depth data)" line.
    """
    grey = '<p style="color:#616161; font-size:14px;">'
    if sweep is None:
        return f"{grey}Fills: not recorded</p>"
    model = sweep.depth_model
    if model is None:
        return ('<p style="color:#B71C1C; font-size:14px; font-weight:700;">'
                "Fills: no usable depth snapshot — every trade fills at the top of the "
                "book, in any size (see the log; run python3 -m kalshi_betting.depth_model "
                "snapshot)</p>")
    trades = sweep.primary.trades
    walked = sum(1 for t in trades if t.book_walked)
    first, last = _snapshot_day(model.first_taken), _snapshot_day(model.last_taken)
    if first is None or last is None:
        taken = ""
    elif first == last:
        taken = f", taken {first}"
    else:
        taken = f", taken {first} to {last}"
    snapshots = f"{model.snapshots} snapshot{'' if model.snapshots == 1 else 's'}{taken}"
    return (f"{grey}Fills: {walked} of {len(trades)} trades walked a modeled order book "
            f"({snapshots}); {len(trades) - walked} at the top of the book "
            "(no depth data)</p>")


def _extra_data_html(sweep: BacktestSweep | None) -> str:
    """
    Render the page-header line naming the extra data the run read and what its checks found.

    Read off the sweep: whether the run used each market's scheduled close
    (and how many pair markets had one), the stale-quote check's limit, the
    volume cap, the fee multipliers charged as listed
    (config.CONFIRMED_FEE_MULTIPLIERS, read when the page is built), and
    the integrity checks over the pair markets (BacktestSweep.
    extra_data_report). A switch that was off reads "off", and one the sweep
    does not record reads "not recorded". The integrity part is red, naming
    each failing check, when any check failed; Kalshi's crossed candles are
    named in grey, since they are Kalshi's own data, not a failure.

    Args:
        sweep (BacktestSweep | None): The run's sweep payload, or None.

    Returns:
        str: One <p> line starting "Extra data: ".
    """
    grey = '<p style="color:#616161; font-size:14px;">'
    if sweep is None:
        return f"{grey}Extra data: not recorded</p>"
    report = getattr(sweep, "extra_data_report", None)
    scheduled = getattr(sweep, "scheduled_close", None)
    if scheduled is True:
        if report is not None and report.scheduled_close_markets is not None:
            scheduled_text = (f"scheduled close on ({report.scheduled_close_markets} of "
                              f"{report.pair_markets} pair markets)")
        else:
            scheduled_text = "scheduled close on"
    elif scheduled is False:
        scheduled_text = "scheduled close off"
    else:
        scheduled_text = "scheduled close not recorded"
    stale = getattr(sweep, "stale_quote_max_age", None)
    if stale is False:
        stale_text = "stale-quote check off"
    elif isinstance(stale, (int, float)) and not isinstance(stale, bool):
        stale_text = f"stale-quote check {stale / 3600:g} h"
    else:
        stale_text = "stale-quote check not recorded"
    share = getattr(sweep, "max_volume_share", None)
    if share is False:
        volume_text = "volume cap off"
    elif isinstance(share, (int, float)) and not isinstance(share, bool):
        volume_text = f"volume cap {share * 100:g}%"
    else:
        volume_text = "volume cap not recorded"
    confirmed = ", ".join(f"{m:g}" for m in sorted(_config.CONFIRMED_FEE_MULTIPLIERS,
                                                   reverse=True))
    fees_text = f"fees by series (multipliers confirmed: {confirmed})"
    if report is None:
        integrity_text = "integrity: not recorded"
    else:
        failing = [(name, count) for name, count in report.integrity_failures if count]
        if failing:
            named = ", ".join(f"{html.escape(str(name))} {count}" for name, count in failing)
            integrity_text = ('<span style="color:#B71C1C; font-weight:700;">integrity: '
                              f"{len(failing)} check{'' if len(failing) == 1 else 's'} "
                              f"fail ({named} pair markets)</span>")
        else:
            integrity_text = "integrity: all checks pass"
        integrity_text += (f"; crossed candles in Kalshi's data: {report.anomaly_markets} "
                           f"markets, {report.anomaly_hours} hours (reported, not a failure)")
    return (f"{grey}Extra data: {scheduled_text} | {stale_text} | {volume_text} | "
            f"{fees_text} | {integrity_text}</p>")


def _corpus_provenance_html(sweep: BacktestSweep | None) -> str:
    """
    Render the page-header line saying what settled-market corpus the run read.

    DR-13 and M3 of the 2026-09-24 review. The Period line above it prints
    start_date → today because the equity curve runs to today, and the corpus
    holds no market settled after its assembly. Every run brings its corpus
    up to date — a cache from an earlier UTC day is extended through today —
    so a cached corpus is at most a few hours old, and this line says which
    it was: assembled by this run, extended through today by this run (with
    the full assembly it was extended from), served from a cache an earlier
    run assembled the same UTC day, or served as an earlier day's cache that
    could not be brought up to date (CorpusProvenance.stale: the cutoff read
    or the extension failed, and the log's WARNING says why).

    Always renders a line, healthy or not — absence must never be the only
    signal (DR-66). The archive cutoff at assembly is information only: a
    market settled after it is priced from Kalshi's live candlestick
    endpoint, so the red "structurally 0-trade" banner this page used to
    carry is gone.

    Args:
        sweep (BacktestSweep | None): The run's sweep payload, or None.

    Returns:
        str: One grey <p> line. "not recorded" when there is no sweep or it
            carries no provenance (the window's fetch was skipped, a stubbed
            corpus, a hand-built sweep).
    """
    prov: CorpusProvenance | None = None if sweep is None else sweep.corpus_provenance
    grey = '<p style="color:#616161; font-size:14px;">'
    if prov is None:
        return (
            f"{grey}Settled-market corpus: assembly time and archive cutoff not "
            "recorded for this run (no sweep was passed to the report, the "
            "window's fetch was skipped, or the corpus did not come from an "
            "assembled cache).</p>"
        )
    if prov.assembled_at is None:
        assembled = "assembly time not recorded"
    else:
        assembled = (f"assembled {prov.assembled_at:%Y-%m-%d %H:%M} UTC — it holds "
                     "no market settled after that")
    if prov.full_assembly_at is not None:
        assembled += (f" (extended day by day since a full assembly of "
                      f"{prov.full_assembly_at:%Y-%m-%d %H:%M} UTC)")
    if prov.stale:
        source = ("served as an earlier day's cache: it could not be brought up to "
                  "date this run (see the log); --no-cache re-assembles it in full")
    elif prov.from_cache:
        source = ("served from an earlier run's cache, assembled earlier today; "
                  "--no-cache re-assembles it in full")
    elif prov.full_assembly_at is not None:
        source = "extended through today by this run"
    else:
        source = "assembled by this run"
    cutoff = ("archive cutoff at assembly: not recorded" if prov.archive_cutoff is None
              else f"archive cutoff at assembly: {prov.archive_cutoff:%Y-%m-%d}")
    return (f"{grey}Settled-market corpus: {html.escape(assembled)} "
            f"({html.escape(source)}) | {html.escape(cutoff)}</p>")


# The scenario explorer's tier-floors-off banner opens on this HTML, so none
# of its figures can be read as the run's own: what "off" replaces (the entry
# threshold max(tier, floor), and nothing else — backtester._find_entry with
# tier_floors False), what still applies, where it changes nothing, and what
# live trading follows (_LIVE_TIER_FLOORS_READ) — the tiers and the gap cap
# named from config (_TIER_FLOORS, MAX_DEADLINE_GAP_DAYS), never as literals.
_SCENARIO_TIER_OFF_LEAD = (
    "<b>Tier floors off:</b> each band's own floor replaces max(tier, floor) as the "
    f"time-series entry threshold, without the {_TIER_FLOORS} deadline-gap tier floors: "
    "pB − pA of at least the floor, and pA + nB of at most 1 − the floor. The band's "
    f"ceiling, the {MAX_DEADLINE_GAP_DAYS}-day deadline-gap cap, the positive-spread rule "
    "(pB above pA), the fee check and the Kelly gate still apply. A band whose floor sits "
    "at or above both tiers was not simulated again, since they never bind there: its "
    f"cells are its run with them on. Live trading follows {_LIVE_TIER_FLOORS_READ}. ")

# The scenario explorer's tier-floors-off heatmap title (on every metric) and
# k-hat table title end on this.
_SCENARIO_TIER_OFF_SUFFIX = " — tier floors off"

# The scenario explorer's status line names a size cap with the tier floors
# off as the cap's _cap_text followed by this phrase (and with them on, by
# nothing): the script words none of it, reading both from the base block.
_SCENARIO_TIER_OFF_PHRASE = " with the tier floors off"

# The scenario explorer's status line when a size cap with the tier floors
# off is chosen that the run never simulated (every cap but the run's own
# when the page could not read a tier-floors-off size-cap sweep, or the run
# carries none): {failed} is that cap and
# setting, {shown} the one the section still shows — the script puts every
# select back on it, as it does for a block that cannot be unpacked.
_SCENARIO_TIER_OFF_MISSING = ("{failed} was not simulated by this run; the explorer "
                              "still shows {shown}.")

# Shown in the explorer's place when neither the page's walk nor the sweep's
# own eager points could build its data (DR-66: a lost section says so)
_EXPLORER_UNAVAILABLE_HTML = (
    '<p id="scn-unavailable" style="color:#B71C1C; font-size:14px; font-family:sans-serif;">'
    "The Scenario Explorer could not be built for this run (the log names the error); "
    "every other section is unaffected.</p>")

# Shown above the explorer's banner when its data had to be rebuilt from the
# sweep's own eager points (its visitor failed, or the walk never reached it)
# although the run carried a size-cap sweep: the section then offers the
# run's own cap alone, and says so on the page as well as in the log (DR-66)
_EXPLORER_OWN_CAP_HTML = (
    '<p id="scn-own-cap" style="font-family:sans-serif;font-size:13px;color:#616161;">'
    "The Scenario Explorer's figures at the other per-trade size caps could not be built "
    "(the log names the error): it shows the run's own size cap only.</p>")


def _explorer_banner(n_cells: int, n_points: int, returns: list, halves: list,
                     cap: float | None, *, lead: str = "") -> str:
    """
    Build the scenario explorer's fragility banner for one size cap.

    Every figure is the headline (time-series) population's at that cap: the
    share of its cells with a positive total return, and the split-half rank
    correlation (Spearman) of its checked cells' H1 vs H2 returns — over the
    cells whose two halves BOTH had entries, since an empty half's 0.0 is not
    a return — and the sentence this section exists to put on the page: the
    best of that many correlated cells overstates what a reader should
    expect, where "that many" counts the cells the heatmap shows a value in
    at this cap, never the whole grid. The same function builds the
    tier-floors-off banner, over the grid with the tier floors off (a binding
    band's tier-off cells, every other band's tier-on ones), opening on
    _SCENARIO_TIER_OFF_LEAD.

    Args:
        n_cells (int): Cells of the grid with an "all" point at this cap.
        n_points (int): Scenario points at this cap across the four
            populations (_SCENARIO_POPULATIONS).
        returns (list): The total return (None when undefined) of every cell
            with a headline point, row-major — its length is the cell count
            the heatmap shows a value in.
        halves (list): (h1, h2) of every such cell whose point carries a
            split-half check, row-major; a half is None when it had no entries.
        cap (float | None): The size cap (named as its select names it,
            _cap_option).
        lead (str): Keyword-only. HTML the banner opens on — Python's own
            (_SCENARIO_TIER_OFF_LEAD for the tier-floors-off banner), never
            data. "" (default) for the tier-on banner.

    Returns:
        str: The banner's <div>, every name escaped.
    """
    n_headline = len(returns)
    finite_returns = [r for r in returns if r is not None and math.isfinite(r)]
    positive_share = (sum(1 for r in finite_returns if r > 0) / len(finite_returns)
                      if finite_returns else None)
    # _spearman drops any pair with a None, so the correlation is over the
    # cells whose two halves both had entries
    corr = _spearman([h1 for h1, _ in halves], [h2 for _, h2 in halves])
    n_empty_half = sum(1 for h1, h2 in halves if h1 is None or h2 is None)
    if corr is not None:
        corr_txt = f"{corr:+.3f}"
        if n_empty_half:
            corr_txt += (f" (over the {len(halves) - n_empty_half} of {len(halves)} cells "
                         "whose two halves both had entries)")
    elif n_empty_half:
        corr_txt = ("not measurable — the split date leaves a half without entries in "
                    f"{n_empty_half} of the {len(halves)} cells")
    else:
        corr_txt = "not enough data"
    share_txt = f"{positive_share:.1%}" if positive_share is not None else "—"
    coverage_txt = ("" if n_headline == n_cells else
                    f"; {n_headline} of the {n_cells} cells have a time-series entry and "
                    "the rest are blank on the heatmap")
    best_txt = (f"The best of {n_headline} correlated cells overstates what you should expect."
                if n_headline else
                "No cell has a time-series entry, so nothing on this grid measures the band "
                "or k.")
    headline_label = _POPULATION_LABELS[_HEADLINE_POPULATION]
    return (
        "<div style='background:#FFF3E0;border:1px solid #FFB74D;border-radius:8px;"
        "padding:12px 16px;margin:12px 0;font-family:sans-serif;font-size:14px;"
        "color:#5D4037;'>"
        + lead
        + f"<b>{n_cells} band x k cells computed</b> ({n_points} scenario "
        "points across the time-series, all, ladder and cross-event populations, at "
        f"size cap {html.escape(_cap_option(cap))}{coverage_txt}). Every figure in this banner, the "
        f"heatmap and the equity curve is the <b>{html.escape(headline_label)}</b> "
        "population's; the KPI table below labels each row with its own population. "
        f"{share_txt} of the cells with a measurable return had a positive total return. "
        f"Split-half rank correlation (Spearman) of cell returns, H1 vs H2: {corr_txt}. "
        f"{best_txt}</div>"
    )


def _section_scenario_explorer(
    sweep: BacktestSweep | None,
    explorer: "_ExplorerData | None" = None,
    *,
    unavailable: bool = False,
    own_cap_only: bool = False,
    risk_free: RiskFreeRates | None = None,
) -> str:
    """
    Build the "Scenario Explorer" HTML section.

    Renders every (spread band, k, per-trade size cap) scenario of a band
    sweep — each cell with standalone "all" / "time_series" / "ladder" /
    "cross" simulations — so that choosing a band, k and cap from a backtest
    happens with the grid's fragility on screen rather than from one
    flattering cell. Its data (_ExplorerData) comes from the page's ONE walk
    over the grid (_ExplorerVisitor, beside the filter bar's visitors), so a
    size-cap sweep's cells are simulated once for the whole page; built
    without one — the direct call, or a walk whose explorer visitor failed —
    it walks the sweep's own eager points at the run's own cap instead
    (_explorer_from_sweep). Either way every figure is computed on curves
    cut to the page's last date (_walk_grid's _cut_to_axis): a cell
    simulated on a later UTC day than the primary (a band sweep crossing
    00:00 UTC) carries one flat row more, which would move its Sharpe and
    Sortino, so the explorer shows each cell over the same span as the filter
    bar shows it — its figures there and here are one computation.

    The heatmap, the banner and the equity curve all read ONE population,
    _HEADLINE_POPULATION — "time_series", every time-series entry (ladders +
    cross-event) simulated alone, the entries the band and k act on — and
    say so on the page. The backtest simulates time-series pairs only, so a
    run's "all" cells hold the same entries; they keep their own KPI row. A
    cell with no time-series entry has no time-series point and reads "—"
    everywhere below; nothing falls back to "all". In order:

      1. A fragility banner for the size cap shown (_explorer_banner): how
         many band x k cells were computed at that cap (and, when some have
         no time-series entry, how many do), the share of time-series cells
         with a positive total return, the split-half rank correlation of
         their H1 vs H2 returns, and the sentence this section exists to put
         on the page — the best of that many correlated cells overstates
         what a reader should expect.
      2. A band (row) x k (column) heatmap of the time-series population
         (div id "scn-heatmap"), titled with it and with the size cap, and a
         scripted "Heatmap metric" <select> (id "scn-metric") over eleven
         metrics (_EXPLORER_METRICS): mean per trade (the default), median
         per trade, total return, Sharpe ratio (365-day base; blank on a cell
         with no trade), H1 return, H2 return, trade count, empirical k-hat,
         k-hat − k, and the Brier score and log loss of the forecast k × mid
         spread. Each change is one Plotly.update of the trace's z,
         colour scale, centre, hover and hover data AND the title together,
         read from the packed blocks — a native `updatemenus` dropdown bakes
         one matrix per metric into the figure and could not follow the size
         cap. Row labels read "max(tier,<floor>)-<ceiling>" (_row_label). A
         half with no entries reads null ("—") in the H1/H2 views. The
         k-hat view repeats each band's POOLED k-hat
         (BacktestSweep.calibrations_by_band) across every k column, because
         k-hat is measured over the band's entries and cannot depend on k
         (or on the cap); it is centred on the primary k and its hover shows
         the entries pooled. The k-hat − k view is that pooled k-hat minus
         the column's k, rounded as the k-hat cards round it
         (_khat_delta_value) and coloured as they are — positive, the sizer
         sized too big, red ("RdBu_r"); the k-hat view uses the same scale,
         so a band whose k-hat sits above the run's k is red in both views
         (the heatmap's negative side is blue where a card is green). A band
         with no calibration reads null in both. The same pooled figures
         follow as a static one-row-per-band table ("Empirical k-hat by
         spread band", in div "scn-khat-on").
      3. Three <select>s (band, k, size cap — ids "scn-band-select",
         "scn-k-select", "scn-cap-select"), preselected to the primary
         scenario and marked "(primary)" — and, when the grid carries a
         tier-floors-off view (below), a fourth after the band's, "Tier
         floors" (id "scn-tier-select", the filter bar's options, title and
         "on" / "off" values) — rendered disabled until the script has
         unpacked its data, driving — through the small inline script
         _SCENARIO_EXPLORER_JS — a KPI table with one row per population,
         each labelled from _POPULATION_LABELS (Time-series, with a sub-row of
         its H1/H2 and top-event figures; Ladders; Cross-event; All trades —
         the run's actual result — with its own sub-row), the selected band's
         own calibration table, and the time-series equity curve (rendered
         once for the primary scenario via _fig_html(div_id="scn-equity")
         and redrawn in place by a
         Plotly.update that autoranges both axes and titles it for the Tier
         floors setting, so a zoom never carries into another view). The
         page-wide filter bar's script moves these selects to the scenario
         it shows (window.dashScenarioSelect, matched by option label, and by
         its Tier floors choice) — each only when the bar's label on its axis
         changes, so a choice made here survives a category or tag change
         and a bar change on another axis, and an axis whose bar label the
         explorer refused (a cap never simulated with the tiers off) is
         applied again on the bar's next change to any axis; they stay
         usable on their own. A
         native updatemenus dropdown cannot express independent axes of
         selection, which is why this part is scripted.

    The tier-floors-off view (#68's, re-expressed on this grid): when the
    walk's grid carries the band sweep's tier-floors-off family
    (_GridSource.tier_binds — the test the filter bar starts from, so the
    two classify every band alike) and a size cap has off cells, the
    section offers the Tier floors select above. With it off, a band the
    tiers bind at reads its own tier-off points (BacktestSweep.
    tier_off_scenarios, only points stamped tier_floors False) and its
    tier-off calibration, and every other band its tier-on cells and
    calibration, since the tiers never bind there; the heatmap's rows are
    labelled with backtester._band_label's bare "<floor>-<ceiling>" (the
    floor alone gated those runs), its titles, the curve's title and the
    hidden k-hat table's title ("scn-khat-off") end on
    _SCENARIO_TIER_OFF_SUFFIX, and the banner opens on
    _SCENARIO_TIER_OFF_LEAD and counts that grid — its "(N scenario points"
    included. A cell the family lacks reads "—", as a missing tier-on one
    does, and so does a calibration it lacks. A size cap has an off view
    when the walk handed the visitor off cells there: every cap when the grid
    reads them from the tier-floors-off size-cap sweep
    (BacktestSweep.tier_off_cap_sweep), the run's own alone otherwise (no
    such sweep, or one the page could not use). Choosing a cap without one
    with the tiers off is refused, and the status line says so in Python's
    words (_SCENARIO_TIER_OFF_MISSING). Without a complete family
    there is no select, no hidden table and no off block, and the section
    is exactly what a run without the family renders.

    Every number the script reads comes from packed blocks
    (_packed_json_script for the base block, _packed_text_script for each
    cap's, which is assembled as text — one encoding: gzip + base64, whose
    alphabet has no "<", so no
    Kalshi-controlled ticker in them can close the <script> element early;
    strict JSON, a non-finite value shipped as null and rendered "—"): one
    base block (id "scn-data": the axes, their labels, the populations, the
    date axis, each band's calibration rows, the metric specs and the two
    cap-independent k-hat matrices, the primary [band, k, cap] indexes, the
    band select's texts and the curve's titles under each Tier floors
    setting, and — with a tier-floors-off view — which bands the tiers bind
    at, which caps have an off block, the off band labels, calibrations and
    k-hat matrices and the status line's words; each of those null
    without one), one block per size cap (id "scn-cap-<i>": every cell's
    per-population figures — the headline one with its curve as change
    points on the explorer's axis (_equity_axis) — the banner, the cap's
    seven matrices and the eleven heatmap titles) and one tier-floors-off
    block per size cap the grid has off cells at (id "scn-off-cap-<i>": a
    binding band's row of off cells, null for every other band, and that
    grid's banner, seven matrices and eleven titles). Only the base block and
    the primary cap's are unpacked as the page loads; another cap's when it
    is chosen, and an off block when the tier floors are chosen off at its
    cap. The run's primary band and ladder setting are not
    repeated here — they are on the page header (_run_settings_html), since
    they shape every section.

    Args:
        sweep (BacktestSweep | None): The sweep payload from
            backtester.run_backtest_sweep(). None renders "No sweep for this
            run." — the same shape _section_interval_discount's None branch
            takes, and deliberately free of any "strike-blind" /
            "Outcome-label coverage" text, since that caveat belongs to a
            sweep this run never produced. A sweep with no scenarios — or
            whose data says the band sweep did not run (a size-cap sweep
            without its checks), whatever the walk produced — renders a
            one-line note naming the cause (_scenario_explorer_empty_reason).
        explorer (_ExplorerData | None): The data the page's walk built
            (_ExplorerVisitor.payload). None (default) builds it from the
            sweep's own eager points (_explorer_from_sweep), which raises
            what that build raises.
        unavailable (bool): Keyword-only. Neither the walk nor the eager
            fallback could build the data (generate_dashboard logged why):
            the section is a notice (_EXPLORER_UNAVAILABLE_HTML), and the
            page is still written.
        own_cap_only (bool): Keyword-only. The data is the sweep's own eager
            points standing in for a size-cap sweep the walk could not build
            it from (generate_dashboard logged why): a grey line above the
            banner says the section shows the run's own size cap only
            (_EXPLORER_OWN_CAP_HTML). False (default) adds nothing.
        risk_free (RiskFreeRates | None): Keyword-only. The rates the
            fallback build's Sharpe and Sortino subtract
            (_explorer_from_sweep); the walk's data already carries them.
            None (default) subtracts nothing.

    Returns:
        str: Self-contained HTML section string.
    """
    title = _SECTION_STYLE.format(title="Scenario Explorer")

    if sweep is None:
        return title + "<p>No sweep for this run.</p>"
    empty = ("<p>No scenarios were computed: "
             f"{_scenario_explorer_empty_reason(sweep)}.</p>")
    if not sweep.scenarios:
        return title + empty
    if unavailable:
        return title + _EXPLORER_UNAVAILABLE_HTML
    # The walk's data, or the sweep's own eager points at the run's own cap
    data = (explorer if explorer is not None
            else _explorer_from_sweep(sweep, risk_free=risk_free))
    if not data.checks:
        # The band sweep did not run for the grid walked: no populations to
        # compare, whatever the walk produced
        return title + empty
    base = data.base
    pb, pk, pc = base["primary"]
    headline_label = _POPULATION_LABELS[_HEADLINE_POPULATION]

    # ── Heatmap: band rows x k columns at the primary cap and the first
    # metric; the script swaps in every other (Plotly.update) ────────────────
    first = base["metrics"][0]

    def matrix(name: str) -> list:
        """
        One of the primary cap's heatmap matrices, or a cap-independent one.

        Args:
            name (str): A matrix key.

        Returns:
            list: matrix[band][k].
        """
        return data.matrices[name] if name in data.matrices else base["matrices"][name]

    hfig = go.Figure()
    hfig.add_trace(go.Heatmap(
        z=matrix(first["key"]), x=base["k_labels"], y=base["band_labels"],
        customdata=matrix(first["custom"]), colorscale=first["colorscale"],
        zmid=first["zmid"], hovertemplate=first["hover"],
    ))
    # The title names the population and the cap, on every metric (each
    # redraw re-sets it), so a screenshot of the heatmap alone still says
    # whose cells these are
    hfig.update_layout(title=data.titles[0], xaxis_title="k", yaxis_title="Spread band")
    metric_select = (
        "<div style='font-family:sans-serif;font-size:14px;margin:8px 0;'>"
        '<label>Heatmap metric: <select id="scn-metric" disabled autocomplete="off">'
        + "".join(f'<option value="{i}"{" selected" if i == 0 else ""}>'
                  f'{html.escape(m["label"])}</option>'
                  for i, m in enumerate(base["metrics"]))
        + "</select></label></div>"
    )

    # ── Empirical k-hat for EVERY band at once (the heatmap's k-hat metric in
    # table form, with the counts behind it). One row per band, pooled over
    # that band's time-series entries; the per-gap-bucket breakdown of the
    # SELECTED band stays in the calibration table the selects drive. ───────
    def fmt(value, spec: str) -> str:
        """
        Format one figure of the k-hat table.

        Args:
            value (float | None): The figure.
            spec (str): A format spec.

        Returns:
            str: The figure, or "—" when undefined.
        """
        return "—" if value is None or not math.isfinite(value) else format(value, spec)

    def khat_table(labels: list[str], pooled_rows: tuple, suffix: str = "") -> str:
        """
        One Tier floors setting's "Empirical k-hat by spread band" table.

        Args:
            labels (list[str]): Each band's row label under that setting.
            pooled_rows (tuple): Each band's pooled k-hat row, or None.
            suffix (str): Appended to the table's title ("" with the tier
                floors on, _SCENARIO_TIER_OFF_SUFFIX off).

        Returns:
            str: The table, in an open <details>.
        """
        td = "<td style='padding:4px 12px;'>"
        khat_rows = "".join(
            "<tr style='border-bottom:1px solid #E0E0E0'>"
            + td + html.escape(label) + "</td>"
            + td + ("—" if p is None else str(p.n)) + "</td>"
            + td + fmt(None if p is None else p.realised_rate, ".4f") + "</td>"
            + td + fmt(None if p is None else p.mean_implied, ".4f") + "</td>"
            + td + fmt(None if p is None else p.empirical_k, ".3f") + "</td></tr>"
            for label, p in zip(labels, pooled_rows, strict=True)
        )
        return (
            "<details open style='font-family:sans-serif;font-size:13px;margin:8px 0 16px;'>"
            f"<summary><b>Empirical k&#770; by spread band{html.escape(suffix)}</b> "
            "(pooled over each band's "
            f"time-series entries; the same at every k and size cap — compare with the "
            f"primary k = {sweep.primary.k:.3f})</summary>"
            "<table style='border-collapse:collapse;margin-top:8px;width:auto;'>"
            "<tr style='background:#E8F5E9;font-weight:bold;'>"
            "<th style='padding:6px 12px;'>Spread band</th>"
            "<th style='padding:6px 12px;'>n</th>"
            "<th style='padding:6px 12px;'>Realised in-between rate</th>"
            "<th style='padding:6px 12px;'>Mean implied gap</th>"
            "<th style='padding:6px 12px;'>Pooled k&#770;</th></tr>"
            + khat_rows + "</table></details>"
        )

    # The tier-on table, and — with a tier-floors-off view — the tier-off
    # one, hidden: the script shows the one for the Tier floors setting drawn
    khat_tables = ('<div id="scn-khat-on">'
                   + khat_table(base["band_labels"], data.pooled) + "</div>")
    if data.tier_select:
        khat_tables += ('<div id="scn-khat-off" style="display:none">'
                        + khat_table(base["band_labels_off"], data.pooled_off,
                                     _SCENARIO_TIER_OFF_SUFFIX)
                        + "</div>")

    # ── The <select>s, preselected to (and marking) the primary scenario ─────
    def options(labels: list[str], primary: int) -> str:
        """
        One select's options, the run's own selected and marked.

        Args:
            labels (list[str]): The axis' option labels.
            primary (int): The primary index on that axis.

        Returns:
            str: The <option> elements, labels escaped.
        """
        return "".join(
            f'<option value="{i}"{" selected" if i == primary else ""}>'
            f'{html.escape(lbl)}{" (primary)" if i == primary else ""}</option>'
            for i, lbl in enumerate(labels)
        )

    # The Tier floors select, beside the band's as on the filter bar — only
    # when the section has a tier-floors-off view (a page without the family
    # renders none, and the bar's summary line then says the explorer does
    # not follow its Tier floors choice). Its options, title and values are
    # the bar's (_TIER_OPTION_ON / _OFF, _TIER_SELECT_TITLE; "on" / "off",
    # the values the bar hands window.dashScenarioSelect)
    tier_select = ""
    if data.tier_select:
        tier_select = (
            "&nbsp;&nbsp;"
            '<label>Tier floors: <select id="scn-tier-select" disabled autocomplete="off" '
            f'title="{html.escape(_TIER_SELECT_TITLE)}">'
            f'<option value="on" selected>{html.escape(_TIER_OPTION_ON)}</option>'
            f'<option value="off">{html.escape(_TIER_OPTION_OFF)}</option>'
            "</select></label>")
    selects = (
        "<div style='font-family:sans-serif;font-size:14px;margin:16px 0;'>"
        '<label>Spread band: <select id="scn-band-select" disabled autocomplete="off">'
        + options(base["band_labels"], pb) + "</select></label>"
        + tier_select
        + "&nbsp;&nbsp;"
        '<label>k: <select id="scn-k-select" disabled autocomplete="off">'
        + options(base["k_labels"], pk) + "</select></label>"
        "&nbsp;&nbsp;"
        '<label>Size cap: <select id="scn-cap-select" disabled autocomplete="off">'
        + options(base["cap_labels"], pc) + "</select></label>"
        "</div>"
        # A cap's block loading, or one that could not be (the script's words),
        # or a cap not simulated with the tier floors off (Python's template)
        "<div id='scn-status' style='font-family:sans-serif;font-size:13px;"
        "color:#616161;'></div>"
    )

    # ── KPI table skeleton (filled by the inline script) ─────────────────────
    kpi_table = """
<table style="font-family:sans-serif;font-size:14px;border-collapse:collapse;
              margin:16px 0; width:auto;">
<tr style="background:#E8F5E9; font-weight:bold;">
  <th style="padding:8px 16px;">Population</th>
  <th style="padding:8px 16px;">Trades</th>
  <th style="padding:8px 16px;">Win Rate</th>
  <th style="padding:8px 16px;">Mean/Trade</th>
  <th style="padding:8px 16px;">Median/Trade</th>
  <th style="padding:8px 16px;">Total Return</th>
  <th style="padding:8px 16px;">Final Balance</th>
  <th style="padding:8px 16px;">Max Drawdown</th>
  <th style="padding:8px 16px;">Sharpe / Sortino (365-day base)</th>
</tr>
<tbody id="scn-kpi-body"></tbody>
</table>
<div id="scn-cal-body"></div>
"""

    # ── The headline population's equity curve: rendered once for the
    # primary scenario, then redrawn in place by the inline script (a
    # Plotly.update that autoranges both axes and retitles it for the Tier
    # floors setting). Every curve is on the explorer's axis, decided once
    # from the primary (_equity_axis); only the headline population ships a
    # curve per cell: the curves are the dominant term, and a second
    # population's would roughly double it. ───────────────────────────────────
    efig = go.Figure()
    efig.add_trace(go.Scatter(
        x=base["dates"] if data.primary_curve else [], y=data.primary_curve,
        name=headline_label,
        line={"color": _COLORS["strategy"], "width": 2},
    ))
    # The title with the tier floors on, as the base block carries it for
    # the script to retitle the curve with
    efig.update_layout(title=base["curve_titles"][0],
                       yaxis_title="Portfolio Value ($)", xaxis_title="Date")

    return (
        title
        # The lost cap axis is said on the page, not only in the log (DR-66)
        + (_EXPLORER_OWN_CAP_HTML if own_cap_only else "")
        + f'<div id="scn-banner">{data.banner}</div>'
        + metric_select
        + _fig_html(hfig, height=450, div_id="scn-heatmap")
        + khat_tables
        + selects
        + kpi_table
        + _fig_html(efig, height=400, div_id="scn-equity")
        # The base block, then every cap's block and every tier-floors-off
        # block, before the script that unpacks them: an element a script
        # reaches exists when it runs
        + _packed_json_script("scn-data", base)
        + "".join(data.blocks)
        + "".join(data.off_blocks)
        + _SCENARIO_EXPLORER_JS
    )


# ─── Section 6: Trade-Level Diagnostics ──────────────────────────────────────

def _fmt_day(d: date | None) -> str:
    """
    Format a calendar date for the trade tables, e.g. "Jan 14, 2026".

    Args:
        d (date | None): The date, or None when the trade does not carry it.

    Returns:
        str: The formatted date, or "date unknown" for None.
    """
    return "date unknown" if d is None else f"{d:%b} {d.day}, {d.year}"


def _leg_market(title: str, subtitle: str, ticker: str) -> str:
    """
    Describe one leg's market as escaped HTML: its question, its outcome label,
    and its ticker in small grey text.

    The outcome label is appended unless the title already contains it, because
    it is what tells two same-titled markets apart ("Western Illinois" vs
    "Eastern Illinois" under one game question). The ticker is shown because
    it names the series: KXNCAAMBGAME and KXNCAAWBGAME are the men's and the
    women's game under identical wording.

    Args:
        title (str): The market's question (Kalshi-controlled text).
        subtitle (str): The market's outcome label ("" when absent).
        ticker (str): The market's ticker.

    Returns:
        str: An HTML fragment, every Kalshi-controlled string escaped.
    """
    text = title if not subtitle or subtitle in title else f"{title} — {subtitle}"
    return (f"{html.escape(text)} "
            f"<span style='color:#9E9E9E;font-size:11px;'>{html.escape(ticker)}</span>")


def _trade_row(t: BacktestTrade, color: str) -> str:
    """
    Render one best/worst-trade table row for a BacktestTrade.

    Each leg is described in market order (A, then B): the side it bought, the
    market, the date that market closed for trading and the price paid per
    contract — and, separately, the side the market settled on and when, marked
    won or lost for the side this trade held. Which side each leg bought comes
    from scanner.leg_sides and the prices from backtester._paid_prices (the
    average each leg paid, over the book the trade walked), the same single
    sources the simulation priced and paid out with.

    The row is its two halves joined, _trade_row_head (everything up to the
    size cells) and _trade_row_tail (the size cells), so the page-wide filter
    can ship each distinct head once and still show exactly this row.

    Args:
        t (BacktestTrade): Trade to display.
        color (str): CSS background color for the row (e.g. "#F9FBE7").

    Returns:
        str: An HTML <tr>...</tr> string: entry date, pair type, the YES and NO
            prices paid, the trade details, the outcome, contract count,
            fee-inclusive cost and profit/return.
    """
    return _trade_row_head(t, color) + _trade_row_tail(t)


# One cell's opening tag in the best/worst-trade tables.
_TRADE_CELL = "<td style='padding:4px 8px;vertical-align:top;'>"


def _trade_row_head(t: BacktestTrade, color: str) -> str:
    """
    Render the first half of a best/worst-trade row, up to the size cells.

    Everything from the <tr> through the outcome cell: the entry date, the
    pair type, the prices paid, each leg's side, market and close date (its
    scheduled close when the trade read one that differs from the realized
    close) and, when known, its quote's age at entry, the share of the next
    day's volume the trade took, and how each leg settled — for a trade sold before it paid out (a Sell
    level), each leg's sale day and price, or its payout when its market paid
    out before the sale, beside how it settled. The prices are what the trade
    paid per contract (backtester._paid_prices) and, for a sold trade, the
    average it sold at, so a trade that walked a book can show a different
    head at a different size; the filter payload stores each distinct head
    once, in a table shared by every chunk (_ChunkVisitor), so scenarios
    whose heads read alike share it.

    Args:
        t (BacktestTrade): Trade to display.
        color (str): CSS background color for the row.

    Returns:
        str: An HTML fragment opening a <tr>: six cells, every
            Kalshi-controlled string escaped; _trade_row_tail closes it.

    Raises:
        ValueError: For a trade whose pair type is not "time_series"
            (scanner.leg_sides gives sides to time-series pairs only); a fresh
            run and the saved results both hold time-series trades only.
    """
    side_a, side_b = leg_sides(t.pair_type)
    price_a, price_b = _paid_prices(t)
    paid = {side_a: price_a, side_b: price_b}
    legs = (
        (side_a, price_a, t.title_a, t.subtitle_a, t.ticker_a, t.close_date_a,
         t.outcome_a, t.settled_date_a),
        (side_b, price_b, t.title_b, t.subtitle_b, t.ticker_b, t.close_date_b,
         t.outcome_b, t.settled_date_b),
    )
    # Report only: a leg whose close is its scheduled one (not the realized
    # one) says so, and each leg's quote age at entry when it is known
    scheduled = (t.scheduled_close_a, t.scheduled_close_b)
    ages = (t.quote_age_hours_a, t.quote_age_hours_b)
    details = "<br>".join(
        f"<b>{side.upper()}</b> on {_leg_market(title, sub, ticker)} "
        + (f"(scheduled close {_fmt_day(sched)})" if sched is not None
           else f"(closes {_fmt_day(closes)})")
        + f" at ${price:.2f}"
        + ("" if age is None else f", quote {round(age, 1):g} h old")
        for (side, price, title, sub, ticker, closes, _, _), sched, age
        in zip(legs, scheduled, ages, strict=True)
    )
    if t.next_day_volume_share is not None:
        details += f"<br>{t.next_day_volume_share * 100:.1f}% of the next day's volume"
    if t.sold:
        # A trade sold before it paid out: each leg's sale, or its payout when
        # its market paid out before the sale, beside how its market settled
        sales = (t.sale_price_a, t.sale_price_b)
        outcome = "<br>".join(
            (f"{name}: sold on {_fmt_day(t.exit_date)} at ${sale:.2f} "
             f"(settled <b>{str(result).upper()}</b> on {_fmt_day(settled)})"
             if sale is not None else
             f"{name}: settled <b>{str(result).upper()}</b> on {_fmt_day(settled)} "
             f"({'won' if result == side else 'lost'}) before the sale")
            for name, sale, (side, _, _, _, _, _, result, settled)
            in zip(("A", "B"), sales, legs, strict=True)
        )
    else:
        outcome = "<br>".join(
            f"{name}: settled <b>{str(result).upper()}</b> on {_fmt_day(settled)} "
            f"({'won' if result == side else 'lost'})"
            for name, (side, _, _, _, _, _, result, settled) in zip(("A", "B"), legs,
                                                                     strict=True)
        )
    cell = _TRADE_CELL
    return (f"<tr style='background:{color}'>"
            f"{cell}{t.entry_date}</td>"
            f"{cell}{html.escape(t.pair_type)}</td>"
            f"{cell}${paid['yes']:.2f}</td>"
            f"{cell}${paid['no']:.2f}</td>"
            f"{cell}{details}</td>"
            f"{cell}{outcome}</td>")


def _trade_row_tail(t: BacktestTrade) -> str:
    """
    Render the size-dependent half of a best/worst-trade row.

    The contract count, the fee-inclusive cost and the profit and return —
    the cells a different per-trade size cap changes — then the closing
    </tr>. Appended to _trade_row_head, it completes _trade_row.

    Args:
        t (BacktestTrade): Trade to display.

    Returns:
        str: An HTML fragment: three cells and "</tr>".
    """
    cell = _TRADE_CELL
    return (f"{cell}{t.n}</td>"
            f"{cell}${t.total_cost + t.fees:.2f}</td>"
            f"<td style='padding:4px 8px;vertical-align:top;"
            f"color:{'#2E7D32' if t.profit >= 0 else '#C62828'}'>"
            f"${t.profit:+.2f} ({t.profit_ratio:.1%})</td>"
            f"</tr>")


# Row backgrounds of the best- and worst-five trade tables.
# How many trades each of the two tables lists (the base block's "mix"
# carries it for the page's script).
_BEST_WORST_ROWS = 5
_BEST_ROW_COLOR = "#F9FBE7"
_WORST_ROW_COLOR = "#FFF8F8"


def _best_and_worst(trades: list[BacktestTrade]) -> tuple[list, list]:
    """
    Pick the five most and five least profitable trades.

    A stable sort by dollar profit, descending, so trades tied on profit keep
    their order; the two slices overlap below 11 trades (see
    _section_diagnostics for why that is accepted).

    Args:
        trades (list[BacktestTrade]): Completed trades; may be empty.

    Returns:
        tuple[list, list]: (best five, most profitable first; worst five, in
            the same descending order — the last one is the biggest loss).
    """
    sorted_trades = sorted(trades, key=lambda t: t.profit, reverse=True)
    return sorted_trades[:_BEST_WORST_ROWS], sorted_trades[-_BEST_WORST_ROWS:]


def _section_diagnostics(trades: list[BacktestTrade]) -> str:
    """
    Build the "Trade-Level Diagnostics" HTML section.

    Renders a per-trade return distribution histogram, a slippage histogram, and
    HTML tables listing the top 5 and worst 5 trades by dollar profit. Each row
    (_trade_row) shows the YES and NO prices paid, each leg's side, market,
    close date and price, and how each leg settled and when.

    Args:
        trades (list[BacktestTrade]): Completed backtest trades to diagnose.

    Returns:
        str: Self-contained HTML section string. With no trades it shows a
            "No trades." line, its (empty) body rendered but hidden for the
            page's filter script (_filterable_body).
    """
    # Return distribution histogram
    ratios = [t.profit_ratio for t in trades]
    fig_hist = go.Figure(go.Histogram(
        x=[r * 100 for r in ratios], nbinsx=30,
        marker_color=_COLORS["strategy"],
    ))
    fig_hist.update_layout(title="Per-Trade Return Distribution (%)",
                            xaxis_title="Return (%)", yaxis_title="Count")

    # Slippage distribution
    slippages = [t.slippage for t in trades]
    fig_slip = go.Figure(go.Histogram(x=slippages, nbinsx=20,
                                      marker_color="#7986CB"))
    # "Expected" is the win-scenario payoff, the profit of either win cell of a
    # time-series trade — so the loss cell shows as large negative slippage,
    # never positive
    fig_slip.update_layout(title="Slippage Distribution (Actual − Win-Scenario Payoff, $)",
                            xaxis_title="Slippage ($)", yaxis_title="Count")

    # Best and worst trades table.
    #
    # Below 11 trades these two slices OVERLAP — identical rows under both
    # headings at fewer than 5, partial overlap at 5-10 — with nothing on the
    # page saying so. That is a recorded WONTFIX (operator decision,
    # 2026-09-13), not an oversight: on a low-frequency bot's early dashboards
    # the overlap is accepted, and a reader of a 5-trade dashboard is looking
    # at every trade either way. Do not "fix" it into a single merged table
    # without asking; the sweep raised it as TS-29 and it was declined.
    best, worst = _best_and_worst(trades)

    header = ("<th>Entry</th><th>Type</th><th>YES paid</th><th>NO paid</th>"
              "<th>Trade details</th><th>Outcome</th><th>n</th>"
              "<th>Cost incl. fees</th><th>Profit</th>")
    table_html = f"""
<div style="margin:16px 0; font-family:sans-serif;">
<b>Top 5 Trades</b>
<table style="width:100%;border-collapse:collapse;font-size:13px;margin-top:8px;">
<tr style="background:#E8F5E9;font-weight:bold;">{header}</tr>
<tbody id="diag-best">""" + "".join(_trade_row(t, _BEST_ROW_COLOR) for t in best) + f"""</tbody>
</table>
<br>
<b>Worst 5 Trades</b>
<table style="width:100%;border-collapse:collapse;font-size:13px;margin-top:8px;">
<tr style="background:#FFEBEE;font-weight:bold;">{header}</tr>
<tbody id="diag-worst">""" + "".join(_trade_row(t, _WORST_ROW_COLOR) for t in worst) + """</tbody>
</table>
</div>
"""

    body = (_fig_html(fig_hist, div_id="diag-ret")
            + _fig_html(fig_slip, height=280, div_id="diag-slip")
            + table_html)
    return (_SECTION_STYLE.format(title="Trade-Level Diagnostics")
            + _filterable_body("diag", bool(trades), body))


# ─── Section 7: Risk Metrics ──────────────────────────────────────────────────

def _quotes_at_fills(t: BacktestTrade) -> tuple[float, float, float, float]:
    """
    A trade's four quotes, with the two legs it bought replaced by what it paid.

    What the live sizer prices a time-series trade's legs at: the YES leg on
    A and the NO leg on B at the average the trade paid for each
    (backtester._paid_prices), while the other two quotes, A's NO ask and
    B's YES ask, stay as they were at entry. A trade built without fills
    pays its quotes, so this returns them unchanged. The time-series
    forecast reads the entry quotes' own mid spread (_entry_mid_spread),
    never these mixed four. The page is handed time-series trades only, and
    _kelly_fraction gives a pair of any other type no edge, whatever four it
    is handed.

    Args:
        t (BacktestTrade): A trade.

    Returns:
        tuple[float, float, float, float]: (YES fill on A, A's NO quote, B's
            YES quote, NO fill on B): the pA, nA, pB and nB _kelly_fraction
            takes.
    """
    paid_a, paid_b = _paid_prices(t)
    return paid_a, t.entry_nA, t.entry_pB, paid_b


def _kelly_points(trades: list[BacktestTrade],
                  k: float | None) -> tuple[list[float], list[float]]:
    """
    Compute the Kelly-vs-actual scatter's two coordinates, one pair per trade.

    The Kelly fraction prices a trade's legs at what it paid and a
    time-series trade's forecast at its entry quotes' mid spread, as the
    live sizer prices the legs at the fills and the forecast at the book's
    tops.

    Args:
        trades (list[BacktestTrade]): Completed trades; may be empty.
        k (float | None): The interval discount the trades were SIZED at,
            handed to _kelly_fraction (None resolves to the config constant).

    Returns:
        tuple[list[float], list[float]]: (uncapped Kelly fraction at the
            prices the trade paid, fraction of
            the base the trade was sized on actually committed — fee-inclusive
            cost over BacktestTrade.balance_at_entry, the portfolio value at
            the entry checkpoint with open trades at market, 0.0 when that
            value is not positive), each in trade order.
    """
    # The four quotes with the legs at the prices paid (_quotes_at_fills),
    # the forecast at the entry quotes' mid spread (_entry_mid_spread), and
    # the run's interval discount, so an --interval-discount run plots the
    # Kelly its trades were actually sized at rather than the config one
    kelly_fracs = [
        _kelly_fraction(*_quotes_at_fills(t), t.pair_type, k=k,
                        spread=_entry_mid_spread(t),
                        multiplier_a=getattr(t, "fee_multiplier_a", 1.0),
                        multiplier_b=getattr(t, "fee_multiplier_b", 1.0))
        for t in trades
    ]
    # The actual fraction uses the portfolio value at each trade's entry
    # checkpoint (the base its Kelly budget was computed from) — dividing by
    # the initial balance would distort as equity drifts.
    actual_fracs = [
        (t.total_cost + t.fees) / t.balance_at_entry if t.balance_at_entry > 0 else 0.0
        for t in trades
    ]
    return kelly_fracs, actual_fracs


# The Kelly scatter's 1:1 line: (the smallest "largest fraction" it is drawn
# for, how far past the largest fraction it runs) — read by
# _one_to_one_extent and, through the base block's "mix", by the page's script.
_ONE_TO_ONE = (0.01, 1.1)


def _one_to_one_extent(kelly_fracs: list[float]) -> float:
    """
    How far the Kelly scatter's dashed 1:1 reference line runs.

    Args:
        kelly_fracs (list[float]): The scatter's x values; may be empty.

    Returns:
        float: 10% past the largest Kelly fraction, and never less than 0.011
            (the line is drawn even when every fraction is 0): _ONE_TO_ONE's
            floor and factor.
    """
    least, factor = _ONE_TO_ONE
    return max(kelly_fracs + [least]) * factor


def _capital_deployed(trades: list[BacktestTrade], equity_df: pd.DataFrame) -> list[float]:
    """
    Compute the capital tied up in open trades on each row of the equity curve.

    _deployed_on_days with fees, as a list, for the Risk section's chart and
    every filter view's redraw of it: what each open trade cost, fees
    included, even where the equity curve values it at market. The risk-free
    hurdle reads what the curve carries instead (_carried_on_days).

    Args:
        trades (list[BacktestTrade]): Completed trades; may be empty.
        equity_df (pd.DataFrame): The equity curve whose "date" column is the
            axis — datetime.date values, as _build_equity_curve writes them;
            a timestamp (datetime, pd.Timestamp) is read as its date.

    Returns:
        list[float]: One value per equity_df row — the running sum of every
            trade's fee-inclusive cost from its entry date until its exit date,
            floored at 0.
    """
    # Fee-inclusive (TS-12): fees are cash out the door at entry, as the
    # Kelly-vs-actual scatter counts them. day_numbers reads a timestamp row
    # as its calendar date, so it matches the trades' dates.
    return _deployed_on_days(trades, day_numbers(equity_df["date"]),
                             include_fees=True).tolist()


def _section_risk(trades: list[BacktestTrade], equity_df: pd.DataFrame,
                  initial_balance: float, k: float | None = None) -> str:
    """
    Build the "Risk Metrics" HTML section.

    Renders a Kelly fraction vs. actual fraction scatter plot (to assess sizing
    discipline) and a portfolio value over time chart showing capital deployment.

    Args:
        trades (list[BacktestTrade]): Completed backtest trades for sizing analysis.
        equity_df (pd.DataFrame): Daily equity curve with columns [date, portfolio_value].
        initial_balance (float): Starting portfolio value in dollars.
        k (float | None): The interval discount these trades were SIZED at,
            passed through to _kelly_fraction so the scatter's x-axis is the
            Kelly the run actually used. None (default) means "no override" and
            resolves to config.TIME_SERIES_INTERVAL_PROB_DISCOUNT — correct for
            every run that did not pass --interval-discount, and wrong for one
            that did, which is why the caller threads it.

    Returns:
        str: Self-contained HTML section string. With no trades it shows a
            "No trades." line, its (empty) body rendered but hidden for the
            page's filter script (_filterable_body).
    """
    # Kelly vs actual sizing scatter, at the discount the trades were sized at
    kelly_fracs, actual_fracs = _kelly_points(trades, k)

    fig_kelly = go.Figure(go.Scatter(
        x=kelly_fracs, y=actual_fracs, mode="markers",
        marker={"color": _COLORS["strategy"], "size": 7, "opacity": 0.6},
        # title_a is Kalshi-controlled and Plotly's hover text renders an HTML
        # subset — escape it the same as the table row above (_trow).
        text=[html.escape(t.title_a[:40]) for t in trades],
    ))
    extent = _one_to_one_extent(kelly_fracs)
    fig_kelly.add_trace(go.Scatter(
        x=[0, extent], y=[0, extent],
        name="1:1 line", line={"dash": "dash", "color": "#9E9E9E"},
    ))
    fig_kelly.update_layout(
        title="Kelly Fraction vs Actual Fraction of Balance",
        xaxis_title="Kelly fraction", yaxis_title="Actual fraction",
    )

    # Capital deployment over time: net running position size (cost still tied up
    # in unsettled trades). Positive on entry days, back down to zero on exit days.
    invested_by_date = _capital_deployed(trades, equity_df)

    fig_dep = make_subplots()
    fig_dep.add_trace(go.Scatter(
        x=equity_df["date"], y=invested_by_date,
        name="Capital deployed", fill="tozeroy",
        line={"color": _COLORS["invested"]},
        fillcolor="rgba(66,165,245,0.15)",
    ))
    fig_dep.update_layout(title="Capital Deployed Over Time",
                           yaxis_title="Capital in open trades ($)", xaxis_title="Date")

    return (_SECTION_STYLE.format(title="Risk Metrics")
            + _filterable_body("risk", bool(trades),
                               _fig_html(fig_kelly, div_id="risk-kelly")
                               + _fig_html(fig_dep, div_id="risk-dep")))


# ─── Section 8: Benchmark Comparison ─────────────────────────────────────────

def _strategy_row(equity_df: pd.DataFrame, initial_balance: float, *,
                  risk_free: RiskFreeRates | None = None,
                  trades: list[BacktestTrade] | None = None) -> dict[str, str]:
    """
    Compute the benchmark table's strategy row, formatted.

    Args:
        equity_df (pd.DataFrame): The strategy's equity curve
            (_build_equity_curve: one row per CALENDAR day).
        initial_balance (float): Starting balance the return divides by.
        risk_free (RiskFreeRates | None): Keyword-only. The rates the Sharpe
            subtracts, on the capital `trades` hold open (_rf_hurdle). None
            (default) subtracts nothing and reads no date column.
        trades (list[BacktestTrade] | None): Keyword-only. The trades
            equity_df was booked from (a filter view's own selection).
            Required with rates; unused without.

    Returns:
        dict[str, str]: "return" (total return), "sharpe" (annualised on the
            calendar base) and "max_dd" (max drawdown), each formatted.

    Raises:
        TypeError: If risk_free is given without trades.
    """
    strat_ret    = float(equity_df["portfolio_value"].iloc[-1] / initial_balance - 1)
    # Calendar-daily by construction (_build_equity_curve emits one row per
    # calendar day), so this takes _sharpe's CALENDAR_DAYS_PER_YEAR default
    # while the ^GSPC row overrides it to the trading-day base.
    strat_sharpe = _sharpe(equity_df["daily_return"],
                           rf=_rf_hurdle(risk_free, equity_df, trades))
    strat_dd     = _max_drawdown(equity_df["portfolio_value"])[0]
    return {
        "return": f"{strat_ret:+.1%}",
        "sharpe": f"{strat_sharpe:.2f}",
        "max_dd": f"{strat_dd:.1%}",
    }


def _bench_cell_id(row_name: str, field: str) -> str:
    """
    The id attribute of one benchmark-table cell: the strategy row's cells are
    "bench-<field>", every other row's none.

    Args:
        row_name (str): The row's name ("Kalshi Arbitrage Strategy" or
            "S&P 500").
        field (str): "return", "sharpe" or "max_dd".

    Returns:
        str: ' id="bench-<field>"' for the strategy row, "" otherwise.
    """
    return f' id="bench-{field}"' if row_name == "Kalshi Arbitrage Strategy" else ""


def _section_benchmark(equity_df: pd.DataFrame, start_date: date,
                        initial_balance: float, *,
                        risk_free: RiskFreeRates | None = None,
                        trades: list[BacktestTrade] | None = None) -> str:
    """
    Build the "Benchmark Comparison" HTML section.

    Fetches S&P 500 data via yfinance, normalizes it to the same starting balance,
    and plots both the strategy and the benchmark on the same chart. Also renders
    a summary table with total return, Sharpe, and max drawdown for each.

    If yfinance fails (network error, no data), the S&P 500 line is omitted and
    only the strategy is shown.

    The table's two rows are annualized on DIFFERENT bases, because they are two
    different periodicities: the strategy row takes _sharpe's calendar default
    (its curve has one row per calendar day) while the ^GSPC row passes
    TRADING_DAYS_PER_YEAR, since yfinance serves trading days only (DR-56).
    Sharing one factor would make the comparison this section exists for
    apples-to-oranges by exactly sqrt(365/252) = 1.2035 of magnitude. Both
    rows subtract the same bill's yield on their own dates and base: the
    strategy row on its open capital (_rf_hurdle, rf / 365), the ^GSPC row in
    full (_rf_hurdle_invested, rf / 252).

    Args:
        equity_df (pd.DataFrame): Daily equity curve with columns
            [date, portfolio_value, daily_return].
        start_date (date): The backtest's first trading date. The benchmark
            download opens one day earlier so its window starts on the equity
            curve's leading row. The alignment is of the WINDOW only: that
            leading row is flat by construction, while the S&P's first bar is a
            live trading day, so when start_date - 1 is itself a trading day the
            benchmark carries one extra day of market P&L the strategy cannot
            have. yfinance serves trading days only, so the first S&P bar can
            also land later than start_date - 1.
        initial_balance (float): Starting portfolio value in dollars.
        risk_free (RiskFreeRates | None): Keyword-only. The rates both rows'
            Sharpe subtract. None (default) subtracts nothing.
        trades (list[BacktestTrade] | None): Keyword-only. The trades
            equity_df was booked from (_strategy_row). Required with rates;
            unused without.

    Returns:
        str: Self-contained HTML section string with comparison table and chart.

    Raises:
        TypeError: If risk_free is given without trades (_strategy_row).
    """
    # Fetch S&P 500
    sp_raw = None
    try:
        # One day earlier, so the benchmark's WINDOW opens on the same date as
        # the strategy trace's leading flat row (see _build_equity_curve). Only
        # the window aligns: that row is flat by construction while the S&P's
        # first bar is a live trading day, so a start_date - 1 that is itself a
        # trading day moves the normalization anchor by one bar. yfinance
        # returns trading days only, so the first bar served can also be later.
        sp_raw = yf.download("^GSPC", start=(start_date - timedelta(days=1)).isoformat(),
                             progress=False, auto_adjust=True)
    except Exception as e:
        logging.warning("Could not fetch S&P 500: %s", e)

    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=equity_df["date"], y=equity_df["portfolio_value"],
        name="Strategy", line={"color": _COLORS["strategy"], "width": 2},
    ))

    bench_rows: list[dict] = []

    if sp_raw is not None and not sp_raw.empty:
        # The whole benchmark computation degrades gracefully (per the section
        # docstring): yfinance's return shape varies by version — modern
        # releases use MultiIndex columns, making sp_raw["Close"] a DataFrame —
        # so any surprise here must not crash the dashboard.
        try:
            sp = sp_raw["Close"]
            if hasattr(sp, "columns"):
                # Single-ticker download with MultiIndex columns → flatten to a Series
                sp = sp.iloc[:, 0]
            sp = sp.dropna()
            sp_norm = sp / float(sp.iloc[0]) * initial_balance
            fig.add_trace(go.Scatter(
                x=sp.index, y=sp_norm.values,
                name="S&P 500 (normalized)", line={"color": _COLORS["sp500"], "width": 2},
            ))
            sp_ret = float(sp_norm.iloc[-1] / initial_balance - 1)
            sp_daily = sp.pct_change().dropna()
            # yfinance serves TRADING days only, so this row overrides
            # _sharpe's calendar default (DR-56), and an index is fully
            # invested, so it is charged the whole yield
            sp_sharpe = _sharpe(sp_daily, rf=_rf_hurdle_invested(risk_free, sp_daily.index),
                                periods_per_year=TRADING_DAYS_PER_YEAR)
            bench_rows.append({
                "name": "S&P 500",
                "return": f"{sp_ret:+.1%}",
                "sharpe": f"{sp_sharpe:.2f}",
                "max_dd": f"{_max_drawdown(sp_norm)[0]:.1%}",
            })
        except Exception as e:
            logging.warning("Benchmark computation failed: %s — omitting S&P 500", e)

    # "Kalshi Arbitrage Strategy" / "Kalshi Arbitrage Backtest" (here, the
    # bold-row match below, and the page <title>/<h1>) are the PRODUCT NAME,
    # kept deliberately after the 2026-09 time-series inversion — the row name
    # here is string-matched by the table renderer below, so both must agree.
    # They are not a claim that the time-series leg is an arbitrage.
    bench_rows.insert(0, {"name": "Kalshi Arbitrage Strategy",
                          **_strategy_row(equity_df, initial_balance, risk_free=risk_free,
                                          trades=trades)})

    fig.update_layout(title="Strategy vs Benchmarks", yaxis_title="Portfolio Value ($)",
                      xaxis_title="Date")

    bench_table = """
<table style="font-family:sans-serif;font-size:14px;border-collapse:collapse;
              margin:16px 0; width:auto;">
<tr style="background:#E3F2FD; font-weight:bold;">
  <th style="padding:8px 16px;">Benchmark</th>
  <th style="padding:8px 16px;">Total Return</th>
  <th style="padding:8px 16px;">Sharpe</th>
  <th style="padding:8px 16px;">Max Drawdown</th>
</tr>
""" + "".join(
    f"<tr style='border-bottom:1px solid #E0E0E0'>"
    f"<td style='padding:8px 16px; font-weight:{'700' if r['name']=='Kalshi Arbitrage Strategy' else '400'}'>{r['name']}</td>"
    # The strategy row's cells carry ids, so the filter script can rewrite
    # them for another selection; the S&P row's never change
    + "".join(f"<td{_bench_cell_id(r['name'], field)} style='padding:8px 16px;'>{r[field]}</td>"
              for field in ("return", "sharpe", "max_dd"))
    + "</tr>"
    for r in bench_rows
) + "</table>"

    return (
        _SECTION_STYLE.format(title="Benchmark Comparison")
        + bench_table
        + _fig_html(fig, height=450, div_id="bench-fig")
    )


# ─── Page-wide filter: spread band x tier floors x k x size cap x rebalance
#     x Kalshi category x tag ───

# The view every trade list carries: all of its trades, no category or tag.
_ALL_VIEW = "all"

# The filter bar's "Tier floors" options: each band's run as simulated (the
# tiers applied, config.min_price_diff_for_gap's rule) or its run with them
# off, where the band's own floor alone gates the spread (BacktestSweep's
# tier-off family). Kept short, so the sticky bar is less likely to wrap; the
# select's title (_TIER_SELECT_TITLE) spells the rule out. Both read the tiers
# from config (as _TIER_FLOORS, above, does), never as literals.
_TIER_OPTION_ON = (f"on ({_exact_label(MIN_PRICE_DIFF_SHORT_GAP, '.2f')} / "
                   f"{_exact_label(MIN_PRICE_DIFF_LONG_GAP, '.2f')} by deadline gap)")
_TIER_OPTION_OFF = "off (each band's own floor alone)"

# The Tier floors select's tooltip (its title attribute, escaped where the bar
# renders it): what each setting admits, and what live trading follows
# (_LIVE_TIER_FLOORS_READ) — every number in it read from config.
_TIER_SELECT_TITLE = (
    "on — a time-series pair needs pB − pA of at least "
    f"{_exact_label(MIN_PRICE_DIFF_SHORT_GAP, '.2f')} when its deadlines are up to "
    f"{SHORT_DEADLINE_GAP_DAYS} days apart and {_exact_label(MIN_PRICE_DIFF_LONG_GAP, '.2f')} "
    f"for {SHORT_DEADLINE_GAP_DAYS + 1}–{MAX_DEADLINE_GAP_DAYS} days, and at least the "
    "band's floor; off — the band's floor alone (the spread must still be positive); "
    f"live trading follows {_LIVE_TIER_FLOORS_READ}.")

# The filter bar's "Rebalance" options: the run as simulated (no), or the same
# scenario re-simulated so that, at every weekly run, a held pair is brought
# back to its Kelly size (the share of the portfolio the Kelly rule gives it):
# topped up when it has room below that size, sold down when it has grown past
# it (BacktestSweep.rebalance_sweep, whose runs always do both). Short menu
# words; the select's title carries the detail (_rebalance_select_title).
_REBALANCE_OPTION_NO = "no"
_REBALANCE_OPTION_YES = "yes"
# Days between two of the backtest's weekly runs: a wait after a trade no
# longer than this never holds an add-on or a trim back on the page
_DAYS_BETWEEN_WEEKLY_RUNS = timedelta(weeks=1).days


def _rebalance_select_title(days) -> str:
    """
    The Rebalance select's hover text: what "yes" does, and how long a rebalance waits after a trade.

    The number is not checked here (the backtest checks it before it runs).
    A value that cannot be compared with a number of days still gives a
    text, so drawing the filter bar never fails over it.

    Args:
        days: Calendar days a held pair must go without a trade before it is
            topped up or sold down (backtester.REBALANCE_MIN_DAYS_SINCE_TRADE),
            as it stands.

    Returns:
        str: The rule in plain words: the wait (at a week or less, that it
            never holds anything back here) and, when there is one, how a
            live run counts it before an add-on or a trim; the Min. price
            movement it can also wait for; that Sell is shut while it is yes;
            what the live dashboard's Trading tab follows; and the sections
            that always show it as no.
    """
    try:
        # No wait, a one-day wait, and whether the week between runs covers it
        none, one = bool(days == 0), bool(days == 1)
        covered = bool(days <= _DAYS_BETWEEN_WEEKLY_RUNS)
    except (TypeError, ValueError, ArithmeticError):
        # Not comparable with a number of days (a decimal NaN raises
        # ArithmeticError): claim nothing about it
        none = one = covered = False
    if none:
        wait = "however recently it was last traded"
        # No wait for a live run to count either
        live = ""
    else:
        passed = "day has" if one else "days have"
        wait = (f"once at least {days} {passed} passed since its last trade (its purchase, "
                "an add-on or a trim)")
        # A live run reads a pair's trades from Kalshi's list of the account's
        # fills, before an add-on and before a trim alike
        live = ("A live run waits this way before an add-on or a trim, counting calendar "
                "days on the bot's own clock from the last fill of any sort on the pair's "
                "markets, a trade by hand included. ")
    weekly = (f" Weekly runs are {_DAYS_BETWEEN_WEEKLY_RUNS} days apart, so the wait never "
              "holds anything back here." if covered and not none else "")
    return ("no: a pair is bought once and held as it is. yes: at each weekly run a held "
            "pair is topped up to its Kelly size when it has room, and sold down to it when "
            f"it has grown past it, {wait} and, with a Min. price movement, once its price "
            f"has moved that far up or down.{weekly} Each added purchase and each part sold "
            f"counts as a trade of its own. {live}While yes, Sell is set to no selling (the "
            "two are not simulated together). From a page that simulated rebalancing, the "
            "Trading tab follows this choice and the Min. price movement shown; from any "
            "other page it keeps the saved ones. With yes, from a page that simulated "
            "selling, it proposes no live selling. The Scenario Explorer and Interval "
            "Discount sections always show it as no.")


# Beside the select when the page keeps it shut, by the payload's
# "rebalance_state" (worded apart from the Tier floors note, "(not simulated
# for this run)")
_REBALANCE_NOTES = {
    "not simulated": "(not simulated in this backtest)",
    "unavailable": "(not available on this page; see the log)",
}
# Appended to a scenario's summary phrase when Rebalance is yes
_REBALANCE_PHRASE = ", rebalancing"
# Added to the summary line while Rebalance is yes: the trade counts and the
# Kelly chart read an added purchase, and a part a trim sold, as trades of
# their own
_REBALANCE_SUMMARY_NOTE = (" Each purchase that adds to a held pair, and each part of a "
                           "pair a trim sells, counts as a trade of its own; in the Kelly "
                           "chart an added purchase shows only what it added, and a trimmed "
                           "pair shows as several smaller trades.")
# Closes the summary line's reach sentence on a page that has the Rebalance
# view; the second is for a page with no Scenario Explorer grid (never claim a
# reach the page lacks)
_REBALANCE_REACH = ("Rebalance changes the trade sections only; the k̂ figures do not depend "
                    "on it, and the Scenario Explorer and Interval Discount sections always "
                    "show it as no.")
_REBALANCE_REACH_NO_EXPLORER = ("Rebalance changes the trade sections only; the k̂ figures do "
                                "not depend on it, and the Interval Discount section always "
                                "shows it as no.")
# The "Min. price movement" select beside Rebalance: its first option (no
# minimum: the rebalancing run itself; the others are _move_option's, one per
# minimum the base block names), its hover text, and the note beside it when
# the page shows Rebalance without the minimums, by the payload's
# "move_state"
_MOVE_OPTION_ANY = "any"
_MOVE_TITLE = (
    "Used only while Rebalance is yes. A held pair is topped up or sold down only once its "
    "total price has moved at least this many cents, up or down, since its last trade: its "
    "purchase, an add-on or a trim. The total price is the side held on each market, "
    "added: for a time-series pair, YES on the earlier market plus NO on the later one "
    "(for a held market whose partner has paid out, its own price). 10c is 10% of a $1 "
    "payout. any: no minimum. From a page that simulated rebalancing, the Trading tab "
    "follows the minimum shown (any, or Rebalance no, proposes none); from any other "
    "page it keeps the saved one. A live run reads the price at the pair's last fill on "
    "Kalshi, so with a minimum set it neither trims nor adds to a pair whose last fill is "
    "older than Kalshi's list of the account's fills reaches.")
_MOVE_NOTES = {
    "not simulated": "(not simulated in this backtest)",
    "unavailable": "(not available on this page; see the log)",
}
# The reach sentence in _REBALANCE_REACH's place on a page that also shows the
# minimum price movements (both selects reach the same sections); the second
# is for a page with no Scenario Explorer grid
_MOVE_REACH = ("Rebalance and Min. price movement change the trade sections only; the k̂ "
               "figures do not depend on them, and the Scenario Explorer and Interval "
               "Discount sections always show no rebalancing.")
_MOVE_REACH_NO_EXPLORER = ("Rebalance and Min. price movement change the trade sections "
                           "only; the k̂ figures do not depend on them, and the Interval "
                           "Discount section always shows no rebalancing.")


def _move_option(move: float) -> str:
    """
    Name a minimum price movement in a few characters, in cents.

    The base block ships it as each minimum's "label" (_filter_payload's
    "moves").

    Args:
        move (float): The minimum, in dollars, in (0, 1].

    Returns:
        str: "<cents>c", e.g. "10c" for 0.10 (backtester._cap_percent prints
            every digit that tells two values apart, so no two minimums read
            alike).
    """
    return f"{_cap_percent(move)}c"


def _move_phrase(move: float) -> str:
    """
    Name a minimum price movement as it follows the Rebalance phrase in a scenario's summary.

    The words are the backtester's own (backtester._move_label), so the
    page names a run as that run's log line does. The base block ships it as
    each minimum's "phrase".

    Args:
        move (float): The minimum, in dollars, in (0, 1].

    Returns:
        str: " only after a <cents>c price move", e.g. " only after a 10c
            price move" for 0.10.
    """
    return _backtester._move_label(move)


# The "Rebalance until" select after Min. price movement: its first option (no
# days limit: the run of the movement cell itself; the others are
# _until_option's, one per choice the base block names), its hover text, and
# the note beside it when the page shows Rebalance without the choices, by the
# payload's "maturity_state"
_UNTIL_OPTION_MATURITY = "maturity"
_UNTIL_TITLE = (
    "Used only while Rebalance is yes. Holds back trims and add-ons when the position's later "
    "market matures within that many days: a held pair is topped up or sold down only while "
    "its later market (for a held market whose partner has paid out, its own market) closes "
    "at least that many days after the run, counted in whole days on Kalshi's UTC dates. "
    "maturity: no days limit. From a page with these choices, the Trading tab follows the "
    "choice shown (maturity, or Rebalance no, proposes no days limit); from any other page "
    "it keeps the saved one unless its proposal turns rebalancing off.")
_UNTIL_NOTES = {
    "not simulated": "(not simulated in this backtest)",
    "unavailable": "(not available on this page; see the log)",
}


def _until_option(days: int) -> str:
    """
    Name a "Rebalance until" choice as the select's option does.

    The words of the live "Live settings:" line (config._rebalance_until_text)
    without its last word, "maturity", which the select's first option names
    on its own. The base block ships it as each choice's "label"
    (_filter_payload's "maturity").

    Args:
        days (int): A choice of RebalanceSweep.maturity_days (whole days, 1 or more).

    Returns:
        str: "1 day before" for 1, else "<days> days before".
    """
    return f"{days} day{'' if days == 1 else 's'} before"


def _until_phrase(days: int) -> str:
    """
    Name a "Rebalance until" choice as it follows the Rebalance phrase in a scenario's summary.

    The words are the backtester's own (backtester._until_label), so the
    page names a run as that run's log line does. The base block ships it as
    each choice's "phrase".

    Args:
        days (int): A choice of RebalanceSweep.maturity_days.

    Returns:
        str: ", until <days> days before maturity", e.g. ", until 7 days
            before maturity" (", until 1 day before maturity" for 1).
    """
    return _backtester._until_label(days)


def _until_reach(move_view: bool, explorer: bool) -> str:
    """
    The summary line's reach sentence on a page that shows the "Rebalance until" choices.

    It takes the place of _MOVE_REACH (or of _REBALANCE_REACH on a page
    without the minimum price movements) and names every held-pair select
    the page shows, since all of them reach the same sections. A page
    without the choices keeps those sentences as they are.

    Args:
        move_view (bool): Whether the page also shows the minimum price movements.
        explorer (bool): Whether the page carries the Scenario Explorer grid
            (without it the sentence names the Interval Discount section alone).

    Returns:
        str: e.g. 'Rebalance, Min. price movement and "Rebalance until" change
            the trade sections only; the k̂ figures do not depend on them, and
            the Scenario Explorer and Interval Discount sections always show no
            rebalancing.'
    """
    selects = ('Rebalance, Min. price movement and "Rebalance until"' if move_view
               else 'Rebalance and "Rebalance until"')
    sections = ("the Scenario Explorer and Interval Discount sections always show" if explorer
                else "the Interval Discount section always shows")
    return (f"{selects} change the trade sections only; the k̂ figures do not depend on "
            f"them, and {sections} no rebalancing.")


# Beside the Exclude menus on a page with the Rebalance view, when the saved
# live defaults rebalance (live_rebalance is on): the Trading tab follows the
# choice shown, and Rebalance no proposes turning it off
_REBALANCE_SYNC_NOTE = ("The live defaults rebalance; with Rebalance no here, the Trading "
                        "tab proposes turning that off.")


def _until_sync_note(days: int) -> str:
    """
    The grey note beside the Exclude menus when the saved live defaults have a "Rebalance until" days limit.

    Shown only on a page with the "Rebalance until" choices
    (_filter_bar_html), whose bar the Trading tab follows: "maturity", the
    select's first option, proposes no days limit and so turning the saved
    one off.

    Args:
        days (int): The saved limit (BacktestSweep.live_rebalance_min_days_to_maturity,
            as _sync_target's "live_rebalance_until" carries it), 1 or more.

    Returns:
        str: e.g. 'The live defaults rebalance until 7 days before maturity;
            with Rebalance until "maturity" here, the Trading tab proposes
            turning that limit off.'
    """
    # "7 days before maturity": the live "Live settings:" line's words
    # (_until_option's, and the word it leaves to the select's first option)
    return (f"The live defaults rebalance until {_until_option(days)} maturity; with "
            f'Rebalance until "{_UNTIL_OPTION_MATURITY}" here, the Trading tab proposes '
            "turning that limit off.")

# Beside the Exclude menus on a page with the Sell view whose saved live defaults sell
_SELL_SYNC_NOTE = ('The live defaults sell; with Sell set to "no selling" here, the Trading '
                   "tab proposes turning live selling off.")

# The filter bar's "Sell" choice: the runs as simulated ("no selling"), or the
# same scenario with each position sold whole once it has held a share of its
# potential profit for TAKE_PROFIT_HOLD_DAYS days in a row
# (BacktestSweep.sell_sweep; _sell_option names each level). Short menu words;
# the select's title carries the rule (_sell_select_title).
_SELL_OPTION_NONE = "no selling"


def _sell_select_title(hold_days: int) -> str:
    """
    The Sell select's hover text: the rule a sell level sells a position by.

    Args:
        hold_days (int): How many days in a row a position must stay at a
            level before it is sold (backtester.TAKE_PROFIT_HOLD_DAYS, as the
            page's sell runs read it).

    Returns:
        str: The rule in plain words; with more than one day, how the days
            are checked, and what a level the Trading tab follows does once
            saved as the live defaults.
    """
    if hold_days == 1:
        rule = ("reaches that share of its potential profit (its contract pairs at "
                f"${CONTRACT_PAYOUT_DOLLARS:.2f} each, less what it cost).")
        live_rule = "reaches its level"
    else:
        rule = ("has stayed at or above that share of its potential profit (its contract "
                f"pairs at ${CONTRACT_PAYOUT_DOLLARS:.2f} each, less what it cost) for "
                f"{hold_days} days in a row: it is checked once a day, 24 hours apart, the "
                "last check at the checkpoint, and each earlier check reads the last quote "
                "of the 24 hours before it.")
        live_rule = (f"has held its level for {hold_days} days in a row (read on Kalshi's "
                     "hourly candles for the days before the run)")
    return ("no selling: every position is held until its markets pay out. A level: at each "
            "weekly entry checkpoint, a position (a pair) is sold whole "
            "once its realized profit (what selling it at the "
            f"bids would return, after the sale's fees, less what it cost) {rule} It is sold "
            "only while at least the days the Min. days to maturity select names remain "
            "before its last market stops trading. A position sold at a checkpoint is not "
            "bought again there. Sell is shut (no selling) while Rebalance is yes: the two "
            "are not simulated together. The Trading tab follows the "
            "level and minimum shown: saved there, a live run then sells at them, on real "
            "order books, once a "
            f"position {live_rule}. The Scenario Explorer and Interval Discount sections "
            "always show no selling.")


# The "Min. days to maturity" select's hover text: the rule its days set
# (backtester._simulate_at_discount's sell_min_days; _sell_days_option names
# each option)
_SELL_DAYS_TITLE = (
    "A position at its sell level is sold only while its last market stops trading at "
    "least this many days after the weekly checkpoint, counted in calendar days (UTC): "
    "the latest close date among its markets less the checkpoint's date. Nearer to "
    "maturity than that, it is held until it pays out. The backtest reads when each "
    "market actually stopped trading, so an event decided early counts as maturing "
    "early; a live run reads each market's scheduled close instead. Used only while "
    "Sell names a level.")


# Added to the summary line while a sell level is chosen
_SELL_SUMMARY_NOTE = (" A sale ends its trade on the sale day: its profit is what the sale "
                      "returned, after the sale's fees, less what it cost, and its slippage "
                      "is how far that falls short of its profit had it won. The Trading tab "
                      "follows this level and minimum: saved there, a live run sells at "
                      "them.")
# Closes the summary line's reach sentence on a page that has the Sell view
# (the Sell and Min. days to maturity selects reach the same sections); the
# second is for a page with no Scenario Explorer grid
_SELL_REACH = ("Sell and Min. days to maturity change the trade sections only; the k̂ "
               "figures do not depend on them, and the Scenario Explorer and Interval "
               "Discount sections always show no selling.")
_SELL_REACH_NO_EXPLORER = ("Sell and Min. days to maturity change the trade sections only; "
                           "the k̂ figures do not depend on them, and the Interval Discount "
                           "section always shows no selling.")
# Beside the select when the page keeps it shut, by the payload's "sell_state"
_SELL_NOTES = {
    "not simulated": "(not simulated in this backtest)",
    "unavailable": "(not available on this page; see the log)",
}
# Why a sidecar chunk could not be loaded ({file}: the address its <script>
# element asked for), the {reason} of the summary line's "unavailable" template
_SIDECAR_MISSING = ("its file {file} could not be loaded: reload the page, since a "
                    "newer backtest may have replaced it, and keep the folder "
                    f"{DASHBOARD_FILES_DIRNAME} beside the page")
_SIDECAR_EMPTY = "its file {file} held no data"

# The filter bar's "Skip if closing within" select, right after Size cap: the
# setting's name as the bar's label (written out in _filter_bar_html, where
# the Trading tab's test reads the labels), the summary line and the red note
# name it; its hover text, the rule on every page (_CLOSE_TITLE) and, on a
# page that shows the other choices, what those choices show and that the
# Trading tab follows a choice picked there (_CLOSE_TITLE_CHOICES, added
# after it); the words an option whose choice the page has no results for
# adds; the grey note beside the select when the page shows no other choice,
# by whether the run worked out the other choices at all ("unavailable") or
# not ("not simulated"); the grey note the page's script shows there at any
# choice but the run's own; and the summary line's closing sentence on a page
# that shows the other choices (_NO_EXPLORER: a page with no Scenario
# Explorer grid)
_CLOSE_LABEL = "Skip if closing within"
_CLOSE_TITLE = (
    "The bot doesn't buy a pair, or add to one, when either contract stops trading within "
    "this many days of the moment it looks; off buys however soon they close. Sales and "
    "trims are never held back. This backtest looks at each weekly entry checkpoint and "
    "judges a contract on its scheduled close or, where none is known, on the start "
    "(00:00 UTC) of the last day its wording names; a live run reads Kalshi's listed close "
    "time.")
_CLOSE_TITLE_CHOICES = (
    " At any other choice the results have no rebalancing and no selling, and the Scenario "
    "Explorer, the Empirical k̂ section and cards and the Interval Discount section show "
    "the run's own choice (the primary). The Trading tab follows a choice picked here: "
    "saved there, live runs skip contracts that close that soon.")
_CLOSE_OPTION_UNAVAILABLE = " (no results)"
_CLOSE_NOTES = {
    "not simulated": "(the other choices were not simulated in this backtest)",
    "unavailable": "(this page has no results for the other choices; see the log)",
}
_CLOSE_OTHER_NOTE = (
    "The results at this choice have no rebalancing and no selling (Rebalance and Sell are "
    "worked out for the run's own choice only, so those menus are shut); the Scenario "
    "Explorer, the Empirical k̂ section and cards and the Interval Discount section show "
    "the run's own choice.")
_CLOSE_REACH = (f'"{_CLOSE_LABEL}" changes the trade sections only; the k̂ figures, the '
                "Scenario Explorer and the Interval Discount section show the run's own "
                "choice.")
_CLOSE_REACH_NO_EXPLORER = (f'"{_CLOSE_LABEL}" changes the trade sections only; the k̂ '
                            "figures and the Interval Discount section show the run's own "
                            "choice.")
# The red note's words for this setting: a proposal's Rebalance or Sell value
# the bar cannot show beside another choice, which it shows only at the run's
# own choice ({own}: that choice's words), and a choice
# config.BUY_MIN_DAYS_TO_CLOSE_CHOICES holds that the page has no results for
# (its option shut, or not on the page's menu at all; the log says why)
_CLOSE_SYNC_NOT_WITH = ("{field} {value} (shown only at " + _CLOSE_LABEL
                        + " {own}, this run's own choice)")
_CLOSE_SYNC_UNAVAILABLE = "{field} {value} (this page has no results for that choice; see the log)"


def _close_option(days: int) -> str:
    """
    Name a "Skip if closing within" choice as the bar's select and the Trading tab do.

    The words of the live "Live settings:" line and the Trading tab's table
    (config.live_setting_text), so the two pages word every choice alike.

    Args:
        days (int): A choice, whole days, 0 for off.

    Returns:
        str: "off" for 0, else e.g. "7 days".
    """
    return live_setting_text("buy_min_days_to_close", None if days == 0 else days)


def _close_phrase(days: int) -> str:
    """
    What a scenario's summary phrase gains at a "Skip if closing within" choice other than the run's own.

    Args:
        days (int): The choice, whole days, 0 for off.

    Returns:
        str: e.g. ', "Skip if closing within" 3 days' (', "Skip if closing
            within" off' for 0).
    """
    return f', "{_CLOSE_LABEL}" {_close_option(days)}'


def _close_text(days: list[int]) -> dict:
    """
    The words the page's script needs for the other "Skip if closing within" choices.

    _filter_payload ships them as the base block's "close_text", and only on
    a page whose run worked out the other choices, so a page without them
    keeps exactly its base block.

    Args:
        days (list[int]): The other choices, in the base block's "close"
            order (ascending, 0 for off).

    Returns:
        dict: "field" (the setting's name in the red note), "values" (each
            choice config.BUY_MIN_DAYS_TO_CLOSE_CHOICES holds, by its days
            as a string, in _close_option's words), "phrases" (each choice's
            _close_phrase, in "close" order), "note" (_CLOSE_OTHER_NOTE, the
            grey note at any choice but the run's own), "not_with"
            (_CLOSE_SYNC_NOT_WITH) and "unavailable" (_CLOSE_SYNC_UNAVAILABLE).
    """
    return {"field": _CLOSE_LABEL,
            "values": {str(d): _close_option(d) for d in BUY_MIN_DAYS_TO_CLOSE_CHOICES},
            "phrases": [_close_phrase(d) for d in days],
            "note": _CLOSE_OTHER_NOTE,
            "not_with": _CLOSE_SYNC_NOT_WITH,
            "unavailable": _CLOSE_SYNC_UNAVAILABLE}


def _close_own_option(value) -> tuple[str, str]:
    """
    The value and words of the run's own "Skip if closing within" choice, as recorded.

    Used for the select's one option on a page that shows no other choice:
    the run's own value as the run recorded it (BacktestSweep.buy_min_days_to_close,
    or the base block's "close_own").

    Args:
        value: The recorded value: whole days when the rule was on, 0 or
            False when it was off, None (or anything else) when not
            recorded.

    Returns:
        tuple[str, str]: The option's value (the days, "0" for off; "" when
            not recorded) and its words (_close_option's, or "not
            recorded").
    """
    if value is False:
        return "0", _close_option(0)
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return str(value), _close_option(value)
    return "", "not recorded"

# What the filter bar reaches beyond the seven sections it re-scopes whole,
# said once, for the bar's summary line and its tests: the interval-discount
# section follows its k and size cap alone, always at the primary spread band
# and always with the tier floors on (its k-hat and per-k runs are the whole
# primary band's run as simulated), and the scenario explorer's selects
# follow the bar's scenario on each axis it has a select for (the explorer's
# script defines window.dashScenarioSelect, which the bar's calls after every
# redraw; an axis moves when the bar's label on it changes) while staying
# usable on their own. _BAR_REACH and the other sentences that name a Tier
# floors choice in the explorer's reach are for an explorer with a Tier
# floors select of its own; an explorer without one reads one of
# _BAR_REACH_NO_EXPLORER_TIERS. Category and tag reach neither: the explorer compares
# whole runs, and the interval-discount section's population is the whole
# primary band.
_BAR_REACH = ("The Interval Discount section follows only the bar's k and size cap (at the "
              "primary spread band, tier floors on — never its Tier floors choice), and the "
              "Scenario Explorer's selects follow its band, Tier floors choice, k and size "
              "cap; category and tag reach neither.")

# The same sentence for each page that lacks one of the two: the summary line
# never claims a reach the page does not have. The interval-discount section
# cannot follow the bar when there is no sweep (it shows its placeholder) or
# its data could not be built (_KdVisitor failed: it shows the run's own k and
# cap, and says so); the scenario explorer has no grid — hence no script, and
# nothing for the bar to move — without the band sweep, or when its data could
# not be built at all; and it follows the bar's band and k but not its size
# cap when its data had to be rebuilt from the sweep's own eager points (its
# visitor failed) while the bar offers more caps — it then has the run's own
# cap alone, so the bar's other caps name nothing in it. The base block
# carries whichever applies (_filter_payload, through _bar_reach), so the line
# Python renders and the one the script fills say the same. Every variant
# says the Interval Discount section does not follow the Tier floors choice:
# either it follows the bar with the tier floors on, or the bar does not
# reach it at all.
_BAR_REACH_NO_EXPLORER = ("The Interval Discount section follows only the bar's k and size "
                          "cap (at the primary spread band, tier floors on — never its Tier "
                          "floors choice), not its category or tag; this page has no "
                          "Scenario Explorer grid for the bar to reach.")
_BAR_REACH_OWN_CAP = ("The Interval Discount section follows only the bar's k and size cap "
                      "(at the primary spread band, tier floors on — never its Tier floors "
                      "choice), and the Scenario Explorer's selects follow its band, Tier "
                      "floors choice and k but not its size cap — the explorer shows the "
                      "run's own size cap only on this page; category and tag reach neither.")
_BAR_REACH_EXPLORER_ONLY = ("The Scenario Explorer's selects follow the bar's band, Tier floors "
                            "choice, k and size cap (not its category or tag); the bar does "
                            "not reach the Interval Discount section on this page.")
_BAR_REACH_EXPLORER_ONLY_OWN_CAP = (
    "The Scenario Explorer's selects follow the bar's band, Tier floors choice and k (not its "
    "size cap — the explorer shows the run's own size cap only on this page — nor its "
    "category or tag); the bar does not reach the Interval Discount section on this page.")
_BAR_REACH_STATIC = ("The bar reaches neither the Interval Discount section on this page nor "
                     "a Scenario Explorer grid.")

# The four sentences with an explorer grid, for a page whose explorer has no
# Tier floors select of its own: the explorer then shows the tier floors on
# whatever the bar's choice (a page without a tier-floors-off family offers
# only "on"), and the line says so. Keyed by (kd_follows, explorer_caps).
_BAR_REACH_NO_EXPLORER_TIERS = {
    (True, True): ("The Interval Discount section follows only the bar's k and size cap (at "
                   "the primary spread band, tier floors on — never its Tier floors choice), "
                   "and the Scenario Explorer's selects follow its band, k and size cap but "
                   "not its Tier floors choice; category and tag reach neither."),
    (True, False): ("The Interval Discount section follows only the bar's k and size cap (at "
                    "the primary spread band, tier floors on — never its Tier floors "
                    "choice), and the Scenario Explorer's selects follow its band and k but "
                    "neither its size cap nor its Tier floors choice — the explorer shows the "
                    "run's own size cap only on this page; category and tag reach neither."),
    (False, True): ("The Scenario Explorer's selects follow the bar's band, k and size cap "
                    "(not its Tier floors choice, category or tag); the bar does not reach "
                    "the Interval Discount section on this page."),
    (False, False): ("The Scenario Explorer's selects follow the bar's band and k (not its "
                     "size cap — the explorer shows the run's own size cap only on this page "
                     "— nor its Tier floors choice, category or tag); the bar does not reach "
                     "the Interval Discount section on this page."),
}


def _bar_reach(kd_follows: bool, explorer_follows: bool, *, explorer_caps: bool = True,
               explorer_tiers: bool = True) -> str:
    """
    Say what the filter bar reaches beyond the sections it re-scopes whole.

    Args:
        kd_follows (bool): Whether the interval-discount section follows the
            bar's k and size cap (its data, "kd", was built). It never
            follows the Tier floors choice, and every sentence says so.
        explorer_follows (bool): Whether the page carries the scenario
            explorer's grid and script, whose selects follow the bar.
        explorer_caps (bool): Keyword-only. Whether the explorer's size-cap
            axis is the bar's, so its cap select follows the bar's too. False
            when the explorer shows the run's own cap only while the bar
            offers more (its data rebuilt from the sweep's own eager points);
            ignored when explorer_follows is False. True (default).
        explorer_tiers (bool): Keyword-only. Whether the explorer follows the
            bar's Tier floors choice, i.e. has a Tier floors select of its
            own. False when it has none (it then shows the tier floors on
            whatever the bar's choice); ignored when explorer_follows is
            False. True (default).

    Returns:
        str: _BAR_REACH, _BAR_REACH_OWN_CAP, _BAR_REACH_NO_EXPLORER,
            _BAR_REACH_EXPLORER_ONLY, _BAR_REACH_EXPLORER_ONLY_OWN_CAP,
            _BAR_REACH_STATIC, or (explorer_tiers False) one of
            _BAR_REACH_NO_EXPLORER_TIERS.
    """
    if not explorer_follows:
        return _BAR_REACH_NO_EXPLORER if kd_follows else _BAR_REACH_STATIC
    if not explorer_tiers:
        return _BAR_REACH_NO_EXPLORER_TIERS[(kd_follows, explorer_caps)]
    if kd_follows:
        return _BAR_REACH if explorer_caps else _BAR_REACH_OWN_CAP
    return _BAR_REACH_EXPLORER_ONLY if explorer_caps else _BAR_REACH_EXPLORER_ONLY_OWN_CAP

# The filter bar's summary line, as templates: _filter_summary_text fills them
# for the page as rendered and the page's script fills them (D.text) for every
# other selection, so the two can never word one selection differently.
# {scenario} is "scenario" filled (_scenario_phrase: a band's _band_where —
# with the tier floors off, its _tier_off_where — a k's text and a size cap's
# _cap_text), {count} and {band_count} a _trade_count, {n} a bare count and
# {selection} the menus' ticks named (_selection_name). "other_scenario" closes the
# whole-run view of any scenario but the primary, and "other_run" the primary
# band, k and size cap with the tier floors off at a band where they bind
# (its own simulation too). "missing" is a scenario the run never simulated
# (a cell a hand-built sweep left out, or a binding band's tier-floors-off
# view at a size cap other than the run's own), "loading" the line shown
# while a scenario's chunk is inflated, and "unavailable" a chunk that could
# not be loaded: {failed} is the scenario asked for, {reason} the error and
# {scenario} the one the sections still show. "rebalance" closes a
# scenario's phrase when the Rebalance choice is yes (followed by the phrase
# of the Min. price movement shown, which the base block's moves carry), and
# "rebalance_note" is added to the line then; a scenario with it yes is
# always its own simulation, so its whole-run view closes on "other_run" at
# the primary band, k and size cap. So is one at a sell level, whose phrase
# the base block's sell_levels carry, and "sell_note" is added to the line
# while a level is chosen. "sidecar_missing" and "sidecar_empty" are a
# sidecar chunk file's {reason} in "unavailable": it could not be loaded, or
# it ran without handing anything over ({file}: the address asked for).
# The filter bar's Exclude categories and Exclude tags menus: check-box
# dropdowns. A category ticked is left out of the figures the bar re-scopes,
# and so is a tag ticked ("Category · Tag": that tag's trades in that
# category; every other tag counts in full). The page shows what the live
# filter's rule keeps (config.trade_filter_for) when it lists, per group of
# kept categories whose names differ only in letter case (one category to
# that rule), the group's categories unless every tag of the group is
# ticked, and, for a group with tags ticked, every tag of the group not
# ticked, tied to its category. Each menu's label in the bar (which the live-rule line
# names it by, _tick_phrase), the words of each menu's "All" box (the first
# leaves out every category, the second every tag it shows; both rendered
# unticked), of each menu's button while nothing is ticked, the hover text
# each menu carries, how many names the summary line spells out before it
# counts the rest, and the menus' styling.
_MENU_CAT_LABEL = "Exclude categories"
_MENU_TAG_LABEL = "Exclude tags"
_MENU_CAT_ALL = "All categories"
_MENU_CAT_NONE = "None"
_MENU_TAG_ALL = "All tags"
_MENU_TAG_NONE = "None"
_MENU_CAT_TITLE = ("Tick a category to exclude its trades from the figures this bar "
                   "re-scopes. Ticking All categories excludes every category. What "
                   "remains is those trades' contribution to the run, not a run of "
                   "their own.")
_MENU_TAG_TITLE = ("Tick a tag to exclude its trades from the figures this bar re-scopes; "
                   "every other tag counts in full. Ticking All tags excludes every tag "
                   "listed. Lists only the tags of categories that are not excluded.")
_SELECTION_NAMES_SHOWN = 3
_MENU_STYLE = (
    "<style>"
    ".flt-multi{display:inline-block;position:relative;vertical-align:middle}"
    ".flt-multi>summary{display:inline-block;list-style:none;cursor:pointer;"
    "position:relative;padding:1px 20px 1px 6px;border:1px solid #767676;"
    "border-radius:3px;background:#FFFFFF;min-width:96px;max-width:260px;"
    "overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:13px}"
    ".flt-multi>summary::-webkit-details-marker{display:none}"
    ".flt-multi>summary::after{content:'\\25BE';position:absolute;right:6px}"
    ".flt-multi.flt-off>summary{color:#9E9E9E;border-color:#C4C4C4;pointer-events:none}"
    ".flt-multi>div{position:absolute;left:0;top:100%;z-index:1001;background:#FFFFFF;"
    "border:1px solid #767676;border-radius:3px;box-shadow:0 2px 6px rgba(0,0,0,.2);"
    "max-height:340px;overflow-y:auto;padding:4px 10px 4px 6px;white-space:nowrap}"
    ".flt-multi label{display:block;padding:1px 0;font-size:13px}"
    ".flt-multi label[hidden]{display:none}"
    "</style>"
)

_SUMMARY_TEMPLATES = {
    "scenario": "{where}, {k}, {cap}",
    "all": "Showing every trade of the run at {scenario}: {count}.",
    "other_scenario": (" This spread band, k and size cap is its own simulation, "
                       "not a slice of the primary run."),
    "other_run": " This is its own simulation, not a slice of the primary run.",
    "rebalance": _REBALANCE_PHRASE,
    "rebalance_note": _REBALANCE_SUMMARY_NOTE,
    "sell_note": _SELL_SUMMARY_NOTE,
    "sidecar_missing": _SIDECAR_MISSING,
    "sidecar_empty": _SIDECAR_EMPTY,
    "missing": "Showing nothing: {scenario} was not simulated by this run.",
    "loading": "Loading {scenario}…",
    "unavailable": ("The filter could not load the data for {failed} ({reason}); "
                    "the sections show {scenario}."),
    "slice": ("Showing the run with {selection} at {scenario}: {n} of its {band_count}. "
              "Every figure drawn from an equity curve (return, drawdown, Sharpe, "
              "Sortino, the median monthly return, the benchmark's strategy row) is this "
              "selection's contribution: the starting balance plus these trades' P&L as "
              "that run booked it, not a standalone simulation."),
    # In a slice's place when nothing is left: every category left out, or
    # every tag of the categories kept ticked
    "none_kept": ("Showing no trades of the run at {scenario}: nothing is left after "
                  "the exclusions."),
    # A selection named (_selection_name), a kept category with every tag
    # ticked counting as left out: every category left out ("sel_none");
    # while no more categories are kept than are left out, the ones kept
    # ("sel_only", each a category's name, or the category except its ticked
    # tags, "sel_less"); otherwise the ones left out ("sel_excluded") and
    # each kept category with ticked tags except them ("sel_less"), the parts
    # joined by "sel_join". A list of category names is joined by
    # "names_join", and past _SELECTION_NAMES_SHOWN of them the first few and
    # how many more ("names_more"); a list of tags likewise, past that many
    # "tag_more" (one more) or "tags_more"; the parts of the line past that
    # many "sel_more", every part past the first few being a category with
    # tags excluded; and the "only" list, joined by "sel_join" when a part of
    # it names tags, past that many "only_more"
    "names_join": ", ",
    "names_more": "{names}, +{n} more",
    "tag_more": "{names} and 1 more tag",
    "tags_more": "{names} and {n} more tags",
    "sel_none": "every category excluded",
    "sel_only": "only {names}",
    "only_more": "{names}; and {n} more",
    "sel_excluded": "{names} excluded",
    "sel_less": "{category} except {tags}",
    "sel_join": "; ",
    "sel_more": "{names}; and {n} more with tags excluded",
    # Added to a slice's line when the page combined it from several tags'
    # figures itself (a mix of categories and tags has no view of its own)
    "mix_note": " Combined in the page from each tag's own figures.",
    # In the line's place when the list on screen cannot be mixed: {selection}
    # the ticks tried, {failed} the scenario they were tried at, {shown} what
    # is ticked again now ("mix_still" naming the ticks, or "mix_still_all"
    # with nothing ticked) and {at} empty — or, when the selects went back to
    # another scenario too, "mix_still_at" naming it
    "mix_unavailable": ("Not available: the run with {selection} at {failed} cannot be "
                        "shown (the page's build log says why). The page still shows "
                        "{shown}{at}."),
    "mix_still_all": "the whole run",
    "mix_still": "the run with {selection}",
    "mix_still_at": " at {scenario}",
    # The two menus' buttons: nothing ticked, every box ticked (every
    # category left out; every tag the Exclude tags menu shows), and how many (one
    # ticked reads as its own name)
    "menu_cat_none": _MENU_CAT_NONE,
    "menu_cat_every": _MENU_CAT_ALL,
    "menu_cat_n": "{n} categories",
    "menu_tag_none": _MENU_TAG_NONE,
    "menu_tag_all": _MENU_TAG_ALL,
    "menu_tag_n": "{n} tags",
    # Every summary line ends with what the bar reaches beyond the sections
    # it re-scopes whole (the key keeps its first name, which the script
    # reads); _filter_payload swaps in _bar_reach's sentence for the page —
    # this default is a page whose interval-discount section and scenario
    # explorer both follow the bar
    "unfiltered": f" {_BAR_REACH}",
}

# Shown in the bar's place when the filter's data cannot be built (DR-66: the
# absence of a control must not be the only sign that it failed)
_FILTER_UNAVAILABLE_HTML = (
    '<p id="flt-unavailable" style="color:#B71C1C; font-size:14px; font-family:sans-serif;">'
    "The page-wide filter could not be built for this run (the log names the error); "
    "every section shows the primary spread band's full run.</p>")

def _filter_sync_note(exclusions: tuple[str, ...] | list[str] | None,
                      tag_exclusions: tuple[str, ...] | list[str] | None) -> str | None:
    """
    The grey note beside the Exclude menus when the Trading tab's proposal replaces a saved filter.

    Once the reader ticks or unticks a box, the bar tells the Trading tab
    the categories and the tags excluded here, which replace the saved
    excluded categories and tags in its proposal (none excluded here
    proposes none), but for any the menus do not list, which the Trading
    tab keeps excluding.

    Args:
        exclusions (tuple[str, ...] | list[str] | None): The categories the
            saved live defaults exclude (sync["live_exclusions"]), or None.
        tag_exclusions (tuple[str, ...] | list[str] | None): The tags they
            exclude (sync["live_tag_exclusions"]), or None.

    Returns:
        str | None: The note, or None when the saved defaults exclude no
            category and no tag.
    """
    if not exclusions and not tag_exclusions:
        return None
    named = []
    if exclusions:
        named.append(f"categories ({', '.join(exclusions)})")
    if tag_exclusions:
        named.append(f"tags ({', '.join(tag_exclusions)})")
    return ("A box ticked or unticked here makes the Trading tab propose the categories "
            f"and tags excluded here in place of the saved excluded {' and '.join(named)}; "
            "one this page does not list stays excluded.")


# Why the live dashboard's Trading tab is not following the bar's choice: the
# red note (flt-sync-note) the script shows in place of telling the Trading
# tab, until the reader's next choice. The bar's band, k or size cap was not
# recorded by the run, or its k or cap is not above zero (no live settings
# have one); the ticks keep none of the scenario's trades (every category,
# say); a name the defaults server would refuse as a live exclusion
# (_sync_refused); or every tag of a category ticked while a category whose
# name differs from it only in letter case still keeps a tag, which the page
# shows left out but a live filter, reading the two as one category, cannot
# leave out whole (syncLists' split). The fifth reason, more names or a longer
# query than the Trading tab carries, is worded from the page's own limits
# (_sync_too_long_text)
_SYNC_BLOCKED_TEXT = {
    "sync_unrecorded": ("The Trading tab is not following this bar: the run did not record "
                        "this scenario's spread band, k or size cap, or its k or size cap "
                        "is not above zero, so it is not a live setting."),
    "sync_all_excluded": ("The Trading tab is not following this bar: the categories and "
                          "tags kept hold no trade of this scenario, so live runs would "
                          "trade only categories and tags this backtest gave no trade to. "
                          "Untick at least one category or tag with trades."),
    "sync_refused": ("The Trading tab is not following this bar: the defaults server would "
                     "refuse a category or tag ticked here as a live exclusion (a name "
                     "reading any or none, a category whose name holds "
                     f"“{TAG_SCOPE_SEPARATOR.strip()}”, which a live filter reads as a "
                     "category and a tag, or a name it cannot show as typed). Untick it."),
    "sync_twin_split": ("The Trading tab is not following this bar: every tag of a category "
                        "is ticked while a category whose name differs from it only in "
                        "letter case still keeps a tag. Live runs read the two names as one "
                        "category, so they cannot leave out the first without the second, "
                        "and a tag of it this backtest never saw would trade. Tick it in the "
                        f"{_MENU_CAT_LABEL} menu, which leaves out both, or untick one of "
                        "its tags."),
}

# The red note after the Trading tab's proposal is shown on the bar, naming
# each of its settings this page cannot show ("sync_not_here", its {items}
# joined by "sync_join"): one item per setting, worded by why — a value off
# the page's choices ("sync_off_grid"), a choice this page has no view of
# ("sync_no_view": the tier floors off, rebalancing or its minimum or days
# limit, or selling, where the run simulated none), a category or tag its
# menus do not list ("sync_unlisted"), or a sell level beside rebalancing,
# which the bar never shows together ("sync_not_with"). {field} is the
# setting's name on the bar ("sync_fields") and {value} its value in the
# words of the table on the Trading tab (config.live_setting_text): a size
# cap as a percentage ("sync_percent", "sync_cap_full" for no cap), a
# minimum price movement in cents ("sync_cents"), a "Rebalance until" limit
# as days before maturity ("sync_until_one", "sync_until_many"), a sell
# level as its share of the potential profit ("sync_sell_value"), a spread
# band as its two ends ("sync_band_value", each end as the shortest number
# that reads back as it: 0, not the query's 0.0) or "sync_band_none" for 0 to
# 1; k and Min. days to maturity as the query spells them, which are the
# table's words too. A choice on the bar changes on the Trading tab only the
# settings the reader chose, so it keeps these. "sync_unshown" goes first
# when the proposal could not be drawn (a chunk file that cannot be
# loaded): the bar still shows the scenario before it, and the reader's
# next choice proposes the settings the bar shows
_SYNC_APPLY_TEXT = {
    "sync_not_here": ("The bar cannot show all of the Trading tab's proposal: {items}. A "
                      "choice on the bar changes only the settings chosen, so the Trading "
                      "tab keeps these."),
    "sync_unshown": ("The bar could not show the Trading tab's proposal, so it still shows "
                     "the scenario before it; a choice on the bar proposes the settings the "
                     "bar shows."),
    "sync_join": "; ",
    "sync_off_grid": "{field} {value} (not among this page's choices)",
    "sync_no_view": "{field} {value} (not shown on this page)",
    "sync_unlisted": "{field}: {value} (not listed on this page)",
    "sync_not_with": "{field} {value} (not shown together with Rebalance yes)",
    "sync_fields": {"band": "Spread band", "tier": "Tier floors", "k": "k",
                    "cap": "Size cap", "rebalance": "Rebalance",
                    "move": "Min. price movement", "until": "Rebalance until",
                    "sell": "Sell", "days": "Min. days to maturity",
                    "category": _MENU_CAT_LABEL, "tag": _MENU_TAG_LABEL},
    "sync_band_value": "{low}-{high}",
    "sync_band_none": live_setting_text("spread_band", (0.0, 1.0)),
    "sync_percent": "{n}%",
    "sync_cap_full": live_setting_text("size_cap", 1.0),
    "sync_cents": "{n}c",
    "sync_until_one": live_setting_text("rebalance_min_days_to_maturity", 1),
    "sync_until_many": "{n} days before maturity",
    "sync_sell_value": "{n}% of potential profit",
    "sync_on": _REBALANCE_OPTION_YES,
    "sync_off": "off",
    "sync_any": "any",
}


def _sync_limits() -> dict:
    """
    The defaults server's limits on one proposal, as the bar's script reads them.

    Returns:
        dict: "max_names" (config.DEFAULTS_SERVER_MAX_FILTER_NAMES: the most
            excluded categories, and the most excluded tags, one proposal
            may name), "max_query_bytes" (config.TRADING_QUERY_MAX_BYTES:
            the longest query the Trading tab carries, counted as the live
            dashboard's tab page counts it) and "max_form_bytes"
            (_sync_max_form_bytes: the longest those fields may come to as
            the trading page posts them back).
    """
    return {"max_names": DEFAULTS_SERVER_MAX_FILTER_NAMES,
            "max_query_bytes": TRADING_QUERY_MAX_BYTES,
            "max_form_bytes": _sync_max_form_bytes()}


def _sync_too_long_text(limits: dict) -> str:
    """
    The red note while the bar's ticks name more than one proposal takes.

    Worded from the limits the page ships (_sync_limits, in the sync
    target), so the text states exactly what the script tests.

    Args:
        limits (dict): "max_names", "max_query_bytes" and "max_form_bytes".

    Returns:
        str: The text.
    """
    return ("The Trading tab is not following this bar: the defaults server takes at most "
            f"{limits['max_names']} excluded categories and {limits['max_names']} excluded "
            "tags in one proposal, letter-case twins counted, and the Trading tab carries a "
            f"query of at most {limits['max_query_bytes']:,} bytes after “/confirm?” (each ' "
            f"taking three bytes), and at most {limits['max_form_bytes']:,} as the trading "
            "page posts it back (where each ! ' ( ) ~ takes three bytes and a space one). "
            "Untick some boxes.")


def _sync_max_form_bytes() -> int:
    """
    The longest the proposal's fields may come to as the trading page posts them back.

    The trading page's form repeats the proposal's fields and adds its own
    (config.DEFAULTS_SERVER_CONFIRM_FORM_EXTRA_BYTES), and is posted to
    "/confirm", whose path and body together the defaults server reads up to
    config.DEFAULTS_SERVER_MAX_REQUEST_BYTES. A browser encodes a posted form
    a little differently from encodeURIComponent (each ! ' ( ) ~ as three
    bytes, a space as "+"), which the script counts (formLength).

    Returns:
        int: The most bytes the proposal's fields may take in the posted
            form, less config.DASHBOARD_SAVE_HEADROOM_BYTES.
    """
    return (DEFAULTS_SERVER_MAX_REQUEST_BYTES - len("/confirm")
            - DEFAULTS_SERVER_CONFIRM_FORM_EXTRA_BYTES - DASHBOARD_SAVE_HEADROOM_BYTES)


def _sync_refused(categories: list[str], subcats: list[tuple[str, str]]) -> dict:
    """
    The categories and tags the bar may not propose: the server would refuse them.

    Each category is asked of config.filter_name_refusal as the bar would
    send it (exclude_category), and each tag as "Category · Tag"
    (exclude_tag); a tag is refused too when the live filter would not read
    it back as that category and tag (config.split_tag splits at the first
    separator, so a category whose name holds one is misread). The script
    tells the Trading tab nothing while it would send one of them, and says
    so with _SYNC_BLOCKED_TEXT["sync_refused"]; the names file written beside
    the page leaves them out (_filter_names_record).

    Args:
        categories (list[str]): The menus' categories, in the bar's order.
        subcats (list[tuple[str, str]]): The menus' (category, tag) pairs, in
            the bar's order.

    Returns:
        dict: "categories" and "tags": the indexes, into those lists, of the
            names the server would refuse.
    """

    def tag_refused(category: str, tag: str) -> bool:
        """Whether this tag, tied to its category, would be refused or misread."""
        name = f"{category}{TAG_SCOPE_SEPARATOR}{tag}"
        return (filter_name_refusal("exclude_tags", name) is not None
                or split_tag(name) != (category, tag))

    return {"categories": [i for i, name in enumerate(categories)
                           if filter_name_refusal("exclude_categories", name) is not None],
            "tags": [i for i, (category, tag) in enumerate(subcats)
                     if tag_refused(category, tag)]}


def _sync_target(sweep: BacktestSweep | None, start_date: date, today: date) -> dict:
    """
    What the filter bar tells the Trading tab besides the scenario on screen.

    The bar tells the live dashboard's tab page its settings as the trading
    page's query (its spread band, Tier floors choice, k, size cap,
    "Skip if closing within" choice, Rebalance choice, Min. price movement,
    "Rebalance until" choice, Sell
    level and Min. days to maturity, each category ticked in the Exclude
    categories menu as a category live runs must not trade, and each tag
    ticked in the Exclude tags menu as a tag they must not trade); this is
    the rest, fixed when the page is built. The defaults server accepts no
    source note but one of the shapes config.LIVE_DEFAULTS_SOURCE_PATTERN
    allows, so the note is checked against that pattern here, as the server
    checks it (whole, ASCII digits only), and left out should it ever not
    match.

    Args:
        sweep (BacktestSweep | None): The run's sweep, read for its
            same-event ladder setting beside config.py's, and for what it
            recorded of the saved live defaults: whether they rebalance
            (and their "Rebalance until" days limit), whether they sell, and
            the categories and tags they exclude. None for a page built
            without one.
        start_date (date): The backtest's first day (the Period line's).
        today (date): The Period line's last day (UTC).

    Returns:
        dict: "dashboard_origins" (config.LIVE_DASHBOARD_ORIGINS, as a list:
            the tab page's two addresses, the only senders the bar listens
            to and the only receivers it tells);
            "source" (the note the saved file keeps: "backtest dashboard for
            <start> to <today>", plus a note when the run's same-event ladder
            setting differed from config.py's, so its pairs are not the live
            bot's; None if it would not match the pattern);
            "live_rebalances" (whether the saved live defaults rebalance, as
            the run recorded them: the note beside the Exclude menus on a
            page with the Rebalance view shows only then, since Rebalance no
            proposes turning it off);
            "live_rebalance_until" (their "Rebalance until" days limit, as the
            run recorded it, when they rebalance; None for no limit, for
            saved defaults that do not rebalance and for a run that recorded
            neither: the note on a page with the "Rebalance until" choices
            shows only with a limit, since "maturity" proposes turning it
            off);
            "live_sells" (whether they sell: the Sell view's note shows only then);
            "live_exclusions" (the categories they exclude, as a list, or None)
            and "live_tag_exclusions" (the tags they exclude, likewise): the
            note that the Trading tab's proposal replaces them names them;
            and the defaults server's limits on one proposal (_sync_limits:
            "max_names", "max_query_bytes" and "max_form_bytes"), past
            which the script tells the Trading tab nothing and shows the
            sync_too_long text (_sync_too_long_text, worded from them).
    """

    def day(value: date) -> str:
        """
        Write a date as YYYY-MM-DD.

        Args:
            value (date): A date, or a datetime (its calendar day is used).

        Returns:
            str: The ISO date.
        """
        return (value.date() if isinstance(value, datetime) else value).isoformat()

    source = f"backtest dashboard for {day(start_date)} to {day(today)}"
    ladders = None if sweep is None else sweep.same_event_ladders
    configured = None if sweep is None else sweep.config_same_event_ladders
    # Only a recorded setting that differs from a recorded configured switch
    # is named: the pattern allows exactly this note
    if type(ladders) is bool and type(configured) is bool and ladders != configured:
        source += (f" (same-event ladders {'on' if ladders else 'off'}, config.py "
                   f"{'on' if configured else 'off'}: its pairs are not the live bot's)")
    if not re.fullmatch(LIVE_DEFAULTS_SOURCE_PATTERN, source, re.ASCII):
        source = None
    rebalances = getattr(sweep, "live_rebalance", None) is True
    return {
        "dashboard_origins": list(LIVE_DASHBOARD_ORIGINS),
        "source": source,
        "live_rebalances": rebalances,
        # A days limit counts only with rebalancing on, as the live settings hold it
        "live_rebalance_until": (getattr(sweep, "live_rebalance_min_days_to_maturity", None)
                                 if rebalances else None),
        "live_sells": getattr(sweep, "live_sell_at", None) is not None,
        "live_exclusions": _recorded_names(getattr(sweep, "live_exclude_categories", None)),
        "live_tag_exclusions": _recorded_names(getattr(sweep, "live_exclude_tags", None)),
        **_sync_limits(),
    }


def _recorded_names(value) -> list[str] | None:
    """
    Read a recorded filter as a list of names, or None.

    Args:
        value: BacktestSweep.live_exclude_categories or live_exclude_tags as
            recorded.

    Returns:
        list[str] | None: Its names, when it is a non-empty tuple or list of
            strings; None otherwise (none recorded, or not a filter).
    """
    if (isinstance(value, (tuple, list)) and value
            and all(isinstance(name, str) for name in value)):
        return list(value)
    return None

# Every compared field of a BacktestTrade, in declaration order: _list_key's
# identity of a trade list is these values, trade by trade, plus the
# fingerprints of the trade's marks (the prices that value an open trade at
# market), the one field left out here because it is not compared.
# Every compared field, and the report-only fields the trade rows show
# (left out of BacktestTrade's equality, but two lists differing in them
# draw different rows)
_TRADE_FIELDS = (tuple(f.name for f in dataclasses.fields(BacktestTrade) if f.compare)
                 + ("scheduled_close_a", "scheduled_close_b", "quote_age_hours_a",
                    "quote_age_hours_b", "next_day_volume_share"))

# The walk logs its progress about this many times over a size-cap sweep's
# grid, whose cells are simulated as they are read.
_WALK_PROGRESS_LINES = 20


def _no_off_cell(band: tuple[float, float] | None, k: float | None) -> dict:
    """
    The tier-floors-off cell of a grid with no tier-off family: no point at any cap.

    Args:
        band (tuple[float, float] | None): Ignored.
        k (float | None): Ignored.

    Returns:
        dict: {}.
    """
    return {}


@dataclass(frozen=True)
class _GridSource:
    """
    Every spread band x k x per-trade size cap scenario the page can show.

    The filter bar's three scenario selects index these axes, and the one
    walk over them (_walk_grid) hands each cell to the page's visitors. A
    cell is simulated ON DEMAND when it comes from a size-cap sweep
    (backtester.CapSweep.cell), or looked up among the sweep's eager points
    otherwise — which is why the walk, not a dict of every point, is the
    interface: a whole cap grid's points would hold gigabytes.

    Built by _grid_source; the primary scenario always resolves to the
    page's own trades and curve (the visitors substitute them), never to a
    copy looked up again.

    Attributes:
        bands (tuple): Resolved (floor, ceiling) band tuples, ascending; or
            (None,) when the run recorded none (no sweep, or a hand-built
            one) — a single "not recorded" band.
        ks (tuple): Interval discounts, ascending; (None,) when neither a
            sweep nor an override recorded one.
        caps (tuple): Per-trade size caps, ascending, 1.0 meaning no cap;
            (the primary point's size_cap,) without a size-cap sweep — None
            when not recorded.
        primary (tuple[int, int, int]): The (band, k, cap) indexes of the
            run's own scenario — the page as rendered.
        cell: Callable (band, k) -> {cap: {population: SweepPoint}}; {} for a
            cell the sweep never simulated (a ragged hand-built sweep). May
            simulate (a size-cap sweep) and so may raise.
        calibrations (dict): Band -> that band's IntervalCalibration (or
            None). The primary band's falls back to sweep.calibration.
        events (frozenset): (event ticker, fallback category) of every trade
            any cell can show, so the bar can list every category and tag
            before a cell is simulated.
        checks (bool): Whether the band sweep ran (cells then carry the
            "time_series", "ladder" and "cross" populations too).
        cap_sweep: The backtester.CapSweep the cells come from, or None —
            read only for its simulated / reused counters in the walk's log.
        fallback: Callable () -> _GridSource, or None: the eager-only source
            the walk falls back to when a size-cap cell cannot be simulated.
        tier_binds (tuple | None): Per band, whether the run simulated it
            again with the deadline-gap tier floors off (True) or the tiers
            never bind there, so its tier-on run stands in (False) —
            _tier_off_binds; None when the page has no tier-floors-off view
            at all (no family, an incomplete one, or an unrecorded band).
        off_cell: Callable (band, k) -> {cap: {population: SweepPoint}} — a
            binding band's tier-floors-off points (stamped tier_floors
            False): at every cap of the grid, simulated on demand by the
            tier-floors-off size-cap sweep (BacktestSweep.tier_off_cap_sweep,
            off_cap_sweep below) when the grid is a size-cap grid that can
            use it, else the family's eager points
            (BacktestSweep.tier_off_scenarios) filed under the run's own
            size cap alone; {} for a band the tiers never bind at or a cell
            the family never simulated. Read by the walk for binding bands
            only (_walk_once), and — like cell — may simulate and so may
            raise.
        off_calibrations (dict): Binding band -> its tier-off
            IntervalCalibration (BacktestSweep.tier_off_calibrations_by_band);
            a non-binding band reads its tier-on calibration instead.
        off_events (frozenset): (event ticker, fallback category) of every
            trade a tier-off cell can show — the tier-floors-off size-cap
            sweep's entry events when it is used, and the family's eager
            trades — so the bar lists a category only a tier-off run traded.
            Kept by off_fallback's grid, so the bar's labels never move.
        off_cap_sweep: The backtester.CapSweep the off cells come from (the
            tier-floors-off one), or None — read for its simulated / reused
            counters in the walk's log, and by generate_dashboard to say in
            the header when a run's tier-off size-cap sweep could not be used.
        off_fallback: Callable () -> _GridSource, or None: this grid with its
            off cells read from the family's eager points at the run's own
            cap (off_cap_sweep None) — what the walk falls back to when an
            off cell cannot be simulated, keeping the tier-on cap axis
            (_walk_once).
        sell: The backtester.SellSweep the page's Sell select is built from
            after the walk (_build_sell_grid), when its bands, ks and caps fit
            this grid (_with_sell); None without it. Its cells are never walked
            here: they are simulated in worker processes, level by level.
        rebalance_cell: Callable (band, k) -> {cap: {population:
            SweepPoint}} — the same cell simulated with held pairs
            rebalanced: topped up to their Kelly size and sold down to it
            at each weekly run (BacktestSweep.rebalance_sweep's tier-on
            sweep, run as the walk reads it, so it may raise); None when the
            page has no Rebalance view (_with_rebalance).
        rebalance_off_cell: The same over a binding band's tier-floors-off
            run; {} for a band the tiers never bind at; None unless the grid
            has both the tier-off view and a family over it.
        rebalance_sweeps (dict): Tier floors off (bool) -> the CapSweep
            behind those cells, read only for its simulated / reused
            counters in the walk's log; empty without the view, and without
            the True key when the tier-off half is not shown.
        moves (tuple[float, ...]): The minimum price movements the
            Rebalance family covers (backtester.RebalanceSweep.min_moves),
            in dollars, ascending: with one, a held pair is topped up or
            sold down only once its total price has moved that far, up or
            down, since the last trade on it. Empty when the family carries
            none, or the page has no Rebalance view.
        move_cell: Callable (band, k, tier floors off, start) -> an iterator
            of (minimum price movement, {cap: SweepPoint | SameMove}), one
            per minimum of moves, ascending
            (backtester.RebalanceSweep.move_grid over the grid's caps).
            `start` is {cap: the moves of that cell's rebalancing point}, so
            the run with no minimum is not simulated again. A SweepPoint is
            the "all" point of a run simulated at that minimum; a
            SameMove(None) says the cap's run is its rebalancing run with no
            minimum, and a SameMove(m) that it is the point yielded earlier
            at minimum m. The runs are simulated as the iterator is read, so
            it may raise. None without moves.
        move_stats (dict): Tier floors off (bool) -> the "simulated",
            "reused" and "same" counts move_cell's reads have added up for
            that setting, read only for the walk's log; empty until a cell
            is read.
        maturity_days (tuple[int, ...]): The "Rebalance until" choices the
            Rebalance family covers besides "maturity"
            (backtester.RebalanceSweep.maturity_days), whole days,
            ascending: with one, a held position is topped up or sold down
            only while its later market closes at least that many days after
            the run. Empty when the family carries none, or the page has no
            Rebalance view.
        maturity_cell: Callable (band, k, tier floors off, starts) -> an
            iterator of (choice, minimum price movement or None, {cap:
            SweepPoint | SameMaturity}): every choice of maturity_days,
            ascending, and in each no minimum then every minimum of moves,
            ascending (backtester.RebalanceSweep.maturity_grid over the caps
            `starts` names). `starts` is {cap: {minimum or None: (moves, days
            left)}}, the records of that cell's runs at "maturity" (the
            Rebalance run and each minimum's), so none is simulated again. A
            SweepPoint is the "all" point of a run simulated at that choice
            and minimum; a SameMaturity(m, None) says the cap's run is the
            run at "maturity" with minimum m (the Rebalance run for None),
            and a SameMaturity(m, d) that it is the point yielded earlier at
            choice d and minimum m. The runs are simulated as the iterator
            is read, so it may raise. None without maturity_days.
        maturity_stats (dict): Tier floors off (bool) -> the "simulated",
            "reused" and "same" counts maturity_cell's reads have added up
            for that setting, read only for the walk's log; empty until a
            cell is read.
        close_days (tuple[int, ...]): The other "Skip if closing within"
            choices the run worked out (backtester.CloseSweep.days: every
            choice of the menu but the run's own, in whole days, ascending,
            0 for off; with one, the backtest buys a pair only when both its
            contracts close at least that many days after the weekly
            checkpoint), each listed even when its results could not be
            read, so the page can name it. Empty when the run carried no such
            family, or one that holds no choice, does not fit this grid or
            cannot be read (_with_close).
        close_own (int | None): The run's own choice (CloseSweep.own_days, 0
            for off), whose results are the grid's main ones; None without
            close_days.
        close_attached (tuple[int, ...]): The choices of close_days whose
            results the walk reads (ascending): every one whose lazy sweeps
            could be built, less any the walk could not read to the end.
        close_sweeps (dict): (choice, tier floors off) -> the
            backtester.CapSweep that choice's cells come from at the grid's
            caps (CloseSweep.sweep), simulated as the walk reads them: the
            tier-on one for every attached choice and, when the grid has the
            tier-floors-off view, the tier-off one too (read at the binding
            bands only). Empty without an attached choice.
    """
    bands: tuple
    ks: tuple
    caps: tuple
    primary: tuple[int, int, int]
    cell: Callable[[tuple[float, float] | None, float | None], dict]
    calibrations: dict
    events: frozenset = frozenset()
    checks: bool = False
    cap_sweep: object | None = None
    fallback: Callable[[], "_GridSource"] | None = None
    tier_binds: tuple | None = None
    off_cell: Callable[[tuple[float, float] | None, float | None], dict] = _no_off_cell
    off_calibrations: dict = field(default_factory=dict)
    off_events: frozenset = frozenset()
    off_cap_sweep: object | None = None
    off_fallback: Callable[[], "_GridSource"] | None = None
    sell: object | None = None
    rebalance_cell: Callable[[tuple[float, float] | None, float | None], dict] | None = None
    rebalance_off_cell: Callable[[tuple[float, float] | None, float | None],
                                 dict] | None = None
    rebalance_sweeps: dict = field(default_factory=dict)
    moves: tuple[float, ...] = ()
    move_cell: Callable | None = None
    move_stats: dict = field(default_factory=dict)
    maturity_days: tuple[int, ...] = ()
    maturity_cell: Callable | None = None
    maturity_stats: dict = field(default_factory=dict)
    close_days: tuple[int, ...] = ()
    close_own: int | None = None
    close_attached: tuple[int, ...] = ()
    close_sweeps: dict = field(default_factory=dict)


def _primary_calibration(sweep: BacktestSweep | None) -> IntervalCalibration | None:
    """
    The primary spread band's k-hat measurement.

    The one reading of it on the page: the filter's grid files it under the
    primary band (_band_calibrations, _unbanded_source), and the k-hat card
    rendered for the primary view reads it directly — so the card and the
    k-hat breakdown's "all" group for that band are one measurement.

    Args:
        sweep (BacktestSweep | None): The run's sweep, or None.

    Returns:
        IntervalCalibration | None: sweep.calibrations_by_band's entry for
            the primary band, else sweep.calibration (a sweep that ran
            without a band sweep carries only the latter); None with no
            sweep.
    """
    if sweep is None:
        return None
    return sweep.calibrations_by_band.get(sweep.primary.spread_band, sweep.calibration)


def _band_calibrations(sweep: BacktestSweep, bands: tuple) -> dict:
    """
    Each band's k-hat measurement, the primary band's falling back to the sweep's.

    Args:
        sweep (BacktestSweep): The run's sweep.
        bands (tuple): The grid's bands.

    Returns:
        dict: Band -> IntervalCalibration | None. The primary band reads
            _primary_calibration (sweep.calibrations_by_band, else
            sweep.calibration); every other band reads calibrations_by_band
            alone.
    """
    primary_band = sweep.primary.spread_band
    return {band: (_primary_calibration(sweep) if band == primary_band
                   else sweep.calibrations_by_band.get(band))
            for band in bands}


def _tier_off_binds(sweep: BacktestSweep | None, bands: list) -> list[bool] | None:
    """
    Say, per band, whether its tier-floors-off view is a simulation of its own.

    The band sweep's tier-off family (BacktestSweep.tier_off_scenarios)
    simulates again exactly the bands where a deadline-gap tier floor binds,
    and its calibrations' keys (tier_off_calibrations_by_band) are exactly
    those bands. A band outside them whose floor sits at or above both tiers
    (backtester._tier_floors_bind False) enters the same pairs on the same
    Mondays either way, so its tier-on run IS its tier-off run. Anything else
    fails CLOSED — the whole off view is withheld rather than one band's
    guessed: a view the run did not simulate is never shown as if it had
    been.

    The page's grid reads it over its bands (_with_tier_off), so the filter
    bar and everything the walk builds classify every band alike: simulated
    again, its tier-on run standing in, or cause to withhold the whole off
    view. A binding band whose family lacks a point at some k (never from
    run_backtest_sweep, whose family names every binding band at every k)
    is not cause to withhold it: that one scenario is shown as never
    simulated ("missing"), like any cell a ragged sweep left out.

    Args:
        sweep (BacktestSweep | None): The run's sweep, or None.
        bands (list): Each offered band's resolved (floor, ceiling), in the
            caller's order (the grid's bands) — None for an unrecorded band.

    Returns:
        list[bool] | None: Per band, True when the run simulated it again with
            the tier floors off, False when the tiers never bind there.
            Returns None — no off view anywhere — when there is no sweep, it
            carries no tier-off family, a band is unrecorded, or a band the
            tiers bind at is missing from the family.
    """
    if sweep is None or not sweep.tier_off_scenarios:
        return None
    binds = []
    for band in bands:
        if band is None:
            return None
        if band in sweep.tier_off_calibrations_by_band:
            binds.append(True)
        # The one test of "a tier sits above this floor", shared with the
        # backtester that decided which bands to simulate again
        elif _tier_floors_bind(band):
            return None
        else:
            binds.append(False)
    return binds


def _with_tier_off(source: "_GridSource", sweep: BacktestSweep | None) -> "_GridSource":
    """
    Attach a sweep's tier-floors-off family to a grid, when it can be shown.

    Every point of BacktestSweep.tier_off_scenarios stamped tier_floors False
    (never a tier-on one) at a band the tiers bind at is filed by (band, k,
    population) under the grid's primary size cap — the run's own, the cap
    the family's eager points were simulated at — the first point wins, as
    _eager_source files the tier-on ones. A band the tiers never bind at has
    no off cell: its tier-on scenarios stand in (the walk reuses their
    chunks), which is #68's rule that such a band's off view IS its run.

    When the grid is a size-cap grid (source.cap_sweep set) and the sweep
    carries a tier-floors-off size-cap sweep (BacktestSweep.
    tier_off_cap_sweep) on the same caps and ks, holding every binding band
    and the grid's primary cap, the off cells come from IT instead — every
    cap of every binding band, simulated on demand as the walk reads them,
    the primary cap's points being those same eager objects — and the eager
    lookup becomes the grid's off_fallback, what the walk reads should an
    off cell fail to simulate (the tier-on cap axis is kept). A tier-off
    size-cap sweep that does not match the grid, or whose entry events
    cannot be read, costs the off view's other caps only: one WARNING and
    the eager lookup, and the header says it could not be used
    (generate_dashboard, off_cap_sweep None).

    Args:
        source (_GridSource): The tier-on grid.
        sweep (BacktestSweep | None): The run's sweep, or None.

    Returns:
        _GridSource: The source itself when _tier_off_binds says the page
            has no off view (no sweep, no or an incomplete family, an
            unrecorded band); else a copy carrying tier_binds, off_cell,
            off_calibrations and off_events — and, with a usable tier-off
            size-cap sweep, off_cap_sweep and off_fallback.
    """
    binds = _tier_off_binds(sweep, list(source.bands))
    if binds is None:
        return source
    binding = {band for band, own in zip(source.bands, binds, strict=True) if own}
    cap = source.caps[source.primary[2]]
    by_cell: dict = {}
    for point in sweep.tier_off_scenarios:
        if point.tier_floors is False and point.spread_band in binding:
            by_cell.setdefault((point.spread_band, point.k), {}).setdefault(
                point.population, point)

    def eager_off_cell(band, k) -> dict:
        """
        One binding (band, k)'s tier-floors-off points, at the run's own cap.

        Args:
            band: The cell's band.
            k: The cell's k.

        Returns:
            dict: {cap: {population: point}}, or {} for a cell the family
                never simulated.
        """
        pops = by_cell.get((band, k))
        return {cap: dict(pops)} if pops else {}

    eager_events = _trade_events(point for pops in by_cell.values()
                                 for point in pops.values())
    eager = dataclasses.replace(
        source, tier_binds=tuple(binds), off_cell=eager_off_cell,
        off_calibrations={band: sweep.tier_off_calibrations_by_band.get(band)
                          for band in binding},
        off_events=eager_events)
    off_capped = getattr(sweep, "tier_off_cap_sweep", None)
    if source.cap_sweep is None or off_capped is None:
        return eager
    try:
        usable = (tuple(off_capped.caps) == tuple(source.caps)
                  and tuple(off_capped.ks) == tuple(source.ks)
                  and binding <= set(off_capped.bands)
                  and off_capped.primary_cap == cap)
        # Every entry's event, as its simulations file their trades — so the
        # bar lists a category only a tier-off cap point could trade
        events = (frozenset(off_capped.entry_events()) | eager_events) if usable else None
    except Exception:
        logging.warning("The tier-floors-off size-cap sweep could not be read; with the "
                        "tier floors off the page offers the run's own cap only",
                        exc_info=True)
        return eager
    if not usable:
        logging.warning("The tier-floors-off size-cap sweep does not match the page's grid "
                        "(its caps, ks, binding bands or primary cap); with the tier floors "
                        "off the page offers the run's own cap only")
        return eager

    def capped_off_cell(band, k) -> dict:
        """
        One binding (band, k)'s tier-floors-off points, at every cap.

        Args:
            band: The cell's band.
            k: The cell's k.

        Returns:
            dict: {cap: {population: point}} (backtester.CapSweep.cell,
                simulated as it is read — it may raise), or {} for a band the
                tiers never bind at.
        """
        if band not in binding:
            return {}
        # Simulates the cell's caps with the tier floors off (backtester's
        # lazy tier-off CapSweep): a cap grid is never held in memory whole
        return off_capped.cell(band, k)

    capped = dataclasses.replace(eager, off_cell=capped_off_cell, off_events=events,
                                 off_cap_sweep=off_capped)
    # The eager lookup, keeping the capped grid's off_events so the bar's
    # category and tag lists (built before the walk) never move
    return dataclasses.replace(
        capped, off_fallback=lambda: dataclasses.replace(
            capped, off_cell=eager_off_cell, off_cap_sweep=None, off_fallback=None))


def _warn_rebalance_lost_with_the_cap_sweep() -> None:
    """
    Log why the Rebalance select stays disabled when the size-cap sweep is set aside.

    The rebalancing simulations are read on the size-cap sweep's own grid, so a
    page that falls back to the eager points (the cap sweep could not be read,
    does not hold the run's primary scenario, or failed to simulate a cell)
    has no Rebalance view either. The size-cap sweep's own WARNING names its
    failure; this one says what that costs the select, so the note beside the
    select ("see the log") is true.
    """
    logging.warning("The Rebalance simulations are not shown, because the size-cap sweep "
                    "they are read with could not be used; the filter bar's Rebalance select "
                    "stays disabled")


def _with_rebalance(source: "_GridSource", sweep: BacktestSweep | None) -> "_GridSource":
    """
    Attach a sweep's Rebalance family to a grid, when it fits.

    The family (BacktestSweep.rebalance_sweep) is lazy only: every cell is
    simulated as the walk reads it, with no eager point to stand in for one,
    and every one of its runs both tops held pairs up and sells them down.
    It therefore fits a grid only on the very same bands, ks and caps: the
    size-cap grid, or the eager grid of a run without a size-cap sweep. It
    gives the grid two lazy size-cap sweeps (RebalanceSweep.sweep): one with
    the tier floors on, and one with them off when the grid carries the
    tier-off view and the family holds every band the tiers bind at.
    Anything else (a mismatched or unreadable family) gets no view, with one
    WARNING, and the page offers Rebalance "no" only; a tier-floors-off half
    that does not fit, or cannot be read, costs that half alone.

    A family that carries minimum price movements (its min_moves) also gives
    the grid moves and move_cell, the reader of one cell at every minimum
    (the family's move_grid over the grid's caps), whose counts add up in
    move_stats for the walk's log. A family without them, or a stand-in
    with no such attribute, gets no reader: moves stays empty and move_cell
    None. A family that carries "Rebalance until" choices (its
    maturity_days) gives the grid those and maturity_cell, the reader of one
    cell at every choice and minimum (the family's maturity_grid), whose
    counts add up in maturity_stats; one without them, or a stand-in with no
    such attribute, gets no such reader either.

    The grid's off_fallback (the eager tier-off lookup the walk swaps in when
    a tier-floors-off cell fails) is re-wrapped to keep the family, so the
    rebalancing phase still runs on the grid it returns.

    Args:
        source (_GridSource): The grid, its tier-floors-off family already
            attached (_with_tier_off).
        sweep (BacktestSweep | None): The run's sweep, or None.

    Returns:
        _GridSource: The source itself when there is no family, no band or
            no fit; else a copy carrying rebalance_cell (and
            rebalance_off_cell), their sweeps, the events the family's trades
            can carry and, when the family covers minimum price movements
            or "Rebalance until" choices, those and their readers.
    """
    family = getattr(sweep, "rebalance_sweep", None) if sweep is not None else None
    if family is None or source.bands == (None,):
        return source
    sweeps: dict = {}
    try:
        usable = (tuple(family.bands) == tuple(source.bands)
                  and tuple(family.ks) == tuple(source.ks)
                  and tuple(family.caps) == tuple(source.caps))
        if usable:
            # Every entry's event, both Tier floors settings: a run whose cash
            # differs can trade a pair no other scenario traded. The bar's
            # labels read events and off_events together, so one set holds them
            found = frozenset(family.entry_events())
            sweeps[False] = family.sweep(tier_floors=True)
            # The minimum price movements the family covers: none on a family
            # built without them, or on a stand-in with no such attribute
            moves = tuple(getattr(family, "min_moves", ()) or ())
            # ... and its "Rebalance until" choices, read the same way
            days = tuple(getattr(family, "maturity_days", ()) or ())
    except Exception:
        logging.warning("The Rebalance simulations could not be read; the filter bar's "
                        "Rebalance select stays disabled", exc_info=True)
        return source
    if not usable:
        logging.warning("The Rebalance simulations do not match the page's grid (its bands, "
                        "ks or caps); the filter bar's Rebalance select stays disabled")
        return source
    rebalance_off_cell = None
    if source.tier_binds is not None:
        binding = {band for band, own in zip(source.bands, source.tier_binds, strict=True)
                   if own}
        unread = False
        try:
            fits = binding <= set(family.off_bands)
            if fits:
                sweeps[True] = family.sweep(tier_floors=False)
        except Exception:
            fits, unread = False, True
            logging.warning("The Rebalance simulations with the tier floors off could not be "
                            "read; with the tier floors off, rebalancing is not shown",
                            exc_info=True)
        if fits:
            def rebalance_off_cell(band, k) -> dict:
                """
                One binding (band, k)'s rebalancing points with the tier floors off, at every cap.

                Args:
                    band: The cell's band.
                    k: The cell's k.

                Returns:
                    dict: {cap: {population: point}} (backtester.CapSweep.cell,
                        simulated as it is read — it may raise), or {} for a
                        band the tiers never bind at.
                """
                return sweeps[True].cell(band, k) if band in binding else {}
        else:
            sweeps.pop(True, None)
            if not unread:
                logging.warning("The Rebalance simulations with the tier floors off do not "
                                "match the page's grid; with the tier floors off, rebalancing "
                                "is not shown")

    def rebalance_cell(band, k) -> dict:
        """
        One (band, k)'s rebalancing points with the tier floors on, at every cap.

        Args:
            band: The cell's band.
            k: The cell's k.

        Returns:
            dict: {cap: {population: point}} (backtester.CapSweep.cell,
                simulated as it is read — it may raise).
        """
        return sweeps[False].cell(band, k)

    # Per Tier floors setting (off or not): what reading that setting's minimum
    # price movements has cost so far, for the walk's progress line
    move_stats: dict = {}

    def move_cell(band, k, off, start):
        """
        One (band, k)'s rebalancing runs at every minimum price movement, at every cap.

        Args:
            band: The cell's band.
            k: The cell's k.
            off: Whether the tier floors are off (a band the tiers bind at).
            start: {cap: the moves of the cell's rebalancing point}, which
                the walk has already read.

        Returns:
            Iterator: (minimum, {cap: SweepPoint | SameMove}) per minimum,
                ascending (backtester.RebalanceSweep.move_grid). A run is
                simulated when its step is read, so reading it may raise.
        """
        return family.move_grid(band, k, tier_floors=not off, caps=source.caps,
                                start=start, stats=move_stats.setdefault(off, {}))

    # The same for its "Rebalance until" choices
    maturity_stats: dict = {}

    def maturity_cell(band, k, off, starts):
        """
        One (band, k)'s rebalancing runs at every "Rebalance until" choice and minimum, at the caps it has records for.

        Args:
            band: The cell's band.
            k: The cell's k.
            off: Whether the tier floors are off (a band the tiers bind at).
            starts: {cap: {minimum or None: (moves, days left)}}, the records
                of the cell's runs at "maturity", which the walk has already
                read. A cap left out (one with no rebalancing point) is not
                read.

        Returns:
            Iterator: (choice, minimum, {cap: SweepPoint | SameMaturity}) per
                choice and minimum, ascending
                (backtester.RebalanceSweep.maturity_grid). A run is simulated
                when its step is read, so reading it may raise.
        """
        return family.maturity_grid(band, k, tier_floors=not off,
                                    caps=[cap for cap in source.caps if cap in starts],
                                    starts=starts, stats=maturity_stats.setdefault(off, {}))

    fields = {"rebalance_cell": rebalance_cell, "rebalance_off_cell": rebalance_off_cell,
              "rebalance_sweeps": sweeps, "events": source.events | found, "moves": moves,
              "move_cell": move_cell if moves else None, "move_stats": move_stats,
              "maturity_days": days, "maturity_cell": maturity_cell if days else None,
              "maturity_stats": maturity_stats}
    attached = dataclasses.replace(source, **fields)
    if source.off_fallback is None:
        return attached
    # The walk swaps in off_fallback() when a tier-floors-off cell fails. That
    # grid was built before this family was attached, so it is re-wrapped to
    # keep it: without the family the rebalancing phase would be skipped on it
    return dataclasses.replace(attached, off_fallback=lambda: dataclasses.replace(
        source.off_fallback(), **fields))


def _with_sell(source: "_GridSource", sweep: BacktestSweep | None) -> "_GridSource":
    """
    Attach a sweep's Sell family to a grid, when it fits.

    The family (BacktestSweep.sell_sweep) is simulated after the walk, in
    worker processes (_build_sell_grid), never by the walk itself, and only at
    the cells the walked grid shows. It fits a grid on the very same bands and
    ks whose caps are among its own — the size-cap grid, or the eager grid at
    the run's own cap, so the Sell select survives the walk's cap-axis
    fallback. Every event a sell run could trade under joins the grid's
    events, so the bar lists its category and tag before anything is
    simulated (a sale frees cash, and the cash can buy a pair no other
    scenario traded). The grid's off_fallback is re-wrapped to keep it, as
    _with_rebalance keeps its family.

    Args:
        source (_GridSource): The grid, every other family already attached.
        sweep (BacktestSweep | None): The run's sweep, or None.

    Returns:
        _GridSource: The source itself when there is no family, no band or no
            fit (with one WARNING when a family existed); else a copy carrying
            sell and the family's events.
    """
    sell = getattr(sweep, "sell_sweep", None) if sweep is not None else None
    if sell is None or source.bands == (None,):
        return source
    try:
        usable = (tuple(sell.bands) == tuple(source.bands) and tuple(sell.ks) == tuple(source.ks)
                  and set(source.caps) <= set(sell.caps))
        # Every entry's event, both Tier floors settings (SellSweep.entry_events)
        events = source.events | frozenset(sell.entry_events()) if usable else None
    except Exception:
        logging.warning("The selling simulations could not be read; the filter bar's Sell "
                        "select stays disabled", exc_info=True)
        return source
    if not usable:
        logging.warning("The selling simulations do not match the page's grid (its bands, ks "
                        "or caps); the filter bar's Sell select stays disabled")
        return source
    fields = {"sell": sell, "events": events}
    attached = dataclasses.replace(source, **fields)
    if source.off_fallback is None:
        return attached
    # The walk swaps in off_fallback() when a tier-floors-off cell fails: it
    # keeps the family, so the Sell select is still built on that grid
    return dataclasses.replace(attached, off_fallback=lambda: dataclasses.replace(
        source.off_fallback(), **fields))


def _close_choice_text(days: int) -> str:
    """
    Name one "Skip if closing within" choice in a log line.

    Args:
        days (int): The choice in whole days, 0 for off.

    Returns:
        str: '"Skip if closing within" off', or e.g. '"Skip if closing
            within" 3 days' (backtester's wording of a choice).
    """
    return f'"Skip if closing within" {_close_choice_label(days)}'


def _with_close(source: "_GridSource", sweep: BacktestSweep | None, *,
                skip: frozenset = frozenset()) -> "_GridSource":
    """
    Attach the run's other "Skip if closing within" choices to a grid, when they fit.

    The family (BacktestSweep.close_sweep, a backtester.CloseSweep) holds the
    entries of every choice of the menu but the run's own (0 for off, 3, 7
    and 14 days: the backtest buys a pair only when both its contracts close
    at least that many days after the weekly checkpoint). It is lazy only:
    each choice's cells are simulated as the walk reads them, the "all"
    population alone, never adding to, trimming or selling a held pair. It
    fits a grid on the very same bands and ks whose caps are among its own —
    the size-cap grid, or the eager grid at the run's own cap, so the
    choices survive the walk's cap-axis fallback — and, when the grid has
    the tier-floors-off view, only if it also holds every band the tiers
    bind at, so every choice the page shows has both Tier floors settings
    whenever the page has both. A family that holds no choice, does not fit,
    or whose axes cannot be read gets no view at all: one WARNING from this
    call, and the source as it was. Each grid the page builds is offered the
    family afresh, so the grid the walk falls back to (at the run's own cap)
    warns a second time when the family does not suit it either.

    Each choice, ascending, gets its own lazy size-cap sweeps over exactly
    the grid's caps (CloseSweep.sweep): the tier-on one and, with the
    tier-floors-off view, the tier-off one. A choice whose sweeps cannot be
    built or whose entry events cannot be read (sweep() refuses a setting
    whose curves would have no end day) costs that choice alone: one WARNING
    naming it, and it is left out of close_attached, its events with it.
    Every other choice's entry events, both settings, join the grid's events
    (before the walk, so the bar's category and tag lists cover every trade
    a choice could make). Every choice stays in close_days, so the page can
    still name one that could not be read.

    The grid's off_fallback (the eager tier-off lookup the walk swaps in when
    a tier-floors-off cell fails) is re-wrapped to keep the choices, as
    _with_rebalance and _with_sell keep their families; the choices' own
    tier-off cells come from their own sweeps, so that fallback leaves them
    as they are.

    Args:
        source (_GridSource): The grid, its tier-floors-off family already
            attached (_with_tier_off).
        sweep (BacktestSweep | None): The run's sweep, or None.
        skip (frozenset): Keyword-only. Choices to leave out without trying
            them (or warning again): those the grid the walk falls back from
            could not attach (_grid_source). Empty (default) tries every one.

    Returns:
        _GridSource: The source itself when there is no family, no band or no
            fit (with one WARNING when a family existed but holds no choice,
            does not fit or cannot be read); else a copy carrying close_days,
            close_own, close_attached, close_sweeps and the attached choices'
            events.
    """
    family = getattr(sweep, "close_sweep", None) if sweep is not None else None
    if family is None or source.bands == (None,):
        return source
    # The bands the tiers bind at, where each choice's tier-off cells are read
    binding = (None if source.tier_binds is None else
               {band for band, own in zip(source.bands, source.tier_binds, strict=True)
                if own})
    try:
        days = tuple(sorted(family.days))
        own_days = family.own_days
        usable = (tuple(family.bands) == tuple(source.bands)
                  and tuple(family.ks) == tuple(source.ks)
                  and set(source.caps) <= set(family.caps)
                  and (binding is None or binding <= set(family.off_bands)))
    except Exception:
        logging.warning('The other "Skip if closing within" choices could not be read; the '
                        "page has no results for them", exc_info=True)
        return source
    if not days:
        # A family with no choice has nothing to show: the page lists no
        # choice and names no run's own choice
        logging.warning('The run worked out no "Skip if closing within" choice besides its '
                        "own; the page has no other choice to show")
        return source
    if not usable:
        logging.warning('The other "Skip if closing within" choices do not match the page\'s '
                        "grid of scenarios (its bands, ks or caps, or the bands the tier "
                        "floors bind at); that grid has no results for them")
        return source
    sweeps: dict = {}
    events = set(source.events)
    attached = []
    for choice in days:
        if choice in skip:
            continue
        try:
            # The choice's lazy sweeps at exactly the grid's caps: nothing is
            # simulated until the walk reads a cell
            on = family.sweep(choice, caps=source.caps)
            # Every entry's event, as the simulations file their trades, so
            # the bar lists a category only this choice could trade
            found = set(on.entry_events())
            off = None
            if binding is not None:
                off = family.sweep(choice, tier_floors=False, caps=source.caps)
                found |= set(off.entry_events())
        except Exception:
            logging.warning("The %s results could not be read; the page has none for that "
                            "choice", _close_choice_text(choice), exc_info=True)
            continue
        sweeps[(choice, False)] = on
        if off is not None:
            sweeps[(choice, True)] = off
        events |= found
        attached.append(choice)
    fields = {"close_days": days, "close_own": own_days, "close_attached": tuple(attached),
              "close_sweeps": sweeps, "events": frozenset(events)}
    attached_grid = dataclasses.replace(source, **fields)
    if source.off_fallback is None:
        return attached_grid
    # The walk swaps in off_fallback() when a tier-floors-off cell fails: it
    # keeps the choices (and the events, so the bar's lists never move)
    return dataclasses.replace(attached_grid, off_fallback=lambda: dataclasses.replace(
        source.off_fallback(), **fields))


def _trade_events(points) -> frozenset:
    """
    The (event ticker, fallback category) of every trade some points hold.

    Args:
        points: SweepPoints.

    Returns:
        frozenset: (BacktestTrade.event_ticker, BacktestTrade.category) pairs.
    """
    return frozenset((t.event_ticker, t.category) for point in points for t in point.trades)


def _unbanded_source(
    sweep: BacktestSweep | None,
    trades: list[BacktestTrade],
    equity_df: pd.DataFrame,
    k_used: float | None,
) -> _GridSource:
    """
    The grid of a run that recorded no spread band: one "not recorded" band.

    Without a sweep there is one scenario — the page's own trades, at k_used
    and an unrecorded cap. With a sweep whose primary has no band (a
    hand-built one), every k of sweep.points is a cell, so a multi-k sweep
    keeps its per-k scenarios; the cap is the primary's.

    Args:
        sweep (BacktestSweep | None): The run's sweep, or None.
        trades (list[BacktestTrade]): The page's trades.
        equity_df (pd.DataFrame): Their curve.
        k_used (float | None): The page's k (no sweep only).

    Returns:
        _GridSource: One band, its ks and one cap.
    """
    if sweep is None:
        by_k = {k_used: SweepPoint(k=k_used, trades=trades, equity_df=equity_df)}
        cap, primary_k, calibration, checks = None, k_used, None, False
    else:
        by_k = {}
        for point in (sweep.primary, *sweep.points):
            by_k.setdefault(point.k, point)
        cap, primary_k = sweep.primary.size_cap, sweep.primary.k
        calibration, checks = _primary_calibration(sweep), bool(sweep.scenarios)
    ks = tuple(sorted(by_k)) if len(by_k) > 1 else tuple(by_k)

    def cell(band, k) -> dict:
        """
        The one population ("all") of the point swept at k.

        Args:
            band: Ignored (the grid has one, unrecorded band).
            k: The cell's k.

        Returns:
            dict: {cap: {"all": point}}, or {} for a k not swept.
        """
        point = by_k.get(k)
        return {} if point is None else {cap: {_ALL_VIEW: point}}

    return _GridSource(bands=(None,), ks=ks, caps=(cap,), primary=(0, ks.index(primary_k), 0),
                       cell=cell, calibrations={None: calibration},
                       events=_trade_events(by_k.values()), checks=checks)


def _eager_source(sweep: BacktestSweep) -> _GridSource:
    """
    The grid of a sweep's eager points: every band x k it simulated, at its own cap.

    Every point with a band — the primary, sweep.points, then
    sweep.scenarios, the first wins — is filed by (band, k, population); the
    axes are the bands and ks of the "all" points, and a (band, k) the sweep
    never simulated is an empty cell. There is one cap: the primary's (the
    run's own, config.BUDGET_FRACTION in production, or None when a
    hand-built point records none). A point stamped tier_floors False (the
    tier-floors-off family's, which _with_tier_off files apart) is never
    filed here, wherever it sits: a tier-off run is never a tier-on cell.

    Args:
        sweep (BacktestSweep): A sweep whose primary records a band.

    Returns:
        _GridSource: Its bands, ks, one cap and the eager lookups.
    """
    eager: dict = {}
    for point in (sweep.primary, *sweep.points, *sweep.scenarios):
        if point.spread_band is not None and point.tier_floors is not False:
            eager.setdefault((point.spread_band, point.k, point.population), point)
    alls = [(band, k) for band, k, population in eager if population == _ALL_VIEW]
    bands = tuple(sorted({band for band, _ in alls}))
    ks = tuple(sorted({k for _, k in alls}))
    by_cell: dict = {}
    for (band, k, population), point in eager.items():
        by_cell.setdefault((band, k), {})[population] = point
    cap = sweep.primary.size_cap

    def cell(band, k) -> dict:
        """
        One (band, k)'s eager points.

        Args:
            band: The cell's band.
            k: The cell's k.

        Returns:
            dict: {cap: {population: point}}, or {} for a cell never simulated.
        """
        pops = by_cell.get((band, k))
        return {cap: dict(pops)} if pops else {}

    return _GridSource(
        bands=bands, ks=ks, caps=(cap,),
        primary=(bands.index(sweep.primary.spread_band), ks.index(sweep.primary.k), 0),
        cell=cell, calibrations=_band_calibrations(sweep, bands),
        events=_trade_events(eager.values()), checks=bool(sweep.scenarios))


def _grid_source(
    sweep: BacktestSweep | None,
    trades: list[BacktestTrade],
    equity_df: pd.DataFrame,
    k_used: float | None,
    *,
    use_cap_sweep: bool = True,
    with_close: bool = True,
    close_skip: frozenset = frozenset(),
) -> _GridSource:
    """
    Pick the grid of scenarios the page offers, from what the sweep carries.

    Three shapes, in order:
      * no sweep, or a sweep whose primary records no band — one "not
        recorded" band (_unbanded_source);
      * a size-cap sweep (sweep.cap_sweep), when use_cap_sweep — its bands,
        ks and caps, cells simulated on demand by CapSweep.cell as the walk
        reads them, every category and tag listed up front from
        CapSweep.entry_events, and the eager-only source as the walk's
        fallback should a cell fail to simulate;
      * otherwise the eager points alone, at the run's own cap
        (_eager_source).
    A size-cap sweep is not trusted when it does not hold the primary
    scenario on its axes (never in production), and costs only the cap axis
    when reading its axes or its entries' events raises (as a cell that
    cannot be simulated does in the walk): a WARNING, and the eager source.
    A size-cap sweep on a sweep whose primary records no band cannot be
    placed on the band axis at all, and is set aside with a WARNING too, so
    the header's "could not be used" clause always has its reason in the log.
    In every shape the primary scenario's chunk is built from the page's own
    trades and curve (the visitors substitute them), and the primary band's
    calibration falls back to sweep.calibration. A banded shape also carries
    the sweep's tier-floors-off family when the page can show it
    (_with_tier_off: its binding bands' off cells at the run's own cap), so
    the walk's fallback keeps the Tier floors choice too. It carries the
    Rebalance family (_with_rebalance) only when use_cap_sweep is True and
    the size-cap sweep (when the run has one) was usable, and only if the
    family's bands, ks and caps are the grid's: a grid that set the size-cap
    sweep aside, and the walk's cap-axis fallback, never have that view, and
    each logs a WARNING saying so (_warn_rebalance_lost_with_the_cap_sweep).
    Every banded
    shape, the walk's fallbacks included, carries the Sell family (_with_sell)
    when its bands and ks are the grid's and its caps include the grid's,
    and so, when with_close is True, the other "Skip if closing within"
    choices (_with_close, attached after the tier-floors-off family, whose
    binding bands it reads): the size-cap grid at every cap, the eager grid
    at the run's own. The size-cap grid's fallback (the eager grid the walk
    falls back to) is built with close_skip naming the choices the size-cap
    grid could not attach, so it neither tries them again nor warns about
    them a second time. The grid without a recorded band carries none of
    them, with a WARNING when the run carried them.

    The k axis is the sweep's own: its primary entry is sweep.primary.k,
    never k_used, which names the one k only without a sweep. An
    interval_discount override that differs from sweep.primary.k (never in
    production, where backtest.py passes the primary's k) still prices the
    primary scenario's chunk (the chunk visitor reads k_used) but is named
    by no axis entry; generate_dashboard warns about it.

    Args:
        sweep (BacktestSweep | None): The run's sweep, or None.
        trades (list[BacktestTrade]): The trades the page renders.
        equity_df (pd.DataFrame): Their equity curve.
        k_used (float | None): The k the page names (used without a sweep).
        use_cap_sweep (bool): Keyword-only. False ignores sweep.cap_sweep
            and the Rebalance family — the walk's fallback.
        with_close (bool): Keyword-only. False attaches no "Skip if closing
            within" choice: the scenario explorer's own rebuild
            (_explorer_from_sweep), whose visitor reads none of their cells.
            True (default).
        close_skip (frozenset): Keyword-only. "Skip if closing within"
            choices to leave out without trying them (_with_close's skip):
            the size-cap grid's fallback passes those that grid could not
            attach. Empty (default).

    Returns:
        _GridSource: The grid (with its tier-floors-off family, its
            Rebalance family, its other "Skip if closing within" choices and
            its Sell family, when the page can show them).
    """
    def close(source: _GridSource, skip: frozenset = close_skip) -> _GridSource:
        """
        Attach the other "Skip if closing within" choices, unless this grid takes none.

        Args:
            source (_GridSource): The grid, its tier-floors-off family attached.
            skip (frozenset): The choices to leave out untried.

        Returns:
            _GridSource: _with_close's grid, or the source when with_close is False.
        """
        return _with_close(source, sweep, skip=skip) if with_close else source

    if sweep is None or sweep.primary.spread_band is None:
        if use_cap_sweep and sweep is not None and sweep.cap_sweep is not None:
            logging.warning("The size-cap sweep cannot be placed on a run whose primary "
                            "records no spread band; the page offers the run's own cap only")
        if use_cap_sweep and getattr(sweep, "rebalance_sweep", None) is not None:
            logging.warning("The Rebalance simulations cannot be placed on a run whose "
                            "primary records no spread band; the filter bar's Rebalance "
                            "select stays disabled")
        if with_close and getattr(sweep, "close_sweep", None) is not None:
            logging.warning('The other "Skip if closing within" choices cannot be placed on a '
                            "run whose primary records no spread band; the page has no "
                            "results for them")
        return _unbanded_source(sweep, trades, equity_df, k_used)
    capped = sweep.cap_sweep
    if use_cap_sweep and capped is not None:
        primary = sweep.primary
        # The "Skip if closing within" choices the size-cap grid could not
        # attach, filled in once it is built: its fallback (called only after
        # this function has returned) leaves them out without trying them, or
        # warning about them, again
        refused: set = set()
        try:
            bands, ks, caps = tuple(capped.bands), tuple(capped.ks), tuple(capped.caps)
            if primary.spread_band in bands and primary.k in ks and capped.primary_cap in caps:
                # The tier-floors-off family rides along (_with_tier_off), and
                # so do the Rebalance family (_with_rebalance) and the other
                # "Skip if closing within" choices (_with_close)
                grid = close(_with_rebalance(_with_tier_off(_GridSource(
                    bands=bands, ks=ks, caps=caps,
                    primary=(bands.index(primary.spread_band), ks.index(primary.k),
                             caps.index(capped.primary_cap)),
                    # Simulates the cell's caps as they are read (backtester's
                    # lazy CapSweep): a cap grid is never held in memory whole
                    cell=capped.cell,
                    calibrations=_band_calibrations(sweep, bands),
                    # Every entry's event, as the simulation files its trades —
                    # the categories and tags exist before any cell is simulated
                    events=frozenset(capped.entry_events()),
                    checks=bool(capped.checks), cap_sweep=capped,
                    fallback=lambda: _grid_source(
                        sweep, trades, equity_df, k_used, use_cap_sweep=False,
                        with_close=with_close,
                        close_skip=close_skip | frozenset(refused))), sweep), sweep))
                refused.update(set(grid.close_days) - set(grid.close_attached))
                return _with_sell(grid, sweep)
        except Exception:
            # The cap axis alone is lost, as when a cell cannot be simulated
            # in the walk: the eager points still give the bar every band and k
            logging.warning("The size-cap sweep could not be simulated; the page offers "
                            "the run's own cap only", exc_info=True)
            if getattr(sweep, "rebalance_sweep", None) is not None:
                _warn_rebalance_lost_with_the_cap_sweep()
            return _with_sell(close(_with_tier_off(_eager_source(sweep), sweep),
                                    close_skip | frozenset(refused)), sweep)
        logging.warning(
            "The size-cap sweep does not hold this run's primary scenario (band %s, "
            "k %s, cap %s); the dashboard offers the run's own cap only",
            primary.spread_band, primary.k, capped.primary_cap)
        if getattr(sweep, "rebalance_sweep", None) is not None:
            _warn_rebalance_lost_with_the_cap_sweep()
        return _with_sell(close(_with_tier_off(_eager_source(sweep), sweep)), sweep)
    source = _with_tier_off(_eager_source(sweep), sweep)
    # The walk's cap-axis fallback (use_cap_sweep False) never carries the
    # Rebalance view: that family's caps are the size-cap grid's, and the walk
    # logs both the lost cap axis and the lost view. The other "Skip if closing
    # within" choices and the Sell family fit the eager grid's one cap, so
    # every shape keeps them
    return _with_sell(close(_with_rebalance(source, sweep) if use_cap_sweep else source),
                      sweep)


def _filter_labels(
    source: _GridSource,
    trades: list[BacktestTrade],
    series_categories: dict[str, tuple[str, tuple[str, ...]]] | None,
) -> tuple[list[str], list[tuple[str, str]]]:
    """
    Every Kalshi category and category · tag the filter bar offers.

    The union of every trade any cell can show (source.events, and a
    tier-floors-off cell's, source.off_events), the page's own trades, and
    every band's k-hat observations, tier-off ones included (the k-hat
    breakdown shows a category even where no trade was made), each filed by
    _series_labels — the rule the sections file trades by. One list serves
    both Tier floors settings, so the options keep their indices across a
    toggle — a category only a tier-off run traded is offered (at 0) with
    the tiers on too.

    Args:
        source (_GridSource): The grid.
        trades (list[BacktestTrade]): The page's trades.
        series_categories (dict | None): The series-category map.

    Returns:
        tuple[list[str], list[tuple[str, str]]]: The categories, sorted, and
            the (category, tag) pairs, sorted.
    """
    pairs = {_series_labels(ticker, category, series_categories)
             for ticker, category in source.events | source.off_events}
    pairs.update(_series_labels(t.event_ticker, t.category, series_categories)
                 for t in trades)
    pairs.update(_series_labels(o.event_ticker, o.category, series_categories)
                 for calibration in (*source.calibrations.values(),
                                     *source.off_calibrations.values())
                 if calibration is not None
                 for o in calibration.observations)
    return sorted({category for category, _ in pairs}), sorted(pairs)


def _band_option(band: tuple[float, float] | None) -> str:
    """
    Name a spread band as the filter bar's Spread band select does.

    Args:
        band (tuple[float, float] | None): A resolved band, or None.

    Returns:
        str: _row_label's label, or "not recorded".
    """
    return "not recorded" if band is None else _row_label(band)


def _k_option(k: float | None) -> str:
    """
    Name an interval discount as the filter bar's k select does.

    Args:
        k (float | None): A resolved k, or None.

    Returns:
        str: _k_label's "k = 0.75" (distinct for every distinct k), or "not
            recorded".
    """
    return "not recorded" if k is None else _k_label(k)


def _k_text(k: float | None) -> str:
    """
    Name an interval discount in the summary line's scenario phrase.

    Args:
        k (float | None): A resolved k, or None.

    Returns:
        str: "k = 0.75", or "k not recorded".
    """
    return "k not recorded" if k is None else _k_label(k)


def _cap_option(cap: float | None) -> str:
    """
    Name a per-trade size cap as the filter bar's Size cap select does.

    Through backtester._cap_percent, the injective formatter the cap
    completion lines use, so two different caps never share a label.

    Args:
        cap (float | None): A resolved cap in (0, 1], 1.0 meaning no cap; or
            None when not recorded.

    Returns:
        str: "20%", "off (full Kelly)" for 1.0 (Kelly's f* never exceeds 1,
            so a 100% cap is no per-trade cap), or "not recorded".
    """
    if cap is None:
        return "not recorded"
    if cap >= 1.0:
        return "off (full Kelly)"
    # backtester's exact decimal shift of the cap, never a float product
    return f"{_cap_percent(cap)}%"


def _cap_text(cap: float | None) -> str:
    """
    Name a per-trade size cap in the summary line's scenario phrase.

    Args:
        cap (float | None): A resolved cap, or None.

    Returns:
        str: "20% cap per trade", "no per-trade cap" (1.0), or "cap not
            recorded".
    """
    if cap is None:
        return "cap not recorded"
    if cap >= 1.0:
        return "no per-trade cap"
    return f"{_cap_percent(cap)}% cap per trade"


def _list_key(k: float | None, trades: list[BacktestTrade]) -> str:
    """
    Identify one trade list priced at one k, for sharing a chunk.

    Two scenarios that traded equal lists show the same views — except the
    Kelly scatter, whose x values are priced at the scenario's k — so the
    key holds k beside every compared field of every trade and the
    report-only fields its row shows (_TRADE_FIELDS, read without a deep
    copy) and, for a trade valued at market, its two
    markets' quote fingerprints (backtester.LegQuotes.fingerprint), since
    two lists equal but for their quotes draw different curves. A SHA-256 of
    their repr: repr is exact for every field type those fields carry (str,
    int, float, bool, date, None). A trade with no quotes (marks None) adds
    nothing, so a list with no quotes keys on its compared fields alone.

    Args:
        k (float | None): The k the list's Kelly scatter is priced at.
        trades (list[BacktestTrade]): The list.

    Returns:
        str: A hex digest; equal lists at an equal k share it.
    """
    rows = [tuple(getattr(t, name) for name in _TRADE_FIELDS)
            + (() if t.marks is None else (tuple(q.fingerprint for q in t.marks),))
            for t in trades]
    identity = repr((None if k is None else float(k), rows))
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def _cut_to_axis(by_cap: dict, axis_end: pd.Timestamp | None) -> dict:
    """
    End every point's equity curve on the page's last date, once per cell.

    A curve runs to today (UTC) as read when it was built, and the page's
    axis is its primary curve's dates: a point built on a later UTC day (an
    eager cell simulated after midnight, or a cell a hand-built source
    builds now) would run a day past it. Its figures are cut there anyway
    (_view_payload), but a visitor reading a point's own curve — a Sharpe,
    a return — must see the same span, so the cut is made here, before any
    visitor reads it. The points themselves are never modified: a point
    whose curve runs past the axis is replaced by a copy (dataclasses.replace)
    holding the cut curve, and copies that shared one curve share its cut.

    Args:
        by_cap (dict): One cell: {cap: {population: SweepPoint}}.
        axis_end (pd.Timestamp | None): The page's last date; None cuts
            nothing (an empty axis).

    Returns:
        dict: The cell, with every over-long curve cut to axis_end.
    """
    if axis_end is None:
        return by_cap
    curves: dict[int, pd.DataFrame] = {}
    points: dict[int, SweepPoint] = {}

    def cut(point: SweepPoint) -> SweepPoint:
        """
        One point, its curve ending on axis_end.

        Args:
            point (SweepPoint): A cell's point.

        Returns:
            SweepPoint: The point itself, or a copy with a cut curve.
        """
        if id(point) in points:
            return points[id(point)]
        eq = point.equity_df
        result = point
        if eq is not None and len(eq) and pd.Timestamp(eq["date"].iloc[-1]) > axis_end:
            if id(eq) not in curves:
                curves[id(eq)] = eq[pd.to_datetime(eq["date"]) <= axis_end] \
                    .reset_index(drop=True)
            result = dataclasses.replace(point, equity_df=curves[id(eq)])
        points[id(point)] = result
        return result

    return {cap: {population: cut(point) for population, point in pops.items()}
            for cap, pops in by_cap.items()}


def _walk_cells(source: _GridSource, visitors: list, axis_end: pd.Timestamp | None
                ) -> Exception | None:
    """
    Hand every tier-on scenario of a grid to each visitor, one (band, k) cell at a time.

    The primary cell comes first, and within every cell the primary cap
    first, so the primary scenario's chunk is always chunk 0. A cell is read
    (source.cell — a size-cap sweep simulates it here), its curves are cut to
    the page's axis (_cut_to_axis), every cap of it is visited, and it is
    dropped before the next is read: only one cell's points are ever alive.

    Args:
        source (_GridSource): The grid.
        visitors (list): Callables (band index, k index, cap index,
            {population: SweepPoint}).
        axis_end (pd.Timestamp | None): The page's last date.

    Returns:
        Exception | None: The exception source.cell raised, which stops the
            walk; None when every cell was visited.
    """
    pb, pk, pc = source.primary
    cells = [(pb, pk)] + [(bi, ki) for bi in range(len(source.bands))
                          for ki in range(len(source.ks)) if (bi, ki) != (pb, pk)]
    caps = [pc] + [ci for ci in range(len(source.caps)) if ci != pc]
    capped = source.cap_sweep
    every = max(1, math.ceil(len(cells) / _WALK_PROGRESS_LINES))
    for done, (bi, ki) in enumerate(cells, 1):
        try:
            by_cap = source.cell(source.bands[bi], source.ks[ki])
        except Exception as exc:
            return exc
        by_cap = _cut_to_axis(by_cap, axis_end)
        for ci in caps:
            pops = by_cap.get(source.caps[ci])
            if pops:
                for visit in visitors:
                    visit(bi, ki, ci, pops)
        del by_cap
        if capped is not None and (done % every == 0 or done == len(cells)):
            logging.info("Dashboard: %d/%d band x k cells read from the size-cap sweep "
                         "(%d cap points simulated, %d shared so far)", done, len(cells),
                         getattr(capped, "simulated", 0), getattr(capped, "reused", 0))
    return None


def _walk_off_cells(source: _GridSource, off_takers: list, axis_end: pd.Timestamp | None
                    ) -> Exception | None:
    """
    Hand every BINDING band's tier-floors-off scenarios to the visitors that take them.

    Read (source.off_cell — the tier-floors-off size-cap sweep simulates it
    here, when the grid has one), cut and handed to each visitor's `off`
    method the same way as a tier-on cell, one (band, k) at a time, in band
    and k order, the primary cap first. A band the tiers never bind at is
    not walked: its tier-on scenarios stand in for its off view (each
    visitor reuses what it built for them), so nothing is simulated twice.

    Args:
        source (_GridSource): The grid (its tier_binds is not None).
        off_takers (list): The visitors with an `off` method.
        axis_end (pd.Timestamp | None): The page's last date.

    Returns:
        Exception | None: The exception source.off_cell raised, which stops
            this phase; None when every binding cell was visited.
    """
    pc = source.primary[2]
    caps = [pc] + [ci for ci in range(len(source.caps)) if ci != pc]
    cells = [(bi, ki) for bi, binds in enumerate(source.tier_binds) if binds
             for ki in range(len(source.ks))]
    capped = source.off_cap_sweep
    every = max(1, math.ceil(len(cells) / _WALK_PROGRESS_LINES))
    for done, (bi, ki) in enumerate(cells, 1):
        try:
            by_cap = source.off_cell(source.bands[bi], source.ks[ki])
        except Exception as exc:
            return exc
        by_cap = _cut_to_axis(by_cap, axis_end)
        for ci in caps:
            pops = by_cap.get(source.caps[ci])
            if pops:
                for visit in off_takers:
                    visit.off(bi, ki, ci, pops)
        del by_cap
        if capped is not None and (done % every == 0 or done == len(cells)):
            logging.info("Dashboard: %d/%d binding band x k cells read from the "
                         "tier-floors-off size-cap sweep (%d cap points simulated, %d shared "
                         "so far)", done, len(cells), getattr(capped, "simulated", 0),
                         getattr(capped, "reused", 0))
    return None


def _walk_rebalance_cells(source: _GridSource, takers: list,
                          axis_end: pd.Timestamp | None,
                          records: dict | None = None) -> Exception | None:
    """
    Hand every Rebalance scenario of a grid to the visitors that take it.

    Two passes: every (band, k) with the tier floors on
    (source.rebalance_cell); then, when the grid has a tier-floors-off view
    and a family over it, every binding band's cell with them off
    (source.rebalance_off_cell). Each cell is read (the family's CapSweep
    simulates it here), cut to the page's axis (_cut_to_axis) and handed to
    each visitor's rebalance(band index, k index, cap index, {population:
    point}, off=...), one cell alive at a time, the primary cap first. The
    page's own trades are never substituted: a rebalancing run is always
    its own simulation.

    With `records`, each cell also leaves behind what its minimum price
    movements and "Rebalance until" choices start from: per cap, how far the
    pair's price had moved before each add-on and each trim that cap's run
    made (SweepPoint.moves) and how many days its position's later market
    had left (SweepPoint.rebalance_days_left). _walk_move_cells and
    _walk_maturity_cells read the cells back in this order, and hand them to
    the family so the run with no minimum is not simulated twice. They are
    tuples the points held, never the points: only one cell's points are
    alive at a time.

    Args:
        source (_GridSource): The grid (its rebalance_cell is not None).
        takers (list): The visitors with a `rebalance` method.
        axis_end (pd.Timestamp | None): The page's last date.
        records (dict | None): Filled, when given, with (tier floors off,
            band index, k index) -> {cap: {None: (moves, days left) of that
            cap's "all" point}} for every cell read, in the order read (a cap
            without an "all" point is left out). None (default) records
            nothing.

    Returns:
        Exception | None: The exception a cell raised, which stops this
            phase; None when every cell was visited.
    """
    pc = source.primary[2]
    caps = [pc] + [ci for ci in range(len(source.caps)) if ci != pc]
    phases = [(False, source.rebalance_cell,
               [(bi, ki) for bi in range(len(source.bands)) for ki in range(len(source.ks))])]
    if source.tier_binds is not None and source.rebalance_off_cell is not None:
        phases.append((True, source.rebalance_off_cell,
                       [(bi, ki) for bi, binds in enumerate(source.tier_binds) if binds
                        for ki in range(len(source.ks))]))
    for off, read, cells in phases:
        capped = source.rebalance_sweeps.get(off)
        step = max(1, math.ceil(len(cells) / _WALK_PROGRESS_LINES))
        for done, (bi, ki) in enumerate(cells, 1):
            try:
                by_cap = read(source.bands[bi], source.ks[ki])
            except Exception as exc:
                return exc
            by_cap = _cut_to_axis(by_cap, axis_end)
            if records is not None:
                # The moves and days left behind each cap's add-ons and trims:
                # where its minimums and "Rebalance until" choices start
                records[(off, bi, ki)] = {
                    cap: {None: (pops[_ALL_VIEW].moves, pops[_ALL_VIEW].rebalance_days_left)}
                    for cap, pops in by_cap.items() if pops.get(_ALL_VIEW) is not None}
            for ci in caps:
                pops = by_cap.get(source.caps[ci])
                if pops:
                    for visit in takers:
                        visit.rebalance(bi, ki, ci, pops, off=off)
            del by_cap
            if done % step == 0 or done == len(cells):
                logging.info("Dashboard: %d/%d %s read from the Rebalance size-cap sweep%s "
                             "(%d cap points simulated, %d shared so far)",
                             done, len(cells),
                             "binding band x k cells" if off else "band x k cells",
                             " with the tier floors off" if off else "",
                             getattr(capped, "simulated", 0), getattr(capped, "reused", 0))
    return None


def _walk_move_cells(source: _GridSource, takers: list,
                     axis_end: pd.Timestamp | None, records: dict) -> Exception | None:
    """
    Hand every minimum price movement of every Rebalance scenario to the visitors that take it.

    The cells are the ones the Rebalance walk read (the keys of `records`),
    in the same order: each Tier floors setting in turn, one (band, k) at a
    time. A cell is read one minimum at a time (source.move_cell, started
    from the moves the Rebalance walk recorded — the family simulates the
    runs that differ as each step is read), ascending. At each minimum every
    simulated point's curve is cut to the page's axis (_cut_to_axis) and
    every cap's entry — the cut point, or the SameMove naming the run that
    cap repeats — is handed to each visitor's move(band index, k index, cap
    index, minimum index, entry, off=...), the primary cap first. Only one
    minimum's points are alive at a time. A cell in which the Rebalance walk
    found no point has no minimum to read and is passed over.

    On a grid with "Rebalance until" choices (source.maturity_cell), each
    minimum's records join the cell's in `records`, for _walk_maturity_cells
    to start from: a simulated point's own (moves, days left), and for a
    SameMove the records of the run it names (the Rebalance run's for
    SameMove(None), else the records already kept for the minimum it
    names). They are the tuples the points held, never the points.

    Args:
        source (_GridSource): The grid (its move_cell is not None).
        takers (list): The visitors with a `move` method.
        axis_end (pd.Timestamp | None): The page's last date.
        records (dict): (tier floors off, band index, k index) -> {cap:
            {None: (moves, days left) of that cell's rebalancing point}}, as
            _walk_rebalance_cells recorded it; with maturity_cell, filled
            here with each minimum's records under that minimum.

    Returns:
        Exception | None: The exception reading a cell raised, which stops
            this phase — a run that could not be simulated, a start the
            family refuses (a cap with no point, or a point that records no
            moves), or a minimum the grid does not name; None when every
            cell was visited, or when every visitor had failed and the rest
            were left unread.
    """
    pc = source.primary[2]
    caps = [pc] + [ci for ci in range(len(source.caps)) if ci != pc]
    places = {move: mi for mi, move in enumerate(source.moves)}
    # Each minimum's records are kept only for a grid whose choices read them
    keep = source.maturity_cell is not None
    # Each setting's cells, in the order the Rebalance walk read them
    settings: dict[bool, list] = {}
    for (off, bi, ki), by_cap in records.items():
        settings.setdefault(off, []).append((bi, ki, by_cap))
    for off, cells in settings.items():
        step = max(1, math.ceil(len(cells) / _WALK_PROGRESS_LINES))
        for done, (bi, ki, kept) in enumerate(cells, 1):
            if all(getattr(visit, "failed", False) for visit in takers):
                # A visitor that has failed keeps nothing it is handed, so
                # no further run is simulated for it
                return None
            # The Rebalance run's moves, per cap: where the minimums start
            start = {cap: by_min[None][0] for cap, by_min in kept.items()}
            try:
                steps = (source.move_cell(source.bands[bi], source.ks[ki], off, start)
                         if start else ())
                for move, by_cap in steps:
                    mi = places[move]
                    if keep:
                        # A repeat's records are those of the run it names. Read
                        # in one comprehension, so no name here still holds the
                        # last cap's point while the next minimum is simulated
                        found = {cap: (kept[cap][entry.min_move] if isinstance(entry, SameMove)
                                       else (entry.moves, entry.rebalance_days_left))
                                 for cap, entry in by_cap.items()}
                        for cap, record in found.items():
                            kept[cap][move] = record
                    # A SameMove holds no curve: only the simulated points are cut
                    cut = _cut_to_axis({cap: {_ALL_VIEW: entry} for cap, entry in by_cap.items()
                                        if not isinstance(entry, SameMove)}, axis_end)
                    entries = {cap: cut[cap][_ALL_VIEW] if cap in cut else entry
                               for cap, entry in by_cap.items()}
                    del by_cap, cut
                    for ci in caps:
                        if source.caps[ci] in entries:
                            for visit in takers:
                                visit.move(bi, ki, ci, mi, entries[source.caps[ci]], off=off)
                    # One minimum's points at a time: gone before the next is simulated
                    del entries
            except Exception as exc:
                return exc
            if done % step == 0 or done == len(cells):
                counts = source.move_stats.get(off, {})
                logging.info("Dashboard: %d/%d %s read from the Rebalance minimum price "
                             "movements%s (%d cap points simulated, %d shared across caps, "
                             "%d the same run as a lower minimum or none so far)",
                             done, len(cells),
                             "binding band x k cells" if off else "band x k cells",
                             " with the tier floors off" if off else "",
                             counts.get("simulated", 0), counts.get("reused", 0),
                             counts.get("same", 0))
    return None


def _walk_maturity_cells(source: _GridSource, takers: list,
                         axis_end: pd.Timestamp | None, records: dict) -> Exception | None:
    """
    Hand every "Rebalance until" choice of every Rebalance scenario, at every minimum price movement, to the visitors that take it.

    The cells are the ones the Rebalance walk read (the keys of `records`),
    in the same order: each Tier floors setting in turn, one (band, k) at a
    time. A cell is read one (choice, minimum) at a time (source.maturity_cell,
    handed the records of the cell's runs at "maturity", so none of them is
    simulated again — the family simulates the runs that differ as each step
    is read): each choice ascending, and in each no minimum, then every
    minimum ascending. At each step every simulated point's curve is cut to
    the page's axis (_cut_to_axis) and every cap's entry — the cut point, or
    the SameMaturity naming the run that cap repeats — is handed to each
    visitor's maturity(band index, k index, cap index, choice index, minimum
    place, entry, off=...), the primary cap first; the minimum's place is 0
    for no minimum and i + 1 for source.moves[i]. Only one step's points are
    alive at a time. A cell in which the Rebalance walk found no point has
    nothing to read and is passed over.

    Args:
        source (_GridSource): The grid (its maturity_cell is not None).
        takers (list): The visitors with a `maturity` method.
        axis_end (pd.Timestamp | None): The page's last date.
        records (dict): (tier floors off, band index, k index) -> {cap:
            {minimum or None: (moves, days left)}}, as _walk_rebalance_cells
            and _walk_move_cells recorded them: every minimum of
            source.moves, for every cap the cell has a point at.

    Returns:
        Exception | None: The exception reading a cell raised, which stops
            this phase — a run that could not be simulated, records the
            family refuses (a minimum missing, or a point that records no
            days left), or a choice or minimum the grid does not name; None
            when every cell was visited, or when every visitor had failed
            and the rest were left unread.
    """
    pc = source.primary[2]
    caps = [pc] + [ci for ci in range(len(source.caps)) if ci != pc]
    choices = {days: di for di, days in enumerate(source.maturity_days)}
    places = {None: 0, **{move: mi + 1 for mi, move in enumerate(source.moves)}}
    # Each setting's cells, in the order the Rebalance walk read them
    settings: dict[bool, list] = {}
    for (off, bi, ki), by_cap in records.items():
        settings.setdefault(off, []).append((bi, ki, by_cap))
    for off, cells in settings.items():
        step = max(1, math.ceil(len(cells) / _WALK_PROGRESS_LINES))
        for done, (bi, ki, starts) in enumerate(cells, 1):
            if all(getattr(visit, "failed", False) for visit in takers):
                # A visitor that has failed keeps nothing it is handed, so
                # no further run is simulated for it
                return None
            try:
                steps = (source.maturity_cell(source.bands[bi], source.ks[ki], off, starts)
                         if starts else ())
                for days, move, by_cap in steps:
                    di, mi = choices[days], places[move]
                    # A SameMaturity holds no curve: only the simulated points are cut
                    cut = _cut_to_axis({cap: {_ALL_VIEW: entry} for cap, entry in by_cap.items()
                                        if not isinstance(entry, SameMaturity)}, axis_end)
                    entries = {cap: cut[cap][_ALL_VIEW] if cap in cut else entry
                               for cap, entry in by_cap.items()}
                    del by_cap, cut
                    for ci in caps:
                        if source.caps[ci] in entries:
                            for visit in takers:
                                visit.maturity(bi, ki, ci, di, mi, entries[source.caps[ci]],
                                               off=off)
                    # One step's points at a time: gone before the next is simulated
                    del entries
            except Exception as exc:
                return exc
            if done % step == 0 or done == len(cells):
                counts = source.maturity_stats.get(off, {})
                logging.info("Dashboard: %d/%d %s read from the \"Rebalance until\" "
                             "choices%s (%d cap points simulated, %d shared across caps, %d "
                             "the same run as fewer days or a lower minimum so far)",
                             done, len(cells),
                             "binding band x k cells" if off else "band x k cells",
                             " with the tier floors off" if off else "",
                             counts.get("simulated", 0), counts.get("reused", 0),
                             counts.get("same", 0))
    return None


def _walk_close_cells(source: _GridSource, takers: list, axis_end: pd.Timestamp | None,
                      days: int) -> Exception | None:
    """
    Hand every scenario of one other "Skip if closing within" choice to the visitors that take it.

    Two passes over that choice's lazy size-cap sweeps
    (source.close_sweeps): every (band, k) with the tier floors on, then,
    when the grid has the tier-floors-off view, every binding band's cell
    with them off. Each cell is read (the sweep simulates it here), cut to
    the page's axis (_cut_to_axis) and handed to each visitor's close(choice,
    band index, k index, cap index, {population: point}, off=...), one cell
    alive at a time, the primary cap first. The page's own trades are never
    substituted: each of these cells is a simulation of its own, over the
    entries that choice lets in.

    Args:
        source (_GridSource): The grid (days is one of its close_attached).
        takers (list): The visitors with a `close` method.
        axis_end (pd.Timestamp | None): The page's last date.
        days (int): The choice, in whole days (0 for off).

    Returns:
        Exception | None: The exception a cell raised, which stops this
            choice; None when every cell was visited, or when every visitor
            had failed and the rest were left unread.
    """
    pc = source.primary[2]
    caps = [pc] + [ci for ci in range(len(source.caps)) if ci != pc]
    phases = [(False, [(bi, ki) for bi in range(len(source.bands))
                       for ki in range(len(source.ks))])]
    if source.tier_binds is not None and (days, True) in source.close_sweeps:
        phases.append((True, [(bi, ki) for bi, binds in enumerate(source.tier_binds) if binds
                              for ki in range(len(source.ks))]))
    for off, cells in phases:
        capped = source.close_sweeps[(days, off)]
        step = max(1, math.ceil(len(cells) / _WALK_PROGRESS_LINES))
        for done, (bi, ki) in enumerate(cells, 1):
            if all(getattr(visit, "failed", False) for visit in takers):
                # A visitor that has failed keeps nothing it is handed, so
                # no further cell is simulated for it
                return None
            try:
                by_cap = capped.cell(source.bands[bi], source.ks[ki])
            except Exception as exc:
                return exc
            by_cap = _cut_to_axis(by_cap, axis_end)
            for ci in caps:
                pops = by_cap.get(source.caps[ci])
                if pops:
                    for visit in takers:
                        visit.close(days, bi, ki, ci, pops, off=off)
            del by_cap
            if done % step == 0 or done == len(cells):
                logging.info("Dashboard: %d/%d %s read for %s%s (%d cap points simulated, %d "
                             "shared so far)", done, len(cells),
                             "binding band x k cells" if off else "band x k cells",
                             _close_choice_text(days),
                             " with the tier floors off" if off else "",
                             getattr(capped, "simulated", 0), getattr(capped, "reused", 0))
    return None


def _walk_once(source: _GridSource, visitors: list, axis_end: pd.Timestamp | None
               ) -> tuple[Exception | None, _GridSource]:
    """
    Hand every scenario of a grid to each visitor: tier-on, tier-off, rebalancing, price movements, "Rebalance until", other "Skip if closing within" choices.

    First the tier-on cells (_walk_cells: the primary cell and cap first, so
    the primary scenario's chunk is always chunk 0, one cell alive at a
    time). Then, when the grid carries a tier-floors-off family
    (source.tier_binds) and some visitor takes it (one with an `off`
    method), every BINDING band's off cells (_walk_off_cells). The primary
    scenario's own trades are never substituted there — a tier-off run is
    its own simulation — and a visitor without an `off` method (the
    interval-discount section's) stays tier-on. An off cell that raises
    while the grid has an off_fallback (a tier-floors-off size-cap sweep it
    could not simulate) costs the off view's other caps only: ONE WARNING
    (with the traceback), every off-taker's tier-off state dropped
    (`reset_off(grid)`, on the visitors that define it — each keeps its
    tier-on state, so the tier-on cap axis survives), and the off cells
    walked again from the family's eager points at the run's own cap; the
    grid returned is that fallback, whose off_cap_sweep is None, which is
    how generate_dashboard's header learns it. An off cell that raises
    WITHOUT an off_fallback — or whose fallback raises too — stops the walk
    like a tier-on cell (the caller falls back to the eager grid, as
    before). Then, when the grid carries the Rebalance family
    (source.rebalance_cell) and some visitor takes it (one with a
    `rebalance` method that has not failed), every rebalancing cell is
    walked (_walk_rebalance_cells). One that raises costs that choice alone:
    ONE WARNING (with the traceback), the grid returned without the family
    (its minimum price movements and "Rebalance until" choices with it),
    and every taker's rebalancing state dropped (`reset_rebalance(grid)`, on
    the visitors that define it), so every other choice keeps the chunks
    and grids it built. Then, when the family carries minimum price
    movements (source.move_cell) and its cells were walked, every one of
    those cells is read again at each minimum for the visitors with a `move`
    method (_walk_move_cells). A cell that raises there costs the minimum
    price movements and the "Rebalance until" choices, which start from
    them — ONE WARNING (with the traceback), the grid returned without
    either, and `reset_move(grid)` on each taker — while the Rebalance view
    keeps its chunks and grids. Then, when the family carries "Rebalance
    until" choices (source.maturity_cell), its cells were walked and so
    were their minimums (if it has any), every one of those cells is read
    again at each choice and minimum for the visitors with a `maturity`
    method (_walk_maturity_cells). A cell that raises there costs those
    choices alone — ONE WARNING (with the traceback), the grid returned
    without them, and `reset_maturity(grid)` on each taker — while the
    Rebalance and Min. price movement views keep their chunks and grids. A
    grid whose "Rebalance until" choices were not read to the end, for any
    reason, is returned without them, so no page shows a view of them that
    was never built. Last, each other "Skip if closing within" choice the
    grid carries (source.close_attached), one at a time, ascending, for the
    visitors with a `close` method (_walk_close_cells: its tier-on cells,
    then its binding bands' tier-off cells). These are the last cells to
    pack a chunk, and each choice is packed after the one before it, so
    dropping what one choice packed cuts into nothing else: a cell that
    raises costs that choice alone — ONE WARNING (with the traceback)
    naming it, the grid returned without it, and `reset_close(grid,
    choice)` on each visitor that defines it — while every earlier choice
    and every other view keep their chunks and grids, and the next choice
    is walked. A choice not read to the end, for any reason (a cell that
    raised, no visitor to read it, every visitor failed), is returned
    without it the same way.

    Args:
        source (_GridSource): The grid.
        visitors (list): Callables (band index, k index, cap index,
            {population: SweepPoint}); one may also have an off(band index,
            k index, cap index, {population: SweepPoint}) method taking the
            tier-floors-off cells, with a reset_off(grid) method dropping
            what off() built, a rebalance(band index, k index, cap index,
            {population: SweepPoint}, off=bool) method taking the Rebalance
            cells, with a reset_rebalance(grid) method dropping what
            rebalance() built — and, beside it, a move(band index, k index,
            cap index, minimum index, SweepPoint | SameMove, off=bool) method
            taking each minimum price movement of those cells, with a
            reset_move(grid) method dropping what move() built — and a
            maturity(band index, k index, cap index, choice index, minimum
            place, SweepPoint | SameMaturity, off=bool) method taking each
            "Rebalance until" choice of those cells, with a
            reset_maturity(grid) method dropping what maturity() built — and
            a close(choice, band index, k index, cap index, {population:
            SweepPoint}, off=bool) method taking each cell of the other
            "Skip if closing within" choices, with a reset_close(grid,
            choice) method dropping what close() built for that choice.
        axis_end (pd.Timestamp | None): The page's last date.

    Returns:
        tuple[Exception | None, _GridSource]: The exception source.cell (or
            an off cell with no fallback to recover it) raised, which stops
            the walk, else None; and the grid walked — the source, its
            off_fallback when the tier-off size-cap sweep could not be read,
            and without the Rebalance family, or that family's minimum price
            movements or "Rebalance until" choices, when it could not be
            simulated, and without each other "Skip if closing within"
            choice that could not be read to the end.
    """
    error = _walk_cells(source, visitors, axis_end)
    if error is not None:
        return error, source
    off_takers = [visit for visit in visitors if hasattr(visit, "off")]
    if source.tier_binds is not None and off_takers:
        error = _walk_off_cells(source, off_takers, axis_end)
        if error is not None:
            if source.off_fallback is None:
                return error, source
            logging.warning("The tier-floors-off size-cap sweep could not be simulated; with "
                            "the tier floors off the page offers the run's own cap only",
                            exc_info=error)
            source = source.off_fallback()
            for visit in off_takers:
                reset_off = getattr(visit, "reset_off", None)
                if reset_off is not None:
                    reset_off(source)
            error = _walk_off_cells(source, off_takers, axis_end)
            if error is not None:
                return error, source
    # A visitor that has already failed keeps nothing more, so its cells are
    # not simulated for it
    rebalance_takers = [visit for visit in visitors
                        if hasattr(visit, "rebalance") and not getattr(visit, "failed", False)]
    # What each Rebalance cell's minimum price movements and "Rebalance until"
    # choices start from, filled as those cells (and then their minimums) are
    # walked; None on a grid that carries neither
    records: dict | None = ({} if (source.move_cell is not None
                                   or source.maturity_cell is not None) else None)
    # The grid without the "Rebalance until" choices: no reader, no counts
    no_choices = {"maturity_days": (), "maturity_cell": None, "maturity_stats": {}}
    if source.rebalance_cell is not None and rebalance_takers:
        error = _walk_rebalance_cells(source, rebalance_takers, axis_end, records)
        if error is not None:
            # Costs the Rebalance view alone; the minimum price movements and
            # the "Rebalance until" choices are part of that view and go with it
            logging.warning("A Rebalance simulation failed; the filter bar's Rebalance select "
                            "stays disabled", exc_info=error)
            source = dataclasses.replace(source, rebalance_cell=None, rebalance_off_cell=None,
                                         rebalance_sweeps={}, moves=(), move_cell=None,
                                         move_stats={}, **no_choices)
            for visit in rebalance_takers:
                reset_rebalance = getattr(visit, "reset_rebalance", None)
                if reset_rebalance is not None:
                    reset_rebalance(source)
    # A visitor that failed while it took the Rebalance cells takes none
    move_takers = [visit for visit in rebalance_takers
                   if hasattr(visit, "move") and not getattr(visit, "failed", False)]
    # Whether every minimum's records are in hand (a grid with no minimum has
    # none to read)
    moved = source.move_cell is None
    if source.rebalance_cell is not None and source.move_cell is not None and move_takers:
        error = _walk_move_cells(source, move_takers, axis_end, records)
        if error is not None:
            # Costs the Min. price movement view, and the "Rebalance until"
            # choices that start from its runs: Rebalance keeps what it built
            logging.warning("A Rebalance price-movement simulation failed; the filter bar's "
                            "Min. price movement select stays disabled", exc_info=error)
            source = dataclasses.replace(source, moves=(), move_cell=None, move_stats={},
                                         **no_choices)
            for visit in move_takers:
                reset_move = getattr(visit, "reset_move", None)
                if reset_move is not None:
                    reset_move(source)
        else:
            moved = True
    # Packed after every other kind of cell but the other "Skip if closing
    # within" choices, which are walked only after this phase's reset point
    # below: dropping these chunks drops nothing else
    maturity_takers = [visit for visit in move_takers
                       if hasattr(visit, "maturity") and not getattr(visit, "failed", False)]
    chosen = False
    if (source.rebalance_cell is not None and source.maturity_cell is not None and moved
            and maturity_takers):
        error = _walk_maturity_cells(source, maturity_takers, axis_end, records)
        if error is None:
            # Read to the end, unless every taker failed and the rest was left unread
            chosen = not all(getattr(visit, "failed", False) for visit in maturity_takers)
        else:
            # Costs the "Rebalance until" data alone: Rebalance and Min. price
            # movement keep what they built
            logging.warning('A "Rebalance until" simulation failed; the filter bar\'s '
                            '"Rebalance until" select stays disabled', exc_info=error)
    if source.maturity_cell is not None and not chosen:
        # Choices that were not read to the end (a failure, or no visitor left
        # to read them) leave the page no view of them
        source = dataclasses.replace(source, **no_choices)
        for visit in visitors:
            reset_maturity = getattr(visit, "reset_maturity", None)
            if reset_maturity is not None:
                reset_maturity(source)
    # Last, the other "Skip if closing within" choices, one at a time and
    # ascending: the last cells to pack a chunk, each choice after the one
    # before it, so dropping one choice's chunks cuts into nothing else
    for days in source.close_attached:
        # A visitor that has failed keeps nothing more, so no cell is
        # simulated for it
        close_takers = [visit for visit in visitors
                        if hasattr(visit, "close") and not getattr(visit, "failed", False)]
        read = False
        if close_takers:
            error = _walk_close_cells(source, close_takers, axis_end, days)
            if error is None:
                # Read to the end, unless every taker failed and the rest was left unread
                read = not all(getattr(visit, "failed", False) for visit in close_takers)
            else:
                # Costs this choice alone: every earlier choice and every other
                # view keep what they built, and the next choice is walked
                logging.warning("A simulation for %s failed; the page has no results for that "
                                "choice", _close_choice_text(days), exc_info=error)
        if not read:
            # A choice not read to the end leaves the page no view of it
            source = dataclasses.replace(
                source,
                close_attached=tuple(d for d in source.close_attached if d != days),
                close_sweeps={key: capped for key, capped in source.close_sweeps.items()
                              if key[0] != days})
            for visit in visitors:
                reset_close = getattr(visit, "reset_close", None)
                if reset_close is not None:
                    reset_close(source, days)
    return None, source


def _walk_grid(source: _GridSource, visitors: list,
               axis_end: pd.Timestamp | None) -> _GridSource:
    """
    Walk every scenario of the page once, falling back to the eager grid if a cell cannot be simulated.

    Two layers keep a failure from costing more than the filter bar did
    before the size cap existed. This one: a size-cap cell that raises while
    it is simulated costs the cap axis only — ONE WARNING (with the
    traceback; one more says the Rebalance view is lost with it, when the
    grid carried that family), every visitor reset for the fallback grid,
    and a second walk over the eager points alone (source.fallback), whose
    cells are lookups.
    A tier-floors-off size-cap cell that raises costs less: only the off
    view's other caps, recovered inside the walk (_walk_once, off_fallback),
    with the tier-on cap axis kept. One walk reads, in order, the tier-on
    cells, the tier-floors-off ones, the Rebalance ones, each Rebalance
    cell's minimum price movements, its "Rebalance until" choices, then
    each other "Skip if closing within" choice in turn (_walk_once); a
    Rebalance, price-movement or "Rebalance until" cell that raises costs
    its own view alone (and the views read after it from its runs), and a
    "Skip if closing within" cell that raises costs its own choice alone,
    inside the walk. The fallback grid carries the same tier-floors-off
    family and the same "Skip if closing within" choices, at the run's own
    cap (_grid_source attaches them to every banded shape), so the second
    walk keeps the Tier floors choice and those choices' results.
    The other layer is each visitor's own: it catches its own failure and
    marks itself failed, costing only what it builds.

    Args:
        source (_GridSource): The grid to walk.
        visitors (list): The page's visitors; each has a reset(source).
        axis_end (pd.Timestamp | None): The page's last date.

    Returns:
        _GridSource: The grid actually walked — the source, its off_fallback
            (the tier-off size-cap sweep could not be read), or its fallback.

    Raises:
        Exception: What a cell raised when there is no fallback (an eager
            grid's lookup, never expected), or the fallback's own failure.
    """
    error, walked = _walk_once(source, visitors, axis_end)
    if error is None:
        return walked
    if source.fallback is None:
        raise error
    logging.warning("The size-cap sweep could not be simulated; the page offers the "
                    "run's own cap only", exc_info=error)
    if source.rebalance_cell is not None:
        _warn_rebalance_lost_with_the_cap_sweep()
    fallback = source.fallback()
    for visitor in visitors:
        visitor.reset(fallback)
    error, walked = _walk_once(fallback, visitors, axis_end)
    if error is not None:
        raise error
    return walked


class _KdVisitor:
    """
    Collect the interval-discount section's per-k rows and curves at the primary band.

    The section shows the run at the PRIMARY spread band for the k and size
    cap the filter bar shows (its band, category and tag never reach it), so
    this visitor reads only the primary band's cells, every k and cap of
    them: each scenario's "all" point becomes one table row (_kd_cells — one
    _sharpe call) and one equity curve on the page's axis (_kd_curve). It
    rides the one walk the chunk visitor does (_walk_grid), so a size-cap
    sweep's cells are simulated once for both.

    A failure is caught here: one WARNING, and the visitor marks itself
    failed — the section then renders statically at the run's own k and cap
    and says so, while the bar and every other section are unaffected.

    Attributes:
        axis (pd.DatetimeIndex): The page's date axis.
        pooled_k (float | None): The pooled empirical k-hat the section
            compares every k with (_pooled_k).
        risk_free (RiskFreeRates | None): The rates each row's Sharpe
            subtracts (_kd_cells).
        rows (list): rows[cap][k] -> _kd_cells, or None (never simulated).
        curves (list): curves[k][cap] -> _kd_curve, or None likewise.
        failed (bool): Whether building a row or curve raised.
    """

    def __init__(self, source: _GridSource, axis: pd.DatetimeIndex,
                 pooled_k: float | None, *,
                 risk_free: RiskFreeRates | None = None) -> None:
        """
        Prepare to walk a grid.

        Args:
            source (_GridSource): The grid.
            axis (pd.DatetimeIndex): The page's date axis (the page's own
                curve's dates — the base block's "dates").
            pooled_k (float | None): The pooled empirical k-hat.
            risk_free (RiskFreeRates | None): Keyword-only. The rates each
                row's Sharpe subtracts. None (default) subtracts nothing.
        """
        self.axis = axis
        self.pooled_k = pooled_k
        # Kept across reset(): the rate does not depend on the grid walked
        self.risk_free = risk_free
        self.reset(source)

    def reset(self, source: _GridSource) -> None:
        """
        Start again for a grid: empty rows and curves over its axes.

        Args:
            source (_GridSource): The grid about to be walked.
        """
        self.source = source
        self.rows = [[None] * len(source.ks) for _ in source.caps]
        self.curves = [[None] * len(source.caps) for _ in source.ks]
        self.failed = False

    def __call__(self, bi: int, ki: int, ci: int, pops: dict) -> None:
        """
        Keep one primary-band scenario's row and curve.

        Args:
            bi (int): Band index — every band but the primary's is skipped.
            ki (int): k index.
            ci (int): Cap index.
            pops (dict): Population -> SweepPoint; a scenario with no "all"
                point stays a null row and curve.
        """
        point = pops.get(_ALL_VIEW)
        if self.failed or point is None or bi != self.source.primary[0]:
            return
        try:
            # "(primary)" marks the run's own k, at every cap
            self.rows[ci][ki] = _kd_cells(point, ki == self.source.primary[1],
                                          risk_free=self.risk_free)
            self.curves[ki][ci] = _kd_curve(point, self.axis)
        except Exception:
            logging.warning("The Interval Discount section's k and size-cap figures could "
                            "not be built; it shows the run's own k and size cap",
                            exc_info=True)
            self.failed = True

    def payload(self) -> dict | None:
        """
        The section's data for every k and cap (_kd_assemble).

        Returns:
            dict | None: None when the visitor failed.
        """
        if self.failed:
            return None
        _, pk, pc = self.source.primary
        return _kd_assemble(self.source.ks, self.source.caps, (pk, pc), self.rows,
                            self.curves, self.axis, self.pooled_k)


def _explorer_curve(point: SweepPoint, axis: pd.DatetimeIndex) -> list[list]:
    """
    One point's equity curve on the scenario explorer's axis, as change points.

    Args:
        point (SweepPoint): A headline-population point.
        axis (pd.DatetimeIndex): The explorer's axis (_equity_axis of the
            primary curve: every date up to _EQUITY_DAILY_MAX_ROWS rows, one
            per week beyond).

    Returns:
        list[list]: _sparse_on_axis's [[axis index, dollars], ...]; [] for a
            point with no curve, which the explorer's script draws as no line.
    """
    eq = point.equity_df
    if eq is None or eq.empty:
        return []
    return _sparse_on_axis(list(eq["date"]), eq["portfolio_value"], axis, 2)


@dataclass(frozen=True)
class _ExplorerData:
    """
    Everything the scenario explorer section renders, built by _ExplorerVisitor.

    Attributes:
        checks (bool): Whether the band sweep ran for the grid walked (its
            cells carry the "time_series", "ladder" and "cross" populations).
            Without it the section is its "band sweep off" placeholder, and
            nothing below is filled.
        base (dict): The "scn-data" block, unpacked: "bands" ([floor,
            ceiling] or null), "ks", "caps" (values), "band_labels",
            "k_labels", "cap_labels" (the option labels — _band_option,
            _k_option, _cap_option, the filter bar's own, so the bar's calls
            can match them), "cap_text" (_cap_text per cap), "populations"
            (_SCENARIO_POPULATIONS: every cell's array index), "labels"
            (_POPULATION_LABELS), "primary" ([band, k, cap] indexes), "dates"
            (the explorer's axis, ISO), "calibration_by_band" (each band's
            bucket rows and pooled row, or null), "metrics" ({key, label,
            colorscale, zmid, hover, custom} per _EXPLORER_METRICS entry, the
            colour scale as plotly.py coerced it) and "matrices" (the
            cap-independent "empirical_k", "khat_minus_k", "brier",
            "log_loss" and "empirical_k_n", [band][k]), "band_options" (the
            band select's texts, " (primary)" included) and "curve_titles" ([tier floors
            on, off]); then the tier-floors-off keys, each null without an
            off view: "tier_binds" (per band), "off_caps" (per cap: has an
            off block), "tier_labels" (["on", "off"], the Tier floors
            select's values), "band_labels_off" / "band_options_off"
            (backtester._band_label's), "calibration_by_band_off" (a binding
            band's tier-off rows, null elsewhere), "matrices_off" (the k-hat
            matrices over the tier-off calibrations where the tiers bind),
            "tier_phrases" and "off_missing" (the status line's words).
        blocks (tuple[str, ...]): Each size cap's packed "scn-cap-<i>" block,
            by cap index: "cells" ([band][k] -> one entry per population, or
            null for a scenario never simulated), "banner",
            "matrices" (the seven cap-dependent ones, [band][k]) and "titles"
            (one per metric).
        banner (str): The primary cap's banner (_explorer_banner).
        matrices (dict): The primary cap's seven cap-dependent matrices.
        titles (tuple[str, ...]): The primary cap's eleven heatmap titles.
        primary_curve (list): The primary scenario's headline curve, one value
            per axis date (_curve_on_axis); [] when it has none.
        pooled (tuple): Each band's pooled IntervalCalibrationBucket (or
            None), for the static k-hat table.
        tier_select (bool): Whether the section offers a tier-floors-off
            view — its own "Tier floors" <select> (id "scn-tier-select"),
            which the filter bar moves too. True only when the grid walked
            carries a tier-floors-off family (_GridSource.tier_binds) and at
            least one size cap has an off block.
        off_blocks (tuple[str, ...]): Each packed "scn-off-cap-<i>" block,
            for the size caps that have a tier-floors-off view only
            (base["off_caps"]): "cells" (a binding band's row of tier-off
            cells; null for every other band, whose tier-on cells in
            "scn-cap-<i>" stand in), "banner" (over the grid with the tier
            floors off, opening on _SCENARIO_TIER_OFF_LEAD), "matrices" (the
            seven cap-dependent ones over that same grid) and "titles" (each
            ending on _SCENARIO_TIER_OFF_SUFFIX).
        pooled_off (tuple): Each band's pooled k-hat row with the tier floors
            off (a binding band's tier-off calibration's, every other band's
            tier-on one), for the hidden tier-off k-hat table; () without a
            tier-floors-off view.
    """
    checks: bool
    base: dict = field(default_factory=dict)
    blocks: tuple = ()
    banner: str = ""
    matrices: dict = field(default_factory=dict)
    titles: tuple = ()
    primary_curve: list = field(default_factory=list)
    pooled: tuple = ()
    tier_select: bool = False
    off_blocks: tuple = ()
    pooled_off: tuple = ()


class _ExplorerVisitor:
    """
    Collect the scenario explorer's figures for every band x k x size cap scenario.

    Rides the page's one walk (_walk_grid) beside the filter bar's visitors,
    so a size-cap sweep's cells are simulated once for the whole page. For
    every scenario it keeps each population's KPI row (_point_kpis, plus
    _robustness_extras on the "all" and "time_series" points) and the
    headline population's curve as change points on the explorer's own axis
    (_explorer_curve), as compact strict JSON text — the only per-scenario
    thing it keeps across cells, besides the headline population's seven
    numbers the heatmap's cap-dependent matrices are made of. Within a cell,
    the points of the caps at or above its sharing floor
    (backtester._sharing_floor) share their
    trades, curve, split halves and top-event check (backtester.CapSweep),
    so each row is computed once per distinct (trades, curve, halves, top
    event, population) — keyed by the objects' identities, which the cell
    holds alive while it is walked, and forgotten with it (an identity may
    be reused by a later cell's objects) — and caps whose rows are all
    shared keep ONE joined text. Across cells that text is what stays
    resident until the blocks are packed (_assemble): a few KB per distinct
    scenario — tens of MB at most on a 36 x 13 x 20 grid of distinct cells,
    against the gigabytes the points themselves would hold.

    Every point it reads comes through the walk, whose curves are cut to the
    page's last date (_cut_to_axis): a cell simulated on a later UTC day
    than the primary carries one flat row more, and its Sharpe, Sortino and
    (were a trade to settle on that day) return are computed over the page's
    span — the figures the filter bar shows for the same scenario, from the
    same cut curve. Before the size-cap axis the explorer read
    sweep.scenarios uncut, so such a cell's Sharpe and Sortino could differ
    slightly from today's; in production the extra row repeats the day
    before (no market settles after the corpus was assembled), so only those
    two ratios ever moved.

    Without the band sweep (the grid's cells carry "all" only) it collects
    nothing: the section is then its placeholder, whatever the walk produced.

    It also takes the tier-floors-off cells the walk hands its `off` method
    (the bands the tiers bind at — at every cap when the grid reads them
    from the tier-floors-off size-cap sweep, at the run's own otherwise) and
    keeps them the same way, in a grid of their own (dropped by reset_off
    when the walk re-reads them after an off cell failed): _assemble then
    packs, for each cap that has any, an off block over the grid with the
    tier floors off — those bands' own cells, every other band's tier-on
    ones — whose banner and matrices are computed over that combined grid.

    A failure is caught here: one WARNING, and the visitor marks itself
    failed — the section is then built from the sweep's own eager points at
    the run's own cap (_explorer_from_sweep), while the filter bar and every
    other section are unaffected.

    Attributes:
        axis (pd.DatetimeIndex): The explorer's date axis.
        primary_k (float): The run's own k — the k-hat metric's centre.
        calibrations (dict): Band -> IntervalCalibration or None
            (BacktestSweep.calibrations_by_band, read as the explorer always
            has: a band without an entry has no k-hat).
        risk_free (RiskFreeRates | None): The rates every Sharpe and Sortino
            subtracts (_point_kpis).
        failed (bool): Whether building a figure raised.
    """

    def __init__(self, source: _GridSource, sweep: BacktestSweep, *,
                 risk_free: RiskFreeRates | None = None) -> None:
        """
        Prepare to walk a grid.

        Args:
            source (_GridSource): The grid.
            sweep (BacktestSweep): The run's sweep: its primary curve decides
                the explorer's axis, its primary k centres the k-hat metric,
                and its calibrations_by_band give each band's k-hat.
            risk_free (RiskFreeRates | None): Keyword-only. The rates every
                Sharpe and Sortino subtracts. None (default) subtracts
                nothing.
        """
        self.axis = _equity_axis(sweep.primary.equity_df)
        self.primary_k = sweep.primary.k
        self.calibrations = dict(sweep.calibrations_by_band)
        # Kept across reset(): the rate does not depend on the grid walked,
        # and the rows memoised per cell need no rate in their key
        self.risk_free = risk_free
        self._data: _ExplorerData | None = None
        self.reset(source)

    def reset(self, source: _GridSource) -> None:
        """
        Start again for a grid: empty cells and matrices over its axes.

        Args:
            source (_GridSource): The grid about to be walked.
        """
        self.source = source
        nc = len(source.caps)
        # Per Tier floors setting (False: on, True: off), per cap:
        # cells[cap][band][k] — the scenario's JSON text, or None; the
        # headline population's cap-dependent matrices; which cells have an
        # "all" point, which headline points carry a split-half check, and
        # how many points each cell holds — the banner's counts. The off
        # grids are filled only at the bands the tiers bind at (the walk
        # hands those to off(); every other band's off view is its tier-on
        # one, which _assemble reads there)
        self.grids = {tier: self._empty_grid(source) for tier in (False, True)}
        # Whether the walk handed off() any cell at each cap: a cap with none
        # at a band the tiers bind at has no tier-floors-off view
        self.off_seen = [False] * nc
        self.primary_curve: list = []
        self.failed = False
        self._data = None
        # (tier, band, k) of the cell whose rows are memoised: an off cell's
        # objects are new ones, whose ids may reuse those of the tier-on cell
        # walked before it
        self._cell: tuple[bool, int, int] | None = None
        self._cache: dict = {}
        self._joined: dict = {}

    @staticmethod
    def _empty_grid(source: _GridSource) -> dict:
        """
        One Tier floors setting's empty figures over a grid's axes.

        Args:
            source (_GridSource): The grid.

        Returns:
            dict: "cells", "matrices", "has_all", "checked" and "points",
                each per cap, then [band][k] — None, False or 0 throughout.
        """
        nb, nk, nc = len(source.bands), len(source.ks), len(source.caps)
        return {
            "cells": [[[None] * nk for _ in range(nb)] for _ in range(nc)],
            "matrices": [{key: [[None] * nk for _ in range(nb)]
                          for key in _EXPLORER_CAP_METRICS} for _ in range(nc)],
            "has_all": [[[False] * nk for _ in range(nb)] for _ in range(nc)],
            "checked": [[[False] * nk for _ in range(nb)] for _ in range(nc)],
            "points": [[[0] * nk for _ in range(nb)] for _ in range(nc)],
        }

    def reset_off(self, source: _GridSource) -> None:
        """
        Drop every tier-floors-off figure kept so far (the walk re-reads the off cells).

        The tier-on figures and the primary curve are kept: only what off()
        built goes, so the off cells can be walked again from another source
        (the grid's off_fallback — its axes are the same).

        Args:
            source (_GridSource): The grid whose off cells are walked next.
        """
        self.source = source
        self.grids[True] = self._empty_grid(source)
        self.off_seen = [False] * len(source.caps)
        # The memo may hold an off cell's rows, keyed by objects now dropped
        self._cell, self._cache, self._joined = None, {}, {}

    def _entry(self, point: SweepPoint, population: str) -> tuple[dict, str]:
        """
        One population's figures in the cell being walked, computed once.

        Args:
            point (SweepPoint): The point.
            population (str): Its population ("all", "ladder", "cross",
                "time_series").

        Returns:
            tuple[dict, str]: Its KPI row (_point_kpis, with
                _robustness_extras on the "all" and headline points) and the
                row as JSON text — the headline point's with its curve
                ("equity", change points on the explorer's axis).
        """
        # Every input of the row: the trades and the curve (_point_kpis), the
        # halves and the top-event check (_robustness_extras) and the
        # population (which extras and whether a curve). Copies sharing all
        # four objects — the caps at or above a cell's sharing floor — share the row
        key = (id(point.trades), id(point.equity_df), id(point.halves), point.ex_top_event,
               population)
        hit = self._cache.get(key)
        if hit is None:
            kpis = _point_kpis(point, risk_free=self.risk_free)
            if population in (_ALL_VIEW, _HEADLINE_POPULATION):
                kpis.update(_robustness_extras(point))
            row = dict(kpis)
            if population == _HEADLINE_POPULATION:
                row["equity"] = _explorer_curve(point, self.axis)
            hit = self._cache[key] = (kpis, _strict_json(row))
        return hit

    def __call__(self, bi: int, ki: int, ci: int, pops: dict) -> None:
        """
        Keep one scenario's figures.

        Args:
            bi (int): Band index.
            ki (int): k index.
            ci (int): Cap index.
            pops (dict): Population -> SweepPoint; a population the cell does
                not carry is null in its row.
        """
        self._visit(bi, ki, ci, pops, False)

    def off(self, bi: int, ki: int, ci: int, pops: dict) -> None:
        """
        Keep one tier-floors-off scenario's figures (a band the tiers bind at).

        The walk (_walk_once) hands these after every tier-on cell, only at
        the bands the tiers bind at: every other band's off view is its
        tier-on one, which _assemble reads there. A tier-off run is its own
        simulation, so the primary scenario's curve is never taken from it.

        Args:
            bi (int): Band index (a band the tiers bind at).
            ki (int): k index.
            ci (int): Cap index — every cap, when the grid reads its off
                cells from the tier-floors-off size-cap sweep; the run's own
                alone otherwise.
            pops (dict): Population -> SweepPoint (stamped tier_floors False).
        """
        self._visit(bi, ki, ci, pops, True)

    def _visit(self, bi: int, ki: int, ci: int, pops: dict, off: bool) -> None:
        """
        Keep one scenario's figures under one Tier floors setting.

        Args:
            bi (int): Band index.
            ki (int): k index.
            ci (int): Cap index.
            pops (dict): Population -> SweepPoint.
            off (bool): Whether the scenario is a tier-floors-off one.
        """
        if self.failed or not self.source.checks:
            return
        try:
            if self._cell != (off, bi, ki):
                self._cell, self._cache, self._joined = (off, bi, ki), {}, {}
            grid = self.grids[off]
            if off:
                self.off_seen[ci] = True
            parts = []
            for population in _SCENARIO_POPULATIONS:
                point = pops.get(population)
                if point is None:
                    parts.append("null")
                    continue
                kpis, text = self._entry(point, population)
                parts.append(text)
                grid["points"][ci][bi][ki] += 1
                if population == _ALL_VIEW:
                    grid["has_all"][ci][bi][ki] = True
                if population == _HEADLINE_POPULATION:
                    matrices = grid["matrices"][ci]
                    for key in _EXPLORER_CAP_METRICS:
                        matrices[key][bi][ki] = kpis[key]
                    # A flat curve's Sharpe of 0.0 is not a measurement: a
                    # cell with no trade is blank in the Sharpe view
                    if not kpis["trades"]:
                        matrices["sharpe"][bi][ki] = None
                    grid["checked"][ci][bi][ki] = point.halves is not None
                    if not off and (bi, ki, ci) == self.source.primary:
                        # Python draws the primary scenario's curve itself
                        self.primary_curve = _curve_on_axis(point.equity_df, self.axis)
            # Caps whose rows are the same texts (every cap at or above the
            # cell's sharing floor) share one joined text: what is kept across cells
            joined = tuple(id(part) for part in parts)
            if joined not in self._joined:
                self._joined[joined] = "[" + ",".join(parts) + "]"
            grid["cells"][ci][bi][ki] = self._joined[joined]
        except Exception:
            logging.warning("The Scenario Explorer's figures could not be built from the "
                            "page's grid; it shows the run's own size cap only",
                            exc_info=True)
            self.failed = True

    def payload(self) -> _ExplorerData | None:
        """
        Assemble and pack the section's data, once.

        Each size cap's block is packed as soon as it is assembled and its
        cells' texts are dropped, so the packed strings are all that is kept.

        Returns:
            _ExplorerData | None: The data (checks=False, and nothing else,
                without the band sweep); None when the visitor failed, or
                when assembling raised (logged as a failure too).
        """
        if self.failed:
            return None
        if self._data is None:
            try:
                self._data = self._assemble()
            except Exception:
                logging.warning("The Scenario Explorer's figures could not be assembled; "
                                "it shows the run's own size cap only", exc_info=True)
                self.failed = True
                return None
        return self._data

    def _assemble(self) -> _ExplorerData:
        """
        Build the base block, every cap's packed block, every tier-floors-off block and the primary cap's render data.

        Returns:
            _ExplorerData: The section's data (with its tier-floors-off view
                when the grid carries a family and a cap has off cells).
        """
        source = self.source
        if not source.checks:
            return _ExplorerData(checks=False)
        bands, ks, caps = source.bands, source.ks, source.caps
        pb, pk, pc = source.primary
        headline_label = _POPULATION_LABELS[_HEADLINE_POPULATION]
        pooled = tuple(None if self.calibrations.get(band) is None
                       else self.calibrations[band].pooled for band in bands)
        cals = tuple(self.calibrations.get(band) for band in bands)

        def khat_matrices(rows: tuple, cals: tuple) -> dict:
            """
            The cap-independent k-hat and forecast-score matrices of one grid.

            Args:
                rows (tuple): Each band's pooled IntervalCalibrationBucket, or None.
                cals (tuple): Each band's IntervalCalibration, or None — the
                    same calibrations rows are the pooled rows of, whose
                    candidates the forecast scores are computed over.

            Returns:
                dict: "empirical_k", "khat_minus_k" (rounded as the cards round
                    it, _khat_delta_value), "brier" and "log_loss" (the
                    forecast k × mid spread's scores at the column's k over
                    the band's whole population, backtester._forecast_scores;
                    None for a band without a carried population) and
                    "empirical_k_n", [band][k].
            """
            khat = [None if p is None else p.empirical_k for p in rows]
            # Each band's scores at every k: (Brier score, log loss) or None
            scores = [[None if obs is None else _forecast_scores(obs, k) for k in ks]
                      for obs in (_carried_observations(cal) for cal in cals)]
            return _json_safe({
                "empirical_k": [[value] * len(ks) for value in khat],
                "khat_minus_k": [[_khat_delta_value(value, k) for k in ks] for value in khat],
                "brier": [[None if s is None else s[0] for s in row] for row in scores],
                "log_loss": [[None if s is None else s[1] for s in row] for row in scores],
                "empirical_k_n": [[None if p is None else p.n] * len(ks) for p in rows],
            })

        def cal_rows(cal: IntervalCalibration | None) -> list[dict] | None:
            """
            One band's calibration table rows (its buckets, then its pooled row).

            A bucket's tier of 0 or less ships as null (rendered "—"): the
            pooled row's tier is always 0.0 (no floor to print), and so is
            every bucket of a tier-off calibration at a floor of 0, which
            labels its buckets with that floor alone.

            Args:
                cal (IntervalCalibration | None): The band's calibration.

            Returns:
                list[dict] | None: The rows; None without a calibration.
            """
            if cal is None:
                return None
            return [
                {"label": b.label, "tier": (None if b.tier <= 0 else b.tier), "n": b.n,
                 "realised_rate": b.realised_rate, "mean_implied": b.mean_implied,
                 "empirical_k": b.empirical_k}
                for b in [*cal.buckets, cal.pooled]
            ]

        # ── The tier-floors-off view: per band, whether the tiers bind there
        # (its own tier-off cells and calibration) or not (its tier-on ones
        # stand in, #68's rule); None without a family. A size cap has an off
        # view when the walk handed off() a cell there — in production every
        # cap, from the tier-floors-off size-cap sweep, or the run's own alone
        # without it — or when no band binds at all, where every cap's off
        # view IS its tier-on one ─
        binds = source.tier_binds
        off_caps = (None if binds is None else
                    [self.off_seen[ci] or not any(binds) for ci in range(len(caps))])
        tier_select = bool(off_caps and any(off_caps))
        if not tier_select:
            binds = off_caps = None
        pooled_off: tuple = ()
        # Each band's calibration with the tiers off (its own tier-on one
        # where the tiers do not bind), whose candidates the off view's
        # forecast scores are computed over
        cals_off: tuple = ()
        if binds is not None:
            off_cal = {band: source.off_calibrations.get(band)
                       for band, own in zip(bands, binds, strict=True) if own}
            pooled_off = tuple(
                (None if off_cal[band] is None else off_cal[band].pooled) if own
                else pooled[bi]
                for bi, (band, own) in enumerate(zip(bands, binds, strict=True)))
            cals_off = tuple(off_cal[band] if own else self.calibrations.get(band)
                             for band, own in zip(bands, binds, strict=True))
        # The curve's title under each setting — the off one names the setting,
        # as the off heatmap's titles do — for the script to retitle it with
        curve_title = f"Equity curve — selected band, k and size cap — {headline_label}"

        def band_options(labels: list[str]) -> list[str]:
            """
            The band select's option texts, as the script writes them back.

            Args:
                labels (list[str]): Each band's label under one tier setting.

            Returns:
                list[str]: The labels, " (primary)" on the primary band — the
                    text the section renders, unescaped (the script sets an
                    option's text, which the browser escapes itself).
            """
            return [lbl + (" (primary)" if i == pb else "") for i, lbl in enumerate(labels)]

        band_labels = [_band_option(band) for band in bands]
        # The backtester's own band text with the tiers off: the floor alone
        # gated those runs, so _row_label's "max(tier,<floor>)" would misname them
        band_labels_off = None if binds is None else [_band_label(band) for band in bands]

        metrics = [
            {"key": key, "label": label,
             # plotly.py's own coercion of the name (see _EXPLORER_METRICS)
             "colorscale": go.Heatmap(colorscale=scale).colorscale,
             "zmid": self.primary_k if zmid == "primary k" else zmid,
             "hover": hover, "custom": custom}
            for key, label, scale, zmid, hover, custom in _EXPLORER_METRICS
        ]
        base = {
            "bands": [None if band is None else [band[0], band[1]] for band in bands],
            "ks": list(ks),
            "caps": list(caps),
            "band_labels": band_labels,
            "k_labels": [_k_option(k) for k in ks],
            "cap_labels": [_cap_option(cap) for cap in caps],
            "cap_text": [_cap_text(cap) for cap in caps],
            "populations": list(_SCENARIO_POPULATIONS),
            # Every row's label, spelled once (_POPULATION_LABELS); the script
            # escapes each before it reaches innerHTML
            "labels": dict(_POPULATION_LABELS),
            "primary": [pb, pk, pc],
            "dates": [d.date().isoformat() for d in self.axis],
            "calibration_by_band": [cal_rows(self.calibrations.get(band)) for band in bands],
            "metrics": metrics,
            # k-hat is measured per band, before the Kelly gate: the same at
            # every k and every cap. k-hat − k is rounded as the cards round it
            "matrices": khat_matrices(pooled, cals),
            # The band select's texts with the tier floors on, as the script
            # writes them back after a Tier floors change
            "band_options": band_options(band_labels),
            "curve_titles": [curve_title,
                             None if binds is None else curve_title + _SCENARIO_TIER_OFF_SUFFIX],
            # ── The tier-floors-off view, or null throughout without one.
            # "tier_binds": per band, whether the tiers bind there (the script
            # then reads the "scn-off-cap-<i>" block's row and the off
            # calibration) or not (its tier-on cells and calibration stand
            # in, so none ships twice); "off_caps": per cap, whether it has an
            # off block (a cap without one was not simulated with the tiers
            # off — the script says so on the status line and draws nothing
            # new). Every text the off view shows is here, Python's: the band
            # labels and options, the curve's title (above), and the words the
            # status line fills in (the setting's phrase, and the template
            # for a cap not simulated with the tiers off).
            "tier_binds": binds,
            "off_caps": off_caps,
            "tier_labels": None if binds is None else ["on", "off"],
            "band_labels_off": band_labels_off,
            "band_options_off": None if binds is None else band_options(band_labels_off),
            "calibration_by_band_off": (
                None if binds is None else
                [cal_rows(source.off_calibrations.get(band)) if own else None
                 for band, own in zip(bands, binds, strict=True)]),
            "matrices_off": None if binds is None else khat_matrices(pooled_off, cals_off),
            "tier_phrases": None if binds is None else {
                "on": "", "off": _SCENARIO_TIER_OFF_PHRASE},
            "off_missing": None if binds is None else _SCENARIO_TIER_OFF_MISSING,
        }
        titles_on = [
            (key, f"{label} by spread band x k, {{cap}} — {headline_label}"
             if key in _EXPLORER_CAP_METRICS
             else f"{label} by spread band x k — {headline_label}")
            for key, label, *_ in _EXPLORER_METRICS]
        blocks: list[str] = []
        off_blocks: list[str] = []
        primary: tuple = ("", {}, ())
        on, off = self.grids[False], self.grids[True]
        nb = len(bands)
        for ci, cap in enumerate(caps):
            # A cap-dependent figure names its cap; k-hat does not depend on it
            titles = tuple(title.format(cap=_cap_text(cap)) for _, title in titles_on)
            matrices = _json_safe(on["matrices"][ci])
            banner = self._banner(on, ci, matrices, cap, [False] * nb)
            cells = "[" + ",".join("[" + ",".join(text or "null" for text in row) + "]"
                                   for row in on["cells"][ci]) + "]"
            raw = ('{"cells":' + cells
                   + ',"banner":' + _strict_json(banner)
                   + ',"matrices":' + _strict_json(matrices)
                   + ',"titles":' + _strict_json(list(titles)) + "}")
            blocks.append(_packed_text_script(f"scn-cap-{ci}", raw))
            if off_caps is not None and off_caps[ci]:
                # The grid with the tier floors off: a binding band's own
                # off cells and figures, every other band's tier-on ones
                matrices_off = _json_safe({
                    key: [off["matrices"][ci][key][bi] if binds[bi]
                          else on["matrices"][ci][key][bi] for bi in range(nb)]
                    for key in _EXPLORER_CAP_METRICS})
                banner_off = self._banner(off, ci, matrices_off, cap, binds,
                                          lead=_SCENARIO_TIER_OFF_LEAD)
                # A binding band's row only: the script reads every other
                # band's tier-on row, from "scn-cap-<i>", so no cell ships twice
                cells_off = "[" + ",".join(
                    ("[" + ",".join(text or "null" for text in off["cells"][ci][bi]) + "]")
                    if binds[bi] else "null" for bi in range(nb)) + "]"
                raw_off = ('{"cells":' + cells_off
                           + ',"banner":' + _strict_json(banner_off)
                           + ',"matrices":' + _strict_json(matrices_off)
                           + ',"titles":' + _strict_json(
                               [title + _SCENARIO_TIER_OFF_SUFFIX for title in titles]) + "}")
                off_blocks.append(_packed_text_script(f"scn-off-cap-{ci}", raw_off))
            # Packed: the texts are not needed again
            on["cells"][ci] = off["cells"][ci] = None
            if ci == pc:
                primary = (banner, matrices, titles)
        banner, matrices, titles = primary
        return _ExplorerData(checks=True, base=base, blocks=tuple(blocks), banner=banner,
                             matrices=matrices, titles=titles,
                             primary_curve=self.primary_curve, pooled=pooled,
                             tier_select=tier_select, off_blocks=tuple(off_blocks),
                             pooled_off=pooled_off)

    def _banner(self, grid: dict, ci: int, matrices: dict, cap: float | None,
                own: list, *, lead: str = "") -> str:
        """
        One cap's fragility banner over one grid (_explorer_banner).

        Args:
            grid (dict): The Tier floors setting's figures (self.grids[...]).
            ci (int): Cap index.
            matrices (dict): The banner's grid's cap-dependent matrices (with
                the tier floors off, a binding band's off rows and every other
                band's tier-on ones).
            cap (float | None): The size cap.
            own (list): Per band, whether its counts come from `grid` (True)
                or from the tier-on grid (False) — the tier-on banner reads
                the tier-on grid at every band; the off banner reads the off
                grid only at the bands the tiers bind at.
            lead (str): Keyword-only. HTML the banner opens on ("" for the
                tier-on banner).

        Returns:
            str: The banner's <div>.
        """
        on = self.grids[False]
        nb, nk = len(self.source.bands), len(self.source.ks)

        def at(name: str, bi: int, ki: int):
            """
            One cell's count or flag, from the grid its band reads.

            Args:
                name (str): "has_all", "checked" or "points".
                bi (int): Band index.
                ki (int): k index.

            Returns:
                The value.
            """
            return (grid if own[bi] else on)[name][ci][bi][ki]

        trades = matrices["trades"]
        # The headline cells, row-major: those the heatmap shows a value in
        headline = [(bi, ki) for bi in range(nb) for ki in range(nk)
                    if trades[bi][ki] is not None]
        return _explorer_banner(
            sum(1 for bi in range(nb) for ki in range(nk) if at("has_all", bi, ki)),
            sum(at("points", bi, ki) for bi in range(nb) for ki in range(nk)),
            [matrices["total_return"][bi][ki] for bi, ki in headline],
            [(matrices["h1_return"][bi][ki], matrices["h2_return"][bi][ki])
             for bi, ki in headline if at("checked", bi, ki)],
            cap, lead=lead)


class _ChunkVisitor:
    """
    Build one packed data block ("chunk") per distinct (k, trade list) the page shows.

    Each scenario's "all" point is the run the filter bar shows at that
    band, k and cap: its per-trade arrays and every category / category ·
    tag view of it (_list_payload), packed on its own as a
    <script id="dash-chunk-N"> element (_packed_json_script). The page's
    script inflates one only when a reader chooses it. Scenarios whose trade
    lists are equal at an equal k share one chunk (_list_key) — every cap at
    or above a cell's sharing floor (backtester._sharing_floor) trades the
    same list. The primary scenario's chunk is built from the page's own
    trades and curve, first, so it is chunk 0 and its views are exactly what
    the sections render. generate_dashboard writes chunk 0 into the page and
    every other chunk as a file in the build's folder beside it, where the
    script loads it from when chosen. Handed a parking folder (_ChunkParking,
    as generate_dashboard hands it one), the visitor writes each chunk past
    the page's own there the moment it packs it, as the very file it will
    become, and keeps only a _ParkedChunk in its place, so a large grid's
    chunks never pile up in memory; handed none, it keeps every chunk's
    element in memory.
    Trade-table rows are split (_trade_row_head / _trade_row_tail): the
    heads go in one table shared by every chunk (heads, shipped in the base
    block), where equal heads are stored once, the tails in the chunk's own
    strings.

    A tier-floors-off cell the walk hands to `off` is packed the same way
    (never substituting the page's own trades: it is its own run) and filed
    in grid_off; it shares a chunk with any scenario, tier-on or off, that
    traded an equal list at an equal k. off_grid() fills the rows of the
    bands the tiers never bind at with their tier-on chunk ids, so their off
    view is their tier-on run without a second chunk.

    A Rebalance cell the walk hands to `rebalance` is packed the same way
    (again its own run, never the page's trades) and filed in
    grids_rebalance under its Tier floors setting (off or not); it shares a
    chunk with any scenario that traded an equal list at an equal k, so a
    cell in which no pair was topped up or sold down shares the chunk of the
    same scenario without rebalancing. rebalance_off_grid() fills a
    non-binding band's row with its rebalancing tier-on chunk ids, as
    off_grid() does. Should a rebalancing cell fail to simulate,
    reset_rebalance() drops every chunk and row head packed for those cells
    (and for their minimum price movements and "Rebalance until" choices,
    packed after them) and their grids, leaving everything else as it was.

    Each minimum price movement of a Rebalance cell the walk hands to `move`
    is filed in grids_move, one chunk id per minimum: a run simulated at
    that minimum is packed the same way (sharing a chunk with any equal list
    at an equal k), and a run that repeats another (backtester.SameMove)
    stores that run's id with nothing packed. move_grid() and
    move_off_grid() read those grids for the page, a cell null where every
    minimum shows the Rebalance cell's own chunk. reset_move() drops what
    they packed (and what the "Rebalance until" choices, packed after them,
    packed) and leaves everything else, the Rebalance grids included, as it
    was.

    Each "Rebalance until" choice of a Rebalance cell, at each minimum price
    movement, that the walk hands to `maturity` is filed in grids_maturity,
    one chunk id per (choice, minimum): a run simulated there is packed the
    same way, and a run that repeats another (backtester.SameMaturity)
    stores that run's id with nothing packed — the movement view's chunk at
    that minimum for a run at "maturity", or the id this cell stored for an
    earlier choice. maturity_grid() and maturity_off_grid() read those grids
    for the page, a cell null where every choice at every minimum shows the
    movement view's chunk. Only the other "Skip if closing within" choices
    are packed after these cells, and the walk reaches them only after its
    "Rebalance until" reset point, so reset_maturity() drops what these
    cells packed and leaves everything else, the Rebalance and movement
    grids included, as it was.

    Each cell of another "Skip if closing within" choice (one the run worked
    out besides its own: off, 3, 7 or 14 days) that the walk hands to
    `close` is packed the same way (its own run, priced at the cell's k,
    never the page's trades) and filed in that choice's grid,
    grids_close[choice] for the tier-on cells and grids_close_off[choice]
    for the binding bands' tier-off cells; it shares a chunk with any
    scenario, of any phase or choice, that traded an equal list at an equal
    k. These are the last cells the walk packs, one choice after another,
    so reset_close() drops what one choice packed and leaves everything
    else, every earlier choice included, as it was. close_grids() and
    close_off_grids() read the grids for the page.

    A failure while building a chunk is caught here: one WARNING, and the
    visitor marks itself failed and drops what it built — the page is then
    written without the bar, as when the filter's data cannot be built. A
    chunk that cannot be parked (a full disk) is not caught: its
    _ChunkParkError passes every handler here, and the build stops.

    Every cut the walk makes (reset, reset_off, reset_rebalance, reset_move,
    reset_maturity, reset_close, a failure) shortens the list of chunks
    alone, placeholders included; the files of parked chunks it drops stay
    in the parking folder, where nothing moves them, and go with it, and an
    id handed out again parks the new chunk over the dropped one's file.

    Attributes:
        axis (pd.DatetimeIndex): The page's date axis — the page's own curve.
        categories (list[str]), subcats (list[tuple[str, str]]): The bar's
            labels (_filter_labels), and cat_index / sub_index into them.
        heads (_StringTable): The shared row-head table.
        chunks (list): By id, each chunk's packed <script> element, or the
            _ParkedChunk that stands for it in the parking folder (every chunk
            past the page's own, when the visitor has one).
        parking (_ChunkParking | None): Where chunks past the page's own are
            parked as they are packed; None keeps them in memory.
        grid (list): [band][k][cap] -> chunk id, or None for a scenario
            never simulated.
        grid_off (list | None): The same for the tier-floors-off cells of
            the bands the tiers bind at (other rows stay None until
            off_grid() aliases them); None when the grid has no family.
        grids_rebalance (dict): Tier floors off (bool) -> [band][k][cap] ->
            chunk id or None, for the Rebalance cells; empty when the grid
            has no Rebalance view, and without the True key when it has no
            tier-off half.
        grids_move (dict): The same keys -> [band][k][cap] -> None until the
            cell's minimum price movements are read, then one chunk id per
            minimum of source.moves (None for one not read); empty when the
            grid carries no minimum.
        grids_maturity (dict): The same keys -> [band][k][cap] -> None until
            the cell's "Rebalance until" choices are read, then [choice
            index][minimum place] -> chunk id (None for one not read), the
            choices those of source.maturity_days and the places 0 for no
            minimum and i + 1 for source.moves[i]; empty when the grid
            carries no choice.
        grids_close (dict): "Skip if closing within" choice (whole days, 0
            for off) -> [band][k][cap] -> chunk id or None, for that
            choice's tier-on cells; one per choice of source.close_attached,
            a choice's grid dropped when the walk drops the choice
            (reset_close).
        grids_close_off (dict): The same for each choice's tier-off cells
            at the bands the tiers bind at (other rows stay None until
            close_off_grids() aliases them); empty when the grid has no
            tier-floors-off view.
        primary_views (dict | None): The primary chunk's view key -> {"n"},
            for the bar's option counts.
        risk_free (RiskFreeRates | None): The rates every view's Sharpe and
            Sortino subtracts (_list_payload), and _filter_payload's empty
            view's too.
        failed (bool): Whether building a chunk raised.
    """

    def __init__(
        self,
        source: _GridSource,
        trades: list[BacktestTrade],
        equity_df: pd.DataFrame,
        k_used: float | None,
        start_date: date,
        initial_balance: float,
        series_categories: dict[str, tuple[str, tuple[str, ...]]] | None,
        *,
        risk_free: RiskFreeRates | None = None,
        parking: "_ChunkParking | None" = None,
    ) -> None:
        """
        Prepare to walk a grid.

        Args:
            source (_GridSource): The grid.
            trades (list[BacktestTrade]): The page's trades (the primary
                scenario's).
            equity_df (pd.DataFrame): Their curve, whose dates are the page's
                axis.
            k_used (float | None): The k the page's trades were sized at —
                the primary chunk's Kelly scatter is priced at it.
            start_date (date): The backtest's start date.
            initial_balance (float): Starting balance in dollars.
            series_categories (dict | None): The series-category map.
            risk_free (RiskFreeRates | None): Keyword-only. The rates every
                view's Sharpe and Sortino subtracts. None (default)
                subtracts nothing. One rate serves the whole page, so the
                chunk dedup (_list_key) needs none in its key.
            parking (_ChunkParking | None): Keyword-only. The build's parking
                folder: every chunk past the page's own (chunk 0) is written
                there as it is packed, and memory keeps a _ParkedChunk in
                its place. None (default) keeps every chunk in memory.
        """
        self.trades, self.equity_df, self.k_used = trades, equity_df, k_used
        self.start_date, self.initial_balance = start_date, initial_balance
        self.series_categories = series_categories
        # Kept across reset(): neither depends on the grid walked
        self.risk_free = risk_free
        self.parking = parking
        self.axis = pd.DatetimeIndex(pd.to_datetime(list(equity_df["date"])))
        self.reset(source)

    def reset(self, source: _GridSource) -> None:
        """
        Start again for a grid: its labels, an empty grid, no chunk.

        Every grid starts empty (all None) on the grid's axes: the tier-on
        grid, the tier-off one, the Rebalance, movement and "Rebalance
        until" ones, and, per other "Skip if closing within" choice in
        source.close_attached, grids_close[choice] for its tier-on cells and,
        on a grid with the tier-floors-off view, grids_close_off[choice] for
        its binding bands' tier-off cells.

        Args:
            source (_GridSource): The grid about to be walked.
        """
        self.source = source
        self.categories, self.subcats = _filter_labels(source, self.trades,
                                                       self.series_categories)
        self.cat_index = {c: i for i, c in enumerate(self.categories)}
        self.sub_index = {pair: i for i, pair in enumerate(self.subcats)}
        self.heads = _StringTable()
        self.chunks: list[str | _ParkedChunk | None] = []
        self.seen: dict[str, int] = {}
        self.grid = [[[None] * len(source.caps) for _ in source.ks] for _ in source.bands]
        self.grid_off = (None if source.tier_binds is None else
                         [[[None] * len(source.caps) for _ in source.ks]
                          for _ in source.bands])
        # The Rebalance grids, by Tier floors setting (off or not): none
        # without the view, and no tier-off one without that half
        self.grids_rebalance: dict[bool, list] = (
            {} if source.rebalance_cell is None else
            {off: [[[None] * len(source.caps) for _ in source.ks] for _ in source.bands]
             for off in (False, True) if not off or source.rebalance_off_cell is not None})
        # Each Rebalance cell's chunk id at every minimum price movement, under
        # the same keys: a cell stays None until its minimums are read. Empty
        # on a grid that carries no minimum
        self.grids_move: dict[bool, list] = (
            {} if source.move_cell is None else
            {key: [[[None] * len(source.caps) for _ in source.ks] for _ in source.bands]
             for key in self.grids_rebalance})
        # ... and at every "Rebalance until" choice and minimum: empty on a grid
        # that carries no choice
        self.grids_maturity: dict[bool, list] = (
            {} if source.maturity_cell is None else
            {key: [[[None] * len(source.caps) for _ in source.ks] for _ in source.bands]
             for key in self.grids_rebalance})
        # Each other "Skip if closing within" choice's grids: one per choice
        # the walk will read, tier on, and the tier-off ones only on a grid
        # with the tier-floors-off view
        self.grids_close: dict[int, list] = {
            days: [[[None] * len(source.caps) for _ in source.ks] for _ in source.bands]
            for days in source.close_attached}
        self.grids_close_off: dict[int, list] = (
            {} if source.tier_binds is None else
            {days: [[[None] * len(source.caps) for _ in source.ks] for _ in source.bands]
             for days in source.close_attached if (days, True) in source.close_sweeps})
        self.primary_views: dict | None = None
        self.failed = False
        # (phase, band, k) of the cell whose list keys are memoised: a cell's
        # caps at or above its sharing floor share one trade list, so its key is
        # computed once. The phase ("on", "off", "rebalance" or
        # "rebalance_off") is part of it: another phase's lists are new
        # objects, whose ids may reuse those of the cell walked last. Each
        # minimum price movement of a Rebalance cell has a phase of its own
        # ("move<i>", or "move<i>_off"), since one minimum's lists are gone
        # before the next minimum's are made; so has each "Rebalance until"
        # choice at each minimum ("maturity<days>_<place>", or with "_off"),
        # and each other "Skip if closing within" choice under each Tier
        # floors setting ("close<days>", or "close<days>_off")
        self._cell: tuple[str, int, int] | None = None
        self._keys: dict[tuple[int, float | None], str] = {}
        # (chunks, row heads) held when the first off cell was packed, so
        # reset_off can drop exactly what the off cells added
        self._off_mark: tuple[int, int] | None = None
        # The same for the first Rebalance cell, for reset_rebalance
        self._rebalance_mark: tuple[int, int] | None = None
        # ... and for the first minimum price movement packed, for reset_move
        self._move_mark: tuple[int, int] | None = None
        # ... and for the first "Rebalance until" choice packed, for reset_maturity
        self._maturity_mark: tuple[int, int] | None = None
        # ... and, per other "Skip if closing within" choice, its first chunk
        # packed, for reset_close
        self._close_marks: dict[int, tuple[int, int]] = {}
        # One item per packed list whose tags the page cannot combine into a
        # mix (_list_payload's mix_gaps): generate_dashboard says so once
        self.mix_gaps: list = []

    def reset_off(self, source: _GridSource) -> None:
        """
        Drop every tier-floors-off chunk and grid entry (the walk re-reads the off cells).

        Every chunk and row head packed since the first off cell is dropped
        (with its dedup key), so the page ships none an off cell walked
        again from another source no longer needs; the tier-on chunks — ids
        before that mark — and grid are kept, as are the labels.

        Args:
            source (_GridSource): The grid whose off cells are walked next
                (the same axes).
        """
        self.source = source
        if self._off_mark is not None and not self.failed:
            n_chunks, n_heads = self._off_mark
            del self.chunks[n_chunks:]
            self.seen = {key: cid for key, cid in self.seen.items() if cid < n_chunks}
            self.heads.truncate(n_heads)
        self._off_mark = None
        self.grid_off = (None if source.tier_binds is None else
                         [[[None] * len(source.caps) for _ in source.ks]
                          for _ in source.bands])
        self._cell, self._keys = None, {}

    def _key(self, bi: int, ki: int, k: float | None, listed: list, *,
             phase: str = "on") -> str:
        """
        The chunk key of one list, memoised within the cell being walked.

        Args:
            bi (int): Band index.
            ki (int): k index.
            k (float | None): The k the list is priced at.
            listed (list): The trade list.
            phase (str): Keyword-only. Which kind of cell it is: "on" (a
                tier-on cell), "off" (tier floors off), "rebalance" (held
                pairs rebalanced), "rebalance_off" (both), a Rebalance
                cell at one minimum price movement ("move<i>", or
                "move<i>_off") or at one "Rebalance until" choice and minimum
                ("maturity<days>_<place>", or with "_off"), or a cell of
                another "Skip if closing within" choice ("close<days>", or
                "close<days>_off" with the tier floors off); each is a
                separate memo from the others' cell of the same band and k.
                "on" (default).

        Returns:
            str: _list_key(k, listed).
        """
        if self._cell != (phase, bi, ki):
            self._cell, self._keys = (phase, bi, ki), {}
        # By object: the cell holds its lists alive, and k is one per cell
        # except at the primary scenario, whose list is the page's own
        memo = (id(listed), k)
        if memo not in self._keys:
            self._keys[memo] = _list_key(k, listed)
        return self._keys[memo]

    def __call__(self, bi: int, ki: int, ci: int, pops: dict) -> None:
        """
        Build (or share) the chunk of one scenario's "all" point.

        Args:
            bi (int): Band index.
            ki (int): k index.
            ci (int): Cap index.
            pops (dict): Population -> SweepPoint; a scenario with no "all"
                point stays a null grid cell.
        """
        point = pops.get(_ALL_VIEW)
        if point is None or self.failed:
            return
        try:
            primary = (bi, ki, ci) == self.source.primary
            # The page's own trades and curve at the primary scenario: every
            # section below renders from those objects, and the chunk must
            # match them
            listed, curve = ((self.trades, self.equity_df) if primary
                             else (point.trades, point.equity_df))
            k = self.k_used if primary else self.source.ks[ki]
            self.grid[bi][ki][ci] = self._chunk(bi, ki, k, listed, curve, primary)
        except Exception:
            self._fail()

    def off(self, bi: int, ki: int, ci: int, pops: dict) -> None:
        """
        Build (or share) the chunk of one tier-floors-off scenario's "all" point.

        Args:
            bi (int): Band index (a band the tiers bind at).
            ki (int): k index.
            ci (int): Cap index.
            pops (dict): Population -> SweepPoint; a scenario with no "all"
                point stays a null cell of grid_off.
        """
        point = pops.get(_ALL_VIEW)
        if point is None or self.failed or self.grid_off is None:
            return
        if self._off_mark is None:
            self._off_mark = (len(self.chunks), len(self.heads.items))
        try:
            # Its own run, priced at the cell's k: never the page's trades
            self.grid_off[bi][ki][ci] = self._chunk(bi, ki, self.source.ks[ki], point.trades,
                                                    point.equity_df, False, phase="off")
        except Exception:
            self._fail()

    def off_grid(self) -> list | None:
        """
        The tier-floors-off grid, every non-binding band's row its tier-on row.

        Returns:
            list | None: [band][k][cap] -> chunk id or None: a binding band's
                own off chunks (None where the family has no point — a size
                cap other than the run's own when the grid could not read the
                tier-floors-off size-cap sweep, or a cell a ragged family
                lacks), every other band's the tier-on grid's ids — its off
                view IS its run; None when the grid has no family (or a chunk
                failed).
        """
        if self.grid_off is None or self.failed:
            return None
        return [[list(row) for row in (self.grid_off[bi] if binds else self.grid[bi])]
                for bi, binds in enumerate(self.source.tier_binds)]

    def rebalance(self, bi: int, ki: int, ci: int, pops: dict, *, off: bool = False) -> None:
        """
        Build (or share) the chunk of one Rebalance scenario's "all" point.

        Its own run, priced at the cell's k (never the page's trades); it
        shares a chunk with any scenario that traded an equal list at an
        equal k, so a cell in which no pair was topped up or sold down costs
        one grid entry.

        Args:
            bi (int): Band index.
            ki (int): k index.
            ci (int): Cap index.
            pops (dict): Population -> SweepPoint; a scenario with no "all"
                point stays a null cell of its grid.
            off (bool): Keyword-only. Whether the cell is a binding band's
                with the tier floors off. False (default).
        """
        point = pops.get(_ALL_VIEW)
        grid = self.grids_rebalance.get(off)
        if point is None or self.failed or grid is None:
            return
        if self._rebalance_mark is None:
            self._rebalance_mark = (len(self.chunks), len(self.heads.items))
        try:
            grid[bi][ki][ci] = self._chunk(bi, ki, self.source.ks[ki], point.trades,
                                           point.equity_df, False,
                                           phase="rebalance_off" if off else "rebalance")
        except Exception:
            self._fail()

    def _drop_since(self, *marks: tuple[int, int] | None) -> None:
        """
        Drop every chunk and row head packed since the earliest of some marks, and forget the memoised keys.

        Args:
            *marks (tuple[int, int] | None): (chunks, row heads) as they
                stood when a kind of cell first packed a chunk, or None for a
                kind that packed none, in the order the walk packs those
                kinds: the first one set is the earliest. Nothing is dropped
                when none is set, or once a chunk has failed (the visitor
                then keeps nothing anyway).
        """
        mark = next((m for m in marks if m is not None), None)
        if mark is not None and not self.failed:
            n_chunks, n_heads = mark
            del self.chunks[n_chunks:]
            self.seen = {key: cid for key, cid in self.seen.items() if cid < n_chunks}
            self.heads.truncate(n_heads)
        self._cell, self._keys = None, {}

    def reset_rebalance(self, source: _GridSource) -> None:
        """
        Drop every Rebalance chunk and grid.

        Every chunk and row head packed since the first Rebalance cell is
        dropped (with its dedup key); those cells are walked after every
        other kind but their own minimum price movements and "Rebalance
        until" choices, which go with them (their chunks come later still,
        and their grids are dropped too), so the chunks before that mark and
        every other grid are kept, as are the labels.

        Args:
            source (_GridSource): The grid walked from here on (without the
                family).
        """
        self.source = source
        # The Rebalance cells are packed before their minimum price movements,
        # and those before the "Rebalance until" choices, so the earliest mark
        # set covers all three
        self._drop_since(self._rebalance_mark, self._move_mark, self._maturity_mark)
        self._rebalance_mark = self._move_mark = self._maturity_mark = None
        self.grids_rebalance, self.grids_move, self.grids_maturity = {}, {}, {}

    def rebalance_grid(self) -> list | None:
        """
        The Rebalance grid with the tier floors on.

        Returns:
            list | None: [band][k][cap] -> chunk id or None; None when the
                grid has no Rebalance view, none of its cells were simulated
                (an all-empty grid is never shown as a view) or a chunk
                failed.
        """
        grid = self.grids_rebalance.get(False)
        if grid is None or self.failed:
            return None
        if all(cid is None for band in grid for row in band for cid in row):
            return None
        return grid

    def rebalance_off_grid(self) -> list | None:
        """
        The Rebalance grid with the tier floors off.

        A binding band's row is its own tier-floors-off chunks (None where
        the family has no point, or when the grid has no tier-off half),
        every other band's its tier-on row — its off view IS its run, as
        off_grid() has it.

        Returns:
            list | None: [band][k][cap] -> chunk id or None; None without the
                tier-on Rebalance view or without a tier-floors-off view to
                pair it with.
        """
        on = self.rebalance_grid()
        if on is None or self.source.tier_binds is None:
            return None
        own = self.grids_rebalance.get(True)
        blank = [[None] * len(self.source.caps) for _ in self.source.ks]
        return [[list(row) for row in ((own[bi] if own is not None else blank)
                                       if binds else on[bi])]
                for bi, binds in enumerate(self.source.tier_binds)]

    def move(self, bi: int, ki: int, ci: int, mi: int, entry: SweepPoint | SameMove, *,
             off: bool = False) -> None:
        """
        Keep one minimum price movement of one Rebalance scenario: its own chunk, or the chunk of the run it repeats.

        A run simulated at the minimum is packed like any scenario (priced
        at the cell's k, sharing a chunk with any equal list at an equal k).
        A SameMove is a run the page already has, so its chunk id is copied
        and nothing is packed: the Rebalance cell's own for SameMove(None),
        or the id this cell stored at the smaller minimum it names.

        Args:
            bi (int): Band index.
            ki (int): k index.
            ci (int): Cap index.
            mi (int): The minimum's index in source.moves.
            entry (SweepPoint | SameMove): The "all" point of the run
                rebalancing only after that move, or the run it repeats.
            off (bool): Keyword-only. Whether the cell is a binding band's
                with the tier floors off. False (default).

        Raises:
            ValueError: If a SameMove names a minimum the grid does not
                carry (never from backtester.RebalanceSweep.move_grid). The
                walk reads it as a cell that cannot be read.
        """
        grid = self.grids_move.get(off)
        if self.failed or grid is None:
            return
        cell = grid[bi][ki][ci]
        if cell is None:
            cell = grid[bi][ki][ci] = [None] * len(self.source.moves)
        if isinstance(entry, SameMove):
            # The run with no minimum is the Rebalance cell itself
            cell[mi] = (self.grids_rebalance[off][bi][ki][ci] if entry.min_move is None
                        else cell[self.source.moves.index(entry.min_move)])
            return
        if self._move_mark is None:
            self._move_mark = (len(self.chunks), len(self.heads.items))
        try:
            # The minimum is part of the phase, so a key memoised for another
            # minimum's list (an object since freed) is never read for this one
            phase = f"move{mi}" + ("_off" if off else "")
            cell[mi] = self._chunk(bi, ki, self.source.ks[ki], entry.trades,
                                   entry.equity_df, False, phase=phase)
        except Exception:
            self._fail()

    def reset_move(self, source: _GridSource) -> None:
        """
        Drop every minimum-price-movement chunk and grid.

        Every chunk and row head packed since the first minimum price
        movement is dropped (with its dedup key). Only the "Rebalance until"
        choices, which start from those runs, are packed after them, and
        their chunks and grids go too; every chunk before that mark and
        every other grid — the Rebalance ones included — are kept, as are
        the labels.

        Args:
            source (_GridSource): The grid walked from here on (without the
                minimums or the choices).
        """
        self.source = source
        self._drop_since(self._move_mark, self._maturity_mark)
        self._move_mark = self._maturity_mark = None
        self.grids_move, self.grids_maturity = {}, {}

    @staticmethod
    def _move_ids(cell: list | None, own: int | None) -> list | None:
        """
        One scenario's chunk ids at every minimum price movement, as the page reads them.

        Args:
            cell (list | None): The ids move() stored, one per minimum; None
                for a cell whose minimums were never read.
            own (int | None): The chunk id of the same scenario's Rebalance
                cell.

        Returns:
            list | None: None when the minimums were never read, or every
                one of them shows the Rebalance cell's own chunk (the page
                then reads that cell at any minimum); else a copy of the ids.
        """
        if cell is None or all(cid == own for cid in cell):
            return None
        return list(cell)

    def move_grid(self) -> list | None:
        """
        The minimum-price-movement grid with the tier floors on.

        Returns:
            list | None: [band][k][cap] -> None where every minimum shows
                the Rebalance cell itself (or the cell was never read), else
                one chunk id per minimum of source.moves. A grid of nothing
                but None is still a view: no minimum changed any run. None
                when the grid carries no minimum, their cells could not be
                read, a chunk failed, or there is no Rebalance grid to read
                them beside.
        """
        on = self.rebalance_grid()
        grid = self.grids_move.get(False)
        if on is None or grid is None:
            return None
        return [[[self._move_ids(cell, own) for cell, own in zip(cells, owns, strict=True)]
                 for cells, owns in zip(band, own_band, strict=True)]
                for band, own_band in zip(grid, on, strict=True)]

    def move_off_grid(self) -> list | None:
        """
        The minimum-price-movement grid with the tier floors off.

        A binding band's row is its own tier-floors-off cells (None where
        the grid has no tier-off half), every other band's its tier-on row —
        its off view IS its run, as rebalance_off_grid() has it.

        Returns:
            list | None: [band][k][cap] -> None or one chunk id per minimum,
                as move_grid() gives them; None without the tier-on grid or
                without a tier-floors-off view to pair it with.
        """
        on = self.move_grid()
        if on is None or self.source.tier_binds is None:
            return None
        own, own_rebalance = self.grids_move.get(True), self.grids_rebalance.get(True)
        blank = [[None] * len(self.source.caps) for _ in self.source.ks]
        rows = []
        for bi, binds in enumerate(self.source.tier_binds):
            if not binds:
                rows.append(on[bi])
            elif own is None or own_rebalance is None:
                rows.append([list(row) for row in blank])
            else:
                rows.append([[self._move_ids(cell, cid)
                              for cell, cid in zip(cells, cids, strict=True)]
                             for cells, cids in zip(own[bi], own_rebalance[bi], strict=True)])
        return rows

    def maturity(self, bi: int, ki: int, ci: int, di: int, mi: int,
                 entry: SweepPoint | SameMaturity, *, off: bool = False) -> None:
        """
        Keep one "Rebalance until" choice of one Rebalance scenario at one minimum: its own chunk, or the chunk of the run it repeats.

        A run simulated there is packed like any scenario (priced at the
        cell's k, sharing a chunk with any equal list at an equal k). A
        SameMaturity is a run the page already has, so its chunk id is
        copied and nothing is packed: for SameMaturity(m, None), a run at
        "maturity", the movement view's chunk at minimum m — the Rebalance
        cell's own for m None, and also where that cell's minimums were
        never read; for SameMaturity(m, d), the id this cell stored for
        choice d at minimum m.

        Args:
            bi (int): Band index.
            ki (int): k index.
            ci (int): Cap index.
            di (int): The choice's index in source.maturity_days.
            mi (int): The minimum's place: 0 for no minimum, i + 1 for
                source.moves[i].
            entry (SweepPoint | SameMaturity): The "all" point of the run
                rebalancing only with at least that many days left (and
                after that move), or the run it repeats.
            off (bool): Keyword-only. Whether the cell is a binding band's
                with the tier floors off. False (default).

        Raises:
            ValueError: If a SameMaturity names a choice or a minimum the
                grid does not carry, or a run this cell has not stored yet
                (never from backtester.RebalanceSweep.maturity_grid). The
                walk reads it as a cell that cannot be read.
        """
        grid = self.grids_maturity.get(off)
        if self.failed or grid is None:
            return
        cell = grid[bi][ki][ci]
        if cell is None:
            cell = grid[bi][ki][ci] = [[None] * (1 + len(self.source.moves))
                                       for _ in self.source.maturity_days]
        if isinstance(entry, SameMaturity):
            place = (0 if entry.min_move is None
                     else self.source.moves.index(entry.min_move) + 1)
            if entry.min_days is None:
                # A run at "maturity": the Rebalance cell, or its minimum's run
                moved = self.grids_move.get(off)
                at = None if (moved is None or place == 0) else moved[bi][ki][ci]
                named = (self.grids_rebalance[off][bi][ki][ci] if at is None
                         else at[place - 1])
            else:
                named = cell[self.source.maturity_days.index(entry.min_days)][place]
            if named is None:
                raise ValueError(f"a repeat of the run at {entry.min_days!r} day(s) and minimum "
                                 f"{entry.min_move!r}, which this cell has no chunk for")
            cell[di][mi] = named
            return
        if self._maturity_mark is None:
            self._maturity_mark = (len(self.chunks), len(self.heads.items))
        try:
            # The choice and the minimum are part of the phase, so a key memoised
            # for another step's list (an object since freed) is never read here
            phase = (f"maturity{self.source.maturity_days[di]}_{mi}"
                     + ("_off" if off else ""))
            cell[di][mi] = self._chunk(bi, ki, self.source.ks[ki], entry.trades,
                                       entry.equity_df, False, phase=phase)
        except Exception:
            self._fail()

    def reset_maturity(self, source: _GridSource) -> None:
        """
        Drop every "Rebalance until" chunk and grid.

        Every chunk and row head packed since the first "Rebalance until"
        choice is dropped (with its dedup key). The walk packs nothing after
        those cells before it calls this (the other "Skip if closing within"
        choices come later), so every chunk before that mark and every other
        grid — the Rebalance and minimum-price-movement ones included — are
        kept, as are the labels.

        Args:
            source (_GridSource): The grid walked from here on (without the
                choices).
        """
        self.source = source
        self._drop_since(self._maturity_mark)
        self._maturity_mark = None
        self.grids_maturity = {}

    @staticmethod
    def _maturity_ids(cell: list | None, own: int | None, moved: list | None) -> list | None:
        """
        One scenario's chunk ids at every "Rebalance until" choice and minimum, as the page reads them.

        Args:
            cell (list | None): The ids maturity() stored, [choice][minimum
                place]; None for a cell whose choices were never read.
            own (int | None): The chunk id of the same scenario's Rebalance
                cell.
            moved (list | None): The ids move() stored for the same
                scenario, one per minimum; None where there are none (no
                minimum, or never read: every minimum then shows `own`).

        Returns:
            list | None: None when the choices were never read, or every
                choice at every minimum shows the movement view's chunk at
                that minimum (the page then reads that one); else a copy of
                the ids.
        """
        if cell is None:
            return None
        # What "maturity" shows at each minimum place: the Rebalance cell, then
        # each minimum's run
        shown = [own, *(moved if moved is not None else [own] * (len(cell[0]) - 1))]
        if all(cid == shown[place] for row in cell for place, cid in enumerate(row)):
            return None
        return [list(row) for row in cell]

    def _maturity_rows(self, off: bool, bi: int) -> list:
        """
        One band's "Rebalance until" cells under one Tier floors setting, as the page reads them.

        Args:
            off (bool): Whether to read the tier-floors-off grids.
            bi (int): Band index.

        Returns:
            list: [k][cap] -> None or [choice][minimum place] -> chunk id
                (_maturity_ids); every cell None when that setting has no
                grids.
        """
        own, rebalanced = self.grids_maturity.get(off), self.grids_rebalance.get(off)
        if own is None or rebalanced is None:
            return [[None] * len(self.source.caps) for _ in self.source.ks]
        moved = self.grids_move.get(off)
        return [[self._maturity_ids(cell, cid, None if moved is None else moved[bi][ki][ci])
                 for ci, (cell, cid) in enumerate(zip(cells, cids, strict=True))]
                for ki, (cells, cids) in enumerate(zip(own[bi], rebalanced[bi], strict=True))]

    def maturity_grid(self) -> list | None:
        """
        The "Rebalance until" grid with the tier floors on.

        Returns:
            list | None: [band][k][cap] -> None where every choice at every
                minimum shows the movement view's chunk (or the cell was
                never read), else [choice index][0 for no minimum, i + 1 for
                source.moves[i]] -> chunk id. A grid of nothing but None is
                still a view: no choice changed any run. None when the grid
                carries no choice, a chunk failed, or there is no Rebalance
                grid to read it beside.
        """
        if self.rebalance_grid() is None or self.grids_maturity.get(False) is None:
            return None
        return [self._maturity_rows(False, bi) for bi in range(len(self.source.bands))]

    def maturity_off_grid(self) -> list | None:
        """
        The "Rebalance until" grid with the tier floors off.

        A binding band's row is its own tier-floors-off cells (None where
        the grid has no tier-off half), every other band's its tier-on row —
        its off view IS its run, as move_off_grid() has it.

        Returns:
            list | None: [band][k][cap] -> None or [choice][minimum place]
                -> chunk id, as maturity_grid() gives them; None without the
                tier-on grid or without a tier-floors-off view to pair it
                with.
        """
        on = self.maturity_grid()
        if on is None or self.source.tier_binds is None:
            return None
        return [self._maturity_rows(True, bi) if binds else on[bi]
                for bi, binds in enumerate(self.source.tier_binds)]

    def close(self, days: int, bi: int, ki: int, ci: int, pops: dict, *,
              off: bool = False) -> None:
        """
        Build (or share) the chunk of one scenario's "all" point at another "Skip if closing within" choice.

        Its own run, over the entries that choice lets in, priced at the
        cell's k (never the page's trades); it shares a chunk with any
        scenario, of any phase or choice, that traded an equal list at an
        equal k. The choice's mark is set at its first chunk, so
        reset_close() can drop exactly what it packed.

        Args:
            days (int): The choice, in whole days (0 for off).
            bi (int): Band index.
            ki (int): k index.
            ci (int): Cap index.
            pops (dict): Population -> SweepPoint; a scenario with no "all"
                point stays a null cell of the choice's grid.
            off (bool): Keyword-only. Whether the cell is a binding band's
                with the tier floors off. False (default).
        """
        point = pops.get(_ALL_VIEW)
        grid = (self.grids_close_off if off else self.grids_close).get(days)
        if point is None or self.failed or grid is None:
            return
        if days not in self._close_marks:
            self._close_marks[days] = (len(self.chunks), len(self.heads.items))
        try:
            # The choice and the Tier floors setting are part of the phase, so a
            # key memoised for another choice's list (an object since freed,
            # whose id a new list may reuse) is never read for this one
            phase = f"close{days}" + ("_off" if off else "")
            grid[bi][ki][ci] = self._chunk(bi, ki, self.source.ks[ki], point.trades,
                                           point.equity_df, False, phase=phase)
        except Exception:
            self._fail()

    def reset_close(self, source: _GridSource, days: int) -> None:
        """
        Drop one "Skip if closing within" choice's chunks and grids.

        Every chunk and row head packed since the choice's first chunk is
        dropped (with its dedup key). The walk reads the choices one after
        another and drops a choice right after reading it, before the next
        is read, and nothing is packed after the choices, so what follows
        that mark is that choice's chunks alone: every earlier choice's
        chunks and every other chunk, grid and label are kept.

        Args:
            source (_GridSource): The grid walked from here on (without the
                choice).
            days (int): The choice, in whole days (0 for off).
        """
        self.source = source
        self._drop_since(self._close_marks.pop(days, None))
        self.grids_close.pop(days, None)
        self.grids_close_off.pop(days, None)

    def _close_grid(self, days: int) -> list | None:
        """
        One "Skip if closing within" choice's tier-on grid, when the page has a view of it.

        Args:
            days (int): The choice, in whole days (0 for off).

        Returns:
            list | None: [band][k][cap] -> chunk id or None; None when the
                choice has no grid (never attached, or dropped because the
                walk could not read it to the end), when none of its cells
                was simulated (a grid of nothing but None is never shown as a
                view: the family simulates every cell it holds, so such a
                grid says only that nothing could be read), or when a chunk
                failed.
        """
        grid = self.grids_close.get(days)
        if grid is None or self.failed:
            return None
        if all(cid is None for band in grid for row in band for cid in row):
            return None
        return grid

    def close_grids(self) -> list:
        """
        Every other "Skip if closing within" choice's tier-on grid, in the grid's order.

        Returns:
            list: One entry per choice of source.close_days (ascending):
                None for a choice with no view (_close_grid), else its
                [band][k][cap] -> chunk id or None. Empty when the grid
                carries no choice.
        """
        return [self._close_grid(days) for days in self.source.close_days]

    def close_off_grids(self) -> list | None:
        """
        Every other "Skip if closing within" choice's grid with the tier floors off.

        A binding band's row is the choice's own tier-floors-off chunks (None
        where it has no point), every other band's that same choice's
        tier-on row — its off view IS its run, as off_grid() has it.

        Returns:
            list | None: One entry per choice of source.close_days: None for
                a choice with no tier-on view, else [band][k][cap] -> chunk
                id or None. None when the grid has no tier-floors-off view.
        """
        if self.source.tier_binds is None:
            return None
        blank = [[None] * len(self.source.caps) for _ in self.source.ks]
        out = []
        for days in self.source.close_days:
            on = self._close_grid(days)
            if on is None:
                out.append(None)
                continue
            own = self.grids_close_off.get(days)
            out.append([[list(row) for row in ((own[bi] if own is not None else blank)
                                               if binds else on[bi])]
                        for bi, binds in enumerate(self.source.tier_binds)])
        return out

    def _chunk(self, bi: int, ki: int, k: float | None, listed: list,
               curve: pd.DataFrame, primary: bool, *, phase: str = "on") -> int:
        """
        The id of the chunk holding one list priced at k, packing it if new.

        A new chunk past the page's own (chunk 0) is parked on disk at once
        when the visitor has a parking folder, and its _ParkedChunk is what
        the list of chunks holds.

        Args:
            bi (int): Band index.
            ki (int): k index.
            k (float | None): The k the list's Kelly scatter is priced at.
            listed (list): The trade list.
            curve (pd.DataFrame): Its equity curve.
            primary (bool): Whether this is the primary scenario (its views'
                counts are kept for the bar's options).
            phase (str): Keyword-only. Which kind of cell it is (_key's
                memo). "on" (default).

        Returns:
            int: The chunk id — an existing one when an equal list at an
                equal k was packed before.

        Raises:
            _ChunkParkError: If the chunk cannot be parked (it passes every
                handler of Exception on the walk's way out).
        """
        key = self._key(bi, ki, k, listed, phase=phase)
        if key not in self.seen:
            strings = _StringTable()
            lst = _list_payload(listed, curve, self.axis, self.start_date,
                                self.initial_balance, self.series_categories, k,
                                self.cat_index, self.sub_index, strings, heads=self.heads,
                                risk_free=self.risk_free, mix_gaps=self.mix_gaps)
            cid = len(self.chunks)
            element_id = f"dash-chunk-{cid}"
            element = _packed_json_script(element_id, {"list": lst, "strings": strings.items})
            if self.parking is not None and cid >= _PAGE_CHUNKS:
                # On disk at once, as the file it will become: memory keeps
                # only its placeholder
                element = self.parking.park(cid, element_id, element)
            self.chunks.append(element)
            if primary:
                self.primary_views = {view_key: {"n": view["n"]}
                                      for view_key, view in lst["views"].items()}
            self.seen[key] = cid
        return self.seen[key]

    def _fail(self) -> None:
        """
        Give up on the bar: one WARNING, and every chunk dropped.

        The files of chunks already parked are left in the parking folder,
        which generate_dashboard removes with them.
        """
        logging.warning("A page-wide filter chunk could not be built; the dashboard "
                        "is written without the bar", exc_info=True)
        self.failed, self.chunks, self.seen = True, [], {}


def _build_filter_grid(
    source: _GridSource,
    trades: list[BacktestTrade],
    equity_df: pd.DataFrame,
    k_used: float | None,
    start_date: date,
    initial_balance: float,
    series_categories: dict[str, tuple[str, tuple[str, ...]]] | None,
    *,
    pooled_k: float | None = None,
    explorer: _ExplorerVisitor | None = None,
    risk_free: RiskFreeRates | None = None,
    parking: "_ChunkParking | None" = None,
) -> tuple[_GridSource, _ChunkVisitor, _KdVisitor]:
    """
    Walk the page's grid once with the page's visitors.

    Args:
        source (_GridSource): The grid (_grid_source).
        trades (list[BacktestTrade]): The page's trades.
        equity_df (pd.DataFrame): Their curve — the page's axis.
        k_used (float | None): The k the page's trades were sized at.
        start_date (date): The backtest's start date.
        initial_balance (float): Starting balance in dollars.
        series_categories (dict | None): The series-category map.
        pooled_k (float | None): Keyword-only. The pooled empirical k-hat the
            interval-discount section compares every k with (_pooled_k);
            None (default) leaves that section's k-hat − k "—".
        explorer (_ExplorerVisitor | None): Keyword-only. The scenario
            explorer's visitor, walked with the others (its data is read off
            it afterwards, _ExplorerVisitor.payload); None (default) walks
            without one.
        risk_free (RiskFreeRates | None): Keyword-only. The rates the chunk
            and interval-discount visitors' Sharpe and Sortino subtract (the
            explorer's visitor carries its own). None (default) subtracts
            nothing.
        parking (_ChunkParking | None): Keyword-only. The build's parking
            folder, handed to the chunk visitor: every chunk past the page's
            own is written there as the walk packs it, and memory keeps only
            a placeholder (_ParkedChunk). None (default) keeps every chunk in
            memory.

    Returns:
        tuple[_GridSource, _ChunkVisitor, _KdVisitor]: The grid
            actually walked (the source, or its eager fallback) and the two
            filter visitors — one walk, so a size-cap sweep's cells are
            simulated once for both of them and for the explorer's.

    Raises:
        _ChunkParkError: If a chunk cannot be parked; the walk stops there.
    """
    chunks = _ChunkVisitor(source, trades, equity_df, k_used, start_date, initial_balance,
                           series_categories, risk_free=risk_free, parking=parking)
    kd = _KdVisitor(source, chunks.axis, pooled_k, risk_free=risk_free)
    axis_end = chunks.axis[-1] if len(chunks.axis) else None
    visitors = [chunks, kd] + ([] if explorer is None else [explorer])
    walked = _walk_grid(source, visitors, axis_end)
    return walked, chunks, kd


# ─── The Sell select: every sell level of every scenario ──────────────────────
#
# The bar's Sell choice is "no selling" (the scenario as walked) or one of the
# sell family's levels (backtester.SellSweep): sell a whole position once it
# has held that share of its potential profit for TAKE_PROFIT_HOLD_DAYS days in
# a row — and, by the Min. days to maturity choice, only while at least that
# many days remain before its last market stops trading. It covers every
# scenario the bar shows with Rebalance no (the bar sets Sell to "no selling"
# and shuts it while Rebalance is yes). Its cells are simulated after the walk, in worker
# processes (_build_sell_grid: one task per spread band and Tier floors
# setting), and each new trade list is written as a chunk file in the build's
# folder beside the page, which the page's script loads through a <script src>
# element when a reader chooses it. Each task's chunk ids go in one packed
# block of the page ("dash-sell-<i>"), inflated only when a level is first
# chosen at that band.

# The Sell select's value for "no selling" (every other option's value is the
# level's index in the base block's sell_levels)
_SELL_NONE = "none"

# The file a build folder holds while its build is still being written
# (DASHBOARD_BUILD_STALE_SECONDS), and the lock every build takes to replace
# the page and delete the folders of earlier builds
_BUILD_WRITING = ".writing"
_BUILD_LOCK = ".lock"

# How many chunks the page itself holds whenever its build has a folder of
# chunk files: the run's own scenario's, chunk 0. Every later chunk is a file
_PAGE_CHUNKS = 1

# The start of a parking folder's name (_ChunkParking: where a build's chunks
# wait on disk while the walk packs them). A build folder's name starts with
# a digit (_build_name), so the two are never mistaken for each other
_PARKING_PREFIX = ".parking-"
# A whole parking folder name, _PARKING_PREFIX plus a build name; the group is
# the id of the process that made it
_PARKING_NAME = re.compile(re.escape(_PARKING_PREFIX)
                           + r"[0-9]{8}T[0-9]{6}Z-([1-9][0-9]*)-[0-9a-f]+")


@dataclass(frozen=True)
class _SellTask:
    """
    One worker's share of the Sell select: every sell setting of one spread band's cells under one Tier floors setting.

    Picklable as a whole, since it is handed to a worker process: the family is
    narrowed to the one band (backtester.SellSweep.for_band), so a worker
    receives that band's entries alone.

    Attributes:
        index (int): The task's place in the build; results are put back in
            this order, which numbers the sidecar chunks the same way however
            the workers finish.
        band_index (int): The band's index on the page's grid.
        tier_floors (bool): The band's runs as simulated (True) or with the
            deadline-gap tier floors off (False, a band they bind at).
        family: The backtester.SellSweep narrowed to this band.
        cells (frozenset): (k index, cap index) of every cell to cover: the
            cells at this band that the page shows with Rebalance no (its
            non-null chunk ids).
        ks (tuple): The page's k axis.
        caps (tuple): The page's size-cap axis.
        axis (pd.DatetimeIndex): The page's date axis.
        start_date (date): The backtest's start date.
        initial_balance (float): Starting balance in dollars.
        series_categories (dict | None): The series-category map.
        cat_index (dict): Category -> its index among the bar's categories.
        sub_index (dict): (category, tag) -> its index among the bar's tags.
        risk_free (RiskFreeRates | None): The rates every view subtracts.
        inline_keys (frozenset): The list keys (_list_key) of the scenario
            chunks the page already has, in the page or as files: a list with
            one of them is never written again.
        out_dir (Path): The build's folder of chunk files.
        scheduled_run: backtester.SCHEDULED_RUN as the parent reads it.
        hold_days (int): backtester.TAKE_PROFIT_HOLD_DAYS as the parent reads
            it: how many days in a row a position must stay at a level
            before it is sold.
        confirmed_fee_multipliers (frozenset): config.CONFIRMED_FEE_MULTIPLIERS
            as the parent reads it: the series fee multipliers charged as
            listed (config.confirmed_fee_multiplier), so a worker charges each leg's
            fee as the parent would.
        install (bool): Whether the task runs in a worker process of its own,
            which then installs those three bindings first (a spawned process
            imports backtester afresh, from config). False in the parent.
    """
    index: int
    band_index: int
    tier_floors: bool
    family: object
    cells: frozenset
    ks: tuple
    caps: tuple
    axis: pd.DatetimeIndex
    start_date: date
    initial_balance: float
    series_categories: dict | None
    cat_index: dict
    sub_index: dict
    risk_free: RiskFreeRates | None
    inline_keys: frozenset
    out_dir: Path
    scheduled_run: object
    hold_days: int
    confirmed_fee_multipliers: frozenset = frozenset({1.0})
    install: bool = False


@dataclass(frozen=True)
class _SellResult:
    """
    What one task produced, compactly: one row of small numbers per cell, and the list keys they name.

    The parent holds every task's result until the last task finishes, so a
    cell's settings are stored as one array of C ints (array("i")) rather
    than one dict entry per (level, minimum of days, cell).

    Attributes:
        index (int): Its task's index.
        keys (tuple[str, ...]): Every distinct list key (_list_key) the
            task's rows name, in the order the task first met each: the keys
            of the page's own chunks and of the files this task wrote.
        rows (dict): (k index, cap index) of every cell the task covered ->
            an array("i") with one entry per (level, minimum of days), level
            by level and each level's minimums in order (the order of the
            Sell blocks' rows): the index in keys of
            that sell run's list key, or -1 where that setting sells nothing
            (no position of the cell's run without selling reaches the level
            with that many days left, backtester._sale_reach), so it is the
            run without selling, the page's own chunk.
        written (tuple[str, ...]): The keys this task wrote a chunk file for,
            in the order written.
        simulated (int): Cap points the task simulated (CapSweep's counter).
        reused (int): Cap points shared with another cap's simulation rather
            than simulated.
        same (int): Cells that are exactly a run read earlier at the same cap
            (backtester.SameSale), so nothing was simulated for them.
        pruned (int): Cells that are the run without selling.
        mix_gaps (int): The chunk files written whose tags the page cannot
            combine into a mix (_list_payload's mix_gaps).
    """
    index: int
    keys: tuple
    rows: dict
    written: tuple
    simulated: int
    reused: int
    same: int
    pruned: int
    mix_gaps: int = 0


@dataclass(frozen=True)
class _SellGrid:
    """
    The Sell view's data: the packed blocks the page carries, and the index its base block holds.

    The chunk ids of every (sell level, minimum of days) of every scenario
    without adding or trimming are far too many to put in the base block,
    which the page inflates on load. They are split into one packed block per
    task (one spread band under one Tier floors setting), which the page's
    script inflates only when a reader first chooses a level at that band;
    the base block carries only which block holds which band (index).

    Attributes:
        blocks (list[str]): One packed <script> element per task that
            finished, in task order, its id "dash-sell-<i>" for the i-th
            (_packed_json_script). Each holds [k][cap] -> null for a cell
            not covered (the page shows no scenario there), else one entry
            per (level, minimum of days), level by level and each level's
            minimums in order: the chunk id of that sell run, or -1 for the
            scenario's own chunk (it sells nothing: the run without
            selling).
        index (list | None): [Tier floors: 0 on, 1 off][band] -> the number
            of the block holding that band's cells, or None where there is
            none (its task failed, or the page has no such view); with the
            tier floors off, a band they never bind at names its tier-on
            block, since its off view is its tier-on run. None as a whole
            when the page shows no Sell view (no task finished).
        levels (list[dict]): Per level, {"label": the option's text, "phrase":
            what a scenario's summary phrase gains, "value": the level}.
        days (list[dict]): Per minimum of days before maturity, {"label": the
            option's text, "phrase": what the summary phrase gains after the
            level's, "value": the number of days}.
        sidecars (int): The Sell select's chunk files written.
        mix_gaps (int): How many of them hold a list whose tags the page
            cannot combine into a mix (_list_payload's mix_gaps).
    """
    blocks: list
    index: list | None
    levels: list
    days: list
    sidecars: int
    mix_gaps: int = 0


def _sell_option(level: float) -> str:
    """
    Name a sell level as the filter bar's Sell select does.

    Args:
        level (float): A share of potential profit, in (0, 1].

    Returns:
        str: e.g. "sell at 25% of potential profit" (backtester._cap_percent:
            exact, so two levels never read alike).
    """
    return f"sell at {_cap_percent(level)}% of potential profit"


def _sell_phrase(level: float) -> str:
    """
    What a scenario's summary phrase gains at a sell level.

    Args:
        level (float): A share of potential profit, in (0, 1].

    Returns:
        str: e.g. ", selling each position at 25% of its potential profit".
    """
    return f", selling each position at {_cap_percent(level)}% of its potential profit"


def _sell_days_option(days: int) -> str:
    """
    Name a minimum of days before maturity as the filter bar's "Min. days to maturity" select does.

    Args:
        days (int): A whole number of days, at least 1.

    Returns:
        str: "1 day", or e.g. "14 days".
    """
    return f"{days} day" if days == 1 else f"{days} days"


def _sell_days_phrase(days: int) -> str:
    """
    What a scenario's summary phrase gains, after the sell level's, at a minimum of days.

    Args:
        days (int): A whole number of days, at least 1.

    Returns:
        str: e.g. " and at least 3 days before its last market closes".
    """
    return f" and at least {_sell_days_option(days)} before its last market closes"


# What a chunk file holds before and after its packed block (_chunk_file_text)
_CHUNK_FILE_HEAD = 'window.__dashChunk(document.currentScript,"'
_CHUNK_FILE_TAIL = '");\n'


def _chunk_file_text(packed: str) -> str:
    """
    The text of one chunk file: a call that hands its packed block to the page's script.

    Every scenario chunk but the page's first, and every chunk the Sell select
    adds, is a file of this form beside the page (_chunk_file). The page loads
    it through a <script src> element, which a page opened from disk may load
    where fetch() may not; the element that loaded it is
    document.currentScript, which tells the page which chunk arrived.

    Args:
        packed (str): The block, gzip-compressed and base64-encoded (_pack_text):
            its alphabet holds no quote or backslash, so it needs no escaping.

    Returns:
        str: One line of JavaScript.
    """
    return f"{_CHUNK_FILE_HEAD}{packed}{_CHUNK_FILE_TAIL}"


def _chunk_file_packed(text: str) -> str:
    """
    The packed block one chunk file holds: the reverse of _chunk_file_text.

    Used when a chunk parked on disk during the walk (_ChunkParking) has to go
    into the page after all, because the build's folder could not be made.

    Args:
        text (str): A chunk file's whole text.

    Returns:
        str: The block between the call's quotes.

    Raises:
        ValueError: If the text is not one call of _chunk_file_text's form
            (never from a file this build wrote).
    """
    if not (text.startswith(_CHUNK_FILE_HEAD) and text.endswith(_CHUNK_FILE_TAIL)):
        raise ValueError("a parked chunk file does not hold one chunk call")
    return text[len(_CHUNK_FILE_HEAD):-len(_CHUNK_FILE_TAIL)]


def _sell_key_file(out_dir: Path, key: str) -> Path:
    """
    The file a worker writes a new trade list's chunk to, before the parent numbers it.

    Args:
        out_dir (Path): The build's folder of chunk files.
        key (str): The list's key (_list_key).

    Returns:
        Path: <out_dir>/<key>.js.
    """
    return out_dir / f"{key}.js"


def _chunk_file(out_dir: Path, chunk_id: int) -> Path:
    """
    The file a numbered chunk is loaded from (the page's script builds the same name).

    Args:
        out_dir (Path): The build's folder of chunk files.
        chunk_id (int): The chunk's id.

    Returns:
        Path: <out_dir>/chunk-<id>.js.
    """
    return out_dir / f"chunk-{chunk_id}.js"


def _write_sell_chunk(task: _SellTask, key: str, k: float, point: SweepPoint) -> bool:
    """
    Write one sell run's trade list as a chunk file, atomically.

    The chunk holds what a scenario's chunk holds — the list's per-trade arrays
    and every category / category · tag view of it (_list_payload, the mix
    parts included) and its strings — plus its own trade-row heads (a worker
    cannot add to the page's shared table): {"list", "strings", "heads"}.
    Written to a temporary name and renamed, so a file at the key's name is
    always whole; two workers that write one key write the same bytes.

    Args:
        task (_SellTask): The task (the page's axis, labels and rates, and the
            folder).
        key (str): The list's key.
        k (float): The cell's k, which the list's Kelly scatter is priced at.
        point (SweepPoint): The sell run, its curve cut to the page's axis.

    Returns:
        bool: Whether the list's tags can be combined into a mix on the page
            (False when _list_payload had to leave their curves out).
    """
    strings, heads = _StringTable(), _StringTable()
    gaps: list = []
    lst = _list_payload(point.trades, point.equity_df, task.axis, task.start_date,
                        task.initial_balance, task.series_categories, k, task.cat_index,
                        task.sub_index, strings, heads=heads, risk_free=task.risk_free,
                        mix_gaps=gaps)
    text = _chunk_file_text(_pack_text(_strict_json(
        {"list": lst, "strings": strings.items, "heads": heads.items})))
    path = _sell_key_file(task.out_dir, key)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
    return not gaps


def _run_sell_task(task: _SellTask) -> _SellResult:
    """
    Read every (sell level, minimum of days) of one task's cells and write each new trade list's chunk.

    For each k with a cell to cover, the narrowed family's sold_grid
    (backtester.SellSweep, whose runs neither add to held pairs nor trim)
    yields every (level, minimum of days) at every cap of those cells,
    simulating only the runs that differ: per cap, a simulated point, a
    SameSale naming an earlier
    (level, minimum) of the same cap that is exactly the same run, or None
    where the setting sells nothing — the run without selling, so the page
    shows its own chunk there. Each point's curve is cut to the page's axis
    (_cut_to_axis) and keyed (_list_key, once per trade list read at one
    (level, minimum)); a key that is neither among the page's chunks nor
    already written by this task is written (_write_sell_chunk). Each cell's answers go into
    its row (_SellResult.rows) as the key's place in the task's key list, or
    -1 for the run without selling; a SameSale copies the entry its earlier
    setting left in the same row, so it needs no simulation and no file.
    Only one (level, minimum)'s points are alive at a time: each yield's are
    dropped before the next is read.

    Runs in a worker process (task.install True: the parent's
    SCHEDULED_RUN, TAKE_PROFIT_HOLD_DAYS and config.CONFIRMED_FEE_MULTIPLIERS
    are installed first) or in the parent itself.

    Args:
        task (_SellTask): The task.

    Returns:
        _SellResult: Every covered cell's row and the keys the rows name, the
            keys written, and the simulation counts.

    Raises:
        Exception: Whatever a simulation or a write raised; the parent logs it
            and leaves the task's cells uncovered.
    """
    if task.install:
        # A spawned process imported backtester afresh: checkpoint and sell as
        # the parent does
        _backtester.SCHEDULED_RUN = task.scheduled_run
        _backtester.TAKE_PROFIT_HOLD_DAYS = task.hold_days
        # ... and charge each leg's fee at the multipliers the parent confirms
        # (config.confirmed_fee_multiplier reads config's own binding when called)
        _config.CONFIRMED_FEE_MULTIPLIERS = task.confirmed_fee_multipliers
    family = task.family
    band = family.bands[0] if task.tier_floors else family.off_bands[0]
    axis_end = task.axis[-1] if len(task.axis) else None
    level_index = {level: li for li, level in enumerate(family.levels)}
    days_index = {days: di for di, days in enumerate(family.min_days)}
    n_days = len(family.min_days)
    width = len(family.levels) * n_days
    stats = {"simulated": 0, "reused": 0, "same": 0, "pruned": 0}
    # Every distinct key the rows name, and each one's place in that list
    keys: list[str] = []
    key_place: dict[str, int] = {}
    rows: dict[tuple[int, int], array] = {}
    written: list[str] = []
    done: set[str] = set()
    # Files written whose tags the page cannot combine into a mix
    mix_gaps = 0
    for ki, k in enumerate(task.ks):
        wanted = [ci for ci in range(len(task.caps)) if (ki, ci) in task.cells]
        if not wanted:
            continue
        # One row per cell, every setting filled in as sold_grid yields it
        cell_rows = {ci: array("i", [-1]) * width for ci in wanted}
        # backtester.SellSweep.sold_grid: only the runs that differ, simulated
        grid = family.sold_grid(band, k, tier_floors=task.tier_floors,
                                caps=[task.caps[ci] for ci in wanted], stats=stats)
        for level, min_days, by_cap in grid:
            place = level_index[level] * n_days + days_index[min_days]
            cut = _cut_to_axis({cap: {_ALL_VIEW: cell} for cap, cell in by_cap.items()
                                if cell is not None and not isinstance(cell, SameSale)},
                               axis_end)
            # One key per trade list: caps at or above a sharing floor share one
            listed: dict[int, str] = {}
            for ci in wanted:
                cell = by_cap[task.caps[ci]]
                if cell is None:
                    # Sells nothing: the run without selling
                    continue
                if isinstance(cell, SameSale):
                    # Exactly the run read at that earlier setting, same cap
                    cell_rows[ci][place] = cell_rows[ci][
                        level_index[cell.level] * n_days + days_index[cell.min_days]]
                    continue
                point = cut[task.caps[ci]][_ALL_VIEW]
                key = listed.get(id(point.trades))
                if key is None:
                    key = listed[id(point.trades)] = _list_key(k, point.trades)
                if key not in task.inline_keys and key not in done:
                    if not _write_sell_chunk(task, key, k, point):
                        mix_gaps += 1
                    done.add(key)
                    written.append(key)
                if key not in key_place:
                    key_place[key] = len(keys)
                    keys.append(key)
                cell_rows[ci][place] = key_place[key]
            # Nothing of this yield is kept while the next is simulated
            by_cap = cut = listed = cell = point = None
        for ci, row in cell_rows.items():
            rows[(ki, ci)] = row
    return _SellResult(task.index, tuple(keys), rows, tuple(written), stats["simulated"],
                       stats["reused"], stats["same"], stats["pruned"], mix_gaps)


def _sell_tasks(walked: _GridSource, chunker: "_ChunkVisitor", *, start_date: date,
                initial_balance: float,
                series_categories: dict[str, tuple[str, tuple[str, ...]]] | None,
                risk_free: RiskFreeRates | None, folder: Path) -> list[_SellTask]:
    """
    Split the Sell select's work into one task per spread band and Tier floors setting.

    A band's tier-on task covers its cells the page shows with the tier floors
    on and Rebalance no (the base grid; the bar shuts Sell while Rebalance is
    yes). A band the tiers bind at gets a tier-off task
    too, over its own tier-floors-off cells (its run with them off). A band
    the tiers never bind at has no tier-off task: its off view is its tier-on
    run, so the sell grid aliases those rows as the page's base grid does. A
    band the family holds no tier-off entries for is left out with one
    WARNING (never in production, where the family's bands are the binding
    bands).

    Args:
        walked (_GridSource): The grid the walk walked; its sell is not None.
        chunker (_ChunkVisitor): The chunk visitor that walked it.
        start_date (date): The backtest's start date.
        initial_balance (float): Starting balance in dollars.
        series_categories (dict | None): The series-category map.
        risk_free (RiskFreeRates | None): The rates every view subtracts.
        folder (Path): The build's folder of chunk files.

    Returns:
        list[_SellTask]: The tasks, tier-on bands first, in band order.
    """
    sell = walked.sell
    off_view = walked.tier_binds is not None and chunker.off_grid() is not None
    common = {"ks": tuple(walked.ks), "caps": tuple(walked.caps), "axis": chunker.axis,
              "start_date": start_date, "initial_balance": initial_balance,
              "series_categories": series_categories, "cat_index": dict(chunker.cat_index),
              "sub_index": dict(chunker.sub_index), "risk_free": risk_free,
              "inline_keys": frozenset(chunker.seen), "out_dir": folder,
              # The three bindings a spawned worker installs (_run_sell_task)
              "scheduled_run": _backtester.SCHEDULED_RUN,
              "hold_days": _backtester.TAKE_PROFIT_HOLD_DAYS,
              "confirmed_fee_multipliers": _config.CONFIRMED_FEE_MULTIPLIERS}
    tasks: list[_SellTask] = []

    def add(bi: int, band, tier_floors: bool, band_rows: list) -> None:
        """
        Queue one band's task, when it has a cell to cover.

        Args:
            bi (int): The band's index.
            band: The band.
            tier_floors (bool): The Tier floors setting.
            band_rows (list): The base grid's [k][cap] chunk ids at this band
                under that Tier floors setting (None for a cell the page
                shows no scenario at).
        """
        cells = frozenset((ki, ci) for ki, row in enumerate(band_rows)
                          for ci, cid in enumerate(row) if cid is not None)
        if cells:
            tasks.append(_SellTask(
                index=len(tasks), band_index=bi, tier_floors=tier_floors,
                # One band's entries alone go to the worker
                family=sell.for_band(band, tier_floors=tier_floors), cells=cells, **common))

    for bi, band in enumerate(walked.bands):
        add(bi, band, True, chunker.grid[bi])
    if off_view:
        for bi, band in enumerate(walked.bands):
            if not walked.tier_binds[bi]:
                continue
            if band not in sell.off_bands:
                logging.warning("The selling simulations hold no tier-floors-off run at band "
                                "%s; with the tier floors off, selling is not shown there",
                                _band_label(band))
                continue
            add(bi, band, False, chunker.grid_off[bi])
    return tasks


def _run_sell_tasks(tasks: list[_SellTask], workers: int) -> dict[int, _SellResult]:
    """
    Run the Sell select's tasks — in the parent, or across worker processes — never raising.

    With one worker (or one task) every task runs here, in order. Otherwise a
    pool of spawned processes runs them (spawn, not fork: safe on macOS, and
    a fresh import in each worker, which installs the parent's
    SCHEDULED_RUN, TAKE_PROFIT_HOLD_DAYS and config.CONFIRMED_FEE_MULTIPLIERS).
    A task that raises costs its own cells only: one WARNING naming its band (the
    first with its traceback), and the rest go on; a pool that cannot run at
    all fails every task the same way.

    Args:
        tasks (list[_SellTask]): The tasks.
        workers (int): The most worker processes to use; 1 runs in-process.

    Returns:
        dict[int, _SellResult]: Task index -> its result, for the tasks that
            finished.
    """
    results: dict[int, _SellResult] = {}
    failures = 0
    started = time.monotonic()

    def finished(task: _SellTask, result: _SellResult | None, error: BaseException | None,
                 done: int) -> None:
        """
        Record one task's outcome and log the build's progress.

        Args:
            task (_SellTask): The task.
            result (_SellResult | None): Its result, or None when it failed.
            error (BaseException | None): What it raised, or None.
            done (int): How many tasks have finished so far.
        """
        nonlocal failures
        band = task.family.bands[0] if task.tier_floors else task.family.off_bands[0]
        where = (f"spread band {_band_label(band)}"
                 + ("" if task.tier_floors else " with the tier floors off"))
        if error is not None:
            failures += 1
            logging.warning("The Sell select's simulations at %s failed; selling is not shown "
                            "there", where, exc_info=error if failures == 1 else None)
        else:
            results[task.index] = result
        logging.info("Dashboard: Sell select: %d/%d bands done (%s) in %.0f s",
                     done, len(tasks), where, time.monotonic() - started)

    if workers <= 1 or len(tasks) <= 1:
        for done, task in enumerate(tasks, 1):
            try:
                result, error = _run_sell_task(task), None
            except Exception as exc:
                result, error = None, exc
            finished(task, result, error, done)
        return results
    try:
        pool = ProcessPoolExecutor(max_workers=min(workers, len(tasks)),
                                   mp_context=multiprocessing.get_context("spawn"))
    except Exception as exc:
        for done, task in enumerate(tasks, 1):
            finished(task, None, exc, done)
        return results
    with pool:
        futures = {pool.submit(_run_sell_task, dataclasses.replace(task, install=True)): task
                   for task in tasks}
        for done, future in enumerate(as_completed(futures), 1):
            task = futures[future]
            try:
                result, error = future.result(), None
            except Exception as exc:
                result, error = None, exc
            finished(task, result, error, done)
    return results


def _build_sell_grid(
    walked: _GridSource,
    chunker: "_ChunkVisitor",
    *,
    start_date: date,
    initial_balance: float,
    series_categories: dict[str, tuple[str, tuple[str, ...]]] | None,
    risk_free: RiskFreeRates | None,
    folder: Path,
    workers: int = 1,
) -> _SellGrid:
    """
    Build the Sell view: every (sell level, minimum of days) of every cell the page shows.

    Runs after the walk, over its grid (walked.sell is the family): the tasks
    (_sell_tasks) run in-process or in worker processes (_run_sell_tasks),
    each writing its new trade lists as files named by their keys in
    `folder`. Their results are then put back in task order, and each key
    gets an id: a page chunk's own id when the page already has the list,
    else the next id after the page's chunks — the file renamed to
    chunk-<id>.js — so the numbering does not depend on which worker finished
    first. Each finished task becomes one packed block (see _SellGrid): every
    covered cell's row (_SellResult.rows, places in the task's key list)
    becomes one chunk id per (level, minimum of days), -1 where that setting
    sells nothing (the page's own chunk for the scenario), so a row is full
    wherever a cell is covered. With the tier floors off, a band
    they never bind at names its tier-on block in the index, as the page's
    base grid shows its tier-on run there. Files a failed task left behind
    are deleted, and its band's index entry stays None.

    Args:
        walked (_GridSource): The grid the walk walked.
        chunker (_ChunkVisitor): The chunk visitor that walked it (not failed).
        start_date (date): The backtest's start date.
        initial_balance (float): Starting balance in dollars.
        series_categories (dict | None): The series-category map.
        risk_free (RiskFreeRates | None): The rates every view subtracts.
        folder (Path): The build's folder of chunk files (it exists).
        workers (int): Keyword-only. The most worker processes; 1 (default)
            runs every task in-process.

    Returns:
        _SellGrid: The blocks and their index (index None when no task
            finished), the levels' and minimums' words, and the number of
            sidecar files written.
    """
    sell = walked.sell
    started = time.monotonic()
    tasks = _sell_tasks(walked, chunker, start_date=start_date,
                        initial_balance=initial_balance, series_categories=series_categories,
                        risk_free=risk_free, folder=folder)
    logging.info("Dashboard: simulating the Sell select: %d sell levels x %d minimum-days "
                 "option(s) at %d band(s) x Tier floors setting(s), in %d worker process(es)",
                 len(sell.levels), len(sell.min_days), len(tasks),
                 1 if workers <= 1 or len(tasks) <= 1 else min(workers, len(tasks)))
    results = _run_sell_tasks(tasks, workers)
    # Every new list numbered in task order, after the page's own chunks
    ids = dict(chunker.seen)
    first_sidecar = next_id = len(chunker.chunks)
    for index in sorted(results):
        for key in results[index].written:
            if key not in ids:
                os.replace(_sell_key_file(folder, key), _chunk_file(folder, next_id))
                ids[key] = next_id
                next_id += 1
    # A failed task's files, and any write it left half-done
    for leftover in folder.iterdir():
        if leftover.is_file() and not leftover.name.startswith(("chunk-", ".writing")):
            leftover.unlink(missing_ok=True)
    levels = [{"label": _sell_option(level), "phrase": _sell_phrase(level), "value": level}
              for level in sell.levels]
    days = [{"label": _sell_days_option(n), "phrase": _sell_days_phrase(n), "value": n}
            for n in sell.min_days]
    if not results:
        return _SellGrid(blocks=[], index=None, levels=levels, days=days, sidecars=0)
    off_grid = chunker.off_grid() if walked.tier_binds is not None else None
    index: list = [[None] * len(walked.bands), [None] * len(walked.bands)]
    blocks: list[str] = []
    for task in tasks:
        result = results.get(task.index)
        if result is None:
            continue
        t = 0 if task.tier_floors else 1
        data = [[None] * len(walked.caps) for _ in walked.ks]
        # Each key the task's rows name, as a chunk id
        chunk_ids = [ids[key] for key in result.keys]
        for (ki, ci), row in result.rows.items():
            # -1: sells nothing, so the scenario's own chunk
            data[ki][ci] = [-1 if place < 0 else chunk_ids[place] for place in row]
        index[t][task.band_index] = len(blocks)
        blocks.append(_packed_json_script(f"dash-sell-{len(blocks)}", data))
    if off_grid is not None:
        # With the tier floors off, a band they never bind at shows its run
        # with them on — selling included, as the base grid has it
        for bi, binds in enumerate(walked.tier_binds):
            if not binds:
                index[1][bi] = index[0][bi]
    sizes = sum(_chunk_file(folder, i).stat().st_size
                for i in range(first_sidecar, next_id))
    logging.info("Dashboard: Sell select built in %.0f s: %d cap points simulated, %d shared "
                 "across caps, %d cells repeating an earlier run, %d cells without a sale; "
                 "%d chunk file(s) (%.1f MB) in %s", time.monotonic() - started,
                 sum(r.simulated for r in results.values()),
                 sum(r.reused for r in results.values()),
                 sum(r.same for r in results.values()),
                 sum(r.pruned for r in results.values()), next_id - first_sidecar,
                 sizes / 1e6, folder)
    return _SellGrid(blocks=blocks, index=index, levels=levels, days=days,
                     sidecars=next_id - first_sidecar,
                     mix_gaps=sum(r.mix_gaps for r in results.values()))


@contextlib.contextmanager
def _builds_lock(root: Path):
    """
    Hold the lock every dashboard build takes on its folders of chunk files.

    An flock on <root>/.lock: a build makes its folder, and replaces the page
    and deletes the folders of earlier builds, only while holding it, so a
    build never deletes the folder another build has just made, nor the one
    a page another build has just written reads.

    Args:
        root (Path): The folder of every build's folder of chunk files
            (DASHBOARD_FILES_DIRNAME beside the page); it exists.

    Yields:
        None: While the lock is held.
    """
    with (root / _BUILD_LOCK).open("a", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            # Closing the file releases the lock anyway, so an unlock that
            # fails must not turn a finished step into a failed one
            with contextlib.suppress(OSError):
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _build_name() -> str:
    """
    A folder name no other build's has: the UTC time, this process's id and a random suffix.

    Every build folder is named this way (_new_build_folder), and every
    parking folder is named _PARKING_PREFIX plus such a name (_ChunkParking),
    whose process id says whether its build may still be running
    (_parking_abandoned).

    Returns:
        str: "<YYYYMMDDTHHMMSSZ>-<process id>-<8 hex digits>".
    """
    return f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}-{os.getpid()}-{secrets.token_hex(4)}"


def _new_build_folder(page: Path) -> Path:
    """
    Make this build's folder of chunk files, marked as still being written.

    The folder holds the page's scenario chunks (moved there from the
    parking folder they waited in during the walk, _ChunkParking.move, or
    written there, _write_chunk_file) and the Sell select's
    (_build_sell_grid). Named by the UTC time, the process and a random
    suffix (_build_name), so two builds never share one, under
    DASHBOARD_FILES_DIRNAME beside the page; made, and marked
    (_BUILD_WRITING), under the builds' lock, so a build cleaning up never
    meets it unmarked.

    Args:
        page (Path): The dashboard file the build will write.

    Returns:
        Path: The new, empty (but for its mark) folder.
    """
    root = page.parent / DASHBOARD_FILES_DIRNAME
    root.mkdir(parents=True, exist_ok=True)
    name = _build_name()
    with _builds_lock(root):
        folder = root / name
        folder.mkdir()
        (folder / _BUILD_WRITING).write_text("", encoding="utf-8")
    return folder


def _write_chunk_file(folder: Path, chunk_id: int, element: str) -> int:
    """
    Write one of the page's scenario chunks as a file: in a parking folder during the walk, or beside the page.

    The page's script loads the file only when that scenario is chosen (load,
    sidecarText), so the browser never holds a scenario nobody opened. The
    chunk arrives as the <script> element _packed_json_script made; the file
    holds its packed text in the one call every chunk file holds
    (_chunk_file_text), under the name the script asks for (_chunk_file).
    The walk writes each chunk past the page's own into the build's parking
    folder the moment it is packed (_ChunkParking.park), and the page's
    build moves that very file into the build's folder (_ChunkParking.move);
    a chunk held in memory instead (a walk handed no parking folder) is
    written into the build's folder here when the page is written. Either
    folder is unpublished until the page is (_publish_page), so no reader
    can meet a half-written file.

    Args:
        folder (Path): The parking folder or the build's folder of chunk
            files (it exists).
        chunk_id (int): The chunk's id: any but the page's own, 0.
        element (str): The packed <script> element.

    Returns:
        int: The bytes written (the text is ASCII).
    """
    packed = element[element.index(">") + 1:element.rindex("</script>")]
    text = _chunk_file_text(packed)
    _chunk_file(folder, chunk_id).write_text(text, encoding="utf-8")
    return len(text)


def _clear_build_folder(folder: Path) -> None:
    """
    Delete every file in a build's folder but its mark (_BUILD_WRITING).

    Used when the Sell select could not be built: the files its tasks left are
    named by no page, while the folder itself still receives the page's own
    chunk files.

    Never raises: a file it cannot delete is named by no page, so it costs
    disk only, and a WARNING says so.

    Args:
        folder (Path): The build's folder.
    """
    try:
        for leftover in folder.iterdir():
            if leftover.is_file() and leftover.name != _BUILD_WRITING:
                leftover.unlink(missing_ok=True)
    except OSError:
        logging.warning("Could not delete the files the failed Sell build left in %s; "
                        "no page names them", folder, exc_info=True)


@dataclass(frozen=True)
class _ParkedChunk:
    """
    What memory keeps of a chunk parked on disk during the walk (_ChunkParking.park).

    It stands in the chunk visitor's list of chunks (_ChunkVisitor.chunks) at
    the chunk's id, so the ids, the list's length and every cut the walk
    makes to it are what they would be with the chunk's text there.

    Attributes:
        element_id (str): The id its <script> element has ("dash-chunk-<id>"),
            should the page have to hold it after all.
        size (int): The bytes of its file, which become a chunk file of the
            page as they are.
    """

    element_id: str
    size: int


class _ChunkParkError(BaseException):
    """
    A chunk could not be parked on disk: the build stops, and generate_dashboard raises the OSError it carries.

    A BaseException, not an Exception, so that it passes through every
    handler on its way out of the walk that would otherwise cost a view or
    the bar and carry on — the chunk visitor's own (_ChunkVisitor's
    __call__, off, rebalance, move and maturity), _walk_move_cells' and
    _walk_maturity_cells', and generate_dashboard's around the page-wide
    filter. A disk that cannot take a chunk cannot take the page's folder
    of chunk files either, so the build stops as it does when a chunk file
    cannot be written, and the page in place and its folder stay.

    A DASHBOARD_FILES_DIRNAME that cannot take the parking folder (a regular
    file, or a folder this user cannot write) stops the build the same way,
    at its first chunk past the page's own, with the mkdir's own error. It
    does not fall back to a page that holds every chunk: that would hold
    every chunk in memory through the walk, the gigabytes parking exists to
    avoid. The page-holds-every-chunk fallback covers only a build folder
    that cannot be made after the parking folder could be (generate_dashboard).

    Attributes:
        error (OSError): What the write (or making the folder) raised.
    """

    def __init__(self, error: OSError) -> None:
        """
        Carry the error that stopped the park.

        Args:
            error (OSError): What the write (or making the folder) raised.
        """
        super().__init__(error)
        self.error = error


class _ChunkParking:
    """
    The folder a build parks its scenario chunks in while the walk packs them.

    The walk packs one chunk per distinct scenario trade list (_ChunkVisitor),
    and every chunk but the page's own (chunk 0) becomes a file in the
    build's folder of chunk files. That folder is made only after the walk,
    once the page is known to need it, so until then each chunk past the
    page's own waits here as the very file it will become (park), and memory
    keeps a _ParkedChunk in its place: a large grid's chunks never pile up in
    memory. When the page is written, each chunk the page still names is
    renamed into the build's folder (move) — or, when that folder could not
    be made, read back into the page (element) — and this folder is then
    removed (remove), on every way out of the build (generate_dashboard).
    Files of chunks the walk dropped (a view that failed, a walk begun
    again) stay here unmoved and go with the folder.

    The folder is made at the first park, under DASHBOARD_FILES_DIRNAME beside
    the page, so each move is a rename on one filesystem. It is named
    _PARKING_PREFIX plus a build name (_build_name), which carries this
    process's id: a later build deletes it only once that process is gone
    (_parking_abandoned) — after an out-of-memory kill, a forced quit or a
    Ctrl-C that lands while it is being deleted, the only ways a build
    leaves it (or part of it) behind. It is made without the builds' lock,
    whose file would keep a DASHBOARD_FILES_DIRNAME made only for parking from
    being removed, and holds a mark (_BUILD_WRITING), so a build running code
    that knows no parking folder keeps it as a build still being written for
    DASHBOARD_BUILD_STALE_SECONDS (two days) after it is made, then deletes
    it as a crashed build's, even while this walk runs on. Only a build that
    started before a pull and is still running two days into a build
    started after it, in the same checkout, can do that; the build whose
    folder it was then stops at its next park. The mark is never refreshed.
    Before the folder is made, the parking folders of builds whose process
    is gone are deleted (_remove_abandoned_parking), so their disk is free
    before the walk fills this one.

    Attributes:
        root (Path): DASHBOARD_FILES_DIRNAME beside the page.
        folder (Path | None): The parking folder; None until the first park
            tries to make it, and again once removed.
        made_root (bool): Whether this build made root, which remove() then
            removes too when nothing else is in it.
    """

    def __init__(self, page: Path) -> None:
        """
        Prepare to park a build's chunks; nothing is made until the first park.

        Args:
            page (Path): The dashboard file the build will write.
        """
        self.root = page.parent / DASHBOARD_FILES_DIRNAME
        self.folder: Path | None = None
        self.made_root = False

    def _make(self) -> None:
        """
        Make the parking folder, with its mark, after deleting abandoned ones.

        The folder is recorded before it is made, so remove() deletes it
        however soon after its mkdir the build is stopped (a Ctrl-C), and it
        is made with its parents, so a root that another build removed (it
        was empty) after this one found it is made again.

        Raises:
            OSError: If root or the folder cannot be made (root is a regular
                file, say, or cannot be written: the folder's own mkdir
                raises it), or the mark written; remove() still deletes
                whatever was made.
        """
        try:
            self.root.mkdir(parents=True)
            self.made_root = True
        except FileExistsError:
            pass
        _remove_abandoned_parking(self.root)
        folder = self.root / f"{_PARKING_PREFIX}{_build_name()}"
        self.folder = folder
        folder.mkdir(parents=True)
        (folder / _BUILD_WRITING).write_text("", encoding="utf-8")

    def park(self, chunk_id: int, element_id: str, element: str) -> _ParkedChunk:
        """
        Write one chunk to the parking folder (made now if it is not yet) as the file it will become.

        The text is exactly its chunk file's (_write_chunk_file, named
        _chunk_file(folder, chunk_id)); an id the walk hands out again after
        dropping chunks is written over the file of the chunk dropped.

        Args:
            chunk_id (int): The chunk's id (past the page's own).
            element_id (str): Its <script> element's id.
            element (str): The packed <script> element (_packed_json_script).

        Returns:
            _ParkedChunk: What memory keeps in the chunk's place.

        Raises:
            _ChunkParkError: If the folder cannot be made or the file
                written; it carries the OSError.
        """
        try:
            if self.folder is None:
                self._make()
            size = _write_chunk_file(self.folder, chunk_id, element)
        except OSError as error:
            raise _ChunkParkError(error) from error
        return _ParkedChunk(element_id=element_id, size=size)

    def move(self, chunk_id: int, folder: Path) -> None:
        """
        Move one parked chunk's file into the build's folder of chunk files, by a rename.

        Args:
            chunk_id (int): The chunk's id.
            folder (Path): The build's folder (on the same filesystem).

        Raises:
            OSError: If the rename fails.
        """
        os.replace(_chunk_file(self.folder, chunk_id), _chunk_file(folder, chunk_id))

    def element(self, chunk_id: int, parked: _ParkedChunk) -> str:
        """
        The <script> element of one parked chunk, read back from its file, for the page to hold.

        Exactly the element the walk packed (_packed_element over the file's
        block): used only when the build's folder could not be made, so
        every chunk goes into the page.

        Args:
            chunk_id (int): The chunk's id.
            parked (_ParkedChunk): Its placeholder.

        Returns:
            str: The packed <script> element.

        Raises:
            OSError: If the file cannot be read.
            ValueError: If it does not hold one chunk call (never from a file
                park wrote).
        """
        text = _chunk_file(self.folder, chunk_id).read_text(encoding="utf-8")
        return _packed_element(parked.element_id, _chunk_file_packed(text))

    def remove(self) -> None:
        """
        Delete the parking folder, and root too when this build made it and nothing else is in it; never raises.

        Called once the page's chunks are in place and on every other way out
        of the build, so calling it again does nothing. Root is only ever
        removed when empty (another build may have put its own folder there
        since). A folder that cannot be deleted costs disk only, with a
        WARNING: the next build deletes it once this process is gone. One that
        was never made (its mkdir failed or was cut short) needs no WARNING.
        A Ctrl-C that lands while the folder is being deleted leaves what is
        left of it, which the next build deletes once this process is gone.
        """
        if self.folder is not None:
            folder, self.folder = self.folder, None
            try:
                shutil.rmtree(folder)
            except OSError:
                if os.path.lexists(folder):
                    logging.warning("Could not delete the dashboard build's parking folder "
                                    "%s; a later build deletes it", folder, exc_info=True)
        if self.made_root:
            self.made_root = False
            with contextlib.suppress(OSError):
                self.root.rmdir()


def _parking_abandoned(folder: Path, now: float) -> bool:
    """
    Whether a parking folder's build is over, so the folder can be deleted; never raises.

    A build removes its own parking folder (_ChunkParking.remove) on every way
    out but an out-of-memory kill, a forced quit or a Ctrl-C during that
    removal, so a folder whose process is no longer running is abandoned.
    One whose process is running — this process included — never is,
    however old its mark: that build may still be walking its grid. So a
    dead build's folder whose process id the system has since given to
    another process (any user's: one this user may not signal counts as
    running) is kept until that process ends. A folder whose process cannot
    be told (a name _ChunkParking did not write, or an id the system refuses
    to check) is judged as a build folder is: abandoned once its mark
    (_BUILD_WRITING) is DASHBOARD_BUILD_STALE_SECONDS old, and kept when its
    mark cannot be read.

    Args:
        folder (Path): A folder under DASHBOARD_FILES_DIRNAME whose name starts
            with _PARKING_PREFIX.
        now (float): The time to age its mark against (time.time()).

    Returns:
        bool: True when the folder can be deleted.
    """
    match = _PARKING_NAME.fullmatch(folder.name)
    if match is not None:
        try:
            # Signal 0 only checks that the process exists
            os.kill(int(match.group(1)), 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            # Running, as another user
            return False
        except (OSError, OverflowError):
            pass
        else:
            return False
    try:
        age = now - (folder / _BUILD_WRITING).stat().st_mtime
    except OSError:
        return False
    return age >= DASHBOARD_BUILD_STALE_SECONDS


def _remove_abandoned_parking(root: Path) -> None:
    """
    Delete every parking folder under root whose build is over (_parking_abandoned); never raises.

    Called by a build just before it makes its own parking folder, so the
    disk an earlier build that was killed mid-walk left full is free before
    this walk fills it. A folder it cannot list or delete is a WARNING: the
    next build tries again. A root that is no folder (a regular file) or is
    gone holds no parking folder, and is left without a word to the mkdir
    that follows, whose own error says what is wrong.

    Args:
        root (Path): DASHBOARD_FILES_DIRNAME beside the page.
    """
    now = time.time()
    try:
        children = [child for child in root.iterdir() if child.name.startswith(_PARKING_PREFIX)]
    except (FileNotFoundError, NotADirectoryError):
        return
    except OSError:
        logging.warning("Could not list the dashboard's parking folders in %s; the next "
                        "build tries again", root, exc_info=True)
        return
    for child in children:
        try:
            if child.is_dir() and _parking_abandoned(child, now):
                shutil.rmtree(child)
        except OSError:
            logging.warning("Could not delete the parking folder %s an earlier dashboard build "
                            "left; the next build tries again", child, exc_info=True)


def _remove_old_builds(root: Path, keep: str | None) -> None:
    """
    Delete every build folder but this build's and those still being written, and every abandoned parking folder.

    Called under the builds' lock, right after the page is replaced: a folder
    no page reads any more is deleted, unless its mark (_BUILD_WRITING) is
    younger than DASHBOARD_BUILD_STALE_SECONDS — another backtest building
    its page now. A parking folder (_ChunkParking: another build's chunks,
    waiting on disk while its walk packs them) is never a build folder: it is
    deleted only once its build is over (_parking_abandoned: its process is
    gone), whatever its mark's age. Never raises: it runs after the new page
    is in place, so a folder it cannot list, read or delete is a WARNING
    (the next build tries again), and one whose mark it cannot read is kept.

    Args:
        root (Path): The folder of every build's folder of chunk files.
        keep (str | None): This build's folder name, or None when it wrote
            none.
    """
    now = time.time()
    try:
        children = list(root.iterdir())
    except OSError:
        logging.warning("Could not list the dashboard's build folders in %s; the next "
                        "build tries again", root, exc_info=True)
        return
    for child in children:
        try:
            if not child.is_dir() or child.name == keep:
                continue
            if child.name.startswith(_PARKING_PREFIX):
                if _parking_abandoned(child, now):
                    shutil.rmtree(child)
                continue
            try:
                age = now - (child / _BUILD_WRITING).stat().st_mtime
            except FileNotFoundError:
                age = None
            if age is not None and age < DASHBOARD_BUILD_STALE_SECONDS:
                continue
            shutil.rmtree(child)
        except OSError:
            logging.warning("Could not check or delete an earlier dashboard build's folder "
                            "%s; it is kept, and the next build tries again", child,
                            exc_info=True)


def _publish_page(tmp_path: Path, out_path: Path, folder: Path | None) -> None:
    """
    Replace the dashboard with a written page, then delete the folders it no longer reads.

    With no build folder anywhere, the page is simply renamed over the old
    one (atomic on one filesystem). Otherwise, under the builds' lock: the
    rename, the deletion of every earlier build's folder (_remove_old_builds),
    and this build's mark removed — in that order, so whichever page is in
    place always has its folder. The rename is the publication: nothing after
    it raises, so the caller never takes the page in place for an unpublished
    one (and deletes the folder it reads). A lock that cannot be taken still
    publishes the page, which does not depend on it, but deletes no folder,
    with a WARNING.

    Args:
        tmp_path (Path): The complete page, beside out_path.
        out_path (Path): The dashboard file.
        folder (Path | None): This build's folder of chunk files, or None
            when it wrote none.

    Raises:
        OSError: Only from the rename itself, when the page could not be
            replaced (the previous page is then still in place).
    """
    root = out_path.parent / DASHBOARD_FILES_DIRNAME
    if not root.is_dir():
        os.replace(tmp_path, out_path)
        return
    try:
        lock = _builds_lock(root)
        lock.__enter__()
    except OSError:
        logging.warning("Could not take the dashboard builds' lock in %s; the page is "
                        "replaced, but no earlier build's folder is deleted this time",
                        root, exc_info=True)
        os.replace(tmp_path, out_path)
        _unmark_build(folder)
        return
    try:
        os.replace(tmp_path, out_path)
        # Published: nothing below raises
        _remove_old_builds(root, None if folder is None else folder.name)
        _unmark_build(folder)
    finally:
        # Releasing the lock (closing its file) comes after the page is in
        # place, so an error there must not read as a failed publication
        with contextlib.suppress(OSError):
            lock.__exit__(None, None, None)


def _filter_names_record(payload: dict) -> dict:
    """
    The names file's record for a page's filter bar: the names its two Exclude menus list.

    Every category the Exclude categories menu lists, and every tag the
    Exclude tags menu lists, written "Category · Tag" as the bar's script
    proposes it (subName with its category), in the bar's order. A name the
    defaults server would refuse, or misread, as a live exclusion
    (payload["sync_refused"], _sync_refused) is left out: the bar never
    proposes one, and the server's reader refuses a whole file holding one.
    Letter-case twins are all written; the server keeps the first of each.

    Args:
        payload (dict): _filter_payload's base block.

    Returns:
        dict: {"format": config.BACKTEST_FILTER_NAMES_FORMAT, "categories":
            [...], "tags": [...]}.
    """
    refused = payload.get("sync_refused") or {"categories": [], "tags": []}
    categories = payload["categories"]
    return {
        "format": BACKTEST_FILTER_NAMES_FORMAT,
        "categories": [name for i, name in enumerate(categories)
                       if i not in refused["categories"]],
        "tags": [f"{categories[ci]}{TAG_SCOPE_SEPARATOR}{tag}"
                 for i, (ci, tag) in enumerate(payload["subcats"])
                 if i not in refused["tags"]],
    }


def _write_filter_names(out_path: Path, payload: dict | None) -> None:
    """
    Write, beside the published page, the names its filter bar's Exclude menus list; never raises.

    The live-defaults server reads this file (config.BACKTEST_FILTER_NAMES_FILENAME
    in the page's folder, PROJECT_ROOT) so the Trading tab's own Exclude
    menus list the same categories and tags as this page's bar
    (_filter_names_record). It is written to a temporary file beside it and
    renamed over the old one, so a reader never meets half a file. A page
    whose bar could not be built (payload None) lists no names, so the file
    of an earlier page is removed rather than left to describe a page no
    longer there; so is one whose record would be longer than the server
    reads (config.BACKTEST_FILTER_NAMES_MAX_BYTES), with a WARNING. A file
    that cannot be written costs only the Trading tab's menu lists, with a
    WARNING: the page itself is already published. The earlier page's file
    is then removed too where it can be, so the Trading tab's menus list
    only the names it excludes and say to rebuild the dashboard, rather
    than list another page's names.

    Args:
        out_path (Path): The published page; the file is written in its folder.
        payload (dict | None): _filter_payload's base block, or None for a
            page whose bar could not be built.
    """
    path = out_path.parent / BACKTEST_FILTER_NAMES_FILENAME
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        text = (None if payload is None else
                json.dumps(_filter_names_record(payload), ensure_ascii=False,
                           allow_nan=False))
        if text is not None and len(text.encode("utf-8")) > BACKTEST_FILTER_NAMES_MAX_BYTES:
            logging.warning("The filter bar's names come to more than %d bytes, more than the "
                            "defaults server reads: %s is not written, so the Trading tab's "
                            "Exclude menus list only the names it excludes",
                            BACKTEST_FILTER_NAMES_MAX_BYTES, path.name)
            text = None
        if text is None:
            path.unlink(missing_ok=True)
            return
        tmp.write_text(text, encoding="utf-8", newline="")
        os.replace(tmp, path)
    except (OSError, ValueError, TypeError):
        logging.warning("Could not write %s beside the dashboard; the Trading tab's Exclude "
                        "menus list only the names it excludes", path.name, exc_info=True)
        # The earlier page's names must not stand in for this page's
        with contextlib.suppress(OSError):
            path.unlink(missing_ok=True)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)


def _unmark_build(folder: Path | None) -> None:
    """
    Remove a published build's mark (_BUILD_WRITING), never raising.

    A mark left behind only makes another build keep the folder until the
    mark is DASHBOARD_BUILD_STALE_SECONDS old, then treat it as abandoned —
    by then a newer page has replaced this one.

    Args:
        folder (Path | None): This build's folder of chunk files, or None
            when it wrote none.
    """
    if folder is None:
        return
    try:
        (folder / _BUILD_WRITING).unlink(missing_ok=True)
    except OSError:
        logging.warning("Could not unmark the dashboard build folder %s", folder,
                        exc_info=True)


def _new_explorer_visitor(source: _GridSource, sweep: BacktestSweep, *,
                          risk_free: RiskFreeRates | None = None) -> _ExplorerVisitor | None:
    """
    The scenario explorer's visitor for the page's walk, or None if it cannot be made.

    Args:
        source (_GridSource): The grid about to be walked.
        sweep (BacktestSweep): The run's sweep.
        risk_free (RiskFreeRates | None): Keyword-only. The rates every
            Sharpe and Sortino the visitor computes subtracts. None (default)
            subtracts nothing.

    Returns:
        _ExplorerVisitor | None: The visitor; None (with a WARNING) when
            preparing it raised — the explorer is then built from the sweep's
            own points, and the filter bar is unaffected.
    """
    try:
        return _ExplorerVisitor(source, sweep, risk_free=risk_free)
    except Exception:
        logging.warning("The Scenario Explorer's figures could not be prepared from the "
                        "page's grid; it shows the run's own size cap only", exc_info=True)
        return None


def _explorer_fallback(sweep: BacktestSweep, *,
                       risk_free: RiskFreeRates | None = None
                       ) -> tuple[_ExplorerData | None, bool]:
    """
    Build the scenario explorer's data from the sweep's own points, never raising.

    Args:
        sweep (BacktestSweep): A sweep with scenarios.
        risk_free (RiskFreeRates | None): Keyword-only. The rates every
            Sharpe and Sortino subtracts (_explorer_from_sweep). None
            (default) subtracts nothing.

    Returns:
        tuple[_ExplorerData | None, bool]: (_explorer_from_sweep's data, False),
            or (None, True) with a WARNING when that raised — the section is
            then a notice, and the page is still written.
    """
    try:
        return _explorer_from_sweep(sweep, risk_free=risk_free), False
    except Exception:
        logging.warning("The Scenario Explorer could not be built for this run; the page "
                        "is written with a notice in its place", exc_info=True)
        return None, True


def _explorer_from_sweep(sweep: BacktestSweep, *,
                         risk_free: RiskFreeRates | None = None) -> _ExplorerData:
    """
    Build the scenario explorer's data from the sweep's own eager points.

    The section's own path when the page's walk did not build its data — the
    direct call, a walk whose explorer visitor failed, or a filter whose grid
    could not be read at all: the eager grid (_grid_source without the
    size-cap sweep: every band x k the run simulated, at the run's own cap,
    with the tier-floors-off family attached when the page can show it —
    _with_tier_off — so the rebuilt section keeps its Tier floors view, and
    without the other "Skip if closing within" choices, which the explorer
    never shows) walked with an explorer visitor alone, which takes the off
    cells through its `off` method, curves ending on the primary curve's
    last date.

    Args:
        sweep (BacktestSweep): A sweep with scenarios.
        risk_free (RiskFreeRates | None): Keyword-only. The rates every
            Sharpe and Sortino subtracts (_ExplorerVisitor). None (default)
            subtracts nothing.

    Returns:
        _ExplorerData: The data.

    Raises:
        RuntimeError: If the visitor failed (it logged why).
    """
    primary = sweep.primary
    # The eager points alone: nothing here simulates. The explorer shows the
    # run's own "Skip if closing within" choice only, so no other is attached
    source = _grid_source(sweep, primary.trades, primary.equity_df, primary.k,
                          use_cap_sweep=False, with_close=False)
    visitor = _ExplorerVisitor(source, sweep, risk_free=risk_free)
    eq = primary.equity_df
    axis_end = (pd.Timestamp(pd.to_datetime(eq["date"].iloc[-1]))
                if eq is not None and len(eq) else None)
    _walk_grid(source, [visitor], axis_end)
    data = visitor.payload()
    if data is None:
        raise RuntimeError("the Scenario Explorer's data could not be built from the "
                           "sweep's own points (the log names the error)")
    return data


def _sparse_on_axis(dates, values, axis: pd.DatetimeIndex, ndigits: int) -> list[list]:
    """
    Place a series on the page's date axis, by date, keeping only its change points.

    A curve changes only on the days its trades enter, pay out or (for a
    trade valued at market) change in value, so shipping one point per
    change instead of one per day keeps a view per band x category x tag
    affordable; the filter script expands it back (expand(): each value
    holds until the next change point). A date the
    series does not have, or a non-finite value, is None — a gap in the line.

    Args:
        dates: The series' dates, one per value — a pd.DatetimeIndex (used
            as is, so a caller placing several series of one curve parses
            its dates once) or any iterable of dates or timestamps.
        values: The series' values.
        axis (pd.DatetimeIndex): The page's shared date axis.
        ndigits (int): Decimal places kept — 2 for dollars, 4 for percent.

    Returns:
        list[list]: [[axis index, value], ...] ascending, always starting at
            index 0 (an empty list for an empty axis).
    """
    if not len(axis):
        return []
    index = (dates if isinstance(dates, pd.DatetimeIndex)
             else pd.DatetimeIndex(pd.to_datetime(list(dates))))
    s = pd.Series(np.asarray(values, dtype=float), index=index)
    s = s[~s.index.duplicated(keep="last")]
    arr = np.round(s.reindex(axis).to_numpy(dtype=float), ndigits)
    finite = np.isfinite(arr)
    # A non-finite value compares equal to the next one here (both inf), so a
    # run of gaps is one change point, like a run of any other value.
    comparable = np.where(finite, arr, np.inf)
    change = np.ones(len(arr), dtype=bool)
    change[1:] = comparable[1:] != comparable[:-1]
    return [[int(i), float(arr[i]) if finite[i] else None] for i in np.flatnonzero(change)]


class _StringTable:
    """
    Deduplicated HTML fragments for the filter payload: each distinct string
    is shipped once and referred to by index (the same trade row appears in
    many views' best/worst tables, and many views share a category table).
    One table per chunk holds that chunk's fragments; one more, shared by
    every chunk and shipped in the base block, holds the trade-row heads
    (_ChunkVisitor).
    """

    def __init__(self) -> None:
        """Start with no fragment stored."""
        self.items: list[str] = []
        self._index: dict[str, int] = {}

    def add(self, text: str) -> int:
        """
        Store a fragment once and return its index.

        Args:
            text (str): Already-escaped HTML.

        Returns:
            int: The fragment's index in self.items.
        """
        i = self._index.get(text)
        if i is None:
            i = self._index[text] = len(self.items)
            self.items.append(text)
        return i

    def truncate(self, n: int) -> None:
        """
        Forget every fragment stored after the first n.

        Args:
            n (int): How many fragments to keep, in [0, len(self.items)].
        """
        del self.items[n:]
        self._index = {text: i for text, i in self._index.items() if i < n}


def _view_payload(
    sel: list[BacktestTrade],
    idx: list[int],
    equity_df: pd.DataFrame,
    axis: pd.DatetimeIndex,
    initial_balance: float,
    series_categories: dict[str, tuple[str, tuple[str, ...]]] | None,
    kelly_x: list[float],
    row_of,
    strings: _StringTable,
    *,
    risk_free: RiskFreeRates | None = None,
    atom: tuple[list[int], list[int]] | None = None,
) -> dict:
    """
    Compute everything the filtered sections show for one selection of trades.

    Every figure comes from the SAME helper the server-rendered section uses
    (_performance_kpis, _performance_series, _decomposition_aggregates,
    _category_table, _reliability, _best_and_worst, _capital_deployed,
    _strategy_row), so a view and the section it redraws cannot disagree on a
    definition — the filter script only draws what this computes. The one
    thing the script works out itself is a mix of several categories and
    tags, which it builds from the category · tag views' extra parts
    (`atom`), following these same helpers' rules.

    Args:
        sel (list[BacktestTrade]): The selection's trades, in list order.
        idx (list[int]): Their indexes in the band's trade list, which the
            script uses to pick the per-trade arrays (histograms, scatter).
        equity_df (pd.DataFrame): The selection's equity curve: the band's own
            curve for the whole band, the attributed curve for a slice.
        axis (pd.DatetimeIndex): The page's shared date axis.
        initial_balance (float): Starting balance in dollars.
        series_categories (dict | None): The series-category map.
        kelly_x (list[float]): The band list's per-trade Kelly fractions.
        row_of: Callable (trade, which) -> [head index, tail index] of that
            trade's best ("best") or worst ("worst") table row — its
            _trade_row_head in the shared head table, its _trade_row_tail in
            `strings` (None for a selection with no trade, which has no rows).
        strings (_StringTable): Where HTML fragments are stored.
        risk_free (RiskFreeRates | None): Keyword-only. The rates the Sharpe
            and Sortino cards and the benchmark row subtract, on the capital
            `sel` holds open — the slice's own trades, never the run's. None
            (default) subtracts nothing.
        atom (tuple[list[int], list[int]] | None): Keyword-only. For a
            category · tag view (the smallest slice, which the page combines
            into mixes): the (entry rows, exit rows) of `sel`'s trades on the
            axis, -1 for a date not on it. The view then carries the extra
            parts below. None (default) for every other view, which carries
            none.

    Returns:
        dict: "n", "idx", "kpi" (card key -> formatted value), the sparse
            series "total", "types", "dd", "eq" and "dep", "bench" (the
            benchmark strategy row), and — only with at least one trade —
            "monthly", "cat", "sub", "price" (bar specs: x, y, colours c),
            "table" (string index), "cal", "best" and "worst" ([head, tail]
            index pairs, joined by the script into _trade_row's exact HTML)
            and "k11". With `atom` and at least one trade, also "row" (the
            view's one category-table row: _MIX_ROW_CELLS' cells, then its
            raw P&L) and, when the page can rely on it (_mix_curve), "m"
            ([[trade type label, sparse running P&L in dollars], ...]: the
            starting balance plus all of them is this view's curve —
            _list_payload then drops each of the view's "eq", "total",
            "types" and "dd" that the page's script works out from "m"
            exactly; they are that same curve).
    """
    if len(axis):
        # A curve built after the page's own (a slice's, built here) can run
        # one day further when midnight UTC passed in between; the page's axis
        # decides where every curve ends, for the figures AND the metrics.
        equity_df = equity_df[pd.to_datetime(equity_df["date"]) <= axis[-1]]
    # Parsed once: every series below is placed on the axis by these dates
    dates = pd.DatetimeIndex(pd.to_datetime(list(equity_df["date"])))
    # Each trade type's running dollars, kept only for a category · tag view
    dollars: dict[str, np.ndarray] = {}
    total, type_lines, drawdown = _performance_series(
        equity_df, sel, initial_balance, dollars_out=dollars if atom is not None else None)
    view = {
        "n": len(sel),
        "idx": idx,
        "kpi": {key: value for key, _, value, _ in
                _performance_kpis(equity_df, sel, initial_balance, risk_free=risk_free)},
        "total": _sparse_on_axis(dates, total, axis, 4),
        "types": [[label, _sparse_on_axis(dates, series, axis, 4)]
                  for label, _, series in type_lines],
        "dd": _sparse_on_axis(dates, drawdown, axis, 4),
        "eq": _sparse_on_axis(dates, equity_df["portfolio_value"], axis, 2),
        "dep": _sparse_on_axis(dates, _capital_deployed(sel, equity_df), axis, 2),
        # The selection's own trades: a slice is charged on its own open capital
        "bench": _strategy_row(equity_df, initial_balance, risk_free=risk_free, trades=sel),
    }
    if not sel:
        return view

    df = _decomposition_frame(sel, series_categories)
    agg = _decomposition_aggregates(df)
    monthly, cat, sub, price = agg["monthly"], agg["category"], agg["subcategory"], agg["price"]
    view["monthly"] = {"x": [str(m) for m in monthly["month"]],
                       "y": [float(v) for v in monthly["profit"]],
                       "c": _pnl_colors(monthly["profit"])}
    view["cat"] = {"x": [float(v) for v in cat.values], "y": [str(c) for c in cat.index],
                   "c": _pnl_colors(cat.values)}
    view["sub"] = {"x": [float(v) for v in sub.values], "y": [str(c) for c in sub.index],
                   "c": _pnl_colors(sub.values), "h": _subcategory_chart_height(len(sub))}
    view["price"] = {"x": [str(b) for b in price.index], "y": [float(v) for v in price.values],
                     "c": _pnl_colors(price.values)}
    grouped = _category_groups(df)
    view["table"] = strings.add(_category_table(df, grouped=grouped))

    rel = _reliability(sel)
    view["cal"] = {
        "brier": _score_text(rel["brier"]), "log_loss": _score_text(rel["log_loss"]),
        "title": _calibration_title(rel["brier"], rel["log_loss"]),
        "x": [float(v) for v in rel["mean_pred"]], "y": [float(v) for v in rel["mean_act"]],
        "size": rel["sizes"], "text": rel["texts"],
    }
    best, worst = _best_and_worst(sel)
    view["best"] = [row_of(t, "best") for t in best]
    view["worst"] = [row_of(t, "worst") for t in worst]
    view["k11"] = _one_to_one_extent([kelly_x[i] for i in idx])
    if atom is None:
        return view

    # A category · tag view: what the page needs to combine it with others.
    # Its one table row, cell by cell (the page works out only the share of
    # the mix's total), with the raw P&L the share and the row order read
    name, r = next(grouped.iterrows())
    cells = _category_row_cells(name, r)
    view["row"] = [*(cells[key] for key in _MIX_ROW_CELLS), float(r.pnl)]
    # Its curve by trade type, in dollars (left out when the page could not
    # add it up exactly: _mix_curve)
    curve = _mix_curve(sel, atom, dollars, equity_df, dates, axis, initial_balance, risk_free)
    if curve is not None:
        view["m"] = curve
    return view


# The category-table cells a category · tag view ships for a mix, in order
# (the view's "row" is these and then the raw P&L). The page fills the rest
# of _CATEGORY_ROW itself: the trade count (the view's "n"), the P&L's colour
# (by its sign, as _category_row_cells picks it) and the share of the mix's
# total.
_MIX_ROW_CELLS = ("name", "win", "pnl", "mean", "median")

# How a category · tag view's dollar curve is shipped for a mix: rounded to
# this many decimals (which drops float noise, so a curve of whole cents stays
# short, and leaves a sum of many tags' curves exact to well under a cent),
# and only when it rebuilds the view's own curve to within this many dollars.
_MIX_DECIMALS = 9
_MIX_TOLERANCE_DOLLARS = 1e-6


def _open_capital_from_curve(value: np.ndarray, initial_balance: float,
                             trades: list[BacktestTrade], entry_rows: list[int],
                             exit_rows: list[int], *, floored: bool = True) -> np.ndarray:
    """
    What a curve carries in open trades on each row, worked out from the curve itself.

    A portfolio value is cash plus what is carried in open trades, and the
    cash is the starting balance, less the cost and fees of every trade
    still open, plus the profit of every trade paid out (a trade's payoff
    less its cost and fees is its profit). So the carried value is the curve
    less that cash: value - start + (cost + fees of the trades open) - (the
    profits of the trades paid out). The page's filter script works a mix's
    open capital out the same way (the risk-free hurdle is charged on it),
    from the per-trade arrays a chunk ships ("st", "pf", "en", "ex");
    _mix_curve checks it against _carried_on_days before a view may be mixed.

    Args:
        value (np.ndarray): The curve's portfolio value, one per row.
        initial_balance (float): Starting balance in dollars.
        trades (list[BacktestTrade]): The trades the curve was booked from.
        entry_rows (list[int]): Each trade's entry row on the curve.
        exit_rows (list[int]): Each trade's exit row on the curve.
        floored (bool): Keyword-only. True (default) floors each row at 0, as
            the page does. False returns the figure as worked out, which can
            fall below 0 (a trade dated to pay out before it enters): what
            _mix_curve reads to tell whether a floor would bind.

    Returns:
        np.ndarray: One float per row.
    """
    stake = np.zeros(len(value))
    paid_out = np.zeros(len(value))
    for t, entered, exited in zip(trades, entry_rows, exit_rows, strict=True):
        stake[entered] += t.total_cost + t.fees
        stake[exited] -= t.total_cost + t.fees
        paid_out[exited] += t.profit
    carried = value - initial_balance + np.cumsum(stake) - np.cumsum(paid_out)
    return np.where(carried > 0.0, carried, 0.0) if floored else carried


def _mix_curve(
    sel: list[BacktestTrade],
    rows: tuple[list[int], list[int]],
    dollars: dict[str, np.ndarray],
    equity_df: pd.DataFrame,
    dates: pd.DatetimeIndex,
    axis: pd.DatetimeIndex,
    initial_balance: float,
    risk_free: RiskFreeRates | None,
) -> list[list] | None:
    """
    A category · tag view's curve, by trade type, as the page adds it to other tags' curves.

    The page combines several tags by adding their curves, so each ships its
    running P&L in dollars per trade type (the starting balance plus all of
    them is the view's own curve; one type alone is that type's line). It is
    shipped only when the page can rely on it — otherwise the view carries no
    "m" and the page says a mix is not available there, rather than show a
    wrong figure:
      * the view's curve covers the page's dates exactly, day for day;
      * the starting balance plus the types' dollars rebuilds that curve to
        within _MIX_TOLERANCE_DOLLARS on every day;
      * with risk-free rates on the page, every trade enters and pays out on
        a day of the page, and the open capital worked out from the curve
        (_open_capital_from_curve, the page's own way) equals what the
        hurdle is charged on (_carried_on_days) and is never below zero by
        more than _MIX_TOLERANCE_DOLLARS before any floor. The page floors
        the SUM of a mix's tags at zero, while _carried_on_days floors the
        trades valued at cost and those valued at market separately; with no
        tag below zero no floor binds, and the two are the same sum.

    Args:
        sel (list[BacktestTrade]): The view's trades.
        rows (tuple[list[int], list[int]]): Their (entry rows, exit rows) on
            the page's axis, -1 for a date not on it.
        dollars (dict[str, np.ndarray]): Each trade type's running dollars on
            equity_df's rows (_return_by_trade_type's dollars_out).
        equity_df (pd.DataFrame): The view's curve, cut to the axis' end.
        dates (pd.DatetimeIndex): Its dates.
        axis (pd.DatetimeIndex): The page's shared date axis.
        initial_balance (float): Starting balance in dollars.
        risk_free (RiskFreeRates | None): The page's rates, or None.

    Returns:
        list[list] | None: [[trade type label, sparse series], ...] in
            _TRADE_TYPE_LINES order (each series as _sparse_on_axis writes it,
            to _MIX_DECIMALS), or None when the page cannot rely on it.
    """
    if not dollars or len(dates) != len(axis) or not (dates == axis).all():
        return None
    value = equity_df["portfolio_value"].to_numpy(dtype=float)
    rebuilt = initial_balance + np.sum(list(dollars.values()), axis=0)
    if not np.all(np.isfinite(rebuilt)) or not np.allclose(
            rebuilt, value, rtol=0.0, atol=_MIX_TOLERANCE_DOLLARS):
        return None
    if risk_free is not None:
        entry_rows, exit_rows = rows
        if min(entry_rows) < 0 or min(exit_rows) < 0:
            return None
        derived = _open_capital_from_curve(value, initial_balance, sel, entry_rows, exit_rows,
                                           floored=False)
        # A tag whose own figure dips below zero would be floored there by
        # Python and only in the sum by the page: not offered for mixing
        if not np.all(derived >= -_MIX_TOLERANCE_DOLLARS):
            return None
        # What the hurdle is charged on (_rf_hurdle reads the same figure)
        carried = _carried_on_days(sel, day_numbers(equity_df["date"]))
        if not np.allclose(np.where(derived > 0.0, derived, 0.0), carried, rtol=1e-9,
                           atol=_MIX_TOLERANCE_DOLLARS):
            return None
    return [[label, _sparse_on_axis(dates, dollars[label], axis, _MIX_DECIMALS)]
            for label, _ in _TRADE_TYPE_LINES if label in dollars]


def _list_payload(
    trades: list[BacktestTrade],
    equity_df: pd.DataFrame,
    axis: pd.DatetimeIndex,
    start_date: date,
    initial_balance: float,
    series_categories: dict[str, tuple[str, tuple[str, ...]]] | None,
    k: float | None,
    cat_index: dict[str, int],
    sub_index: dict[tuple[str, str], int],
    strings: _StringTable,
    *,
    heads: _StringTable,
    risk_free: RiskFreeRates | None = None,
    mix_gaps: list | None = None,
) -> dict:
    """
    Compute one distinct trade list's per-trade arrays and every view of it.

    A view exists for the whole list and for each category and category ·
    tag that has at least one trade in it. A slice's equity curve is
    backtester._build_equity_curve over the slice's trades alone — the
    starting balance plus those trades' P&L on the days the run booked it —
    so its return, drawdown and Sharpe are the slice's CONTRIBUTION to the
    run, not a standalone simulation (the sizes are the joint run's).

    The category · tag views partition the list's trades, and the page's
    script combines them into any mix of categories and tags a reader ticks
    (a view per combination would be far too many to ship). Each therefore
    carries its curve in dollars ("m") and the list carries per-trade
    arrays (_mix_trade_arrays). A view that carries "m" leaves out the
    series that are the same curve again (_MIX_CURVE_SERIES) — each one the
    script's arithmetic rebuilds to exactly the values Python computed
    (_curve_series_from_m; one with a value on a rounding tie that would
    round the other way is kept) — and the script works those out from "m"
    when it draws that one tag. When one tag's curve
    cannot be relied on (_mix_curve) or a per-trade figure is not a number,
    no tag of the list carries "m" — each keeps all four series as every
    other view does — and the page says a mix is not available for that list.

    Args:
        trades (list[BacktestTrade]): The band's trades.
        equity_df (pd.DataFrame): The band's own equity curve.
        axis (pd.DatetimeIndex): The page's shared date axis.
        start_date (date): The backtest's start date (a slice's curve opens
            the day before it, like every curve on the page).
        initial_balance (float): Starting balance in dollars.
        series_categories (dict | None): The series-category map.
        k (float | None): The interval discount the trades were sized at, for
            the Kelly scatter (_kelly_points).
        cat_index (dict[str, int]): Category -> its index in the payload.
        sub_index (dict[tuple[str, str], int]): (category, tag) -> its index.
        strings (_StringTable): Where this list's HTML fragments are stored
            (its chunk's own table): category tables and trade-row tails.
        heads (_StringTable): Keyword-only. The table of trade-row heads
            (_trade_row_head) shared by every chunk of the page, each distinct
            head stored once: scenarios that trade one pair at prices that
            read alike share its head.
        risk_free (RiskFreeRates | None): Keyword-only. The rates every
            view's Sharpe and Sortino subtract (_view_payload). None (default)
            subtracts nothing.
        mix_gaps (list | None): Keyword-only. When given, one item is
            appended to it if this list's tags cannot be mixed, so the caller
            can say so once for the whole page. None (default) keeps no count.

    Returns:
        dict: Per-trade arrays "ret" (return in percent), "slip", "hold",
            "kx", "ky" and "kt" (Kelly scatter x, y and escaped hover text),
            the arrays a mix is worked out from (_mix_trade_arrays: "pf",
            "pr", "st", "en", "ex", "mo", "pb", "cp", "ca"), and "views":
            view key ("all", "c<category index>", "s<category · tag index>")
            -> _view_payload (each "s" view with its mix parts: "row", and
            — when the list's tags can be mixed — "m" in place of "eq",
            "total", "types" and "dd", _MIX_CURVE_SERIES, which are that
            same curve: each is left out where the script works exactly
            its values out from "m", _curve_series_from_m, and kept where
            a rounding tie would make it differ).
    """
    kelly_x, kelly_y = _kelly_points(trades, k)
    position = {id(t): i for i, t in enumerate(trades)}
    rows: dict[tuple[int, str], list[int]] = {}

    def row_of(trade: BacktestTrade, which: str) -> list[int]:
        """
        Store a trade's best- or worst-table row once, as its two halves.

        Args:
            trade (BacktestTrade): One of this list's trades.
            which (str): "best" or "worst" (the row's background colour).

        Returns:
            list[int]: [the head's index in `heads`, the tail's in
                `strings`]; head + tail is _trade_row's exact HTML.
        """
        key = (position[id(trade)], which)
        if key not in rows:
            color = _BEST_ROW_COLOR if which == "best" else _WORST_ROW_COLOR
            rows[key] = [heads.add(_trade_row_head(trade, color)),
                         strings.add(_trade_row_tail(trade))]
        return rows[key]

    groups: dict[str, list[int]] = {_ALL_VIEW: list(range(len(trades)))}
    tag_keys: set[str] = set()
    for i, t in enumerate(trades):
        category, tag = _series_labels(t.event_ticker, t.category, series_categories)
        groups.setdefault(f"c{cat_index[category]}", []).append(i)
        tag_key = f"s{sub_index[(category, tag)]}"
        groups.setdefault(tag_key, []).append(i)
        tag_keys.add(tag_key)

    # What the page's script needs, trade by trade, to work out a mix of
    # categories and tags itself (_FILTER_JS's mixView)
    mix = _mix_trade_arrays(trades, axis)
    views = {}
    for key, idx in groups.items():
        sel = [trades[i] for i in idx]
        # A slice's curve comes from backtester's one definition of a curve,
        # over the slice's trades alone: its contribution to the band's run
        curve = (equity_df if key == _ALL_VIEW
                 else _build_equity_curve(sel, start_date, initial_balance))
        # A category · tag view is what a mix is built from: it also carries
        # its curve in dollars, its table row and its rows' trade indexes
        atom = (([mix["en"][i] for i in idx], [mix["ex"][i] for i in idx])
                if key in tag_keys else None)
        views[key] = _view_payload(sel, idx, curve, axis, initial_balance,
                                   series_categories, kelly_x, row_of, strings,
                                   risk_free=risk_free, atom=atom)
    # A mix needs every tag's curve and every figure below to be a number:
    # when one is missing, no tag of this list is offered for mixing
    whole = (all(_is_finite(v) for name in _MIX_FINITE_ARRAYS for v in mix[name])
             and all(v is None or _is_finite(v) for v in mix["cp"]))
    if not whole or any("m" not in views[key] for key in tag_keys):
        for key in tag_keys:
            views[key].pop("m", None)
        if mix_gaps is not None and tag_keys:
            mix_gaps.append(1)
    else:
        # A tag's own curve in dollars ("eq"), its return and type lines and
        # its drawdown are all its "m" curves again: the script works them
        # out from "m" (its whole()), so the same curve is shipped once —
        # each series only where the script's own arithmetic gives exactly
        # the values shipped here (a value on a rounding tie can round the
        # other way from "m", and that series is then kept)
        for key in tag_keys:
            view = views[key]
            rebuilt = _curve_series_from_m(view["m"], len(axis), initial_balance)
            for name in _MIX_CURVE_SERIES:
                if _same_series(view[name], rebuilt[name], len(axis)):
                    del view[name]
    return {
        # The histogram's x values, exactly as _section_diagnostics draws them
        "ret": [t.profit_ratio * 100 for t in trades],
        "slip": [t.slippage for t in trades],
        "hold": [t.holding_days for t in trades],
        "kx": kelly_x, "ky": kelly_y,
        # Hover text renders an HTML subset: escaped like _section_risk's
        "kt": [html.escape(t.title_a[:40]) for t in trades],
        **mix,
        "views": views,
    }


def _case_twins(keys: list) -> list[list[int]]:
    """
    Group the positions of names that differ only in letter case.

    The live filter compares category and tag names without regard to case
    (config.trade_filter, by str.casefold), so two names the page lists
    apart can be one name to it. The page's script reads these groups rather
    than fold case itself, so both sides fold by the same rule.

    Args:
        keys (list): One hashable key per listed name, in list order, equal
            exactly for names the live filter reads as one (a category: its
            case-folded name; a tag: its category's case-folded name and its
            own).

    Returns:
        list[list[int]]: Each group of two or more positions sharing a key,
            ascending, the groups in order of their first position; empty
            when every name is its own.
    """
    groups: dict = {}
    for i, key in enumerate(keys):
        groups.setdefault(key, []).append(i)
    return [group for group in groups.values() if len(group) > 1]


# The series of a view that are its curve once more — the curve in dollars,
# the total return, each trade type's line and the drawdown: a category · tag
# view that ships its curve as "m" leaves out each one the page's script
# works out from "m" exactly (_curve_series_from_m)
_MIX_CURVE_SERIES = ("eq", "total", "types", "dd")


def _sparse_as_floats(sparse: list[list], n: int) -> np.ndarray:
    """
    Put a sparse series back on every day, as floats.

    Args:
        sparse (list[list]): [[axis index, value], ...] (_sparse_on_axis); a
            None value is a gap.
        n (int): The number of days on the page's axis.

    Returns:
        np.ndarray: One float per day (_expand_sparse, the script's
            expand()), NaN in a gap.
    """
    return np.array(_expand_sparse(sparse, n), dtype=float)


def _curve_series_from_m(m: list[list], n: int, initial_balance: float) -> dict:
    """
    The four curve series of a category · tag view, as the page's script works them out.

    The script rebuilds a tag view's curve from its "m" (each trade type's
    running dollars) and derives the series it draws from that (_FILTER_JS's
    addCurves, fallOf and curveSeries). This repeats that arithmetic step
    for step — the same additions in the same order, the same rounding —
    so _list_payload can tell, before leaving a series out, that the script
    will arrive at exactly the values Python would have shipped.

    Args:
        m (list[list]): The view's "m": [[trade type label, sparse running
            dollars], ...] in _TRADE_TYPE_LINES order.
        n (int): The number of days on the page's axis.
        initial_balance (float): Starting balance in dollars, above zero.

    Returns:
        dict: "eq" (the curve in dollars, to cents), "total" (the return in
            percent of the starting balance, to four decimals), "dd" (the
            drawdown from the running peak in percent, to four decimals) —
            each one float per day — and "types" ([(label, that type's
            return line in percent, to four decimals), ...]).
    """
    parts = [(label, _sparse_as_floats(series, n)) for label, series in m]
    pnl = np.zeros(n)
    for _, part in parts:
        pnl = pnl + part
    value = initial_balance + pnl
    peak = np.maximum.accumulate(value)
    return {
        "eq": np.round(value, 2),
        "total": np.round((value / initial_balance - 1) * 100, 4),
        "dd": np.round((value - peak) / peak * 100, 4),
        "types": [(label, np.round(part / initial_balance * 100, 4)) for label, part in parts],
    }


def _same_series(shipped, rebuilt, n: int) -> bool:
    """
    Whether a view's shipped curve series is exactly the one the script would rebuild.

    Args:
        shipped: The view's series as _view_payload ships it: a sparse list,
            or for "types" [[label, sparse list], ...].
        rebuilt: The same series from _curve_series_from_m: one float per
            day, or for "types" [(label, one float per day), ...].
        n (int): The number of days on the page's axis.

    Returns:
        bool: True only when every day's value is equal (and, for "types",
            the labels are the same in the same order). A gap never is.
    """
    if isinstance(rebuilt, list):
        return (len(shipped) == len(rebuilt)
                and all(label == mine and np.array_equal(_sparse_as_floats(series, n), values)
                        for (label, series), (mine, values) in zip(shipped, rebuilt, strict=True)))
    return bool(np.array_equal(_sparse_as_floats(shipped, n), rebuilt))

# The per-trade arrays of a mix that must hold a finite number for every trade
# (the calibration pair "cp" / "ca" is null for a trade with no mid spread, any
# pair type but time-series, which the page is never handed)
_MIX_FINITE_ARRAYS = ("pf", "pr", "st", "mo")


def _is_finite(value) -> bool:
    """
    Whether a value is a finite number.

    Args:
        value: Anything a per-trade array may hold.

    Returns:
        bool: False for None, a NaN, an infinity or anything that is not a number.
    """
    try:
        return math.isfinite(value)
    except TypeError:
        return False


def _mix_trade_arrays(trades: list[BacktestTrade], axis: pd.DatetimeIndex) -> dict:
    """
    One trade list's per-trade figures the page needs to work out a mix itself.

    The page shows a mix of several categories and tags by combining their
    category · tag views; whatever cannot be added up from those views it
    computes from these arrays, restricted to the mix's trades, by the same
    rules the Python helpers follow (each named below).

    Args:
        trades (list[BacktestTrade]): The list's trades, in order.
        axis (pd.DatetimeIndex): The page's shared date axis.

    Returns:
        dict: One entry per trade in each of "pf" (profit in dollars), "pr"
            (profit_ratio: _performance_kpis' mean and median), "st" (the
            fee-inclusive stake, total_cost + fees: _capital_deployed), "en"
            and "ex" (the entry and exit date's row on the axis, -1 for a
            date not on it: _capital_deployed, and — with "st" and "pf" — the
            open capital the risk-free hurdle is charged on,
            _open_capital_from_curve), "mo" (the entry month as year x 12 +
            month - 1, None for a missing date: _decomposition_frame's
            month), "pb" (the entry-price bucket's index in
            _PRICE_BUCKET_LABELS, -1 for none: _decomposition_aggregates'
            buckets), and "cp" / "ca" (a time-series trade's
            spread-calibration prediction and outcome, _spread_observations;
            None for any other trade).
    """
    row_of_day = {d.toordinal(): i for i, d in enumerate(axis.date)}
    # The same right-closed buckets _decomposition_aggregates cuts entry_pA into
    buckets = (pd.cut(pd.Series([t.entry_pA for t in trades], dtype=float),
                      bins=_PRICE_BUCKET_BINS, labels=_PRICE_BUCKET_LABELS).cat.codes.tolist()
               if trades else [])
    # One observation for a time-series trade, none for any other
    observed = [_spread_observations([t]) for t in trades]
    return {
        "pf": [t.profit for t in trades],
        "pr": [t.profit_ratio for t in trades],
        # The fee-inclusive stake, as _deployed_on_days adds it up
        "st": [t.total_cost + t.fees for t in trades],
        "en": [row_of_day.get(_trade_day(t.entry_date), -1) for t in trades],
        "ex": [row_of_day.get(_trade_day(t.exit_date), -1) for t in trades],
        "mo": [t.entry_date.year * 12 + t.entry_date.month - 1
               if isinstance(t.entry_date, date) else None for t in trades],
        "pb": [int(code) for code in buckets],
        "cp": [obs[0][0] if obs else None for obs in observed],
        "ca": [obs[0][1] if obs else None for obs in observed],
    }


def _mix_base(axis: pd.DatetimeIndex, initial_balance: float,
              risk_free: RiskFreeRates | None) -> dict:
    """
    What the page's script needs, besides a chunk, to work out a mix itself.

    A mix of several categories and tags has no view of its own (there are
    far too many combinations), so the script builds one from the category ·
    tag views of the chunk on screen. Every constant, colour and piece of
    markup it needs for that is Python's, shipped here once, so the script
    spells none of its own: each entry names the helper whose rule the
    script follows.

    Args:
        axis (pd.DatetimeIndex): The page's shared date axis.
        initial_balance (float): Starting balance in dollars.
        risk_free (RiskFreeRates | None): The page's rates, or None.

    Returns:
        dict: "start" (the starting balance every curve opens at); "rf" (the
            annual risk-free rate in force on each day of the axis, as change
            points [[row, rate], ...], or None without rates: _rf_hurdle's
            rate); "flat" (config.FLAT_RETURN_TOLERANCE: _varies) and "year"
            (config.CALENDAR_DAYS_PER_YEAR: _sharpe, _sortino); "profit" and
            "loss" (_pnl_colors); "khat_delta" (_KHAT_DELTA_COLORS); "types"
            (the trade-type labels, in _TRADE_TYPE_LINES order); "buckets"
            (_PRICE_BUCKET_LABELS); "bins" (the reliability diagram's bin
            edges), "marker" (_CALIBRATION_MARKER) and "log_clip"
            (_LOG_LOSS_CLIP); "top" (_BEST_WORST_ROWS); "sub_height"
            (_SUBCATEGORY_HEIGHT); "k11" (_ONE_TO_ONE); "row", "table_head"
            and "table_foot" (the category table's templates) with "cells"
            (the order of a view's "row" cells, _MIX_ROW_CELLS); "none" (what
            an undefined figure reads as); "sep"
            (config.TAG_SCOPE_SEPARATOR, between a category and its tag in a
            name, as the live filter ties a tag to its category); and "names"
            (_SELECTION_NAMES_SHOWN: how many ticked names the summary line
            spells out).
    """
    rates = None
    if risk_free is not None:
        # The latest auction on or before each day of the axis (zeros when
        # the rates are unavailable), kept where it changes
        annual = risk_free.annual_on_days(day_numbers(axis))
        rates = [[i, float(rate)] for i, rate in enumerate(annual)
                 if i == 0 or rate != annual[i - 1]]
    return {
        "start": initial_balance,
        "rf": rates,
        "flat": FLAT_RETURN_TOLERANCE,
        "year": CALENDAR_DAYS_PER_YEAR,
        "profit": _COLORS["profit"],
        "loss": _COLORS["loss"],
        "khat_delta": list(_KHAT_DELTA_COLORS),
        "types": [label for label, _ in _TRADE_TYPE_LINES],
        "buckets": list(_PRICE_BUCKET_LABELS),
        "bins": [float(edge) for edge in np.linspace(0, 1, _CALIBRATION_BINS + 1)],
        "marker": list(_CALIBRATION_MARKER),
        "log_clip": _LOG_LOSS_CLIP,
        "top": _BEST_WORST_ROWS,
        "sub_height": list(_SUBCATEGORY_HEIGHT),
        "k11": list(_ONE_TO_ONE),
        "row": _CATEGORY_ROW,
        "table_head": _CATEGORY_TABLE_HEAD,
        "table_foot": _CATEGORY_TABLE_FOOT,
        "cells": list(_MIX_ROW_CELLS),
        "none": _NO_FIGURE,
        "sep": TAG_SCOPE_SEPARATOR,
        "names": _SELECTION_NAMES_SHOWN,
    }


def _filter_payload(
    source: _GridSource,
    chunks: _ChunkVisitor,
    start_date: date,
    initial_balance: float,
    series_categories: dict[str, tuple[str, tuple[str, ...]]] | None,
    *,
    kd: dict | None = None,
    tainted: bool = False,
    explorer: bool = False,
    explorer_caps: bool = True,
    explorer_tiers: bool = True,
    sync: dict | None = None,
    rebalance_state: str = "not simulated",
    sell: _SellGrid | None = None,
    sell_state: str = "not simulated",
    sidecar_dir: str | None = None,
    inline_chunks: int | None = None,
    move_state: str = "not simulated",
    maturity_state: str = "not simulated",
    close_state: str | None = None,
) -> dict:
    """
    Build the base data block the page's filter bar and script read on load.

    Everything a selection needs except its trade list: the page's axis, the
    scenario axes (band, k, size cap) and which chunk each scenario's list is
    in (the grid _ChunkVisitor filled — equal lists at an equal k share one),
    the labels, the templates, the drawing styles, the shared trade-row heads
    and the k-hat breakdown per band (with every group's k-hat − k per k,
    which the performance section's k-hat cards read), and the
    interval-discount section's data at every k and cap — and, when the
    grid carries a tier-floors-off family (source.tier_binds), the same for
    the Tier floors choice: the off grid (chunks.off_grid(): a binding band's
    own off chunks, every other band's tier-on ones), each band's off name
    and phrase, and its off k-hat breakdown. When the grid carries the
    Rebalance family (source.rebalance_cell) and the walk simulated it, the
    Rebalance grid (chunks.rebalance_grid()), with the tier-floors-off view
    too its tier-off twin (chunks.rebalance_off_grid()), and, when the walk
    read its minimum price movements, their grids (chunks.move_grid(),
    move_off_grid()), and its "Rebalance until" choices', when it read
    those (chunks.maturity_grid(), maturity_off_grid()). When the run
    carried other "Skip if closing within" choices (close_state not None),
    each choice's grids too (chunks.close_grids(), close_off_grids()), which
    the bar's "Skip if closing within" select draws, and the words the
    page's script needs for them (_close_text). The lists themselves
    are the chunks, each packed on its own: the script inflates one only
    when a reader chooses that scenario, and only the first (the page's own
    run) is in the page, the others being files beside it (inline_chunks,
    sidecar_dir), so the page's load cost does not grow with the grid.

    Args:
        source (_GridSource): The grid actually walked (_walk_grid's return).
        chunks (_ChunkVisitor): The chunk visitor that walked it.
        start_date (date): The backtest's start date.
        initial_balance (float): Starting balance in dollars.
        series_categories (dict | None): The series-category map.
        kd (dict | None): Keyword-only. The interval-discount section's data
            (_KdVisitor.payload), shipped as "kd" without its "dates" (the
            block's own "dates" are the same axis); None (default) ships
            null, the script then leaves that section as Python drew it, and
            the summary line's closing sentence says the bar does not reach
            it (_bar_reach).
        tainted (bool): Keyword-only. Whether the run's outcome-label census
            fell below its floor (_coverage_tainted): decides the colour of a
            known k-hat on the performance section's card
            ("styles.khat_card").
        explorer (bool): Keyword-only. Whether the page carries the scenario
            explorer's grid and script, whose selects follow the bar's
            scenario (the page's script calls window.dashScenarioSelect
            whenever it is defined). False (default) says the bar reaches no
            explorer grid (_bar_reach).
        explorer_caps (bool): Keyword-only. Whether the explorer's size-cap
            axis is this grid's, so its cap select follows the bar's too;
            False says the explorer follows the bar's band and k only (its
            data was rebuilt at the run's own cap). True (default).
        explorer_tiers (bool): Keyword-only. Whether the explorer follows the
            bar's Tier floors choice; False says it does not (_bar_reach).
            True (default).
        sync (dict | None): Keyword-only. What the bar tells the live
            dashboard's Trading tab besides the scenario on screen
            (_sync_target): the tab page's addresses, the source note, the
            defaults server's limits on one proposal and whether the saved
            defaults rebalance, whether they sell and whether they filter by
            category or tag. None (default) ships null, and the script then
            tells the Trading tab nothing and listens to nothing.
        rebalance_state (str): Keyword-only. Why the page has no Rebalance
            view when it has none: "not simulated" (the run carried no such
            family: the note reads "(not simulated in this backtest)") or
            "unavailable" (it carried one the page could not use or build:
            "(not available on this page; see the log)"). Ignored when the
            page has the view, whose state is then "shown". "not simulated"
            (default).
        sell (_SellGrid | None): Keyword-only. The Sell view's data
            (_build_sell_grid); None (default), or one with no index, ships no
            Sell view. Its blocks are not part of this payload: the page
            writes them beside it (generate_dashboard).
        sell_state (str): Keyword-only. Why the page has no Sell view when it
            has none, worded as rebalance_state is ("not simulated" or
            "unavailable"); ignored when it has one. "not simulated" (default).
        sidecar_dir (str | None): Keyword-only. The build's folder of chunk
            files, relative to the page ("backtest_dashboard_files/<build
            id>"), which the script loads every chunk at or past
            "inline_chunks" from; None (default) for a page with no chunk
            file.
        inline_chunks (int | None): Keyword-only. How many chunks, from id 0,
            the page holds itself; the script loads every other from a file
            in sidecar_dir. None (default) is every chunk the visitor
            packed, so a caller with no folder keeps all of them in the page.
        move_state (str): Keyword-only. Why the page has no view of the
            Rebalance family's minimum price movements when it has none:
            "not simulated" (the run's family carried no minimum) or
            "unavailable" (it carried some, and the page could not read
            them or has no Rebalance view to show them beside); ignored when
            it has the view. "not simulated" (default).
        maturity_state (str): Keyword-only. The same for the family's
            "Rebalance until" choices: "not simulated" (the run's family
            carried none) or "unavailable" (it carried some, and the page
            could not read them or has no Rebalance view to show them
            beside); ignored when it has the view. "not simulated" (default).
        close_state (str | None): Keyword-only. Whether the run carried other
            "Skip if closing within" choices (BacktestSweep.close_sweep):
            None (default) when it carried none, and the block then has no
            key for them at all; else what the block says when no
            choice has a view, "unavailable" (the page could not use or read
            them; the log says why). Ignored when one has a view: "shown".

    Returns:
        dict: "dates" (the shared axis, ISO dates), "bands" ([{label,
            option, where, value}] — _band_option's label, the Spread band
            select's option text (" (primary)" on the primary), _band_where's
            phrase and the band itself as [floor, ceiling], null for a band
            not recorded), "bands_off" (null without a tier-floors-off
            family, else [{label, option, where}] per band — backtester._band_label's bare
            "floor-ceiling", its option text and _tier_off_where's phrase),
            "tier_binds" (null, or per band whether the tiers bind there),
            "grid_off" (null, or [band][k][cap] -> chunk id or null — the
            tier-off grid, chunks.off_grid()), "ks"
            and "caps" ([{label, text, value}]: the select's option, the
            summary phrase's words and the value itself), "primary" ([band,
            k, cap] indexes of the page as rendered), "grid" ([band][k][cap]
            -> chunk id or null), "rows" (the shared trade-row heads),
            "categories" (sorted names), "subcats" ([[category index, tag],
            ...], sorted), "tag_twins" and "category_twins" (_case_twins: the
            indexes of tags, and of categories, whose names differ only in
            letter case — one name to the live filter, two tags being one
            when their categories are too; the script ticks such tags
            together, and leaves out or keeps such categories together),
            "empty"
            (the view of a selection with no trade — a flat curve,
            referencing no string), "mix" (_mix_base: what the
            script works a mix of categories and tags out with), "text" (the templates:
            _SUMMARY_TEMPLATES — its "unfiltered" sentence chosen by kd,
            explorer and explorer_caps (_bar_reach), then closed by one
            sentence per view the page has: _CLOSE_REACH when some other
            "Skip if closing within" choice has a view, then _REBALANCE_REACH, or
            _MOVE_REACH in its place when the page also shows the minimum
            price movements, or _until_reach's when it also shows the
            "Rebalance until" choices, then _SELL_REACH (each one's
            _NO_EXPLORER twin without the explorer) — _SYNC_BLOCKED_TEXT and
            _SYNC_APPLY_TEXT, the notes on what the Trading tab cannot
            follow or the bar cannot show, with "sync_too_long" worded from
            the sync target's limits (_sync_too_long_text) — _KHAT_TEXT and
            _CALIBRATION_TEXT), "styles" (the trade-type
            lines' and the k-hat bars' drawing, the k-hat chart's height
            formula and reference line, the KPI cards' default colour and a
            known k-hat's card colour), "khat" (_khat_band per band, in band
            order, every group carrying "delta" per k), "khat_off" (null, or
            the same per band with the tier floors off: a binding band's
            tier-off calibration, every other band's own), "khat_blank" (the
            table cells of a group with no k-hat), "khat_t" (_khat_t_table:
            the Student-t quantile of the k-hat interval by degrees of
            freedom), "kd" and "sync" (both above), "sync_refused"
            (_sync_refused: the categories and tags the bar never proposes),
            the Rebalance view's: "grid_rebalance" (null, or
            [band][k][cap] -> chunk id or null: the scenario with held pairs
            topped up to and sold down to their Kelly size,
            chunks.rebalance_grid()), "grid_rebalance_off" (the same with the
            tier floors off, only with both views,
            chunks.rebalance_off_grid()) and "rebalance_state" ("shown",
            else rebalance_state); the view of that family's minimum price
            movements: "moves" ([{label, phrase, value}] per minimum —
            _move_option's "10c", _move_phrase's words after the Rebalance
            phrase and the minimum itself in dollars; [] without the view),
            "grid_move" (null without the view, else [band][k][cap] -> null
            where every minimum shows that scenario's "grid_rebalance"
            chunk, else one chunk id per minimum, in "moves" order —
            chunks.move_grid()), "grid_move_off" (the same beside
            "grid_rebalance_off", null wherever that grid is) and
            "move_state" ("shown", else move_state); the data of that
            family's "Rebalance until" choices: "maturity" ([{label, phrase,
            value}] per choice besides "maturity" — _until_option's "7 days
            before", _until_phrase's words after the Rebalance and minimum
            phrases and the days themselves; [] without the view),
            "grid_maturity" (null without the view, else [band][k][cap] ->
            null where every choice at every minimum shows that scenario's
            movement view — its "grid_move" chunk at that minimum, or its
            "grid_rebalance" chunk with no minimum or where that cell is
            null — else [choice, in "maturity" order][0 for no minimum, i +
            1 for "moves"[i]] -> chunk id, one id per choice when the page
            has no minimums — chunks.maturity_grid()), "grid_maturity_off"
            (the same beside "grid_move_off" and "grid_rebalance_off", null
            wherever "grid_rebalance_off" is) and "maturity_state" ("shown",
            else maturity_state); only when close_state is not None, the
            data of the other "Skip if closing within" choices, which the
            bar's select of that name draws: "close" (every choice the run worked out
            besides its own, ascending, in the menu's own values — whole
            days, 0 for off — a choice whose results could not be read
            included; [] when the run worked out no other choice, or its
            choices do not fit the page's grid or cannot be read),
            "close_own" (the run's own choice, 0 for off, whose results are
            "grid"'s; null with "close" []), "grid_close"
            ([choice, in "close" order] -> null for a choice with no view,
            else [band][k][cap] -> chunk id or null —
            chunks.close_grids()), "grid_close_off" (null without the
            tier-floors-off view, else per choice null or [band][k][cap] ->
            chunk id or null: a binding band's own tier-off chunks, every
            other band's that choice's "grid_close" row —
            chunks.close_off_grids()), "close_state" ("shown" when some
            choice has a view, else close_state) and "close_text"
            (_close_text: the setting's name, each choice's words and
            summary phrase, the grey note at any choice but the run's own
            and the red note's two templates); and the Sell view's:
            "sell_blocks" (null without the view, else [Tier floors 0 on / 1
            off][band] -> the number i of the packed block "dash-sell-<i>"
            holding that band's chunk ids ([k][cap] -> one id per sell level
            and minimum of days), or null — _SellGrid.index),
            "sell_levels" and "sell_days" ([{label, phrase, value}] per level
            and per minimum of days, [] without the view), "sell_state"
            ("shown", else sell_state), "inline_chunks" (how many chunks the
            page holds itself: every id from there on is a file in the
            sidecar folder) and "sidecar_dir" (above).
    """
    axis = chunks.axis
    pb, pk, pc = source.primary
    # A selection with no trade: the flat curve backtester draws for no trade
    # (its ratios read 0.0 at any rate: _varies)
    empty = _view_payload([], [], _build_equity_curve([], start_date, initial_balance),
                          axis, initial_balance, series_categories, [], None, _StringTable(),
                          risk_free=chunks.risk_free)
    binds = source.tier_binds
    grid_off = chunks.off_grid()
    # Without an off grid (no family, or no chunk for it) there is no off view
    off_view = binds is not None and grid_off is not None
    sell_view = sell is not None and sell.index is not None
    # Only a grid the walk actually walked with the Rebalance family can show
    # it: a source the walk stripped of it (a rebalancing cell failed) has none
    grid_rebalance = chunks.rebalance_grid() if source.rebalance_cell is not None else None
    rebalance_view = grid_rebalance is not None
    # Each rebalancing scenario at every minimum price movement, only from a
    # grid whose walk read them: a grid of nothing but nulls is still the view
    # (no minimum changed any run), while a walk that could not read them has
    # none
    grid_move = (chunks.move_grid()
                 if (rebalance_view and source.move_cell is not None) else None)
    move_view = grid_move is not None
    # ... and at every "Rebalance until" choice, only from a grid whose walk
    # read them to the end (it strips the reader otherwise), beside a
    # minimum-price-movement view whenever the family has minimums
    grid_maturity = (chunks.maturity_grid()
                     if (rebalance_view and source.maturity_cell is not None
                         and (move_view or not source.moves)) else None)
    maturity_view = grid_maturity is not None
    # The other "Skip if closing within" choices: each one's grid, null for a
    # choice the page has no view of, read only when the run carried them;
    # the bar's select offers them when one has a view
    grid_close = chunks.close_grids() if close_state is not None else []
    close_view = any(grid is not None for grid in grid_close)
    # Per band, its k-hat population broken down like its trades
    # (_khat_band) — each group with its k-hat − k, Brier score and log loss
    # at every k of the bar, for the performance section's cards
    khat = [_khat_band(source.calibrations.get(band), series_categories,
                       chunks.cat_index, chunks.sub_index, ks=source.ks)
            for band in source.bands]
    # The same with the tier floors off: a binding band regroups its
    # tier-off run's calibration, every other band its own
    khat_off = (None if not off_view else
                [_khat_band(source.off_calibrations.get(band) if binds[i]
                            else source.calibrations.get(band),
                            series_categories, chunks.cat_index, chunks.sub_index,
                            ks=source.ks)
                 for i, band in enumerate(source.bands)])
    return {
        "dates": [d.date().isoformat() for d in axis],
        "bands": [{"label": _band_option(band),
                   "option": _band_option(band) + (" (primary)" if i == pb else ""),
                   "where": _band_where(_band_option(band), i == pb, band is not None),
                   # The band itself: the spread_min and spread_max the bar tells
                   # the Trading tab, and the values a proposal is matched on
                   "value": None if band is None else [band[0], band[1]]}
                  for i, band in enumerate(source.bands)],
        # Each band as the Tier floors choice "off" names it: with the tiers
        # off its floor alone gated it, so backtester's bare "floor-ceiling"
        "bands_off": (None if not off_view else
                      [{"label": _band_label(band),
                        "option": _band_label(band) + (" (primary)" if i == pb else ""),
                        "where": _tier_off_where(_band_label(band), i == pb, not binds[i])}
                       for i, band in enumerate(source.bands)]),
        "tier_binds": None if not off_view else list(binds),
        "grid_off": grid_off if off_view else None,
        "ks": [{"label": _k_option(k), "text": _k_text(k), "value": k} for k in source.ks],
        "caps": [{"label": _cap_option(cap), "text": _cap_text(cap), "value": cap}
                 for cap in source.caps],
        "primary": [pb, pk, pc],
        "grid": chunks.grid,
        "rows": chunks.heads.items,
        "categories": chunks.categories,
        "subcats": [[chunks.cat_index[c], tag] for c, tag in chunks.subcats],
        # Names the live filter reads as one (it ignores letter case): tags
        # (their categories folded too), which the script ticks together,
        # and categories, which it leaves out or keeps together
        "tag_twins": _case_twins([(c.casefold(), tag.casefold())
                                  for c, tag in chunks.subcats]),
        "category_twins": _case_twins([c.casefold() for c in chunks.categories]),
        "empty": empty,
        # What the script needs, besides a chunk, to work out a mix of
        # several categories and tags itself
        "mix": _mix_base(axis, initial_balance, chunks.risk_free),
        # The summary line's closing sentence says what the bar reaches on
        # THIS page: the interval-discount section follows its k and cap only
        # when that section's data was built (kd), and the scenario explorer's
        # selects only when the page carries its grid (explorer) — its cap
        # select only when its cap axis is this grid's (explorer_caps)
        "text": {**_SUMMARY_TEMPLATES, **_SYNC_BLOCKED_TEXT,
                 **_SYNC_APPLY_TEXT,
                 "sync_too_long": _sync_too_long_text(sync or _sync_limits()),
                 **_KHAT_TEXT,
                 **_CALIBRATION_TEXT,
                 "unfiltered": " " + _bar_reach(kd is not None, explorer,
                                                explorer_caps=explorer_caps,
                                                explorer_tiers=explorer_tiers)
                 # "Skip if closing within", where the page shows its other
                 # choices (no sentence otherwise, so a page whose run
                 # worked out none keeps its words)
                 + ("" if not close_view else
                    " " + (_CLOSE_REACH if explorer else _CLOSE_REACH_NO_EXPLORER))
                 # Rebalance alone, or with Min. price movement where the
                 # page shows the minimums too, and with "Rebalance until"
                 # where it shows the choices
                 + ("" if not rebalance_view else " " + (
                     _until_reach(move_view, explorer) if maturity_view else
                     (_MOVE_REACH if explorer else _MOVE_REACH_NO_EXPLORER)
                     if move_view else
                     (_REBALANCE_REACH if explorer else _REBALANCE_REACH_NO_EXPLORER)))
                 + ("" if not sell_view else
                    " " + (_SELL_REACH if explorer else _SELL_REACH_NO_EXPLORER))},
        "styles": {"types": {label: {"color": color, "width": _TYPE_LINE_WIDTH,
                                     "dash": _TYPE_LINE_DASH}
                             for label, color in _TRADE_TYPE_LINES},
                   # The k-hat chart's bars — the grouping's whole population,
                   # the filter's current choice, every other group — its
                   # height formula (_khat_chart_height) and its reference
                   # line at the selected k (_KHAT_REF_LINE)
                   "khat": {"all": _COLORS["naive"], "selected": _COLORS["sp500"],
                            "bar": _COLORS["strategy"]},
                   "khat_height": list(_KHAT_HEIGHT),
                   "khat_ref": _KHAT_REF_LINE,
                   "kpi_default": _KPI_DEFAULT_COLOR,
                   # A known k-hat on the performance section's card: the
                   # colour _khat_kpis gives it (red on a tainted corpus)
                   "khat_card": _khat_card_color(tainted)},
        # The k-hat breakdown per band (above), with the tier floors on and
        # off, and the cells of a group with none
        "khat": khat,
        "khat_off": khat_off,
        "khat_blank": _khat_cells(None),
        # The Student-t quantile of the k-hat confidence interval for each
        # count of events the script can meet (index = degrees of freedom),
        # so the script looks it up rather than computing it
        "khat_t": _khat_t_table(khat + (khat_off or [])),
        # The interval-discount section at every k and cap (the page's axis
        # is "dates" above, so the section's own copy of it is not shipped)
        "kd": None if kd is None else {key: value for key, value in kd.items()
                                       if key != "dates"},
        # What the bar tells the Trading tab besides the scenario on screen,
        # and where it talks
        "sync": sync,
        # The categories and tags (indexes into "categories" and "subcats")
        # whose names the defaults server would refuse as live exclusions:
        # the bar never proposes one
        "sync_refused": _sync_refused(chunks.categories, chunks.subcats),
        # The Rebalance view: its grid, its tier-floors-off twin (null without
        # the tier-off view too) and why a page has none
        "grid_rebalance": grid_rebalance,
        "grid_rebalance_off": (chunks.rebalance_off_grid()
                               if (rebalance_view and off_view) else None),
        "rebalance_state": "shown" if rebalance_view else rebalance_state,
        # The same scenarios at each minimum price movement: the minimums'
        # names, each Rebalance grid's chunk ids per minimum (a null cell:
        # every minimum shows the Rebalance cell; a null grid wherever its
        # Rebalance grid is null), and why a page has none
        "moves": ([{"label": _move_option(move), "phrase": _move_phrase(move),
                    "value": move} for move in source.moves] if move_view else []),
        "grid_move": grid_move,
        "grid_move_off": chunks.move_off_grid() if (move_view and off_view) else None,
        "move_state": "shown" if move_view else move_state,
        # The same scenarios at each "Rebalance until" choice and minimum: the
        # choices' names, each scenario's chunk id per (choice, minimum) (a
        # null cell: every one shows the movement view's chunk) and why a
        # page has none. The select is rendered shut on every page
        "maturity": ([{"label": _until_option(days), "phrase": _until_phrase(days),
                       "value": days} for days in source.maturity_days]
                     if maturity_view else []),
        "grid_maturity": grid_maturity,
        "grid_maturity_off": (chunks.maturity_off_grid()
                              if (maturity_view and off_view) else None),
        "maturity_state": "shown" if maturity_view else maturity_state,
        # The other "Skip if closing within" choices, only when the run
        # carried them (no key at all otherwise): the choices in
        # the menu's own values, the run's own, each choice's grid and its
        # tier-floors-off twin (null without that view), why a page has
        # none, and the words the page's script needs for them (its summary
        # phrases, the grey note at another choice and the red note's)
        **({} if close_state is None else {
            "close": list(source.close_days),
            "close_own": source.close_own,
            "grid_close": grid_close,
            "grid_close_off": chunks.close_off_grids() if off_view else None,
            "close_state": "shown" if close_view else close_state,
            "close_text": _close_text(list(source.close_days)),
        }),
        # The Sell view: which packed block holds each band's chunk ids
        # (null without the view), the levels' and minimums' names, and why a
        # page has none
        "sell_blocks": sell.index if sell_view else None,
        "sell_levels": sell.levels if sell_view else [],
        "sell_days": sell.days if sell_view else [],
        "sell_state": "shown" if sell_view else sell_state,
        # Every chunk id from here on is a file in sidecar_dir
        "inline_chunks": len(chunks.chunks) if inline_chunks is None else inline_chunks,
        "sidecar_dir": sidecar_dir,
    }


def _trade_count(n: int) -> str:
    """
    Count trades in words, as the summary line does.

    Args:
        n (int): A number of trades.

    Returns:
        str: "1 trade" or "N trades" (the filter script's trades() is the same).
    """
    return f"{n} trade" if n == 1 else f"{n} trades"


def _band_where(label: str, primary: bool, recorded: bool) -> str:
    """
    Name a spread band on the page, as the filter bar's summary line reads it.

    Args:
        label (str): The band's label.
        primary (bool): Whether it is the run's primary band.
        recorded (bool): Whether the run recorded a band at all (False for a
            dashboard built without a sweep, or from a hand-built one).

    Returns:
        str: "the primary spread band <label>" or "spread band <label>"; "the
            primary spread band (not recorded)" when no band was recorded.
    """
    if not recorded:
        return "the primary spread band (not recorded)"
    which = "the primary spread band" if primary else "spread band"
    return f"{which} {label}"


def _scenario_phrase(where: str, k_text: str, cap_text: str) -> str:
    """
    Name the run a scenario choice shows: its band, its k and its size cap.

    Fills _SUMMARY_TEMPLATES["scenario"], the template the page's script
    fills for every other scenario (D.text.scenario).

    Args:
        where (str): The band's _band_where phrase.
        k_text (str): The k's _k_text ("k = 0.75", or "k not recorded").
        cap_text (str): The cap's _cap_text ("20% cap per trade", "no
            per-trade cap", or "cap not recorded").

    Returns:
        str: e.g. "the primary spread band max(tier,0)-1, k = 0.75, 20% cap
            per trade".
    """
    return _SUMMARY_TEMPLATES["scenario"].format(where=where, k=k_text, cap=cap_text)


def _tier_off_where(label: str, primary: bool, same_as_tier_on: bool) -> str:
    """
    Name a spread band's tier-floors-off run, as _band_where names its run.

    Args:
        label (str): The band's tier-off label (backtester._band_label's
            "0.2-0.6": with the tiers off, the floor is the only floor).
        primary (bool): Whether it is the run's primary band.
        same_as_tier_on (bool): Whether the tiers never bind at this band, so
            its tier-off run IS its tier-on run (_GridSource.tier_binds False
            there).

    Returns:
        str: "spread band 0.2-0.6 with the 0.15/0.30 tier floors off" ("the
            primary spread band ..." on the primary), plus " (they never bind
            at this band: its run with them on)" where the tiers never bind.
    """
    which = "the primary spread band" if primary else "spread band"
    where = f"{which} {label} with the {_TIER_FLOORS} tier floors off"
    if same_as_tier_on:
        where += " (they never bind at this band: its run with them on)"
    return where


def _filter_summary_text(text: dict, scenario: str, primary: bool,
                         selection: str | None, n: int, n_band: int, *,
                         note: str | None = None, mix: bool = False,
                         rebalance: bool = False, none_kept: bool = False) -> str:
    """
    Say, under the filter bar, what the page is showing.

    Fills the same templates the page's script fills for every other
    selection (_FILTER_JS's summary(), from D.text); this renders the
    primary scenario's unfiltered view, so the page reads correctly before
    anything is chosen.

    Args:
        text (dict): The templates (_SUMMARY_TEMPLATES, as the payload
            carries them).
        scenario (str): The scenario's _scenario_phrase (with the tier
            floors off, its band's _tier_off_where in it).
        primary (bool): Whether it is the run's primary scenario (band, k
            and size cap all the run's own, with the tier floors on — or off
            at a band where they never bind).
        selection (str | None): The menus' ticks as _selection_name names
            them ("Sports excluded", "only Sports · Basketball"), or None for
            the whole run.
        n (int): Trades in the selection.
        n_band (int): Trades in the whole run at that scenario.
        note (str | None): Keyword-only. The whole-run view's closing note —
            the key of a template, as the script picks it: "other_scenario"
            for another band, k or size cap, "other_run" for the primary
            band, k and cap with the tier floors off where they bind. None
            (default) applies the tier-on rule: "other_scenario" on every
            scenario but the primary, nothing on it.
        mix (bool): Keyword-only. Whether the selection is a mix the page
            worked out itself from several tags' figures: a slice's line then
            gains the "mix_note" template, as the script adds it. False
            (default).
        rebalance (bool): Keyword-only. Whether the Rebalance choice is yes:
            the line then gains the "rebalance_note" template (what an added
            purchase and a part sold count as) before its closing reach
            sentence, as the script adds it. False (default).
        none_kept (bool): Keyword-only. Whether nothing is left (every
            category left out, or every tag of those kept ticked): the line
            is then the "none_kept" template in a slice's place (selection
            is not read), as the script writes it. False (default).

    Returns:
        str: Plain text — escape it before putting it in HTML.
    """
    if none_kept:
        out = text["none_kept"].format(scenario=scenario)
    elif selection is None:
        out = text["all"].format(scenario=scenario, count=_trade_count(n))
        closing = note if note is not None else (None if primary else "other_scenario")
        if closing is not None:
            out += text[closing]
    else:
        out = text["slice"].format(scenario=scenario, selection=selection, n=n,
                                   band_count=_trade_count(n_band))
        out += text["mix_note"] if mix else ""
    return out + (text["rebalance_note"] if rebalance else "") + text["unfiltered"]


def _selection_name(kept: list[tuple[str, list[str]]], excluded: list[str],
                    text: dict | None = None, *,
                    tag_counts: dict[str, int] | None = None) -> str:
    """
    Name the menus' ticks, as the summary line does.

    A kept category every one of whose tags is ticked has nothing left, so
    it is named as left out, after the categories ticked in the Exclude
    categories menu (in the order kept lists them). Every category left out
    reads as "sel_none". While no more categories remain than are left out,
    the categories remaining are named ("sel_only"): a category's own name
    ("Economics") where no tag of it is ticked, else the category except
    its ticked tags ("sel_less"), the names joined by "sel_join" when one of
    them names tags (cut by "only_more"), else by "names_join" (cut by
    "names_more"). Otherwise the categories left out ("sel_excluded"), then
    each remaining category with ticked tags except them ("sel_less"), the
    parts joined by "sel_join" (cut by "sel_more"). A tag ticked counts only
    in its own category (a case twin's tag of the same name is ticked with
    it, and named under its own category). Up to _SELECTION_NAMES_SHOWN
    names of a list are spelled out, past that the first few and how many
    more: "names_more" for categories, "tag_more" or "tags_more" for tags.
    The page's script builds the same string from the same templates
    (D.text; its selectionName), which the tests check it against.

    Args:
        kept (list[tuple[str, list[str]]]): Each category not ticked in the
            Exclude categories menu, in menu order, with the names of the
            tags ticked in it (empty when none is).
        excluded (list[str]): The categories ticked in the Exclude
            categories menu, in menu order. At least one category is left
            out or one tag ticked.
        text (dict | None): The templates (the payload's "text"); None
            (default) reads _SUMMARY_TEMPLATES.
        tag_counts (dict[str, int] | None): Keyword-only. How many tags the
            Exclude tags menu lists for each kept category, so a category
            with every one ticked is named as left out, as the script names
            it; the tests pass it to check the script's line. None (default)
            treats no category as fully ticked.

    Returns:
        str: e.g. "Economics excluded", "only Health; Sports except
            Basketball", "Economics excluded; Sports except Basketball,
            Hockey" or "every category excluded".
    """
    text = _SUMMARY_TEMPLATES if text is None else text
    counts = tag_counts or {}

    def capped(entries: list[str], join: str, more: str) -> str:
        """
        A list joined, cut to _SELECTION_NAMES_SHOWN entries and how many more.

        Args:
            entries (list[str]): The entries, at least one.
            join (str): What joins two entries.
            more (str): The template naming the first few and how many more.

        Returns:
            str: The entries as the summary line spells them.
        """
        shown = join.join(entries[:_SELECTION_NAMES_SHOWN])
        extra = len(entries) - _SELECTION_NAMES_SHOWN
        return shown if extra <= 0 else more.format(names=shown, n=extra)

    def listed(names: list[str]) -> str:
        """
        A list of category names as the summary line spells it.

        Args:
            names (list[str]): The names, at least one.

        Returns:
            str: The names joined by "names_join", cut by "names_more".
        """
        return capped(names, text["names_join"], text["names_more"])

    def tag_list(names: list[str]) -> str:
        """
        A list of tag names as the summary line spells it.

        Args:
            names (list[str]): The names, at least one.

        Returns:
            str: The names joined by "names_join", cut by "tag_more" (one
                more) or "tags_more".
        """
        extra = len(names) - _SELECTION_NAMES_SHOWN
        more = text["tag_more"] if extra == 1 else text["tags_more"]
        return capped(names, text["names_join"], more)

    # A kept category with every one of its tags ticked has nothing left: it
    # is named with the categories left out
    remaining = [(category, tags) for category, tags in kept
                 if not tags or len(tags) != counts.get(category)]
    left_out = list(excluded) + [category for category, tags in kept
                                 if tags and len(tags) == counts.get(category)]
    if not remaining:
        return text["sel_none"]

    def except_tags(category: str, tags: list[str]) -> str:
        """
        A remaining category named except its ticked tags.

        Args:
            category (str): The category's name.
            tags (list[str]): The names of the tags ticked in it, at least one.

        Returns:
            str: "sel_less" filled.
        """
        return text["sel_less"].format(category=category, tags=tag_list(tags))

    if left_out and len(remaining) <= len(left_out):
        labels = [except_tags(category, tags) if tags else category
                  for category, tags in remaining]
        if any(tags for _, tags in remaining):
            return text["sel_only"].format(
                names=capped(labels, text["sel_join"], text["only_more"]))
        return text["sel_only"].format(names=listed(labels))
    parts = []
    if left_out:
        parts.append(text["sel_excluded"].format(names=listed(left_out)))
    parts.extend(except_tags(category, tags) for category, tags in remaining if tags)
    return capped(parts, text["sel_join"], text["sel_more"])


def _menu_html(menu_id: str, all_label: str, rows: list[str], *, button: str,
               title: str) -> str:
    """
    Render one check-box dropdown of the filter bar (Exclude categories or Exclude tags).

    A <details> element: its <summary> is the button (the script writes what
    is ticked on it), and under it an "All" box and one box per row. In the
    Exclude categories menu a box ticked leaves that category's trades out,
    and "All" leaves out every category (or none, when every one is left
    out already). In the Exclude tags menu a box ticked leaves out that tag's trades
    in its category, and "All" ticks every tag the menu shows, or unticks
    them when every one is ticked already. Both "All" boxes are rendered
    unticked, with nothing left out.
    Every box is rendered disabled, and the menu greyed (class flt-off),
    until the script has loaded its data, as the bar's selects are;
    autocomplete="off" so a browser does not restore a stale tick on reload.

    Args:
        menu_id (str): "flt-cat" or "flt-tag": the <details> element's id.
            The button is "<id>-label", the "All" box "<id>-all", row i's
            box "<id>-<i>", its text "<id>-<i>-text" and the row itself
            "<id>-<i>-row" (the script hides a tag row whose category is
            left out).
        all_label (str): The "All" box's words ("All categories").
        rows (list[str]): Each row's text, already escaped, in index order.
        button (str): Keyword-only. The button's words with nothing ticked.
        title (str): Keyword-only. The menu's hover text: the rule its
            ticks follow.

    Returns:
        str: The menu's HTML.
    """
    boxes = "".join(
        f'<label id="{menu_id}-{i}-row"><input type="checkbox" id="{menu_id}-{i}" disabled '
        f'autocomplete="off"> <span id="{menu_id}-{i}-text">{text}</span></label>'
        for i, text in enumerate(rows))
    return (
        f'<details id="{menu_id}" class="flt-multi flt-off" title="{html.escape(title)}">'
        f'<summary id="{menu_id}-label">{html.escape(button)}</summary><div>'
        f'<label><input type="checkbox" id="{menu_id}-all" disabled '
        f'autocomplete="off"> {html.escape(all_label)}</label>'
        f'{boxes}</div></details>')


def _filter_bar_html(payload: dict, primary_views: dict, *, own_close=None) -> str:
    """
    Render the sticky filter bar: ten <select>s, two check-box menus, its notes and a summary line.

    Spread band, Tier floors, k, Size cap, Skip if closing within,
    Rebalance, Min. price movement, Rebalance until, Sell and Min. days to
    maturity choose the scenario —
    each option one of the grid's axes, the run's own marked
    " (primary)" (a band's option text is the payload's "option", which the
    script swaps for its tier-off one when the Tier floors choice changes) —
    and Exclude categories and Exclude tags a slice of it: two check-box dropdowns
    (_menu_html) in which a reader ticks as many as they like, each by its
    rule (_MENU_CAT_TITLE and _MENU_TAG_TITLE, their hover texts): a
    category ticked is left out, and so is a tag ticked, in its own
    category. The Tier floors select offers each
    band's run as simulated ("on", selected) or its tier-floors-off run
    ("off"), its title spelling out both rules (_TIER_SELECT_TITLE); a payload
    with no tier-floors-off view ("grid_off" null) puts a grey "(not
    simulated for this run)" note beside it, and the script never enables it.
    The "Skip if closing within" select after Size cap offers, on a page
    whose payload shows the other choices of that setting ("close_state"
    "shown"), the run's own choice ("close_own", selected and marked
    " (primary)": the page as rendered) and every other choice the run
    worked out ("close"), ascending, each option's value its days ("0" for
    off) and its words _close_option's (the Trading tab's), its title
    carrying the rule (_CLOSE_TITLE) and what the other choices show
    (_CLOSE_TITLE_CHOICES); a choice whose grid is null
    ("grid_close") is rendered disabled, its words closed by
    _CLOSE_OPTION_UNAVAILABLE, and the script never shows it, and the grey
    note beside the select (flt-close-note) is rendered empty: the script
    fills it at any choice but the run's own. Any other page offers the
    run's own choice alone (_close_own_option: the payload's "close_own",
    else own_close, as the run recorded it), shut, its title the rule
    alone (_CLOSE_TITLE), with a grey note beside it by whether the run
    worked out the other choices (_CLOSE_NOTES: "unavailable" when the
    payload carries "close", "not simulated" when not), so the script
    always finds the select.
    The Rebalance select offers the run as simulated ("no", selected) or the
    same scenario with every held pair brought back to its Kelly size at
    each weekly run, topped up and sold down ("yes"), its title carrying the
    detail (_rebalance_select_title, at backtester.REBALANCE_MIN_DAYS_SINCE_TRADE
    as the page's rebalancing runs read it); a payload with no Rebalance
    view ("grid_rebalance" null) puts a grey note beside it by its
    "rebalance_state" (_REBALANCE_NOTES), and the script never enables it.
    The "Min. price movement" select after it offers "any" (selected: no
    minimum, the rebalancing run itself; value "0") and every minimum price
    movement the payload names (moves: "5c", "10c", ...; an option's value
    is its place in that list plus one), its title carrying the rule
    (_MOVE_TITLE). It is on every page, so the script always finds it; the
    script opens it only while Rebalance is yes, on a page whose payload
    carries the minimums ("grid_move"). A payload that shows Rebalance
    without them puts a grey note beside it by its "move_state"
    (_MOVE_NOTES); where Rebalance itself is not shown, that select's own
    note says why and this one has none.
    The "Rebalance until" select after it offers "maturity" (selected: no
    days limit, the movement view's run; value "0") and every choice the
    payload names (maturity: "1 day before", "7 days before"; an option's
    value is its place in that list plus one), its title carrying the rule
    (_UNTIL_TITLE). It is on every page, so the script always finds it; the
    script opens it only while Rebalance is yes, on a page whose payload
    carries the choices ("grid_maturity"). A payload that shows Rebalance
    without them puts a grey note beside it by its "maturity_state"
    (_UNTIL_NOTES), as Min. price movement's does.
    The Sell select offers "no selling" (selected) and every sell level the
    payload names (sell_levels), its title carrying the rule
    (_sell_select_title, at backtester.TAKE_PROFIT_HOLD_DAYS as the page's
    sell runs read it); a payload with no Sell view ("sell_blocks" null)
    puts a grey note beside it by its "sell_state" (_SELL_NOTES), and the
    script never enables it. The script also shuts it, at "no selling",
    while Rebalance is yes. The "Min. days to
    maturity" select after it offers every minimum of days the payload names (sell_days; its value
    the option's index, the first selected), its title carrying the rule
    (_SELL_DAYS_TITLE); the script enables it only while Sell names a
    level, since with no selling there is no sale to hold back.
    Category and tag rows carry the primary scenario's trade
    counts; the script rewrites them whenever the scenario changes. The
    Exclude categories menu is rendered with nothing left out (its "All"
    box unticked, its button "None"), and so is the Exclude tags menu (its
    "All" box unticked, its button "None"), listing every "Category · Tag"
    — the script then hides the tags of the categories left out; ticking a
    tag never touches the categories. The selects and both menus' boxes are rendered
    DISABLED, and autocomplete="off" so a browser does not restore a stale
    choice on reload: the script enables them once it has inflated the base
    block AND the primary scenario's chunk, so without it (or without a
    browser that can inflate them) they cannot promise a view the page will
    not show. After the Exclude tags menu come the grey notes on what the
    live dashboard's Trading tab, which follows the bar, proposes instead of
    the saved live defaults from the bar's first view, each in the order of
    its select: on a page with the Rebalance view whose saved live defaults
    rebalance (sync["live_rebalances"]), _REBALANCE_SYNC_NOTE (Rebalance no
    proposes turning that off); on a page with the "Rebalance until"
    choices whose saved live defaults have a days limit
    (sync["live_rebalance_until"]), _until_sync_note's ("maturity" proposes
    turning that limit off); on a page with the Sell view whose saved live
    defaults sell (sync["live_sells"]), _SELL_SYNC_NOTE; and
    _filter_sync_note's (sync["live_exclusions"],
    sync["live_tag_exclusions"]): once a box is ticked or unticked, the
    categories and tags excluded here replace the saved excluded ones,
    named, but for those the menus do not list. Then the red note the script
    fills (flt-sync-note), rendered empty: why the Trading tab is not
    following the bar's choice, or which settings of the Trading tab's
    proposal the bar cannot show.

    Args:
        payload (dict): _filter_payload's base block.
        primary_views (dict): The primary chunk's view key -> {"n": trades}
            (_ChunkVisitor.primary_views).
        own_close: Keyword-only. The run's own "Skip if closing within"
            choice as the run recorded it (BacktestSweep.buy_min_days_to_close:
            whole days when on, False when off, None when not recorded), for
            a page whose payload names none ("close_own" absent or null).
            None (default) reads "not recorded".

    Returns:
        str: The bar's HTML, every Kalshi-controlled name escaped.
    """
    pb, pk, pc = payload["primary"]

    def count(key: str) -> int:
        """
        Trades in one view of the primary scenario's list.

        Args:
            key (str): A view key ("all", "c<i>", "s<i>").

        Returns:
            int: The view's trade count; 0 when the list has no such view.
        """
        view = primary_views.get(key)
        return view["n"] if view else 0

    def options(entries: list, chosen: int) -> str:
        """
        One scenario select's options, the run's own selected and marked.

        Args:
            entries (list): The axis' [{label, ...}] entries; an entry with
                an "option" (the bands') is shown as that text as it stands.
            chosen (int): The primary index on that axis.

        Returns:
            str: The <option> elements, labels escaped.
        """
        return "".join(
            f'<option value="{i}"{" selected" if i == chosen else ""}>'
            + html.escape(e["option"] if "option" in e
                          else e["label"] + (" (primary)" if i == chosen else ""))
            + "</option>"
            for i, e in enumerate(entries))

    # Each band's run as simulated, or with the deadline-gap tier floors off
    tier_opts = (f'<option value="on" selected>{html.escape(_TIER_OPTION_ON)}</option>'
                 f'<option value="off">{html.escape(_TIER_OPTION_OFF)}</option>')
    # A run with no tier-off view says so beside the select it keeps shut
    tier_note = ("" if payload.get("grid_off") is not None else
                 '&nbsp;<span id="flt-tier-note" style="color:#9E9E9E; font-size:13px;">'
                 "(not simulated for this run)</span>")
    # Escaped whole, quotes included, so the attribute can never end early
    tier_title = html.escape(_TIER_SELECT_TITLE)
    # "Skip if closing within": the run's own choice (the page as rendered)
    # and, where the page shows them, every other choice the run worked out,
    # ascending, each option's value its days; a choice the page has no
    # results for is shut and says so, never drawn from another's file. The
    # hover text gives the rule on every page, and what the other choices
    # show only where the page offers them
    close_title = html.escape(_CLOSE_TITLE)
    if payload.get("close_state") == "shown":
        close_title = html.escape(_CLOSE_TITLE + _CLOSE_TITLE_CHOICES)
        close_own, others = payload["close_own"], payload["close"]
        close_opts = ""
        for days in sorted([close_own, *others]):
            own = days == close_own
            missing = not own and payload["grid_close"][others.index(days)] is None
            close_opts += (f'<option value="{days}"{" selected" if own else ""}'
                           f'{" disabled" if missing else ""}>'
                           + html.escape(_close_option(days) + (" (primary)" if own else "")
                                         + (_CLOSE_OPTION_UNAVAILABLE if missing else ""))
                           + "</option>")
        # Filled by the script at any choice but the run's own
        close_note = ('&nbsp;<span id="flt-close-note" style="color:#9E9E9E; '
                      'font-size:13px;"></span>')
    else:
        # No other choice to show: the run's own alone, as recorded, and why
        recorded = payload.get("close_own")
        value, words = _close_own_option(own_close if recorded is None else recorded)
        close_opts = (f'<option value="{value}" selected>'
                      f'{html.escape(words + " (primary)")}</option>')
        close_why = _CLOSE_NOTES["unavailable" if "close" in payload else "not simulated"]
        close_note = ('&nbsp;<span id="flt-close-note" style="color:#9E9E9E; '
                      f'font-size:13px;">{html.escape(close_why)}</span>')
    # The Rebalance choice: no (the page as rendered) or yes; a page with no
    # Rebalance view says why beside the select it keeps shut
    rebalance_opts = (f'<option value="no" selected>{html.escape(_REBALANCE_OPTION_NO)}'
                      f'</option><option value="yes">{html.escape(_REBALANCE_OPTION_YES)}'
                      '</option>')
    rebalance_state = payload.get("rebalance_state", "not simulated")
    rebalance_why = _REBALANCE_NOTES.get(rebalance_state, _REBALANCE_NOTES["not simulated"])
    rebalance_note = ("" if rebalance_state == "shown" else
                      '&nbsp;<span id="flt-rebalance-note" style="color:#9E9E9E; '
                      f'font-size:13px;">{html.escape(rebalance_why)}</span>')
    # The hover text names the wait after a trade, as the page's rebalancing
    # runs read it
    rebalance_title = html.escape(
        _rebalance_select_title(_backtester.REBALANCE_MIN_DAYS_SINCE_TRADE))
    # The Min. price movement choice: any (no minimum, value "0") or a
    # minimum, each option's value its place in the payload's moves plus one
    move_opts = (f'<option value="0" selected>{html.escape(_MOVE_OPTION_ANY)}</option>'
                 + "".join(f'<option value="{i + 1}">{html.escape(entry["label"])}</option>'
                           for i, entry in enumerate(payload.get("moves") or [])))
    move_state = payload.get("move_state", "not simulated")
    # Said only where Rebalance itself is shown: a page without it says why
    # beside that select, which covers this one too
    move_why = _MOVE_NOTES.get(move_state, _MOVE_NOTES["not simulated"])
    move_note = ("" if rebalance_state != "shown" or move_state == "shown" else
                 '&nbsp;<span id="flt-move-note" style="color:#9E9E9E; font-size:13px;">'
                 f"{html.escape(move_why)}</span>")
    move_title = html.escape(_MOVE_TITLE)
    # The "Rebalance until" choice: maturity (no days limit, value "0") or a
    # choice, each option's value its place in the payload's maturity plus one
    until_opts = (f'<option value="0" selected>{html.escape(_UNTIL_OPTION_MATURITY)}</option>'
                  + "".join(f'<option value="{i + 1}">{html.escape(entry["label"])}</option>'
                            for i, entry in enumerate(payload.get("maturity") or [])))
    until_state = payload.get("maturity_state", "not simulated")
    # Said only where Rebalance itself is shown, as for Min. price movement
    until_why = _UNTIL_NOTES.get(until_state, _UNTIL_NOTES["not simulated"])
    until_note = ("" if rebalance_state != "shown" or until_state == "shown" else
                  '&nbsp;<span id="flt-until-note" style="color:#9E9E9E; font-size:13px;">'
                  f"{html.escape(until_why)}</span>")
    until_title = html.escape(_UNTIL_TITLE)
    # The Sell choice: no selling (the page as rendered) or a level, each
    # option's value its index in the payload's sell_levels; a page with no
    # Sell view says why beside the select it keeps shut
    sell_opts = (f'<option value="{_SELL_NONE}" selected>{html.escape(_SELL_OPTION_NONE)}'
                 '</option>' + "".join(
                     f'<option value="{i}">{html.escape(level["label"])}</option>'
                     for i, level in enumerate(payload.get("sell_levels") or [])))
    sell_state = payload.get("sell_state", "not simulated")
    sell_note = ("" if sell_state == "shown" else
                 '&nbsp;<span id="flt-sell-note" style="color:#9E9E9E; font-size:13px;">'
                 f"{html.escape(_SELL_NOTES.get(sell_state, _SELL_NOTES['not simulated']))}"
                 "</span>")
    # The rule names how many days in a row a position must hold its level,
    # read as the page's sell runs read it (_SellTask installs it in workers)
    sell_title = html.escape(_sell_select_title(_backtester.TAKE_PROFIT_HOLD_DAYS))
    # The minimum of days before maturity a sale needs, each option's value
    # its index in the payload's sell_days, the first (the fewest) selected
    days_opts = "".join(
        f'<option value="{i}"{" selected" if i == 0 else ""}>'
        f'{html.escape(entry["label"])}</option>'
        for i, entry in enumerate(payload.get("sell_days") or []))
    days_title = html.escape(_SELL_DAYS_TITLE)
    # The Trading tab follows the bar's choice from a page with the Rebalance
    # view, so when the saved live defaults rebalance, Rebalance no proposes
    # turning that off; the grey note beside the menus says so
    sync = payload.get("sync") or {}
    sync_note = ('&nbsp;<span id="flt-rebalance-sync-note" style="color:#9E9E9E; '
                 f'font-size:13px;">{html.escape(_REBALANCE_SYNC_NOTE)}</span>'
                 if rebalance_state == "shown" and sync.get("live_rebalances") is True
                 else "")
    # The same for a "Rebalance until" days limit: a page with the choices
    # proposes the one shown, so maturity proposes turning the saved limit off
    until_days = sync.get("live_rebalance_until")
    sync_until = (rebalance_state == "shown" and until_state == "shown"
                  and type(until_days) is int and until_days > 0)
    sync_note += ('&nbsp;<span id="flt-until-sync-note" style="color:#9E9E9E; '
                  f'font-size:13px;">{html.escape(_until_sync_note(until_days))}</span>'
                  if sync_until else "")
    # The same for selling: "no selling" shown proposes turning it off
    sync_note += ('&nbsp;<span id="flt-sell-sync-note" style="color:#9E9E9E; font-size:13px;">'
                  f"{html.escape(_SELL_SYNC_NOTE)}</span>"
                  if sell_state == "shown" and sync.get("live_sells") is True else "")
    # Once a box is ticked or unticked, the categories and the tags excluded
    # here replace, in the Trading tab's proposal, those the saved live
    # defaults exclude that the menus list
    filter_note = _filter_sync_note(sync.get("live_exclusions"),
                                    sync.get("live_tag_exclusions"))
    sync_note += ('&nbsp;<span id="flt-filter-sync-note" style="color:#9E9E9E; '
                  f'font-size:13px;">{html.escape(filter_note)}</span>'
                  if filter_note is not None else "")

    # The two check-box menus, nothing ticked (both "All" boxes unticked):
    # every category, and every category's tags named "Category · Tag" (the
    # script shortens a tag's name while one category alone is kept), each
    # with its trade count
    cat_menu = _menu_html("flt-cat", _MENU_CAT_ALL, [
        f'{html.escape(c)} ({count(f"c{i}")})' for i, c in enumerate(payload["categories"])],
        button=_MENU_CAT_NONE, title=_MENU_CAT_TITLE)
    tag_menu = _menu_html("flt-tag", _MENU_TAG_ALL, [
        f'{html.escape(payload["categories"][ci] + TAG_SCOPE_SEPARATOR + tag)} '
        f'({count(f"s{i}")})' for i, (ci, tag) in enumerate(payload["subcats"])],
        button=_MENU_TAG_NONE, title=_MENU_TAG_TITLE)
    scenario = _scenario_phrase(payload["bands"][pb]["where"], payload["ks"][pk]["text"],
                                payload["caps"][pc]["text"])
    summary = html.escape(_filter_summary_text(
        payload["text"], scenario, True, None, count(_ALL_VIEW), count(_ALL_VIEW)))
    return (
        '<div id="flt-bar" style="position:sticky; top:0; z-index:1000; background:#FFFFFF;'
        ' border-bottom:1px solid #E0E0E0; padding:10px 0 8px; font-family:sans-serif;'
        ' font-size:14px;">'
        # The two check-box menus' styling
        f'{_MENU_STYLE}'
        f'<label>Spread band: <select id="flt-band" disabled autocomplete="off">'
        f'{options(payload["bands"], pb)}</select></label>&nbsp;&nbsp;'
        f'<label>Tier floors: <select id="flt-tier" disabled autocomplete="off" '
        f'title="{tier_title}">{tier_opts}</select></label>{tier_note}&nbsp;&nbsp;'
        f'<label>k: <select id="flt-k" disabled autocomplete="off">'
        f'{options(payload["ks"], pk)}</select></label>&nbsp;&nbsp;'
        f'<label>Size cap: <select id="flt-cap" disabled autocomplete="off">'
        f'{options(payload["caps"], pc)}</select></label>&nbsp;&nbsp;'
        f'<label>Skip if closing within: <select id="flt-close" disabled autocomplete="off" '
        f'title="{close_title}">{close_opts}</select></label>{close_note}&nbsp;&nbsp;'
        f'<label>Rebalance: <select id="flt-rebalance" disabled autocomplete="off" '
        f'title="{rebalance_title}">{rebalance_opts}</select></label>'
        f'{rebalance_note}&nbsp;&nbsp;'
        f'<label>Min. price movement: <select id="flt-move" disabled autocomplete="off" '
        f'title="{move_title}">{move_opts}</select></label>{move_note}&nbsp;&nbsp;'
        f'<label>Rebalance until: <select id="flt-until" disabled autocomplete="off" '
        f'title="{until_title}">{until_opts}</select></label>{until_note}&nbsp;&nbsp;'
        f'<label>Sell: <select id="flt-sell" disabled autocomplete="off" '
        f'title="{sell_title}">{sell_opts}</select></label>{sell_note}&nbsp;&nbsp;'
        f'<label>Min. days to maturity: <select id="flt-days" disabled autocomplete="off" '
        f'title="{days_title}">{days_opts}</select></label>&nbsp;&nbsp;'
        # Not inside a <label>, which would hand a click on the menu to its
        # first box
        f'<span>{html.escape(_MENU_CAT_LABEL)}: </span>{cat_menu}&nbsp;&nbsp;'
        f'<span>{html.escape(_MENU_TAG_LABEL)}: </span>{tag_menu}{sync_note}'
        # Filled by the script, in Python's words, only on a page shown in the
        # live dashboard: why the Trading tab is not following the bar, or
        # what of its proposal the bar cannot show
        '&nbsp;<span id="flt-sync-note" style="color:#B71C1C; font-size:13px;"></span>'
        '<div id="flt-summary" style="color:#616161; font-size:13px; margin-top:6px;">'
        f'{summary}</div></div>'
    )


def _packed_json_script(element_id: str, payload: dict) -> str:
    """
    Embed a payload as gzip-compressed, base64-encoded strict JSON.

    The filter's data is one base block and one chunk per distinct scenario
    trade list, each packed on its own so the script inflates only the
    scenarios a reader chooses. A chunk holds a view per category x tag of
    its list, and its largest part is HTML the page shows verbatim (each
    trade row's tail, each view's category table), which compresses many
    times over. The base block and the page's first chunk are written into
    the page as the element this returns; every other chunk is written as a
    file (_write_chunk_file), from the base64 text between its element's
    tags. The script inflates each block, or each file's text, with the
    browser's own DecompressionStream, so nothing is added to the page but
    the bytes.

    Non-finite floats become null first (_json_safe) and allow_nan=False
    makes a missed one raise instead of shipping unparseable JSON. The block
    is base64, whose alphabet has no "<", so no text inside it — Kalshi's or
    anyone's — can close the <script> element early; and it is typed
    text/plain, so the browser never runs it. gzip's mtime is pinned to 0, so
    the same payload always encodes to the same bytes.

    Args:
        element_id (str): The block's id.
        payload (dict): JSON-serialisable data.

    Returns:
        str: The <script type="text/plain" data-encoding="gzip+base64"> element.
    """
    return _packed_text_script(element_id, _strict_json(payload))


def _strict_json(payload) -> str:
    """
    Serialise a payload as compact, strict JSON — the text every packed block holds.

    Non-finite floats become null first (_json_safe), and allow_nan=False
    makes a missed one raise instead of emitting a NaN token no browser can
    parse. The scenario explorer serialises each cell's figures with it as it
    walks the grid (_ExplorerVisitor), so a size cap's block is joined from
    texts that are each strict JSON.

    Args:
        payload: A JSON-serialisable structure.

    Returns:
        str: The JSON text, with no whitespace between tokens.
    """
    return json.dumps(_json_safe(payload), allow_nan=False, separators=(",", ":"))


def _packed_text_script(element_id: str, raw: str) -> str:
    """
    Pack a JSON text as _packed_json_script packs a payload.

    The scenario explorer's per-cap blocks ("scn-cap-<i>") are packed here:
    _ExplorerVisitor assembles each from texts it serialised cell by cell,
    so there is no payload object to hand _packed_json_script.

    Args:
        element_id (str): The block's id.
        raw (str): Strict JSON text (_strict_json's, or a join of such texts).

    Returns:
        str: The <script type="text/plain" data-encoding="gzip+base64"> element,
            gzip's mtime pinned to 0 so the same text always packs alike.
    """
    return _packed_element(element_id, _pack_text(raw))


def _packed_element(element_id: str, packed: str) -> str:
    """
    The <script> element that carries one packed block in the page.

    The one definition of the element every packed block is written in
    (_packed_text_script); a chunk parked on disk during the walk that has to
    go into the page after all is rebuilt with it from its file's block
    (_ChunkParking.element).

    Args:
        element_id (str): The block's id.
        packed (str): The block, gzip-compressed and base64-encoded
            (_pack_text): its alphabet holds no "<", so nothing in it can
            close the element early.

    Returns:
        str: The <script type="text/plain" data-encoding="gzip+base64"> element.
    """
    return (f'<script type="text/plain" id="{element_id}" data-encoding="gzip+base64">'
            f"{packed}</script>")


def _pack_text(raw: str) -> str:
    """
    Compress a JSON text as every packed block holds it: gzip, then base64.

    gzip's mtime is pinned to 0, so the same text always packs to the same
    bytes — a sidecar chunk written by two worker processes is one file.

    Args:
        raw (str): Strict JSON text (_strict_json's).

    Returns:
        str: The base64 text (its alphabet holds no "<", quote or backslash).
    """
    return base64.b64encode(gzip.compress(raw.encode("utf-8"), mtime=0)).decode("ascii")


# The page-wide filter's script. A raw string, so every backslash in it (a JS
# escape or a regular expression) reaches the browser as written. It reads a
# base block (id="dash-data", built by _filter_payload) and, on demand, one
# chunk per scenario (id="dash-chunk-N", built by _ChunkVisitor), all packed by
# _packed_json_script, and draws nothing of its own: every figure it shows was
# computed in Python — with ONE exception, a mix of several categories and
# tags (below) — every sentence about the data is a Python template it
# fills (D.text) — its only words of its own are the line it shows when the
# base block cannot be loaded — every trace it draws copies the styling of a
# trace Python drew (traceOf; the trade-type lines, which another scenario can
# hold where the primary holds none, and the k-hat chart's reference line, from
# the styles Python drew them with, D.styles), and it writes only through
# textContent, the options API and Python-escaped HTML fragments (a trade row
# is two of them joined: its head from D.rows, its tail from the chunk; a band
# option's text from D.bands / D.bands_off, as the Tier floors choice reads
# it). The Tier floors select picks between two grids of chunks — D.grid (the
# runs as simulated) and D.grid_off (with the deadline-gap tier floors off:
# a binding band's own off chunks, every other band's tier-on ones) — and the
# k-hat breakdown and cards between D.khat and D.khat_off; it is enabled only
# when the base block carries an off grid, and the interval-discount section
# never follows it (renderKd reads D.kd, tier-on). The Rebalance select
# (SHOWN[6]) picks between the grid as simulated (D.grid) and the same
# scenario with every held pair topped up to and sold down to its Kelly size
# at each weekly run (D.grid_rebalance, or D.grid_rebalance_off with the tier
# floors off: gridAt); it is enabled only when the base block carries a
# Rebalance grid, its phrase and the summary line's note while it is yes are
# Python's (D.text.rebalance, D.text.rebalance_note), and neither the k-hat
# figures, the interval-discount section nor the scenario explorer follow it
# (renderKhat, renderKhatCards and renderKd read no part of it, and
# window.dashScenarioSelect still gets four arguments). The Sell select
# (SHOWN[7]) picks between the base grids (D.grid, D.grid_off) as they stand
# and a sell level; the "Min. days to maturity" select after it (SHOWN[8])
# picks the fewest days before maturity a sale needs, and is enabled only
# while Sell names a level (refreshDays). No sell level is built for a run
# that rebalances, so while Rebalance is yes, Sell is set to "no selling" and
# shut (refreshSell), and chunkAt answers null for a level there. A level's
# chunk ids are not in the base block: D.sell_blocks[tier][band] names the
# packed block "dash-sell-<i>" holding that band's ids ([k][cap] -> one id
# per (level, minimum of days), -1 for the scenario's own chunk), which the
# script inflates the first time a level is chosen at that band and then
# keeps (SELL, loadSell); while it inflates, chunkAt answers undefined and
# choose() waits for it. Sell is enabled only when the base block names
# those blocks; the level's and the minimum's phrases and the summary line's
# note are Python's (D.sell_levels, D.sell_days, D.text.sell_note); the
# level and the minimum shown go into what the bar tells the Trading tab
# (syncPairs), and, like Rebalance, neither select reaches the k-hat figures, the
# interval-discount section nor the scenario explorer. A Sell block that
# cannot be inflated puts every select back, as a chunk that cannot be
# loaded does (putBack). The "Min. price movement" select (SHOWN[9]) picks
# the least move, up or down, in a held pair's price an add-on or a trim
# waits for: "0" is any (the rebalancing run itself), and i names
# D.moves[i - 1]. It counts, and is open, only while Rebalance is yes, on a
# page whose base block carries D.grid_move (refreshMove, moveAt); shut, it
# keeps its value, so Rebalance switched to yes again shows the minimum it
# still names. A scenario's chunk at a minimum is that minimum's entry in the
# scenario's cell of D.grid_move (or of D.grid_move_off with the tier floors
# off: moveGridAt), and where that cell is null — no minimum changes the run
# — the rebalancing chunk itself (chunkAt). Its phrase is Python's
# (D.moves[i - 1].phrase, after D.text.rebalance). Sell stays shut at any
# minimum; the Rebalance choice and the minimum go into what the bar tells
# the Trading tab (syncPairs: rebalance, from the Rebalance choice, and
# min_price_move, "off" for any or with Rebalance no),
# and like Rebalance it reaches neither the k-hat figures, the
# interval-discount section nor the scenario explorer. The "Rebalance until"
# select (SHOWN[10]) picks how close to maturity a held position may still
# be added to or trimmed: "0" is maturity (no days limit: the movement
# cell's run), and i names D.maturity[i - 1]. It counts, and is open, only
# while Rebalance is yes, on a page whose base block carries D.grid_maturity
# (refreshUntil, untilAt); shut, it keeps its value. A scenario's chunk at a
# choice is that choice's entry, at the minimum shown, in the scenario's
# cell of D.grid_maturity (or of D.grid_maturity_off with the tier floors
# off: untilGridAt), and where that cell is null — no choice changes the
# run — the movement cell's chunk (chunkAt). Its phrase is Python's
# (D.maturity[i - 1].phrase, after the minimum's); the choice goes into what
# the bar tells the Trading tab as rebalance_min_days_to_maturity (its days, or 0
# for maturity or with Rebalance no), only from a page with that view, and
# like Rebalance it reaches neither the k-hat figures, the interval-discount
# section nor the scenario explorer. The "Skip if closing within" select
# (SHOWN[11]) picks the run's own choice (D.close_own's days: the page as
# rendered) or another the run worked out (its days, naming D.close[i]:
# closeAt); it is open only on a page whose base block shows some other
# choice (closeShown: D.close_state "shown"). At another choice a scenario's
# chunk is that choice's own, in D.grid_close[i] (D.grid_close_off[i] with
# the tier floors off: closeGridAt), whatever the Rebalance and Sell selects
# say — those runs neither rebalance nor sell — and a choice or cell the
# page has no chunk for is a scenario the run never simulated, never
# another choice's chunk (chunkAt); an option whose choice has no grid
# under the Tier floors choice shown is shut (markCloseOptions). There the
# Rebalance, Min. price movement, "Rebalance until", Sell and Min. days
# selects are shut and keep their values (GREYED, refreshClose), so the
# run's own choice shows them again as they were, and a grey note
# (flt-close-note) says what those runs leave out, in Python's words
# (D.close_text.note); the scenario's phrase names the choice
# (D.close_text.phrases). The choice goes into what the bar tells the
# Trading tab as buy_min_days_to_close (off, or its days), only from a page
# that shows other choices and only once the reader picked it (or a
# proposal could not be drawn: applyFailed); at another choice the
# Rebalance and Sell fields are left out of the bar's values (barValues),
# so they go as the Trading tab has them (or are left out when the bar
# knows no proposal that names them), and once told the shut selects show
# the values the bar knows (keepShut). Like Rebalance it reaches neither
# the k-hat figures, the interval-discount section nor the scenario
# explorer. Only the page's first
# chunk (the run's own scenario) is a block in the page; a chunk at or past
# D.inline_chunks, every other scenario's and the Sell select's, is a file in
# D.sidecar_dir, loaded through a <script src> element whose one call to
# window.__dashChunk hands over its packed text (sidecarText), inflated by
# the same code as a block in the page (inflateText); a file that cannot be
# loaded, or hands nothing over, is named in Python's words
# (D.text.sidecar_missing, sidecar_empty), and the selects go back to what is
# still shown.
# Exclude categories and Exclude tags are two check-box menus (<details>
# elements; SHOWN[3] is the categories left out, SHOWN[4] the tags ticked).
# A reader ticks as many boxes as they like: a category ticked is left out of
# the figures the bar re-scopes, and so is a tag ticked, in its own category,
# every other tag counting in full (atomsOf). Every category left out, or
# every tag of those kept ticked, shows no trade. The live filter's rule
# reads names without regard to letter case, so two tags that differ only in
# case (Kalshi spells a few both ways) are one tag to it, and two such
# categories one category: their boxes are ticked and unticked together
# (TAG_TWINS and CAT_TWINS, from the groups Python folds, D.tag_twins and
# D.category_twins). What the page shows is then what that rule
# (config.trade_filter_for) keeps when it excludes the categories left out
# and the tags ticked, each tied to its category — what the bar tells the
# Trading tab. Where the
# ticks cover exactly the trades of one of Python's views — everything, one
# category, one tag — that view is drawn as it stands. Any other set of
# ticks is a MIX, which has no view of its own (the combinations are far
# too many to ship): the script works it out
# (viewFor, mixView, buildMix) from the chunk's category · tag views — each
# one's curve as running dollars per trade type ("m") and its row of the
# category table ("row") — and the chunk's per-trade arrays, with the
# constants, colours and markup Python renders with (D.mix), by the rule of
# the Python helper named beside each figure (one tag drawn alone is Python's
# own view, of which only those of the curve's four series — "total", "types",
# "dd" and "eq" — that Python left out are worked out here, from the same "m",
# to exactly Python's values: whole), and formats each number as Python's
# format() does (fixed: the exact value rounded half to even).
# tests/test_dashboard.py's TestMixedSelection compares every part of a mix
# with dashboard._view_payload over the same trades; what can still differ is
# the last digit shown of a figure that sits within float rounding of a
# rounding edge. A list whose tags Python could not vouch for carries no "m":
# a mix asked for there is refused in Python's words (D.text.mix_unavailable)
# and the bar is put back. The k-hat figures of a mix are the covered tags'
# groups pooled from their raw counts (khatFor, pooledKhat). A chunk's list
# remembers its last MIXES mixes, and a band its last MIXES pooled k-hat
# figures (remember); an older one is worked out again when asked for. A
# mix's category table is kept with the mix, never added to its chunk.
# The script also rewrites the performance section's two k-hat cards
# (renderKhatCards, from the k-hat breakdown's group for the selection) and the
# interval-discount section at the bar's k and size cap (renderKd, from
# D.kd), both for the scenario on screen and both returning at once on a page
# without them, and after each redraw hands the scenario on screen to the
# scenario explorer (window.dashScenarioSelect, by option label — defined by
# the explorer's own script, _SCENARIO_EXPLORER_JS, only on a page carrying
# its grid, and called only when it is — with the Tier floors choice as a
# fourth argument; the explorer moves only the axes whose label changed, and
# again any axis it refused on an earlier call). Shown in the live
# dashboard's Backtest frame (FRAMED: window.parent is the tab page), the bar
# and the Trading tab show the same settings wherever the bar can show them.
# After each choice the reader makes has been drawn, or shown as a scenario
# the run never simulated (never after a choice is put back, and never after
# a proposal is shown), the script tells the tab page the bar's choice as the
# trading page's query, {type: 'kalshi-bar', query, seq}, at each of
# D.sync.dashboard_origins (refreshSync, syncQuery; seq numbers the choices
# told, from 1: TOLD). Each setting the reader
# picked since the Trading tab's proposal was last known goes as the bar
# shows it: the axes' values, the "Skip if closing within" choice on a page
# that shows other choices, the Rebalance choice with its minimum price
# movement and "Rebalance until" days on a page with those views, the Sell
# level and minimum on a page with that view, each category excluded — a
# category with every tag ticked included — as exclude_category and each
# other tag ticked as exclude_tag (syncLists). Every other setting goes as
# the Trading tab has it (TRADING: the last proposal shown, or the last
# query told), or is left out when TRADING does not name it (the defaults
# server then keeps the saved value); only while no proposal is known at
# all (TRADING null) does every setting but "Skip if closing within" go as
# the bar shows it. So the Trading tab changes only what the reader
# changed and keeps every setting the bar cannot show: a value off the
# page's choices, a
# setting of a view the page lacks, a category or tag the menus do not list,
# a sell level beside rebalancing, the Rebalance and Sell fields at a "Skip
# if closing within" choice other than the run's own, whose selects are shut
# there and are never sent as picked (syncPairs). A choice it cannot tell is not
# told, and the red note (flt-sync-note) says why in Python's words: a band,
# k or cap the run did not record (D.text.sync_unrecorded), ticks that keep
# none of the scenario's trades (sync_all_excluded), every tag of a category
# ticked while a letter-case twin of it still keeps a tag (syncLists' split,
# sync_twin_split), a name the defaults server refuses (D.sync_refused,
# sync_refused), or more names or a longer query or posted form than the
# Trading tab carries (syncBlockedByTicks, sync_too_long; the query counted
# as the tab page counts it). The other way, the tab page sends the Trading
# tab's proposal, {type: 'kalshi-apply', query, seq}, taken only from the
# parent window at one of those origins, only once the bar is ready and not
# when its seq (the last choice the tab page had heard) is below TOLD: applyQuery
# chooses every setting of it the bar can show, ticks every category and tag
# it excludes, and draws that scenario as a reader's choice would, but tells
# nothing back; the note names each setting the bar cannot show
# (D.text.sync_not_here, wanted) — at a "Skip if closing within" choice other
# than the run's own, the proposal's rebalancing and sell level too
# (D.close_text.not_with), which the shut selects still take — and nothing
# more is done when the selects and ticks
# already name that scenario. A proposal that arrives while a reader's own
# choice is still loading (SETTLING) is kept and shown once that choice
# settles (settled), and one that cannot be drawn leaves the bar on the
# scenario before it, which the note says (D.text.sync_unshown, applyFailed).
# Once the bar is first ready it tells the tab page {type: 'kalshi-ready'},
# so the tab page answers with the proposal. Opened on its own, the page
# tells and listens to nothing. On load it inflates the base block and the
# primary scenario's chunk, sets the bar back to the view Python rendered and
# enables it — it redraws nothing until a <select> changes. A chunk is
# inflated when a scenario needs it and kept while among the last KEEP drawn
# (the primary's always); a choice made while a chunk is still inflating
# supersedes it (SEQ), and a chunk that cannot be loaded puts every select
# back on the scenario still shown (SHOWN).
_FILTER_JS = r"""
<script>
(function() {
  var dataEl = document.getElementById('dash-data');
  var bandSel = document.getElementById('flt-band'), kSel = document.getElementById('flt-k');
  var capSel = document.getElementById('flt-cap');
  // "Exclude categories" and "Exclude tags": two check-box menus (<details>
  // elements), each with an "All" box and one box per category
  // ("flt-cat-<i>": ticked, its trades are left out) or per category · tag
  // ("flt-tag-<i>": ticked, that tag's trades in its category are left
  // out). The first menu's "All" box ("flt-cat-all") leaves out every
  // category, or none when every one is left out already, and reads ticked
  // while every one is; the Exclude tags one ("flt-tag-all") ticks every tag it
  // shows, or unticks them when every one is ticked already, and reads
  // ticked while every tag it shows is ticked
  var catMenu = document.getElementById('flt-cat'), tagMenu = document.getElementById('flt-tag');
  var catAll = document.getElementById('flt-cat-all');
  var tagAll = document.getElementById('flt-tag-all');
  // "Tier floors": each band's run as simulated (on), or its run with the
  // deadline-gap tier floors not applied (off, D.grid_off)
  var tierSel = document.getElementById('flt-tier');
  // "Rebalance": the runs as simulated (no), or with each held pair topped up
  // to and sold down to its Kelly size at every weekly run (yes,
  // D.grid_rebalance)
  var rebalanceSel = document.getElementById('flt-rebalance');
  // "Sell": the runs as simulated (none), or each position sold whole at a
  // sell level (a value indexing D.sell_levels)
  var sellSel = document.getElementById('flt-sell');
  // "Min. days to maturity": the fewest days before maturity a position
  // must have left to be sold at its level (a value indexing D.sell_days);
  // it counts only while Sell names a level
  var daysSel = document.getElementById('flt-days');
  // "Min. price movement": the least move, up or down, in a held pair's
  // price an add-on or a trim waits for ("0": any; i: D.moves[i - 1]); it
  // counts only while Rebalance is yes
  var moveSel = document.getElementById('flt-move');
  // "Rebalance until": no days limit ("0": maturity), or an add-on or a trim
  // held back once the position's later market is that near its close (i:
  // D.maturity[i - 1]); it counts only while Rebalance is yes
  var untilSel = document.getElementById('flt-until');
  // "Skip if closing within": the run's own choice (the page as rendered:
  // D.close_own's days, "0" for off) or another choice the run worked out
  // (a value naming D.close[i]); open only on a page whose base block shows
  // some other choice (closeShown)
  var closeSel = document.getElementById('flt-close');
  if (!dataEl || !bandSel || !tierSel || !kSel || !capSel || !closeSel || !rebalanceSel
      || !moveSel || !untilSel || !sellSel || !daysSel || !catMenu || !tagMenu || !catAll
      || !tagAll) {
    return;
  }
  // FRAMED: the page is shown in the live dashboard's Backtest frame, so
  // window.parent is the dashboard's tab page, which the bar tells each
  // choice the reader makes and takes the Trading tab's proposal from. A page
  // opened on its own is its own parent, and tells and takes nothing
  var FRAMED = !!window.parent && window.parent !== window;
  var SELECTS = [bandSel, tierSel, kSel, capSel, closeSel, rebalanceSel, moveSel, untilSel,
                 sellSel, daysSel];
  // The selects whose results exist for the run's own "Skip if closing
  // within" choice only: shut, keeping their values, at any other (refreshClose)
  var GREYED = [rebalanceSel, moveSel, untilSel, sellSel, daysSel];
  // The k-hat chart's own "Group by" select follows the bar's rules
  var khatGroup = document.getElementById('khat-group');
  if (khatGroup) { SELECTS.push(khatGroup); }
  // D: the base block. C: the chunk of the scenario on screen (null for one
  // the run never simulated). CHUNKS: every chunk loaded or loading, by id.
  // KEPT: the drawn chunks other than the primary's, least recently drawn
  // first. SEQ numbers the choices, so a chunk arriving after a later choice
  // is never drawn over it. SHOWN: what is on screen — the [band, k, cap]
  // indexes, the categories left out and the tags ticked (each a sorted list
  // of indexes into D.categories / D.subcats), the Tier floors choice
  // ("on" / "off"), the Rebalance choice ("no" / "yes"), the Sell choice
  // ("none", or a level's index), the Min. days to maturity choice (an index
  // into D.sell_days), the Min. price movement choice ("0" for any, or a
  // minimum's place in D.moves plus one), the "Rebalance until" choice
  // ("0" for maturity, or a choice's place in D.maturity plus one) and the
  // "Skip if closing within" choice (its days, as the select's value).
  // SELL: every Sell block ("dash-sell-<i>")
  // inflated or inflating, by i — one band's chunk ids under one Tier floors
  // setting at every sell level and minimum of days, inflated the first time
  // a level is chosen there and then kept.
  var D = null, N = 0, C = null, CHUNKS = {}, KEPT = [], SEQ = 0, SHOWN = null;
  var SELL = {};
  var KEEP = 16;                     // drawn chunks kept besides the primary
  var MIXES = 16;                    // mixes kept per chunk, and pooled k-hats per band
  // TAG_TWINS: for a tag whose name another tag of its category (or of a
  // category CAT_TWINS pairs it with) repeats in other letter case, every
  // tag of that group (D.tag_twins) — one name to the live filter, so their
  // boxes are ticked and unticked together. CAT_TWINS: the same for a
  // category another one repeats in other letter case (D.category_twins),
  // so such categories are left out, or kept, together.
  var TAG_TWINS = {}, CAT_TWINS = {};
  // READY: the bar is enabled (the base block and the primary scenario's
  // chunk are in), so a proposal from the Trading tab can be shown.
  // SETTLING: a choice the reader made is still loading its chunk or Sell
  // block, so a proposal that arrives meanwhile is not shown over it: it is
  // kept (DEFERRED) until that choice settles (settled)
  var READY = false, SETTLING = false, DEFERRED = null;
  // TRADING: the Trading tab's proposal as the bar last knew it, read into
  // each field's values (parseQuery) — the last one the tab page sent
  // (applyQuery), or the last query the bar told it (refreshSync), which the
  // Trading tab then shows — or null before either. PICKED: the settings the
  // reader has chosen on the bar since then, by name ("tier", "band", "k",
  // "cap", "close", "rebalance", "move", "until", "sell", "days", and
  // "names" for the two menus); PENDING: those of a choice not drawn yet, added to PICKED
  // once it is and dropped when it is put back. A choice tells each setting
  // the reader picked as the bar shows it and every other one as the Trading
  // tab has it (syncPairs), so the Trading tab changes only what the reader
  // changed, never a setting the bar cannot show. UNSHOWN: the last proposal
  // could not be drawn, so the bar still shows the scenario before it (the
  // note says so, and every setting counts as picked: applyFailed)
  var TRADING = null, PICKED = {}, PENDING = {}, UNSHOWN = false;
  // TOLD: how many choices the bar has told the tab page (kalshi-bar's seq).
  // The tab page sends each proposal back with the number of the last choice
  // it had heard (kalshi-apply's seq), so one with a lower number was sent
  // before the bar's latest choice arrived there, and is set aside: the tab
  // page then takes that choice, or sends the Trading tab's proposal back
  // with its number
  var TOLD = 0;
  var SETTINGS = ['tier', 'band', 'k', 'cap', 'close', 'rebalance', 'move', 'until', 'sell',
                  'days', 'names'];
  // The trading page's single-valued fields in its query's order, each with
  // the setting a reader picks it by. "Skip if closing within"
  // (buy_min_days_to_close, setting "close") goes as the bar shows it only
  // from a page that shows its other choices (barValues), and only once the
  // reader picked it or a proposal could not be drawn (syncPairs,
  // applyFailed); otherwise it goes as the Trading tab has it, or is left
  // out when the bar knows no proposal that names it
  var SYNC_FIELDS = [['tier_floors', 'tier'], ['spread_min', 'band'], ['spread_max', 'band'],
                     ['k', 'k'], ['size_cap', 'cap'], ['rebalance', 'rebalance'],
                     ['min_price_move', 'move'], ['rebalance_min_days_to_maturity', 'until'],
                     ['sell_at', 'sell'], ['sell_min_days', 'days'],
                     ['buy_min_days_to_close', 'close']];
  // PICK: the menus' ticks as last asked for (pickKey), so a click that
  // leaves them as they were redraws nothing
  var PICK = '|';

  function byId(id) { return document.getElementById(id); }
  function setText(id, text) { var el = byId(id); if (el) { el.textContent = text; } }

  // A sparse series ([[axis index, value], ...], one point wherever the value
  // changes, always from index 0) back onto every date of the shared axis.
  function expand(sparse) {
    var out = new Array(N), j = 0, cur = null;
    for (var i = 0; i < N; i++) {
      while (j < sparse.length && sparse[j][0] <= i) { cur = sparse[j][1]; j++; }
      out[i] = cur;
    }
    return out;
  }
  function pick(arr, idx) { return idx.map(function(i) { return arr[i]; }); }
  // A number rounded to the nearest whole, an exact half to the even one, and
  // to a number of decimals the way Python's sparse series are rounded
  // (numpy's round: scale, round half to even, scale back)
  function rint(x) {
    var r = Math.round(x);
    return (Math.abs(x - Math.trunc(x)) === 0.5 && r % 2 !== 0) ? r - 1 : r;
  }
  function roundTo(x, digits) { var p = Math.pow(10, digits); return rint(x * p) / p; }
  // A view's own curve in dollars, on every date: its "eq" (shipped, or for
  // a category · tag view that ships "m" in its place, worked out by whole())
  function curveOf(v) { return expand(v.eq); }

  function bandIndex() { return parseInt(bandSel.value, 10); }
  function kIndex() { return parseInt(kSel.value, 10); }
  function capIndex() { return parseInt(capSel.value, 10); }
  // The Tier floors choice reads "off" only on a page whose base block
  // carries an off grid (the select stays disabled on any other)
  function offAt(t) { return !!(D.grid_off && t === 'off'); }
  function tiersOff() { return offAt(tierSel.value); }
  // The bands and k-hat breakdown as a Tier floors choice reads them
  function bandsAt(t) { return offAt(t) ? D.bands_off : D.bands; }
  function khatAt(t) { return offAt(t) ? D.khat_off : D.khat; }
  // The Rebalance choice reads "yes" only on a page whose base block carries
  // its grid (the select stays disabled on any other)
  function rebalanceOn(r) { return !!(D.grid_rebalance && r === 'yes'); }
  // The Sell choice s as a level's index into D.sell_levels, or null for
  // none (and on a page without the Sell view, whose select stays disabled)
  function sellAt(s) {
    return (D.sell_blocks && s !== 'none' && s !== undefined) ? parseInt(s, 10) : null;
  }
  // The number of the Sell block holding band b's chunk ids under a Tier
  // floors choice t (with them off, a band where the tiers do not bind
  // names its tier-on block), or null when the page has none for it
  function sellBlockId(t, b) {
    if (!D.sell_blocks) { return null; }
    var id = D.sell_blocks[offAt(t) ? 1 : 0][b];
    return (id === null || id === undefined) ? null : id;
  }
  // The grid of chunk ids for a Tier floors choice t and a Rebalance choice
  // r, with no sell level: null when the page holds none (rebalancing with
  // the tiers off, on a page with no tier-off rebalancing runs)
  function gridAt(t, r) {
    if (rebalanceOn(r)) { return offAt(t) ? D.grid_rebalance_off : D.grid_rebalance; }
    return offAt(t) ? D.grid_off : D.grid;
  }
  // The Min. price movement choice m counts only while the Rebalance choice
  // r is yes, on a page whose base block carries the minimums: 0 is "any"
  // (no minimum), i the i-th entry of D.moves
  function moveAt(r, m) {
    if (!rebalanceOn(r) || !D.grid_move) { return 0; }
    var i = parseInt(m, 10);
    return (i > 0 && i <= D.moves.length) ? i : 0;
  }
  // The grid of per-minimum chunk ids beside the Rebalance grid gridAt picks
  // for a Tier floors choice t: [band][k][cap] -> null (every minimum shows
  // the rebalancing cell) or one id per entry of D.moves; null when the page
  // holds none
  function moveGridAt(t) { return offAt(t) ? D.grid_move_off : D.grid_move; }
  // The "Rebalance until" choice u counts only while the Rebalance choice r
  // is yes, on a page whose base block carries the choices: 0 is "maturity"
  // (no days limit), i the i-th entry of D.maturity
  function untilAt(r, u) {
    if (!rebalanceOn(r) || !D.grid_maturity) { return 0; }
    var i = parseInt(u, 10);
    return (i > 0 && i <= D.maturity.length) ? i : 0;
  }
  // The grid of per-choice chunk ids beside the Min. price movement grid
  // moveGridAt picks for a Tier floors choice t: [band][k][cap] -> null
  // (every choice shows the movement cell) or [choice][0 for no minimum, i
  // for D.moves[i - 1]] -> id; null when the page holds none
  function untilGridAt(t) { return offAt(t) ? D.grid_maturity_off : D.grid_maturity; }
  // Whether the page shows other "Skip if closing within" choices: its base
  // block carries them (D.close, only on a page whose run worked them out)
  // and some choice has a grid. On any other page the select stays shut on
  // the run's own choice
  function closeShown() { return !!(D && D.close && D.close_state === 'shown'); }
  // Whether the page knows the run's own choice beside the others (D.close_own),
  // so a proposal's "Skip if closing within" can be read against them
  function closeKnown() {
    return !!(D && D.close && typeof D.close_own === 'number' && D.close_text);
  }
  // The "Skip if closing within" choice x (a select value: whole days) as its
  // place in D.close, or null for the run's own choice, for anything else,
  // and on a page that shows no other choice
  function closeAt(x) {
    if (!closeShown() || typeof x !== 'string' || !/^[0-9]+$/.test(x)) { return null; }
    var i = D.close.indexOf(parseInt(x, 10));
    return i >= 0 ? i : null;
  }
  // The grid of chunk ids of the choice at place i of D.close under a Tier
  // floors choice t ([band][k][cap] -> id or null), or null when the page
  // holds none for it
  function closeGridAt(t, i) {
    var grids = offAt(t) ? D.grid_close_off : D.grid_close;
    return (grids && grids[i]) || null;
  }
  // The chunk id of a scenario: band b, k, cap c, Tier floors choice t, Sell
  // choice s, Min. days choice d, Rebalance choice r, Min. price movement
  // choice m, "Rebalance until" choice u and "Skip if closing within" choice
  // x. At a choice x other than the run's own the id is that choice's own, in
  // its grid under t (closeGridAt), and r, m, u, s and d are not read: its
  // runs neither rebalance nor sell, and a missing grid or cell is null —
  // never another choice's chunk, nor the main grid's. Three results: an id; null for
  // a scenario the run never simulated (a whole grid missing included, and
  // any sell level of a run that rebalances, which the page never builds);
  // or undefined while a sell level's band block is not yet inflated
  // (choose() inflates it, then asks again). In a Sell block, -1 means the
  // setting sells nothing: the scenario's own chunk. With Rebalance yes and
  // a "Rebalance until" choice other than maturity, the id is that choice's,
  // at the minimum shown, in the scenario's cell of untilGridAt's grid (null
  // when the page holds no such grid); where that cell is null, and at
  // maturity, it is the movement cell's: with a minimum chosen, that
  // minimum's in the scenario's cell of moveGridAt's grid (null when the
  // page holds no such grid), or the rebalancing cell's own where that cell
  // is null.
  function chunkAt(b, k, c, t, s, d, r, m, u, x) {
    var xi = closeAt(x);
    if (xi !== null) {
      var cg = closeGridAt(t, xi);
      var own = cg && cg[b] && cg[b][k] ? cg[b][k][c] : null;
      return typeof own === 'number' ? own : null;
    }
    var g = gridAt(t, r), level = sellAt(s);
    if (level === null) {
      if (!g) { return null; }
      var mi = moveAt(r, m), ui = untilAt(r, u);
      if (ui > 0) {
        var ug = untilGridAt(t);
        if (!ug) { return null; }
        var cell = ug[b][k][c];
        // A null cell: no choice changes this scenario's runs, so it shows
        // the movement cell, below
        if (cell) {
          var row = cell[ui - 1];
          return (row && typeof row[mi] === 'number') ? row[mi] : null;
        }
      }
      if (mi > 0) {
        var mg = moveGridAt(t);
        if (!mg) { return null; }
        var ids = mg[b][k][c];
        if (ids) { return typeof ids[mi - 1] === 'number' ? ids[mi - 1] : null; }
      }
      return g[b][k][c];
    }
    // No base view of the scenario: no sell level of it either. Sell runs
    // never rebalance, so none is built for a run that does
    if (!g || rebalanceOn(r)) { return null; }
    var id = sellBlockId(t, b);
    if (id === null) { return null; }
    var entry = SELL[id];
    if (!entry || !entry.ready) { return undefined; }
    var rows = Array.isArray(entry.data) ? entry.data : null;
    var cell = rows ? rows[k][c] : null;
    if (!cell) { return null; }
    var v = cell[level * D.sell_days.length + parseInt(d, 10)];
    if (v === -1) { return g[b][k][c]; }
    return typeof v === 'number' ? v : null;
  }
  function cellChunk() {
    return chunkAt(bandIndex(), kIndex(), capIndex(), tierSel.value, sellSel.value,
                   daysSel.value, rebalanceSel.value, moveSel.value, untilSel.value,
                   closeSel.value);
  }
  // The select names a "Skip if closing within" choice other than the run's
  // own, whose runs neither rebalance nor sell
  function closeOther() { return closeAt(closeSel.value) !== null; }
  // The page as rendered: the primary scenario with the tier floors on and
  // Rebalance no
  function primaryChunk() { var p = D.primary; return D.grid[p[0]][p[1]][p[2]]; }
  // The bar's choice as the trading page's query (syncPairs), which the bar
  // tells the Trading tab, whatever the menus' ticks (syncBlocked refuses
  // those that stop it), or null as syncPairs.
  function syncQuery() {
    var pairs = syncPairs();
    return pairs === null ? null : pairs.map(function(p) {
      return encodeURIComponent(p[0]) + '=' + encodeURIComponent(String(p[1]));
    }).join('&');
  }
  // The bar's own settings for the scenario on screen (SHOWN), by the
  // trading page's field names: the Tier floors choice, the band's two ends,
  // k and the size cap; from a page that simulated rebalancing, the
  // Rebalance choice and, beside it always, the minimum price movement shown
  // (its dollars, or off for any, on a page with no minimums and whenever
  // Rebalance is no — a shut select can still name one); from a page that
  // also carries the "Rebalance until" choices, the days of the choice shown
  // (0, no days limit, for maturity and whenever Rebalance is no); from a
  // page with the Sell view, the level and the minimum of days shown (off
  // for both when Sell shows no level); and from a page that shows the other
  // "Skip if closing within" choices, the choice shown (off for 0, else its
  // whole days, as the Trading tab spells it). A field of a view the page
  // lacks is left out. So are the Rebalance and Sell fields at a "Skip if
  // closing within" choice other than the run's own, whose shut selects
  // the bar shows but whose runs neither rebalance nor sell: those fields
  // then go as the Trading tab has them, never as the shut selects read.
  // Each number as the base block holds it.
  function barValues(band, k, cap) {
    var out = {tier_floors: offAt(SHOWN[5]) ? 'off' : 'on', spread_min: band[0],
               spread_max: band[1], k: k, size_cap: cap};
    var xi = closeAt(SHOWN[11]);
    if (closeShown()) {
      var days = xi === null ? D.close_own : D.close[xi];
      if (typeof days === 'number') { out.buy_min_days_to_close = days === 0 ? 'off' : days; }
    }
    if (xi !== null) { return out; }
    if (D.grid_rebalance) {
      var mi = moveAt(SHOWN[6], SHOWN[9]);
      out.rebalance = rebalanceOn(SHOWN[6]) ? 'on' : 'off';
      out.min_price_move = mi > 0 ? D.moves[mi - 1].value : 'off';
      if (D.grid_maturity) {
        var ui = untilAt(SHOWN[6], SHOWN[10]);
        out.rebalance_min_days_to_maturity = ui > 0 ? D.maturity[ui - 1].value : 0;
      }
    }
    if (D.sell_blocks) {
      var level = sellAt(SHOWN[7]);
      out.sell_at = level === null ? 'off' : D.sell_levels[level].value;
      out.sell_min_days = level === null ? 'off' : D.sell_days[parseInt(SHOWN[8], 10)].value;
    }
    return out;
  }
  // The names in a Trading tab field (exclude_category or exclude_tag) that
  // the bar's menus do not list (nameAt, by nameOf over n names), in its order
  function unlistedIn(field, n, nameOf) {
    var names = TRADING === null ? [] : (TRADING[field] || []);
    return names.filter(function(name) { return nameAt(n, nameOf, name) < 0; });
  }
  // The query's [field, value] pairs for the bar's choice, or null when the
  // scenario on screen cannot become live settings: no sync target on the
  // page (D.sync), nothing drawn yet, a band the run did not record, or a k
  // or size cap the run did not record or that is not above zero. A field
  // goes as the bar shows it (barValues) when the reader picked its setting
  // since the Trading tab's proposal was last known (PICKED; after a
  // proposal the bar could not draw, every setting counts as picked:
  // applyFailed), or, for every field but "Skip if closing within"
  // (buy_min_days_to_close), when no proposal is known at all (TRADING
  // null). Otherwise it goes as the Trading tab has it when TRADING names
  // it, and is left out when TRADING does not (the server then keeps the
  // saved value). So "Skip if closing within" goes from the bar only when
  // the reader picked it, a field a told query left out stays out until the
  // reader picks it or a proposal names it, and a choice changes on the
  // Trading tab only what the reader changed, and never a setting the bar
  // cannot show: a value off the
  // page's choices, a sell level beside rebalancing, or a setting of a view
  // the page lacks, which goes as the Trading tab has it even when picked
  // (a choice can open or shut its select without showing it) and is left
  // out with no proposal known (the server then keeps the saved one). A
  // minimum price movement on a page with no minimums is such a setting
  // while Rebalance is yes, and so is every Rebalance and Sell field at a
  // "Skip if closing within" choice other than the run's own (barValues
  // leaves them out). Then, as the trading page settles its own form,
  // the minimum goes as off and the days limit as 0 with rebalancing off,
  // and the minimum of days as off with no sell level: the server refuses
  // either without its switch (a Trading tab proposal already holds them
  // so: its live settings refuse a minimum without its switch). The categories and the tags: those syncLists
  // sends — each category ticked, by its name on the bar, as
  // exclude_category, and each tag, as "Category · Tag", as exclude_tag —
  // with every one the Trading tab excludes that the menus do not list, once
  // the reader picked them (or with no proposal known); else exactly the
  // Trading tab's. Live runs exclude them, every other category and tag
  // trading, one this backtest never saw included. The server refuses, with
  // its reason, any other value the live settings reject. Each number is
  // written by String(), whose shortest form reads back as the same number.
  function syncPairs() {
    if (!D || !D.sync || !SHOWN) { return null; }
    var band = D.bands[SHOWN[0]].value, k = D.ks[SHOWN[1]].value, cap = D.caps[SHOWN[2]].value;
    if (!band || !(k > 0) || !(cap > 0)) { return null; }
    var bar = barValues(band, k, cap);
    // The fields of a view the page lacks, while picked
    var unseen = {min_price_move: !D.grid_move && rebalanceOn(SHOWN[6])};
    var out = {};
    SYNC_FIELDS.forEach(function(f) {
      var name = f[0], theirs = TRADING === null ? undefined : TRADING[name];
      var mine = PICKED[f[1]] && !unseen[name] ? bar[name] : undefined;
      if ((TRADING === null && name !== 'buy_min_days_to_close') || mine !== undefined) {
        if (bar[name] !== undefined) { out[name] = bar[name]; }
      } else if (theirs !== undefined) {
        out[name] = theirs[0];
      }
    });
    if (out.rebalance === 'off') {
      if (out.min_price_move !== undefined) { out.min_price_move = 'off'; }
      if (out.rebalance_min_days_to_maturity !== undefined) {
        out.rebalance_min_days_to_maturity = 0;
      }
    }
    if (out.sell_at === 'off' && out.sell_min_days !== undefined) { out.sell_min_days = 'off'; }
    var q = [];
    SYNC_FIELDS.forEach(function(f) {
      if (out[f[0]] !== undefined) { q.push([f[0], out[f[0]]]); }
    });
    function categoryAt(i) { return D.categories[i]; }
    function tagAt(i) { return subName(i, true); }
    if (TRADING === null || PICKED.names) {
      var sent = syncLists(SHOWN[3], SHOWN[4]);
      sent.cats.forEach(function(ci) { q.push(['exclude_category', D.categories[ci]]); });
      unlistedIn('exclude_category', D.categories.length, categoryAt).forEach(function(name) {
        q.push(['exclude_category', name]);
      });
      sent.tags.forEach(function(si) { q.push(['exclude_tag', subName(si, true)]); });
      unlistedIn('exclude_tag', D.subcats.length, tagAt).forEach(function(name) {
        q.push(['exclude_tag', name]);
      });
    } else {
      ['exclude_category', 'exclude_tag'].forEach(function(field) {
        (TRADING[field] || []).forEach(function(name) { q.push([field, name]); });
      });
    }
    if (typeof D.sync.source === 'string' && D.sync.source !== '') {
      q.push(['source', D.sync.source]);
    }
    return q;
  }
  // The categories and the tags the bar tells the Trading tab for a set of ticks, as
  // indexes in the bar's order. Every category ticked in the Exclude
  // categories menu goes as a category, and so does a kept category every one
  // of whose tags is ticked — the page shows it left out, and a tag of it this
  // backtest never saw must not trade either — but only with its letter-case
  // twins (CAT_TWINS, one category to the live filter), each of which must be
  // ticked or have every tag ticked too. Every other tag ticked goes as a tag.
  // split is true when a kept category has every tag ticked but a twin of it
  // still keeps a tag: the page shows it left out, yet the live filter, for
  // which the twins are one category, could not leave it out whole, so a tag
  // of it this backtest never saw would trade (syncBlockedByTicks then stops
  // it). The page's twin of the tests' _sync_lists and _sync_split.
  function syncLists(excluded, tags) {
    function whole(c) {
      if (excluded.indexOf(c) >= 0) { return true; }
      var own = 0, ticked = 0;
      D.subcats.forEach(function(sc, i) {
        if (sc[0] === c) { own++; if (tags.indexOf(i) >= 0) { ticked++; } }
      });
      return own > 0 && ticked === own;
    }
    var cats = excluded.slice(), split = false;
    D.categories.forEach(function(_, c) {
      if (cats.indexOf(c) >= 0) { return; }
      var group = [c].concat(CAT_TWINS[c] || []);
      if (group.every(whole)) {
        group.forEach(function(g) { if (cats.indexOf(g) < 0) { cats.push(g); } });
      } else if (whole(c)) {
        split = true;
      }
    });
    cats.sort(ascending);
    return {cats: cats, split: split, tags: tags.filter(function(i) {
      return cats.indexOf(D.subcats[i][0]) < 0;
    }).sort(ascending)};
  }
  // How many bytes these pairs take as a browser posts them back in a form
  // (the trading page's): what encodeURIComponent writes, but each of
  // ! ' ( ) ~ as three bytes where it writes one, and a space as "+" where it
  // writes three
  function formLength(pairs) {
    var n = pairs.length - 1;
    pairs.forEach(function(p) {
      [p[0], String(p[1])].forEach(function(text) {
        n += encodeURIComponent(text).length
          + 2 * (text.match(/[!'()~]/g) || []).length
          - 2 * (text.match(/ /g) || []).length;
      });
      n += 1;
    });
    return n;
  }
  // How many bytes a query takes on the trading page's address as the
  // browser sends it, which writes each apostrophe (left alone by
  // encodeURIComponent) as %27: three bytes, as the live dashboard's tab page
  // counts it before it takes the query
  function queryLength(q) {
    return q.length + 2 * (q.length - q.replace(/'/g, '').length);
  }
  // Why the Trading tab cannot follow the bar's choice for its ticks, in
  // Python's words, or null when it can. Ticks that keep none of the
  // scenario's trades (D.text.sync_all_excluded) — every category left out,
  // every tag of those kept ticked, or every category and tag with a trade
  // here; for a scenario the run never simulated, which has no trades to
  // count, only ticks that leave no category · tag at all — a view with no
  // trade, whose proposal would trade only categories and tags this backtest
  // gave no trade to. Two more only while the menus' ticks are what is told
  // (the reader picked them, or no proposal is known): every tag of a
  // category ticked while a letter-case twin of it keeps a tag (syncLists'
  // split, D.text.sync_twin_split), which the page shows left out but the
  // live filter could not leave out whole; a name the defaults server would
  // refuse among those sent (D.sync_refused, D.text.sync_refused). And a
  // query the Trading tab would not take in one proposal
  // (D.text.sync_too_long): too many categories, or too many tags, for the
  // server (D.sync.max_names, each name and letter-case twin counted as sent),
  // or a query longer than the tab page carries (D.sync.max_query_bytes,
  // queryLength) or than the trading page's form can post back
  // (D.sync.max_form_bytes, formLength).
  function syncBlockedByTicks() {
    var atoms = atomsOf(SHOWN[3], SHOWN[4]);
    if (atoms !== null && (C === null ? !atoms.length
                           : atoms.every(function(i) { return count('s' + i) === 0; }))) {
      return D.text.sync_all_excluded;
    }
    if (TRADING === null || PICKED.names) {
      var sent = syncLists(SHOWN[3], SHOWN[4]), refused = D.sync_refused;
      if (sent.split) { return D.text.sync_twin_split; }
      if (refused && (sent.cats.some(function(c) { return refused.categories.indexOf(c) >= 0; })
                      || sent.tags.some(function(t) { return refused.tags.indexOf(t) >= 0; }))) {
        return D.text.sync_refused;
      }
    }
    var pairs = syncPairs();
    if (pairs === null) { return null; }
    var named = {exclude_category: 0, exclude_tag: 0};
    pairs.forEach(function(p) { if (p[0] in named) { named[p[0]]++; } });
    if (named.exclude_category > D.sync.max_names || named.exclude_tag > D.sync.max_names
        || queryLength(syncQuery()) > D.sync.max_query_bytes
        || formLength(pairs) > D.sync.max_form_bytes) {
      return D.text.sync_too_long;
    }
    return null;
  }
  // Why the Trading tab cannot follow the scenario on screen, or null when
  // it can: a scenario that cannot become live settings
  // (D.text.sync_unrecorded), or ticks that stop it (syncBlockedByTicks)
  function syncBlocked() {
    return syncPairs() === null ? D.text.sync_unrecorded : syncBlockedByTicks();
  }
  // A message for the dashboard's tab page, sent to each of its two
  // addresses (D.sync.dashboard_origins; the browser delivers it only to the
  // one the tab page is at), and only on a page shown in its frame
  function tell(message) {
    if (!FRAMED || !D || !D.sync) { return; }
    D.sync.dashboard_origins.forEach(function(origin) {
      window.parent.postMessage(message, origin);
    });
  }
  // The red note on the Trading tab's proposal (TRADING): that the bar
  // could not draw it (UNSHOWN, D.text.sync_unshown), then each of its
  // settings the bar cannot show (missing, as wanted words them, in
  // D.text.sync_not_here); '' for neither
  function proposalNote(missing) {
    var out = [];
    if (UNSHOWN) { out.push(D.text.sync_unshown); }
    if (missing.length) {
      out.push(fill(D.text.sync_not_here, {items: missing.join(D.text.sync_join)}));
    }
    return out.join(' ');
  }
  // After a choice the READER made has been drawn, or shown as a scenario
  // the run never simulated: its settings count as picked (PENDING into
  // PICKED), and on a page shown in the dashboard the Trading tab is told
  // the bar's choice (kalshi-bar, with syncQuery), which it then shows
  // (TRADING, with nothing picked since), or, when it cannot follow it, told
  // nothing; the red note says why (syncBlocked), or else names what the bar
  // cannot show of what the Trading tab now shows (proposalNote, empty when
  // nothing). Told at a "Skip if closing within" choice other than the run's
  // own, the shut Rebalance and Sell selects are set to what the Trading tab
  // now has (keepShut). Then a proposal kept while the choice loaded is shown
  // (settled). Nothing is told for a choice put back or for a proposal shown
  // (reader false), and nothing on a page opened on its own.
  function refreshSync(reader) {
    if (!reader) { return; }
    Object.keys(PENDING).forEach(function(s) { PICKED[s] = true; });
    PENDING = {};
    if (!FRAMED || !D || !D.sync) { return; }
    var why = syncBlocked(), told = null;
    if (why === null) {
      told = syncQuery();
      TOLD += 1;
      tell({type: 'kalshi-bar', query: told, seq: TOLD});
      TRADING = parseQuery(told);
      PICKED = {};
      UNSHOWN = false;
      if (closeAt(SHOWN[11]) !== null) { keepShut(); }
    }
    setText('flt-sync-note', why === null ? proposalNote(wanted(TRADING).missing) : why);
    settled(told);
  }
  // At a "Skip if closing within" choice other than the run's own, the shut
  // Rebalance, Min. price movement, "Rebalance until", Sell and Min. days
  // selects show the Trading tab's settings as the bar knows them (TRADING,
  // as wanted reads them), since the bar told it those and not what the
  // shut selects read, so back at the run's own choice the bar shows them.
  // A field TRADING leaves out (a choice told while no proposal was known
  // leaves all five out) keeps what its select shows, and stays out of what
  // the bar tells until the reader picks it or a proposal names it
  // (syncPairs), so the Trading tab keeps its own. Nothing is drawn again:
  // the scenario on screen reads none of them
  function keepShut() {
    if (TRADING === null) { return; }
    var w = wanted(TRADING);
    rebalanceSel.value = w.r;
    moveSel.value = w.m;
    untilSel.value = w.u;
    sellSel.value = w.s;
    daysSel.value = w.d;
    SHOWN[6] = w.r;
    SHOWN[7] = w.s;
    SHOWN[8] = w.d;
    SHOWN[9] = w.m;
    SHOWN[10] = w.u;
    refreshSell();
  }
  // A reader's choice has settled: told (told, its query) or not (null,
  // when it could not be told or was put back). A proposal kept while it
  // loaded (DEFERRED) is shown now: the query told, which carries every
  // setting of that proposal the reader did not pick, or else the proposal
  // itself, as if it had come just after
  function settled(told) {
    var kept = DEFERRED;
    DEFERRED = null;
    if (kept !== null) { applyQuery(told !== null ? told : kept); }
  }
  // A choice put back (putBack, refuseMix): a reader's picks go with it and
  // the choice has settled untold; a proposal's leaves the bar on the
  // scenario before it (applyFailed)
  function undone(reader) {
    if (reader) {
      PENDING = {};
      settled(null);
    } else {
      applyFailed();
    }
  }
  // The Trading tab's proposal could not be drawn (a chunk or Sell block
  // that cannot be loaded, or ticks whose mix its list cannot give): the bar
  // still shows the scenario before it, which the red note says, so the
  // reader's next choice tells every setting as the bar shows it (each
  // counts as picked), but those of a view the page lacks
  function applyFailed() {
    UNSHOWN = true;
    PICKED = {};
    SETTINGS.forEach(function(s) { PICKED[s] = true; });
    if (FRAMED && TRADING !== null) {
      setText('flt-sync-note', proposalNote(wanted(TRADING).missing));
    }
  }
  function isPrimaryCell() {
    var p = D.primary;
    return bandIndex() === p[0] && kIndex() === p[1] && capIndex() === p[2];
  }
  // The run's own scenario: its cell, with the tiers on — or off at a band
  // the tiers do not reach (D.tier_binds false), whose off view IS that run —
  // Rebalance no, no sell level and the run's own "Skip if closing within"
  // choice (a run that rebalances or sells, or applies another choice, is
  // never the run as rendered)
  function isPrimary() {
    return isPrimaryCell() && !closeOther() && !rebalanceOn(rebalanceSel.value)
      && sellAt(sellSel.value) === null && (!tiersOff() || !D.tier_binds[bandIndex()]);
  }
  function list() { return C ? C.list : null; }
  function count(key) { var L = list(), v = L && L.views[key]; return v ? v.n : 0; }
  // A tag by name, with or without its category in front — joined as a saved
  // filter ties a tag to its category (D.mix.sep, config.TAG_SCOPE_SEPARATOR)
  function subName(i, withCategory) {
    var sc = D.subcats[i];
    return (withCategory ? D.categories[sc[0]] + D.mix.sep : '') + sc[1];
  }
  function ascending(a, b) { return a - b; }
  // A sort that keeps equal items in the order given, whatever the engine's own does
  function stableSort(items, compare) {
    return items.map(function(item, i) { return [item, i]; }).sort(function(a, b) {
      return compare(a[0], b[0]) || a[1] - b[1];
    }).map(function(pair) { return pair[0]; });
  }

  // The two menus. A menu's boxes as the page holds them (the "All" box
  // first), and the indexes ticked in it.
  function boxesOf(menu) {
    return menu.querySelectorAll
      ? Array.prototype.slice.call(menu.querySelectorAll('input')) : [];
  }
  function ticksOf(prefix, size) {
    var out = [];
    for (var i = 0; i < size; i++) {
      var box = byId(prefix + i);
      if (box && box.checked) { out.push(i); }
    }
    return out;
  }
  // The categories left out (their boxes ticked) and the tags ticked
  function excludedCats() { return ticksOf('flt-cat-', D.categories.length); }
  function tagTicks() { return ticksOf('flt-tag-', D.subcats.length); }
  // The categories kept when `excluded` are left out: all the others, as
  // indexes into D.categories. The views, the k-hat figures and the summary line are
  // worked out from these and the tags ticked in them (atomsOf).
  function keptCats(excluded) {
    var out = [];
    D.categories.forEach(function(_, i) { if (excluded.indexOf(i) < 0) { out.push(i); } });
    return out;
  }
  // The tag rows the Exclude tags menu shows: those of the categories kept
  function shownTags(excluded) {
    var out = [];
    D.subcats.forEach(function(sc, i) { if (excluded.indexOf(sc[0]) < 0) { out.push(i); } });
    return out;
  }
  // Every one of these indexes ticked, and the list not empty
  function allIn(want, have) {
    return want.length > 0 && want.every(function(i) { return have.indexOf(i) >= 0; });
  }
  // Every member of a twin group (TAG_TWINS, CAT_TWINS) ticked as soon as one is
  function withTwins(ticks, twins) {
    var out = ticks.slice();
    ticks.forEach(function(t) {
      (twins[t] || []).forEach(function(j) { if (out.indexOf(j) < 0) { out.push(j); } });
    });
    return out;
  }
  // The menus' boxes set to these ticks, a category's and a tag's case
  // twins with it
  function setTicks(excluded, tags) {
    excluded = withTwins(excluded, CAT_TWINS);
    tags = withTwins(tags, TAG_TWINS);
    D.categories.forEach(function(_, i) {
      var box = byId('flt-cat-' + i);
      if (box) { box.checked = excluded.indexOf(i) >= 0; }
    });
    D.subcats.forEach(function(_, i) {
      var box = byId('flt-tag-' + i);
      if (box) { box.checked = tags.indexOf(i) >= 0; }
    });
  }
  // The ticks as one string, to tell whether a click changed them
  function pickKey() { return excludedCats().join(',') + '|' + tagTicks().join(','); }
  // Before the data is in, a menu is cleared by its boxes alone (a browser
  // can restore old ticks on a reload): every box unticked, the "All" box
  // too, as Python renders them (ticked, it would exclude everything)
  function clearMenu(menu) {
    boxesOf(menu).forEach(function(box) { box.checked = false; });
  }
  function menusDisabled(off) {
    [catMenu, tagMenu].forEach(function(menu) {
      boxesOf(menu).forEach(function(box) { box.disabled = off; });
      menu.className = off ? 'flt-multi flt-off' : 'flt-multi';
      if (off) { menu.open = false; }
    });
  }
  // The category · tag views a set of ticks covers, as indexes into
  // D.subcats: every tag of each category kept that is not ticked. A tag's
  // case twins (TAG_TWINS, which include a twin category's tag of the same
  // name) are ticked with it, so the live filter, which reads them as one
  // tag, leaves them out together too. The page's twin of
  // config.trade_filter_for excluding the categories left out and the tags
  // ticked, each tied to its category — what the bar tells the Trading tab. null
  // when nothing is ticked: everything; empty when nothing is left: every
  // category left out, or every tag of those kept ticked.
  function atomsOf(excluded, tags) {
    if (!excluded.length && !tags.length) { return null; }
    var out = [];
    D.subcats.forEach(function(sc, i) {
      if (excluded.indexOf(sc[0]) < 0 && tags.indexOf(i) < 0) { out.push(i); }
    });
    return out;
  }
  // Nothing ticked: every trade, as Python's own view of them all shows it
  function noTicks(excluded, tags) { return atomsOf(excluded, tags) === null; }
  // A set of ticks by name (Python's _selection_name), with some box
  // ticked. A kept category every one of whose tags is ticked has nothing
  // left, so it is named as left out, after the categories ticked in the
  // Exclude categories menu. Every category left out reads as
  // D.text.sel_none. While no more categories remain than are left out, the
  // categories remaining are named (sel_only): each one's own name where no
  // tag of it is ticked, else the category except its ticked tags
  // (sel_less), joined by sel_join when one names tags (cut by only_more),
  // else by names_join (cut by names_more). Otherwise the categories left
  // out (sel_excluded), then each remaining category with ticked tags
  // except those tags (sel_less), joined by sel_join (cut by sel_more). A
  // tag ticked counts only in its own category: a case twin's tag of the
  // same name is ticked with it (TAG_TWINS) and named under its own
  // category. A list of category names past D.mix.names is cut to that
  // many and how many more (names_more); a list of tags likewise (tag_more
  // for one more, else tags_more).
  function selectionName(excluded, tags) {
    var T = D.text;
    function capped(entries, join, more) {
      var shown = entries.slice(0, D.mix.names).join(join);
      var extra = entries.length - D.mix.names;
      return extra <= 0 ? shown : fill(more, {names: shown, n: extra});
    }
    function listed(names) { return capped(names, T.names_join, T.names_more); }
    function tagList(names) {
      var extra = names.length - D.mix.names;
      return capped(names, T.names_join, extra === 1 ? T.tag_more : T.tags_more);
    }
    function own(c) { return tags.filter(function(t) { return D.subcats[t][0] === c; }); }
    function every(c) { return D.subcats.filter(function(sc) { return sc[0] === c; }).length; }
    function exceptTags(c) {
      return fill(T.sel_less, {category: D.categories[c], tags: tagList(own(c).map(
        function(t) { return subName(t, false); }))});
    }
    var remaining = [], leftOut = excluded.slice();
    keptCats(excluded).forEach(function(c) {
      var n = own(c).length;
      if (n && n === every(c)) { leftOut.push(c); } else { remaining.push(c); }
    });
    if (!remaining.length) { return T.sel_none; }
    if (leftOut.length && remaining.length <= leftOut.length) {
      var labels = remaining.map(function(c) {
        return own(c).length ? exceptTags(c) : D.categories[c];
      });
      if (remaining.some(function(c) { return own(c).length > 0; })) {
        return fill(T.sel_only, {names: capped(labels, T.sel_join, T.only_more)});
      }
      return fill(T.sel_only, {names: listed(labels)});
    }
    var parts = [];
    if (leftOut.length) {
      parts.push(fill(T.sel_excluded, {names: listed(leftOut.map(function(c) {
        return D.categories[c];
      }))}));
    }
    remaining.forEach(function(c) { if (own(c).length) { parts.push(exceptTags(c)); } });
    return capped(parts, T.sel_join, T.sel_more);
  }
  // The view of a chunk's list for a set of ticks: one of Python's own views
  // wherever the ticks cover exactly its trades (everything, one category,
  // one tag), the empty view where they cover none, and otherwise a mix
  // worked out here from the tags' views (mixView) — or null when this
  // list's tags cannot be mixed. window.__dashForceMix (never set by the
  // page; the tests set it) sends every selection with a trade through
  // mixView, so a mix can be compared with the view Python built.
  function tagKeysOf(L) {
    if (!L._tags) {
      L._tags = Object.keys(L.views).filter(function(k) { return k.charAt(0) === 's'; });
    }
    return L._tags;
  }
  function plainKey(L, keys) {
    if (keys.length === 1) { return keys[0]; }
    var every = tagKeysOf(L);
    if (keys.length === every.length) { return 'all'; }
    var c = D.subcats[parseInt(keys[0].slice(1), 10)][0];
    function inCategory(k) { return D.subcats[parseInt(k.slice(1), 10)][0] === c; }
    if (keys.every(inCategory) && keys.length === every.filter(inCategory).length
        && L.views['c' + c]) {
      return 'c' + c;
    }
    return null;
  }
  function viewFor(chunk, excluded, tags) {
    var L = chunk ? chunk.list : null;
    if (!L) { return D.empty; }
    var atoms = atomsOf(excluded, tags);
    if (atoms === null) { return L.views.all || D.empty; }
    var keys = atoms.map(function(i) { return 's' + i; })
      .filter(function(k) { return !!L.views[k]; });
    if (!keys.length) { return D.empty; }
    if (!window.__dashForceMix) {
      var plain = plainKey(L, keys);
      if (plain) { return whole(L.views[plain]); }
    }
    return mixView(chunk, keys);
  }

  // ── A mix of several categories and tags, worked out in the page ─────────
  // There are far too many combinations to ship a view of each, so a mix is
  // built from the chunk's category · tag views ("m": each one's running P&L
  // in dollars per trade type; "row": its line of the category table) and
  // per-trade arrays, with the constants and markup Python renders with
  // (D.mix) and Python's words (D.text). Each figure follows the Python
  // helper named beside it, so a mix reads as _view_payload would have
  // computed it for the same trades.

  // numpy's sum of doubles (pairwise): plain below 8 values, eight running
  // sums up to 128, halves beyond — so a mean here is the mean Python takes
  function pairSum(a, lo, n) {
    var i, res;
    if (n < 8) {
      res = 0;
      for (i = 0; i < n; i++) { res += a[lo + i]; }
      return res;
    }
    if (n <= 128) {
      var r = a.slice(lo, lo + 8);
      for (i = 8; i < n - (n % 8); i += 8) {
        for (var j = 0; j < 8; j++) { r[j] += a[lo + i + j]; }
      }
      res = ((r[0] + r[1]) + (r[2] + r[3])) + ((r[4] + r[5]) + (r[6] + r[7]));
      for (; i < n; i++) { res += a[lo + i]; }
      return res;
    }
    var half = Math.floor(n / 2);
    half -= half % 8;
    return pairSum(a, lo, half) + pairSum(a, lo + half, n - half);
  }
  function npSum(a) { return pairSum(a, 0, a.length); }
  // _compensated_sum's sum within a group: the decomposition's bars
  function groupSum(values) {
    var sum = 0, comp = 0;
    values.forEach(function(v) {
      var y = v - comp, t = sum + y;
      comp = t - sum - y;
      sum = t;
    });
    return sum;
  }
  // numpy's median: the middle value, or the mean of the two middle ones
  function median(values) {
    var s = values.slice().sort(ascending), mid = Math.floor(s.length / 2);
    return s.length % 2 ? s[mid] : (s[mid - 1] + s[mid]) / 2;
  }
  // A number with a fixed count of decimals as Python's format() writes it:
  // the exact value rounded half to even (toFixed alone rounds an exact half
  // up), and a negative that rounds to zero keeps its sign
  function fixed(x, digits) {
    if (!isFinite(x) || Math.abs(x) >= 1e21) { return String(x); }
    var neg = x < 0 || (x === 0 && 1 / x < 0);
    var s = Math.abs(x).toFixed(digits + 40), dot = s.indexOf('.');
    var body = s.slice(0, dot) + s.slice(dot + 1, dot + 1 + digits);
    var rest = s.slice(dot + 1 + digits), first = rest.charAt(0), up = first > '5';
    if (first === '5') {
      up = /[1-9]/.test(rest.slice(1)) || parseInt(body.charAt(body.length - 1), 10) % 2 === 1;
    }
    if (up) {
      var d = body.split(''), i = d.length - 1;
      while (i >= 0 && d[i] === '9') { d[i] = '0'; i--; }
      if (i >= 0) { d[i] = String(parseInt(d[i], 10) + 1); } else { d.unshift('1'); }
      body = d.join('');
    }
    var whole = body.slice(0, body.length - digits);
    return (neg ? '-' : '') + whole + (digits ? '.' + body.slice(body.length - digits) : '');
  }
  // Python's "%" formats (the value times 100, then fixed) and its "+" flag
  function pct(x, digits) { return fixed(x * 100, digits) + '%'; }
  function signed(text) { return text.charAt(0) === '-' ? text : '+' + text; }
  function zeros(n) {
    var out = new Array(n);
    for (var i = 0; i < n; i++) { out[i] = 0; }
    return out;
  }
  // A series on every date back to change points, as _sparse_on_axis ships one
  function sparse(values) {
    var out = [], prev;
    for (var i = 0; i < values.length; i++) {
      var v = isFinite(values[i]) ? values[i] : null;
      if (i === 0 || v !== prev) { out.push([i, v]); }
      prev = v;
    }
    return out;
  }
  // _decomposition_frame's month of an entry date: "YYYY-MM"
  function monthName(m) {
    var year = Math.floor(m / 12), month = m % 12 + 1;
    return ('000' + year).slice(-4) + '-' + (month < 10 ? '0' : '') + month;
  }
  function pnlColors(values) {
    return values.map(function(v) { return v >= 0 ? D.mix.profit : D.mix.loss; });
  }
  // _khat_delta: a k-hat less a k, to three decimals, a difference shown as
  // zero reading "+0.000"; red above zero, green otherwise
  function khatDelta(khat, k) {
    if (khat === null || k === null || k === undefined) {
      return [D.mix.none, D.styles.kpi_default];
    }
    var digits = fixed(Math.abs(khat - k), 3), zero = !/[1-9]/.test(digits);
    var up = !zero && khat - k > 0;
    return [(zero || up ? '+' : '-') + digits, D.mix.khat_delta[up ? 0 : 1]];
  }

  // A small cache: what make() gave for a key, for the last MIXES keys
  // asked for (the oldest forgotten first, and worked out again if asked for)
  function remember(cache, key, make) {
    if (!(key in cache.at)) {
      cache.at[key] = make();
      cache.keys.push(key);
      if (cache.keys.length > MIXES) { delete cache.at[cache.keys.shift()]; }
    }
    return cache.at[key];
  }
  // Category · tag views' curves added up: each trade type's running dollars
  // on every date ("m": parts, by label; labels in Python's order of the
  // types) and the curve itself, the starting balance plus all of them
  // (backtester._build_equity_curve; _return_by_trade_type)
  function addCurves(views) {
    var parts = {}, i;
    views.forEach(function(a) {
      a.m.forEach(function(part) {
        var y = expand(part[1]), sum = parts[part[0]] || (parts[part[0]] = zeros(N));
        for (var r = 0; r < N; r++) { sum[r] += y[r]; }
      });
    });
    var labels = D.mix.types.filter(function(label) { return !!parts[label]; });
    var V = new Array(N);
    for (i = 0; i < N; i++) {
      var pnl = 0;
      for (var l = 0; l < labels.length; l++) { pnl += parts[labels[l]][i]; }
      V[i] = D.mix.start + pnl;
    }
    return {labels: labels, parts: parts, V: V};
  }
  // _max_drawdown: each day's fall from the running peak, the deepest fall
  // and its first day
  function fallOf(V) {
    var peak = -Infinity, fall = new Array(N), deepest = Infinity, when = 0;
    for (var i = 0; i < N; i++) {
      if (V[i] > peak) { peak = V[i]; }
      fall[i] = (V[i] - peak) / peak;
      if (fall[i] < deepest) { deepest = fall[i]; when = i; }
    }
    return {fall: fall, deepest: deepest, when: when};
  }
  // The four series a view draws its curve from, as _view_payload ships
  // them (_performance_series and the curve itself, rounded as
  // _sparse_on_axis rounds each): the total return and each trade type's
  // line in percent of the starting balance, the drawdown in percent, and
  // the curve in dollars
  function curveSeries(c, fall) {
    var start = D.mix.start;
    return {
      total: sparse(c.V.map(function(v) { return roundTo((v / start - 1) * 100, 4); })),
      types: c.labels.map(function(label) {
        return [label, sparse(c.parts[label].map(function(x) {
          return roundTo(x / start * 100, 4);
        }))];
      }),
      dd: sparse(fall.map(function(x) { return roundTo(x * 100, 4); })),
      eq: sparse(c.V.map(function(v) { return roundTo(v, 2); }))
    };
  }
  // One of Python's views, ready to draw. A category · tag view that ships
  // its curve as "m" leaves out those of the four series above that this
  // arithmetic gives exactly as Python computed them (Python checked, with
  // the same steps: _curve_series_from_m): the ones left out are worked out
  // here, once, and kept on the view
  function whole(v) {
    if (v.m && !(v.total && v.types && v.dd && v.eq)) {
      var c = addCurves([v]), series = curveSeries(c, fallOf(c.V).fall);
      Object.keys(series).forEach(function(name) {
        if (!v[name]) { v[name] = series[name]; }
      });
    }
    return v;
  }
  // One mix, built once per chunk and set of tag views while it is among
  // the chunk's last MIXES
  function mixView(chunk, keys) {
    var L = chunk.list;
    L._mix = L._mix || {at: {}, keys: []};
    return remember(L._mix, keys.join(','), function() { return buildMix(chunk, keys); });
  }
  function buildMix(chunk, keys) {
    var L = chunk.list, M = D.mix, T = D.text, i;
    var atoms = keys.map(function(k) { return L.views[k]; });
    // A tag whose curve Python could not vouch for carries no "m": no mix
    if (!atoms.every(function(a) { return !!a.m; })) { return null; }
    var idx = [];
    atoms.forEach(function(a) { idx = idx.concat(a.idx); });
    idx.sort(ascending);
    var n = idx.length;
    function mine(arr) { return idx.map(function(t) { return arr[t]; }); }

    // The curve: the starting balance plus every tag's running dollars, kept
    // per trade type
    var curves = addCurves(atoms), V = curves.V;

    // Capital in open trades: the fee-inclusive stakes from each entry row
    // to its exit row (_capital_deployed), and what the curve itself carries
    // in them (_open_capital_from_curve), which the hurdle is charged on
    var entered = zeros(N), exited = zeros(N), paid = zeros(N);
    idx.forEach(function(t) {
      if (L.en[t] >= 0) { entered[L.en[t]] += L.st[t]; }
      if (L.ex[t] >= 0) { exited[L.ex[t]] += L.st[t]; paid[L.ex[t]] += L.pf[t]; }
    });
    var dep = new Array(N), open = new Array(N), staked = 0, paidOut = 0;
    for (i = 0; i < N; i++) {
      staked += entered[i] - exited[i];
      paidOut += paid[i];
      dep[i] = staked > 0 ? staked : 0;
      var carried = V[i] - M.start + staked - paidOut;
      open[i] = carried > 0 ? carried : 0;
    }

    // Daily returns and what they are measured against (_rf_hurdle): the
    // yield in force that day on the share of the value in open trades at
    // the previous close; nothing without rates
    var rates = M.rf ? expand(M.rf) : null, ret = new Array(N), excess = new Array(N);
    var lo = Infinity, hi = -Infinity;
    for (i = 0; i < N; i++) {
      ret[i] = i === 0 ? 0 : V[i] / V[i - 1] - 1;
      if (ret[i] !== ret[i]) { ret[i] = 0; }
      var hurdle = (rates && i > 0 && V[i - 1] > 0) ? rates[i] * (open[i - 1] / V[i - 1]) : 0;
      excess[i] = ret[i] - hurdle / M.year;
      lo = Math.min(lo, ret[i]);
      hi = Math.max(hi, ret[i]);
    }
    // _sharpe and _sortino; a curve that never moves reads 0 (_varies)
    var sharpe = 0, sortino = 0;
    if (hi - lo > M.flat) {
      var mean = npSum(excess) / N;
      var spread = Math.sqrt(npSum(excess.map(function(e) {
        return (mean - e) * (mean - e);
      })) / (N - 1));
      var down = Math.sqrt(npSum(excess.map(function(e) {
        var d = Math.min(e, 0);
        return d * d;
      })) / N);
      sharpe = spread > 0 ? mean / spread * Math.sqrt(M.year) : 0;
      sortino = down > 0 ? mean / down * Math.sqrt(M.year) : 0;
    }
    // _max_drawdown: the deepest fall from a running peak, and its first day
    var falls = fallOf(V), deepest = falls.deepest;
    var drawdown = pct(deepest, 1) + (deepest === 0 ? '' : ' (' + D.dates[falls.when] + ')');
    // _median_monthly_return: each month's last value over the one before,
    // the first month against the opening row
    var medianMonth = M.none;
    if (isFinite(V[0]) && V[0] > 0) {
      var ends = [];
      for (i = 0; i < N; i++) {
        if (i === N - 1 || D.dates[i].slice(0, 7) !== D.dates[i + 1].slice(0, 7)) {
          ends.push(V[i]);
        }
      }
      var months = ends.map(function(v, j) { return v / (j === 0 ? V[0] : ends[j - 1]) - 1; })
        .filter(function(r) { return isFinite(r); });
      if (months.length) { medianMonth = signed(pct(median(months), 1)); }
    }

    // _performance_kpis' cards
    var profits = mine(L.pf), ratios = mine(L.pr);
    var wins = profits.filter(function(p) { return p > 0; }).length;
    var kpi = {
      total_return: signed(pct((V[N - 1] - M.start) / M.start, 1)),
      sharpe: fixed(sharpe, 2),
      sortino: fixed(sortino, 2),
      max_drawdown: drawdown,
      win_rate: pct(wins / n, 1),
      avg_return: pct(npSum(ratios) / n, 1),
      median_return: pct(median(ratios), 1),
      median_monthly: medianMonth,
      trades: String(n)
    };

    // _decomposition_aggregates' bars: P&L by entry month, category,
    // category · tag and entry-price bucket
    function sumsBy(keyOf) {
      var groups = {}, order = [];
      idx.forEach(function(t) {
        var k = keyOf(t);
        if (k === null) { return; }
        if (!(k in groups)) { groups[k] = []; order.push(k); }
        groups[k].push(L.pf[t]);
      });
      order.sort(ascending);
      return {keys: order, sums: order.map(function(k) { return groupSum(groups[k]); })};
    }
    var byMonth = sumsBy(function(t) { return L.mo[t]; });
    var monthly = {x: byMonth.keys.map(monthName), y: byMonth.sums, c: pnlColors(byMonth.sums)};
    var byBucket = sumsBy(function(t) { return L.pb[t] < 0 ? null : L.pb[t]; });
    var price = {x: byBucket.keys.map(function(b) { return M.buckets[b]; }), y: byBucket.sums,
                 c: pnlColors(byBucket.sums)};
    var categoryOf = {};
    keys.forEach(function(k, j) {
      var c = D.subcats[parseInt(k.slice(1), 10)][0];
      atoms[j].idx.forEach(function(t) { categoryOf[t] = c; });
    });
    var byCategory = sumsBy(function(t) { return categoryOf[t]; });
    // Smallest first, equal bars in name order (the categories are sorted)
    var catBars = stableSort(byCategory.keys.map(function(c, j) {
      return {name: D.categories[c], value: byCategory.sums[j]};
    }), function(a, b) { return a.value - b.value; });
    var cat = {x: catBars.map(function(b) { return b.value; }),
               y: catBars.map(function(b) { return b.name; }),
               c: pnlColors(catBars.map(function(b) { return b.value; }))};
    // A tag's bar and table row are its own view's, in name order first
    var tagRows = atoms.map(function(a) {
      return {name: a.sub.y[0], value: a.sub.x[0], cells: a.row, pnl: a.row[M.cells.length],
              n: a.n};
    }).sort(function(a, b) { return a.name < b.name ? -1 : (a.name > b.name ? 1 : 0); });
    var subBars = stableSort(tagRows, function(a, b) { return a.value - b.value; });
    var sub = {x: subBars.map(function(b) { return b.value; }),
               y: subBars.map(function(b) { return b.name; }),
               c: pnlColors(subBars.map(function(b) { return b.value; })),
               h: Math.max(M.sub_height[0], M.sub_height[1] * subBars.length + M.sub_height[2])};
    // _category_table: the tags' rows, largest P&L first, each with its share
    // of the mix's total (none of a zero total)
    var total = npSum(profits);
    var table = fill(M.table_head, {groups: tagRows.length})
      + stableSort(tagRows, function(a, b) { return b.pnl - a.pnl; }).map(function(row) {
        var cells = {trades: row.n, color: row.pnl >= 0 ? M.profit : M.loss,
                     share: total === 0 ? M.none : pct(row.pnl / total, 0)};
        M.cells.forEach(function(name, j) { cells[name] = row.cells[j]; });
        return fill(M.row, cells);
      }).join('') + M.table_foot;

    // _reliability: the time-series trades' predictions against outcomes
    var probs = [], hits = [];
    idx.forEach(function(t) {
      if (L.cp[t] !== null && L.cp[t] !== undefined) { probs.push(L.cp[t]); hits.push(L.ca[t]); }
    });
    var cal = {brier: M.none, log_loss: M.none, title: T.cal_title_none, x: [], y: [],
               size: [], text: []};
    if (probs.length) {
      var brier = fixed(npSum(probs.map(function(p, j) {
        return (p - hits[j]) * (p - hits[j]);
      })) / probs.length, 4);
      var logLoss = fixed(npSum(probs.map(function(p, j) {
        var q = Math.max(M.log_clip, Math.min(1 - M.log_clip, p));
        return -(hits[j] * Math.log(q) + (1 - hits[j]) * Math.log(1 - q));
      })) / probs.length, 4);
      cal.brier = brier;
      cal.log_loss = logLoss;
      cal.title = fill(T.cal_title, {brier: brier, log_loss: logLoss});
      for (var b = 0; b + 1 < M.bins.length; b++) {
        var inBin = [], binHits = [];
        for (var j = 0; j < probs.length; j++) {
          if (M.bins[b] <= probs[j] && probs[j] < M.bins[b + 1]) {
            inBin.push(probs[j]);
            binHits.push(hits[j]);
          }
        }
        if (!inBin.length) { continue; }
        cal.x.push(npSum(inBin) / inBin.length);
        cal.y.push(npSum(binHits) / binHits.length);
        cal.size.push(Math.max(M.marker[0], Math.floor(inBin.length / M.marker[1])));
        cal.text.push(fill(T.cal_bin, {n: inBin.length}));
      }
    }

    // _best_and_worst: the most and least profitable trades, equal profits in
    // list order. A trade among the mix's first or last few is among its own
    // tag's, whose rows Python rendered: tag by tag, the same order names
    // the trade behind each row
    function byProfit(trades_) {
      return stableSort(trades_, function(a, b) { return L.pf[b] - L.pf[a]; });
    }
    var bestRow = {}, worstRow = {};
    atoms.forEach(function(a) {
      var order = byProfit(a.idx), from = Math.max(0, order.length - M.top);
      a.best.forEach(function(row, j) { bestRow[order[j]] = row; });
      a.worst.forEach(function(row, j) { worstRow[order[from + j]] = row; });
    });
    var ranked = byProfit(idx);
    var best = ranked.slice(0, M.top).map(function(t) { return bestRow[t]; });
    var worst = ranked.slice(-M.top).map(function(t) { return worstRow[t]; });
    if (best.concat(worst).some(function(row) { return !row; })) { return null; }

    var series = curveSeries(curves, falls.fall);
    return {
      n: n, idx: idx, kpi: kpi, mix: true,
      total: series.total, types: series.types, dd: series.dd, eq: series.eq,
      dep: sparse(dep.map(function(x) { return roundTo(x, 2); })),
      // _strategy_row
      bench: {'return': signed(pct(V[N - 1] / M.start - 1, 1)), sharpe: fixed(sharpe, 2),
              max_dd: pct(deepest, 1)},
      // The table's markup is kept with the mix (table_html), where one of
      // Python's views names a string of its chunk (table)
      monthly: monthly, cat: cat, sub: sub, price: price, table_html: table,
      cal: cal, best: best, worst: worst,
      // _one_to_one_extent
      k11: Math.max.apply(null, mine(L.kx).concat([M.k11[0]])) * M.k11[1]
    };
  }

  // Python's _trade_count, and a template's {name} fields filled as
  // str.format fills them there
  function trades(n) { return n + (n === 1 ? ' trade' : ' trades'); }
  function fill(template, values) {
    return template.replace(/\{(\w+)\}/g, function(field, name) {
      return name in values ? String(values[name]) : field;
    });
  }
  // A scenario in the summary's words: Python's _scenario_phrase, its band
  // named as the Tier floors choice t reads it (_band_where, _tier_off_where),
  // closed by Python's rebalancing phrase when the Rebalance choice r is yes
  // — followed by the phrase of the minimum the Min. price movement choice m
  // names, if any, and then by the phrase of the days the "Rebalance until"
  // choice u names, if any — and, when the Sell choice s names a level, by
  // that level's phrase and the phrase of the Min. days choice d. At a "Skip
  // if closing within" choice x other than the run's own (left out: the
  // run's own), whose runs neither rebalance nor sell, it is closed by that
  // choice's phrase instead (D.close_text.phrases)
  function scenarioAt(b, k, c, t, s, d, r, m, u, x) {
    var xi = closeAt(x);
    if (xi !== null) { r = 'no'; s = 'none'; }
    var level = sellAt(s), mi = moveAt(r, m), ui = untilAt(r, u);
    return fill(D.text.scenario, {where: bandsAt(t)[b].where, k: D.ks[k].text,
                                  cap: D.caps[c].text})
      + (xi !== null ? D.close_text.phrases[xi] : '')
      + (rebalanceOn(r) ? D.text.rebalance + (mi > 0 ? D.moves[mi - 1].phrase : '')
                          + (ui > 0 ? D.maturity[ui - 1].phrase : '') : '')
      + (level !== null ? D.sell_levels[level].phrase
                          + D.sell_days[parseInt(d, 10)].phrase : '');
  }
  function scenario() {
    return scenarioAt(bandIndex(), kIndex(), capIndex(), tierSel.value, sellSel.value,
                      daysSel.value, rebalanceSel.value, moveSel.value, untilSel.value,
                      closeSel.value);
  }
  // The summary line: the templates _filter_summary_text fills for the view
  // Python rendered, filled here for every other one. With any tick it
  // names the ticks (selectionName) and, for a view worked out here
  // (v.mix), closes on Python's note that the page combined it; with
  // nothing left (every category left out, or every tag of those kept
  // ticked) it has a line of its own (none_kept)
  function summary(v, excluded, tags) {
    var T = D.text, text, id = cellChunk();
    // Drawn only once a sell level's block is inflated, so never undefined
    // here; read as not shown should it be
    var shown = id !== null && id !== undefined;
    if (!shown) {
      text = fill(T.missing, {scenario: scenario()});
    } else if (noTicks(excluded, tags)) {
      text = fill(T.all, {scenario: scenario(), count: trades(v.n)});
      // Any other scenario closes on Python's other_scenario note — and the
      // primary cell with the tiers off at a binding band on other_run
      if (!isPrimary()) { text += isPrimaryCell() ? T.other_run : T.other_scenario; }
    } else if (!atomsOf(excluded, tags).length) {
      // Nothing left: every category left out, or every tag of those kept
      // ticked
      text = fill(T.none_kept, {scenario: scenario()});
    } else {
      text = fill(T.slice, {scenario: scenario(), selection: selectionName(excluded, tags),
                            n: v.n, band_count: trades(count('all'))})
        + (v.mix ? T.mix_note : '');
    }
    // While Rebalance is yes, Python's note on what an added purchase and a
    // part sold count as; and while a sell level is chosen its note on what a
    // sale is — neither at a "Skip if closing within" choice other than the
    // run's own, whose runs neither rebalance nor sell
    var own = !closeOther();
    setText('flt-summary', text + (own && rebalanceOn(rebalanceSel.value) && shown
                                   ? T.rebalance_note : '')
            + (own && sellAt(sellSel.value) !== null && shown ? T.sell_note : '') + T.unfiltered);
  }

  // Trace i of a figure Python drew, with new data: its styling (colours,
  // widths, fills, bins, hover) stays exactly what Python drew, and so do its
  // visibility and point selection — a legend click or a box/lasso selection
  // is not carried into another view (its point indexes would name other
  // points there), just as the trade-type lines drawn fresh beside it start
  // visible and unselected.
  function traceOf(id, i, data) {
    var gd = byId(id);
    var base = (gd && gd.data && gd.data[i]) ? gd.data[i] : {};
    var t = Object.assign({}, base, data);
    delete t.uid;
    delete t.visible;
    delete t.selectedpoints;
    return t;
  }
  function markerOf(id, i, extra) {
    var gd = byId(id);
    var base = (gd && gd.data && gd.data[i] && gd.data[i].marker) ? gd.data[i].marker : {};
    return Object.assign({}, base, extra);
  }
  // Every chart the script redraws, with its layout exactly as Python drew
  // it, captured now — as the page finishes loading, before any redraw, so
  // normally before the reader has zoomed or panned (a zoom made while the
  // page is still loading would be kept). A redraw starts from that copy,
  // never from the live layout, where a zoom leaves a fixed axis range that
  // would clip the next selection's data.
  var CHARTS = ['perf-cum', 'perf-dd', 'dec-monthly', 'dec-cat', 'dec-sub', 'dec-price',
                'dec-hold', 'cal-curve', 'diag-ret', 'diag-slip', 'risk-kelly', 'risk-dep',
                'bench-fig', 'khat-fig', 'kd-equity'];
  var drawn = {};
  CHARTS.forEach(function(id) {
    var gd = byId(id);
    if (gd && gd.layout) { drawn[id] = JSON.stringify(gd.layout); }
  });
  function redraw(id, traces, layoutPatch, title) {
    var gd = byId(id);
    if (!gd || !drawn[id] || !window.Plotly) { return; }
    var layout = Object.assign(JSON.parse(drawn[id]), layoutPatch || {});
    if (title !== undefined) {
      var base = (layout.title && typeof layout.title === 'object') ? layout.title : {};
      layout.title = Object.assign({}, base, {text: title});
    }
    Plotly.react(gd, traces, layout);
    // A body that was hidden has laid its charts out at no width at all
    Plotly.Plots.resize(gd);
  }
  // A chart whose height depends on its rows. A resize re-reads the chart's
  // box, and plotly.py writes the height on one of two boxes by version: on
  // the one around the chart (the chart itself 100% of it, 6.9) or on the
  // chart's own (older) — so both get it.
  function sizeTo(id, height) {
    var gd = byId(id);
    if (!gd) { return; }
    gd.style.height = height + 'px';
    if (gd.parentElement) { gd.parentElement.style.height = height + 'px'; }
  }
  function bars(id, spec, layoutPatch) {
    redraw(id, [traceOf(id, 0, {x: spec.x, y: spec.y,
                                marker: markerOf(id, 0, {color: spec.c})})], layoutPatch);
  }
  function show(prefix, has) {
    var empty = byId(prefix + '-empty'), body = byId(prefix + '-body');
    if (empty) { empty.style.display = has ? 'none' : ''; }
    if (body) { body.style.display = has ? '' : 'none'; }
  }
  // Trade rows: each [head, tail] pair is _trade_row's HTML, both halves
  // escaped by Python (the heads shared by every scenario chunk, in D.rows,
  // or a Sell chunk's own; the tails each chunk's own)
  function rows(pairs) {
    var heads = C.heads || D.rows;
    return pairs.map(function(p) { return heads[p[0]] + C.strings[p[1]]; }).join('');
  }

  function renderPerformance(v) {
    Object.keys(v.kpi).forEach(function(k) { setText('kpi-' + k, v.kpi[k]); });
    var traces = [traceOf('perf-cum', 0, {x: D.dates, y: expand(v.total)})];
    v.types.forEach(function(line) {
      var st = D.styles.types[line[0]] || {};
      traces.push({type: 'scatter', x: D.dates, y: expand(line[1]), name: line[0],
                   line: {color: st.color, width: st.width, dash: st.dash}});
    });
    redraw('perf-cum', traces);
    redraw('perf-dd', [traceOf('perf-dd', 0, {x: D.dates, y: expand(v.dd)})]);
  }
  function renderDecomposition(v, L) {
    bars('dec-monthly', v.monthly);
    bars('dec-cat', v.cat);
    sizeTo('dec-sub', v.sub.h);
    bars('dec-sub', v.sub, {height: v.sub.h});
    var table = byId('dec-table');
    if (table) {
      table.innerHTML = v.table_html !== undefined ? v.table_html : C.strings[v.table];
    }
    bars('dec-price', v.price);
    redraw('dec-hold', [traceOf('dec-hold', 0, {x: pick(L.hold, v.idx)})]);
  }
  function renderCalibration(v) {
    setText('kpi-brier', v.cal.brier);
    setText('kpi-log_loss', v.cal.log_loss);
    redraw('cal-curve', [
      traceOf('cal-curve', 0, {}),
      traceOf('cal-curve', 1, {x: v.cal.x, y: v.cal.y, text: v.cal.text,
                               marker: markerOf('cal-curve', 1, {size: v.cal.size})})],
      null, v.cal.title);
  }
  function renderDiagnostics(v, L) {
    redraw('diag-ret', [traceOf('diag-ret', 0, {x: pick(L.ret, v.idx)})]);
    redraw('diag-slip', [traceOf('diag-slip', 0, {x: pick(L.slip, v.idx)})]);
    var best = byId('diag-best'), worst = byId('diag-worst');
    if (best) { best.innerHTML = rows(v.best); }
    if (worst) { worst.innerHTML = rows(v.worst); }
  }
  function renderRisk(v, L) {
    redraw('risk-kelly', [
      traceOf('risk-kelly', 0, {x: pick(L.kx, v.idx), y: pick(L.ky, v.idx),
                                text: pick(L.kt, v.idx)}),
      traceOf('risk-kelly', 1, {x: [0, v.k11], y: [0, v.k11]})]);
    redraw('risk-dep', [traceOf('risk-dep', 0, {x: D.dates, y: expand(v.dep)})]);
  }
  function renderBenchmark(v) {
    setText('bench-return', v.bench['return']);
    setText('bench-sharpe', v.bench.sharpe);
    setText('bench-max_dd', v.bench.max_dd);
    // The strategy trace is redrawn; the S&P trace after it keeps its data
    var gd = byId('bench-fig'), traces = [traceOf('bench-fig', 0, {x: D.dates, y: curveOf(v)})];
    for (var i = 1; gd && gd.data && i < gd.data.length; i++) { traces.push(traceOf('bench-fig', i, {})); }
    redraw('bench-fig', traces);
  }

  // The k-hat chart describes what is ON SCREEN (SHOWN), never the selects:
  // while a chosen scenario's chunk is still loading the other sections keep
  // showing the last one drawn, and a Group-by change meanwhile must draw
  // that one too — so a chunk that then fails to load leaves nothing behind.

  // Several tags' k-hat figures at a band, pooled here from their groups'
  // raw counts — k-hat is the share of entries that settled in between over
  // the mean implied gap, backtester._calibration_bucket's arithmetic, with
  // the cells, bar label and k-hat − k per k written as Python writes them
  // (_khat_cells, _khat_bar_text, _khat_delta), and the forecast's two
  // scores per k: the tags' sums of squared misses and of log losses
  // (score_raw, backtester._forecast_score_sums) added up and divided by
  // their entries (_mean_forecast_scores), four decimals as
  // _forecast_score_texts writes them. null with no entry.
  function pooledKhat(band, atoms) {
    band._pool = band._pool || {at: {}, keys: []};
    return remember(band._pool, atoms.join(','), function() {
      var n = 0, events = 0, between = 0, gaps = 0, s = [0, 0, 0], ciKnown = true;
      // Per k: [sum of squared misses, sum of log losses], or null once a
      // tag without that k's sums is pooled (its score would leave it out)
      var scoreSums = D.ks.map(function() { return [0, 0]; });
      atoms.forEach(function(i) {
        var g = band.groups['s' + i];
        if (!g || !g.raw) { return; }
        n += g.n;
        events += g.events;
        between += g.raw[0];
        gaps += g.raw[1];
        if (g.ci_raw) {
          for (var j = 0; j < 3; j++) { s[j] += g.ci_raw[j]; }
        } else {
          // A tag pooled without its per-event sums: the interval would
          // leave its events out and read too narrow, so there is none
          ciKnown = false;
        }
        scoreSums = scoreSums.map(function(sum, ki) {
          var r = g.score_raw ? g.score_raw[ki] : null;
          return (sum && r) ? [sum[0] + r[0], sum[1] + r[1]] : null;
        });
      });
      if (!(n > 0)) { return null; }
      var rate = between / n, implied = gaps / n, k = implied > 0 ? rate / implied : null;
      return {n: n, events: events, rate: rate, implied: implied, k: k,
              text: fill(D.text.khat_bar, {n: n, events: events}),
              cells: [String(n), String(events), fixed(rate, 4), fixed(implied, 4),
                      k === null ? D.mix.none : fixed(k, 3)],
              delta: D.ks.map(function(kk) { return khatDelta(k, kk.value); }),
              scores: scoreSums.map(function(sum) {
                return sum ? [fixed(sum[0] / n, 4), fixed(sum[1] / n, 4)]
                           : [D.mix.none, D.mix.none];
              }),
              ci: ciKnown ? khatCiText(k, gaps, s, events) : D.text.khat_ci_blank};
    });
  }
  // The line under the k-hat card for a mix of tags: k-hat's confidence
  // interval, counting each event once. It uses _khat_interval's formula in
  // the same order, with _khat_ci_text's words, from the per-event sums the
  // tag groups carry (ci_raw; each event sits in one tag, so a mix's sums
  // are its tags' sums added) and the Student-t quantiles Python looked up
  // (khat_t). Its figure can differ from Python's only by float rounding at
  // a three-decimal tie, as every figure of a mix can. A dash with no
  // k-hat, fewer than two events, no positive gap, or none settled in
  // between (a range of no width)
  function khatCiText(k, gaps, s, events) {
    var t = D.khat_t ? D.khat_t[events - 1] : null;
    if (k === null || !(events >= 2) || !(gaps > 0) || typeof t !== 'number') {
      return D.text.khat_ci_blank;
    }
    var spread = Math.max(0, s[0] - 2 * k * s[1] + k * k * s[2]);
    if (!(spread > 0)) { return D.text.khat_ci_blank; }
    var half = t * (Math.sqrt(events / (events - 1) * spread) / gaps);
    return fill(D.text.khat_ci, {lo: fixed(Math.max(0, k - half), 3), hi: fixed(k + half, 3)});
  }
  // The group of Python's k-hat breakdown that a set of category · tag
  // views (atomsOf) is: "all" for everything, "c<i>" for every tag of one
  // category and no other tag, "s<i>" for one tag; null for any other set,
  // whose tags' groups are pooled (pooledKhat). Two choices are deliberate.
  // The whole-category test comes before the one-tag test, so a category
  // with a single tag reads as the category. And unlike plainKey there is
  // no "every tag" clause: ticks covering every tag of several categories
  // are pooled (on a page with one category they read as that category,
  // "c0"), so a calibration with no tag groups, only "all", shows nothing
  // for them, as for any other ticked selection.
  function khatKey(atoms) {
    if (atoms === null) { return 'all'; }
    // No tag kept: no group (and pooling nothing gives null)
    if (!atoms.length) { return null; }
    var c = D.subcats[atoms[0]][0];
    function inCategory(i) { return D.subcats[i][0] === c; }
    var own = D.subcats.filter(function(sc) { return sc[0] === c; }).length;
    if (atoms.every(inCategory) && atoms.length === own) { return 'c' + c; }
    return atoms.length === 1 ? 's' + atoms[0] : null;
  }
  // A band's k-hat figures for a set of ticks: Python's own group wherever
  // the ticks are one of its groups (khatKey: everything, one whole
  // category, one tag), else the covered tags' groups pooled (pooledKhat)
  function khatFor(band, excluded, tags) {
    if (!band) { return null; }
    var atoms = atomsOf(excluded, tags), key = khatKey(atoms);
    return key !== null ? (band.groups[key] || null) : pooledKhat(band, atoms);
  }
  // The k-hat chart's rows for a grouping: [{label, st, kind}], kind "all"
  // (the grouping's whole population), "selected" (kept by the filter on
  // screen) or "bar". By category: every category at the band shown, each
  // one kept marked (none while nothing is ticked). By tag: with one
  // category kept and the rest left out its tags alone, under its own
  // total; otherwise every tag. Either way the tags the ticks keep
  // (atomsOf) are marked, none while nothing is ticked. By band: every
  // band — as the Tier floors choice shown reads it — for the ticks shown
  // (khatFor).
  // _section_khat renders the same rows for the default (by category,
  // primary band, tier floors on, no filter), from the same payload.
  function khatRows(group) {
    var bi = SHOWN[0], excluded = SHOWN[3], tags = SHOWN[4], T = D.text, out = [];
    var B = bandsAt(SHOWN[5]), K = khatAt(SHOWN[5]);
    if (group === 'band') {
      K.forEach(function(b, i) {
        out.push({label: B[i].label, st: khatFor(b, excluded, tags),
                  kind: i === bi ? 'selected' : 'bar'});
      });
      return out;
    }
    var band = K[bi];
    if (!band) { return out; }
    // The categories marked: those the ticks keep trades from (a kept
    // category with every tag ticked keeps none), none while nothing is
    // ticked
    var atoms = atomsOf(excluded, tags), kept = keptCats(excluded);
    var markedCats = atoms === null ? [] : kept.filter(function(c) {
      return atoms.some(function(i) { return D.subcats[i][0] === c; });
    });
    if (group === 'tag') {
      var one = (excluded.length && kept.length === 1) ? kept[0] : null;
      // One category kept, every other left out: its own total heads the
      // chart and only its tags follow. Either way the tags kept are marked.
      var markedTags = atoms || [];
      out.push({label: one === null ? T.khat_all_tags
                                    : fill(T.khat_all_in, {category: D.categories[one]}),
                st: band.groups[one === null ? 'all' : 'c' + one] || null, kind: 'all'});
      D.subcats.forEach(function(sc, si) {
        if (one !== null && sc[0] !== one) { return; }
        var st = band.groups['s' + si];
        if (st) {
          out.push({label: subName(si, one === null), st: st,
                    kind: markedTags.indexOf(si) >= 0 ? 'selected' : 'bar'});
        }
      });
      return out;
    }
    out.push({label: T.khat_all_categories, st: band.groups.all || null, kind: 'all'});
    D.categories.forEach(function(name, ci) {
      var st = band.groups['c' + ci];
      if (st) {
        out.push({label: name, st: st,
                  kind: markedCats.indexOf(ci) >= 0 ? 'selected' : 'bar'});
      }
    });
    return out;
  }
  // The title _section_khat renders for the default, from the same template.
  // Grouped by band while the tiers shown are off, Python's
  // khat_scope_tier_off names that setting (grouped otherwise, the scope is
  // the band's own "where", which already names it)
  function khatTitle(group) {
    var T = D.text, scope;
    if (group === 'band') {
      scope = noTicks(SHOWN[3], SHOWN[4]) ? T.khat_every_category
                                          : selectionName(SHOWN[3], SHOWN[4]);
      if (offAt(SHOWN[5])) { scope = fill(T.khat_scope_tier_off, {scope: scope}); }
    } else {
      scope = bandsAt(SHOWN[5])[SHOWN[0]].where;
    }
    return fill(T.khat_title, {group: T.khat_group_words[group], scope: scope});
  }
  // The dashed line at the k shown, from the line Python drew at the run's
  // own (D.styles.khat_ref) — none when the k was not recorded
  function khatRef() {
    var kk = D.ks[SHOWN[1]], R = D.styles.khat_ref;
    if (kk.value === null) { return {shapes: [], annotations: []}; }
    return {shapes: [Object.assign({}, R.shape, {x0: kk.value, x1: kk.value})],
            annotations: [Object.assign({}, R.annotation, {
              x: kk.value, text: fill(D.text.khat_sized_at, {k: kk.label})})]};
  }
  // One table row: the group's name and the cells Python formatted
  function khatRow(label, cells) {
    var tr = document.createElement('tr');
    tr.style.borderBottom = '1px solid #E0E0E0';
    [label].concat(cells).forEach(function(text) {
      var td = document.createElement('td');
      td.style.padding = '4px 12px';
      td.textContent = text;
      tr.appendChild(td);
    });
    return tr;
  }
  function renderKhat() {
    var groupSel = document.getElementById('khat-group');
    if (!groupSel || !byId('khat-fig')) { return; }
    var group = groupSel.value, list_ = khatRows(group);
    var has = list_.some(function(r) { return r.st && r.st.n > 0; });
    // "Not recorded" (no calibration behind the rows) is not "none measured"
    var K = khatAt(SHOWN[5]);
    var recorded = group === 'band' ? K.some(function(b) { return b !== null; })
                                    : K[SHOWN[0]] !== null;
    setText('khat-empty', recorded ? D.text.khat_none : D.text.khat_not_recorded);
    show('khat', has);
    if (!has) { return; }
    var colors = D.styles.khat, h = D.styles.khat_height;
    // _khat_chart_height, from the same constants
    var height = Math.max(h[0], h[1] * list_.length + h[2]);
    sizeTo('khat-fig', height);
    redraw('khat-fig', [traceOf('khat-fig', 0, {
      y: list_.map(function(r) { return r.label; }),
      x: list_.map(function(r) { return r.st ? r.st.k : null; }),
      text: list_.map(function(r) { return r.st ? r.st.text : ''; }),
      customdata: list_.map(function(r) { return r.st ? r.st.cells : D.khat_blank; }),
      marker: markerOf('khat-fig', 0, {color: list_.map(function(r) { return colors[r.kind]; })})
    })], Object.assign({height: height}, khatRef()), khatTitle(group));
    var body = byId('khat-rows');
    if (body) {
      body.textContent = '';
      list_.forEach(function(r) {
        body.appendChild(khatRow(r.label, r.st ? r.st.cells : D.khat_blank));
      });
    }
  }

  // The Portfolio Performance section's k-hat cards, for what is ON SCREEN
  // (SHOWN, like the k-hat chart): the k-hat figures of the band, Tier floors
  // choice and ticks shown (khatFor: the k-hat breakdown's own group, or
  // several tags' groups pooled) — its table cell — and its k-hat − k at
  // the k shown, text and colour as Python formats them (_khat_kpis), the
  // line under k-hat, its confidence interval (the group's "ci"), and the
  // forecast's two scores (squared miss, log loss) at the k shown (the
  // group's "scores"), in the default colour. Nothing to show is the blank cell in
  // the default colour. None of it is on a page without the cards (no
  // sweep): then nothing is done.
  function renderKhatCards() {
    var khat = byId('kpi-khat'), delta = byId('kpi-khat_delta');
    if (!khat || !delta) { return; }
    var brier = byId('kpi-khat_brier'), logLoss = byId('kpi-khat_log_loss');
    var note = byId('kpi-khat_note');
    var st = khatFor(khatAt(SHOWN[5])[SHOWN[0]], SHOWN[3], SHOWN[4]);
    var blank = [D.khat_blank[4], D.styles.kpi_default];
    var known = st !== null && st.k !== null;
    khat.textContent = st ? st.cells[4] : blank[0];
    khat.style.color = known ? D.styles.khat_card : D.styles.kpi_default;
    var d = (st && st.delta) ? st.delta[SHOWN[1]] : blank;
    delta.textContent = d[0];
    delta.style.color = d[1];
    // The line under k-hat: the same group's confidence interval
    if (note) { note.textContent = (st && st.ci) ? st.ci : D.text.khat_ci_blank; }
    // The forecast's two scores at the k shown
    var sc = (st && st.scores) ? st.scores[SHOWN[1]] : [blank[0], blank[0]];
    [brier, logLoss].forEach(function(el, i) {
      if (!el) { return; }
      el.textContent = sc[i];
      el.style.color = D.styles.kpi_default;
    });
  }
  // One row of the interval-discount section's per-k table: Python's cells
  // (_kd_cells), the k shown in bold — the row _kd_row_html renders
  function kdRow(cells, bold) {
    var tr = document.createElement('tr');
    tr.style.borderBottom = '1px solid #E0E0E0';
    cells.forEach(function(text, i) {
      var td = document.createElement('td');
      td.style.padding = '6px 16px';
      if (i === 0) { td.style.fontWeight = bold ? '700' : '400'; }
      td.textContent = text;
      tr.appendChild(td);
    });
    return tr;
  }
  // The interval-discount section, at the primary spread band, for the k and
  // size cap ON SCREEN (SHOWN): its two cards, its equity curve and title,
  // and its per-k table at that cap — all from D.kd, which Python built
  // (_KdVisitor). Its band, Tier floors choice, Rebalance choice, category
  // and tag never reach it: it is the primary band's run with the
  // tier floors on. A page whose section is static (no kd: no recorded band,
  // or its data could not be built) is left as Python drew it.
  function renderKd() {
    var K = D.kd;
    if (!K || !byId('kd-equity')) { return; }
    var ki = SHOWN[1], ci = SHOWN[2], d = K.delta[ki], curve = K.curves[ki][ci];
    setText('kpi-kd_k', K.k_text[ki]);
    var dEl = byId('kpi-kd_delta');
    if (dEl) { dEl.textContent = d[0]; dEl.style.color = d[1]; }
    redraw('kd-equity', [traceOf('kd-equity', 0, {x: curve ? D.dates : [],
                                                  y: curve ? expand(curve) : []})],
           null, K.titles[ci][ki]);
    var body = byId('kd-rows');
    if (body) {
      body.textContent = '';
      K.rows[ci].forEach(function(cells, i) {
        if (cells) { body.appendChild(kdRow(cells, i === ki)); }
      });
    }
  }

  // The two menus as their ticks stand: each row's text with the trade
  // count of the scenario on screen; the Exclude tags menu showing the tags of the
  // categories kept only, a tag named with its category unless every other
  // category is left out (lone; on a page of one category nothing is left
  // out, so its tags keep their category's name, as Python rendered
  // them); each "All" box ticked while every box it stands for is ticked
  // (every category, or every tag the Exclude tags menu shows); and each button
  // reading nothing ticked, every box ticked, the one name ticked, or how
  // many — in Python's words (D.text.menu_*)
  function refreshMenus() {
    var excluded = excludedCats(), tags = tagTicks(), T = D.text, seen = shownTags(excluded);
    var allOut = excluded.length > 0 && excluded.length === D.categories.length;
    var lone = excluded.length > 0 && keptCats(excluded).length === 1;
    D.categories.forEach(function(name, i) {
      setText('flt-cat-' + i + '-text', name + ' (' + count('c' + i) + ')');
    });
    D.subcats.forEach(function(sc, i) {
      var row = byId('flt-tag-' + i + '-row');
      if (row) { row.hidden = seen.indexOf(i) < 0; }
      setText('flt-tag-' + i + '-text', subName(i, !lone) + ' (' + count('s' + i) + ')');
    });
    catAll.checked = allOut;
    var allTags = allIn(seen, tags);
    tagAll.checked = allTags;
    setText('flt-cat-label', !excluded.length ? T.menu_cat_none : (allOut ? T.menu_cat_every
      : (excluded.length === 1 ? D.categories[excluded[0]] : fill(T.menu_cat_n, {n: excluded.length}))));
    setText('flt-tag-label', !tags.length ? T.menu_tag_none : (allTags ? T.menu_tag_all
      : (tags.length === 1 ? subName(tags[0], !lone) : fill(T.menu_tag_n, {n: tags.length}))));
  }
  // Each band option named as the Tier floors select reads it (Python's
  // "option" text: "max(tier,0.2)-0.6 (primary)" with the tiers on,
  // "0.2-0.6 (primary)" off)
  function relabelBands() {
    var B = bandsAt(tierSel.value);
    for (var i = 0; i < bandSel.options.length; i++) {
      bandSel.options[i].text = B[parseInt(bandSel.options[i].value, 10)].option;
    }
  }
  // Each "Skip if closing within" option but the run's own shut where its
  // choice has no grid under the Tier floors choice shown, as Python renders
  // one that has none at all: such a choice is never drawn from another's file
  function markCloseOptions() {
    if (!closeShown()) { return; }
    for (var i = 0; i < closeSel.options.length; i++) {
      var at = closeAt(closeSel.options[i].value);
      if (at !== null) { closeSel.options[i].disabled = !closeGridAt(tierSel.value, at); }
    }
  }

  function render(v, excluded, tags) {
    var L = list(), has = v.n > 0;
    summary(v, excluded, tags);
    setText('hdr-trades', String(v.n));
    // Shown before drawing, so every chart is laid out at its real width
    ['dec', 'cal', 'diag', 'risk'].forEach(function(p) { show(p, has); });
    renderPerformance(v);
    if (has) {
      renderDecomposition(v, L);
      renderCalibration(v);
      renderDiagnostics(v, L);
      renderRisk(v, L);
    }
    renderBenchmark(v);
    renderKhat();
    // Both read SHOWN, which draw() recorded just before this render, and
    // both return at once on a page that lacks their elements or data
    renderKhatCards();
    renderKd();
    // The Scenario Explorer's selects follow the scenario ON SCREEN (SHOWN),
    // named by its option labels (Python's _band_option, _k_option and
    // _cap_option name both grids — the band always by its tier-on label,
    // stable across a Tier floors change — and the choice itself, "on" or
    // "off"); the explorer moves an axis only when the label on it changed
    // since the last call, so this call after a category or tag redraw
    // moves nothing. A page without the explorer's grid has no such
    // function, and nothing is called
    if (typeof window.dashScenarioSelect === 'function') {
      window.dashScenarioSelect(D.bands[SHOWN[0]].label, D.ks[SHOWN[1]].label,
                                D.caps[SHOWN[2]].label, SHOWN[5]);
    }
  }

  // A block is gzip-compressed JSON in base64 (_pack_text), inflated by the
  // browser's own DecompressionStream: a block in the page (inflate), or the
  // text a chunk file handed over (inflateText).
  function inflateText(text) {
    var bin = atob(text.trim());
    var bytes = new Uint8Array(bin.length);
    for (var i = 0; i < bin.length; i++) { bytes[i] = bin.charCodeAt(i); }
    var stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream('gzip'));
    return new Response(stream).text().then(function(raw) { return JSON.parse(raw); });
  }
  function inflate(el) {
    return inflateText(el.textContent);
  }
  // Every chunk but the page's first (an id at or past D.inline_chunks: any
  // other scenario's, and the Sell select's) is a file of its own in
  // D.sidecar_dir, holding one call to window.__dashChunk with its packed
  // text: loaded through a <script src> element, which a page opened from
  // disk may load where fetch() may not.
  // The element that ran the call names the chunk; WAITING holds each load
  // in flight by id, and a file that fails to load, or runs without handing
  // anything over, rejects it in Python's words (D.text).
  var WAITING = {};
  window.__dashChunk = function(el, text) {
    var key = el ? el.getAttribute('data-chunk') : null;
    var waiting = key !== null ? WAITING[key] : null;
    if (waiting) { delete WAITING[key]; waiting.resolve(text); }
  };
  function sidecarText(id) {
    return new Promise(function(resolve, reject) {
      var key = String(id), src = D.sidecar_dir + '/chunk-' + key + '.js';
      var el = document.createElement('script');
      WAITING[key] = {resolve: resolve, reject: reject};
      function settle(template) {
        if (el.parentNode) { el.parentNode.removeChild(el); }
        if (WAITING[key]) {
          delete WAITING[key];
          reject(new Error(fill(template, {file: src})));
        }
      }
      el.setAttribute('data-chunk', key);
      el.onload = function() { settle(D.text.sidecar_empty); };
      el.onerror = function() { settle(D.text.sidecar_missing); };
      el.src = src;
      document.head.appendChild(el);
    });
  }
  // A DRAWN chunk becomes the most recently used; beyond KEEP of them the
  // least recently drawn is dropped (the primary's is never counted or
  // dropped). Only drawing counts as use, so the chunk on screen is always
  // the most recently used and is never the one dropped.
  function touch(id) {
    if (id === primaryChunk()) { return; }
    var at = KEPT.indexOf(id);
    if (at >= 0) { KEPT.splice(at, 1); }
    KEPT.push(id);
    while (KEPT.length > KEEP) { delete CHUNKS[KEPT.shift()]; }
  }
  // One chunk, inflated once. Started from a resolved promise, so a
  // synchronous throw (a damaged block, a missing element) lands in the
  // rejection handler; a failed entry is dropped, so a later choice can try
  // again. An inflate that finishes after the reader has chosen another
  // scenario is handed to nobody: it is dropped rather than kept (it was
  // never drawn, so it is not in KEPT, which bounds what is kept).
  function load(id) {
    var entry = CHUNKS[id];
    if (!entry) {
      entry = CHUNKS[id] = {data: null};
      entry.promise = Promise.resolve().then(function() {
        // In the page itself (the first chunk), or a file beside it
        return id < D.inline_chunks ? inflate(byId('dash-chunk-' + id))
                                    : sidecarText(id).then(inflateText);
      }).then(function(data) {
        if (id === primaryChunk() || id === cellChunk()) { entry.data = data; }
        else { delete CHUNKS[id]; }
        return data;
      }, function(err) { delete CHUNKS[id]; throw err; });
    }
    return entry.promise;
  }
  // One Sell block (a band's chunk ids at every sell level and minimum of
  // days), inflated once and kept: entry.ready marks it usable. Started from
  // a resolved promise, so a synchronous throw (a damaged block, a missing
  // element) lands in the rejection handler; a failed entry is dropped, so a
  // later choice can try again.
  function loadSell(id) {
    var entry = SELL[id];
    if (!entry) {
      entry = SELL[id] = {ready: false, data: null};
      entry.promise = Promise.resolve().then(function() {
        return inflate(byId('dash-sell-' + id));
      }).then(function(data) {
        entry.data = data;
        entry.ready = true;
        return data;
      }, function(err) { delete SELL[id]; throw err; });
    }
    return entry.promise;
  }
  // The Min. days select counts only while Sell names a level: it is shut
  // while Sell names none, and on a page without the Sell view
  function refreshDays() {
    daysSel.disabled = !D || !D.sell_blocks || sellAt(sellSel.value) === null;
  }
  // The Min. price movement select counts only while Rebalance is yes: it is
  // shut while Rebalance is no, and on a page whose base block carries no
  // minimum. Shut, it keeps its value.
  function refreshMove() {
    moveSel.disabled = !D || !D.grid_move || !rebalanceOn(rebalanceSel.value);
  }
  // The "Rebalance until" select counts only while Rebalance is yes: it is
  // shut while Rebalance is no, and on a page whose base block carries no
  // choices. Shut, it keeps its value.
  function refreshUntil() {
    untilSel.disabled = !D || !D.grid_maturity || !rebalanceOn(rebalanceSel.value);
  }
  // No sell level is built for a run that rebalances: while Rebalance is yes,
  // Sell is set to no level and shut, and it opens again when Rebalance goes
  // back to no. A page without the Sell view keeps Sell shut. The Min. days,
  // Min. price movement and "Rebalance until" selects are opened or shut to
  // match, and then all five as the "Skip if closing within" choice says
  // (refreshClose).
  function refreshSell() {
    if (D && D.sell_blocks) {
      var shut = rebalanceOn(rebalanceSel.value);
      if (shut) { sellSel.value = 'none'; }
      sellSel.disabled = shut;
    }
    refreshDays();
    refreshMove();
    refreshUntil();
    refreshClose();
  }
  // At a "Skip if closing within" choice other than the run's own, the
  // Rebalance, Min. price movement, "Rebalance until", Sell and Min. days
  // selects (GREYED) are shut and keep their values — their results exist
  // for the run's own choice only, so they reach nothing there — and the grey
  // note beside the select says what that choice's results leave out
  // (D.close_text.note). Back at the run's own choice the note is cleared
  // and they open as refreshSell leaves them: Rebalance whenever the page
  // has its view, the others as its choice says. On a page that shows no
  // other choice nothing changes
  function refreshClose() {
    if (!D) { return; }
    var other = closeOther();
    if (other) {
      GREYED.forEach(function(s) { s.disabled = true; });
    } else {
      rebalanceSel.disabled = !D.grid_rebalance;
    }
    if (D.close_text && closeShown()) {
      setText('flt-close-note', other ? D.close_text.note : '');
    }
  }
  // Draw the scenario the selects and the menus' ticks name, from a chunk
  // (null for a scenario the run never simulated), and record it as SHOWN
  // with that chunk as C. False — nothing drawn, nothing recorded — when
  // the ticks ask for a mix that chunk's list cannot give (viewFor)
  function draw(chunk) {
    var excluded = excludedCats(), tags = tagTicks();
    var v = viewFor(chunk, excluded, tags);
    if (v === null) { return false; }
    C = chunk;
    refreshMenus();
    SHOWN = [bandIndex(), kIndex(), capIndex(), excluded, tags, tierSel.value,
             rebalanceSel.value, sellSel.value, daysSel.value, moveSel.value, untilSel.value,
             closeSel.value];
    render(v, excluded, tags);
    refreshSell();
    return true;
  }
  // A scenario that could not be shown: a chunk or Sell block that could
  // not be loaded (err: why), or ticks whose mix its list cannot give (err
  // null). The sections still show the last scenario drawn (the k-hat chart
  // included — it reads SHOWN): every select goes back to it, and the menus'
  // ticks too, since ticks made while the chunk was loading were never
  // drawn either — the menus rebuilt for the ticks shown — and the line
  // says what could not be shown, in Python's words; the Tier floors,
  // "Skip if closing within", Rebalance, Min. price movement, "Rebalance
  // until", Sell and Min. days choices go back too, with the band options
  // named and the closing options marked for the first, Sell shut again
  // while a rebalancing scenario is shown, the Min. price movement and
  // "Rebalance until" selects shut again when one is not, the Min. days
  // select shut again when Sell names none, and all five shut again at a
  // "Skip if closing within" choice other than the run's own
  function putBack(err) {
    var tried = scenario(), ticks = selectionName(excludedCats(), tagTicks());
    bandSel.value = String(SHOWN[0]);
    tierSel.value = SHOWN[5];
    closeSel.value = SHOWN[11];
    rebalanceSel.value = SHOWN[6];
    moveSel.value = SHOWN[9];
    untilSel.value = SHOWN[10];
    sellSel.value = SHOWN[7];
    daysSel.value = SHOWN[8];
    relabelBands();
    markCloseOptions();
    kSel.value = String(SHOWN[1]);
    capSel.value = String(SHOWN[2]);
    setTicks(SHOWN[3], SHOWN[4]);
    refreshMenus();
    PICK = pickKey();
    refreshSell();
    var still = scenarioAt(SHOWN[0], SHOWN[1], SHOWN[2], SHOWN[5], SHOWN[7], SHOWN[8],
                           SHOWN[6], SHOWN[9], SHOWN[10], SHOWN[11]);
    // A mix that could not be shown: the ticks tried and the scenario they
    // were tried at, then what is ticked again now — and at which scenario,
    // when the selects went back to another one too
    setText('flt-summary', err === null
      ? fill(D.text.mix_unavailable, {
          selection: ticks, failed: tried,
          shown: noTicks(SHOWN[3], SHOWN[4]) ? D.text.mix_still_all
            : fill(D.text.mix_still, {selection: selectionName(SHOWN[3], SHOWN[4])}),
          at: tried === still ? '' : fill(D.text.mix_still_at, {scenario: still})})
      : fill(D.text.unavailable, {failed: tried, reason: String(err), scenario: still}));
  }
  // A chunk whose list could not give the mix asked for was never drawn:
  // dropped unless it is the page's own or one drawn before (KEPT bounds
  // only those), then everything goes back
  function refuseMix(id) {
    if (id !== primaryChunk() && KEPT.indexOf(id) < 0) { delete CHUNKS[id]; }
    putBack(null);
  }
  // The selects or the ticks changed: draw their scenario — at once when its
  // chunk is loaded (or it has none), else once it is; a later choice
  // supersedes it. reader: the reader made the choice (a proposal shown from
  // the Trading tab is not one), so once it is drawn the Trading tab is told
  // (refreshSync), and while it loads SETTLING holds a proposal off. A
  // choice that cannot be drawn puts every select back (putBack, refuseMix),
  // then undone says what that means for the Trading tab
  function choose(reader) {
    // Before the bar has a scenario on screen (its base block or its primary
    // scenario's chunk could not be loaded, so its selects stay shut) there
    // is nothing to draw from and nothing to put a choice back to: a change
    // then does nothing, and the Trading tab is told nothing
    if (SHOWN === null) { return; }
    var seq = ++SEQ, id = cellChunk();
    SETTLING = false;
    if (id === undefined) {
      // A sell level at a band whose Sell block is not inflated yet: once the
      // block is in, the choice is made again, unless a later one came first
      SETTLING = !!reader;
      setText('flt-summary', fill(D.text.loading, {scenario: scenario()}));
      loadSell(sellBlockId(tierSel.value, bandIndex())).then(function() {
        if (seq === SEQ) { choose(reader); }
      }, function(err) {
        if (seq === SEQ) { SETTLING = false; putBack(err); undone(reader); }
      });
      return;
    }
    if (id === null) {
      // A scenario the run never simulated: shown as such, and told as any
      if (draw(null)) { refreshSync(reader); }
      return;
    }
    var entry = CHUNKS[id];
    if (entry && entry.data) {
      if (draw(entry.data)) {
        touch(id);
        refreshSync(reader);
      } else {
        refuseMix(id);
        undone(reader);
      }
      return;
    }
    // While the chunk loads, the selects name a scenario the page does not
    // show yet: the Trading tab is told it only once it is drawn (never when
    // the choice is put back)
    SETTLING = !!reader;
    setText('flt-summary', fill(D.text.loading, {scenario: scenario()}));
    load(id).then(function(chunk) {
      if (seq !== SEQ) { return; }
      SETTLING = false;
      if (draw(chunk)) {
        touch(id);
        refreshSync(reader);
      } else {
        refuseMix(id);
        undone(reader);
      }
    }, function(err) {
      if (seq !== SEQ) { return; }
      SETTLING = false;
      putBack(err);
      undone(reader);
    });
  }
  // The bar cannot work: the base block, or the primary scenario's chunk,
  // could not be loaded. Every select and both menus are disabled. The one
  // sentence the script words itself is the line for a base block it could
  // not read, which is where Python's templates are.
  function unavailable(reason) {
    SELECTS.forEach(function(s) { s.disabled = true; });
    menusDisabled(true);
    if (D) {
      var p = D.primary;
      // The page as rendered (no "Skip if closing within" choice named: the run's own)
      var here = scenarioAt(p[0], p[1], p[2], 'on', 'none', '0', 'no', '0', '0');
      setText('flt-summary', fill(D.text.unavailable,
                                  {failed: here, reason: reason, scenario: here}));
      return;
    }
    setText('flt-summary', 'The filter could not load its data (' + reason
      + '); every section shows the primary spread band’s full run.');
  }
  // A browser can restore a <select>'s last choice, or a box's tick, on a
  // reload, or on going back; the page as rendered is the primary scenario's
  // unfiltered view with the tier floors on, the run's own "Skip if closing
  // within" choice, Rebalance no, no minimum price movement, "Rebalance
  // until" at maturity and no sell level, so the bar is
  // set back to it: every select to its rendered
  // option, both menus to nothing ticked. Python renders the selects and the
  // menus' boxes disabled: they are enabled once the
  // base block and the primary scenario's chunk are inflated, so no choice
  // can be made (or lost) before it can be drawn — and a category or tag
  // tick never meets an unloaded chunk.
  SELECTS.forEach(function(s) {
    s.selectedIndex = 0;
    for (var i = 0; i < s.options.length; i++) {
      if (s.options[i].defaultSelected) { s.selectedIndex = i; }
    }
  });
  clearMenu(catMenu);
  clearMenu(tagMenu);
  if (!window.DecompressionStream || !window.Response || !window.Blob) {
    unavailable('this browser cannot decompress it');
    return;
  }
  // Base block, then the primary scenario's chunk, then the selects. Started
  // from a resolved promise, so an error thrown while the inflate is starting
  // (atob on a damaged block) lands in the same handler as a later one.
  Promise.resolve().then(function() { return inflate(dataEl); }).then(function(data) {
    D = data;
    N = D.dates.length;
    (D.tag_twins || []).forEach(function(group) {
      group.forEach(function(i) { TAG_TWINS[i] = group; });
    });
    (D.category_twins || []).forEach(function(group) {
      group.forEach(function(c) { CAT_TWINS[c] = group; });
    });
    return load(primaryChunk());
  }).then(function(chunk) {
    if (SEQ === 0) {
      C = chunk;
      // Nothing ticked: no category left out (SHOWN[3]) and no tag (SHOWN[4])
      SHOWN = D.primary.concat([[], [], tierSel.value, rebalanceSel.value, sellSel.value,
                                daysSel.value, moveSel.value, untilSel.value,
                                closeSel.value]);
    }
    // A run with no tier-off (or Rebalance, or Sell) view keeps that select
    // disabled, and a page that shows no other "Skip if closing within"
    // choice keeps that one shut; the Min. days select opens only while Sell
    // names a level, the Min. price movement and "Rebalance until" selects
    // only while Rebalance is yes, and Sell is shut while a rebalancing
    // scenario is chosen (refreshSell, just below, shuts what this loop opened)
    SELECTS.forEach(function(s) {
      s.disabled = (s === tierSel && !D.grid_off) || (s === rebalanceSel && !D.grid_rebalance)
        || (s === sellSel && !D.sell_blocks) || (s === closeSel && !closeShown());
    });
    menusDisabled(false);
    markCloseOptions();
    refreshSell();
    // Ready: the tab page, on a page shown in its frame, is told so once, and
    // answers with the Trading tab's proposal (applyQuery)
    READY = true;
    tell({type: 'kalshi-ready'});
  }, function(err) { unavailable(String(err)); });

  // A reader's choice: the settings it picks (PENDING, see TRADING), then
  // its scenario drawn
  function readerChose(settings) {
    settings.forEach(function(s) { PENDING[s] = true; });
    choose(true);
  }
  [[bandSel, 'band'], [kSel, 'k'], [capSel, 'cap']].forEach(function(entry) {
    entry[0].addEventListener('change', function() {
      if (!D) { return; }
      readerChose([entry[1]]);
    });
  });
  tierSel.addEventListener('change', function() {
    // Nothing to switch to without a tier-off view (the select stays shut)
    if (!D || !D.grid_off) { return; }
    relabelBands();
    markCloseOptions();
    readerChose(['tier']);
  });
  closeSel.addEventListener('change', function() {
    // Nothing to switch to on a page that shows no other choice (the select
    // stays shut). At another choice the Rebalance and Sell selects shut,
    // keeping their values, and open again at the run's own (refreshClose);
    // only the choice itself counts as picked, so those go to the Trading
    // tab as it has them
    if (!closeShown()) { return; }
    refreshSell();
    readerChose(['close']);
  });
  // Rebalance back to no on a page with the Sell view: Sell and Min. days
  // go to the Trading tab's sell level and minimum of days (TRADING), as the
  // bar shows them with rebalancing off (wanted), so a level the bar could
  // not show beside rebalancing is shown again. A level off the page's
  // choices leaves Sell as it stands (its minimum of days still goes to the
  // Trading tab's when the page offers it), and no proposal known leaves both
  function sellBack() {
    if (!D.sell_blocks || TRADING === null) { return; }
    var q = Object.create(null);
    Object.keys(TRADING).forEach(function(name) { q[name] = TRADING[name]; });
    q.rebalance = ['off'];
    var w = wanted(q);
    sellSel.value = w.s;
    daysSel.value = w.d;
  }
  rebalanceSel.addEventListener('change', function() {
    // Nothing to switch to without the Rebalance view, nor at a "Skip if
    // closing within" choice other than the run's own (the select stays shut;
    // so do the four after it)
    if (!D || !D.grid_rebalance || closeOther()) { return; }
    // Sell goes to no level and shuts while Rebalance is yes, and opens again
    // on the Trading tab's sell level when it goes back to no (sellBack); the
    // Min. price movement and "Rebalance until" selects open with yes. Those
    // two count as picked: the bar shows the values Rebalance opens or shuts
    // them on. So do Sell and Min. days with yes, which shuts Sell at no
    // level; with no they go as the Trading tab has them, which Sell now
    // shows (the red note names a level it cannot)
    var yes = rebalanceOn(rebalanceSel.value);
    if (!yes) { sellBack(); }
    refreshSell();
    readerChose(yes ? ['rebalance', 'move', 'until', 'sell', 'days']
                    : ['rebalance', 'move', 'until']);
  });
  moveSel.addEventListener('change', function() {
    // The minimum counts only while Rebalance is yes, on a page that carries
    // the minimums (the select is shut otherwise)
    if (!D || !D.grid_move || !rebalanceOn(rebalanceSel.value) || closeOther()) { return; }
    readerChose(['move']);
  });
  untilSel.addEventListener('change', function() {
    // The days count only while Rebalance is yes, on a page that carries the
    // choices (the select is shut otherwise)
    if (!D || !D.grid_maturity || !rebalanceOn(rebalanceSel.value) || closeOther()) {
      return;
    }
    readerChose(['until']);
  });
  sellSel.addEventListener('change', function() {
    // Nothing to switch to without the Sell view (the select stays shut)
    if (!D || !D.sell_blocks || closeOther()) { return; }
    // The Min. days select opens with a level and shuts when Sell names none.
    // It counts as picked only when the level opens it (the bar shows the
    // minimum the level opens it on); from one level to another it goes as
    // the Trading tab has it, which the red note names when the bar cannot
    // show it, and with no level it goes as none anyway
    var opened = daysSel.disabled;
    refreshDays();
    readerChose(opened ? ['sell', 'days'] : ['sell']);
  });
  daysSel.addEventListener('change', function() {
    // The days count only while Sell names a level (the select is shut otherwise)
    if (!D || !D.sell_blocks || sellAt(sellSel.value) === null || closeOther()) { return; }
    readerChose(['days']);
  });
  // A box of a menu was ticked or unticked (the event names the box). The
  // ticks are put in order first. The category "All" box leaves out every
  // category, or, when every one is left out already, none; a category box
  // takes the categories that differ from it only in letter case with it
  // (CAT_TWINS), left out or kept, and a category left out loses its ticked
  // tags, since none of its trades is shown to leave out. The tag "All" box
  // ticks every tag the Exclude tags menu shows (the kept categories'
  // tags), leaving out every trade, or, when every one is ticked already,
  // unticks them; a tag box takes the tags that differ from it only in
  // letter case with it (TAG_TWINS). Ticking a tag never touches the
  // categories. Then the scenario is drawn again, unless the click left the
  // ticks as they were. The menu stays open, so several boxes can be ticked
  // in a row.
  function onTick(menu, ev) {
    if (!D) { return; }
    var id = (ev && ev.target && ev.target.id) || '';
    var excluded = excludedCats(), tags = tagTicks();
    if (menu === catMenu) {
      if (id === 'flt-cat-all') {
        var allCats = D.categories.map(function(_, i) { return i; });
        excluded = excluded.length === allCats.length ? [] : allCats;
      } else {
        // The box clicked takes its case twins with it, ticked or unticked
        var clickedCat = /^flt-cat-(\d+)$/.exec(id);
        var catTwins = clickedCat ? (CAT_TWINS[parseInt(clickedCat[1], 10)] || []) : [];
        if (catTwins.length && !ev.target.checked) {
          excluded = excluded.filter(function(c) { return catTwins.indexOf(c) < 0; });
        }
        excluded = withTwins(excluded, CAT_TWINS);
      }
      tags = tags.filter(function(t) { return excluded.indexOf(D.subcats[t][0]) < 0; });
    } else if (id === 'flt-tag-all') {
      var seen = shownTags(excluded);
      tags = allIn(seen, tags) ? [] : seen;
    } else {
      // The box clicked takes its case twins with it, ticked or unticked
      var clicked = /^flt-tag-(\d+)$/.exec(id);
      var twins = clicked ? (TAG_TWINS[parseInt(clicked[1], 10)] || []) : [];
      if (twins.length && !ev.target.checked) {
        tags = tags.filter(function(t) { return twins.indexOf(t) < 0; });
      }
      tags = withTwins(tags, TAG_TWINS);
    }
    setTicks(excluded, tags);
    refreshMenus();
    var key = pickKey();
    if (key === PICK) { return; }
    PICK = key;
    readerChose(['names']);
  }
  catMenu.addEventListener('change', function(ev) { onTick(catMenu, ev); });
  tagMenu.addEventListener('change', function(ev) { onTick(tagMenu, ev); });
  // An open menu closes on a click outside it and on Escape (where the page
  // can listen for them)
  if (document.addEventListener) {
    document.addEventListener('click', function(ev) {
      [catMenu, tagMenu].forEach(function(menu) {
        if (menu.open && !(menu.contains && menu.contains(ev.target))) { menu.open = false; }
      });
    });
    document.addEventListener('keydown', function(ev) {
      if (ev.key === 'Escape') { catMenu.open = false; tagMenu.open = false; }
    });
  }
  if (khatGroup) {
    khatGroup.addEventListener('change', function() {
      if (!D || !SHOWN) { return; }
      renderKhat();
    });
  }
  // ── The Trading tab's proposal, shown on the bar ─────────────────────────
  // A query as the trading page writes it (Python's urlencode: each field as
  // name=value, joined by &, a space as + and every other character outside
  // a URL's own as %XX), read into each field's values in order, or null
  // when it cannot be read. Read by hand: not every runtime the page's tests
  // run under has URLSearchParams
  function parseQuery(query) {
    var out = Object.create(null);
    function decode(text) { return decodeURIComponent(text.replace(/\+/g, ' ')); }
    try {
      query.split('&').forEach(function(part) {
        if (part === '') { return; }
        var at = part.indexOf('=');
        var name = decode(at < 0 ? part : part.slice(0, at));
        var value = at < 0 ? '' : decode(part.slice(at + 1));
        (out[name] = out[name] || []).push(value);
      });
    } catch (err) {
      return null;
    }
    return out;
  }
  // A setting's value from the Trading tab's query in the words of the
  // table on the Trading tab (config.live_setting_text): a share or a dollar
  // amount in hundredths (0.1 as 10: a 10% size cap, a 10c minimum price
  // movement; 0.85 as 85: an 85% sell level), a size cap of 1 as no cap, a
  // "Rebalance until" limit as days before maturity, and a spread band as
  // none for 0 to 1, else its two ends as numbers (0.0 as 0: the shortest
  // form that reads back as the number, which is Python's %g form for an
  // end of six digits or fewer, as the table writes it; one below 0.0001 in
  // Python's exponent form, 5e-05). A value that is not a number, which the
  // trading page never sends, keeps the query's spelling inside those words
  function hundredths(text) {
    var x = queryNumber(text);
    return x === null ? text : String(Math.round(x * 10000) / 100);
  }
  function capText(text) {
    var x = queryNumber(text);
    return x !== null && x >= 1 ? D.text.sync_cap_full
                                : fill(D.text.sync_percent, {n: hundredths(text)});
  }
  function untilText(text) {
    return text === '1' ? D.text.sync_until_one : fill(D.text.sync_until_many, {n: text});
  }
  function bandText(low, high) {
    var lo = queryNumber(low), hi = queryNumber(high);
    function end(x, text) {
      if (x === null) { return text; }
      var s = x !== 0 && Math.abs(x) < 1e-4 ? x.toExponential() : String(x);
      return s.replace(/e([+-])([0-9])$/, 'e$10$2');
    }
    if (lo === 0 && hi === 1) { return D.text.sync_band_none; }
    return fill(D.text.sync_band_value, {low: end(lo, low), high: end(hi, high)});
  }
  // A "Skip if closing within" value as the query writes it: off as 0, a
  // whole number of days (one to six digits, as the defaults server reads
  // one) as that number, or null for anything else
  function closeDays(text) {
    if (text === 'off') { return 0; }
    return /^[0-9]{1,6}$/.test(text) ? parseInt(text, 10) : null;
  }
  // A number as the query writes it (Python's repr of the float, or a whole
  // number of days), or null for anything else
  function queryNumber(text) {
    if (typeof text !== 'string' || !/^-?[0-9.]+(e[-+]?[0-9]+)?$/i.test(text)) { return null; }
    var x = Number(text);
    return isFinite(x) ? x : null;
  }
  // The place of the entry whose value is exactly x (for a band, whose value
  // is its two ends, exactly x and y) in a list of the base block's entries,
  // or -1. Exact, never within a tolerance: the query and the page both
  // write Python's own floats, so a setting on the page's grid reads back as
  // that very number, and the bar then tells back exactly the setting the
  // Trading tab proposed
  function placeOf(entries, x, y) {
    for (var i = 0; i < entries.length; i++) {
      var v = entries[i].value;
      if (y === undefined ? v === x : (!!v && v[0] === x && v[1] === y)) { return i; }
    }
    return -1;
  }
  // The place of a name among n listed ones (nameOf(i)): exactly, else
  // regardless of letter case (toLowerCase); -1 when none is. Two names
  // alike in lower case are alike in Python's casefold too, which the live
  // filter and the page's twin groups go by, so a name is never matched to
  // one the live filter tells apart; a rarer spelling casefold alone joins
  // (ß and ss) is not matched, and so is kept as the Trading tab has it and
  // named as not listed (syncPairs, wanted)
  function nameAt(n, nameOf, name) {
    var folded = -1, lower = name.toLowerCase();
    for (var i = 0; i < n; i++) {
      var listed = nameOf(i);
      if (listed === name) { return i; }
      if (folded < 0 && listed.toLowerCase() === lower) { folded = i; }
    }
    return folded;
  }
  // What the bar shows for a proposal: each select's value and the menus'
  // ticks (every category and tag it excludes, with their letter-case twins,
  // a tag of a category excluded left out as the menus leave it out), each
  // setting the proposal leaves out, or the bar cannot show, kept as it
  // stands; and, in the bar's order, the words naming each setting the bar
  // cannot show (missing): a value off the page's choices, a choice of a
  // view the page lacks, a category or tag its menus do not list, a sell
  // level beside rebalancing, which the bar never shows together (it shows
  // the rebalancing), a "Skip if closing within" choice whose results the
  // page could not show (D.close_text.unavailable), and, at a "Skip if
  // closing within" choice other than the run's own, the rebalancing (with
  // its minimum price movement and days limit) and the sell level (with its
  // minimum of days) the bar would show at the run's own choice
  // (D.close_text.not_with) — which the shut selects still show, kept for
  // the run's own choice. "Skip if closing within" is read only on a page
  // that knows the run's own choice beside the others (closeKnown); on any
  // other the Trading tab's value is kept and not named
  function wanted(q) {
    var T = D.text, F = T.sync_fields, missing = [];
    function one(name) { var v = q[name]; return v && v.length ? v[0] : null; }
    function miss(template, field, value) {
      missing.push(fill(template, {field: F[field], value: value}));
    }
    var w = {b: bandIndex(), k: kIndex(), c: capIndex(), t: tierSel.value,
             r: rebalanceSel.value, m: moveSel.value, u: untilSel.value,
             s: sellSel.value, d: daysSel.value, x: closeSel.value, ex: [], tags: [],
             missing: missing};
    var low = one('spread_min'), high = one('spread_max');
    if (low !== null && high !== null) {
      var b = placeOf(D.bands, queryNumber(low), queryNumber(high));
      if (b >= 0) { w.b = b; }
      else { miss(T.sync_off_grid, 'band', bandText(low, high)); }
    }
    var tier = one('tier_floors');
    if (tier === 'on') { w.t = 'on'; }
    else if (tier === 'off') {
      if (D.grid_off) { w.t = 'off'; } else { miss(T.sync_no_view, 'tier', T.sync_off); }
    }
    var k = one('k');
    if (k !== null) {
      var ki = placeOf(D.ks, queryNumber(k));
      if (ki >= 0) { w.k = ki; } else { miss(T.sync_off_grid, 'k', k); }
    }
    var cap = one('size_cap');
    if (cap !== null) {
      var ci = placeOf(D.caps, queryNumber(cap));
      if (ci >= 0) { w.c = ci; } else { miss(T.sync_off_grid, 'cap', capText(cap)); }
    }
    // "Skip if closing within": the run's own choice, or another whose grid
    // the page holds under the Tier floors choice shown; a choice the run
    // worked out (one of config's) that the page cannot show, or any other
    // value, is named and the select keeps its choice
    var notWith = null;
    if (closeKnown()) {
      var CT = D.close_text, close = one('buy_min_days_to_close');
      if (close !== null) {
        var within = closeDays(close), at = within === null ? -1 : D.close.indexOf(within);
        var words = within !== null && CT.values[String(within)] !== undefined
          ? CT.values[String(within)] : null;
        if (within !== null && within === D.close_own) { w.x = String(within); }
        else if (at >= 0 && closeShown() && closeGridAt(w.t, at)) { w.x = String(within); }
        else {
          missing.push(fill(words === null ? T.sync_off_grid : CT.unavailable,
                            {field: CT.field, value: words === null ? close : words}));
        }
      }
      // At another choice, what the bar would show at the run's own is
      // named, with the run's own choice, where the bar shows it
      if (closeAt(w.x) !== null) {
        var own = CT.values[String(D.close_own)];
        notWith = fill(CT.not_with, {own: own === undefined ? String(D.close_own) : own});
      }
    }
    // Rebalance with its minimum price movement and "Rebalance until" days,
    // each shown only on a page with its view; with Rebalance no both are
    // shut and keep their values. At another "Skip if closing within" choice
    // each one shown is named too (notWith), and kept on its shut select
    var rebalance = one('rebalance'), move = one('min_price_move');
    var until = one('rebalance_min_days_to_maturity');
    var moving = move !== null && move !== 'off', limited = until !== null && until !== '0';
    if (rebalance === 'off') {
      w.r = 'no';
    } else if (rebalance === 'on' && !D.grid_rebalance) {
      miss(T.sync_no_view, 'rebalance', T.sync_on);
      if (moving) { miss(T.sync_no_view, 'move', fill(T.sync_cents, {n: hundredths(move)})); }
      if (limited) { miss(T.sync_no_view, 'until', untilText(until)); }
    } else if (rebalance === 'on') {
      w.r = 'yes';
      if (notWith !== null) { miss(notWith, 'rebalance', T.sync_on); }
      if (!moving) { w.m = '0'; }
      else {
        var mi = D.grid_move ? placeOf(D.moves, queryNumber(move)) : -1;
        if (mi >= 0) {
          w.m = String(mi + 1);
          if (notWith !== null) {
            miss(notWith, 'move', fill(T.sync_cents, {n: hundredths(move)}));
          }
        } else {
          miss(D.grid_move ? T.sync_off_grid : T.sync_no_view, 'move',
               fill(T.sync_cents, {n: hundredths(move)}));
        }
      }
      if (!limited) { w.u = '0'; }
      else {
        var ui = D.grid_maturity ? placeOf(D.maturity, queryNumber(until)) : -1;
        if (ui >= 0) {
          w.u = String(ui + 1);
          if (notWith !== null) { miss(notWith, 'until', untilText(until)); }
        } else {
          miss(D.grid_maturity ? T.sync_off_grid : T.sync_no_view, 'until',
               untilText(until));
        }
      }
    }
    // Sell with its minimum of days, shown only on a page with the Sell view
    // and only with Rebalance no; with no sell level the days are shut. At
    // another "Skip if closing within" choice a level and a minimum of days
    // shown are named too (notWith), and kept on their shut selects
    var sell = one('sell_at'), days = one('sell_min_days');
    var dated = days !== null && days !== 'off';
    if (sell === 'off') {
      w.s = 'none';
    } else if (sell !== null) {
      var why = null;
      if (rebalanceOn(w.r)) { why = T.sync_not_with; }
      else if (!D.sell_blocks) { why = T.sync_no_view; }
      else {
        var li = placeOf(D.sell_levels, queryNumber(sell));
        if (li >= 0) { w.s = String(li); } else { why = T.sync_off_grid; }
      }
      if (why !== null || notWith !== null) {
        miss(why !== null ? why : notWith, 'sell', fill(T.sync_sell_value, {n: hundredths(sell)}));
      }
      if (why !== null && why !== T.sync_off_grid) {
        // Not shown at all (beside rebalancing, or on a page without the
        // Sell view): named with its minimum of days
        if (dated) { miss(why, 'days', days); }
      } else if (!dated) {
        // The minimum of days is shown, or named, beside a level off the
        // page's choices too (Sell then stays as it stands), so the minimum
        // a choice of another level tells, the Trading tab's, is the one on
        // the bar or in the note. No minimum of days is not among the
        // page's choices (it starts at 1)
        miss(T.sync_off_grid, 'days', T.sync_any);
      } else {
        var di = placeOf(D.sell_days, queryNumber(days));
        if (di >= 0) {
          w.d = String(di);
          if (notWith !== null) { miss(notWith, 'days', days); }
        } else {
          miss(T.sync_off_grid, 'days', days);
        }
      }
    }
    if (rebalanceOn(w.r)) { w.s = 'none'; }
    var ex = [], tags = [];
    (q.exclude_category || []).forEach(function(name) {
      var c = nameAt(D.categories.length, function(i) { return D.categories[i]; }, name);
      if (c < 0) { miss(T.sync_unlisted, 'category', name); }
      else if (ex.indexOf(c) < 0) { ex.push(c); }
    });
    (q.exclude_tag || []).forEach(function(name) {
      var t = nameAt(D.subcats.length, function(i) { return subName(i, true); }, name);
      if (t < 0) { miss(T.sync_unlisted, 'tag', name); }
      else if (tags.indexOf(t) < 0) { tags.push(t); }
    });
    w.ex = withTwins(ex, CAT_TWINS).sort(ascending);
    w.tags = withTwins(tags, TAG_TWINS).filter(function(t) {
      return w.ex.indexOf(D.subcats[t][0]) < 0;
    }).sort(ascending);
    return w;
  }
  // A bar state as one string, each choice read as it counts: a shut
  // minimum, days limit or minimum of days, and the choice of a view the
  // page lacks, count as nothing, and the ticks as what they exclude
  // (syncLists: a kept category with every tag ticked is that category), so
  // two states showing the same scenario read alike. The "Skip if closing
  // within" choice x counts as its place in D.close ('' for the run's own);
  // at another choice the Rebalance and Sell selects count as they read
  // although that scenario reads none of them, so a proposal that differs
  // only there is still set on them, for the run's own choice
  function stateKey(b, k, c, ex, tags, t, r, s, d, m, u, x) {
    var level = sellAt(s), lists = syncLists(ex, tags), xi = closeAt(x);
    return [b, k, c, lists.cats.join(','), lists.tags.join(','), lists.split ? 'split' : '',
            offAt(t) ? 'off' : 'on', rebalanceOn(r) ? 'yes' : 'no', moveAt(r, m),
            untilAt(r, u), level === null ? '' : level, level === null ? '' : d,
            xi === null ? '' : xi].join('|');
  }
  // The bar's selects and ticks as they stand: the scenario on screen, or
  // the one a proposal still loading will draw
  function barKey() {
    return stateKey(bandIndex(), kIndex(), capIndex(), excludedCats(), tagTicks(),
                    tierSel.value, rebalanceSel.value, sellSel.value, daysSel.value,
                    moveSel.value, untilSel.value, closeSel.value);
  }
  // Show the Trading tab's proposal on the bar: every setting the bar can
  // show is chosen, every category and tag it excludes ticked with its
  // letter-case twins, and that scenario drawn as a reader's choice would
  // be, but the Trading tab is told nothing back (choose with reader false).
  // The proposal becomes what the bar keeps for every setting the reader
  // has not picked since (TRADING, PICKED), and the red note names each
  // setting the bar cannot show (D.text.sync_not_here, wanted), or is
  // cleared; at a "Skip if closing within" choice other than the run's own
  // the Rebalance and Sell selects still take the proposal's values, shut.
  // Nothing more is done when the selects and ticks already name that
  // scenario (on screen, or a proposal's still loading). While a choice the
  // reader made is still loading (SETTLING), the proposal is only kept
  // (DEFERRED), and becomes what that choice keeps for the settings it did
  // not pick: once it settles it is shown (settled)
  function applyQuery(query) {
    var q = parseQuery(query);
    if (q === null) { return; }
    if (SETTLING) {
      DEFERRED = query;
      TRADING = q;
      return;
    }
    var w = wanted(q);
    TRADING = q;
    PICKED = {};
    PENDING = {};
    UNSHOWN = false;
    setText('flt-sync-note', proposalNote(w.missing));
    if (stateKey(w.b, w.k, w.c, w.ex, w.tags, w.t, w.r, w.s, w.d, w.m, w.u, w.x)
        === barKey()) {
      return;
    }
    bandSel.value = String(w.b);
    tierSel.value = w.t;
    relabelBands();
    markCloseOptions();
    kSel.value = String(w.k);
    capSel.value = String(w.c);
    closeSel.value = w.x;
    rebalanceSel.value = w.r;
    moveSel.value = w.m;
    untilSel.value = w.u;
    sellSel.value = w.s;
    daysSel.value = w.d;
    setTicks(w.ex, w.tags);
    refreshMenus();
    PICK = pickKey();
    refreshSell();
    choose(false);
  }
  // The Trading tab's proposal, from the dashboard's tab page: listened for
  // only on a page shown in its frame, taken only from that window at one of
  // its two addresses (the browser sets e.source and e.origin, so no other
  // page can claim them), only as {type: 'kalshi-apply', query: '<query>'},
  // only once the bar is ready, and not when its seq is below TOLD
  if (FRAMED && window.addEventListener) {
    window.addEventListener('message', function(e) {
      var m = e.data;
      if (!READY || !D || !D.sync || e.source !== window.parent
          || D.sync.dashboard_origins.indexOf(e.origin) < 0) { return; }
      if (!m || typeof m !== 'object' || m.type !== 'kalshi-apply'
          || typeof m.query !== 'string') { return; }
      // Sent before the bar's latest choice reached the tab page
      if (typeof m.seq === 'number' && m.seq < TOLD) { return; }
      applyQuery(m.query);
    });
  }
})();
</script>
"""


# ─── Main entry ──────────────────────────────────────────────────────────────

def generate_dashboard(
    trades: list[BacktestTrade],
    equity_df: pd.DataFrame,
    start_date: date,
    initial_balance: float,
    *,
    sweep: BacktestSweep | None = None,
    interval_discount: float | None = None,
    series_categories: dict[str, tuple[str, tuple[str, ...]]] | None = None,
    risk_free: RiskFreeRates | None = None,
    sell_workers: int = 1,
    balance_source: str | None = None,
    period_end: date | None = None,
) -> Path:
    """
    Assemble all nine dashboard sections into an HTML file, with a folder of chunk files beside it.

    Calls each _section_*() builder in order and streams the resulting HTML
    fragments into a full page with an embedded Plotly CDN script tag — plus
    the page-wide filter: the sticky bar under the header lines
    (_filter_bar_html, which the live dashboard's Trading tab follows, with
    the tab page's addresses and the source note of _sync_target, and the
    run's own "Skip if closing within" value as the sweep recorded it, which
    its select shows alone when the page shows no other choice), one
    packed chunk per distinct scenario trade list
    (tier-floors-off scenarios included, when the run carries that family),
    the first of them (the run's own scenario) written into the page after
    the sections and every other as a file in a new folder beside the page
    — parked on disk the moment the walk packs it (_ChunkParking, a private
    folder beside that one, so memory holds a placeholder rather than the
    chunk) and moved into the new folder by a rename as the page is
    written — the packed base block after the chunk
    (_ChunkVisitor, _filter_payload, _packed_json_script), and the script
    that swaps a selection in (_FILTER_JS), which loads a chosen scenario's
    file when it is first chosen. The filter's grid — every spread band x
    k x per-trade size cap the run offers (_grid_source) — is walked ONCE
    before anything is written (_build_filter_grid), because the header
    needs its result: a
    size-cap sweep's cells are simulated during that walk (the
    tier-floors-off size-cap sweep's, the Rebalance family's and the other
    "Skip if closing within" choices' too),
    a size-cap sweep the walk could
    not use is named on the run-settings line (_run_settings_html's
    cap_sweep_unused, and tier_off_cap_sweep_unused for the tier-floors-off
    one alone), _live_rule_html names the bar's own options, the interval-discount
    section's rows and curves at every k and cap of the primary band are
    collected for it and for the script (_KdVisitor, "kd"), and so are the
    scenario explorer's figures at every band x k x cap (_ExplorerVisitor,
    whose blocks the explorer section writes; built from the sweep's own
    eager points instead when that visitor fails or the walk cannot run —
    at the run's own cap, which a grey line in the section says when the run
    carried a size-cap sweep (_EXPLORER_OWN_CAP_HTML), and the bar's summary
    sentence when the bar offers more caps (_bar_reach) — and a notice in
    the section's place only if even that fails — the page is
    always written). When the sweep carries the Sell family and the walked
    grid fits it (_GridSource.sell), the Sell select is built after the walk
    (_build_sell_grid: every sell level and minimum of days of every cell
    the bar shows with Rebalance no, in up to
    sell_workers spawned worker processes, each new trade list written as a
    chunk file in the build's folder beside the page,
    DASHBOARD_FILES_DIRNAME / <build id> in the page's folder, and each
    band's chunk ids under each Tier floors setting as a packed block
    written after the page's own chunk); a failure costs the Sell select
    alone, and a folder no chunk was written to is deleted. The folder is
    made whenever the page has more than one chunk or a Sell view; when it
    cannot be made, one WARNING says so, every scenario chunk stays in the
    page (each parked one read back from its file) and the Sell select
    stays disabled — a fallback that needs the parking folder: when
    DASHBOARD_FILES_DIRNAME cannot take even that (a regular file, or a
    folder this user cannot write), the build stops instead (below). If the
    filter's data cannot be built, the page is written without the bar and its script,
    with a notice in the bar's place (and in the k-hat breakdown's, which
    reads the same base block, and in the interval-discount section, which
    then shows the run's own k and cap only) and a WARNING in the log. The
    performance section's two k-hat cards (_khat_kpis) are computed from the
    primary calibration itself, not from that data, so they render either
    way (with a sweep; without one there is no k-hat and no card) — then the file is
    written to PROJECT_ROOT as backtest_dashboard.html, REPLACING the
    previous run's page (one current dashboard, not a timestamped one per run).
    The page is streamed into a temporary file beside it, one piece at a
    time through one open handle — never joined into one string or encoded
    whole, since a size-cap grid's chunks can reach tens of MB — and then
    renamed over it (os.replace, atomic on one filesystem), so a browser or a
    second reader never sees a half-written page and a failed write leaves
    the previous dashboard intact. Two runs finishing together each write a
    complete page and the later rename wins. The rename and the deletion of
    every earlier build's folder of chunk files happen together under a lock
    (_publish_page), so the page in place always has its folder, and a build
    still writing its own is never touched; a page that fails to be written
    deletes its own new folder and leaves the previous page and folder. A
    chunk that cannot be parked stops the build the same way, raising the
    OSError that stopped it, before any new folder is made: a full disk, or
    a DASHBOARD_FILES_DIRNAME that cannot take the parking folder (a
    regular file, or a folder this user cannot write; the build then stops
    at its first chunk past the page's own rather than hold every chunk in
    memory for a page that holds them all). The parking folder is removed
    once the page's chunks are in place, before the page is published (and
    with it DASHBOARD_FILES_DIRNAME, when the build made that folder only
    for parking and nothing else is in it), and on every other way out, a
    Ctrl-C included; only an out-of-memory kill, a forced quit or a Ctrl-C
    that lands while the folder is being deleted leaves it (or what is left
    of it) to the next build, which deletes it once this process is gone. The
    page and its folder are kept, copied and moved together. Once the page
    is published, the names its filter bar's Exclude menus list are written
    beside it (_write_filter_names, config.BACKTEST_FILTER_NAMES_FILENAME),
    for the Trading tab's own menus; a page whose bar could not be built
    leaves no such file.

    The two sweep-related parameters are keyword-only with defaults, so a
    four-argument positional call works. Omit both and
    the interval-discount and scenario-explorer sections each show the same
    kind of short placeholder every other builder emits for empty input, and
    the header's run-settings, entry-checkpoint and fills lines read "not
    recorded" — with no coverage line and no strike-blind notice, since that path has
    no census to report.

    Args:
        trades (list[BacktestTrade]): Completed backtest trades from
            run_backtest() (or run_backtest_sweep()'s primary point). May be
            empty, in which case all charts show placeholder messages.
        equity_df (pd.DataFrame): Daily equity curve DataFrame with columns
            [date, portfolio_value, daily_return], produced by _build_equity_curve().
            Its dates are the page's axis: every other scenario's curve is
            cut to its last date.
        start_date (date): Backtest start date shown in the page title and header.
        initial_balance (float): Starting portfolio value in dollars, used for
            return calculations and benchmark normalization.
        sweep (BacktestSweep | None): The full sweep payload from
            backtester.run_backtest_sweep(), rendered by the
            interval-discount section and the scenario-explorer section (with
            its tier-floors-off block when it carries that family and the
            filter bar offers a tier-floors-off view to follow), and
            read by the page-wide filter and the k-hat breakdown (every
            band x k scenario and every band's calibration, and — when it
            carries one — the lazy size-cap sweep, whose cells the filter's
            walk simulates, and the tier-floors-off family, whose binding
            bands' cells the walk reads at the run's own cap — and, from its
            lazy tier-floors-off size-cap sweep (tier_off_cap_sweep), at
            every other cap — and the other "Skip if closing within" choices
            (close_sweep), whose cells the walk simulates at every cap the
            grid offers — via _grid_source).
            Passed whole rather than unpacked — it already carries the
            calibration, every swept point, the primary k, the band x k x
            population scenarios and the run's outcome-label census, and
            splitting it would create copies that could disagree. It also
            feeds the header's run-settings line (_run_settings_html), the
            live-rule line under it (_live_rule_html), the entry-checkpoint
            line (_entry_checkpoint_html) and the fills line (_fills_html:
            how many of its primary trades walked a modeled order book, from
            which depth snapshots) and the extra-data line under it
            (_extra_data_html: the scheduled close, the stale-quote check,
            the volume cap, the confirmed fee multipliers and the integrity
            checks). None
            (default) renders both sections' placeholders and the k-hat
            breakdown's "not recorded" notice — and therefore no coverage line
            either, which is honest: that path shows no k̂ card
            to caveat — and the run-settings line says "not recorded" rather
            than guessing.

            When its label_coverage is below
            config.BACKTEST_OUTCOME_LABEL_WARN_FRACTION, a one-line notice is
            also emitted under the Period line, because a strike-blind corpus
            changes which pairs exist and so taints all nine sections, not
            just the one that renders the census.

            Its corpus_provenance is rendered directly under the Period line
            on every run (_corpus_provenance_html): when the corpus was
            assembled — the Period runs to today, the corpus only to that
            moment — whether it came from an earlier run's cache, and the
            archive cutoff at assembly (information only). "not recorded"
            when the sweep carries none or there is no sweep.
        interval_discount (float | None): The interval discount `trades` were
            SIZED at, threaded into the Risk section's Kelly scatter and the
            filter's views of it. Separate from `sweep` because that scatter
            needs it even on a run that produced no sweep. None (default)
            means "no override": the sweep's primary k when a sweep is passed
            (the k its points were simulated at), else
            config.TIME_SERIES_INTERVAL_PROB_DISCOUNT. With a sweep, pass the
            sweep's primary k or nothing: the filter bar's k axis is the
            sweep's own (its primary entry sweep.primary.k), so an override
            that differs prices the scatter, the primary scenario's chunk and
            the k-hat line as rendered while the bar's summary names the
            sweep's k — unsupported, and logged as a WARNING.
        series_categories (dict | None): historical.load_series_categories'
            series ticker -> (category, tags) map, which the Returns
            Decomposition section and the page-wide filter bar file each
            trade under (its category and first tag). None (default) falls
            back to each trade's ticker-prefix category.
        risk_free (RiskFreeRates | None): treasury.load_risk_free_rates'
            bill yields, which every Sharpe and Sortino on the page subtracts
            — a strategy curve on its open capital (_rf_hurdle), the S&P 500
            row in full — and the header names (_risk_free_html). None
            (default) subtracts 0% and the header says none was supplied.
        sell_workers (int): The most worker processes the Sell select's
            simulations run in (_build_sell_grid), when the sweep carries the
            Sell family (BacktestSweep.sell_sweep); 1 (default) runs them in
            this process.
        balance_source (str | None): Where initial_balance came from, printed
            beside it in the header (_starting_balance_text): backtest.py
            passes the account's value when the run started, with its cash and
            open positions; its cash alone when Kalshi's positions value could
            not be read; or "set by --balance". None (default) shows the
            amount alone.
        period_end (date | None): The window's last day, for the Period line
            and the source note the bar proposes. backtest.py passes the UTC day
            its run finished the sweep on, which it also saves, so a page
            rebuilt from the saved sweep on a later day (--dashboard-only)
            still names the run's own last day. None (default) is today (UTC).

    Returns:
        Path: Absolute path to the HTML file written,
            PROJECT_ROOT / "backtest_dashboard.html".

    Raises:
        OSError: When the page, a chunk file or a parked chunk cannot be
            written, or the page cannot be published; and when the folder
            of chunk files beside the page (DASHBOARD_FILES_DIRNAME) cannot
            take the parking folder — it is a regular file, or this user
            cannot write it — at the first chunk past the page's own, with
            the parking folder's mkdir's own error (no page holding every
            chunk is written instead). The previous page and its folder stay
            in place, and nothing of this build is left.
    """
    out_path = PROJECT_ROOT / DASHBOARD_FILENAME
    # The window's last day for the Period line: the day handed in, else
    # today. UTC, like every other "today" the backtest reads (TS-13).
    today = datetime.now(UTC).date() if period_end is None else period_end

    # A label-less corpus taints EVERY section, not just the interval-discount
    # one: it changes which pairs were formed, so the trades, the returns and
    # the risk figures on this page all describe a different pair population
    # (DR-66b). The section carries the full caveat and the remedy; this is the
    # one-line pointer at the top so a reader who never scrolls that far still
    # knows. Read off the sweep this function already receives — no new
    # parameter — so the four-positional call renders exactly as before.
    header_note = ""
    # The carried verdict, the one every caveat on the page branches on
    tainted = _coverage_tainted(sweep)
    if tainted:
        header_note = (
            '<p style="color:#B71C1C; font-size:14px; font-weight:700;">'
            "Outcome-label coverage for this run is below the floor — the "
            "pairs behind every strategy-derived figure on this page were "
            "grouped strike-blind. See Interval Discount (k) Calibration below."
            "</p>"
        )

    # One k for the page as rendered: the discount these trades were sized at
    # — the override when one was passed, else the sweep's primary k (the k
    # its points were simulated at). The Risk section's Kelly scatter, the
    # primary scenario's chunk and the k-hat chart's line read this one value,
    # and so does the bar's summary, whose k axis names the sweep's primary k
    # — the same value whenever the override is the sweep's own k, which is
    # every production call (backtest.py passes result.primary.k). With
    # neither it is None: the scatter then prices at
    # config.TIME_SERIES_INTERVAL_PROB_DISCOUNT and the summary says "k not
    # recorded". The bar's k select then shows the run at other ks.
    k_used = (interval_discount if interval_discount is not None
              else (sweep.primary.k if sweep is not None else None))
    if sweep is not None and interval_discount is not None \
            and interval_discount != sweep.primary.k:
        # Unsupported: the bar's k axis is the sweep's (_grid_source), so the
        # page would name two ks — say so rather than let it pass silently
        logging.warning(
            "interval_discount %s differs from the sweep's primary k %s: the Risk "
            "section's Kelly scatter, the primary scenario's chunk and the k-hat "
            "chart's line as rendered are priced at %s, while the filter bar's k "
            "select and summary line name the sweep's ks", interval_discount,
            sweep.primary.k, interval_discount)

    # The performance section's k-hat cards as rendered: the primary band's
    # whole k-hat population against the k the bar shows for the primary
    # scenario — computed from the primary calibration itself, never from
    # the filter's data below, so the cards are there even when the bar
    # cannot be built. The filter script rewrites them for every other
    # selection from the k-hat breakdown's groups, whose "all" group for
    # this band is this same stat (_calibration_khat_stat), each carrying
    # its k-hat − k per k of the bar's axis. That axis names the sweep's
    # primary k (_grid_source), not k_used, so the card is priced at
    # sweep.primary.k: on an unsupported override (the WARNING above) the
    # card as rendered and the script's redraw of the same primary view — and
    # the interval-discount section's own k-hat − k card — then agree; they
    # are one and the same value on every production call, where the two ks
    # are equal. No sweep, no k-hat at all: no cards.
    khat_cards = khat_notes = None
    if sweep is not None:
        primary_calibration = _primary_calibration(sweep)
        stat = _calibration_khat_stat(primary_calibration)
        if stat is not None:
            # k-hat − k, and the forecast's Brier score and log loss, at the
            # primary k, over the same candidates
            _khat_with_deltas(stat, (sweep.primary.k,))
            _khat_with_scores(stat, _carried_observations(primary_calibration),
                              (sweep.primary.k,))
        khat_cards = _khat_kpis(stat, 0, tainted)
        # The grey line under "Empirical k̂": the same group's confidence
        # interval, which the script rewrites with the card
        khat_notes = {"khat": (_khat_ci_text(None) if stat is None else stat["ci"],
                               _KHAT_CI_TITLE)}

    # The page-wide filter: every spread band x k x size cap scenario's own
    # run, and within it every Kalshi category and category · tag, each view
    # computed here by the same helpers the sections below render with — one
    # walk over the grid (a size-cap sweep's cells are simulated as they are
    # read), keeping only packed chunks. It is an extra: a failure to build it
    # costs the bar and its script, never the page — every section below
    # renders from its own arguments.
    filter_data = filter_bar = base_block = None
    chunks: list = []
    # The Sell view's packed blocks (_SellGrid.blocks), written beside the
    # chunks; empty without the view
    sell_blocks: list = []
    walked: _GridSource | None = None
    # The interval-discount section's data at every k and cap the bar offers,
    # from the same walk (None: the section renders statically), and whether
    # it was lost to a failure of its own
    kd: dict | None = None
    kd_failed = False
    # The scenario explorer's data, from the same walk (its visitor rides it,
    # so a size-cap sweep's cells are simulated once for the whole page) —
    # or, when its visitor failed or the walk could not run, from the sweep's
    # own eager points at the run's own cap; explorer_failed when even that
    # failed (the section is then a notice, and the page is still written),
    # explorer_rebuilt when that rebuild is what the section shows.
    # Only a band sweep has scenarios to explore.
    explores = sweep is not None and bool(sweep.scenarios)
    explorer_data: _ExplorerData | None = None
    explorer_failed = explorer_rebuilt = False
    # The Sell select's data, built after the walk in its own folder of
    # chunk files beside the page (None: no chunk file, and no folder)
    sell_grid: _SellGrid | None = None
    build_folder: Path | None = None
    # How many of the chunks the page holds itself (the rest are files in
    # build_folder); set once the filter's data is built
    inline_chunks = 0
    # Where the walk parks every chunk past the page's own, on disk, until the
    # page is written (made at the first such chunk); removed on every way
    # out from here on
    parking = _ChunkParking(out_path)
    try:
        source = _grid_source(sweep, trades, equity_df, k_used)
        explorer_visitor = (_new_explorer_visitor(source, sweep, risk_free=risk_free)
                            if explores else None)
        # One walk over every scenario, packing each new trade list as a chunk
        # and parking it on disk at once
        source, chunker, kd_visitor = _build_filter_grid(
            source, trades, equity_df, k_used, start_date, initial_balance, series_categories,
            pooled_k=_pooled_k(sweep), explorer=explorer_visitor, risk_free=risk_free,
            parking=parking)
        walked = source
        if explores:
            explorer_data = None if explorer_visitor is None else explorer_visitor.payload()
            if explorer_data is None:
                # Its visitor failed (and said so): the sweep's own points
                explorer_data, explorer_failed = _explorer_fallback(sweep, risk_free=risk_free)
                explorer_rebuilt = not explorer_failed
        # A chunk that failed to build has already said so and dropped them all
        if not chunker.failed:
            pb, pk, pc = source.primary
            if chunker.grid[pb][pk][pc] is None:
                # Never expected: the primary scenario is the page's own run
                raise ValueError("the primary scenario has no trade list to show")
            if chunker.grid[pb][pk][pc] != 0:
                # The page holds only its first chunk, which must be its own run's
                raise ValueError("the primary scenario is not the page's first chunk")
            # Every run with a sweep has a primary band for the section to
            # follow — a hand-built one that records none has one "not
            # recorded" band, which is its primary (_unbanded_source). No
            # sweep, no section to follow: it shows its placeholder
            if sweep is not None:
                kd = kd_visitor.payload()
                kd_failed = kd is None
            # The summary's closing sentence claims the explorer follows the
            # bar only when the page carries its grid (and so its script), and
            # follows its size cap only when the explorer's cap axis is the
            # bar's — an explorer rebuilt from the eager points has the run's
            # own cap alone, while the bar may offer every cap
            explorer_grid = explorer_data is not None and explorer_data.checks
            # The folder of chunk files beside the page: every chunk but the
            # first, and the Sell select's. Made now, since the base block
            # names it; without it every chunk stays in the page
            if len(chunker.chunks) > _PAGE_CHUNKS or source.sell is not None:
                try:
                    build_folder = _new_build_folder(out_path)
                except OSError:
                    logging.warning("Could not make the dashboard's folder of chunk files: "
                                    "every scenario stays in the page and the Sell select "
                                    "stays disabled", exc_info=True)
            if source.sell is not None and build_folder is not None:
                # Every sell level and minimum of days of every scenario the
                # bar shows with Rebalance no, in worker processes;
                # a failure costs the Sell select alone
                try:
                    sell_grid = _build_sell_grid(
                        source, chunker, start_date=start_date,
                        initial_balance=initial_balance, series_categories=series_categories,
                        risk_free=risk_free, folder=build_folder, workers=sell_workers)
                except Exception:
                    logging.warning("The Sell select could not be built; it stays disabled",
                                    exc_info=True)
                    sell_grid = None
                if sell_grid is None:
                    # Whatever a failed build left there, no page will load
                    _clear_build_folder(build_folder)
            if build_folder is not None and len(chunker.chunks) <= _PAGE_CHUNKS and (
                    sell_grid is None or not sell_grid.sidecars):
                # Nothing for the page to load from it
                shutil.rmtree(build_folder, ignore_errors=True)
                build_folder = None
            # How many chunks the page itself holds: its own run's alone when
            # the others are files
            inline_chunks = _PAGE_CHUNKS if build_folder is not None else len(chunker.chunks)
            # Said once for the whole page, never once per trade list
            unmixable = len(chunker.mix_gaps) + (0 if sell_grid is None else sell_grid.mix_gaps)
            if unmixable:
                logging.warning(
                    "The page cannot combine categories and tags for %d of its trade "
                    "list(s): a tag's curve there does not cover the page's dates day for "
                    "day, or could not be rebuilt exactly from its trades. At such a "
                    "scenario the page can show only the whole run, one category kept "
                    "alone (every other category excluded) or one tag alone (every other "
                    "tag of its category ticked as well); any other choice, such as "
                    "excluding just one category of three or more, or ticking a single "
                    "tag while several categories are kept, shows a 'not available' "
                    "line.", unmixable)
            filter_data = _filter_payload(
                source, chunker, start_date, initial_balance, series_categories, kd=kd,
                tainted=tainted, explorer=explorer_grid,
                explorer_caps=explorer_grid and explorer_data.base["cap_labels"]
                == [_cap_option(cap) for cap in source.caps],
                # Exactly whether the explorer renders a Tier floors select
                # (it has a tier-floors-off view): only then does the line
                # say its selects follow the bar's Tier floors choice
                explorer_tiers=explorer_grid and explorer_data.tier_select,
                # Where the bar talks to the Trading tab, the source note and
                # the defaults server's limits, and what the saved live
                # defaults do, for the notes beside the menus
                sync=_sync_target(sweep, start_date, today),
                # Why the Rebalance select stays shut, should it: a run that
                # carried the family but shows no view of it could not use or
                # build it (the log says why); one that carried none has
                # nothing to show
                rebalance_state=("unavailable"
                                 if getattr(sweep, "rebalance_sweep", None) is not None
                                 else "not simulated"),
                # The same for the Sell select, whose chunks past the page's
                # own are files in this build's folder beside the page
                sell=sell_grid,
                sell_state=("unavailable" if getattr(sweep, "sell_sweep", None) is not None
                            else "not simulated"),
                sidecar_dir=(None if build_folder is None
                             else f"{DASHBOARD_FILES_DIRNAME}/{build_folder.name}"),
                inline_chunks=inline_chunks,
                # ... and for that family's minimum price movements: a run
                # whose family carried some but whose page shows none could
                # not read them (the log says why)
                move_state=("unavailable" if getattr(
                    getattr(sweep, "rebalance_sweep", None), "min_moves", ())
                    else "not simulated"),
                # ... and for its "Rebalance until" choices, the same way
                maturity_state=("unavailable" if getattr(
                    getattr(sweep, "rebalance_sweep", None), "maturity_days", ())
                    else "not simulated"),
                # ... and whether the run carried other "Skip if closing
                # within" choices: None ships no key for them at all
                close_state=("unavailable" if getattr(sweep, "close_sweep", None) is not None
                             else None))
            # The run's own "Skip if closing within" choice as it recorded it,
            # for a bar that shows no other choice (no family, or none read)
            filter_bar = _filter_bar_html(
                filter_data, chunker.primary_views or {},
                own_close=getattr(sweep, "buy_min_days_to_close", None))
            base_block = _packed_json_script("dash-data", filter_data)
            chunks = chunker.chunks
            sell_blocks = list(sell_grid.blocks) if sell_grid is not None else []
    except _ChunkParkError as parked:
        # A chunk could not be parked (a full disk, or a files folder that
        # cannot take the parking folder): the build stops as it does when a
        # chunk file cannot be written, the page in place and its folder
        # stay, and the caller sees the write's (or the mkdir's) own error
        parking.remove()
        raise parked.error from None
    except Exception:
        # First, so a Ctrl-C during the WARNING leaves nothing parked: the page
        # holds no chunk now
        parking.remove()
        logging.warning("The page-wide filter could not be built; the dashboard is "
                        "written without it", exc_info=True)
        filter_data = filter_bar = base_block = None
        chunks = []
        sell_blocks = []
    except BaseException:
        # Interrupted (Ctrl-C): nothing of the parked chunks is left
        parking.remove()
        raise
    if filter_bar is None:
        # The page holds no chunk, so no parked one is read
        parking.remove()
        # The notice in the bar's place
        filter_data, chunks, sell_blocks = None, [], []
        if build_folder is not None:
            # No script will load the Sell select's files
            shutil.rmtree(build_folder, ignore_errors=True)
            build_folder = None
        filter_bar = _FILTER_UNAVAILABLE_HTML
        # Without the bar the section cannot follow it, whatever was built
        kd, kd_failed = None, False
    if explores and explorer_data is None and not explorer_failed:
        # The walk never got as far as the explorer: its own eager points
        # (only when the bar was lost, so nothing is parked any more)
        explorer_data, explorer_failed = _explorer_fallback(sweep, risk_free=risk_free)
        explorer_rebuilt = not explorer_failed

    # The ladder setting decides which pairs exist, the primary spread band
    # which of them are ever entered and the per-trade cap how big each is,
    # so all three are named in the header above every section, not only
    # inside the scenario explorer; "not recorded" when there is no sweep.
    # Rendered after the walk, because a size-cap sweep the walk could not use
    # (the grid it walked has no cap sweep) leaves the bar's Size cap select a
    # single option, whose reason must be on the page, not only in the log
    # (DR-66). Only when the bar exists: without it the notice in its place
    # says what was lost.
    # Likewise the tier-floors-off size-cap sweep: a grid that carries the off
    # view on the size-cap axis but reads its off cells without it (it could
    # not be read, or an off cell could not be simulated — _walk_once's
    # off_fallback) leaves the off view at the run's own cap only
    try:
        run_settings = _run_settings_html(
            sweep, cap_sweep_unused=(filter_data is not None and walked is not None
                                     and walked.cap_sweep is None),
            tier_off_cap_sweep_unused=(filter_data is not None and walked is not None
                                       and walked.cap_sweep is not None
                                       and walked.tier_binds is not None
                                       and walked.off_cap_sweep is None))
        # Built after the bar, whose option texts it names (filter_data None: no bar)
        live_rule = _live_rule_html(sweep, bar=filter_data)

        # Directly under the Period line, which it qualifies: the corpus holds
        # nothing settled after its assembly even though the period runs to today.
        # Rendered on every run, healthy or not (DR-13; DR-66's rule).
        corpus_note = _corpus_provenance_html(sweep)
        # The rate every ratio below subtracts, or its absence (DR-66)
        rf_note = _risk_free_html(risk_free, equity_df)

        # The weekly moment every entry was priced at, under the run-settings line
        entry_checkpoint = _entry_checkpoint_html(sweep)
        # How the trades filled: over a modeled order book, or at the top of the book
        fills_note = _fills_html(sweep)
        # The extra data the run read (scheduled close, stale quotes, volume cap,
        # fees by series) and what the integrity checks found
        extra_data_note = _extra_data_html(sweep)

        # Named head (not `html`) so it can't shadow the `html` module used by
        # the _section_* helpers above (html.escape()).
        head = f"""<!DOCTYPE html>
<html>
<head>
  <meta charset="utf-8">
  <title>Kalshi Arbitrage Backtest — {start_date} to today</title>
  <script src="{LIVE_DASHBOARD_PLOTLY_URL}" integrity="{LIVE_DASHBOARD_PLOTLY_SRI}" crossorigin="anonymous"></script>
  <style>
    body {{ font-family: sans-serif; max-width: 1200px; margin: 0 auto; padding: 24px; }}
    h1 {{ color: #1A237E; }}
  </style>
</head>
<body>
<h1>Kalshi Arbitrage Backtest</h1>
<p style="margin:0 0 8px 0;">{terms_link_html(PAGE_BACKTEST)}</p>
<p style="color:#616161; font-size:14px;">
  Period: {start_date} → {today} &nbsp;|&nbsp;
  Starting balance: {_starting_balance_text(initial_balance, balance_source)} &nbsp;|&nbsp;
  Trades found: <span id="hdr-trades">{len(trades)}</span>
</p>
{corpus_note}
{run_settings}
{live_rule}
{entry_checkpoint}
{fills_note}
{extra_data_note}
{rf_note}
{header_note}
{filter_bar}
"""
        # Where the page is streamed before it is renamed over the target
        # (below); the pid in its name keeps two concurrent runs apart. Named
        # inside this block, whose handler removes the parking folder, so that
        # nothing from here to the write's own handler can be stopped with
        # chunks still parked: the tuple of sections between the two makes no
        # call, and Python acts on a Ctrl-C only at a call or a loop's turn
        tmp_path = out_path.with_name(f".{out_path.name}.{os.getpid()}.tmp")
        published = False
    except BaseException:
        # No page will name the folder made for this build, nor read a parked chunk
        parking.remove()
        if build_folder is not None:
            shutil.rmtree(build_folder, ignore_errors=True)
        raise

    # Each section is built as it is written, so only one is alive at a time
    sections = (
        # The two k-hat cards ride along (None without a sweep: no cards)
        lambda: _section_performance(equity_df, trades, start_date, initial_balance,
                                     extra_kpis=khat_cards, kpi_notes=khat_notes,
                                     risk_free=risk_free),
        lambda: _section_decomposition(trades, series_categories),
        lambda: _section_calibration(trades),
        # Takes the sweep whole (calibration + every point + the primary k),
        # and the walk's data for the bar's k and size cap: static — with a
        # notice — when the bar could not be built or that data could not be
        lambda: _section_interval_discount(sweep, kd, bar=filter_data is not None,
                                           kd_failed=kd_failed, risk_free=risk_free),
        # The same k-hat, broken down by category, tag and spread band — read
        # off the filter's base block, so it follows the filter bar like the
        # trade sections do (None when the filter could not be built)
        lambda: _section_khat(filter_data, k_used),
        # Also takes the sweep whole — it reads .scenarios and
        # .calibrations_by_band, neither of which _section_interval_discount
        # renders, and passing pieces could let the two sections (and the
        # header's run-settings line) drift onto different bands or settings —
        # and the walk's data for every band x k x size cap (or a notice when
        # neither the walk nor the sweep's own points could build it, and a
        # grey line when the sweep's own points stand in for a size-cap sweep)
        lambda: _section_scenario_explorer(
            sweep, explorer_data, unavailable=explorer_failed,
            own_cap_only=explorer_rebuilt and sweep.cap_sweep is not None,
            risk_free=risk_free),
        lambda: _section_diagnostics(trades),
        # k must be the discount these trades were sized at, or the Kelly
        # scatter plots the config model against override-sized trades
        lambda: _section_risk(trades, equity_df, initial_balance, k=k_used),
        # The run's trades, on whose open capital the strategy row is charged
        lambda: _section_benchmark(equity_df, start_date, initial_balance,
                                   risk_free=risk_free, trades=trades),
        # Last, so the header's Terms link jumps to the bottom of the page
        lambda: terms_section_html(PAGE_BACKTEST),
    )

    # Streamed beside the target (tmp_path, named above), then renamed over
    # it: the rename is atomic, so the previous dashboard is replaced only by
    # a complete page. The page's own chunk (the others go into the build's
    # folder as files as they come up: a parked chunk's file renamed there, a
    # chunk held in memory written there), then the Sell view's blocks,
    # precede the base block, and all of them precede the script that reads
    # them. newline="" writes every "\n" as-is on any platform.
    try:
        with tmp_path.open("w", encoding="utf-8", newline="") as page:
            page.write(head)
            for build in sections:
                page.write(build())
            page.write("\n")
            if base_block is not None:
                started, files, written = time.monotonic(), 0, 0
                for i, chunk in enumerate(chunks):
                    if i < inline_chunks:
                        # A parked chunk is read back only when the build's
                        # folder could not be made, so every chunk is in the page
                        page.write(parking.element(i, chunk)
                                   if isinstance(chunk, _ParkedChunk) else chunk)
                    elif isinstance(chunk, _ParkedChunk):
                        # Its file is already the chunk file: moved, not copied
                        parking.move(i, build_folder)
                        written += chunk.size
                        files += 1
                    else:
                        written += _write_chunk_file(build_folder, i, chunk)
                        files += 1
                    chunks[i] = None      # written: nothing keeps it alive
                if files:
                    logging.info("Dashboard: %d scenario chunk file(s) (%.1f MB) written beside "
                                 "the page in %.0f s", files, written / 1e6,
                                 time.monotonic() - started)
                for i, block in enumerate(sell_blocks):
                    page.write(block)
                    sell_blocks[i] = None  # written: nothing keeps it alive
                page.write(base_block)
                page.write(_FILTER_JS)
            page.write("\n</body>\n</html>")
        # Every chunk the page names is in place: what is left parked (chunks
        # the walk dropped) goes before the page is published, and with it a
        # files folder made only for parking, as if never made
        parking.remove()
        # The page replaced, then the folders no page reads any more deleted
        _publish_page(tmp_path, out_path, build_folder)
        published = True
    finally:
        # First, as in every handler above: nothing parked outlives the build
        parking.remove()
        tmp_path.unlink(missing_ok=True)
        if not published and build_folder is not None:
            # The previous page stays, and reads its own folder
            shutil.rmtree(build_folder, ignore_errors=True)
    # The names the page's Exclude menus list, for the Trading tab's own menus
    # (a page whose bar could not be built lists none, and leaves no file)
    _write_filter_names(out_path, filter_data)
    logging.info("Dashboard written: %s", out_path)
    return out_path
