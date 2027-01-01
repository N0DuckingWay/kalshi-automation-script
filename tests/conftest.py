"""
File: conftest.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Suite-wide pytest fixtures and six helpers. Twenty-five autouse guards
    (_offline_event_reads_for_the_session,
    _isolate_event_title_accumulator, _isolate_treasury_rates,
    _fresh_order_write_pacer, _fresh_v2_mapping_disproof_state,
    _isolate_live_defaults_for_the_session, _isolate_live_defaults,
    _isolate_k_table_file, _isolate_k_by_days_file, _isolate_live_runs,
    _isolate_data_pull, _isolate_live_dashboard,
    _offline_market_details_for_the_session, _isolate_market_details,
    _stale_quote_check_off_for_the_session,
    _volume_cap_off_for_the_session,
    _skip_closing_off_for_the_session,
    _peak_memory_warning_off_for_the_session, _no_keep_awake_process,
    _isolate_pair_data_for_the_session, _isolate_pair_data,
    _isolate_cache_folders_for_the_session, _isolate_cache_folders,
    _isolate_models_dir_for_the_session and _isolate_models_dir, in the
    order described here): one answers every per-event read the backtest
    makes (each pair market's event fee override as none, its facts as no
    settlement source and no mutually_exclusive flag) and points those reads'
    caches and Kalshi's cached /series listing at an empty session directory,
    in force during class setup too, so no test reaches Kalshi for an event's
    fee override or facts and no class-scoped backtest reads the operator's
    listing; one points
    the event-title accumulator, Kalshi's cached /series listing and the
    per-event caches at a
    per-test tmp_path, so no test can touch the operator's real event-title
    accumulators, series_categories.json, event_fee_overrides.json or
    event_facts.json; one keeps every test off the
    Treasury API and the real rates cache; one gives every test a full,
    fresh order-write pacer, so no test waits on writes an earlier test made;
    one clears trader's disproven-mapping latch and its record of unchecked
    NO legs, so a test that disproves the V2 NO-leg mapping cannot stop every
    later test's trades; two point the saved live defaults file
    (config.LIVE_DEFAULTS_FILE) away from the repo's live_defaults.json — at
    an empty session directory for the whole run, so class-scoped fixtures
    never see the real file, and at each test's own tmp_path, so a test that
    saves defaults never leaks them into the next; one points the backtest's
    per-category k table file the defaults server reads
    (config.K_TABLE_FILE, k_table.json) at each test's own tmp_path, so no
    test reads the table a real backtest wrote into the checkout, or leaves
    one for the next test; one does the same for its K by days values
    (config.K_BY_DAYS_FILE, k_by_days.json); and one points the
    live-run lock (config.LIVE_RUN_LOCK_FILE) at each test's own tmp_path and
    shortens its waits, so no test takes or waits on the machine's real lock
    in the home folder, and points the defaults server's run folders
    (config.LIVE_RUNS_DIR) and the backtest commands' lock
    (config.BACKTEST_LOCK_FILE) there too, so no test writes a run folder into
    the checkout, or stops a backtest running in it; one keeps the hourly data pull off and points its lock, log and
    error file at each test's own tmp_path; and one points the live
    dashboard's files (its JSON log of
    reads, its kept daily prices and its server log) and the trade log it
    reads (reporter.PROD_LOG_PATH, with its lock) at each test's own
    tmp_path, so no test writes them into the checkout or reads the
    operator's trade log; and two keep market_details offline: the session one
    replaces its request function with a stub (no markets and no trades
    listed, a plain RuntimeError for anything else), points its three cache locations at an
    empty session directory and removes the pause after each request, and the
    per-test one points the same three locations at each test's tmp_path;
    and one turns the backtest's stale-quote check off (backtester's binding
    of config.BACKTEST_STALE_QUOTE_MAX_AGE_SECONDS set to None) for the
    whole session, class setup included, since the suite's candle fixtures
    hold one candle a week and were written before the check existed; a test
    of the check turns it on itself (its monkeypatch, or the run's
    stale_quote_max_age argument); and one turns the backtest's volume cap
    off the same way (backtester's binding of config.BACKTEST_MAX_VOLUME_SHARE
    set to None), for the same reason: the suite's figures were pinned before
    it existed, and a test of the cap turns it on itself; and one turns the
    backtest's "Skip if closing within" off the same way (backtester's
    binding of config.BUY_MIN_DAYS_TO_CLOSE_DEFAULT set to None), since the
    suite's figures were pinned before the backtest applied it and many
    fixtures enter a pair days before its earlier market closes; a test of
    the rule turns it on itself (its monkeypatch, or the run's
    buy_min_days_to_close argument); and one turns off the live run's
    peak-memory WARNING (main's binding of config.LIVE_PEAK_RSS_WARN_MIB set
    to None) for the whole session, since the test process's own memory, a
    high-water mark that grows as the suite runs, would otherwise turn a live
    run's last memory line into a WARNING partway through the suite; a test
    of the warning turns it on itself; and one replaces main's Popen with a
    stand-in that starts nothing, so no test that runs a real-money
    production run through main.main() starts macOS's caffeinate; and two
    point the pair database file (config.PAIR_DATA_FILE, pair_data.sqlite)
    away from the checkout's — at an empty session directory for the whole
    run, so class-scoped fixtures never see the real file, and at each
    test's own tmp_path, so no test reads the real database or leaves one
    for the next; and two point the backtest's cache folder
    (historical.CACHE_DIR, backtest_cache/) and its two candle cache folders
    (historical._CANDLES_DIR, candlesticks_v3/ inside it, and
    historical._MINUTE_CANDLES_DIR, candlesticks_1m_v1/) away from the
    checkout's the same two ways, so no test reads the candles or settled
    markets a real backtest cached, or writes into them; a test that points
    either folder somewhere itself still wins; and two point the models
    folder (config.MODELS_DIR, models/: the model files, the manifest and
    the kept forecasts model_lab writes, which config.read_model_manifest
    and config.check_model_pin read) and model_lab's log file
    (config.MODEL_LAB_LOG_FILE, kalshi_model_lab.log) away from the
    checkout's the same two ways, so no test reads the checkout's trained
    models or writes there, or adds to its training log.
    SHIPPED_CACHE_DIR, SHIPPED_CANDLES_DIR and SHIPPED_MINUTE_CANDLES_DIR
    keep the three folders as the package ships them, for a
    test of those paths. pair_data_db writes the test pair database
    (tests/pair_data_fixture.py: four pairs, one for each way a pair can
    settle) at that per-test path, for a test that reads one.
    pre_toggle_defaults pins
    the live toggles for a test whose figures assume fixed values (they pin
    arithmetic, not config.py's policy); its helper, apply_pre_toggle_defaults,
    also serves class-scoped fixtures. save_config_live_defaults (and the
    saved_live_defaults fixture that calls it) saves config.py's toggles as
    the live defaults, for a test that needs a saved file. make_k_table
    builds a valid per-category k table (config.KTable) with one k in every
    cell, for a test that turns per-category k on, and make_model_pin a
    valid model pin (config.ModelPin), for a test that turns model mode on.
    label_coverage_of counts a list of markets' outcome labels as a backtest
    counts its corpus's, for a test of those counts or of their page text.

Dependencies:
    Imports kalshi_betting.historical (its cache paths, CACHE_DIR and
    _CANDLES_DIR among them, and _fetch_event_fee_override and
    _fetch_event_facts, which the session guard replaces),
    kalshi_betting.treasury (its _RATES_CACHE path, its CACHE_DIR binding
    and _get_json),
    kalshi_betting.market_details (its request function and three cache
    locations), kalshi_betting.trader (its _WritePacer, _ORDER_WRITE_PACER,
    _V2_NO_MAPPING_DISPROVEN, _V2_UNCHECKED_NO_LEGS and
    _V2_UNCHECKED_BASELINES), config (the toggle
    constants, the order-write rate and burst, LIVE_DEFAULTS_FILE,
    K_TABLE_FILE and K_TABLE_FILENAME (the backtest's table file),
    K_BY_DAYS_FILE and K_BY_DAYS_FILENAME (its K by days values), KByDays,
    KDaysGroup and KDaysRules (the values make_k_by_days builds),
    live_settings and save_live_defaults, KCell and KTable (the per-category
    k table make_k_table builds), ModelPin (the pin make_model_pin builds),
    the live-run lock's
    LIVE_RUN_LOCK_FILE, LIVE_RUN_LOCK_WAIT_SECONDS and
    LIVE_RUN_LOCK_POLL_SECONDS, the defaults server's LIVE_RUNS_DIR, the
    backtest commands' BACKTEST_LOCK_FILE, the
    live dashboard's LIVE_PORTFOLIO_LOG_FILE, LIVE_MARKS_CACHE_DIR and
    LIVE_DASHBOARD_LOG_FILE, the pair database's PAIR_DATA_FILE and
    PAIR_DATA_FILENAME, the models folder's MODELS_DIR and MODELS_DIRNAME,
    and model training's MODEL_LAB_LOG_FILE and MODEL_LAB_LOG_FILENAME),
    kalshi_betting.reporter (PROD_LOG_PATH and
    _LOCK_PATH, the trade log the live dashboard reads),
    backtester, backtest and main (the by-value copies they bind, and
    main's Popen), and tests/pair_data_fixture.py (write_pair_data_fixture,
    which pair_data_db calls). Imported by pytest, and by test modules for
    apply_pre_toggle_defaults, save_config_live_defaults, make_k_table,
    label_coverage_of and SHIPPED_CACHE_DIR / SHIPPED_CANDLES_DIR.

Notes:
    A test that runs historical.fetch_all_settled_markets reaches the real
    historical._load_or_build_event_titles, and a checkout's real accumulator
    can be large (374 MB on 2026-09-24). DR-51's empty-request early return
    stops the read for a request with no ticker; _isolate_event_title_accumulator
    makes it impossible for any test, because that function also rewrites the
    file, which a test must never do to real data. Tests that seed the
    accumulator use test_historical.py's isolated_cache fixture, which patches
    the same name to the same tmp_path and returns the file's path.

    A test that needs a /series listing seeds historical._SERIES_CATEGORIES_CACHE
    (its tmp_path) itself, or hands the listing in. A test of a per-event
    read replaces its reader (historical._fetch_event_fee_override or
    _fetch_event_facts) with its own monkeypatch, or puts back the real
    reader (taken at import, as test_historical.py's _REAL_FETCH_EVENT_FACTS)
    and patches historical._historical_get beneath it; patching
    _historical_get alone changes nothing, since the session stub never calls
    it. The session stub returns once the test's monkeypatch is undone.
"""
from pathlib import Path
from typing import Any

import pytest

from kalshi_betting import (
    backtest,
    backtester,
    config,
    historical,
    keep_awake,
    main,
    market_details,
    reporter,
    trader,
    treasury,
)

from . import pair_data_fixture


@pytest.fixture(scope="session", autouse=True)
def _offline_event_reads_for_the_session(tmp_path_factory):
    """
    Answer every per-event read the backtest makes and keep its caches off the checkout.

    The backtest reads each pair market's event from Kalshi twice: its fee
    multiplier override (historical.load_event_fee_overrides, through
    _fetch_event_fee_override), answered here as none, so every market keeps
    its series' multiplier, and its report-only facts
    (historical.load_event_facts, through _fetch_event_facts), answered as no
    settlement source and no mutually_exclusive flag. Session-scoped, like
    the saved live defaults' redirect below, because the backtester's
    class-scoped sweep fixtures run whole backtests before any
    function-scoped fixture is active; a test of a read itself replaces its
    stub. Those reads' caches and Kalshi's cached /series listing point at
    an empty session directory, so class setup never reads the operator's
    series_categories.json or writes an event cache into the checkout; each
    test body sees its own tmp_path (the redirect below).

    Args:
        tmp_path_factory (pytest.TempPathFactory): pytest's session-wide
            temporary-directory maker.

    Yields:
        None: The stub and the redirect hold until the session ends.
    """
    mp = pytest.MonkeyPatch()
    folder = tmp_path_factory.mktemp("event-caches")
    mp.setattr(historical, "_SERIES_CATEGORIES_CACHE", folder / "series_categories.json")
    # The pair markets' events' fee overrides: answered as an event that sets
    # none (None), with their cache off the checkout too
    mp.setattr(historical, "_EVENT_FEE_OVERRIDES_CACHE", folder / "event_fee_overrides.json")
    mp.setattr(historical, "_fetch_event_fee_override", lambda client, event_ticker: None)
    # The pair markets' events' report-only facts (load_event_facts): answered
    # as an event that lists no settlement source and no mutually_exclusive flag
    mp.setattr(historical, "_EVENT_FACTS_CACHE", folder / "event_facts.json")
    mp.setattr(historical, "_fetch_event_facts",
               lambda client, event_ticker: {"settlement_sources": (),
                                             "mutually_exclusive": None})

    # Nothing is saved into the session directory. A class-scoped fixture that
    # runs a backtest twice would otherwise see its second run read what its
    # first run wrote (an "Event fee overrides: N events, C from the cache" line
    # that differs between the two runs, and that depends on which tests ran
    # first). A test body saves into its own tmp_path, which this does not touch.
    real_save = historical._save_json_cache

    def save_unless_session_dir(path, data, *args, **kwargs):
        if Path(path).parent == folder:
            return None
        return real_save(path, data, *args, **kwargs)

    mp.setattr(historical, "_save_json_cache", save_unless_session_dir)
    yield
    mp.undo()


def _offline_market_details_get(client, path, **params):
    """
    Stand in for market_details._get: no test reaches Kalshi for market details or trades.

    The market listings and the two trades endpoints answer with nothing (no
    markets, no trades), so the backtest's side data comes back empty and quiet
    (a raised error there would be a WARNING in every test that prepares
    candidates). Every other path (the cutoff, a capture) raises a plain
    RuntimeError, which the callers treat as a failed request.

    Args:
        client: Ignored.
        path (str): The API path asked for.
        **params: Ignored.

    Returns:
        dict: {"markets": []} for a market listing, {"trades": []} for a
            trades listing.

    Raises:
        RuntimeError: For any other path.
    """
    if path.endswith("/markets") or path.endswith("/historical/markets"):
        return {"markets": [], "cursor": ""}
    if path.endswith("/trades"):
        return {"trades": [], "cursor": ""}
    raise RuntimeError("offline: the test suite makes no request to Kalshi")


@pytest.fixture(scope="session", autouse=True)
def _offline_market_details_for_the_session(tmp_path_factory):
    """
    Keep market_details off the network and off the checkout, for the whole session.

    Session-scoped, like the per-event read stubs above, because the
    backtester's class-scoped sweep fixtures run whole backtests (and so the
    side-data loaders) before any function-scoped fixture is active. Replaces
    market_details._get with _offline_market_details_get, points the three
    cache locations at an empty session directory and removes the pause after
    each request. The module's own tests put their fake exchange where the
    stub is.

    Args:
        tmp_path_factory (pytest.TempPathFactory): pytest's session-wide
            temporary-directory maker.

    Yields:
        None: The stub and the redirect hold until the session ends.
    """
    mp = pytest.MonkeyPatch()
    folder = tmp_path_factory.mktemp("market-details")
    mp.setattr(market_details, "_get", _offline_market_details_get)
    mp.setattr(market_details, "_DETAILS_CACHE", folder / "market_details.json.gz")
    mp.setattr(market_details, "_TRADES_DIR", folder / "trades")
    mp.setattr(market_details, "_CLOSES_DIR", folder / "scheduled_closes")
    mp.setattr(config, "MARKET_DETAILS_REQUEST_PAUSE_SECONDS", 0.0)
    yield
    mp.undo()


@pytest.fixture(scope="session", autouse=True)
def _stale_quote_check_off_for_the_session():
    """
    Turn the backtest's stale-quote check off for the whole session.

    The suite's candle fixtures mostly hold one candle a week with nothing
    traded, so under the shipped 24-hour limit every later Monday's quote reads
    as stale and their pinned trades would vanish. Session-scoped, because the
    backtester's class-scoped sweep fixtures run whole backtests before any
    function-scoped fixture is active. A test of the check turns it on with its
    own monkeypatch of backtester.BACKTEST_STALE_QUOTE_MAX_AGE_SECONDS (undone
    back to None), or hands a run its stale_quote_max_age; a hand-built
    LegQuotes carries no limit either way.

    Yields:
        None: The setting holds until the session ends.
    """
    mp = pytest.MonkeyPatch()
    mp.setattr(backtester, "BACKTEST_STALE_QUOTE_MAX_AGE_SECONDS", None)
    yield
    mp.undo()


@pytest.fixture(scope="session", autouse=True)
def _volume_cap_off_for_the_session():
    """
    Turn the backtest's volume cap off for the whole session.

    The suite's figures were pinned before the cap existed, and many of its
    candles trade nothing, which the cap would read as no volume ahead (no
    trade). Session-scoped, like the stale-quote one above, because class
    setup runs whole backtests before any function-scoped fixture. A test of
    the cap turns it on with its own monkeypatch of
    backtester.BACKTEST_MAX_VOLUME_SHARE (undone back to None), or hands a
    run its max_volume_share; a hand-built LegQuotes carries no cap either way.

    Yields:
        None: The setting holds until the session ends.
    """
    mp = pytest.MonkeyPatch()
    mp.setattr(backtester, "BACKTEST_MAX_VOLUME_SHARE", None)
    yield
    mp.undo()


@pytest.fixture(scope="session", autouse=True)
def _skip_closing_off_for_the_session():
    """
    Turn the backtest's "Skip if closing within" off for the whole session.

    The suite's figures were pinned before the backtest applied the rule, and
    many of its fixtures enter a pair on a Monday a few days before its
    earlier market closes, which the shipped 7 days would skip.
    Session-scoped, like the volume-cap one above, because class setup runs
    whole backtests before any function-scoped fixture. A test of the rule
    turns it on with its own monkeypatch of
    backtester.BUY_MIN_DAYS_TO_CLOSE_DEFAULT (undone back to None), or hands
    a run its buy_min_days_to_close, or hands _find_entry its
    min_days_to_close. Live runs never read this binding.

    Yields:
        None: The setting holds until the session ends.
    """
    mp = pytest.MonkeyPatch()
    mp.setattr(backtester, "BUY_MIN_DAYS_TO_CLOSE_DEFAULT", None)
    yield
    mp.undo()


@pytest.fixture(scope="session", autouse=True)
def _peak_memory_warning_off_for_the_session():
    """
    Turn the live run's peak-memory WARNING off for the whole session.

    A live run's last memory line ("Peak RSS at the end of the run") is a
    WARNING when the process's peak memory is at or above
    config.LIVE_PEAK_RSS_WARN_MIB. In the suite that process is pytest
    itself, whose peak only grows as the tests run, so the line would turn
    into a WARNING partway through the suite and change the warnings a
    tested run records. A test of the warning sets main's binding itself.

    Yields:
        None: The setting holds until the session ends.
    """
    mp = pytest.MonkeyPatch()
    mp.setattr(main, "LIVE_PEAK_RSS_WARN_MIB", None)
    yield
    mp.undo()


@pytest.fixture(autouse=True)
def _isolate_market_details(tmp_path, monkeypatch):
    """
    Point market_details' three caches at the test's own tmp_path.

    Args:
        tmp_path (Path): pytest's per-test temporary directory.
        monkeypatch (pytest.MonkeyPatch): Restores the session paths afterwards.
    """
    monkeypatch.setattr(market_details, "_DETAILS_CACHE", tmp_path / "market_details.json.gz")
    monkeypatch.setattr(market_details, "_TRADES_DIR", tmp_path / "trades")
    monkeypatch.setattr(market_details, "_CLOSES_DIR", tmp_path / "scheduled_closes")


@pytest.fixture(autouse=True)
def _isolate_event_title_accumulator(tmp_path, monkeypatch):
    """
    Redirect the event-title accumulator, the /series listing and the
    per-event caches (fee overrides, facts) to tmp_path.

    Args:
        tmp_path (Path): pytest's per-test temporary directory.
        monkeypatch (pytest.MonkeyPatch): Restores the session paths afterwards.
    """
    monkeypatch.setattr(historical, "_EVENT_TITLES_CACHE",
                        tmp_path / "event_titles_v2.json")
    monkeypatch.setattr(historical, "_SERIES_CATEGORIES_CACHE",
                        tmp_path / "series_categories.json")
    monkeypatch.setattr(historical, "_EVENT_FEE_OVERRIDES_CACHE",
                        tmp_path / "event_fee_overrides.json")
    monkeypatch.setattr(historical, "_EVENT_FACTS_CACHE", tmp_path / "event_facts.json")


def apply_pre_toggle_defaults(mp) -> None:
    """
    Pin every binding of the eighteen live toggles to fixed values.

    Tier floors on, no spread band, k 0.75, a 20% per-trade cap, no category
    or tag filter, no rebalancing (no adding to held pairs, no trimming), a
    7-day wait after a trade, no selling, no "Skip if closing within", no
    per-category k, no K by days, no model mode, Model rules at "All pairs"
    and the "Widest gap" pair choice. A file saved from these values holds the
    six required toggles, "rebalance_wait_days": 7 and
    "buy_min_days_to_close": null, since the
    writer leaves the other ten optional ones out while they are at their
    defaults and always writes those two (a file that leaves either out
    reads it as 7 days). Patches
    config's constants, read at call time, AND the by-value copies backtester
    (k, the per-trade cap and the wait) and backtest (k) bind at import, or a
    test would price with one value and size with another; no other module
    binds one by value (pinned by test_config.py's TestPreToggleDefaults).

    Args:
        mp (pytest.MonkeyPatch): The patcher; a class-scoped fixture passes its
            own, since it undoes its other patcher before its yield and its lazy
            size-cap cells must still see these values.
    """
    mp.setattr(config, "TIME_SERIES_TIER_FLOORS", True)
    mp.setattr(config, "TIME_SERIES_SPREAD_BAND", (0.0, 1.0))
    mp.setattr(config, "TIME_SERIES_INTERVAL_PROB_DISCOUNT", 0.75)
    mp.setattr(config, "BUDGET_FRACTION", 0.20)
    mp.setattr(config, "TRADE_EXCLUDE_CATEGORIES", None)
    mp.setattr(config, "TRADE_EXCLUDE_TAGS", None)
    mp.setattr(config, "REBALANCE", False)
    mp.setattr(config, "MIN_PRICE_MOVE", None)
    mp.setattr(config, "REBALANCE_MIN_DAYS_TO_MATURITY", None)
    mp.setattr(config, "REBALANCE_MIN_DAYS_SINCE_TRADE", 7)
    mp.setattr(config, "SELL_AT", None)
    mp.setattr(config, "SELL_MIN_DAYS", None)
    mp.setattr(config, "BUY_MIN_DAYS_TO_CLOSE", None)
    mp.setattr(config, "CATEGORY_K", None)
    mp.setattr(config, "MODEL", None)
    mp.setattr(config, "MODEL_RULES", config.MODEL_RULES_ALL)
    mp.setattr(config, "PAIR_CHOICE", config.PAIR_CHOICE_WIDEST)
    mp.setattr(config, "K_BY_DAYS", None)
    mp.setattr(backtester, "TIME_SERIES_INTERVAL_PROB_DISCOUNT", 0.75)
    mp.setattr(backtester, "BUDGET_FRACTION", 0.20)
    mp.setattr(backtester, "REBALANCE_MIN_DAYS_SINCE_TRADE", 7)
    mp.setattr(backtest, "TIME_SERIES_INTERVAL_PROB_DISCOUNT", 0.75)


@pytest.fixture
def pre_toggle_defaults(monkeypatch):
    """
    Apply apply_pre_toggle_defaults for one test, undone when it ends.

    Args:
        monkeypatch (pytest.MonkeyPatch): pytest's per-test patcher.
    """
    apply_pre_toggle_defaults(monkeypatch)


@pytest.fixture(autouse=True)
def _isolate_treasury_rates(tmp_path, monkeypatch):
    """
    Keep every test off the Treasury API and away from the real rates cache.

    The stub raises a plain RuntimeError, which api_call_with_retry treats as
    fatal, so a test that reaches the loader falls through at once instead of
    sleeping through the retry backoff.

    Args:
        tmp_path (Path): pytest's per-test temporary directory.
        monkeypatch (pytest.MonkeyPatch): Restores the real path and function
            afterwards.
    """
    monkeypatch.setattr(treasury, "_RATES_CACHE", tmp_path / "treasury_bill_rates.json")

    def _offline(url):
        raise RuntimeError("the Treasury API is not reachable from the test suite")

    monkeypatch.setattr(treasury, "_get_json", _offline)


@pytest.fixture(autouse=True)
def _fresh_order_write_pacer(monkeypatch):
    """
    Give each test its own full order-write pacer.

    trader._ORDER_WRITE_PACER is one module-level token bucket shared by every
    order and transfer POST, so without this a test could wait on writes an
    earlier test made. A fresh pacer lets a test take ORDER_WRITE_BURST places
    with no wait (a pair takes two: its NO leg's and one held for its YES leg).

    Args:
        monkeypatch (pytest.MonkeyPatch): Restores the module's pacer afterwards.
    """
    monkeypatch.setattr(
        trader, "_ORDER_WRITE_PACER",
        trader._WritePacer(config.ORDER_WRITES_PER_SECOND, config.ORDER_WRITE_BURST),
    )


@pytest.fixture(autouse=True)
def _fresh_v2_mapping_disproof_state(monkeypatch):
    """
    Start each test with trader's disproven-mapping latch clear and no
    unchecked NO legs (or their earlier holdings) on record.

    trader._V2_NO_MAPPING_DISPROVEN lasts for the process, and once set,
    _execute_one sends nothing for any pair. A test anywhere in the suite that
    disproves the V2 NO-leg mapping would otherwise make every later test's
    trades come back "failed" with nothing sent. trader._V2_UNCHECKED_NO_LEGS
    also lasts for the process, and a later test's disproof CRITICAL would
    name tickers an earlier test recorded, and trader._V2_UNCHECKED_BASELINES
    (what each of those markets held before its pair) likewise. monkeypatch
    puts back the values from before the test, so none can carry over in
    either direction.

    Args:
        monkeypatch (pytest.MonkeyPatch): Restores all three afterwards.
    """
    monkeypatch.setattr(trader, "_V2_NO_MAPPING_DISPROVEN", False)
    monkeypatch.setattr(trader, "_V2_UNCHECKED_NO_LEGS", [])
    monkeypatch.setattr(trader, "_V2_UNCHECKED_BASELINES", {})


@pytest.fixture(scope="session", autouse=True)
def _isolate_live_defaults_for_the_session(tmp_path_factory):
    """
    Point the saved live defaults file at an empty session directory.

    In place before class-scoped fixtures run: those set up before any
    function-scoped fixture is active (the backtester's sweep fixtures run
    whole backtests there), so the per-test redirect below cannot cover them.
    A class fixture that needs saved defaults points the file at a directory
    of its own, never this one. That redirect is in force during class setup
    only: each test body sees its own tmp_path (the per-test redirect below),
    so a test that reads the saved defaults itself saves them there (the
    saved_live_defaults fixture).

    Args:
        tmp_path_factory (pytest.TempPathFactory): pytest's session-wide
            temporary-directory maker.

    Yields:
        None: The redirect holds until the session ends.
    """
    mp = pytest.MonkeyPatch()
    mp.setattr(config, "LIVE_DEFAULTS_FILE",
               tmp_path_factory.mktemp("live-defaults") / "live_defaults.json")
    yield
    mp.undo()


@pytest.fixture(autouse=True)
def _isolate_live_defaults(tmp_path, monkeypatch):
    """
    Give each test its own saved live defaults path, under its tmp_path.

    So a test that saves defaults never leaks them into the next one, and a
    test with nothing saved reads "none saved".

    Args:
        tmp_path (Path): pytest's per-test temporary directory.
        monkeypatch (pytest.MonkeyPatch): Restores the session path afterwards.
    """
    monkeypatch.setattr(config, "LIVE_DEFAULTS_FILE", tmp_path / "live_defaults.json")


@pytest.fixture(autouse=True)
def _isolate_k_table_file(tmp_path, monkeypatch):
    """
    Point the backtest's per-category k table file at this test's tmp_path.

    config.read_k_table_file, the defaults server's one read of the file,
    looks at config.K_TABLE_FILE when it is called, so no test reads the
    k_table.json a real backtest wrote into the checkout (the table the
    Trading tab offers), and a test that writes one there never leaves it
    for the next. The file is the one a test's own backtest page would write
    when its page sits in tmp_path, and the one the defaults server's tests
    find when they point config.PROJECT_ROOT at tmp_path.

    Args:
        tmp_path (Path): pytest's per-test temporary directory.
        monkeypatch (pytest.MonkeyPatch): Restores the real path afterwards.
    """
    monkeypatch.setattr(config, "K_TABLE_FILE", tmp_path / config.K_TABLE_FILENAME)


@pytest.fixture(autouse=True)
def _isolate_k_by_days_file(tmp_path, monkeypatch):
    """
    Point the backtest's K by days file at this test's tmp_path.

    config.read_k_by_days_file looks at config.K_BY_DAYS_FILE when it is
    called, so no test reads the k_by_days.json a real backtest wrote into
    the checkout, and a test that writes one never leaves it for the next.

    Args:
        tmp_path (Path): pytest's per-test temporary directory.
        monkeypatch (pytest.MonkeyPatch): Restores the real path afterwards.
    """
    monkeypatch.setattr(config, "K_BY_DAYS_FILE", tmp_path / config.K_BY_DAYS_FILENAME)


@pytest.fixture(autouse=True)
def _isolate_live_runs(tmp_path, monkeypatch):
    """
    Point the live-run lock and the defaults server's run folders at this test's tmp_path.

    config.LIVE_RUN_LOCK_FILE is read at call time (run_lock.py), so every
    test that runs main.main() in production without --dry-run, or
    v2_probe.main() past its argument checks, takes a lock of its own, never the one in the home folder that real runs share. The
    wait drops to 0.2 s and the retry interval to 0.01 s, so a test that
    holds the lock sees a second run refused quickly. The folder under
    tmp_path is not made here: run_lock.acquire() makes it, as it would the
    real one. config.LIVE_RUNS_DIR, where defaults_server keeps each run it
    starts, is read at call time too, so no test writes one into the
    checkout's live_runs/. So is config.BACKTEST_LOCK_FILE, which every
    backtest command takes.

    Args:
        tmp_path (Path): pytest's per-test temporary directory.
        monkeypatch (pytest.MonkeyPatch): Restores the real path and waits afterwards.
    """
    monkeypatch.setattr(config, "LIVE_RUN_LOCK_FILE", tmp_path / "lock" / "live_run.lock")
    monkeypatch.setattr(config, "LIVE_RUN_LOCK_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(config, "LIVE_RUN_LOCK_POLL_SECONDS", 0.01)
    monkeypatch.setattr(config, "LIVE_RUNS_DIR", tmp_path / "live_runs")
    monkeypatch.setattr(config, "SCHEDULER_LOCK_FILE", tmp_path / "lock" / "scheduler.lock")
    monkeypatch.setattr(config, "BACKTEST_LOCK_FILE", tmp_path / "lock" / "backtest.lock")


@pytest.fixture(autouse=True)
def _isolate_data_pull(tmp_path, monkeypatch):
    """
    Keep the hourly data pull off, and its files in this test's tmp_path.

    The setting is off in config.py, and set off here too, so a checkout
    whose owner turned it on runs the same tests: the scheduler and the pull
    both read it from config when they need it. The pull's lock, its log and
    the file its errors go to are read when used too, so no test takes the
    lock of a real pull or writes into the checkout.

    Args:
        tmp_path (Path): pytest's per-test temporary directory.
        monkeypatch (pytest.MonkeyPatch): Restores the real setting and paths afterwards.
    """
    monkeypatch.setattr(config, "HOURLY_DATA_PULL_ENABLED", False)
    monkeypatch.setattr(config, "DATA_PULL_LOCK_FILE", tmp_path / "lock" / ".data_pull.lock")
    monkeypatch.setattr(config, "DATA_PULL_LOG_FILE", tmp_path / "kalshi_data_pull.log")
    monkeypatch.setattr(config, "DATA_PULL_ERRORS_FILE",
                        tmp_path / "kalshi_data_pull_errors.log")


@pytest.fixture(autouse=True)
def _isolate_live_dashboard(tmp_path, monkeypatch):
    """
    Point the live dashboard's files at this test's tmp_path.

    config.LIVE_PORTFOLIO_LOG_FILE (one JSON line per read of the account),
    config.LIVE_MARKS_CACHE_DIR (finalized markets' daily prices) and
    config.LIVE_DASHBOARD_LOG_FILE (the server's log) are all read when they
    are used, so no test writes one into the checkout or reads the
    operator's own. The trade log the Portfolio tab reads,
    reporter.PROD_LOG_PATH (looked up when live_portfolio.trade_log_paths
    is called, its fallback copies beside it), and its lock file go there
    too, so no test reads the operator's real trade log or its fallback
    copies.

    Args:
        tmp_path (Path): pytest's per-test temporary directory.
        monkeypatch (pytest.MonkeyPatch): Restores the real paths afterwards.
    """
    monkeypatch.setattr(config, "LIVE_PORTFOLIO_LOG_FILE", tmp_path / "live_portfolio_log.jsonl")
    monkeypatch.setattr(config, "LIVE_MARKS_CACHE_DIR", tmp_path / "live_marks")
    monkeypatch.setattr(config, "LIVE_DASHBOARD_LOG_FILE", tmp_path / "kalshi_live_dashboard.log")
    monkeypatch.setattr(reporter, "PROD_LOG_PATH", tmp_path / "trade_log.xlsx")
    monkeypatch.setattr(reporter, "_LOCK_PATH", tmp_path / "trade_log.xlsx.lock")


class _NoKeepAwakeProcess:
    """
    Stand-in for main's Popen: starts no process at all.

    A real-money production run started by main.main() starts macOS's
    caffeinate to keep the Mac from idling to sleep (main._keep_mac_awake);
    in a test it gets this instead. It records nothing, has a pid and
    answers poll() as a process still running, which is all main reads. The
    pid is above any the system hands out, so a signal sent to it by mistake
    fails harmlessly (os.kill on pid 0 would signal the whole process group).
    """

    pid = 99_999_999
    returncode = None

    def __init__(self, command: list[str], **kwargs: Any) -> None:
        """
        Take main's arguments and start nothing.

        Args:
            command (list[str]): The command main would start.
            **kwargs (Any): Its streams and options.
        """

    def poll(self) -> None:
        """
        Answer as a process still running.

        Returns:
            None: Always, as Popen.poll does for a running process.
        """
        return None


@pytest.fixture(autouse=True)
def _no_keep_awake_process(monkeypatch):
    """
    Replace main's and keep_awake's Popen so no test starts caffeinate.

    main.py imports Popen by name and starts nothing else, so this binding
    covers every process main.main() could start; a test of the keep-awake
    start puts its own mock there. The binding must exist (monkeypatch
    refuses a missing one), so a main.py that stopped importing it fails
    every test here rather than starting a real process.

    Args:
        monkeypatch (pytest.MonkeyPatch): Restores the real Popen afterwards.
    """
    monkeypatch.setattr(main, "Popen", _NoKeepAwakeProcess)
    # The backtest's own start of caffeinate (keep_awake.keep_mac_awake)
    monkeypatch.setattr(keep_awake, "Popen", _NoKeepAwakeProcess)


def make_k_table(k: float = 0.8, *, categories: tuple[str, ...] = ("Politics",),
                 built_from: str = "test table") -> config.KTable:
    """
    Build a valid per-category k table with every cell at one k, for tests.

    Each category's cell in each band measured k on 40 candidates, so each
    uses its own k (min_count is 12); each band measured k on 100 candidates
    and the whole table on 500.

    Args:
        k (float): The k of every cell, in [0, 1].
        categories (tuple[str, ...]): The categories the table names.
        built_from (str): The line saying what it was measured on.

    Returns:
        config.KTable: The table.
    """
    def cell(count: int) -> config.KCell:
        """
        Build one cell that measured k on count candidates.

        Args:
            count (int): How many candidates it measured.

        Returns:
            config.KCell: The cell, using its own k.
        """
        return config.KCell(count=count, measured=k, k=k, source="own")

    return config.KTable(
        cells=tuple((name, (cell(40),) * config.CATEGORY_K_BAND_COUNT) for name in categories),
        bands=(cell(100),) * config.CATEGORY_K_BAND_COUNT, overall=cell(500), min_count=12.0,
        built_from=built_from)


def make_k_by_days(ks: tuple[float | None, ...] = (0.45, 0.9, None), *, overall: float = 0.6,
                   built_from: str = "test values", **rules) -> config.KByDays:
    """
    Build a valid K by days table, for tests.

    A group with its own k measured it on 200 pairs from 90 events; one given
    None holds 10 pairs, too few, and uses the k of all pairs.

    Args:
        ks (tuple[float | None, ...]): One k per config.DEADLINE_GAP_GROUPS,
            above 0 and at most 1; None for a group with too few pairs.
        overall (float): Keyword-only. The k of all pairs together.
        built_from (str): Keyword-only. The line saying what it was measured on.
        **rules: Any config.KDaysRules field to change; the defaults are the
            values apply_pre_toggle_defaults pins (tier floors on, any gap,
            nothing excluded, "Skip if closing within" off).

    Returns:
        config.KByDays: The table.
    """
    groups = tuple(config.KDaysGroup(pairs=10, events=4, measured=0.3, k=overall, source="all")
                   if k is None else
                   config.KDaysGroup(pairs=200, events=90, measured=k, k=k, source="own")
                   for k in ks)
    pairs = sum(group.pairs for group in groups)
    return config.KByDays(
        groups=groups,
        overall=config.KDaysGroup(pairs=pairs, events=pairs // 3, measured=overall, k=overall,
                                  source="own"),
        min_pairs=50, built_from=built_from,
        rules=config.KDaysRules(**{
            "tier_floors": True, "spread_band": (0.0, 1.0), "buy_min_days_to_close": None,
            "exclude_categories": None, "exclude_tags": None, "same_event_ladders": True,
            **rules}))


def make_model_pin(kind: str = "xgboost", prefix: str = "1a2b3c4d") -> config.ModelPin:
    """
    Build a valid model pin (model mode's LiveSettings.model), for tests.

    The pin names no real file, and no test reads the file a pin names.

    Args:
        kind (str): One of config.MODEL_FILE_KINDS.
        prefix (str): The first 8 hex digits of the fingerprint, which the
            file's name carries; the other 56 are all "e".

    Returns:
        config.ModelPin: The pin, e.g. file
            "xgboost-20261216T093000Z-1a2b3c4d.joblib".
    """
    return config.ModelPin(kind=kind, file=f"{kind}-20261216T093000Z-{prefix}.joblib",
                           digest=prefix + "e" * 56)


def label_coverage_of(markets: list[dict]) -> backtester.OutcomeLabelCoverage:
    """
    Count a list of markets' outcome labels and log the result, as a backtest does.

    A backtest adds each market of its corpus to one tally as it reads them,
    then reports the tally once (backtester._report_outcome_label_coverage);
    this does the same over a list.

    Args:
        markets (list[dict]): Market records, in the shape
            historical.fetch_all_settled_markets returns.

    Returns:
        backtester.OutcomeLabelCoverage: The counts the log line reported.
    """
    tally = backtester._OutcomeLabelTally()
    for market in markets:
        tally.add(market)
    return backtester._report_outcome_label_coverage(tally)


def save_config_live_defaults() -> None:
    """
    Save config.py's toggles, as live_settings() reads them now, as the live defaults.

    Saves exactly the values config.py's constants give (after any patch a
    test made), for a test that needs a saved file. Writes wherever
    config.LIVE_DEFAULTS_FILE points (a test's tmp_path under
    _isolate_live_defaults).

    Raises:
        LiveDefaultsError: If the save fails (config.save_live_defaults).
    """
    config.save_live_defaults(config.live_settings(), source="")


@pytest.fixture
def saved_live_defaults(_isolate_live_defaults):
    """
    Run save_config_live_defaults() for one test, into that test's own path.

    Requests _isolate_live_defaults by name so the file is written only after
    the path points at the test's tmp_path.

    Args:
        _isolate_live_defaults (None): The per-test redirect, set up first.
    """
    save_config_live_defaults()


@pytest.fixture
def pair_data_db(_isolate_pair_data) -> Path:
    """
    Write the test pair database where config.PAIR_DATA_FILE points, for one test.

    The database is tests/pair_data_fixture.py's: four pairs, one for each way
    a pair can settle (its module docstring says what each holds). It is
    written to this test's own tmp_path, where the per-test redirect below
    points config.PAIR_DATA_FILE, so pair_db.open_read_only() with no path
    opens it. Requests _isolate_pair_data by name so the file is written only
    after the path points at the test's tmp_path.

    Args:
        _isolate_pair_data (None): The per-test redirect, set up first.

    Returns:
        Path: The database file.
    """
    return pair_data_fixture.write_pair_data_fixture(config.PAIR_DATA_FILE)


@pytest.fixture(scope="session", autouse=True)
def _isolate_pair_data_for_the_session(tmp_path_factory):
    """
    Point the pair database file at an empty session directory.

    In place before class-scoped fixtures run: those set up before any
    function-scoped fixture is active (the backtester's sweep fixtures run
    whole backtests there), so the per-test redirect below cannot cover them,
    and no class setup can read or write the pair_data.sqlite of the checkout.

    Args:
        tmp_path_factory (pytest.TempPathFactory): pytest's session-wide
            temporary-directory maker.

    Yields:
        None: The redirect holds until the session ends.
    """
    mp = pytest.MonkeyPatch()
    mp.setattr(config, "PAIR_DATA_FILE",
               tmp_path_factory.mktemp("pair-data") / config.PAIR_DATA_FILENAME)
    yield
    mp.undo()


@pytest.fixture(autouse=True)
def _isolate_pair_data(tmp_path, monkeypatch):
    """
    Point the pair database file at this test's tmp_path.

    config.PAIR_DATA_FILE is read when it is used (pair_db.open_read_only
    with no path), so no test reads the checkout's pair_data.sqlite, and a
    test that writes one there (the pair_data_db fixture) never leaves it for
    the next.

    Args:
        tmp_path (Path): pytest's per-test temporary directory.
        monkeypatch (pytest.MonkeyPatch): Restores the session path afterwards.
    """
    monkeypatch.setattr(config, "PAIR_DATA_FILE", tmp_path / config.PAIR_DATA_FILENAME)


# The backtest's cache folder (backtest_cache/) and its candle cache folder
# inside it (candlesticks_v3/), as the package ships them: read when this
# file is imported, before either guard below moves them, so a test of the
# shipped paths (test_historical.py's TestCandleCacheV3) checks these, never
# the guards' folders
SHIPPED_CACHE_DIR = historical.CACHE_DIR
SHIPPED_CANDLES_DIR = historical._CANDLES_DIR
# The one-minute candle folder beside it (candlesticks_1m_v1/), the same way
SHIPPED_MINUTE_CANDLES_DIR = historical._MINUTE_CANDLES_DIR


def _point_cache_folders(mp: pytest.MonkeyPatch, folder: Path) -> None:
    """
    Point the backtest's cache folder and two candle cache folders inside folder.

    historical.CACHE_DIR (the settled-market files, the day files, the
    depth snapshots and the rest of backtest_cache/),
    historical._CANDLES_DIR (each market's hourly candles) and
    historical._MINUTE_CANDLES_DIR (the pair database's one-minute candles)
    are read when they are used, so moving all three moves every read and
    write of any, and each keeps its shipped name, so the candle folders stay
    inside the cache folder as they ship. treasury binds CACHE_DIR by value too (its rates
    file's path, which _isolate_treasury_rates moves on its own); that
    binding moves with the others so no module keeps the checkout's folder.

    Args:
        mp (pytest.MonkeyPatch): The patcher that undoes the move.
        folder (Path): The temporary folder the cache folder goes in.
    """
    cache = folder / SHIPPED_CACHE_DIR.name
    mp.setattr(historical, "CACHE_DIR", cache)
    mp.setattr(historical, "_CANDLES_DIR", cache / SHIPPED_CANDLES_DIR.name)
    mp.setattr(historical, "_MINUTE_CANDLES_DIR", cache / SHIPPED_MINUTE_CANDLES_DIR.name)
    mp.setattr(treasury, "CACHE_DIR", cache)


@pytest.fixture(scope="session", autouse=True)
def _isolate_cache_folders_for_the_session(tmp_path_factory):
    """
    Point the backtest's cache folders at an empty session directory.

    In place before class-scoped fixtures run: those set up before any
    function-scoped fixture is active (the backtester's sweep fixtures run
    whole backtests there), so no class setup can read the checkout's
    backtest_cache/ (its settled markets, its candles) or write into it.

    Args:
        tmp_path_factory (pytest.TempPathFactory): pytest's session-wide
            temporary-directory maker.

    Yields:
        None: The redirect holds until the session ends.
    """
    mp = pytest.MonkeyPatch()
    _point_cache_folders(mp, tmp_path_factory.mktemp("backtest-cache"))
    yield
    mp.undo()


@pytest.fixture(autouse=True)
def _isolate_cache_folders(tmp_path, monkeypatch):
    """
    Point the backtest's cache folders at this test's tmp_path.

    So no test reads the candles or settled markets a real backtest cached
    in the checkout, and none writes there (a test that reaches the candle
    fill or the settled-market fetch without stubbing it writes into its own
    tmp_path). A test that points either folder somewhere itself still wins,
    since its own patch comes after this one.

    Args:
        tmp_path (Path): pytest's per-test temporary directory.
        monkeypatch (pytest.MonkeyPatch): Restores the session folders afterwards.
    """
    _point_cache_folders(monkeypatch, tmp_path)


@pytest.fixture(scope="session", autouse=True)
def _isolate_models_dir_for_the_session(tmp_path_factory):
    """
    Point the models folder and model_lab's log file at an empty session directory.

    In place before class- and module-scoped fixtures run: those set up
    before any function-scoped fixture is active, so the per-test redirect
    below cannot cover them, and no such setup can read the models/ of the
    checkout (its model files and manifest), write into it, or add to the
    checkout's kalshi_model_lab.log.

    Args:
        tmp_path_factory (pytest.TempPathFactory): pytest's session-wide
            temporary-directory maker.

    Yields:
        None: The redirect holds until the session ends.
    """
    mp = pytest.MonkeyPatch()
    folder = tmp_path_factory.mktemp("models")
    mp.setattr(config, "MODELS_DIR", folder / config.MODELS_DIRNAME)
    mp.setattr(config, "MODEL_LAB_LOG_FILE", folder / config.MODEL_LAB_LOG_FILENAME)
    yield
    mp.undo()


@pytest.fixture(autouse=True)
def _isolate_models_dir(tmp_path, monkeypatch):
    """
    Point the models folder and model_lab's log file at this test's tmp_path.

    config.MODELS_DIR is read when it is used (config.read_model_manifest,
    config.check_model_pin and model_lab's command line), and so is
    config.MODEL_LAB_LOG_FILE (model_lab's command line), so no test reads
    the models a real training run left in the checkout or adds to its
    training log, and a test that writes a models folder there never leaves
    it for the next.

    Args:
        tmp_path (Path): pytest's per-test temporary directory.
        monkeypatch (pytest.MonkeyPatch): Restores the session paths afterwards.
    """
    monkeypatch.setattr(config, "MODELS_DIR", tmp_path / config.MODELS_DIRNAME)
    monkeypatch.setattr(config, "MODEL_LAB_LOG_FILE", tmp_path / config.MODEL_LAB_LOG_FILENAME)
