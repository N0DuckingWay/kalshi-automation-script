"""
File: test_main.py
Author: Zachary Hoffman
Last edited by: Zachary Hoffman

Purpose:
    Offline tests for kalshi_betting.main — the live-pipeline orchestrator's
    pure helpers (_truncate, _format_deadline,
    _compute_trade_specs, _no_pairs_msg), its logging setup (_setup_logging,
    including the BS-25 rotating file handler), its process exit-code contract
    (BS-14), and end-to-end "live-shape replay" runs of _run_dev/_run_prod
    against a MagicMock client wired with CURRENT-generation (2026-08+) Kalshi
    payload shapes — dollar-string prices, yes_sub_title, orderbook_fp books,
    shard-aware balance_breakdown, position_fp positions, V2 order responses —
    the closest offline substitute for a live smoke test.

    On the exit-code half: _run_prod / _run_dev return an int outcome code and
    main() propagates it to the OS via sys.exit(), so the scheduler (a separate
    subprocess, see scheduler.run_job) can distinguish a clean run from a
    low-balance skip or a run whose trades need manual review.

    On the live toggles: a live run starts only from the saved live defaults
    (config.LIVE_DEFAULTS_FILE, each test's own tmp_path under conftest's
    _isolate_live_defaults). TestLiveDefaultsRequired pins that it exits 2
    with none saved or a refused file; TestSavedLiveDefaults that it reads
    them once and names them. TestLiveSettingsFlags, TestLogLiveSettings and
    TestLiveSettingsReachEverySite (the runtime half of test_strategy.py's
    live-toggle AST pin) run under pinned_config_toggles, which pins config's
    toggles and saves them as the test's live defaults; every other test that
    runs main.main() saves config.py's toggles first (conftest's
    saved_live_defaults). TestCategoryFilter covers main._filter_by_category
    and main._pair_labels, the filing rule it shares with the run result.

    On per-category k (a k for each Kalshi category and band of mid spread):
    TestLiveSettingsReachEverySite runs both modes with a k table too, each
    pair sized at its own cell's k. TestPerCategoryKInARun covers
    main._with_categories, which files each pair a run may buy or add to by
    its earlier market's series in Kalshi's /series listing, and whole runs:
    with no listing nothing is bought, added to or trimmed; a pair whose
    series is not listed is neither sized, added to nor trimmed; with the
    mode off a run is what it would be with no filing step; and a dry run
    trims a held pair at its cell's k.

    On the live-run lock: TestRunLock pins that a production run that sends
    orders holds run_lock's machine-wide lock from before it builds a client
    until main() ends, and stops with EXIT_RUN_IN_PROGRESS when another run
    holds it; dry runs and dev runs neither take it nor wait for it.
    tests/conftest.py's _isolate_live_runs points the lock at each test's own
    tmp_path, so every production run here takes a lock of its own.

    On selling (the take-profit rule): TestSaleHelpers pins which markets a
    run's sales block and the cash a dry run adds for its would-be sales;
    TestRunProdSellsInADryRun and TestRunProdSellsLive run _run_prod against
    _SellExchange, a stand-in exchange that keeps a ledger and serves
    positions, settlements, books and candles: sales come before every buy,
    the buys are sized on the cash the sales left (read back, or estimated
    in a dry run), the markets sold stay out of every purchase, a sale left
    for a person exits 20, and with selling off the run logs exactly what it
    logs with every selling step replaced by one that fails the test.

    On the Kelly trim (selling part of a held pair that has grown bigger than
    Kelly bet sizing allows): TestRunProdTrimsInADryRun, TestRunProdTrimsLive,
    TestRunProdTrimsAfterAPriceMove and TestRunProdTrimsOnAnyDay run
    _SellExchange, which also lists the account's fills. Such a pair is sold
    down before any buy, stays held and is not added to; anything unreadable
    means no trim and a WARNING; of runs on the eight days after a purchase,
    only the seventh trims.

    On the run result: TestResultFile runs main() with --result-file PATH
    (in each test's tmp_path) down every way a production run ends and reads
    the JSON back; TestLiveSettingsArgv pins config.live_settings_argv's round
    trip through main._build_parser and _resolve_live_settings. Every stand-in
    for _run_prod takes the keyword report=None, since main() passes one to
    a production run.

Dependencies:
    Imports _run_dev/_run_prod and the pure helpers from kalshi_betting.main,
    plus config constants asserted against and conftest's
    apply_pre_toggle_defaults and save_config_live_defaults; for the
    category/tag filter, historical, dashboard and backtester.BacktestTrade.
    The live-shape replays mock all
    Kalshi API interaction at the HTTP boundary (raw-response mocks and
    rest_client.request); the exit-code tests mock the heavy collaborators
    (auth, scanner, strategy, trader, reporter) at their main-module import
    sites per project policy. Reporter Excel writers are patched out so no
    files are written, and PROJECT_ROOT is redirected to tmp_path wherever
    main() configures logging, so the real kalshi_arb.log / trade_log.xlsx are
    never touched.

Notes:
    The V2 live-execution replays run with dry_run=False and
    config.ORDER_API_VERSION left at its shipped "v2". Order responses are
    generated from each request's own submitted count, so the tests don't
    depend on exact Kelly sizing.

    _run_prod reads the balance through main.read_account_balance, which
    returns an auth.AccountBalance: each shard's cash (a dict, never a
    scalar) and Kalshi's value of the open positions. Every stand-in for it
    here returns one (_account builds it); _run_prod spends the cash summed
    over the shards and sizes on that sum plus the positions' value.

    That value counts only when the contracts held can back it: a contract
    pays at most $1, so main._checked_positions_value refuses a larger value
    and the run sizes on the cash alone (TestPositionsValueCheck). A test
    whose balance carries a positions value above 0 therefore holds enough
    contracts (_held_positions' count, or the positions rows of the
    live-shape client).
"""
import ast
import dataclasses
import html
import inspect
import json
import logging
import logging.handlers
import math
import os
import pathlib
import random
import re
import subprocess
import sys
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from unittest.mock import call as mock_call
from urllib.parse import parse_qs, urlparse

import pytest

from kalshi_betting import (
    config,
    dashboard,
    historical,
    main,
    memory_use,
    model_live,
    reporter,
    run_lock,
    scheduler,
)
from kalshi_betting import scanner as scanner_mod
from kalshi_betting import seller as seller_mod
from kalshi_betting import strategy as strategy_mod
from kalshi_betting import trader as trader_mod
from kalshi_betting.auth import AccountBalance
from kalshi_betting.backtester import BacktestTrade
from kalshi_betting.config import (
    DEFAULT_EXCHANGE_INDEX,
    EXIT_NO_TRADEABLE_SHARDS,
    EXIT_OK,
    EXIT_RUN_IN_PROGRESS,
    EXIT_SKIPPED_LOW_BALANCE,
    EXIT_TIME_SERIES_SKIPPED,
    EXIT_TRADES_NEED_ATTENTION,
    MIN_BALANCE_CENTS,
    MIN_PRICE_DIFF_LONG_GAP,
    MIN_PRICE_DIFF_SHORT_GAP,
    ORDER_API_VERSION,
    TRANSFER_PATH,
    V2_ORDER_PATH,
    LiveSettings,
    describe_live_settings,
    live_settings,
)
from kalshi_betting.historical import infer_category
from kalshi_betting.reporter import TradeResult

from . import claude_docs, conftest
from .conftest import (
    apply_pre_toggle_defaults,
    make_k_by_days,
    make_k_table,
    make_model_pin,
    save_config_live_defaults,
)


def _held_positions(*tickers: str, count: float = 1.0):
    """
    Build a stand-in for scanner.get_held_positions that holds these tickers.

    Each is held with `count` YES contracts (one by default) and no readable
    cost, and the listing reads as complete (complete_out["complete"] is set
    True), as a real walk that reached its last page does. A contract pays at
    most $1, so a production run counts Kalshi's value of the open positions
    only when the contracts held can back it (main._checked_positions_value):
    a test whose balance carries a positions value holds enough of them.

    Args:
        *tickers (str): The tickers held.
        count (float): Keyword-only. The YES contracts held on each.

    Returns:
        callable: (client, *, complete_out=None) -> {ticker: HeldPosition}.
    """
    def fake(client, *, complete_out=None):
        if complete_out is not None:
            complete_out["complete"] = True
        return {t: scanner_mod.HeldPosition(t, count, None, None) for t in tickers}
    return fake


def make_pair(ticker_a: str, ticker_b: str):
    """Minimal stand-in for a time-series CandidatePair — two markets with
    tickers. _compute_trade_specs' tests only hand it on to a stand-in
    compute_trade, so nothing more is needed."""
    return SimpleNamespace(
        market_a=SimpleNamespace(ticker=ticker_a),
        market_b=SimpleNamespace(ticker=ticker_b),
        pair_type="time_series",
    )


def _account(cash_cents: int, positions_value_cents: int | None = 0) -> AccountBalance:
    """
    One balance read, as main.read_account_balance returns it.

    The cash sits on the default shard. The positions value defaults to 0 (an
    account that holds nothing), so the run's portfolio value is its cash and
    no "no readable portfolio_value" WARNING is logged; pass None to model a
    reply that carried no readable value.

    Args:
        cash_cents (int): The cash, in whole cents.
        positions_value_cents (int | None): Kalshi's value of the open
            positions, in whole cents; None when the reply had none.

    Returns:
        AccountBalance: The read.
    """
    return AccountBalance({DEFAULT_EXCHANGE_INDEX: cash_cents}, positions_value_cents)


class TestTruncate:
    def test_truncate_boundary(self):
        # Exactly n chars: no truncation, no ellipsis appended
        text_at_boundary = "x" * 40
        assert main._truncate(text_at_boundary) == text_at_boundary

        # One char over: truncated to n chars plus the ellipsis marker
        text_over_boundary = "x" * 41
        result = main._truncate(text_over_boundary)
        assert result == "x" * 40 + "…"
        assert len(result) == 41


class TestFormatDeadline:
    def test_format_deadline_none(self):
        assert main._format_deadline(None) == "?"


class TestComputeTradeSpecs:
    def test_compute_trade_specs_excludes_none(self, monkeypatch):
        pair_ok = make_pair("A1", "A2")
        pair_none = make_pair("B1", "B2")

        settings = live_settings()
        seen = []

        def fake_compute_trade(pair, portfolio_value_cents, *, settings, cash_cents):
            # Only pair_ok produces a spec — pair_none has no edge (returns None)
            seen.append((settings, portfolio_value_cents, cash_cents))
            if pair is pair_ok:
                return SimpleNamespace(pair=pair)
            return None

        monkeypatch.setattr(main, "compute_trade", fake_compute_trade)

        specs = main._compute_trade_specs([pair_ok, pair_none], 100_000, settings,
                                          cash_cents=40_000)

        assert list(specs.keys()) == [id(pair_ok)]
        assert specs[id(pair_ok)].pair is pair_ok
        # Every pair is sized under the ONE settings object the run handed in,
        # on the portfolio value, with the cash as the budget's ceiling
        assert len(seen) == 2
        assert all(s is settings and value == 100_000 and cash == 40_000
                   for s, value, cash in seen)

    def test_the_cash_is_required(self):
        # No default: a caller that forgot it would size every trade as if
        # the whole portfolio value were cash
        with pytest.raises(TypeError):
            main._compute_trade_specs([], 100_000, live_settings())


class TestNoPairsMsg:
    def test_no_pairs_log_lines_format_thresholds_from_config(self):
        # A tier-on rule, the only one whose wording names the tier thresholds
        tiers_on = LiveSettings(tier_floors=True, spread_band=(0.0, 1.0), interval_discount=0.75,
                                size_cap=0.2)
        prod_msg = main._no_pairs_msg(settings=tiers_on)
        dev_msg = main._no_pairs_msg(sandbox=True, settings=tiers_on)

        for msg in (prod_msg, dev_msg):
            assert f"{MIN_PRICE_DIFF_SHORT_GAP:.0%}" in msg
            assert f"{MIN_PRICE_DIFF_LONG_GAP:.0%}" in msg
            # A run looks for time-series pairs alone, so the message names no
            # same-title rule (no price diff on two series, no close gap)
            assert "same-title" not in msg.lower()
            assert "closing within" not in msg and "two different series" not in msg

        assert "sandbox" in dev_msg
        assert "sandbox" not in prod_msg

    def test_the_time_series_clause_is_the_runs_own_rule(self):
        # The rule the run applied, never the tiers alone when it dropped them
        on = main._no_pairs_msg(settings=LiveSettings(tier_floors=True, spread_band=(0.0, 1.0),
                                                      interval_discount=0.75, size_cap=0.2))
        off = main._no_pairs_msg(settings=LiveSettings(tier_floors=False, spread_band=(0.0, 0.5),
                                                       interval_discount=0.75, size_cap=0.2))
        rule_on = config.describe_time_series_rule(True, (0.0, 1.0))
        rule_off = config.describe_time_series_rule(False, (0.0, 0.5))
        assert rule_on in on
        assert rule_off in off
        assert "tier floors off" in off and "spread band 0-0.5" in off
        assert f"≥{MIN_PRICE_DIFF_SHORT_GAP:.0%}" not in off
        # The message ends with the rule, and nothing else in it moves with
        # the rule: the two are one sentence, each with its own rule's words
        assert on.endswith(f"{rule_on}).")
        assert off == on.replace(rule_on, rule_off)

    def test_no_settings_reads_config_at_call_time(self, monkeypatch):
        # Both values, so the test cannot pass on whichever one config.py ships
        monkeypatch.setattr(config, "TIME_SERIES_TIER_FLOORS", False)
        assert "tier floors off" in main._no_pairs_msg()
        monkeypatch.setattr(config, "TIME_SERIES_TIER_FLOORS", True)
        assert "tier floors on" in main._no_pairs_msg()

    def test_a_run_that_did_not_search_time_series_says_so(self):
        settings = LiveSettings(tier_floors=True, spread_band=(0.0, 1.0), interval_discount=0.75,
                                size_cap=0.2)
        searched = main._no_pairs_msg(settings=settings)
        skipped = main._no_pairs_msg(settings=settings, time_series_searched=False)
        # The whole message: the not-searched clause, and nothing after it
        assert skipped == (
            "No qualifying pairs found (time-series: not searched this run, because the "
            "run could not tell which ladders the account holds (see the ERROR above)).")
        assert config.describe_time_series_rule(True, (0.0, 1.0)) not in skipped
        # A run that searched names its rule in the same place, the clause's end
        assert searched.startswith("No qualifying pairs found (time-series: both legs worded")
        assert searched.endswith(f"{config.describe_time_series_rule(True, (0.0, 1.0))}).")

    def test_a_category_or_tag_filter_is_named_only_when_set(self):
        # A filter alone can empty the list: named when set, unmentioned when not
        plain = main._no_pairs_msg(settings=LiveSettings(tier_floors=True, spread_band=(0.0, 1.0),
                                                         interval_discount=0.75, size_cap=0.2))
        assert "category/tag filter" not in plain
        for excluded, tags in ((("Economics",), None), (None, ("Oil & Gas",))):
            settings = LiveSettings(tier_floors=True, spread_band=(0.0, 1.0),
                                    interval_discount=0.75, size_cap=0.2,
                                    exclude_categories=excluded, exclude_tags=tags)
            msg = main._no_pairs_msg(settings=settings)
            assert (f"among pairs filed under the run's category/tag filter "
                    f"({config.describe_trade_filter(settings)})") in msg
            # Everything before the clause is the unfiltered message's
            assert msg.startswith(plain[:-2])

    def test_a_run_that_did_not_search_names_no_filter(self):
        # A run that asked no finder had no list for a filter to empty, so the
        # not-searched message is the same with a filter set as without one
        plain = LiveSettings(tier_floors=True, spread_band=(0.0, 1.0), interval_discount=0.75,
                             size_cap=0.2)
        for excluded, tags in ((("Politics",), None), (None, ("Oil & Gas",))):
            filtered = dataclasses.replace(plain, exclude_categories=excluded,
                                           exclude_tags=tags)
            skipped = main._no_pairs_msg(settings=filtered, time_series_searched=False)
            assert skipped == main._no_pairs_msg(settings=plain, time_series_searched=False)
            assert "category/tag filter" not in skipped
            # A run that searched names the same filter
            assert "category/tag filter" in main._no_pairs_msg(settings=filtered)

    @pytest.mark.parametrize("days", [3, 7, 14])
    def test_skip_if_closing_within_is_named_only_when_set(self, days):
        # "Skip if closing within" alone can empty the list: named with its own
        # days when set, after the time-series rule and before any category/tag
        # filter, and nowhere when off or when the finder was not asked
        plain = LiveSettings(tier_floors=True, spread_band=(0.0, 1.0), interval_discount=0.75,
                             size_cap=0.2)
        on = dataclasses.replace(plain, buy_min_days_to_close=days)
        clause = f" — and both markets closing at least {days} days after this run"
        assert "closing at least" not in main._no_pairs_msg(settings=plain)
        msg = main._no_pairs_msg(settings=on)
        assert msg == main._no_pairs_msg(settings=plain)[:-2] + clause + ")."
        assert main._no_pairs_msg(sandbox=True, settings=on).endswith(clause + ").")
        filtered = dataclasses.replace(on, exclude_categories=("Economics",))
        assert (f"{clause} — among pairs filed under the run's category/tag filter "
                f"({config.describe_trade_filter(filtered)})") in main._no_pairs_msg(
                    settings=filtered)
        assert main._no_pairs_msg(settings=on, time_series_searched=False) == (
            main._no_pairs_msg(settings=plain, time_series_searched=False))

    # The clause a production run with per-category k on and no category
    # listing ends on, and a dev run's, which reads only the saved copy
    _NO_LISTING_CLAUSE = (
        "time-series: none bought or added to this run, because per-category k is on and "
        "Kalshi's category listing could not be read (see the WARNING above)")
    _NO_LISTING_DEV_CLAUSE = (
        "time-series: none bought this run, because per-category k is on and a dev run "
        "reads only the saved copy of Kalshi's category listing, which could not be read "
        "(a production run or a backtest fetches and saves it; see the WARNING above)")

    def test_with_per_category_k_on_and_no_listing_the_listing_is_named(self):
        # The filing step (_with_categories) kept no pair, so the message names
        # the missing listing and its WARNING, never the entry rule
        on = dataclasses.replace(live_settings(), **config.CATEGORY_K_FIXED_TOGGLES,
                                 category_k=_run_k_table())
        rule = config.describe_time_series_rule(on.tier_floors, on.spread_band)
        assert main._no_pairs_msg(settings=on, category_listing_read=False) == (
            f"No qualifying pairs found ({self._NO_LISTING_CLAUSE}).")
        assert main._no_pairs_msg(sandbox=True, settings=on, category_listing_read=False) == (
            f"No qualifying pairs found in sandbox ({self._NO_LISTING_DEV_CLAUSE}).")
        # With the listing read, the same settings name the entry rule, as by default
        read = main._no_pairs_msg(settings=on, category_listing_read=True)
        assert read == main._no_pairs_msg(settings=on)
        assert read.endswith(f"{rule}).") and "category listing" not in read
        # A run that did not search for time-series pairs names only that, never the listing
        for sandbox in (True, False):
            skipped = main._no_pairs_msg(sandbox=sandbox, settings=on,
                                         time_series_searched=False)
            assert main._no_pairs_msg(sandbox=sandbox, settings=on, time_series_searched=False,
                                      category_listing_read=False) == skipped
            assert "not searched this run" in skipped and "category listing" not in skipped

    def test_with_per_category_k_off_no_listing_changes_no_message(self):
        # With the mode off the message never names the listing, read or not,
        # whatever clauses the settings add: a missing listing then keeps pairs
        # out only through a set category/tag filter, whose own WARNING says so
        # and which the message names
        plain = LiveSettings(tier_floors=True, spread_band=(0.0, 1.0), interval_discount=0.75,
                             size_cap=0.2)
        for settings in (plain, dataclasses.replace(plain, buy_min_days_to_close=7),
                         dataclasses.replace(plain, exclude_categories=("Economics",))):
            for searched in (True, False):
                for sandbox in (True, False):
                    message = main._no_pairs_msg(sandbox=sandbox, settings=settings,
                                                 time_series_searched=searched)
                    assert main._no_pairs_msg(sandbox=sandbox, settings=settings,
                                              time_series_searched=searched,
                                              category_listing_read=False) == message
                    assert "category listing" not in message


@pytest.fixture
def pinned_config_toggles(monkeypatch, _isolate_live_defaults):
    """
    Pin the seventeen live toggles and save them as this test's live defaults.

    Through conftest's apply_pre_toggle_defaults, the one definition of their
    values, then save_config_live_defaults into the test's own path (requested
    by name, so the save lands after conftest's per-test redirect): a run
    through main.main() starts from those values, and every "(default: X)"
    mark reads the same whatever config.py ships. config.live_settings()
    returns the same toggles, so a run mode handed none reads them too.

    Args:
        monkeypatch (pytest.MonkeyPatch): pytest's per-test patcher.
        _isolate_live_defaults (None): conftest's per-test redirect, set up first.
    """
    apply_pre_toggle_defaults(monkeypatch)
    save_config_live_defaults()


def _save_live_defaults(**changes) -> LiveSettings:
    """
    Save config.py's toggles with these fields replaced as this test's live defaults.

    Args:
        **changes: LiveSettings fields to replace in config.live_settings().

    Returns:
        LiveSettings: The saved defaults as read back (their origin names the file).
    """
    return config.save_live_defaults(dataclasses.replace(live_settings(), **changes),
                                     source="")


def _seed_series_listing(series: dict, fetched_at: datetime | None = None, *,
                         fees: dict | None = None) -> None:
    """
    Seed historical.load_series_categories' cached /series listing (in tmp_path).

    Args:
        series (dict): series ticker -> [category, [tags...]].
        fetched_at (datetime | None): When it was fetched; None means now (fresh).
        fees (dict | None): Keyword-only. series ticker -> the fee multiplier
            listed for it; every other series is listed at the full fee (1).
    """
    stamp = datetime.now(UTC) if fetched_at is None else fetched_at
    historical._SERIES_CATEGORIES_CACHE.parent.mkdir(parents=True, exist_ok=True)
    # A "fees" block too, as the fetch writes it
    historical._SERIES_CATEGORIES_CACHE.write_text(json.dumps(
        {"fetched_at": stamp.isoformat(), "series": series,
         "fees": {t: ["quadratic", (fees or {}).get(t, 1)] for t in series}}))


def _fetch_seeded_series_listing(client) -> tuple[dict, dict]:
    """
    Answer a fetch of Kalshi's /series listing with the listing seeded on disk.

    Stands in for historical._fetch_series_listing, which every production
    run calls right after its market fetch (the listing is fetched on every
    read with a client). It reads the copy _seed_series_listing wrote when the fetch is made, so
    a test may seed its listing after building its client, and the rest of
    the read (saving the copy, reading the fee multipliers from it) runs as
    it does live.

    Args:
        client: The client the run fetches with (unused).

    Returns:
        tuple[dict, dict]: (series ticker -> (category, tags), series ticker ->
            (fee type, multiplier)), as historical._fetch_series_listing returns them.
    """
    cached = json.loads(historical._SERIES_CATEGORIES_CACHE.read_text())
    return (historical._parse_series_categories(cached.get("series")),
            historical._parse_series_fees(cached.get("fees")) or {})


def _main_with(monkeypatch, argv: list, **patches) -> dict:
    """
    Run main.main() with argv up to its dispatch and return what it did.

    _run_dev/_run_prod (unless `patches` supplies them), build_client and
    _setup_logging are recorders. The dict holds "code", "logging_set_up",
    "client_built" and, when a run-mode recorder ran, "settings", "reference",
    "mode", "report" (the run report main() handed a production run, None
    for dev or without --result-file) and "model" (the loaded model main()
    handed the run, None out of model mode).
    """
    seen: dict = {"logging_set_up": False, "client_built": False}

    def record_run(client, args, settings, reference, report=None, model=None):
        seen.update(settings=settings, reference=reference, mode=args.mode, report=report,
                    model=model)
        return EXIT_OK

    def record_client(mode):
        seen["client_built"] = True
        return MagicMock()

    def record_logging(path):
        seen["logging_set_up"] = True

    monkeypatch.setattr(sys, "argv", ["kalshi_betting.main", *argv])
    monkeypatch.setattr(main, "_setup_logging", record_logging)
    monkeypatch.setattr(main, "build_client", record_client)
    monkeypatch.setattr(main, "_run_dev", patches.get("_run_dev", record_run))
    monkeypatch.setattr(main, "_run_prod", patches.get("_run_prod", record_run))
    for name, value in patches.items():
        if name not in ("_run_dev", "_run_prod"):
            monkeypatch.setattr(main, name, value)
    with pytest.raises(SystemExit) as exc_info:
        main.main()
    seen["code"] = exc_info.value.code
    return seen


class TestOrderApiVersionGate:
    """main() exits 2 on any config.ORDER_API_VERSION but "v2", in either
    mode, before the live settings are resolved, logging is configured, a
    client is built or a run mode starts; "v2" reaches the run mode."""

    @pytest.mark.parametrize("mode", ["dev", "prod"])
    @pytest.mark.parametrize("value", ["legacy", "V2", "", None])
    def test_a_non_v2_order_path_exits_2_before_anything_runs(
        self, monkeypatch, capsys, mode, value,
    ):
        monkeypatch.setattr(config, "ORDER_API_VERSION", value)
        seen = _main_with(
            monkeypatch, ["--mode", mode],
            _resolve_live_settings=lambda *a: pytest.fail("resolved settings first"),
        )
        assert seen["code"] == 2
        assert not seen["logging_set_up"] and not seen["client_built"]
        assert "settings" not in seen and "mode" not in seen
        err = capsys.readouterr().err
        assert config.order_api_version_error() in err
        assert repr(value) in err and '"v2"' in err

    def test_the_gate_comes_before_the_result_file_check(self, monkeypatch, capsys, tmp_path):
        # --result-file in dev is itself refused, but the order-path check
        # runs first, and nothing touches the file before it
        path = tmp_path / "result.json"
        path.write_text("an older result", encoding="utf-8")
        monkeypatch.setattr(config, "ORDER_API_VERSION", "legacy")
        seen = _main_with(
            monkeypatch, ["--mode", "dev", "--result-file", str(path)],
            _resolve_live_settings=lambda *a: pytest.fail("resolved settings first"),
        )
        assert seen["code"] == 2
        err = capsys.readouterr().err
        assert config.order_api_version_error() in err
        assert "--result-file is for --mode prod only" not in err
        assert path.read_text(encoding="utf-8") == "an older result"

    @pytest.mark.usefixtures("saved_live_defaults")
    def test_the_shipped_value_reaches_the_run_mode(self, monkeypatch):
        # Saved live defaults too: with none saved, the run exits 2 before
        # its run mode (TestLiveDefaultsRequired)
        assert config.ORDER_API_VERSION == "v2"
        seen = _main_with(monkeypatch, ["--mode", "dev"])
        assert seen["code"] == EXIT_OK and seen["mode"] == "dev"


@pytest.mark.usefixtures("pinned_config_toggles")
class TestLiveSettingsFlags:
    """Each live-toggle flag overrides ONE saved live default for one run, over
    the saved file read at call time; a value LiveSettings refuses is a usage
    error (exit 2) before logging is configured (TS-20) or a client built."""

    @pytest.mark.parametrize("mode", ["dev", "prod"])
    @pytest.mark.parametrize("argv, field, value", [
        (["--no-tier-floors"], "tier_floors", False),
        (["--spread-min", "0.1"], "spread_band", (0.1, 1.0)),
        (["--spread-max", "0.5"], "spread_band", (0.0, 0.5)),
        (["--interval-discount", "0.6"], "interval_discount", 0.6),
        (["--size-cap", "35"], "size_cap", 0.35),
        (["--exclude-category", "Economics"], "exclude_categories", ("Economics",)),
        (["--exclude-category", "Economics", "--exclude-category", " Sports "],
         "exclude_categories", ("Economics", "Sports")),
        (["--exclude-tag", "Oil & Gas"], "exclude_tags", ("Oil & Gas",)),
        (["--rebalance"], "rebalance", True),
        (["--sell-at", "85"], "sell_at", 0.85),
        (["--sell-at", "1"], "sell_at", 0.01),
        (["--sell-at", "100"], "sell_at", 1.0),
    ])
    def test_each_flag_overrides_only_its_own_field(self, monkeypatch, mode, argv, field, value):
        seen = _main_with(monkeypatch, ["--mode", mode, *argv])
        assert seen["code"] == EXIT_OK and seen["mode"] == mode
        settings, reference = seen["settings"], seen["reference"]
        assert reference == live_settings()
        assert getattr(settings, field) == value
        assert getattr(settings, field) != getattr(reference, field)
        for other in config.LIVE_TOGGLE_FIELDS:
            if other != field:
                assert getattr(settings, other) == getattr(reference, other), other

    def test_no_rebalance_turns_a_saved_on_off_for_one_run(self, monkeypatch):
        # The --no- form departs only from defaults saved with it on
        _save_live_defaults(rebalance=True)
        seen = _main_with(monkeypatch, ["--mode", "prod", "--no-rebalance"])
        assert seen["reference"].rebalance is True
        assert seen["settings"].rebalance is False
        assert seen["settings"] == dataclasses.replace(seen["reference"], rebalance=False)
        line = describe_live_settings(seen["settings"], seen["reference"])
        assert "rebalance no (default: yes)" in line and line.count("(default:") == 1
        # No flag keeps the saved value
        assert _main_with(monkeypatch, ["--mode", "prod"])["settings"].rebalance is True

    @pytest.mark.parametrize("mode", ["dev", "prod"])
    @pytest.mark.parametrize("argv, saved, expected", [
        # A level alone, over a saved level and over none
        (["--sell-at", "90"], {"sell_at": 0.85}, {"sell_at": 0.9}),
        (["--sell-at", "90"], {}, {"sell_at": 0.9}),
        # A level keeps the saved minimum; a minimum keeps the saved level
        (["--sell-at", "90"], {"sell_at": 0.85, "sell_min_days": 3},
         {"sell_at": 0.9, "sell_min_days": 3}),
        (["--sell-min-days", "7"], {"sell_at": 0.85, "sell_min_days": 3},
         {"sell_at": 0.85, "sell_min_days": 7}),
        (["--sell-min-days", "7"], {"sell_at": 0.85}, {"sell_at": 0.85, "sell_min_days": 7}),
        # Both given, over nothing saved
        (["--sell-at", "90", "--sell-min-days", "7"], {},
         {"sell_at": 0.9, "sell_min_days": 7}),
        # --no-sell-min-days keeps the level; --no-sell clears both
        (["--no-sell-min-days"], {"sell_at": 0.85, "sell_min_days": 3}, {"sell_at": 0.85}),
        (["--no-sell"], {"sell_at": 0.85, "sell_min_days": 3}, {}),
        (["--no-sell"], {"sell_at": 0.85}, {}),
        (["--no-sell", "--no-sell-min-days"], {"sell_at": 0.85, "sell_min_days": 3}, {}),
        # ... and with nothing saved they change nothing
        (["--no-sell"], {}, {}),
        (["--no-sell-min-days"], {}, {}),
    ])
    def test_the_sell_flags_lay_over_the_saved_level_and_minimum(
        self, monkeypatch, mode, argv, saved, expected,
    ):
        _save_live_defaults(**saved)
        seen = _main_with(monkeypatch, ["--mode", mode, *argv])
        assert seen["code"] == EXIT_OK and seen["mode"] == mode
        settings, reference = seen["settings"], seen["reference"]
        assert (reference.sell_at, reference.sell_min_days) == (
            saved.get("sell_at"), saved.get("sell_min_days"))
        assert (settings.sell_at, settings.sell_min_days) == (
            expected.get("sell_at"), expected.get("sell_min_days"))
        # Nothing but the two sell settings moved
        for other in config.LIVE_TOGGLE_FIELDS:
            if other not in ("sell_at", "sell_min_days"):
                assert getattr(settings, other) == getattr(reference, other), other

    def test_no_sell_turns_a_saved_level_off_for_one_run_and_marks_it(self, monkeypatch):
        _save_live_defaults(sell_at=0.85, sell_min_days=3)
        seen = _main_with(monkeypatch, ["--mode", "prod", "--no-sell"])
        line = describe_live_settings(seen["settings"], seen["reference"])
        assert "sell at off (default: 85% of potential profit)" in line
        assert "min days to maturity any (default: 3)" in line
        assert line.count("(default:") == 2
        # No flag keeps the saved level and minimum
        kept = _main_with(monkeypatch, ["--mode", "prod"])["settings"]
        assert (kept.sell_at, kept.sell_min_days) == (0.85, 3)

    @pytest.mark.parametrize("argv, saved, words", [
        # A minimum needs a level: none saved, none given, or --no-sell clearing it
        (["--sell-min-days", "3"], {}, ["--sell-min-days", "sell_min_days needs a sell level"]),
        (["--no-sell", "--sell-min-days", "3"], {"sell_at": 0.85},
         ["--no-sell", "--sell-min-days", "sell_min_days needs a sell level"]),
        # A level off the whole-percent range or grid
        (["--sell-at", "0"], {}, ["--sell-at", "sell_at", "(0, 1]"]),
        (["--sell-at", "101"], {}, ["--sell-at", "sell_at", "(0, 1]"]),
        (["--sell-at", "-5"], {}, ["--sell-at", "sell_at", "(0, 1]"]),
        # A minimum under one day
        (["--sell-at", "85", "--sell-min-days", "0"], {},
         ["--sell-at", "--sell-min-days", "sell_min_days must be a whole number of days"]),
        (["--sell-min-days", "-2"], {"sell_at": 0.85},
         ["--sell-min-days", "sell_min_days must be a whole number of days"]),
    ])
    def test_a_sell_flag_the_settings_refuse_is_a_usage_error(
        self, monkeypatch, capsys, argv, saved, words,
    ):
        _save_live_defaults(**saved)
        seen = _main_with(monkeypatch, ["--mode", "prod", *argv])
        assert seen["code"] == 2
        # Refused before logging, the client and either run mode
        assert not seen["logging_set_up"] and not seen["client_built"]
        assert "settings" not in seen
        err = capsys.readouterr().err
        for word in words:
            assert word in err, (word, err)

    def test_a_sell_level_flag_names_its_own_unit(self, monkeypatch, capsys):
        seen = _main_with(monkeypatch, ["--mode", "prod", "--sell-at", "0"])
        assert seen["code"] == 2
        err = capsys.readouterr().err
        assert "--sell-at takes a whole percent, a multiple of 1 from 1 to 100, read as " \
            "that percent / 100" in err, err
        # The cap flags' note (a multiple of 5) is not borrowed for it
        assert f"a multiple of {self._STEP}" not in err, err
        # ... and the minimum of days, which is no percent, says nothing about one
        _save_live_defaults(sell_at=0.85)
        seen = _main_with(monkeypatch, ["--mode", "prod", "--sell-min-days", "0"])
        assert seen["code"] == 2
        assert "whole percent" not in capsys.readouterr().err

    @pytest.mark.parametrize("argv", [
        ["--sell-at", "12.5"], ["--sell-at", "half"], ["--sell-at", "0.85"],
        ["--sell-min-days", "1.5"], ["--sell-min-days", "soon"],
    ])
    def test_a_fractional_or_non_numeric_sell_value_is_a_usage_error(
        self, monkeypatch, capsys, argv,
    ):
        # argparse's own int check: a whole percent and a whole number of days only
        seen = _main_with(monkeypatch, ["--mode", "prod", *argv])
        assert seen["code"] == 2
        assert not seen["logging_set_up"] and not seen["client_built"]
        assert "invalid int value" in capsys.readouterr().err

    @pytest.mark.parametrize("argv, words", [
        (["--sell-at", "85", "--no-sell"], ["--no-sell", "--sell-at"]),
        (["--sell-min-days", "3", "--no-sell-min-days"],
         ["--no-sell-min-days", "--sell-min-days"]),
    ])
    def test_a_sell_setting_and_its_off_twin_are_mutually_exclusive(
        self, monkeypatch, capsys, argv, words,
    ):
        seen = _main_with(monkeypatch, ["--mode", "prod", *argv])
        assert seen["code"] == 2
        assert not seen["logging_set_up"] and not seen["client_built"]
        err = capsys.readouterr().err
        assert "not allowed with argument" in err, err
        for word in words:
            assert word in err, (word, err)

    @pytest.mark.parametrize("mode", ["dev", "prod"])
    @pytest.mark.parametrize("argv, saved, expected", [
        # The switch alone, over nothing saved and over a saved on
        (["--rebalance"], {}, {"rebalance": True}),
        (["--rebalance"], {"rebalance": True}, {"rebalance": True}),
        # The switch keeps a saved minimum; a minimum keeps the saved switch
        (["--rebalance"], {"rebalance": True, "min_price_move": 0.25},
         {"rebalance": True, "min_price_move": 0.25}),
        (["--min-price-move", "10"], {"rebalance": True},
         {"rebalance": True, "min_price_move": 0.10}),
        (["--min-price-move", "10"], {"rebalance": True, "min_price_move": 0.25},
         {"rebalance": True, "min_price_move": 0.10}),
        # Both given, over nothing saved; whole cents read as dollars
        (["--rebalance", "--min-price-move", "10"], {},
         {"rebalance": True, "min_price_move": 0.10}),
        (["--rebalance", "--min-price-move", "5"], {},
         {"rebalance": True, "min_price_move": 0.05}),
        (["--rebalance", "--min-price-move", "15"], {},
         {"rebalance": True, "min_price_move": 0.15}),
        (["--rebalance", "--min-price-move", "100"], {},
         {"rebalance": True, "min_price_move": 1.0}),
        # --no-min-price-move keeps the switch; --no-rebalance clears both
        (["--no-min-price-move"], {"rebalance": True, "min_price_move": 0.25},
         {"rebalance": True}),
        (["--no-rebalance"], {"rebalance": True, "min_price_move": 0.25}, {}),
        (["--no-rebalance"], {"rebalance": True}, {}),
        (["--no-rebalance", "--no-min-price-move"],
         {"rebalance": True, "min_price_move": 0.25}, {}),
        # ... and with nothing saved they change nothing
        (["--no-rebalance"], {}, {}),
        (["--no-min-price-move"], {}, {}),
    ])
    def test_the_rebalance_flags_lay_over_the_saved_switch_and_minimum(
        self, monkeypatch, mode, argv, saved, expected,
    ):
        _save_live_defaults(**saved)
        seen = _main_with(monkeypatch, ["--mode", mode, *argv])
        assert seen["code"] == EXIT_OK and seen["mode"] == mode
        settings, reference = seen["settings"], seen["reference"]
        assert (reference.rebalance, reference.min_price_move) == (
            saved.get("rebalance", False), saved.get("min_price_move"))
        assert (settings.rebalance, settings.min_price_move) == (
            expected.get("rebalance", False), expected.get("min_price_move"))
        # Nothing but the two rebalance settings moved
        for other in config.LIVE_TOGGLE_FIELDS:
            if other not in ("rebalance", "min_price_move"):
                assert getattr(settings, other) == getattr(reference, other), other

    def test_no_rebalance_clears_a_saved_minimum_for_one_run_and_marks_both(self, monkeypatch):
        _save_live_defaults(rebalance=True, min_price_move=0.10)
        seen = _main_with(monkeypatch, ["--mode", "prod", "--no-rebalance"])
        assert seen["settings"] == dataclasses.replace(
            seen["reference"], rebalance=False, min_price_move=None)
        line = describe_live_settings(seen["settings"], seen["reference"])
        assert "rebalance no (default: yes)" in line
        assert "min price movement any (default: 10c)" in line
        assert line.count("(default:") == 2
        # No flag keeps the saved switch and minimum
        kept = _main_with(monkeypatch, ["--mode", "prod"])["settings"]
        assert (kept.rebalance, kept.min_price_move) == (True, 0.10)

    @pytest.mark.parametrize("argv, saved, words", [
        # A minimum needs rebalancing on: none saved, none given, or
        # --no-rebalance turning it off
        (["--min-price-move", "10"], {},
         ["(--min-price-move):", "min_price_move needs rebalance on"]),
        (["--no-rebalance", "--min-price-move", "10"], {"rebalance": True},
         ["(--rebalance/--no-rebalance, --min-price-move):",
          "min_price_move needs rebalance on"]),
        (["--no-rebalance", "--min-price-move", "10"],
         {"rebalance": True, "min_price_move": 0.25},
         ["min_price_move needs rebalance on"]),
        # A minimum off the 5c grid, or outside 5c to $1
        (["--rebalance", "--min-price-move", "7"], {},
         ["--min-price-move", "min_price_move must be a multiple of 5c from 5c to $1"]),
        (["--rebalance", "--min-price-move", "0"], {},
         ["--min-price-move", "min_price_move must be a multiple of 5c from 5c to $1"]),
        (["--rebalance", "--min-price-move", "105"], {},
         ["--min-price-move", "min_price_move must be a multiple of 5c from 5c to $1"]),
        (["--min-price-move", "-5"], {"rebalance": True},
         ["--min-price-move", "min_price_move must be a multiple of 5c from 5c to $1"]),
        (["--min-price-move", "1"], {"rebalance": True},
         ["--min-price-move", "min_price_move must be a multiple of 5c from 5c to $1"]),
    ])
    def test_a_rebalance_flag_the_settings_refuse_is_a_usage_error(
        self, monkeypatch, capsys, argv, saved, words,
    ):
        _save_live_defaults(**saved)
        seen = _main_with(monkeypatch, ["--mode", "prod", *argv])
        assert seen["code"] == 2
        # Refused before logging, the client and either run mode
        assert not seen["logging_set_up"] and not seen["client_built"]
        assert "settings" not in seen
        err = capsys.readouterr().err
        for word in words:
            assert word in err, (word, err)

    def test_a_minimum_move_flag_names_its_own_unit(self, monkeypatch, capsys):
        seen = _main_with(monkeypatch, ["--mode", "prod", "--rebalance",
                                        "--min-price-move", "7"])
        assert seen["code"] == 2
        err = " ".join(capsys.readouterr().err.split())
        step = config.PRICE_MOVE_STEP_CENTS
        assert (f"(--min-price-move takes whole cents, a multiple of {step} from {step} to "
                "100, read as that many cents / 100 dollars)") in err, err
        # Not the percent note the cap and sell-level flags carry
        assert "whole percent" not in err, err
        # Given only the switch, which takes no number, a refused run says nothing about cents
        _save_live_defaults(rebalance=True, min_price_move=0.25)
        seen = _main_with(monkeypatch, ["--mode", "prod", "--no-rebalance",
                                        "--spread-max", "0"])
        assert seen["code"] == 2
        assert "whole cents" not in capsys.readouterr().err

    @pytest.mark.parametrize("argv", [
        ["--min-price-move", "12.5"], ["--min-price-move", "0.1"], ["--min-price-move", "ten"],
        ["--min-price-move", "10c"],
    ])
    def test_a_fractional_or_non_numeric_minimum_move_is_a_usage_error(
        self, monkeypatch, capsys, argv,
    ):
        # Whole cents only (argparse's int check): a dollar figure like 0.1 is
        # refused, never read as a tenth of a cent
        _save_live_defaults(rebalance=True)
        seen = _main_with(monkeypatch, ["--mode", "prod", *argv])
        assert seen["code"] == 2
        assert not seen["logging_set_up"] and not seen["client_built"]
        assert "invalid int value" in capsys.readouterr().err

    def test_a_minimum_move_and_its_off_twin_are_mutually_exclusive(self, monkeypatch, capsys):
        _save_live_defaults(rebalance=True)
        seen = _main_with(monkeypatch, ["--mode", "prod", "--min-price-move", "10",
                                        "--no-min-price-move"])
        assert seen["code"] == 2
        assert not seen["logging_set_up"] and not seen["client_built"]
        err = capsys.readouterr().err
        assert "not allowed with argument" in err, err
        assert "--min-price-move" in err and "--no-min-price-move" in err

    @pytest.mark.parametrize("mode", ["dev", "prod"])
    @pytest.mark.parametrize("argv, saved, expected", [
        # Given alone over saved rebalancing, and with the switch given too
        (["--rebalance-min-days-to-maturity", "7"], {"rebalance": True}, 7),
        (["--rebalance-min-days-to-maturity", "1"], {"rebalance": True}, 1),
        (["--rebalance", "--rebalance-min-days-to-maturity", "7"], {}, 7),
        # A given number replaces a saved one; 0 is "always", the same as none
        (["--rebalance-min-days-to-maturity", "1"],
         {"rebalance": True, "rebalance_min_days_to_maturity": 7}, 1),
        (["--rebalance-min-days-to-maturity", "0"],
         {"rebalance": True, "rebalance_min_days_to_maturity": 7}, None),
        (["--no-rebalance-min-days-to-maturity"],
         {"rebalance": True, "rebalance_min_days_to_maturity": 7}, None),
        # No flag, or only the switch, keeps a saved number; --no-rebalance clears it
        ([], {"rebalance": True, "rebalance_min_days_to_maturity": 1}, 1),
        (["--rebalance"], {"rebalance": True, "rebalance_min_days_to_maturity": 7}, 7),
        (["--no-rebalance"], {"rebalance": True, "rebalance_min_days_to_maturity": 7}, None),
        # ... and with nothing saved they change nothing
        (["--no-rebalance-min-days-to-maturity"], {}, None),
        (["--no-rebalance"], {}, None),
        # The minimum price move is a separate setting that stays as it was
        (["--rebalance-min-days-to-maturity", "7"],
         {"rebalance": True, "min_price_move": 0.25}, 7),
        (["--no-rebalance-min-days-to-maturity"],
         {"rebalance": True, "min_price_move": 0.25, "rebalance_min_days_to_maturity": 1}, None),
    ])
    def test_the_days_to_maturity_flags_lay_over_the_saved_days(
        self, monkeypatch, mode, argv, saved, expected,
    ):
        _save_live_defaults(**saved)
        seen = _main_with(monkeypatch, ["--mode", mode, *argv])
        assert seen["code"] == EXIT_OK and seen["mode"] == mode
        settings, reference = seen["settings"], seen["reference"]
        assert reference.rebalance_min_days_to_maturity == saved.get(
            "rebalance_min_days_to_maturity")
        assert settings.rebalance_min_days_to_maturity == expected
        assert settings.rebalance_min_days_to_maturity is None or (
            type(settings.rebalance_min_days_to_maturity) is int)
        # Nothing but the days moved, bar a rebalance switch given in argv
        # (--no-rebalance clears the minimum price move with it)
        for other in config.LIVE_TOGGLE_FIELDS:
            if other == "rebalance_min_days_to_maturity" or (
                    ("--rebalance" in argv or "--no-rebalance" in argv)
                    and other == "rebalance") or (
                    "--no-rebalance" in argv and other == "min_price_move"):
                continue
            assert getattr(settings, other) == getattr(reference, other), other

    def test_no_rebalance_clears_a_saved_days_to_maturity_and_marks_all_three(
        self, monkeypatch,
    ):
        _save_live_defaults(rebalance=True, min_price_move=0.10,
                            rebalance_min_days_to_maturity=7)
        seen = _main_with(monkeypatch, ["--mode", "prod", "--no-rebalance"])
        assert seen["settings"] == dataclasses.replace(
            seen["reference"], rebalance=False, min_price_move=None,
            rebalance_min_days_to_maturity=None)
        line = describe_live_settings(seen["settings"], seen["reference"])
        assert "rebalance no (default: yes)" in line
        assert "min price movement any (default: 10c)" in line
        assert "rebalance until maturity (default: 7 days before maturity)" in line
        assert line.count("(default:") == 3
        # No flag keeps all three
        kept = _main_with(monkeypatch, ["--mode", "prod"])["settings"]
        assert (kept.rebalance, kept.min_price_move, kept.rebalance_min_days_to_maturity) == (
            True, 0.10, 7)

    @pytest.mark.parametrize("argv, saved, words", [
        # Not 0, 1 or 7
        (["--rebalance-min-days-to-maturity", "2"], {"rebalance": True},
         ["(--rebalance-min-days-to-maturity):",
          "rebalance_min_days_to_maturity must be 0, 1 or 7, got 2"]),
        (["--rebalance-min-days-to-maturity", "30"], {"rebalance": True},
         ["rebalance_min_days_to_maturity must be 0, 1 or 7, got 30"]),
        (["--rebalance-min-days-to-maturity", "-1"], {"rebalance": True},
         ["rebalance_min_days_to_maturity must be 0, 1 or 7, got -1"]),
        # Days need rebalancing on: none saved, none given, or --no-rebalance
        (["--rebalance-min-days-to-maturity", "7"], {},
         ["(--rebalance-min-days-to-maturity):",
          "rebalance_min_days_to_maturity needs rebalance on"]),
        (["--no-rebalance", "--rebalance-min-days-to-maturity", "7"], {"rebalance": True},
         ["(--rebalance/--no-rebalance, --rebalance-min-days-to-maturity):",
          "rebalance_min_days_to_maturity needs rebalance on"]),
    ])
    def test_a_days_to_maturity_flag_the_settings_refuse_is_a_usage_error(
        self, monkeypatch, capsys, argv, saved, words,
    ):
        _save_live_defaults(**saved)
        seen = _main_with(monkeypatch, ["--mode", "prod", *argv])
        assert seen["code"] == 2
        # Refused before logging, the client and either run mode
        assert not seen["logging_set_up"] and not seen["client_built"]
        assert "settings" not in seen
        err = capsys.readouterr().err
        for word in words:
            assert word in err, (word, err)

    @pytest.mark.parametrize("argv", [
        ["--rebalance-min-days-to-maturity", "1.5"], ["--rebalance-min-days-to-maturity", "soon"],
        ["--rebalance-min-days-to-maturity", "7d"],
    ])
    def test_a_fractional_or_non_numeric_days_value_is_a_usage_error(
        self, monkeypatch, capsys, argv,
    ):
        _save_live_defaults(rebalance=True)
        seen = _main_with(monkeypatch, ["--mode", "prod", *argv])
        assert seen["code"] == 2
        assert not seen["logging_set_up"] and not seen["client_built"]
        assert "invalid int value" in capsys.readouterr().err

    def test_a_days_to_maturity_and_its_off_twin_are_mutually_exclusive(
        self, monkeypatch, capsys,
    ):
        _save_live_defaults(rebalance=True)
        seen = _main_with(monkeypatch, ["--mode", "prod", "--rebalance-min-days-to-maturity",
                                        "7", "--no-rebalance-min-days-to-maturity"])
        assert seen["code"] == 2
        assert not seen["logging_set_up"] and not seen["client_built"]
        err = capsys.readouterr().err
        assert "not allowed with argument" in err, err
        assert "--rebalance-min-days-to-maturity" in err
        assert "--no-rebalance-min-days-to-maturity" in err

    @pytest.mark.parametrize("mode", ["dev", "prod"])
    @pytest.mark.parametrize("argv, saved, expected", [
        # Given over saved off and over saved days; 0 is off, like the twin flag
        (["--buy-min-days-to-close", "3"], None, 3),
        (["--buy-min-days-to-close", "7"], None, 7),
        (["--buy-min-days-to-close", "14"], 7, 14),
        (["--buy-min-days-to-close", "0"], 7, None),
        (["--no-buy-min-days-to-close"], 14, None),
        (["--no-buy-min-days-to-close"], None, None),
        # No flag keeps the saved value, and so do the rebalance and sell switches
        ([], 3, 3),
        ([], None, None),
        (["--no-rebalance", "--no-sell"], 14, 14),
    ])
    def test_the_skip_if_closing_flags_lay_over_the_saved_days(
        self, monkeypatch, mode, argv, saved, expected,
    ):
        _save_live_defaults(buy_min_days_to_close=saved)
        seen = _main_with(monkeypatch, ["--mode", mode, *argv])
        assert seen["code"] == EXIT_OK and seen["mode"] == mode
        settings, reference = seen["settings"], seen["reference"]
        assert reference.buy_min_days_to_close == saved
        assert settings.buy_min_days_to_close == expected
        assert settings.buy_min_days_to_close is None or (
            type(settings.buy_min_days_to_close) is int)
        # Nothing else moved (the saved defaults neither rebalance nor sell)
        for other in config.LIVE_TOGGLE_FIELDS:
            if other != "buy_min_days_to_close":
                assert getattr(settings, other) == getattr(reference, other), other

    def test_a_saved_file_without_the_setting_runs_at_seven_days_unless_a_flag_says(
        self, monkeypatch,
    ):
        # A file saved before "Skip if closing within" existed has no key for
        # it: a run reads 7 days, and a flag still moves it, marked against 7
        saved = _save_live_defaults()
        record = json.loads(config.LIVE_DEFAULTS_FILE.read_text(encoding="utf-8"))
        del record["settings"]["buy_min_days_to_close"]
        config.LIVE_DEFAULTS_FILE.write_text(json.dumps(record), encoding="utf-8")
        kept = _main_with(monkeypatch, ["--mode", "prod"])
        assert kept["reference"] == dataclasses.replace(saved, buy_min_days_to_close=7)
        assert kept["settings"] == kept["reference"]
        seen = _main_with(monkeypatch, ["--mode", "prod", "--no-buy-min-days-to-close"])
        assert seen["reference"].buy_min_days_to_close == 7
        assert seen["settings"].buy_min_days_to_close is None
        line = describe_live_settings(seen["settings"], seen["reference"])
        assert line.endswith("skip if closing within off (default: 7 days) | per-category k off "
                             "| model off | pair choice Widest gap | K by days off")
        assert line.count("(default:") == 1

    @pytest.mark.parametrize("value", ["5", "1", "2", "21", "-7", "100"])
    def test_a_skip_if_closing_value_off_the_menu_is_a_usage_error(
        self, monkeypatch, capsys, value,
    ):
        seen = _main_with(monkeypatch, ["--mode", "prod", "--buy-min-days-to-close", value])
        assert seen["code"] == 2
        # Refused before logging, the client and either run mode
        assert not seen["logging_set_up"] and not seen["client_built"]
        assert "settings" not in seen
        err = capsys.readouterr().err
        assert "(--buy-min-days-to-close):" in err, err
        assert (f"buy_min_days_to_close must be 3, 7 or 14 days, or 0 for off, "
                f"got {value}") in err, err

    @pytest.mark.parametrize("value", ["7.0", "1.5", "week", "7d"])
    def test_a_fractional_or_non_numeric_skip_value_is_a_usage_error(
        self, monkeypatch, capsys, value,
    ):
        seen = _main_with(monkeypatch, ["--mode", "prod", "--buy-min-days-to-close", value])
        assert seen["code"] == 2
        assert not seen["logging_set_up"] and not seen["client_built"]
        assert "invalid int value" in capsys.readouterr().err

    def test_the_skip_if_closing_flag_and_its_off_twin_are_mutually_exclusive(
        self, monkeypatch, capsys,
    ):
        seen = _main_with(monkeypatch, ["--mode", "prod", "--buy-min-days-to-close", "7",
                                        "--no-buy-min-days-to-close"])
        assert seen["code"] == 2
        assert not seen["logging_set_up"] and not seen["client_built"]
        err = capsys.readouterr().err
        assert "not allowed with argument" in err, err
        assert "--buy-min-days-to-close" in err and "--no-buy-min-days-to-close" in err

    @pytest.mark.parametrize("mode", ["dev", "prod"])
    def test_a_table_is_laid_over_defaults_that_can_hold_one(self, monkeypatch, mode):
        # The pinned toggles hold every toggle a table fixes but the tier floors
        saved = _save_live_defaults(tier_floors=False)
        table = make_k_table(0.7, categories=("Economics", "Politics"))
        for argv in ([f"--category-k={config.k_table_text(table)}"],
                     ["--category-k", config.k_table_text(table)]):
            seen = _main_with(monkeypatch, ["--mode", mode, *argv])
            assert seen["code"] == EXIT_OK and seen["mode"] == mode
            assert seen["reference"] == saved and saved.category_k is None
            assert seen["settings"] == dataclasses.replace(saved, category_k=table)

    def test_no_category_k_turns_a_saved_table_off_and_keeps_the_rest(self, monkeypatch):
        saved = _save_live_defaults(tier_floors=False, rebalance=True,
                                    category_k=make_k_table())
        assert saved.category_k == make_k_table()
        seen = _main_with(monkeypatch, ["--mode", "prod", "--no-category-k"])
        assert seen["code"] == EXIT_OK and seen["reference"] == saved
        assert seen["settings"] == dataclasses.replace(saved, category_k=None)
        # Only its own row is marked, and k is no longer noted unused: with the
        # table off, every pair is sized and trimmed at the run's k again
        line = describe_live_settings(seen["settings"], seen["reference"])
        assert line.endswith(f"| per-category k off (default: on (table "
                             f"{saved.category_k.digest}, 1 category, k 0.80-0.80)) "
                             "| model off | pair choice Widest gap | K by days off")
        assert line.count("(default:") == 1 and "unused" not in line
        # ... while the saved defaults, table on, note it
        assert f"| k {saved.interval_discount:g} (unused: per-category k on) |" in (
            describe_live_settings(saved))

    # Each table text the one strict reader refuses, and the words of its refusal
    _REFUSED_TABLES = [
        ("a-key-given-twice", lambda: config.k_table_text(make_k_table()).replace(
            '"format":', '"format":"k-table-v1","format":', 1),
         "the key 'format' is given twice"),
        ("nan", lambda: config.k_table_text(make_k_table()).replace('"k":0.8', '"k":NaN', 1),
         "NaN is not a number a k table may hold"),
        ("deep-nesting", lambda: "[" * 10_000 + "]" * 10_000, "nested too deeply"),
        ("a-list-for-the-table", lambda: "[]", "a k table must be an object, got a list"),
        ("a-missing-key", lambda: json.dumps({
            key: value for key, value in config.k_table_to_json(make_k_table()).items()
            if key != "bands"}), 'the k table lacks "bands"'),
    ]

    @pytest.mark.parametrize("label, make, words", _REFUSED_TABLES,
                             ids=[label for label, _, _ in _REFUSED_TABLES])
    def test_a_table_the_strict_reader_refuses_is_a_usage_error(
        self, monkeypatch, capsys, label, make, words,
    ):
        _save_live_defaults(tier_floors=False)
        seen = _main_with(monkeypatch, ["--mode", "prod", f"--category-k={make()}"])
        assert seen["code"] == 2
        # Refused before logging, the client and either run mode: no market
        # data is read
        assert not seen["logging_set_up"] and not seen["client_built"]
        assert "settings" not in seen
        err = capsys.readouterr().err
        assert "error: --category-k: " in err and words in err, err

    def test_the_table_flag_and_its_off_twin_are_mutually_exclusive(self, monkeypatch, capsys):
        _save_live_defaults(tier_floors=False)
        seen = _main_with(monkeypatch, [
            "--mode", "prod", f"--category-k={config.k_table_text(make_k_table())}",
            "--no-category-k"])
        assert seen["code"] == 2
        assert not seen["logging_set_up"] and not seen["client_built"]
        err = capsys.readouterr().err
        assert "not allowed with argument" in err, err
        assert "--category-k" in err and "--no-category-k" in err

    @pytest.mark.parametrize("changes, wrong", [
        # A band of 0-0.5 saved: the table needs 0-1, and the message names it
        ({"tier_floors": False, "spread_band": (0.0, 0.5)}, "got spread_band (0.0, 0.5)"),
        # The pinned tier floors on beside it: each wrong field is named
        ({"spread_band": (0.0, 0.5)}, "got tier_floors True, spread_band (0.0, 0.5)"),
        ({"tier_floors": False, "rebalance": True, "min_price_move": 0.1},
         "got min_price_move 0.1"),
        ({"tier_floors": False, "sell_at": 0.85, "sell_min_days": 3},
         "got sell_at 0.85, sell_min_days 3"),
    ])
    def test_a_table_over_defaults_that_break_its_fixed_toggles_is_refused(
        self, monkeypatch, capsys, changes, wrong,
    ):
        _save_live_defaults(**changes)
        seen = _main_with(monkeypatch, [
            "--mode", "prod", f"--category-k={config.k_table_text(make_k_table())}"])
        assert seen["code"] == 2
        assert not seen["logging_set_up"] and not seen["client_built"]
        err = capsys.readouterr().err
        assert "invalid live setting for this run (--category-k): per-category k needs " in err
        assert wrong in err, err
        # The flags that would fix them lift the refusal: all of them at once
        seen = _main_with(monkeypatch, [
            "--mode", "prod", f"--category-k={config.k_table_text(make_k_table())}",
            "--no-tier-floors", "--spread-min", "0", "--spread-max", "1", "--no-min-price-move",
            "--no-sell", "--no-exclude-category", "--no-exclude-tag",
            "--no-buy-min-days-to-close"])
        assert seen["code"] == EXIT_OK
        assert seen["settings"].category_k == make_k_table()

    def test_no_flag_hands_the_run_the_saved_defaults_themselves(self, monkeypatch):
        # The scheduler's exact argv (tests/test_scheduler.py pins it)
        seen = _main_with(monkeypatch, ["--mode", "prod"])
        assert seen["settings"] == seen["reference"] == config.read_saved_live_defaults()
        # ... which the fixture saved from the pinned constants
        assert seen["reference"] == live_settings()
        assert seen["settings"].origin == seen["reference"].origin
        assert seen["reference"].origin.startswith("live_defaults.json, saved ")

    def test_a_flag_equal_to_the_saved_default_departs_nothing(self, monkeypatch):
        saved = config.read_saved_live_defaults()
        seen = _main_with(monkeypatch, [
            "--mode", "prod", "--tier-floors" if saved.tier_floors else "--no-tier-floors",
            "--interval-discount", repr(saved.interval_discount),
            "--size-cap", str(round(saved.size_cap * 100)),
        ])
        assert seen["settings"] == seen["reference"]

    def test_one_band_flag_keeps_the_saved_other_bound(self, monkeypatch):
        # Read at call time from the saved file, never bound at import
        _save_live_defaults(spread_band=(0.1, 0.8))
        assert _main_with(monkeypatch, ["--spread-max", "0.5"])["settings"].spread_band == (0.1, 0.5)
        assert _main_with(monkeypatch, ["--spread-min", "0.2"])["settings"].spread_band == (0.2, 0.8)
        # 0 is a value, not "not given": it lowers the saved floor to 0
        assert _main_with(monkeypatch, ["--spread-min", "0"])["settings"].spread_band == (0.0, 0.8)
        both = _main_with(monkeypatch, ["--spread-min", "0.05", "--spread-max", "0.9"])
        assert both["settings"].spread_band == (0.05, 0.9)
        assert both["reference"].spread_band == (0.1, 0.8)

    # The unit note on a cap flag's usage error: the flag takes a whole percent
    _STEP = f"{config.SIZE_CAP_STEP * 100:g}"
    _PERCENT = f"a whole percent, a multiple of {_STEP} from {_STEP} to 100"

    @pytest.mark.parametrize("argv, words, percent", [
        (["--size-cap", "37"],
         ["--size-cap", "size_cap", f"multiple of {config.SIZE_CAP_STEP:.0%}"], True),
        # 0 is a value, not "not given": refused, never silently the saved one
        (["--size-cap", "0"], ["--size-cap", "size_cap", "(0, 1]"], True),
        (["--size-cap", "150"], ["--size-cap", "size_cap", "(0, 1]"], True),
        (["--size-cap", "105"], ["--size-cap", "size_cap", "(0, 1]"], True),
        (["--interval-discount", "0"], ["--interval-discount", "interval_discount"], False),
        (["--interval-discount", "1.5"], ["--interval-discount", "interval_discount"], False),
        (["--spread-min", "0.6", "--spread-max", "0.5"], ["--spread-min", "--spread-max",
                                                          "spread_band"], False),
        (["--spread-max", "0"], ["--spread-max", "spread_band"], False),
        # An empty name would match nothing: refused, never "any"
        (["--exclude-category", ""], ["--exclude-category", "exclude_categories"], False),
        (["--exclude-tag", "Soccer", "--exclude-tag", "  "], ["--exclude-tag", "exclude_tags"], False),
        # "none" and "any" are the switches, not names: each would print like no
        # filter (config._names)
        (["--exclude-category", "none"],
         ["--exclude-category", "exclude_categories", "--no-exclude-category on main.py"],
         False),
        (["--exclude-category", "Any"],
         ["--exclude-category", "exclude_categories", "--no-exclude-category on main.py"],
         False),
        (["--exclude-tag", "ANY"], ["--exclude-tag", "exclude_tags", "--no-exclude-tag on main.py"],
         False),
        # The error names exactly the flags given, --no-tier-floors and --any-* included
        (["--no-tier-floors", "--spread-max", "0"],
         ["invalid live setting for this run (--tier-floors/--no-tier-floors, "
          "--spread-max):", "spread_band"], False),
        (["--no-exclude-category", "--spread-max", "0"],
         ["invalid live setting for this run (--spread-max, --no-exclude-category):"], False),
    ])
    def test_an_invalid_flag_is_a_usage_error_before_anything_runs(
        self, monkeypatch, capsys, argv, words, percent,
    ):
        seen = _main_with(monkeypatch, ["--mode", "prod", *argv])
        assert seen["code"] == 2
        # Refused before logging (TS-20), the client and either run mode
        assert not seen["logging_set_up"] and not seen["client_built"]
        assert "settings" not in seen
        err = capsys.readouterr().err
        for word in words:
            assert word in err, (word, err)
        # Only a cap flag's error names the percent unit its value was read in
        if percent:
            assert f"{argv[0]} takes {self._PERCENT}, read as that percent / 100" in err, err
        else:
            assert "whole percent" not in err, err

    @pytest.mark.parametrize("field, flag, label", [
        ("exclude_categories", "--no-exclude-category", "exclude categories none"),
        ("exclude_tags", "--no-exclude-tag", "exclude tags none"),
    ])
    def test_a_clearing_flag_clears_the_saved_filter_for_one_run(
        self, monkeypatch, field, flag, label,
    ):
        _save_live_defaults(**{field: ("Sports",)})
        seen = _main_with(monkeypatch, ["--mode", "prod", flag])
        assert getattr(seen["reference"], field) == ("Sports",)
        assert getattr(seen["settings"], field) is None
        line = describe_live_settings(seen["settings"], seen["reference"])
        assert f"{label} (default: Sports)" in line and line.count("(default:") == 1
        # No flag keeps the saved filter
        seen = _main_with(monkeypatch, ["--mode", "prod"])
        assert getattr(seen["settings"], field) == ("Sports",)

    @pytest.mark.parametrize("argv, words", [
        (["--exclude-category", "Sports", "--no-exclude-category"],
         ["--no-exclude-category", "--exclude-category"]),
        (["--no-exclude-tag", "--exclude-tag", "Soccer"], ["--exclude-tag", "--no-exclude-tag"]),
    ])
    def test_a_filter_and_its_clearing_twin_are_mutually_exclusive(
        self, monkeypatch, capsys, argv, words,
    ):
        seen = _main_with(monkeypatch, ["--mode", "prod", *argv])
        assert seen["code"] == 2
        assert not seen["logging_set_up"] and not seen["client_built"]
        err = capsys.readouterr().err
        assert "not allowed with argument" in err, err
        for word in words:
            assert word in err, (word, err)

    @pytest.mark.parametrize("mode", ["dev", "prod"])
    def test_an_exclude_tag_flag_can_be_tied_to_a_category(self, monkeypatch, mode):
        seen = _main_with(monkeypatch, [
            "--mode", mode, "--exclude-category", "Economics", "--exclude-category", "Politics",
            "--exclude-tag", "Sports · Basketball", "--exclude-tag", "sports · Pro Football"])
        assert seen["code"] == EXIT_OK
        assert seen["settings"].exclude_categories == ("Economics", "Politics")
        assert seen["settings"].exclude_tags == ("Sports · Basketball", "sports · Pro Football")
        keeps = config.trade_filter(seen["settings"])
        assert keeps("Sports", "Soccer") and keeps("World", "General")
        assert keeps("World", "Basketball")
        assert not keeps("Sports", "Basketball") and not keeps("SPORTS", "pro football")
        assert not keeps("Politics", "Basketball") and not keeps("Economics", "Fed")

    @pytest.mark.parametrize("mode", ["dev", "prod"])
    def test_a_tied_tag_needs_no_category_flag(self, monkeypatch, mode):
        # Nothing excluded: a tied tag leaves out its own category's tag, every other trades
        seen = _main_with(monkeypatch, ["--mode", mode, "--exclude-tag", "Sports · Basketball"])
        assert seen["code"] == EXIT_OK
        keeps = config.trade_filter(seen["settings"])
        assert not keeps("Sports", "Basketball") and keeps("Economics", "Fed")
        assert keeps("Sports", "Soccer") and keeps("Politics", "Basketball")

    @pytest.mark.parametrize("mode", ["dev", "prod"])
    @pytest.mark.parametrize("argv, words", [
        # A blank half is never read as a plain tag
        (["--exclude-tag", "Sports · "], ["exclude_tags: 'Sports ·' must read 'Category · Tag'"]),
        (["--exclude-tag", " · Basketball"], ["must read 'Category · Tag'"]),
        # "any" as a tag half names no tag
        (["--exclude-tag", "Sports · Any"],
         ["(--exclude-tag):", "exclude_tags: 'Sports · Any' names no tag; to exclude every "
          "tag of 'Sports', exclude the category"]),
    ])
    def test_a_tied_tag_with_no_tag_is_a_usage_error(
        self, monkeypatch, capsys, mode, argv, words,
    ):
        seen = _main_with(monkeypatch, ["--mode", mode, *argv])
        assert seen["code"] == 2
        # Refused before logging, the client and either run mode
        assert not seen["logging_set_up"] and not seen["client_built"]
        assert "settings" not in seen
        err = capsys.readouterr().err
        for word in words:
            assert word in err, (word, err)

    @pytest.mark.parametrize("mode", ["dev", "prod"])
    @pytest.mark.parametrize("argv, saved", [
        # This run's own tied tag in a category it excludes
        (["--exclude-category", "Economics", "--exclude-tag", "Economics · Fed"], {}),
        # A saved tied tag whose category this run excludes
        (["--exclude-category", "Sports"],
         {"exclude_categories": ("Economics",), "exclude_tags": ("Sports · Basketball",)}),
        (["--exclude-category", "POLITICS"], {"exclude_tags": ("politics · Fed",)}),
    ])
    def test_a_tied_tag_in_an_excluded_category_is_allowed(
        self, monkeypatch, mode, argv, saved,
    ):
        # Redundant, never an error: the category already leaves out every tag of it
        if saved:
            _save_live_defaults(**saved)
        seen = _main_with(monkeypatch, ["--mode", mode, *argv])
        assert seen["code"] == EXIT_OK
        keeps = config.trade_filter(seen["settings"])
        excluded = seen["settings"].exclude_categories[0]
        assert not keeps(excluded, "anything")
        assert keeps("World", "General")

    @pytest.mark.parametrize("mode", ["dev", "prod"])
    @pytest.mark.parametrize("argv", [
        ["--exclude-category", "Sports", "--exclude-category", "Sports · Basketball",
         "--no-exclude-tag"],
        ["--exclude-category", "Sports · Basketball"],
        ["--exclude-category", "Economics", "--exclude-category", "Sports · Basketball",
         "--exclude-tag", "Politics · Fed"],
    ])
    def test_a_category_written_as_a_tied_tag_is_a_usage_error(
        self, monkeypatch, capsys, mode, argv,
    ):
        seen = _main_with(monkeypatch, ["--mode", mode, *argv])
        assert seen["code"] == 2
        assert not seen["logging_set_up"] and not seen["client_built"]
        assert "settings" not in seen
        err = capsys.readouterr().err
        assert ("exclude_categories: 'Sports · Basketball' is a tag tied to a category; "
                "only a whole category can be excluded") in err, err
        assert "--exclude-category" in err, err

    def test_a_saved_tied_tag_survives_an_exclude_category_flag(self, monkeypatch):
        saved = _save_live_defaults(exclude_categories=("Politics",),
                                    exclude_tags=("Sports · Basketball",))
        # No filter flag: the saved filter itself
        assert _main_with(monkeypatch, ["--mode", "prod"])["settings"] == saved
        # Other exclusions, the tag's own category among them, keep the saved tags
        for flags in (["--exclude-category", "Economics", "--exclude-category", "WORLD"],
                      ["--exclude-category", "Sports"]):
            seen = _main_with(monkeypatch, ["--mode", "prod", *flags])
            assert seen["settings"].exclude_categories == tuple(flags[1::2])
            assert seen["settings"].exclude_tags == ("Sports · Basketball",)
        # --no-exclude-category keeps the tag too, and --no-exclude-tag clears it
        seen = _main_with(monkeypatch, ["--mode", "prod", "--no-exclude-category"])
        assert seen["settings"].exclude_categories is None
        assert seen["settings"].exclude_tags == ("Sports · Basketball",)
        seen = _main_with(monkeypatch, ["--mode", "prod", "--no-exclude-category",
                                        "--no-exclude-tag"])
        assert seen["settings"].exclude_categories is None
        assert seen["settings"].exclude_tags is None

    def test_an_exclude_flag_replaces_every_saved_exclusion(self, monkeypatch):
        # One --exclude-category is this run's whole exclusion list
        _save_live_defaults(exclude_categories=("Sports", "Economics"))
        seen = _main_with(monkeypatch, ["--mode", "prod", "--exclude-category", "Politics"])
        assert seen["settings"].exclude_categories == ("Politics",)
        keeps = config.trade_filter(seen["settings"])
        assert keeps("Sports", "Soccer") and keeps("Economics", "Fed")
        assert not keeps("Politics", "Fed")
        line = describe_live_settings(seen["settings"], seen["reference"])
        assert "exclude categories Politics (default: Sports, Economics)" in line

    def test_an_exclude_tag_flag_replaces_every_saved_excluded_tag(self, monkeypatch):
        # One --exclude-tag is this run's whole excluded-tag list: the saved tag
        # that left out Sports · Basketball is gone, so it trades this run
        _save_live_defaults(exclude_categories=("Politics",),
                            exclude_tags=("Sports · Basketball",))
        seen = _main_with(monkeypatch, ["--mode", "prod", "--exclude-tag", "Economics · Fed"])
        assert seen["settings"].exclude_categories == ("Politics",)
        assert seen["settings"].exclude_tags == ("Economics · Fed",)
        keeps = config.trade_filter(seen["settings"])
        assert keeps("Sports", "Soccer") and keeps("Sports", "Basketball")
        assert not keeps("Economics", "Fed") and keeps("Economics", "Oil")
        # ... and the run marks the field against the saved one
        line = describe_live_settings(seen["settings"], seen["reference"])
        assert "exclude tags Economics · Fed (default: Sports · Basketball)" in line

    @pytest.mark.parametrize("mode", ["dev", "prod"])
    @pytest.mark.parametrize("argv, flag", [
        (["--category", "Economics"], "--category"),
        (["--category", "Economics", "--category", "Sports"], "--category"),
        (["--any-category"], "--any-category"),
        # Beside the new flags too: the retired one is named first
        (["--any-category", "--exclude-category", "Sports"], "--any-category"),
        (["--tag", "Basketball"], "--tag"),
        (["--tag", "Sports · Basketball", "--tag", "Fed"], "--tag"),
        (["--any-tag"], "--any-tag"),
        (["--any-tag", "--exclude-tag", "Soccer"], "--any-tag"),
    ])
    def test_the_retired_filter_flags_name_their_replacement(
        self, monkeypatch, capsys, mode, argv, flag,
    ):
        seen = _main_with(monkeypatch, ["--mode", mode, *argv])
        assert seen["code"] == 2
        # Refused before logging, the client and either run mode, never read the old way
        assert not seen["logging_set_up"] and not seen["client_built"]
        assert "settings" not in seen
        err = " ".join(capsys.readouterr().err.split())
        expected = {
            "--category": (
                "--category no longer exists: the category filter is now a list of "
                "categories NOT to trade, and every other category trades. Use "
                "--exclude-category NAME (repeatable), or --no-exclude-category to "
                "exclude none"),
            "--any-category": ("--any-category no longer exists: use --no-exclude-category "
                               "(exclude no category)"),
            "--tag": (
                "--tag no longer exists: the tag filter is now a list of tags NOT to "
                "trade, and every other tag trades. Use --exclude-tag NAME (repeatable), "
                "or --no-exclude-tag to exclude none"),
            "--any-tag": "--any-tag no longer exists: use --no-exclude-tag (exclude no tag)",
        }[flag]
        assert expected in err, err

    @pytest.mark.parametrize("mode", ["dev", "prod"])
    def test_no_category_is_refused_naming_the_two_flags_it_may_mean(
        self, monkeypatch, capsys, mode,
    ):
        # Not a flag, but argparse would read it as --no-category-k (the only
        # flag it starts) and the run would trade the saved defaults
        seen = _main_with(monkeypatch, ["--mode", mode, "--no-category"])
        assert seen["code"] == 2
        assert not seen["logging_set_up"] and not seen["client_built"]
        assert "settings" not in seen
        err = " ".join(capsys.readouterr().err.split())
        assert ("--no-category is not a flag: use --no-exclude-category to exclude no "
                "category this run, or --no-category-k to turn per-category k off") in err

    @pytest.mark.parametrize("start", ["--no-c", "--no-cat", "--no-categ", "--no-categor"])
    def test_a_shorter_start_of_no_category_is_refused_as_ambiguous(
        self, monkeypatch, capsys, start,
    ):
        # Every shorter start matches both --no-category and --no-category-k
        seen = _main_with(monkeypatch, ["--mode", "prod", start])
        assert seen["code"] == 2 and "settings" not in seen
        err = " ".join(capsys.readouterr().err.split())
        assert f"ambiguous option: {start} could match" in err and "--no-category-k" in err

    def test_the_full_no_category_k_flag_still_reads_as_itself(self, monkeypatch):
        seen = _main_with(monkeypatch, ["--mode", "prod", "--dry-run", "--no-category-k"])
        assert seen["code"] == EXIT_OK and seen["settings"].category_k is None

    @pytest.mark.parametrize("argv, start, flags", [
        (["--mo", "prod"], "--mo", ("--mode", "--model")),
        (["--mod", "prod"], "--mod", ("--mode", "--model")),
        (["--mode", "prod", "--no-m"], "--no-m", ("--no-min-price-move", "--no-model")),
    ])
    def test_a_shorter_start_the_model_flags_share_is_refused_as_ambiguous(
        self, monkeypatch, capsys, argv, start, flags,
    ):
        # Each start matches a model flag and an older flag, so it is refused
        # before anything runs, never read as either
        seen = _main_with(monkeypatch, argv)
        assert seen["code"] == 2 and "settings" not in seen
        assert not seen["logging_set_up"] and not seen["client_built"]
        err = " ".join(capsys.readouterr().err.split())
        assert f"ambiguous option: {start} could match" in err
        assert all(flag in err for flag in flags)

    def test_the_retired_filter_flags_are_hidden_from_help(self, monkeypatch, capsys):
        monkeypatch.setattr(sys, "argv", ["kalshi_betting.main", "--help"])
        with pytest.raises(SystemExit):
            main.main()
        out = capsys.readouterr().out
        # --category-k is per-category k's flag, not the retired category filter
        assert "--category" not in out.replace("--exclude-category", "").replace(
            "--category-k", "")
        assert "--category-k" in out
        assert "--any-category" not in out
        assert "--tag" not in out.replace("--exclude-tag", "").replace("--no-exclude-tag", "")
        assert "--any-tag" not in out
        # The same-title cap's flag too, in the usage line and the help alike
        assert "--same-title-size-cap" not in out and "same-title" not in out
        # ... and --no-category, which is refused rather than read
        assert re.search(r"--no-category(?!-k)", out) is None
        assert "--no-category-k" in out

    # What main.py prints for the same-title cap's flag, whatever its value
    _NO_SAME_TITLE_CAP = (
        "--same-title-size-cap no longer exists: the bot trades time-series pairs only, "
        "so there is no same-title cap to set. A defaults server still running older "
        "code sends it with every run it starts: stop that server (Ctrl-C in the "
        "terminal running ./start_dashboard.sh or python3 -m "
        "kalshi_betting.defaults_server) and start ./start_dashboard.sh again")

    @pytest.mark.parametrize("mode", ["dev", "prod"])
    @pytest.mark.parametrize("argv", [
        ["--same-title-size-cap", "20"],
        ["--same-title-size-cap=20"],
        ["--same-title-size-cap=100"],
        # A value no cap could be: the refusal, never a type error, is what prints
        ["--same-title-size-cap", "x"],
        ["--same-title-size-cap=-5"],
        ["--same-title-size-cap="],
        # No value at all
        ["--same-title-size-cap"],
        ["--same-title-size-cap", "--dry-run"],
        # Beside valid flags, as an older defaults server sends it
        ["--size-cap", "10", "--same-title-size-cap=20", "--rebalance"],
    ])
    def test_the_same_title_cap_flag_is_refused_with_the_reason_and_the_remedy(
        self, monkeypatch, capsys, mode, argv,
    ):
        seen = _main_with(monkeypatch, ["--mode", mode, *argv])
        assert seen["code"] == 2
        # Refused before logging, the client and either run mode: nothing is
        # read from the account or sent
        assert not seen["logging_set_up"] and not seen["client_built"]
        assert "settings" not in seen
        err = " ".join(capsys.readouterr().err.split())
        assert self._NO_SAME_TITLE_CAP in err, err
        # argparse's own words never print in its place
        assert "unrecognized arguments" not in err and "invalid int value" not in err
        assert "expected one argument" not in err

    def test_the_same_title_cap_flag_is_refused_before_the_saved_defaults_are_read(
        self, monkeypatch, capsys,
    ):
        # The flag is refused before the saved live defaults are read: a read
        # here fails the test
        def unread():
            raise AssertionError("the saved live defaults were read")
        monkeypatch.setattr(main, "live_defaults", unread)
        seen = _main_with(monkeypatch, ["--mode", "prod", "--same-title-size-cap=20"])
        assert seen["code"] == 2
        assert self._NO_SAME_TITLE_CAP in " ".join(capsys.readouterr().err.split())

    def test_a_retired_filter_flag_is_named_before_the_same_title_cap_flag(
        self, monkeypatch, capsys,
    ):
        # The filter flags are refused first, in their documented order
        seen = _main_with(monkeypatch, ["--mode", "prod", "--same-title-size-cap=20",
                                        "--any-tag"])
        assert seen["code"] == 2
        err = " ".join(capsys.readouterr().err.split())
        assert "--any-tag no longer exists" in err
        assert "--same-title-size-cap no longer exists" not in err

    def test_an_older_defaults_servers_run_command_is_refused(self, monkeypatch, capsys):
        # The run command a defaults server running older code builds: every
        # toggle flag, the same-title cap's among them, right after --size-cap.
        # Every run it starts exits 2 with the remedy
        settings = live_settings()
        argv = config.live_settings_argv(settings)
        cap = argv.index(f"--size-cap={round(settings.size_cap * 100)}")
        older = [*argv[:cap + 1], "--same-title-size-cap=20", *argv[cap + 1:]]
        seen = _main_with(monkeypatch, ["--mode", "prod", *older])
        assert seen["code"] == 2 and "settings" not in seen
        assert self._NO_SAME_TITLE_CAP in " ".join(capsys.readouterr().err.split())
        # ... while the command this version builds runs
        assert _main_with(monkeypatch, ["--mode", "prod", "--dry-run", *argv])["code"] == EXIT_OK

    def test_help_names_every_flag_and_the_grid(self, monkeypatch, capsys):
        # argparse %-formats help: a bare "%" would raise here, so "%%" is pinned
        monkeypatch.setattr(sys, "argv", ["kalshi_betting.main", "--help"])
        with pytest.raises(SystemExit) as exc_info:
            main.main()
        assert exc_info.value.code == 0
        # argparse wraps help to the terminal: compare words, not line breaks
        out = " ".join(capsys.readouterr().out.split())
        for flag in ("--tier-floors", "--no-tier-floors", "--spread-min", "--spread-max",
                     "--interval-discount", "--size-cap",
                     "--rebalance", "--no-rebalance", "--min-price-move",
                     "--no-min-price-move", "--rebalance-min-days-to-maturity",
                     "--no-rebalance-min-days-to-maturity", "--rebalance-wait-days",
                     "--sell-at", "--no-sell", "--sell-min-days", "--no-sell-min-days",
                     "--buy-min-days-to-close", "--no-buy-min-days-to-close", "--pair-choice",
                     "--k-by-days", "--no-k-by-days",
                     "--exclude-category", "--no-exclude-category", "--exclude-tag", "--no-exclude-tag",
                     "--category-k", "--no-category-k", "--model", "--no-model"):
            assert flag in out, flag
        # None of the flags the rebalance flags replaced is left, nor the
        # same-title cap's (hidden, and refused)
        for gone in ("--add-to-held-pairs", "--trim-to-kelly", "--trim-min-rise",
                     "--same-title-size-cap"):
            assert gone not in out, gone
        # Every value flag defaults to the saved live defaults, never a config.py constant
        assert out.count("default: the saved live defaults") == 18
        assert out.count("whatever the saved live defaults say") == 10
        # Model mode names the toggles it holds fixed, from the one definition,
        # in the "Live settings:" line's labels and words, and says it runs only
        # as a dev run or a dry run for now
        model_held = ", ".join(
            f"{config.live_setting_label(name)} {config.live_setting_text(name, value)}"
            for name, value in config.MODEL_FIXED_TOGGLES.items())
        assert model_held == ("tier floors off, spread band none, sell at off, min days to "
                              "maturity any, skip if closing within off, per-category k off, "
                              "K by days off")
        assert (f"Sets {model_held} for this run, before the other flags; a flag that gives "
                "one of those another value is refused. A real-money run in model mode "
                "trades real money at the model's chances; a run whose model file is missing "
                "or refused exits 2 before any request (default: the saved live defaults)") in out
        assert "Turn model mode off this run, whatever the saved live defaults say" in out
        # Per-category k names the toggles a table needs, from the one
        # definition, in the "Live settings:" line's labels and words, and the
        # most a table's text may hold
        held = ", ".join(
            f"{config.live_setting_label(name)} {config.live_setting_text(name, value)}"
            for name, value in config.CATEGORY_K_FIXED_TOGGLES.items())
        assert held == ("tier floors off, spread band none, exclude categories none, "
                        "exclude tags none, min price movement any, sell at off, min days "
                        "to maturity any, skip if closing within off, K by days off")
        assert (f"Needs {held}, saved or given (default: the saved live defaults)") in out
        # ... each as that line names it for the held values
        line = config.describe_live_settings(dataclasses.replace(
            config.LIVE_DEFAULTS_SEED, **config.CATEGORY_K_FIXED_TOGGLES))
        for part in held.split(", "):
            assert f"| {part} |" in f"| {line} |", part
        assert f"in one argument of at most {config.K_TABLE_MAX_BYTES} bytes" in out
        assert ("Turn per-category k off this run, whatever the saved live defaults "
                "say") in out
        # "Skip if closing within" names its four choices from the one tuple,
        # what it never holds back, and what a file without it reads as
        skip_help = ("Skip if closing within N days: buy a pair, or add to a held one, "
                     "only when every market it would buy stops trading at least N days "
                     "(24-hour spans) after this run looks: 0 = off, or 3, 7 or 14. Never "
                     "holds back a sale or a trim (default: the saved live defaults; a "
                     "saved file that leaves it out reads 7)")
        assert skip_help in out
        assert config.BUY_MIN_DAYS_TO_CLOSE_CHOICES == (0, 3, 7, 14)
        assert ("Buy this run however soon a market stops trading, whatever the saved "
                "live defaults say") in out
        # The days to maturity name their three choices from the one grid, and say
        # what they need and what --no-rebalance does to them
        days_help = ("Rebalance (trim or add to) a held position only while its later "
                     "market closes at least N days from today (UTC dates): 0 = always, "
                     "or 1 or 7. Needs rebalancing on, saved or given with --rebalance")
        assert days_help in out
        assert config.REBALANCE_MATURITY_DAYS == (0, 1, 7)
        # The wait after a trade names its four choices from the one tuple, that it
        # has no off, and what a file without it reads as
        wait_help = ("Calendar days, on the bot's own clock, that must pass after the last "
                     "trade on a held position (by the bot or by hand) before a Kelly trim "
                     "may sell part of it or an add-on may buy more of it: 1, 2, 3 or 7. It "
                     "has no off, and with rebalancing off it changes nothing (default: the "
                     "saved live defaults; a saved file that leaves it out reads 7)")
        assert wait_help in out
        assert config.REBALANCE_WAIT_DAYS_CHOICES == (1, 2, 3, 7)
        assert "--no-rebalance-min-days-to-maturity" in out
        # --exclude-category and --exclude-tag each replace the whole saved list,
        # and say so
        assert ("REPLACES the saved excluded categories for this run, so a category the "
                "saved defaults exclude trades this run unless it is listed again") in out
        assert ("REPLACES the saved excluded tags for this run, so a tag the saved "
                "defaults exclude trades this run unless it is listed again") in out
        # ... and say what happens to a series the listing lacks; no saved tag
        # makes an exclusion exit 2 any more
        assert "the run exits 2 until" not in out
        assert out.count("a market whose series Kalshi's /series listing lacks is not bought "
                         "while any category or tag is excluded") == 2
        # ... and that an excluded market is bought as neither leg
        assert out.count("as either leg of a pair") == 2
        assert "\"Exclude categories\" menu" in out
        assert "\"Exclude tags\" menu" in out
        assert "config.TIME_SERIES" not in out and "config.TRADE" not in out
        assert "config.BUDGET_FRACTION" not in out and "config.SAME_TITLE" not in out
        assert ("Override one live default for THIS run only, in either mode "
                "(rebalancing and selling: production runs only). The live "
                "defaults are the ones saved through python3 -m "
                "kalshi_betting.defaults_server (live_defaults.json); a run refuses to "
                "start without them. The scheduler passes none of these flags, so "
                "a scheduled run trades exactly the saved defaults.") in out
        assert out.count(f"in {config.SIZE_CAP_STEP * 100:g}% steps") == 1
        assert "100 = no cap" in out
        assert "no extra cap" not in out and "same-title" not in out
        # The cap flag and k's flag warn that, with Rebalance yes, they can sell
        assert out.count("a lower cap also sells: each exact held") == 1
        assert out.count("a higher k also sells: each exact held") == 1
        assert out.count("worth more than its new Kelly size is sold down to it before "
                         "anything is bought, once its wait has passed") == 2
        # A lone leg is the later market of a time-series pair, and both flags
        # reach one, so both name it
        lone = "pair, or lone leg whose partner has paid out, worth more than its new Kelly"
        assert out.count(lone) == 2
        assert ("a higher k also sells: each exact held time-series " + lone) in out
        assert ("a lower cap also sells: each exact held time-series " + lone) in out
        assert out.count("With Rebalance yes (saved, or given with --rebalance), a ") == 2
        assert "Production runs only: a dev run holds nothing" in out
        # The constant itself is never named (its wait's constant is, above)
        assert not re.search(r"config\.REBALANCE\b", out)
        # The sell flags: a whole percent from 1 to 100 (argparse %-formats help,
        # so the "%%" is pinned too), and their off twins
        assert ("Sell a held position once it has stayed at or above PCT% of its potential profit "
                "for config.TAKE_PROFIT_HOLD_DAYS days in a row; a whole percent from 1 to "
                "100.") in out
        assert "Sell nothing this run, whatever the saved live defaults say" in out
        assert "Sell a position only while at least N days (1 or more) remain" in out
        assert "config.SELL_AT" not in out and "config.SELL_MIN_DAYS" not in out
        # The rebalance flags. argparse may wrap a flag's name at a hyphen, so
        # the pinned words stop short of one
        assert ("Rebalance the held pairs this run: before buying, sell part of each exact "
                "held time-series pair, or lone leg whose partner has paid out, that has "
                "outgrown its Kelly size, once the wait after a trade (") in out
        assert ("has passed since its last trade, and let this run add to a pair the "
                "account already holds (exactly the same two markets, the same side on each, "
                "or a lone leg beside a market not held) after the same wait") in out
        assert ("neither trims nor adds to a held pair, and clears the saved minimum price "
                "move and days to maturity too.") in out
        assert "no run acts on it" not in out
        step = config.PRICE_MOVE_STEP_CENTS
        assert (f"a multiple of {step} from {step} to 100. Needs rebalancing on, saved or "
                "given with") in out
        assert "Set no minimum price move this run, whatever the saved live defaults say" in out
        assert "config.MIN_PRICE_MOVE" not in out
        assert "live trading toggles" in out

    def test_the_echo_marks_exactly_the_departing_fields(self, monkeypatch):
        seen = _main_with(monkeypatch, ["--interval-discount", "0.751"])
        line = describe_live_settings(seen["settings"], seen["reference"])
        # k renders exactly, so 0.751 never prints as the saved 0.75
        assert "k 0.751 (default: 0.75)" in line
        assert line.count("(default:") == 1 and "(config:" not in line

        seen = _main_with(monkeypatch, [
            "--no-tier-floors", "--spread-max", "0.5", "--size-cap", "35"])
        line = describe_live_settings(seen["settings"], seen["reference"])
        assert "tier floors off (default: on)" in line
        assert "spread band 0-0.5 (default: none)" in line
        assert "per-trade cap 35% (default: 20%)" in line
        assert line.count("(default:") == 3


def _prod_until_the_balance_gate(monkeypatch, argv: list, caplog) -> int:
    """Run the real _run_prod up to the MIN_BALANCE_CENTS gate (it logs its
    settings first) and return the exit code."""
    with caplog.at_level(logging.INFO):
        seen = _main_with(
            monkeypatch, ["--mode", "prod", *argv],
            _run_prod=main._run_prod,
            read_account_balance=lambda client: _account(MIN_BALANCE_CENTS - 1),
        )
    return seen["code"]


@pytest.mark.usefixtures("pinned_config_toggles")
class TestLogLiveSettings:
    """Each live run logs where its defaults came from and its toggles on INFO
    lines, marking each departure from the saved live defaults; it WARNS on
    every live_rule_warnings sentence and, when a prod run that submits orders
    departs, on that."""

    _DEPARTURE = "This PRODUCTION run overrides the saved live defaults"
    # The same WARNING for a reference built from config.py's constants (one a
    # test hands a run mode explicitly, or builds by hand)
    _CONFIG_DEPARTURE = "This PRODUCTION run overrides config.py's live settings"

    def test_a_scheduled_run_logs_the_saved_defaults_with_no_mark_and_no_warning(
        self, monkeypatch, caplog,
    ):
        code = _prod_until_the_balance_gate(monkeypatch, [], caplog)
        assert code == EXIT_SKIPPED_LOW_BALANCE
        lines = [r.getMessage() for r in caplog.records
                 if r.getMessage().startswith("Live settings:")]
        assert lines == [f"Live settings: {describe_live_settings(live_settings())}"]
        assert "(default:" not in lines[0] and "(config:" not in lines[0]
        # The line before it names the saved file the run started from
        saved = config.read_saved_live_defaults()
        assert f"Live defaults: {saved.origin}" in caplog.text
        assert self._DEPARTURE not in caplog.text
        assert not [r for r in caplog.records if r.levelno >= logging.WARNING
                    and r.getMessage().startswith("Live settings:")]

    # One departing flag per live toggle (config.LIVE_TOGGLE_FIELDS), with the
    # mark its line must carry
    _ONE_FLAG_PER_FIELD = {
        "tier_floors": (["--no-tier-floors"], "tier floors off (default: on)"),
        "spread_band": (["--spread-max", "0.5"], "spread band 0-0.5 (default: none)"),
        "interval_discount": (["--interval-discount", "0.6"], "k 0.6 (default: 0.75)"),
        "size_cap": (["--size-cap", "35"], "per-trade cap 35% (default: 20%)"),
        "exclude_categories": (["--exclude-category", "Economics"],
                               "exclude categories Economics (default: none)"),
        "exclude_tags": (["--exclude-tag", "Oil & Gas"],
                         "exclude tags Oil & Gas (default: none)"),
        "rebalance": (["--rebalance"], "rebalance yes (default: no)"),
        "min_price_move": (["--min-price-move", "10"],
                           "min price movement 10c (default: any)"),
        "rebalance_min_days_to_maturity": (
            ["--rebalance-min-days-to-maturity", "7"],
            "rebalance until 7 days before maturity (default: maturity)"),
        "rebalance_wait_days": (["--rebalance-wait-days", "2"],
                                "wait after a trade 2 days (default: 7 days)"),
        "sell_at": (["--sell-at", "85"], "sell at 85% of potential profit (default: off)"),
        "sell_min_days": (["--sell-min-days", "3"], "min days to maturity 3 (default: any)"),
        "buy_min_days_to_close": (["--buy-min-days-to-close", "3"],
                                  "skip if closing within 3 days (default: off)"),
        "category_k": (["--category-k", config.k_table_text(make_k_table())],
                       f"per-category k on (table {make_k_table().digest}, 1 category, "
                       "k 0.80-0.80) (default: off)"),
        "model": (["--model", json.dumps(config.model_pin_to_json(make_model_pin()))],
                  "model XGBoost (file xgboost-20261216T093000Z-1a2b3c4d.joblib, fingerprint "
                  "1a2b3c4d\u2026) (default: off)"),
        "pair_choice": (["--pair-choice", "expected"],
                        "pair choice Highest expected return (default: Widest gap)"),
        "k_by_days": (["--k-by-days", config.k_by_days_text(make_k_by_days())],
                      f"K by days on (values {make_k_by_days().digest}, 0-7 days 0.450, 8-15 "
                      "days 0.900, 16-30 days 0.600) (default: off)"),
    }
    # Extra saved defaults a flag needs: a minimum of days needs a sell level,
    # a minimum price move and days to maturity need rebalancing on, a
    # table needs the tier floors off (the pinned toggles hold every other
    # toggle it fixes at its value), and K by days needs its pair choice
    _SAVED_FOR_FIELD = {"model": dict(config.MODEL_FIXED_TOGGLES),
                        "sell_min_days": {"sell_at": 0.85},
                        "min_price_move": {"rebalance": True},
                        "rebalance_min_days_to_maturity": {"rebalance": True},
                        "category_k": {"tier_floors": False},
                        "k_by_days": {"pair_choice": "expected"}}

    def test_every_field_has_a_departing_flag(self):
        # A new toggle needs a row, so its departure WARNING is tested
        assert set(self._ONE_FLAG_PER_FIELD) == set(config.LIVE_TOGGLE_FIELDS)

    @pytest.mark.parametrize("field", sorted(_ONE_FLAG_PER_FIELD))
    def test_a_departing_production_run_warns(self, monkeypatch, caplog, capsys, field):
        argv, mark = self._ONE_FLAG_PER_FIELD[field]
        if field in self._SAVED_FOR_FIELD:
            _save_live_defaults(**self._SAVED_FOR_FIELD[field])
        if field == "model":
            # The model loads without reading a file; the run reads candles
            # through the real CandleReads, which reads nothing before scoring
            monkeypatch.setattr(main, "model_live", SimpleNamespace(
                load_pinned_model=_loaded_model, ModelLoadError=model_live.ModelLoadError,
                CandleReads=model_live.CandleReads, scoring_hour=model_live.scoring_hour))
        code = _prod_until_the_balance_gate(monkeypatch, argv, caplog)
        assert code == EXIT_SKIPPED_LOW_BALANCE
        (line,) = [r.getMessage() for r in caplog.records
                   if r.getMessage().startswith("Live settings: tier floors")]
        assert mark in line and line.count("(default:") == 1, line
        warnings = [r for r in caplog.records
                    if r.levelno == logging.WARNING and self._DEPARTURE in r.getMessage()]
        assert len(warnings) == 1
        assert self._CONFIG_DEPARTURE not in caplog.text

    def test_a_departing_dry_run_marks_but_does_not_warn(self, monkeypatch, caplog):
        _prod_until_the_balance_gate(
            monkeypatch, ["--dry-run", "--interval-discount", "0.6"], caplog)
        assert "k 0.6 (default: 0.75)" in caplog.text
        assert self._DEPARTURE not in caplog.text

    def test_a_departing_dev_run_marks_but_does_not_warn(self, caplog):
        settings = dataclasses.replace(live_settings(), interval_discount=0.6)
        with (
            patch("kalshi_betting.main.fetch_shard_statuses", return_value=None),
            patch("kalshi_betting.main.fetch_open_events_with_markets", side_effect=_fake_fetch([])),
            caplog.at_level(logging.INFO),
        ):
            code = main._run_dev(
                MagicMock(), SimpleNamespace(sandbox_balance=1000.0, max_horizon_days=None),
                settings, live_settings(),
            )
        assert code == EXIT_NO_TRADEABLE_SHARDS
        assert "k 0.6 (config: 0.75)" in caplog.text
        # Neither wording: this reference is config.py's, so a WARNING would name it
        assert "This PRODUCTION run overrides" not in caplog.text

    def test_every_rule_warning_is_logged(self, monkeypatch, caplog):
        _prod_until_the_balance_gate(
            monkeypatch, ["--dry-run", "--size-cap", "60", "--interval-discount", "0.4"], caplog)
        warned = [r.getMessage() for r in caplog.records
                  if r.levelno == logging.WARNING and r.getMessage().startswith("Live settings:")]
        assert warned == [
            f"Live settings: {text}"
            for text in config.live_rule_warnings(LiveSettings(
                tier_floors=config.TIME_SERIES_TIER_FLOORS,
                spread_band=config.TIME_SERIES_SPREAD_BAND, interval_discount=0.4, size_cap=0.6))
        ]
        assert any("one time-series pair may stake up to 60%" in w for w in warned)

    def test_it_never_resolves_config_py_or_the_saved_defaults_itself(
        self, monkeypatch, caplog,
    ):
        def tripwire():
            raise AssertionError("_log_live_settings read settings of its own")
        s = LiveSettings(tier_floors=False, spread_band=(0.0, 0.5), interval_discount=0.8,
                         size_cap=1.0)
        r = LiveSettings(tier_floors=True, spread_band=(0.0, 1.0), interval_discount=0.75,
                         size_cap=0.2, origin=self._ORIGIN)
        for name in ("live_settings", "live_defaults"):
            monkeypatch.setattr(main, name, tripwire)
        for name in ("live_settings", "live_defaults", "read_saved_live_defaults"):
            monkeypatch.setattr(config, name, tripwire)
        with caplog.at_level(logging.INFO):
            main._log_live_settings(s, r, real_money=True)
        assert f"Live defaults: {self._ORIGIN}" in caplog.text
        assert f"Live settings: {describe_live_settings(s, r)}" in caplog.text
        assert "(default: on)" in caplog.text
        assert self._DEPARTURE in caplog.text

    # An origin as config.read_saved_live_defaults writes it
    _ORIGIN = "live_defaults.json, saved 2026-09-27T21:05:13Z from a note"

    def test_a_config_reference_keeps_the_config_mark_and_warning(self, caplog):
        # A reference built from config.py's constants (origin "config.py"):
        # marked "(config: X)", and the WARNING names config.py
        s = LiveSettings(tier_floors=False, spread_band=(0.0, 0.5), interval_discount=0.8,
                         size_cap=1.0)
        r = LiveSettings(tier_floors=True, spread_band=(0.0, 1.0), interval_discount=0.75,
                         size_cap=0.2)
        with caplog.at_level(logging.INFO):
            main._log_live_settings(s, r, real_money=True)
        assert f"Live defaults: {config.LIVE_DEFAULTS_FROM_CONFIG}" in caplog.text
        assert "tier floors off (config: on)" in caplog.text
        assert "(default:" not in caplog.text
        warned = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING
                  and "PRODUCTION run overrides" in r.getMessage()]
        assert warned == [
            "This PRODUCTION run overrides config.py's live settings (see the \"(config: …)\" "
            "marks on the line above): its trades follow the flags, not the committed "
            "configuration"]

    def test_the_saved_warning_is_worded_for_the_saved_defaults(self, caplog):
        s = LiveSettings(tier_floors=False, spread_band=(0.0, 0.5), interval_discount=0.8,
                         size_cap=1.0)
        r = LiveSettings(tier_floors=True, spread_band=(0.0, 1.0), interval_discount=0.75,
                         size_cap=0.2, origin=self._ORIGIN)
        with caplog.at_level(logging.INFO):
            main._log_live_settings(s, r, real_money=True)
        warned = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING
                  and "PRODUCTION run overrides" in r.getMessage()]
        assert warned == [
            "This PRODUCTION run overrides the saved live defaults (see the \"(default: …)\" "
            "marks on the line above): its trades follow the flags, not the saved defaults"]

    @staticmethod
    def _trim_lines(caplog) -> list:
        """The WARNING lines that say new settings sell more of the held pairs."""
        return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING
                and "can sell more of the held pairs" in r.getMessage()]

    @pytest.mark.parametrize("change, named", [
        ({"size_cap": 0.10}, "the per-trade cap goes from 20% to 10%"),
        ({"interval_discount": 0.9}, "k goes from 0.8 to 0.9, which lowers a time-series "
                                     "pair's chance of paying"),
    ], ids=["per-trade cap", "k"])
    def test_with_rebalancing_on_a_lower_cap_or_a_higher_k_is_said_to_sell(
        self, caplog, change, named,
    ):
        # A real-money run whose flags lower the cap or raise k warns that it can
        # sell; both reach a held time-series pair and a lone leg alike
        saved = LiveSettings(tier_floors=False, spread_band=(0.0, 0.5), interval_discount=0.8,
                             size_cap=0.2, rebalance=True, origin=self._ORIGIN)
        with caplog.at_level(logging.INFO):
            main._log_live_settings(dataclasses.replace(saved, **change), saved,
                                    real_money=True)
        assert self._trim_lines(caplog) == [
            "Live settings: with Rebalance yes, these settings can sell more of the held "
            f"pairs: {named}; each exact held time-series pair, or lone leg whose partner "
            "has paid out, worth more than its new Kelly size is sold down to it before "
            "anything is bought, once the wait since its last trade has passed"]
        # ... after the WARNING that the flags override the saved defaults
        warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert warnings.index(self._trim_lines(caplog)[0]) > [
            i for i, w in enumerate(warnings) if "PRODUCTION run overrides" in w][0]

    @pytest.mark.parametrize("saved, run, real_money", [
        # Rebalancing off: a lower cap only makes purchases smaller
        (LiveSettings(tier_floors=False, spread_band=(0.0, 0.5), interval_discount=0.8,
                      size_cap=0.2),
         LiveSettings(tier_floors=False, spread_band=(0.0, 0.5), interval_discount=0.8,
                      size_cap=0.1), True),
        # A cap raised, and k lowered: nothing more is sold
        (LiveSettings(tier_floors=False, spread_band=(0.0, 0.5), interval_discount=0.8,
                      size_cap=0.2, rebalance=True),
         LiveSettings(tier_floors=False, spread_band=(0.0, 0.5), interval_discount=0.8,
                      size_cap=0.3, rebalance=True), True),
        (LiveSettings(tier_floors=False, spread_band=(0.0, 0.5), interval_discount=0.8,
                      size_cap=0.2, rebalance=True),
         LiveSettings(tier_floors=False, spread_band=(0.0, 0.5), interval_discount=0.7,
                      size_cap=0.2, rebalance=True), True),
        # The seed, as saved and run
        (config.LIVE_DEFAULTS_SEED, config.LIVE_DEFAULTS_SEED, True),
        # A dry run sends no order
        (LiveSettings(tier_floors=False, spread_band=(0.0, 0.5), interval_discount=0.8,
                      size_cap=0.2, rebalance=True),
         LiveSettings(tier_floors=False, spread_band=(0.0, 0.5), interval_discount=0.8,
                      size_cap=0.1, rebalance=True), False),
    ], ids=["rebalancing off", "cap raised", "k lowered", "seed", "dry run"])
    def test_nothing_is_said_when_no_more_is_sold(self, caplog, saved, run, real_money):
        with caplog.at_level(logging.INFO):
            main._log_live_settings(run, dataclasses.replace(saved, origin=self._ORIGIN),
                                    real_money=real_money)
        assert self._trim_lines(caplog) == []


def _saved_record(**toggles) -> str:
    """
    A saved live defaults file's text: config.py's toggles with these replaced.

    Built as the file's JSON record by hand, so a test can hold a value
    save_live_defaults itself would refuse to write.

    Args:
        **toggles: Raw JSON values for the "settings" block's fields.

    Returns:
        str: The file's text.
    """
    cfg = live_settings()
    settings = {name: getattr(cfg, name) for name in config.LIVE_TOGGLE_FIELDS}
    settings["spread_band"] = list(settings["spread_band"])
    settings.update(toggles)
    return json.dumps({"format": config.LIVE_DEFAULTS_FORMAT,
                       "saved_at": "2026-09-27T21:05:13Z", "source": "",
                       "settings": settings})


class TestLiveDefaultsRequired:
    """A live run starts only from the saved live defaults: with none saved, or
    a saved file refused (an older version's included), main() exits 2
    (parser.error) in either mode, with or
    without a toggle flag, before logging is configured, any client is built or
    either run mode runs — and never falls back to config.py's toggles."""

    @pytest.mark.parametrize("mode", ["dev", "prod"])
    @pytest.mark.parametrize("flags", [[], ["--interval-discount", "0.6"], ["--no-exclude-tag"]])
    def test_no_saved_file_exits_2_before_anything_runs(self, monkeypatch, capsys, mode,
                                                        flags):
        assert not config.LIVE_DEFAULTS_FILE.exists()
        seen = _main_with(monkeypatch, ["--mode", mode, *flags])
        assert seen["code"] == 2
        assert not seen["logging_set_up"] and not seen["client_built"]
        assert "settings" not in seen
        err = " ".join(capsys.readouterr().err.split())
        assert f"no live defaults are saved at {config.LIVE_DEFAULTS_FILE}" in err
        assert "save them in the dashboard's Trading tab (start ./start_dashboard.sh)" in err
        assert "python3 -m kalshi_betting.defaults_server --seed" in err
        assert "./start_dashboard.sh --seed" in err
        assert "live runs never fall back to config.py's toggles" in err

    @staticmethod
    def _recursion_bomb(path) -> None:
        """
        Write a saved-defaults file nested too deeply to parse.

        Args:
            path (pathlib.Path): Where to write it (config.LIVE_DEFAULTS_FILE).
        """
        path.write_text("[" * 200_000, encoding="utf-8")

    @pytest.mark.parametrize("mode", ["dev", "prod"])
    @pytest.mark.parametrize("write", [
        pytest.param(lambda path: path.write_text("not json", encoding="utf-8"), id="not-json"),
        pytest.param(lambda path: path.write_text(_saved_record(size_cap=0.33),
                                                  encoding="utf-8"), id="cap-0.33"),
        pytest.param(lambda path: path.mkdir(), id="directory"),
        pytest.param(_recursion_bomb, id="recursion-bomb"),
    ])
    def test_a_refused_file_exits_2_naming_it(self, monkeypatch, capsys, mode, write):
        write(config.LIVE_DEFAULTS_FILE)
        seen = _main_with(monkeypatch, ["--mode", mode])
        assert seen["code"] == 2
        assert not seen["logging_set_up"] and not seen["client_built"]
        assert "settings" not in seen
        err = " ".join(capsys.readouterr().err.split())
        assert "the saved live defaults are refused" in err
        assert str(config.LIVE_DEFAULTS_FILE) in err
        assert "python3 -m kalshi_betting.defaults_server" in err
        assert "./start_dashboard.sh" in err
        # The server will not save over a refused file, so the stderr says to
        # fix it, or delete it first
        assert "fix the file, or delete it and then save new ones" in err
        # ... from the seed values or in the dashboard's Trading tab
        assert "its --seed, or the dashboard's Trading tab" in err
        assert "the server will not save over a file it refuses" in err

    @pytest.mark.parametrize("mode", ["dev", "prod"])
    @pytest.mark.parametrize("flags", [[], ["--rebalance", "--min-price-move", "10"]])
    def test_a_file_an_older_version_saved_exits_2_with_the_remedy(
        self, monkeypatch, capsys, mode, flags,
    ):
        # A file holding the settings Rebalance replaced is never traded, not
        # even read as their new form or with every new flag given: the run
        # stops before logging or any client, saying how to save it again, and
        # leaves it in place for the defaults server to offer. Like every file
        # an older version saved, it holds a same-title cap too, which every
        # older version required
        record = json.loads(_saved_record())
        for name in ("rebalance", "min_price_move", "rebalance_min_days_to_maturity",
                     "rebalance_wait_days", "pair_choice"):
            record["settings"].pop(name, None)
        record["settings"].update(same_title_size_cap=0.2, add_to_held_pairs=True,
                                  trim_to_kelly=True, trim_min_rise=0.1)
        text = json.dumps(record)
        config.LIVE_DEFAULTS_FILE.write_text(text, encoding="utf-8")
        seen = _main_with(monkeypatch, ["--mode", mode, *flags])
        assert seen["code"] == 2
        assert not seen["logging_set_up"] and not seen["client_built"]
        assert "settings" not in seen
        err = " ".join(capsys.readouterr().err.split())
        assert "the saved live defaults are out of date, and no run trades them" in err
        assert str(config.LIVE_DEFAULTS_FILE) in err
        assert ('"settings" holds add_to_held_pairs, trim_to_kelly and trim_min_rise, which '
                "rebalance and min_price_move replaced, and same_title_size_cap, which is no "
                "longer used (the bot trades time-series pairs only): save the live defaults "
                "again (start ./start_dashboard.sh; its pages offer them as rebalance yes, min "
                "price movement 10c, no same-title cap)") in err
        assert "do not delete the file: a Confirm and save on those pages replaces it" in err
        assert "fix the file, or delete it" not in err
        assert config.LIVE_DEFAULTS_FILE.read_text(encoding="utf-8") == text

    @pytest.mark.parametrize("mode", ["dev", "prod"])
    @pytest.mark.parametrize("flags", [[], ["--size-cap", "10", "--rebalance"]])
    def test_a_file_holding_the_same_title_cap_exits_2_naming_its_retirement(
        self, monkeypatch, capsys, mode, flags,
    ):
        # A file shaped like a real account's saved defaults, whose one retired
        # setting is the same-title cap: every live run stops before logging or
        # any client, says the cap is no longer used and how to save the file
        # again, and leaves it in place for the defaults server to offer
        from .test_config import _SAME_TITLE_CAP_ERA_BYTES, _SAME_TITLE_CAP_ERA_MESSAGE
        config.LIVE_DEFAULTS_FILE.write_bytes(_SAME_TITLE_CAP_ERA_BYTES)
        seen = _main_with(monkeypatch, ["--mode", mode, *flags])
        assert seen["code"] == 2
        assert not seen["logging_set_up"] and not seen["client_built"]
        assert "settings" not in seen
        err = " ".join(capsys.readouterr().err.split())
        assert ("the saved live defaults are out of date, and no run trades them: "
                f"{config.LIVE_DEFAULTS_FILE}: {_SAME_TITLE_CAP_ERA_MESSAGE}; do not delete "
                "the file: a Confirm and save on those pages replaces it") in err, err
        assert "fix the file, or delete it" not in err
        assert config.LIVE_DEFAULTS_FILE.read_bytes() == _SAME_TITLE_CAP_ERA_BYTES

    def test_an_invalid_config_constant_does_not_stop_a_run_with_a_saved_file(
        self, monkeypatch, saved_live_defaults,
    ):
        # config.py's toggles are no live run's defaults: an invalid one only
        # breaks a caller that hands no settings, never main()
        monkeypatch.setattr(config, "BUDGET_FRACTION", 0.37)
        with pytest.raises(ValueError):
            live_settings()
        seen = _main_with(monkeypatch, ["--mode", "prod"])
        assert seen["code"] == EXIT_OK
        assert seen["settings"] == seen["reference"] == config.read_saved_live_defaults()


def _filter_pair(event_ticker: str) -> SimpleNamespace:
    """A pair stand-in carrying market A's event ticker, all the filter reads."""
    return SimpleNamespace(market_a=SimpleNamespace(event_ticker=event_ticker),
                           market_b=SimpleNamespace(event_ticker="IGNORED-B"))


def _filtered(pairs: list, exclude_categories=None, exclude_tags=None, listing_client=None) -> list:
    """Run main._filter_by_category with only the category/tag fields set."""
    settings = LiveSettings(tier_floors=True, spread_band=(0.0, 1.0), interval_discount=0.75,
                            size_cap=0.2, exclude_categories=exclude_categories,
                            exclude_tags=exclude_tags)
    return main._filter_by_category(pairs, settings, listing_client)


class TestCategoryFilter:
    """main._filter_by_category drops the pairs filed under an excluded category,
    or under an excluded tag, by historical.series_labels (the dashboard's
    rule), through config.trade_filter: case-insensitive; a plain excluded tag
    under every category and a tied one ("Sports · Soccer") under its own; no
    filter, no request; no listing, no pair, and with anything excluded no
    pair of an unlisted series (fail closed)."""

    # Kalshi's /series listing as cached: series ticker -> [category, tags]
    LISTING = {
        "KXNCAAMBGAME": ["Sports", ["Basketball"]],
        "KXUCLGAME": ["Sports", ["Soccer", "Europe"]],
        "KXBRENTW": ["Commodities", ["Oil & Gas", "Energy"]],
        "KXFISAEXTEND": ["Politics", ["Congress"]],
        "KXSCOTUSLAST": ["Politics", []],
        "KXMVECROSSCATEGORY": ["", []],
    }
    # The pairs of _pairs, in order
    ALL = ["KXNCAAMBGAME-26JAN13WIUEIU", "KXUCLGAME-26APR14ATMBAR", "KXBRENTW-26SEP19",
           "KXFISAEXTEND-26", "KXSCOTUSLAST-26", "KXMVECROSSCATEGORY-S2026X",
           "KXMVECROSSCATEGORY0-S2026Y", "KXBTCD-26SEP1517", "", None]

    def _pairs(self) -> list:
        return [_filter_pair(t) for t in self.ALL]

    @staticmethod
    def _tickers(pairs: list) -> list:
        return [p.market_a.event_ticker for p in pairs]

    def test_no_filter_makes_no_request_and_returns_the_pairs_untouched(
        self, monkeypatch, caplog,
    ):
        def no_listing(*args, **kwargs):
            raise AssertionError("the listing was read with no filter set")

        monkeypatch.setattr(main, "load_series_categories", no_listing)
        pairs = self._pairs()
        with caplog.at_level(logging.INFO):
            out = _filtered(pairs, listing_client=MagicMock())
        assert out is pairs
        assert "Category/tag filter" not in caplog.text

    def test_an_excluded_category_is_dropped_case_insensitively(self, caplog):
        _seed_series_listing(self.LISTING)
        with caplog.at_level(logging.INFO):
            out = _filtered(self._pairs(), exclude_categories=("sPoRtS",))
        # The four pairs whose series the listing lacks are left out too
        assert self._tickers(out) == self.ALL[2:6]
        assert ("Category/tag filter (exclude categories sPoRtS; exclude tags none): kept 4 of 10 "
                "candidate pairs — dropped ") in caplog.text
        assert "Sports · Basketball 1" in caplog.text and "Sports · Soccer 1" in caplog.text

    def test_a_listed_category_never_excluded_still_trades(self):
        # The point of an exclude list: every listed category not excluded
        # trades, an uncategorised series included
        _seed_series_listing(self.LISTING)
        out = self._tickers(_filtered(self._pairs(), exclude_categories=("Politics", "Sports")))
        assert out == ["KXBRENTW-26SEP19", "KXMVECROSSCATEGORY-S2026X"]

    # The WARNING a run logs for the pairs whose series the listing lacks
    _UNLISTED = ("Category/tag filter: {n} candidate pairs left out because their series is "
                 "not in Kalshi's /series listing, so their category and tag are not known "
                 "and may be ones this run excludes (series: {series})")

    def test_an_unlisted_series_is_left_out_while_categories_are_excluded(self, caplog):
        # KXMVECROSSCATEGORY0 and KXBTCD are not in the listing, so their
        # category would be infer_category's guess and could be one excluded:
        # fail closed, counted in one WARNING; a blank or missing event ticker too
        _seed_series_listing(self.LISTING)
        with caplog.at_level(logging.INFO):
            out = self._tickers(_filtered(self._pairs(), exclude_categories=("Commodities",)))
        assert out == ["KXNCAAMBGAME-26JAN13WIUEIU", "KXUCLGAME-26APR14ATMBAR",
                       "KXFISAEXTEND-26", "KXSCOTUSLAST-26", "KXMVECROSSCATEGORY-S2026X"]
        [warning] = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert warning == self._UNLISTED.format(
            n=4, series="(no event ticker), KXMVECROSSCATEGORY0, KXBTCD")
        assert "kept 5 of 10 candidate pairs" in caplog.text

    def test_an_unlisted_series_is_left_out_while_only_a_tag_is_excluded(self, caplog):
        # Its first tag would read "General" by the fallback, and its real one
        # could be excluded: fail closed under a tag exclusion alone too
        _seed_series_listing(self.LISTING)
        with caplog.at_level(logging.INFO):
            out = self._tickers(_filtered(self._pairs(), exclude_tags=("Basketball",)))
        assert out == self.ALL[1:6]
        [warning] = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert warning == self._UNLISTED.format(
            n=4, series="(no event ticker), KXMVECROSSCATEGORY0, KXBTCD")
        # ... and a tied tag alone does it too
        caplog.clear()
        with caplog.at_level(logging.WARNING):
            out = self._tickers(_filtered(self._pairs(), exclude_tags=("Sports · Soccer",)))
        assert out == [self.ALL[0], *self.ALL[2:6]]
        assert "4 candidate pairs left out because their series is not in" in caplog.text

    @pytest.mark.parametrize("event", ["", None])
    @pytest.mark.parametrize("excluded", [{"exclude_categories": ("Sports",)},
                                          {"exclude_tags": ("Soccer",)}])
    def test_a_blank_event_ticker_is_left_out_under_exclusions(self, event, excluded, caplog):
        _seed_series_listing(self.LISTING)
        with caplog.at_level(logging.WARNING):
            assert _filtered([_filter_pair(event)], **excluded) == []
        assert "1 candidate pairs left out" in caplog.text
        assert "(series: (no event ticker))" in caplog.text

    def test_only_the_first_few_unlisted_series_are_named(self, caplog):
        _seed_series_listing(self.LISTING)
        pairs = [_filter_pair(f"KXNEW{i}-26") for i in range(7)]
        with caplog.at_level(logging.WARNING):
            assert _filtered(pairs, exclude_categories=("Sports",)) == []
        assert ("7 candidate pairs left out because their series is not in Kalshi's /series "
                "listing") in caplog.text
        assert "(series: KXNEW0, KXNEW1, KXNEW2, KXNEW3, KXNEW4, and 2 more)" in caplog.text

    def test_the_first_tag_is_the_one_matched(self):
        _seed_series_listing(self.LISTING)
        # Only KXBRENTW's first tag files it, as the dashboard files a trade by
        # its first tag (the unlisted series are left out under any exclusion)
        assert self._tickers(_filtered(self._pairs(), exclude_tags=("oil & gas",))) == [
            *self.ALL[:2], *self.ALL[3:6]]
        # A second tag excludes nothing
        assert self._tickers(_filtered(self._pairs(), exclude_tags=("Energy",))) == \
            self.ALL[:6]
        assert self._tickers(_filtered(self._pairs(), exclude_tags=("Europe",))) == \
            self.ALL[:6]

    def test_an_exclusion_and_excluded_tags_combine_by_or(self):
        _seed_series_listing(self.LISTING)
        # A pair is left out when its category is excluded, or its tag is
        assert self._tickers(_filtered(self._pairs(), exclude_categories=("Politics",),
                                       exclude_tags=("Soccer",))) == [
            "KXNCAAMBGAME-26JAN13WIUEIU", "KXBRENTW-26SEP19", "KXMVECROSSCATEGORY-S2026X"]
        # ... both naming one pair leaves it out once
        assert self._tickers(_filtered(self._pairs(), exclude_categories=("Sports",),
                                       exclude_tags=("Soccer",))) == self.ALL[2:6]
        # Several names on one axis
        assert self._tickers(_filtered(self._pairs(), exclude_categories=("Politics", "Sports"),
                                       exclude_tags=("Congress", "Oil & Gas"))) == [
            "KXMVECROSSCATEGORY-S2026X"]

    def test_a_combo_series_is_looked_up_literally(self):
        # The literal series, not scanner.event_series (which folds KXMVE*):
        # KXMVECROSSCATEGORY is listed uncategorised, KXMVECROSSCATEGORY0 not at all
        _seed_series_listing(self.LISTING)
        out = self._tickers(_filtered(self._pairs(), exclude_categories=("Uncategorised",)))
        assert "KXMVECROSSCATEGORY-S2026X" not in out
        # The unlisted one is left out under any exclusion, and is filed by its
        # own ticker prefix, never as KXMVECROSSCATEGORY's
        assert "KXMVECROSSCATEGORY0-S2026Y" not in out
        listing = {t: (c, tuple(tags)) for t, (c, tags) in self.LISTING.items()}
        assert main._pair_labels(_filter_pair("KXMVECROSSCATEGORY0-S2026Y"), listing) == (
            infer_category("KXMVECROSSCATEGORY0-S2026Y"), "General")

    def test_an_unlisted_series_falls_back_to_the_ticker_prefix_label(self, caplog):
        _seed_series_listing(self.LISTING)
        assert infer_category("KXBTCD-26SEP1517") == "Crypto"
        listing = {t: (c, tuple(tags)) for t, (c, tags) in self.LISTING.items()}
        assert main._pair_labels(_filter_pair("KXBTCD-26SEP1517"), listing) == (
            "Crypto", "General")
        # A label only a fallback files under is not a typo
        with caplog.at_level(logging.WARNING):
            _filtered(self._pairs(), exclude_categories=("crypto",))
        assert "check the spelling" not in caplog.text
        # A missing or empty event ticker files under infer_category's "Other"
        for event in ("", None):
            assert main._pair_labels(_filter_pair(event), listing) == ("Other", "General")

    def test_no_listing_keeps_nothing_and_says_why(self, monkeypatch, caplog):
        # Dev (no client) with no cached copy
        with caplog.at_level(logging.WARNING):
            assert _filtered(self._pairs(), exclude_categories=("Sports",)) == []
        assert "no cached copy exists (a dev run reads the cached copy only" in caplog.text
        assert "this run trades none" in caplog.text
        # Prod: the request fails and there is no cached copy
        caplog.clear()

        def offline(client, path, **params):
            raise RuntimeError("offline")

        monkeypatch.setattr(historical, "_historical_get", offline)
        with caplog.at_level(logging.WARNING):
            assert _filtered(self._pairs(), exclude_tags=("Soccer",), listing_client=MagicMock()) == []
        assert "Kalshi's /series listing could not be read and no cached copy exists" in (
            caplog.text)

    def test_a_name_no_series_carries_is_warned_as_a_typo(self, caplog):
        _seed_series_listing(self.LISTING)
        with caplog.at_level(logging.WARNING):
            # A misspelt exclusion excludes nothing (the series the listing
            # lacks are left out under any exclusion)
            assert self._tickers(_filtered(self._pairs(), exclude_categories=("Sprots",))) == \
                self.ALL[:6]
        assert ("Excluded category 'Sprots' names no category in Kalshi's listing of 6 "
                "series, nor any this run's pairs were filed under — check the spelling; it "
                "excludes nothing") in caplog.text
        caplog.clear()
        # A dashboard Exclude tags option ("category · tag") is a tag tied to its
        # category: it leaves out that tag of that category and draws no warning
        with caplog.at_level(logging.WARNING):
            assert self._tickers(_filtered(self._pairs(), exclude_categories=("Politics",),
                                           exclude_tags=("Sports · Soccer",))) == [
                "KXNCAAMBGAME-26JAN13WIUEIU", "KXBRENTW-26SEP19", "KXMVECROSSCATEGORY-S2026X"]
        assert "check the spelling" not in caplog.text
        caplog.clear()
        # A real name draws no warning, even when it matches no pair this run
        with caplog.at_level(logging.WARNING):
            _filtered([_filter_pair("KXBRENTW-1")], exclude_categories=("Politics",),
                      exclude_tags=("congress",))
        assert "check the spelling" not in caplog.text

    # A listing with two categories that share a first tag, and one more category
    TIED_LISTING = {
        "KXFEDDECISION": ["Economics", ["Fed"]],
        "KXBRENTW": ["Economics", ["Oil & Gas"]],
        "KXNCAAMBGAME": ["Sports", ["Basketball"]],
        "KXUCLGAME": ["Sports", ["Soccer"]],
        "KXHKANE": ["Economics", ["Soccer"]],
        "KXFISAEXTEND": ["Politics", ["Congress"]],
    }
    TIED_EVENTS = ("KXFEDDECISION-26DEC", "KXBRENTW-26SEP19", "KXNCAAMBGAME-26JAN13WIUEIU",
                   "KXUCLGAME-26APR14ATMBAR", "KXHKANE-26", "KXFISAEXTEND-26")

    def _tied(self, excluded, tags) -> list:
        """The TIED_EVENTS tickers the filter keeps over TIED_LISTING."""
        _seed_series_listing(self.TIED_LISTING)
        pairs = [_filter_pair(e) for e in self.TIED_EVENTS]
        return self._tickers(_filtered(pairs, exclude_categories=excluded, exclude_tags=tags))

    def test_a_tied_tag_excludes_its_tag_in_its_own_category_alone(self, caplog):
        # Economics in full, Sports less Basketball; Politics is excluded
        with caplog.at_level(logging.INFO):
            kept = self._tied(("Politics",), ("Sports · Basketball",))
        assert kept == ["KXFEDDECISION-26DEC", "KXBRENTW-26SEP19",
                        "KXUCLGAME-26APR14ATMBAR", "KXHKANE-26"]
        assert ("Category/tag filter (exclude categories Politics; exclude tags "
                "Sports · Basketball): kept 4 of 6 candidate pairs — dropped "
                "Sports · Basketball 1, Politics · Congress 1") in caplog.text
        assert "check the spelling" not in caplog.text
        # Case does not matter in either half, nor in the excluded categories
        assert self._tied(("POLITICS",), ("SPORTS · basketball",)) == kept
        # With nothing excluded, a tied tag leaves out its own category's tag alone
        assert self._tied(None, ("Sports · Basketball",)) == [
            "KXFEDDECISION-26DEC", "KXBRENTW-26SEP19", "KXUCLGAME-26APR14ATMBAR",
            "KXHKANE-26", "KXFISAEXTEND-26"]
        # Two tags tied to one category
        assert self._tied(("Politics",), ("Sports · Basketball", "Sports · Soccer")) == [
            "KXFEDDECISION-26DEC", "KXBRENTW-26SEP19", "KXHKANE-26"]
        # A tag tied to one category leaves out nothing under another that shares it
        assert self._tied(("Politics",), ("Sports · Soccer", "Economics · Fed")) == [
            "KXBRENTW-26SEP19", "KXNCAAMBGAME-26JAN13WIUEIU", "KXHKANE-26"]
        # A tied tag in an excluded category is allowed, and leaves out nothing more
        assert self._tied(("Sports",), ("Sports · Basketball",)) == self._tied(("Sports",),
                                                                               None)

    def test_a_plain_tag_and_a_tied_tag_together(self):
        # The plain tag is left out under every category; the tied one in its own alone
        assert self._tied(None, ("Soccer", "Sports · Basketball")) == [
            "KXFEDDECISION-26DEC", "KXBRENTW-26SEP19", "KXFISAEXTEND-26"]
        assert self._tied(("Sports",), ("Congress", "Economics · Fed")) == [
            "KXBRENTW-26SEP19", "KXHKANE-26"]

    def test_a_tied_tag_no_series_carries_is_warned_as_a_typo(self, caplog):
        # A misspelt tag half: it excludes nothing
        with caplog.at_level(logging.WARNING):
            assert self._tied(("Politics",), ("Sports · Baskteball",)) == [
                "KXFEDDECISION-26DEC", "KXBRENTW-26SEP19", "KXNCAAMBGAME-26JAN13WIUEIU",
                "KXUCLGAME-26APR14ATMBAR", "KXHKANE-26"]
        assert ("Excluded tag 'Sports · Baskteball' is no series' category and first tag in "
                "Kalshi's listing of 6 series, nor any this run's pairs were filed under — "
                "check the spelling; it excludes nothing") in caplog.text
        assert caplog.text.count("check the spelling") == 1
        caplog.clear()
        # A real tag tied to a category that has no such tag is a typo too
        with caplog.at_level(logging.WARNING):
            assert self._tied(("Economics",), ("Politics · Soccer",)) == [
                "KXNCAAMBGAME-26JAN13WIUEIU", "KXUCLGAME-26APR14ATMBAR", "KXFISAEXTEND-26"]
        assert ("Excluded tag 'Politics · Soccer' is no series' category and first tag"
                in caplog.text)
        assert caplog.text.count("check the spelling") == 1
        caplog.clear()
        # A misspelt plain tag too
        with caplog.at_level(logging.WARNING):
            assert self._tied(None, ("Baskteball",)) == list(self.TIED_EVENTS)
        assert ("Excluded tag 'Baskteball' is no series' first tag in Kalshi's listing of 6 "
                "series, nor any this run's pairs were filed under — check the spelling; it "
                "excludes nothing") in caplog.text
        caplog.clear()
        # A real pair of labels draws none, in any case, even when no pair is filed there
        with caplog.at_level(logging.WARNING):
            _seed_series_listing(self.TIED_LISTING)
            _filtered([_filter_pair("KXFISAEXTEND-26")], exclude_categories=("economics",),
                      exclude_tags=("SPORTS · soccer", "Basketball"))
        assert caplog.text == ""

    def test_a_tied_tag_filed_only_by_a_fallback_is_not_a_typo(self, caplog):
        # A series the listing lacks is filed under its ticker-prefix label and
        # "General": only this run's filing knows that pair of labels. The
        # pair itself is left out (its real tag is not known)
        _seed_series_listing(self.TIED_LISTING)
        category = infer_category("KXBTCD-26SEP1517")
        pairs = [_filter_pair("KXBTCD-26SEP1517"), _filter_pair("KXUCLGAME-26APR14ATMBAR")]
        with caplog.at_level(logging.WARNING):
            kept = _filtered(pairs, exclude_tags=(f"{category} · General",))
        assert self._tickers(kept) == ["KXUCLGAME-26APR14ATMBAR"]
        assert "check the spelling" not in caplog.text
        assert "1 candidate pairs left out because their series is not in" in caplog.text

    def test_tied_tags_keep_nothing_without_a_listing(self, caplog):
        with caplog.at_level(logging.WARNING):
            assert _filtered(self._pairs(), exclude_categories=("Politics",),
                             exclude_tags=("Sports · Soccer",)) == []
        assert ("Category/tag filter (exclude categories Politics; exclude tags "
                "Sports · Soccer) is set but no cached copy exists") in caplog.text
        assert "this run trades none" in caplog.text

    def test_random_filters_keep_what_two_exclusions_say(self):
        # Random filters, plain and tied tags: a pair is kept when its category
        # is not excluded, its tag is excluded neither plainly nor tied to its
        # category, and, with anything excluded, its series is listed
        listing = {**self.LISTING, **self.TIED_LISTING}
        _seed_series_listing(listing)
        series = {t: (c, tuple(tags)) for t, (c, tags) in listing.items()}
        pairs = self._pairs() + [_filter_pair(e) for e in self.TIED_EVENTS]
        labels = [main._pair_labels(p, series) for p in pairs]
        cat_pool = sorted({c for c, _ in labels} | {"World"})
        tag_pool = sorted({t for _, t in labels} | {"Hockey"}) + sorted(
            {f"{c} · {t}" for c, t in labels} | {"World · Fed"})
        rng = random.Random(7)

        def draw(pool):
            if rng.random() < 0.3:
                return None
            names = rng.sample(pool, rng.randint(1, 3))
            return tuple(rng.choice((n, n.upper(), n.lower())) for n in names)

        kept_total = 0
        for _ in range(300):
            excluded, tags = draw(cat_pool), draw(tag_pool)
            out = {c.casefold() for c in excluded or ()}
            plain = {t.casefold() for t in tags or () if " · " not in t}
            tied = {tuple(x.casefold() for x in t.split(" · ", 1))
                    for t in tags or () if " · " in t}
            anything = excluded is not None or tags is not None
            expected = [p for p, (c, t) in zip(pairs, labels, strict=True)
                        if c.casefold() not in out and t.casefold() not in plain
                        and (c.casefold(), t.casefold()) not in tied
                        and (not anything or historical.series_ticker(
                            p.market_a.event_ticker) in series)]
            kept = _filtered(pairs, exclude_categories=excluded, exclude_tags=tags)
            assert [id(p) for p in kept] == [id(p) for p in expected], (excluded, tags)
            kept_total += len(kept)
        assert 0 < kept_total < 300 * len(pairs)

    def test_a_fallback_tag_is_not_a_typo_when_no_listed_series_is_untagged(self, caplog):
        # "General" also files a series the listing lacks: with no untagged listed
        # series, only this run's filing knows it, so it draws no typo warning
        # (the unlisted pair itself is left out, its real tag not known)
        _seed_series_listing({"KXBRENTW": ["Commodities", ["Oil & Gas"]]})
        pairs = [_filter_pair("KXBRENTW-26SEP19"), _filter_pair("KXNOTLISTED-1")]
        with caplog.at_level(logging.WARNING):
            assert self._tickers(_filtered(pairs, exclude_tags=("general",))) == [
                "KXBRENTW-26SEP19"]
        assert "check the spelling" not in caplog.text

    def test_dev_reads_the_cached_listing_only_however_old(self, monkeypatch, caplog):
        # Recorded as well as raised: load_series_categories turns a raise into a WARNING
        requests = []

        def no_request(client, path, **params):
            requests.append((client, path))
            raise AssertionError("a request was made with no listing client")

        monkeypatch.setattr(historical, "_historical_get", no_request)
        _seed_series_listing(self.LISTING, fetched_at=datetime(2020, 1, 1, tzinfo=UTC))
        with caplog.at_level(logging.WARNING):
            assert "KXBRENTW-26SEP19" not in self._tickers(
                _filtered(self._pairs(), exclude_categories=("Commodities",)))
        assert requests == []
        assert "Series category listing unavailable" not in caplog.text

    def test_prod_refreshes_a_stale_listing_with_its_own_client(self, monkeypatch):
        # Stale: KXBRENTW as Sports, KXUCLGAME not listed (so left out under
        # an exclusion); fresh: KXBRENTW as Commodities, KXUCLGAME as Sports
        _seed_series_listing({"KXBRENTW": ["Sports", ["Soccer"]]},
                             fetched_at=datetime(2020, 1, 1, tzinfo=UTC))
        clients = []

        def fresh(client, path, **params):
            clients.append(client)
            return {"series": [{"ticker": "KXBRENTW", "category": "Commodities",
                                "tags": ["Oil & Gas"]},
                               {"ticker": "KXUCLGAME", "category": "Sports",
                                "tags": ["Soccer"]}]}

        monkeypatch.setattr(historical, "_historical_get", fresh)
        client = MagicMock()
        out = _filtered(self._pairs(), exclude_categories=("Commodities",),
                        listing_client=client)
        assert self._tickers(out) == ["KXUCLGAME-26APR14ATMBAR"]
        assert clients == [client]

    # A copy of test_dashboard.py's TestReturnsByCategory.SERIES: importing a
    # test class would make pytest collect it twice
    DASHBOARD_SERIES = {
        "KXNCAAMBGAME": ("Sports", ("Basketball",)),
        "KXUCLGAME": ("Sports", ("Soccer", "Europe")),
        "KXFISAEXTEND": ("Politics", ("Congress",)),
        "KXSCOTUSLAST": ("Politics", ()),
        "KXMVECROSSCATEGORY": ("", ()),
    }

    @staticmethod
    def _trade(event_ticker: str) -> BacktestTrade:
        """A BacktestTrade carrying market A's event ticker and its infer_category label."""
        return BacktestTrade(
            pair_type="time_series", ticker_a="A", ticker_b="B", title_a="Q", title_b="Q",
            category=infer_category(event_ticker), entry_date=date(2026, 1, 5),
            exit_date=date(2026, 1, 12), entry_pA=0.5, entry_pB=0.4, entry_nA=0.5,
            entry_nB=0.6, n=1, total_cost=0.9, fees=0.02, outcome_a="yes", outcome_b="yes",
            actual_payoff=1.0, profit=0.08, profit_ratio=0.1, monthly_profit_ratio=0.4,
            kelly_fraction=0.1, expected_payoff=0.08, slippage=0.0, holding_days=7,
            balance_at_entry=1000.0, event_ticker=event_ticker,
        )

    def test_it_files_every_pair_as_the_dashboard_files_the_trade(self):
        # For each (category, tag) the dashboard files a trade under, the filter
        # keeps exactly those pairs (this map spells no tag two ways; the next
        # test covers one that does)
        _seed_series_listing({t: [c, list(tags)] for t, (c, tags) in
                              self.DASHBOARD_SERIES.items()})
        events = ["KXNCAAMBGAME-26JAN13WIUEIU", "KXUCLGAME-26APR14ATMBAR", "KXSCOTUSLAST-26",
                  "KXFISAEXTEND-26", "KXMVECROSSCATEGORY-S2026X",
                  "KXMVECROSSCATEGORY0-S2026Y", "KXBTCD-26SEP1517", "KXNOTLISTED-1", ""]
        pairs = [_filter_pair(e) for e in events]
        filed: dict = {}
        for event in events:
            category, subcategory = dashboard._trade_category(
                self._trade(event), self.DASHBOARD_SERIES)
            assert subcategory.startswith(f"{category} · ")
            filed.setdefault((category, subcategory[len(category) + 3:]), []).append(event)
        assert len(filed) >= 6
        categories = {c for c, _ in filed}

        def listed(event):
            # Under an exclusion a series the listing lacks is left out
            return historical.series_ticker(event) in self.DASHBOARD_SERIES

        for (category, tag), expected in filed.items():
            # Excluding the tag tied to this category drops exactly its pairs
            # (and, under any exclusion, the series the listing lacks)
            kept = _filtered(pairs, exclude_tags=(f"{category} · {tag}",))
            assert self._tickers(kept) == [e for e in events
                                           if e not in expected and listed(e)], (category, tag)
        # ... and excluding a category drops exactly its trades, whatever the tag
        for category in categories:
            expected = [e for (c, _), es in filed.items() if c != category for e in es
                        if listed(e)]
            kept = _filtered(pairs, exclude_categories=(category,))
            assert sorted(self._tickers(kept)) == sorted(expected), category

    def test_a_tag_is_matched_under_every_category_and_in_any_case(self):
        # A plain tag is matched under every category, where a dashboard
        # Exclude tags option belongs to one category; and every tag,
        # plain or tied, is matched in any letter case, where the options are
        # case-exact
        listing = {"KXCLUBWC": ["Sports", ["Soccer"]], "KXHKANE": ["Economics", ["Soccer"]],
                   "KXANIMEB": ["Entertainment", ["Anime Awards"]],
                   "ANIMEB": ["Entertainment", ["Anime awards"]]}
        _seed_series_listing(listing)
        events = ["KXCLUBWC-1", "KXHKANE-1", "KXANIMEB-1", "ANIMEB-1"]
        pairs = [_filter_pair(e) for e in events]
        series = {t: (c, tuple(tags)) for t, (c, tags) in listing.items()}
        # Four Exclude tags options on the page ...
        assert [dashboard._trade_category(self._trade(e), series)[1] for e in events] == [
            "Sports · Soccer", "Economics · Soccer", "Entertainment · Anime Awards",
            "Entertainment · Anime awards"]
        # ... --exclude-tag "Sports · Soccer" leaves out Sports' Soccer alone;
        # --exclude-tag Soccer leaves out every category's Soccer series
        assert self._tickers(_filtered(pairs, exclude_tags=("Sports · Soccer",))) == [
            "KXHKANE-1", "KXANIMEB-1", "ANIMEB-1"]
        assert self._tickers(_filtered(pairs, exclude_tags=("Soccer",))) == [
            "KXANIMEB-1", "ANIMEB-1"]
        # ... and either spelling of one tag leaves out both options' series
        for spelling in ("Anime Awards", "Anime awards"):
            assert self._tickers(_filtered(pairs, exclude_tags=(spelling,))) == [
                "KXCLUBWC-1", "KXHKANE-1"]
            # ... tied to its category too
            assert self._tickers(_filtered(
                pairs, exclude_tags=(f"entertainment · {spelling}",))) == [
                "KXCLUBWC-1", "KXHKANE-1"]

    def test_dashboard_and_live_filter_share_one_filing_rule(self):
        assert dashboard._series_labels is historical.series_labels
        assert main.series_labels is historical.series_labels

    def test_a_listing_handed_in_is_used_and_not_read_again(self, monkeypatch, caplog):
        # _run_prod reads the listing once for its run result and hands it on
        def no_read(*args, **kwargs):
            raise AssertionError("the listing was read although one was handed in")

        monkeypatch.setattr(main, "load_series_categories", no_read)
        listing = {t: (c, tuple(tags)) for t, (c, tags) in self.LISTING.items()}
        settings = LiveSettings(tier_floors=True, spread_band=(0.0, 1.0), interval_discount=0.75,
                                size_cap=0.2, exclude_categories=("sports",))
        with caplog.at_level(logging.INFO):
            out = main._filter_by_category(self._pairs(), settings, MagicMock(),
                                           series_categories=listing)
        assert self._tickers(out) == self.ALL[2:6]
        assert "kept 4 of 10 candidate pairs" in caplog.text
        # No filter set: the pairs come back untouched, whatever is handed in
        pairs = self._pairs()
        no_filter = LiveSettings(tier_floors=True, spread_band=(0.0, 1.0), interval_discount=0.75,
                                 size_cap=0.2)
        assert main._filter_by_category(pairs, no_filter, MagicMock(),
                                        series_categories=listing) is pairs
        # An empty listing handed in is no listing: nothing is kept, and it says why
        caplog.clear()
        with caplog.at_level(logging.WARNING):
            assert main._filter_by_category(self._pairs(), settings, MagicMock(),
                                            series_categories={}) == []
        assert "Kalshi's /series listing could not be read and no cached copy exists" in (
            caplog.text)

    def test_pair_labels_files_a_pair_by_its_market_a_series(self):
        listing = {t: (c, tuple(tags)) for t, (c, tags) in self.LISTING.items()}
        assert main._pair_labels(_filter_pair("KXNCAAMBGAME-26JAN13WIUEIU"), listing) == (
            "Sports", "Basketball")
        assert main._pair_labels(_filter_pair("KXSCOTUSLAST-26"), listing) == (
            "Politics", "General")
        # A series the listing lacks: its ticker-prefix label, and "General"
        assert main._pair_labels(_filter_pair("KXBTCD-26SEP1517"), listing) == (
            infer_category("KXBTCD-26SEP1517"), "General")


class TestSetupLogging:
    def test_setup_logging_has_console_and_file_handlers(self, tmp_path):
        root = logging.getLogger()
        saved_handlers = root.handlers[:]
        saved_level = root.level
        root.handlers = []
        try:
            log_path = tmp_path / "x.log"
            main._setup_logging(log_path)

            handler_types = [type(h) for h in root.handlers]
            assert logging.StreamHandler in handler_types
            # RotatingFileHandler, not a plain FileHandler (BS-25) — a
            # scheduler daemon runs this every hour, so the log must rotate
            assert logging.handlers.RotatingFileHandler in handler_types
            # Exactly one of each — basicConfig should not have added extras
            assert sum(1 for h in root.handlers if type(h) is logging.StreamHandler) == 1
            assert sum(1 for h in root.handlers if isinstance(h, logging.FileHandler)) == 1

            # delay=True: the file must not be created until a record is emitted
            assert not log_path.exists()
            logging.getLogger("test_setup_logging").info("trigger the delayed file open")
            assert log_path.exists()
        finally:
            for h in root.handlers:
                h.close()
            root.handlers = saved_handlers
            root.level = saved_level


# ═══════════════════════════════════════════════════════════════════════════
# Live-shape replay suite — end-to-end _run_dev / _run_prod runs against a
# MagicMock client wired with current-generation (2026-08+) Kalshi payload
# shapes only: yes_sub_title (no "subtitle" key), *_dollars price strings,
# balance_breakdown shard entries, position_fp counts, and orderbook_fp
# dollar-string book levels. This exercises the real scanner ingest/pairing,
# real strategy sizing, and real trader execution (mocked at the HTTP
# boundary only) — the closest offline substitute for a live smoke test.
#
# Fixed 4-group market set built by _live_shape_client(). Every group is a
# time-series pair: one question asked at two cumulative "by <date>"
# deadlines, on two events of one series. Its earlier market (market A)
# closes at _CLOSE and its later one (market B) ten days later, at
# _CLOSE_LATE. A trade buys YES on market A and NO on market B; the NO leg
# is sent first, and it is the leg an unwind closes.
#   Main Event / Will X happen by ...? -> MAIN-EARLY (YES ask 0.10) /
#       MAIN-LATE (YES ask 0.55, NO ask 0.45): the fixed set's one pair with
#       order books, which a replay trades unless main_pair=False leaves it
#       out or the run stops short of buying (for example, it cannot
#       identify a held market, has too little cash, or cannot fund the
#       pair's shard).
#   Tick Event / Will T happen by ...? -> TICK-A (sub-cent tick fields) /
#       TICK-B: the two legs cost 0.99 together (YES on TICK-A at 0.30, NO
#       on TICK-B at 0.69), and the one cent left of the $1 a win pays is
#       less than the fee, so the pair is found but never tradeable: it
#       always appears in scan output but never in a portfolio.
#   Shard Event / Will Y happen by ...? -> SHARD1-A (exchange_index=1) /
#       SHARD1-B (shard 0): a cross-shard pair that IS ingested (market data
#       is cross-shard) but is priced like the tick pair, so it only ever
#       proves ingest tagging, never execution.
#   Held Event / Will H happen by ...? -> HELD-A (held in prod) / HELD-B:
#       priced to trade (YES on HELD-A at 0.50, NO on HELD-B at 0.15), but
#       neither market has an order book here, so the pair never trades. A
#       dev run, which drops no held market, finds it; a prod run, where the
#       account holds HELD-A, does not. Tests that need a pair on these
#       markets to be tradeable add books for them (_HELD_GROUP_BOOKS).
# No two markets share a title.
#
# An OPT-IN fifth group (_live_shape_client(include_time_series=True)) adds
# a second tradeable time-series pair, TS-EARLY (YES 0.30) / TS-LATE (YES
# 0.60, NO 0.40): the pair the held-ladder, add-on, sale and trim replays
# hold, or trade beside the main pair. It defaults OFF because the ingest
# census pins below ({0: 7, 1: 1} / {0: 7}) count the fixed set.
#
# _live_shape_client(yes_leg_shard=...) moves the main pair's YES leg
# (MAIN-EARLY, market A) onto another shard, which is what the cross-shard
# routing and collateral-transfer replays use. main_pair=False leaves the
# main pair out, for a replay whose only orders must be a sale's or another
# pair's.
# ═══════════════════════════════════════════════════════════════════════════

_CLOSE = "2026-12-01T00:00:00Z"
# 10 days after _CLOSE — a short-tier deadline gap (<= SHORT_DEADLINE_GAP_DAYS)
_CLOSE_LATE = "2026-12-11T00:00:00Z"

# The main pair: market A (the earlier deadline, bought YES) and market B
# (the later deadline, bought NO)
_TICKER_MAIN_EARLY = "MAIN-EARLY"
_TICKER_MAIN_LATE = "MAIN-LATE"
_TICKER_TICK_A = "TICK-A"
_TICKER_TICK_B = "TICK-B"
_TICKER_SHARD_A = "SHARD1-A"
_TICKER_SHARD_B = "SHARD1-B"
_TICKER_HELD_A = "HELD-A"
_TICKER_HELD_B = "HELD-B"
_TICKER_TS_EARLY = "TS-EARLY"
_TICKER_TS_LATE = "TS-LATE"
# Titles differ only by their date token, so normalize_title collapses both
# to the same key (a time-series group).
_TITLE_TS_EARLY = "Will Z happen by December 1, 2026?"
_TITLE_TS_LATE = "Will Z happen by December 11, 2026?"

_TICK_PRICE_RANGES = [
    {"start": "0", "end": "0.01", "step": "0.0001"},
    {"start": "0.01", "end": "0.99", "step": "0.001"},
    {"start": "0.99", "end": "1", "step": "0.0001"},
]

# Live-shape balance payload (2026-08-14 shard scoping): shard 0 holds
# $250.00 and shard 1 holds $9,999.00 of cash. The run's cash is the
# BREAKDOWN's sum (1024900 cents = $10,249.00), deliberately != the
# $10,250.00 top-level balance_dollars aggregate, so the replay proves the
# breakdown sum is the cash the run spends, not the top-level field. Kelly
# sizes on that cash plus portfolio_value, Kalshi's value of the open
# positions — 0 here, as a live reply carries it, so the portfolio value is
# the cash and the run takes the normal path; the reply without the field,
# which sizes on the cash with a WARNING, has a test of its own.
_LIVE_BALANCE_PAYLOAD = {
    "balance": 114,
    "balance_dollars": "10250.0000",
    "balance_breakdown": [
        {"exchange_index": 0, "balance": "250.0000"},
        {"exchange_index": 1, "balance": "9999.0000"},
    ],
    "portfolio_value": 0,
}

# Same shape, but the portfolio value is below MIN_BALANCE_CENTS ($50 = 5000
# cents): cash shard0 $5.00 + shard1 $3.00 = 800 cents, and no open
# positions (portfolio_value 0). Cash on shard 1 is still summed in — the
# gate reads the cash on every shard together plus the positions' value, never
# one shard — so this fixture aborts only because that TOTAL is under the
# minimum; the same cash beside enough positions scans (see
# TestSizesOnPortfolioValue).
_LOW_BALANCE_PAYLOAD = {
    "balance": 1,
    "balance_dollars": "8.0000",
    "balance_breakdown": [
        {"exchange_index": 0, "balance": "5.0000"},
        {"exchange_index": 1, "balance": "3.0000"},
    ],
    "portfolio_value": 0,
}

# Everything on shard 0, nothing on shard 1 — the collateral-transfer replays
# put the main pair's YES leg (MAIN-EARLY, market A) on shard 1, so its cash
# requirement is a pure deficit that only an intra-exchange transfer out of
# shard 0's surplus can cover.
_SHARD1_EMPTY_BALANCE = {
    "balance": 114,
    "balance_dollars": "10000.0000",
    "balance_breakdown": [
        {"exchange_index": 0, "balance": "10000.0000"},
        {"exchange_index": 1, "balance": "0.0000"},
    ],
}

# What the account reads back AFTER a transfer settles — trader's settlement
# poll re-reads the balance through auth.read_shard_balances, so this is how the
# replay proves the money landed before any order relies on it.
_SHARD1_SETTLED_BALANCE = {
    "balance": 114,
    "balance_dollars": "10000.0000",
    "balance_breakdown": [
        {"exchange_index": 0, "balance": "5000.0000"},
        {"exchange_index": 1, "balance": "5000.0000"},
    ],
}

# Funds parked on an advertised, trading-active shard that produced ZERO
# ingested markets — the one coverage gap check_shard_coverage calls CRITICAL.
_SHARD2_FUNDED_BALANCE = {
    "balance": 114,
    "balance_dollars": "10349.0000",
    "balance_breakdown": [
        {"exchange_index": 0, "balance": "250.0000"},
        {"exchange_index": 1, "balance": "9999.0000"},
        {"exchange_index": 2, "balance": "100.0000"},
    ],
}


def _stub_ingest() -> list:
    """One market-shaped stand-in for "ingest returned something".

    Tests that stub the pair finders out still have to hand _run_dev/_run_prod
    a NON-empty ingest: a run whose ingest produced zero markets scanned
    nothing and is now reported as a blind run (EXIT_NO_TRADEABLE_SHARDS,
    VI-02), and "zero ingested markets but the finder returned pairs" is not
    a shape the live pipeline can ever take. Only .ticker (prod's held-ticker
    filter) and .exchange_index (the coverage census) are read on those
    stubbed paths.
    """
    return [SimpleNamespace(ticker="STUB-INGEST-MKT", exchange_index=DEFAULT_EXCHANGE_INDEX)]


def _fake_fetch(markets: list):
    """A stand-in for scanner.fetch_open_events_with_markets that returns `markets`.

    Like the real fetch, it reports what it read through `ingest_out` (every
    market it returns, none left out), which _run_dev and _run_prod hand to
    the shard coverage check and the blind-run check.
    """
    def fetch(client, inactive_shards=None, **kwargs):
        ingest = kwargs.get("ingest_out")
        if ingest is not None:
            ingest["read"] = len(markets)
            ingest["read_shards"] = {m.exchange_index for m in markets}
            ingest["never_paired"] = 0
        return markets
    return fetch


def _status_entry(
    idx: int, *, trading_active: bool = True, transfers_active: bool = True,
    description: str = "Main",
) -> dict:
    """One entry of GET /exchange/status's exchange_index_statuses array."""
    return {
        "exchange_index": idx,
        "trading_active": trading_active,
        "exchange_active": True,
        "intra_exchange_transfers_active": transfers_active,
        "description": description,
    }


def _status_payload(*entries: dict) -> dict:
    """A full GET /exchange/status body wrapping the given shard entries."""
    return {
        "exchange_active": True,
        "trading_active": True,
        "exchange_index_statuses": list(entries),
    }


# Default advertised topology: shards 0 and 1, both trading and both accepting
# intra-exchange transfers — matching the fixed market set, which spans exactly
# those two shards.
_EXCHANGE_STATUS_PAYLOAD = _status_payload(
    _status_entry(0, description="Main"),
    _status_entry(1, description="Combos"),
)


def _raw_json_response(payload: dict, status: int = 200, reason: str = "OK") -> SimpleNamespace:
    """Raw-response stand-in matching every *_without_preload_content call and
    a hand-built rest_client.request call. reason/getheaders are what
    ApiException.from_response reads off a real RESTResponse on the non-2xx
    path (see test_http.py's TestSignedRequestJson._response)."""
    return SimpleNamespace(
        status=status,
        data=json.dumps(payload).encode("utf-8"),
        reason=reason,
        getheaders=lambda: {},
    )


def _mk_market(
    ticker: str,
    event_ticker: str,
    title: str,
    sub: str,
    yes_ask: str,
    no_ask: str,
    *,
    exchange_index: int = 0,
    price_level_structure: str = "",
    price_ranges: list | None = None,
    close_time: str = _CLOSE,
) -> dict:
    """One raw market JSON dict in the current (2026-08+) wire shape: no
    "subtitle" key at all (only yes_sub_title), *_dollars price strings, and
    an explicit exchange_index. `close_time` defaults to _CLOSE, the earlier
    deadline of every pair in the fixed market set; each pair's later market
    passes _CLOSE_LATE."""
    d = {
        "ticker": ticker,
        "event_ticker": event_ticker,
        "title": title,
        "yes_sub_title": sub,
        "status": "active",
        "close_time": close_time,
        "yes_ask_dollars": yes_ask,
        "no_ask_dollars": no_ask,
        # The YES bid is 1 minus the NO ask, as a real book quotes it
        "yes_bid_dollars": str(round(1.0 - float(no_ask), 4)),
        "price_level_structure": price_level_structure,
        "exchange_index": exchange_index,
    }
    if price_ranges is not None:
        d["price_ranges"] = price_ranges
    return d


def _ev(title: str, market: dict) -> dict:
    return {"title": title, "markets": [market]}


def _build_events(yes_leg_shard: int = 0, include_time_series: bool = False,
                  main_pair: bool = True) -> list:
    """The fixed market set described in the suite header, as the events page lists it.

    Each pair's two markets are two events of two series (MAINEVT-EARLY /
    MAINEVTB-LATE, TICKEVT-EARLY / TICKEVTB-LATE, ...), with one event title
    and titles that differ only by the deadline. The time-series finder never
    pairs two events of ONE series that share an event title (the one-series
    rule, SW-03), so a pair on two events is the same question listed by two
    series. A listing that files a pair's earlier series files its later one
    the same way, so a market filter keeps or drops both legs together.

    Args:
        yes_leg_shard (int): exchange_index of the main pair's YES leg
            (MAIN-EARLY, market A); 1 makes the one selectable trade a
            cross-shard one. 0 by default.
        include_time_series (bool): Whether to append the opt-in TS-EARLY /
            TS-LATE pair. Off by default, so the ingest census pins on the
            fixed set stay exact.
        main_pair (bool): Whether to list the main pair (MAIN-EARLY /
            MAIN-LATE). On by default; off leaves the fixed set no pair that
            can trade, so only the opt-in pair or one the caller adds can.

    Returns:
        list: The events, each {"title", "markets"} with one market.
    """
    events = [
        # The fixed set's one pair with order books: YES on MAIN-EARLY at
        # 0.10 and NO on MAIN-LATE at 0.45, a 0.45 YES-ask gap (0.55 - 0.10)
        _ev("Main Event", _mk_market(
            _TICKER_MAIN_EARLY, "MAINEVT-EARLY", "Will X happen by December 1, 2026?",
            "Outcome Main", "0.10", "0.90", price_level_structure="linear_cent",
            exchange_index=yes_leg_shard,
        )),
        _ev("Main Event", _mk_market(
            _TICKER_MAIN_LATE, "MAINEVTB-LATE", "Will X happen by December 11, 2026?",
            "Outcome Main", "0.55", "0.45", price_level_structure="linear_cent",
            close_time=_CLOSE_LATE,
        )),
        # Found but never tradeable: YES on TICK-A at 0.30 plus NO on TICK-B
        # at 0.69 leaves one cent, less than the fee
        _ev("Tick Event", _mk_market(
            _TICKER_TICK_A, "TICKEVT-EARLY", "Will T happen by December 1, 2026?", "Outcome",
            "0.30", "0.70", price_level_structure="center_deci_edge_centi_cent",
            price_ranges=_TICK_PRICE_RANGES,
        )),
        _ev("Tick Event", _mk_market(
            _TICKER_TICK_B, "TICKEVTB-LATE", "Will T happen by December 11, 2026?", "Outcome",
            "0.60", "0.69", close_time=_CLOSE_LATE,
        )),
        # The same: YES on SHARD1-A (shard 1) at 0.25 plus NO on SHARD1-B at 0.74
        _ev("Shard Event", _mk_market(
            _TICKER_SHARD_A, "SHARDEVT-EARLY", "Will Y happen by December 1, 2026?", "Outcome",
            "0.25", "0.75", exchange_index=1,
        )),
        _ev("Shard Event", _mk_market(
            _TICKER_SHARD_B, "SHARDEVTB-LATE", "Will Y happen by December 11, 2026?", "Outcome",
            "0.55", "0.74", close_time=_CLOSE_LATE,
        )),
        # YES on HELD-A at 0.50 and NO on HELD-B at 0.15: priced to trade,
        # but neither market has an order book here, so the pair never
        # trades; in prod the account holds HELD-A, so it is not even found
        _ev("Held Event", _mk_market(
            _TICKER_HELD_A, "HELDEVT-EARLY", "Will H happen by December 1, 2026?", "Outcome",
            "0.50", "0.50",
        )),
        _ev("Held Event", _mk_market(
            _TICKER_HELD_B, "HELDEVTB-LATE", "Will H happen by December 11, 2026?", "Outcome",
            "0.85", "0.15", close_time=_CLOSE_LATE,
        )),
    ]
    if not main_pair:
        events = events[2:]
    if include_time_series:
        # The 2026-09 flow-through fixture: the LATER contract's YES ask (0.60)
        # sits 0.30 above the earlier's (0.30) — a short-tier gap (10 days,
        # threshold 15%) — so the bot buys YES on TS-EARLY at pA=0.30 and NO on
        # TS-LATE at nB=0.40. Same event title, on two events of two series
        # (EVT and EVTB), since two events of one series sharing an event
        # title never pair.
        events.extend([
            _ev("TS Event", _mk_market(
                _TICKER_TS_EARLY, "EVT-TS-EARLY", _TITLE_TS_EARLY, "Outcome",
                "0.30", "0.70", price_level_structure="linear_cent",
            )),
            _ev("TS Event", _mk_market(
                _TICKER_TS_LATE, "EVTB-TS-LATE", _TITLE_TS_LATE, "Outcome",
                "0.60", "0.40", price_level_structure="linear_cent",
                close_time=_CLOSE_LATE,
            )),
        ])
    return events


def _raw_events_page(events: list, cursor: str | None = None) -> SimpleNamespace:
    return _raw_json_response({"events": events, "cursor": cursor})


# Orderbook depth for the two tradeable time-series pairs, matching the
# market list's asks above (see scanner._bids_to_ask_levels). Buying side S
# on a market consumes that market's OPPOSITE-side bids. The earlier market
# (a YES buy) serves NO bids that give its YES ask, and a YES bid at that same
# price gives its NO ask: a book with no width, whose midpoint the mid spread
# reads. The later market (a NO buy) serves YES bids that give its NO ask, and
# a NO bid that gives the reference YES ask enrichment needs (at its own YES
# bid: uncrossed). So MAIN-EARLY's NO bids at 0.90 give YES asks of 0.10,
# MAIN-LATE's YES bids at 0.55 give NO asks of 0.45 and its NO bid at 0.45 the
# YES ask of 0.55: a mid spread of 0.45. TS-EARLY's NO bids at 0.70 give YES
# asks of 0.30, TS-LATE's YES bids at 0.60 give NO asks of 0.40 and its NO bid
# at 0.40 the YES ask of 0.60: a mid spread of 0.30. Each mid spread is the
# pair's YES-ask gap. 100 contracts each — the depth cap the replay pins.
_ORDERBOOK_PAYLOADS = {
    _TICKER_MAIN_EARLY: {"orderbook_fp": {"yes_dollars": [["0.10", "100"]],
                                          "no_dollars": [["0.90", "100"]]}},
    _TICKER_MAIN_LATE: {"orderbook_fp": {"yes_dollars": [["0.55", "100"]],
                                         "no_dollars": [["0.45", "100"]]}},
    _TICKER_TS_EARLY: {"orderbook_fp": {"yes_dollars": [["0.30", "100"]],
                                        "no_dollars": [["0.70", "100"]]}},
    _TICKER_TS_LATE: {"orderbook_fp": {"yes_dollars": [["0.60", "100"]],
                                       "no_dollars": [["0.40", "100"]]}},
}


def _orderbook_side_effect(ticker: str) -> SimpleNamespace:
    payload = _ORDERBOOK_PAYLOADS.get(
        ticker, {"orderbook_fp": {"yes_dollars": [], "no_dollars": []}}
    )
    return _raw_json_response(payload)


def _positions_side_effect(held_payload: dict, lookup_map: dict):
    """Dispatches get_positions_without_preload_content calls: a "ticker"
    kwarg means trader._position_count's per-ticker lookup; otherwise it's
    scanner.get_held_positions' paginated listing.

    A lookup_map value may be a single payload (every read of that ticker sees
    it) or a LIST of payloads consumed in order, which is what models a
    position CHANGING across reads. trader attributes an ambiguous fill by
    DELTA, never by the absolute holding, so a leg whose fill must read as
    "filled" needs a baseline read (taken before either order is submitted)
    followed by a post-exception read that differs by exactly the leg's count.
    The last entry of a list repeats once exhausted."""
    sequences = {t: list(v) for t, v in lookup_map.items() if isinstance(v, list)}

    def _effect(**kwargs):
        if "ticker" in kwargs:
            ticker = kwargs["ticker"]
            if ticker in sequences:
                seq = sequences[ticker]
                payload = seq.pop(0) if len(seq) > 1 else seq[0]
            else:
                payload = lookup_map.get(ticker, {"market_positions": []})
            # A callable entry is resolved at read time, so a payload can be
            # derived from what was actually submitted rather than hardcoding
            # a count the Kelly sizing might change
            if callable(payload):
                payload = payload()
        else:
            payload = held_payload
        return _raw_json_response(payload)

    return _effect


def _balance_side_effect(first: dict, later: dict | None):
    """Programs get_balance_without_preload_content. The FIRST read (the one
    _run_prod sizes on) returns `first`; every later read — trader's transfer
    settlement poll, then the post-trade balance — returns `later`, which is
    how a replay models funds actually landing on a shard."""
    state = {"n": 0}

    def _effect(*args, **kwargs):
        state["n"] += 1
        if later is None or state["n"] == 1:
            return _raw_json_response(first)
        return _raw_json_response(later)

    return _effect


def _order_side_effect(fill_pattern: list):
    """Programs client.rest_client.request for a sequence of V2 order POSTs.

    Each tag in fill_pattern is "full" (fills the exact requested count,
    read back from the submitted body so the response is always self-
    consistent regardless of the sized contract count), "kill" (a 2xx with
    fill_count 0), "fok_kill" (the HTTP 409 fill_or_kill_insufficient_resting_volume
    error the exchange really sends when it kills a fill-or-kill), or "error"
    (HTTP 500, exercising the ambiguous-response path)."""
    state = {"i": 0}

    def _effect(verb, url, headers=None, body=None):
        idx = state["i"]
        state["i"] += 1
        tag = fill_pattern[idx]
        if tag == "error":
            return _raw_json_response(
                {"error": "internal"}, status=500, reason="Internal Server Error"
            )
        if tag == "fok_kill":
            return _raw_json_response(
                {
                    "error": {
                        "code": "fill_or_kill_insufficient_resting_volume",
                        "message": "fill or kill insufficient resting volume",
                    }
                },
                status=409, reason="Conflict",
            )
        requested = int(Decimal(body["count"]))
        fill = requested if tag == "full" else 0
        payload = {"order": {"order_id": f"ord-{idx}", "fill_count": fill, "remaining_count": 0}}
        return _raw_json_response(payload)

    return _effect


def _transfer_and_order_side_effect(fill_pattern: list):
    """client.rest_client.request carries BOTH signed POSTs the live path
    makes — the collateral transfer and the V2 orders — so dispatch on the
    URL. Transfers are accepted with a transfer_id; orders fall through to
    _order_side_effect, whose fill_pattern therefore only counts orders."""
    orders = _order_side_effect(fill_pattern)

    def _effect(verb, url, headers=None, body=None):
        if TRANSFER_PATH in url:
            return _raw_json_response({"transfer_id": "xfer-1"})
        return orders(verb, url, headers=headers, body=body)

    return _effect


def _live_shape_client(
    monkeypatch,
    *,
    balance_payload: dict,
    balance_payload_after: dict | None = None,
    exchange_status_payload: dict | None = _EXCHANGE_STATUS_PAYLOAD,
    yes_leg_shard: int = 0,
    main_pair: bool = True,
    include_held_position: bool = True,
    position_lookup_responses: dict | None = None,
    order_side_effect=None,
    mve_bailout: bool = False,
    include_time_series: bool = False,
    extra_events: tuple = (),
    extra_held: tuple = (),
    held_rows: tuple = (),
    fill_rows: tuple | None = None,
):
    """Build a MagicMock KalshiClient wired end-to-end with current-generation
    payload shapes over the fixed 4-group market set described above.

    Args:
        monkeypatch: pytest's monkeypatch fixture, used to configure
            scanner.INCLUDE_MVE_MARKETS / MVE_MAX_EMPTY_PAGES.
        balance_payload (dict): Body for the FIRST get_balance_without_preload_content
            read — the one prod sizing is based on.
        balance_payload_after (dict | None): Body for every LATER balance read
            (trader's transfer settlement poll, then the post-trade balance).
            None (default) keeps returning balance_payload forever.
        exchange_status_payload (dict | None): Body for
            get_exchange_status_without_preload_content, defaulting to shards
            0 and 1 both trading-active with transfers active. Pass None to
            leave the attribute unwired, which is what every OTHER test module's
            MagicMock client looks like: fetch_json_page then chokes on the
            auto-created MagicMock attribute, scanner.fetch_shard_statuses'
            broad except swallows it, and the run degrades to single-shard
            semantics (see test_unwired_exchange_status_degrades_to_single_shard).
        yes_leg_shard (int): exchange_index for the main pair's YES leg
            (MAIN-EARLY, market A). 0 (default) keeps the pair on one shard;
            1 makes it the cross-shard pair the routing and collateral replays
            need.
        main_pair (bool): Whether the events page carries the main pair
            (MAIN-EARLY / MAIN-LATE). True (default); False leaves a run
            nothing to buy but the opt-in pair and any pair extra_events
            adds, so its only orders are a sale's or those pairs'.
        include_held_position (bool): Whether the account holds HELD-A.
            True (default): a prod run drops HELD-A before pairing, so the
            Held Event pair is never found there.
        position_lookup_responses (dict | None): ticker -> positions body,
            consulted only by trader._position_count's ambiguous-leg lookup.
        order_side_effect: Optional callable for client.rest_client.request
            (see _order_side_effect). Only the V2 live-execution tests need
            this — dry-run and dev paths never submit orders.
        mve_bailout (bool): When True, leaves INCLUDE_MVE_MARKETS at its
            default (True) and shrinks MVE_MAX_EMPTY_PAGES to 1 so the MVE
            pull's bail-out fires almost immediately instead of the loop
            terminating on a None cursor — this is what actually exercises
            the bail-out path rather than the ordinary end-of-listing exit.
            When False (default), INCLUDE_MVE_MARKETS is turned off so the
            MVE loop is skipped entirely — the cleaner setup for every test
            that isn't specifically about the MVE bail-out.
        include_time_series (bool): When True, the events page also carries
            the opt-in later-pricier time-series pair (TS-EARLY / TS-LATE)
            and the orderbook mock serves its depth. MUST default to False:
            the ingest-census pins in the replays count the fixed set.
        extra_events (tuple): More events for the events page, after the rest.
        extra_held (tuple): More tickers the account holds, beside HELD-A.
        held_rows (tuple): More positions-listing rows, each a dict as the
            listing sends it (ticker, position_fp, market_exposure_dollars,
            fees_paid_dollars), after the rest.
        fill_rows (tuple | None): The account's fills listing (_fill_row
            records), served newest first on one page; None leaves it
            unwired, so a read of it fails (scanner.get_fill_times logs a
            WARNING and returns None), as for a client that was never asked.
    """
    if mve_bailout:
        monkeypatch.setattr(scanner_mod, "INCLUDE_MVE_MARKETS", True)
        monkeypatch.setattr(scanner_mod, "MVE_MAX_EMPTY_PAGES", 1)
    else:
        monkeypatch.setattr(scanner_mod, "INCLUDE_MVE_MARKETS", False)

    # A cached /series listing, which every run reads right after the market
    # fetch: a dev run reads this copy, and a production run's fetch is
    # answered with it, so client.rest_client.request serves the order POSTs
    # alone. It lists no series of the fixed set, so a pair is filed by its
    # ticker prefix and every market is charged the full fee; a test seeds its
    # own listing to file pairs or list fee multipliers
    _seed_series_listing({"KXNOTLISTED": ["Other", []]})
    monkeypatch.setattr(historical, "_fetch_series_listing", _fetch_seeded_series_listing)

    client = MagicMock()

    client.get_events_without_preload_content = MagicMock(
        return_value=_raw_events_page(_build_events(
            yes_leg_shard=yes_leg_shard, include_time_series=include_time_series,
            main_pair=main_pair,
        ) + list(extra_events))
    )
    if mve_bailout:
        # A non-None cursor on every page means only the consecutive-empty-
        # page bail-out (not "no cursor left") can end this loop.
        client.get_multivariate_events_without_preload_content = MagicMock(
            return_value=_raw_events_page([], cursor="MVE-CURSOR-1")
        )

    # Per-shard exchange status: read raw, so the run derives real
    # trading_active/transfers_active facts rather than falling back to
    # single-shard semantics.
    if exchange_status_payload is not None:
        client.get_exchange_status_without_preload_content = MagicMock(
            return_value=_raw_json_response(exchange_status_payload)
        )

    client.get_balance_without_preload_content = MagicMock(
        side_effect=_balance_side_effect(balance_payload, balance_payload_after)
    )

    held_payload = {
        "market_positions": (
            [{"ticker": _TICKER_HELD_A, "position_fp": "3.00"}] if include_held_position else []
        ) + [{"ticker": ticker, "position_fp": "2.00"} for ticker in extra_held]
        + list(held_rows),
        "cursor": None,
    }
    client.get_positions_without_preload_content = MagicMock(
        side_effect=_positions_side_effect(held_payload, position_lookup_responses or {})
    )

    client.get_market_orderbook_without_preload_content = MagicMock(
        side_effect=_orderbook_side_effect
    )

    # No order rests on the account (read only by a run about to trim)
    client.get_orders_without_preload_content = MagicMock(
        return_value=_raw_json_response({"orders": [], "cursor": None})
    )

    # The account's fills, read by a run that trims or adds to a held pair
    if fill_rows is not None:
        rows = sorted(fill_rows, key=lambda row: row["created_time"], reverse=True)
        client.get_fills_without_preload_content = MagicMock(
            return_value=_raw_json_response({"fills": rows, "cursor": None}))

    # Never called: every order goes through signed_request_json
    client.create_order_without_preload_content = MagicMock()

    # V2 submission plumbing — signed_request_json reads these directly.
    client.configuration.host = "https://api.elections.kalshi.com/trade-api/v2"
    client.kalshi_auth.create_auth_headers = MagicMock(return_value={})
    client.rest_client.request = MagicMock(
        side_effect=order_side_effect if order_side_effect is not None else []
    )

    return client


def _capture_dev_simulation(monkeypatch) -> dict:
    """Patch out the Excel writer and capture what _run_dev hands it."""
    captured: dict = {}

    def fake_write_dev_simulation(results, all_candidates, balance_cents):
        captured["results"] = results
        captured["all_candidates"] = all_candidates
        captured["balance_cents"] = balance_cents
        return pathlib.Path("/fake/dev_sim.xlsx")

    monkeypatch.setattr(main, "write_dev_simulation", fake_write_dev_simulation)
    return captured


def _candidate_tickers(candidates) -> set:
    tickers: set = set()
    for pair in candidates:
        tickers.add(pair.market_a.ticker)
        tickers.add(pair.market_b.ticker)
    return tickers


class TestRunDevLiveShapeReplay:
    def test_run_dev_dry_run_end_to_end_current_payload_shapes(self, monkeypatch, caplog):
        client = _live_shape_client(
            monkeypatch,
            balance_payload=_LIVE_BALANCE_PAYLOAD,  # unused in dev, harmless
            mve_bailout=True,
        )
        captured = _capture_dev_simulation(monkeypatch)

        args = SimpleNamespace(sandbox_balance=1000.0, max_horizon_days=None)

        with caplog.at_level(logging.INFO):
            main._run_dev(client, args)

        assert "results" in captured
        simulated = [r for r in captured["results"] if r.status == "simulated"]
        assert simulated, "expected at least one simulated TradeResult"

        # The simulated trade's leg prices (YES on market A, NO on market B)
        # came straight from the *_dollars payloads.
        main_spec = next(
            r.spec for r in simulated if r.spec.pair.market_a.ticker == _TICKER_MAIN_EARLY
        )
        assert main_spec.pair.pair_type == "time_series"
        assert main_spec.pair.pA == pytest.approx(0.10)
        assert main_spec.pair.nB == pytest.approx(0.45)

        # Market data is cross-shard: the exchange_index=1 market is INGESTED
        # and tagged, not dropped. (It was dropped before the multi-shard flip.)
        all_candidates = captured["all_candidates"]
        assert _TICKER_SHARD_A in _candidate_tickers(all_candidates)
        shard_pair = next(
            p for p in all_candidates if p.market_a.ticker == _TICKER_SHARD_A
        )
        assert shard_pair.market_a.exchange_index == 1
        assert shard_pair.market_b.exchange_index == 0

        # Sub-cent tick fields flowed through ingest without breaking the run.
        tick_pair = next(
            p for p in all_candidates if p.market_a.ticker == _TICKER_TICK_A
        )
        assert tick_pair.market_a.price_level_structure == "center_deci_edge_centi_cent"
        assert tick_pair.market_a.price_ranges is not None

        # The old drop-at-ingest warning is gone, and the per-shard ingest
        # census (the only signal of which shards a run actually saw) is on.
        assert "non-routable" not in caplog.text
        assert "Ingested markets by shard: {0: 7, 1: 1}" in caplog.text
        # Both advertised shards produced markets — nothing to report.
        assert "Full shard coverage: shards [0, 1] scanned" in caplog.text
        assert "SHARD COVERAGE FAILURE" not in caplog.text

        assert "MVE fetch:" in caplog.text  # proves the bail-out path actually fired

        client.create_order_without_preload_content.assert_not_called()
        assert client.rest_client.request.call_count == 0

    def test_run_dev_drops_markets_on_trading_inactive_shard(self, monkeypatch, caplog):
        # The ONE ingest-time shard exclusion: nothing on a halted shard can be
        # traded, nor should it linger as a stale candidate.
        client = _live_shape_client(
            monkeypatch,
            balance_payload=_LIVE_BALANCE_PAYLOAD,
            exchange_status_payload=_status_payload(
                _status_entry(0, description="Main"),
                _status_entry(1, trading_active=False, description="Combos"),
            ),
        )
        captured = _capture_dev_simulation(monkeypatch)

        args = SimpleNamespace(sandbox_balance=1000.0, max_horizon_days=None)

        with caplog.at_level(logging.INFO):
            main._run_dev(client, args)

        assert _TICKER_SHARD_A not in _candidate_tickers(captured["all_candidates"])
        assert "Skipped 1 markets on trading-inactive exchange shards [1]" in caplog.text
        assert "Ingested markets by shard: {0: 7}" in caplog.text
        # A deliberately-halted shard is never re-reported as a coverage gap —
        # the ingest drop above already warned about it.
        assert "SHARD COVERAGE FAILURE" not in caplog.text
        assert "Shard coverage:" not in caplog.text
        # ...but it is no longer folded into the full-coverage claim either:
        # the line names the shards actually scanned (TS-01).
        assert "Full shard coverage: shards [0] scanned" in caplog.text

    def test_run_dev_all_shards_inactive_returns_blind_code(self, monkeypatch, caplog):
        # Dev's exit code is not consumed by the scheduler, but the two modes
        # must not disagree about what a blind run is (TS-01).
        client = _live_shape_client(
            monkeypatch,
            balance_payload=_LIVE_BALANCE_PAYLOAD,
            exchange_status_payload=_status_payload(
                _status_entry(0, trading_active=False, description="Main"),
                _status_entry(1, trading_active=False, description="Combos"),
            ),
        )
        wrote: list = []
        monkeypatch.setattr(main, "write_dev_simulation", lambda *a, **k: wrote.append(a))

        args = SimpleNamespace(sandbox_balance=1000.0, max_horizon_days=None)

        with caplog.at_level(logging.INFO):
            code = main._run_dev(client, args)

        assert code == EXIT_NO_TRADEABLE_SHARDS
        assert "Every advertised exchange shard is trading-inactive ([0, 1])" in caplog.text
        assert "Shard coverage NOT claimable" in caplog.text
        assert "Full shard coverage" not in caplog.text
        assert not wrote, "a blind run must short-circuit before the simulation write"

    def test_unwired_exchange_status_degrades_to_single_shard(self, monkeypatch, caplog):
        # Every other test module's MagicMock client leaves
        # get_exchange_status_without_preload_content unwired. That must remain
        # harmless: the auto-created MagicMock attribute makes fetch_json_page
        # raise, scanner.fetch_shard_statuses swallows it, and the run keeps
        # every market and simply cannot assess coverage.
        client = _live_shape_client(
            monkeypatch,
            balance_payload=_LIVE_BALANCE_PAYLOAD,
            exchange_status_payload=None,
        )
        captured = _capture_dev_simulation(monkeypatch)

        args = SimpleNamespace(sandbox_balance=1000.0, max_horizon_days=None)

        with caplog.at_level(logging.INFO):
            main._run_dev(client, args)

        assert _TICKER_SHARD_A in _candidate_tickers(captured["all_candidates"])
        assert "Per-shard exchange status unavailable — coverage not assessable." in caplog.text
        assert "trading-inactive" not in caplog.text
        assert "SHARD COVERAGE FAILURE" not in caplog.text

    def test_run_dev_time_series_pair_flows_through_end_to_end(self, monkeypatch, caplog):
        # The 2026-09 strategy: a LATER-closing contract priced well above the
        # earlier one is the anomaly; the bot buys YES on the earlier (A) at
        # pA and NO on the later (B) at nB. This replay drives the inverted
        # finder, the mirrored orderbook enrichment (a YES buy consumes NO
        # bids, a NO buy consumes YES bids), the discounted mid-spread Kelly model
        # and the NO-first dry-run order log end-to-end on the flow-through
        # fixture: pA 0.30, pB 0.60, nB 0.40, 10-day gap.
        client = _live_shape_client(
            monkeypatch,
            balance_payload=_LIVE_BALANCE_PAYLOAD,  # unused in dev, harmless
            include_time_series=True,
        )
        captured = _capture_dev_simulation(monkeypatch)

        args = SimpleNamespace(sandbox_balance=1000.0, max_horizon_days=None)

        with caplog.at_level(logging.INFO):
            main._run_dev(client, args)

        # The candidate: time_series, market_a is the EARLIER contract, prices
        # are the depth-weighted leg prices written back by enrichment.
        ts_pair = next(
            p for p in captured["all_candidates"]
            if p.market_a.ticker == _TICKER_TS_EARLY
        )
        assert ts_pair.pair_type == "time_series"
        assert ts_pair.market_b.ticker == _TICKER_TS_LATE
        assert ts_pair.pA == pytest.approx(0.30)
        assert ts_pair.nB == pytest.approx(0.40)
        assert ts_pair.tradeable

        # The fixed set's main pair still flows through alongside it.
        assert any(
            r.spec.pair.market_a.ticker == _TICKER_MAIN_EARLY
            for r in captured["results"] if r.status == "simulated"
        )

        # Kelly on $1,000 (f* ~ 0.106 at config.py's k 0.80) outsizes the
        # 100-contract book: x == y == 100. total_cost = 70.00 and profit
        # if won = 100 x (1 - 0.70) - exact fees (1.47 + 1.68) = 26.85.
        ts_result = next(
            r for r in captured["results"]
            if r.spec.pair.market_a.ticker == _TICKER_TS_EARLY
        )
        assert ts_result.status == "simulated"
        assert ts_result.spec.x == 100
        assert ts_result.spec.y == 100
        assert ts_result.spec.total_cost == pytest.approx(70.00)
        assert ts_result.spec.min_payoff == pytest.approx(26.85)

        # The dry-run order line lists legs in SUBMISSION order: the NO leg
        # (the later market) first, then the YES leg (the earlier market).
        dry_run_lines = [
            rec.getMessage() for rec in caplog.records
            if "[DRY RUN]" in rec.getMessage() and _TITLE_TS_EARLY in rec.getMessage()
        ]
        assert len(dry_run_lines) == 1, dry_run_lines
        line = dry_run_lines[0]
        assert "NO on" in line and "YES on" in line
        assert line.index("NO on") < line.index("YES on")
        assert line.index(_TITLE_TS_LATE) < line.index(_TITLE_TS_EARLY)

        # The operator views render legs in MARKET order with the side next
        # to each count: YES on A, NO on B (the portfolio line names the
        # pair's two tickers, so this is the TS pair's own line).
        assert (f"({_TICKER_TS_EARLY} / {_TICKER_TS_LATE}) — 100× YES(A) + 100× NO(B)"
                in caplog.text)

        client.create_order_without_preload_content.assert_not_called()
        assert client.rest_client.request.call_count == 0


    def test_pairs_table_still_shows_the_trade_for_a_selected_pair(
        self, monkeypatch, caplog,
    ):
        # Regression guard for an identity coupling. print_pairs_table looks a
        # spec up by id(pair) against the candidate list, and compute_trade now
        # returns a RE-PRICED COPY of the pair (the marginal fill price for the
        # size it settled on). Keyed off id(spec.pair), as it was, every
        # selected row would silently render "—" in the trade columns while the
        # trade itself executed perfectly normally — a reporting-only break that
        # no other assertion in this file would catch.
        client = _live_shape_client(
            monkeypatch,
            balance_payload=_LIVE_BALANCE_PAYLOAD,
            include_time_series=True,
        )
        _capture_dev_simulation(monkeypatch)
        args = SimpleNamespace(sandbox_balance=1000.0, max_horizon_days=None)

        with caplog.at_level(logging.INFO):
            main._run_dev(client, args)

        # The pairs table is logged one line per row; find the TS pair's row
        # (every row is a time-series pair, so it is found by its title cells,
        # which both start with the TS pair's event title and question)
        row = next(
            (line for line in caplog.text.splitlines()
             if "time_series" in line and "│" in line and "TS Event: Will Z" in line),
            None,
        )
        assert row is not None, "time-series row missing from the pairs table"
        assert "YES(A)" in row and "NO(B)" in row, row
        assert "—" not in row.split("YES(A)")[0].split("│")[-2], row


class TestRunProdDryRunLiveShapeReplay:
    def test_run_prod_dry_run_end_to_end_current_payload_shapes(self, monkeypatch, caplog):
        client = _live_shape_client(monkeypatch, balance_payload=_LIVE_BALANCE_PAYLOAD)
        captured: dict = {}

        def fake_append_to_prod_log(results, balance_before, balance_after, *, run_note=""):
            captured["results"] = results
            captured["balance_before"] = balance_before
            captured["balance_after"] = balance_after
            captured["run_note"] = run_note
            return pathlib.Path("/fake/trade_log.xlsx")

        monkeypatch.setattr(main, "append_to_prod_log", fake_append_to_prod_log)
        # Every pair the time-series finder returns, to check below that the
        # run never even finds a pair on the market it holds
        found: list = []
        real_ts = main.find_time_series_pairs

        def time_series(*args, **kwargs):
            pairs = real_ts(*args, **kwargs)
            found.extend(pairs)
            return pairs

        monkeypatch.setattr(main, "find_time_series_pairs", time_series)

        args = SimpleNamespace(dry_run=True, max_horizon_days=None)

        with caplog.at_level(logging.INFO):
            main._run_prod(client, args)

        # Sum of the breakdown ($250.00 + $9,999.00 = $10,249.00) — never the
        # $10,250.00 top-level balance_dollars aggregate. Sizing is
        # portfolio-wide across shards, but must read the breakdown, not the
        # aggregate field, so this pins the distinction.
        assert "$10249.00" in caplog.text

        assert "results" in captured
        results = captured["results"]
        assert results, "expected at least one result"
        assert all(r.status == "simulated" for r in results)

        # The separator row names config.py's toggles (the run was handed none)
        assert captured["run_note"].startswith("settings: ")
        assert captured["run_note"] == f"settings: {describe_live_settings(live_settings())}"
        assert "(config:" not in captured["run_note"]

        # HELD-A is held, so the pair it would form with HELD-B is never even
        # found, let alone traded. That pair has no order book here, so the
        # trades alone could never show a held market getting through; the
        # pairs found can, and they include the main pair
        found_tickers = _candidate_tickers(found)
        traded_tickers = _candidate_tickers(r.spec.pair for r in results)
        assert {_TICKER_MAIN_EARLY, _TICKER_MAIN_LATE} <= found_tickers
        assert not (found_tickers | traded_tickers) & {_TICKER_HELD_A, _TICKER_HELD_B}

        held_lookup_calls = [
            c for c in client.get_positions_without_preload_content.call_args_list
            if "ticker" not in c.kwargs
        ]
        assert held_lookup_calls, "expected get_held_positions to have queried positions"

        client.create_order_without_preload_content.assert_not_called()
        assert client.rest_client.request.call_count == 0

    def test_run_prod_flags_funded_advertised_shard_with_no_markets(self, monkeypatch, caplog):
        # Shard 2 is advertised, trading-active, holds $100 — and produced zero
        # ingested markets. That is a real blind spot (a pair could exist there
        # and go undetected), so it is CRITICAL. The run still continues.
        client = _live_shape_client(
            monkeypatch,
            balance_payload=_SHARD2_FUNDED_BALANCE,
            exchange_status_payload=_status_payload(
                _status_entry(0, description="Main"),
                _status_entry(1, description="Combos"),
                _status_entry(2, description="Crypto"),
            ),
        )
        captured: dict = {}

        def fake_append_to_prod_log(results, balance_before, balance_after, *, run_note=""):
            captured["results"] = results
            return pathlib.Path("/fake/trade_log.xlsx")

        monkeypatch.setattr(main, "append_to_prod_log", fake_append_to_prod_log)
        args = SimpleNamespace(dry_run=True, max_horizon_days=None)

        with caplog.at_level(logging.INFO):
            main._run_prod(client, args)

        critical = [r for r in caplog.records if r.levelno == logging.CRITICAL]
        assert critical, "expected a CRITICAL coverage record"
        assert any("SHARD COVERAGE FAILURE" in r.getMessage() for r in critical)
        assert any(
            "shard 2" in r.getMessage() and "holds account funds" in r.getMessage()
            for r in critical
        )
        # Never an abort — the run trades on whatever shards WERE covered.
        assert captured.get("results"), "coverage failure must not stop the run"

    def test_run_prod_warns_when_empty_advertised_shard_holds_no_funds(self, monkeypatch, caplog):
        # Same topology minus the money on shard 2: an advertised-but-empty
        # shard is expected during the rollout, so it must not cry wolf.
        client = _live_shape_client(
            monkeypatch,
            balance_payload=_LIVE_BALANCE_PAYLOAD,
            exchange_status_payload=_status_payload(
                _status_entry(0, description="Main"),
                _status_entry(1, description="Combos"),
                _status_entry(2, description="Crypto"),
            ),
        )
        monkeypatch.setattr(
            main, "append_to_prod_log", lambda *a, **k: pathlib.Path("/fake/trade_log.xlsx"),
        )
        args = SimpleNamespace(dry_run=True, max_horizon_days=None)

        with caplog.at_level(logging.INFO):
            main._run_prod(client, args)

        assert "SHARD COVERAGE FAILURE" not in caplog.text
        assert "Shard coverage: advertised active shard 2" in caplog.text
        assert "may be legitimately empty" in caplog.text

    def test_run_prod_all_shards_inactive_returns_blind_code(self, monkeypatch, caplog):
        # TS-01: an exchange-wide halt (observed live 2026-09-03) makes ingest
        # drop every market. The run used to find no pairs, log the same "Full
        # shard coverage" line a healthy run logs, and exit 0 — so the
        # scheduler counted the slot as satisfied and the bot did not
        # trade again for a week. It must now say so and exit 30.
        client = _live_shape_client(
            monkeypatch,
            balance_payload=_LIVE_BALANCE_PAYLOAD,
            exchange_status_payload=_status_payload(
                _status_entry(0, trading_active=False, description="Main"),
                _status_entry(1, trading_active=False, description="Combos"),
            ),
        )
        monkeypatch.setattr(
            main, "append_to_prod_log", lambda *a, **k: pathlib.Path("/fake/trade_log.xlsx"),
        )
        enriched: list = []
        monkeypatch.setattr(
            main, "enrich_with_orderbook_prices",
            lambda *a, **k: enriched.append(a) or [],
        )
        args = SimpleNamespace(dry_run=True, max_horizon_days=None)

        with caplog.at_level(logging.INFO):
            code = main._run_prod(client, args)

        assert code == EXIT_NO_TRADEABLE_SHARDS
        assert "Every advertised exchange shard is trading-inactive ([0, 1])" in caplog.text
        # The false all-clear this fixes: ([], []) from check_shard_coverage
        # must never read as success.
        assert "Full shard coverage" not in caplog.text
        assert "Shard coverage NOT claimable" in caplog.text
        assert not enriched, "a blind run must short-circuit before pair enrichment"

    def test_run_prod_full_coverage_lists_only_scannable_shards(self, monkeypatch, caplog):
        # A halted shard is no longer folded into the "full coverage" claim:
        # the line names the shards actually scanned, so an operator reading it
        # can tell a full ingest from a partial one (TS-01).
        client = _live_shape_client(
            monkeypatch,
            balance_payload=_LIVE_BALANCE_PAYLOAD,
            exchange_status_payload=_status_payload(
                _status_entry(0, description="Main"),
                _status_entry(1, trading_active=False, description="Combos"),
            ),
        )
        monkeypatch.setattr(
            main, "append_to_prod_log", lambda *a, **k: pathlib.Path("/fake/trade_log.xlsx"),
        )
        args = SimpleNamespace(dry_run=True, max_horizon_days=None)

        with caplog.at_level(logging.INFO):
            code = main._run_prod(client, args)

        assert code == EXIT_OK, "one halted shard is not a blind run"
        assert "Full shard coverage: shards [0] scanned" in caplog.text
        assert "Full shard coverage: shards [0, 1] scanned" not in caplog.text

    def test_run_prod_unknown_trading_flag_is_not_a_blind_run(self, monkeypatch, caplog):
        # TS-04 x TS-01: a dropped trading_active field parses to None, which
        # keeps every shard scannable — so this must NOT trip the all-inactive
        # short-circuit (that would turn a drift event into a skipped week).
        entries = [
            {"exchange_index": 0, "exchange_active": True,
             "intra_exchange_transfers_active": True, "description": "Main"},
            {"exchange_index": 1, "exchange_active": True,
             "intra_exchange_transfers_active": True, "description": "Combos"},
        ]
        client = _live_shape_client(
            monkeypatch,
            balance_payload=_LIVE_BALANCE_PAYLOAD,
            exchange_status_payload=_status_payload(*entries),
        )
        monkeypatch.setattr(
            main, "append_to_prod_log", lambda *a, **k: pathlib.Path("/fake/trade_log.xlsx"),
        )
        args = SimpleNamespace(dry_run=True, max_horizon_days=None)

        with caplog.at_level(logging.INFO):
            code = main._run_prod(client, args)

        assert code == EXIT_OK
        assert "Every advertised exchange shard is trading-inactive" not in caplog.text
        assert "Full shard coverage: shards [0, 1] scanned" in caplog.text

    def test_run_prod_aborts_below_min_balance(self, monkeypatch, caplog):
        client = _live_shape_client(monkeypatch, balance_payload=_LOW_BALANCE_PAYLOAD)
        args = SimpleNamespace(dry_run=True, max_horizon_days=None)

        with caplog.at_level(logging.WARNING):
            main._run_prod(client, args)

        assert "below minimum" in caplog.text
        client.get_events_without_preload_content.assert_not_called()
        client.get_positions_without_preload_content.assert_not_called()
        # The shard-status read happens after the balance gate — an account
        # that can't trade shouldn't spend an API call on exchange status.
        client.get_exchange_status_without_preload_content.assert_not_called()
        client.create_order_without_preload_content.assert_not_called()
        assert client.rest_client.request.call_count == 0


class TestCombosShardCoverageLog:
    """While combo markets are not read (config.INCLUDE_MVE_MARKETS off), the
    shard the exchange keeps for them yields nothing: _log_shard_coverage
    names it on one INFO line and neither reports it as a gap nor claims it
    was scanned. Read through scanner's binding, the one the fetch reads."""

    _STATUSES = {
        0: {"trading_active": True, "description": "Default"},
        1: {"trading_active": True, "description": "Combos"},
        2: {"trading_active": True, "description": "Crypto & Commodities"},
    }

    def test_the_unread_combo_shard_is_named_and_not_a_gap(self, caplog):
        # Funds on it too: their cash still counts, and a collateral transfer
        # can move it while the exchange allows transfers on that shard
        with caplog.at_level(logging.INFO):
            main._log_shard_coverage(self._STATUSES, {0, 2}, {0, 1})
        assert ("Shard 1 (Combos) not read: it holds only combo markets, which "
                "this bot does not read (config.INCLUDE_MVE_MARKETS is off)") in caplog.messages
        assert "Full shard coverage: shards [0, 2] scanned" in caplog.messages
        assert not [r for r in caplog.records if r.levelno >= logging.WARNING]

    def test_while_combos_are_read_an_empty_combo_shard_is_a_gap(self, monkeypatch, caplog):
        monkeypatch.setattr(scanner_mod, "INCLUDE_MVE_MARKETS", True)
        with caplog.at_level(logging.INFO):
            main._log_shard_coverage(self._STATUSES, {0, 2}, {0, 1})
        assert any(r.levelno == logging.CRITICAL and "shard 1" in r.getMessage()
                   for r in caplog.records)
        assert not any("not read" in m for m in caplog.messages)

    def test_an_empty_ordinary_shard_is_still_reported(self, caplog):
        with caplog.at_level(logging.INFO):
            main._log_shard_coverage(self._STATUSES, {0}, {0})
        assert any(r.levelno == logging.WARNING and "shard 2" in r.getMessage()
                   for r in caplog.records)
        assert not any("Full shard coverage" in m for m in caplog.messages)

    def test_a_halt_that_includes_the_combo_shard_reads_as_a_halt(self, caplog):
        statuses = {idx: {**st, "trading_active": False} for idx, st in self._STATUSES.items()}
        with caplog.at_level(logging.INFO):
            main._log_shard_coverage(statuses, set(), set())
        assert ("Shard coverage NOT claimable: all 3 advertised shards are "
                "trading-inactive — markets were ingested from 0 shard(s)") in caplog.messages
        assert not any("not read" in m for m in caplog.messages)

    def test_nothing_scanned_when_only_the_unread_combo_shard_is_active(self, caplog):
        statuses = {
            0: {"trading_active": False, "description": "Default"},
            1: {"trading_active": True, "description": "Combos"},
        }
        with caplog.at_level(logging.INFO):
            main._log_shard_coverage(statuses, set(), set())
        assert ("Shard coverage NOT claimable: no advertised shard was scanned (1 "
                "trading-inactive, 1 not read because it holds only combo markets) — "
                "markets were ingested from 0 shard(s)") in caplog.messages
        assert not any("Full shard coverage" in m for m in caplog.messages)


# The smallest gap between two YES asks, in dollars (5 cents), that makes a
# pair one a same-title search would have bought. _assert_same_title_pair
# checks it, so the two tests that call it show the pair they hand the bot is
# such a pair: their positive control.
_SAME_TITLE_PRICE_GAP = 0.05


def _assert_same_title_pair(dear, cheap) -> None:
    """
    Assert two markets are the pair a same-title search would buy.

    One wording (title, subtitle and event title) on two different series,
    closing within an hour of each other, their YES asks at least
    _SAME_TITLE_PRICE_GAP (5 cents) apart, and a NO on the pricier plus a YES
    on the other costing less than $1 after the fee.

    Args:
        dear: The market with the higher YES ask, bought NO.
        cheap: The other market, bought YES.
    """
    assert scanner_mod._identical_wording(dear, cheap)
    assert not scanner_mod._same_series(dear, cheap)
    assert not scanner_mod._closes_apart(dear, cheap)
    assert (float(dear.yes_ask_dollars) - float(cheap.yes_ask_dollars)
            >= _SAME_TITLE_PRICE_GAP - config.PRICE_EPSILON)
    no_ask, yes_ask = float(dear.no_ask_dollars), float(cheap.yes_ask_dollars)
    assert 1.0 - no_ask - yes_ask > config.fee_per_pair_approx(
        no_ask, yes_ask, multiplier_a=scanner_mod.market_fee_multiplier(dear),
        multiplier_b=scanner_mod.market_fee_multiplier(cheap))


class TestFeeMultipliersAreAttached:
    """Both run modes read Kalshi's /series listing once, right after the
    market fetch (production with its own client, dev from the cached copy
    only), set every market's fee multiplier from the same cache file
    (main._attach_fee_multipliers) before the sale block, whose fees read it,
    and before the time-series finder, and hand the same copy of the listing
    to the category/tag filter."""

    @staticmethod
    def _spy(monkeypatch) -> list:
        """
        Record, in order, each listing read, trim plan, finder call and filter call.

        The time-series finder and the trim planner record each market they
        were handed, by ticker, with its fee multiplier as they find it; the
        filter records the listing it was handed.

        Args:
            monkeypatch (pytest.MonkeyPatch): For the spies.

        Returns:
            list: The events, filled in as the run goes.
        """
        events: list = []
        real_load = main.load_series_categories

        def load(client):
            listing = real_load(client)
            events.append(("listing", client, listing))
            return listing

        def multipliers(markets) -> dict:
            # Each market's fee multiplier as the step finds it
            return {m.ticker: getattr(m, "_fee_multiplier", None) for m in markets}

        real_ts = main.find_time_series_pairs

        def time_series(*args, **kwargs):
            # Production passes the markets third, dev by keyword
            markets = kwargs["markets"] if "markets" in kwargs else args[2]
            events.append(("time_series", multipliers(markets)))
            return real_ts(*args, **kwargs)

        real_filter = main._filter_by_category

        def category_filter(pairs, settings, listing_client, **kwargs):
            events.append(("filter", kwargs.get("series_categories")))
            return real_filter(pairs, settings, listing_client, **kwargs)

        def plan_trims(client, held_positions, held_labels, markets_by_ticker, **kwargs):
            # Every sale's fee reads each market's fee multiplier
            events.append(("plan_trims", multipliers(markets_by_ticker.values())))
            return []

        monkeypatch.setattr(main, "load_series_categories", load)
        monkeypatch.setattr(main, "find_time_series_pairs", time_series)
        monkeypatch.setattr(main, "_filter_by_category", category_filter)
        monkeypatch.setattr(main, "plan_trims", plan_trims)
        monkeypatch.setattr(main, "append_to_prod_log",
                            lambda *a, **k: pathlib.Path("/fake/trade_log.xlsx"))
        return events

    def test_a_production_run_sets_every_fee_multiplier_before_it_trims_or_pairs(
        self, monkeypatch, caplog,
    ):
        # Kalshi values HELD-A at $1.50, so a run that trims asks the planner
        balance = {**_LIVE_BALANCE_PAYLOAD, "portfolio_value": 150}
        client = _live_shape_client(monkeypatch, balance_payload=balance,
                                    include_time_series=True)
        # The Held Event's series listed at half the fee, so the planner and the
        # finder can tell a market the attach has set (0.5) from one it has not
        # (ApiMarket's 1.0)
        _seed_series_listing({"HELDEVT": ["Other", []], "HELDEVTB": ["Other", []]},
                             fees={"HELDEVT": 0.5, "HELDEVTB": 0.5})
        events = self._spy(monkeypatch)
        settings = dataclasses.replace(live_settings(), rebalance=True)
        with caplog.at_level(logging.INFO):
            main._run_prod(client, _args(dry_run=True), settings)
        # One read, with the run's own client
        reads = [event for event in events if event[0] == "listing"]
        assert len(reads) == 1 and reads[0][1] is client
        listing = reads[0][2]
        # The listing first, then the trim planner and the time-series finder,
        # then the filter, handed the very same copy
        assert [event[0] for event in events] == [
            "listing", "plan_trims", "time_series", "filter"]
        assert events[3][1] is listing
        # Every market's fee multiplier is set before the planner, each sale's
        # fee reading it: the Held Event's two markets at the listed 0.5, every
        # other market at the full fee
        fees = events[1][1]
        assert {t for t, fee in fees.items() if fee == 0.5} == {_TICKER_HELD_A,
                                                              _TICKER_HELD_B}
        assert {fee for t, fee in fees.items() if fee != 0.5} == {1.0}
        # ... and before the finder, which sees every market but the held HELD-A
        searched = events[2][1]
        assert {t for t, fee in searched.items() if fee == 0.5} == {_TICKER_HELD_B}
        assert {fee for t, fee in searched.items() if fee != 0.5} == {1.0}

    def test_a_dev_run_reads_the_cached_copy_once_and_sets_every_fee_multiplier(
        self, monkeypatch, caplog,
    ):
        client = _live_shape_client(monkeypatch, balance_payload=_LIVE_BALANCE_PAYLOAD,
                                    include_time_series=True)
        # The Held Event's series listed at half the fee in the cached copy
        _seed_series_listing({"HELDEVT": ["Other", []], "HELDEVTB": ["Other", []]},
                             fees={"HELDEVT": 0.5, "HELDEVTB": 0.5})
        _capture_dev_simulation(monkeypatch)
        events = self._spy(monkeypatch)
        with caplog.at_level(logging.INFO):
            main._run_dev(client, SimpleNamespace(sandbox_balance=1000.0,
                                                  max_horizon_days=None))
        # No listing client: the sandbox key never signs a production request
        reads = [event for event in events if event[0] == "listing"]
        assert len(reads) == 1 and reads[0][1] is None
        assert [event[0] for event in events] == [
            "listing", "time_series", "filter"]
        # Every market's fee multiplier is set before the finder: dev drops no
        # held market, so it sees both of the Held Event's at 0.5
        searched = events[1][1]
        assert {t for t, fee in searched.items() if fee == 0.5} == {_TICKER_HELD_A,
                                                                  _TICKER_HELD_B}
        assert {fee for t, fee in searched.items() if fee != 0.5} == {1.0}
        assert events[2][1] is reads[0][2]

    def test_each_market_carries_its_series_fee_multiplier(self):
        # 1.0, the full fee, for a series the map lacks; the listed one otherwise
        # (each from an event read with no fee override, as the run's list is)
        markets = [SimpleNamespace(event_ticker="KXMLBGAME-26OCT16LADNYM",
                                   _event_fee_override=None),
                   SimpleNamespace(event_ticker="KXBTCY-26DEC31", _event_fee_override=None),
                   SimpleNamespace(event_ticker="KXNCAAFGAME-26OCT16UKOKLA",
                                   _event_fee_override=None),
                   SimpleNamespace(event_ticker="", _event_fee_override=None)]
        main._attach_fee_multipliers(
            markets, fee_multipliers={"KXMLBGAME": 0.5, "KXBTCY": 0.0})
        assert [m._fee_multiplier for m in markets] == [0.5, 0.0, 1.0, 1.0]

    def test_an_event_override_wins_and_an_unknown_one_is_the_full_fee(self):
        markets = [SimpleNamespace(event_ticker="KXMLBGAME-26OCT16LADNYM",
                                   _event_fee_override=1.0),
                   SimpleNamespace(event_ticker="KXMLBGAME-26OCT17LADNYM",
                                   _event_fee_override=0.0),
                   SimpleNamespace(event_ticker="KXMLBGAME-26OCT18LADNYM",
                                   _event_fee_override="unknown"),
                   # A market not from the run's event listing carries none
                   SimpleNamespace(event_ticker="KXMLBGAME-26OCT19LADNYM")]
        main._attach_fee_multipliers(markets, fee_multipliers={"KXMLBGAME": 0.5})
        assert [m._fee_multiplier for m in markets] == [1.0, 0.0, 1.0, 1.0]

    def test_markets_whose_multiplier_is_not_confirmed_are_counted_once(self, caplog):
        markets = [SimpleNamespace(event_ticker=t, _event_fee_override=None)
                   for t in ("KXMLBGAME-26OCT16LADNYM", "KXMLBGAME-26OCT17LADNYM",
                             "KXBTCY-26DEC31", "KXNCAAFGAME-26OCT16UKOKLA")]
        with caplog.at_level(logging.INFO):
            main._attach_fee_multipliers(
                markets, fee_multipliers={"KXMLBGAME": 0.5, "KXBTCY": 0.0})
        line = ("Fee multipliers listed but not confirmed (charged in full): 3 markets "
                "(multipliers: 0.5 x 2, 0 x 1)")
        assert caplog.messages.count(line) == 1

    def test_no_unconfirmed_multiplier_logs_no_count(self, caplog):
        markets = [SimpleNamespace(event_ticker="KXNCAAFGAME-26OCT16UKOKLA")]
        with caplog.at_level(logging.INFO):
            main._attach_fee_multipliers(markets, fee_multipliers={"KXMLBGAME": 0.5})
        assert not any("Fee multipliers listed" in m for m in caplog.messages)

    def test_no_multipliers_given_means_the_full_fee(self):
        markets = [SimpleNamespace(event_ticker="KXMLBGAME-26OCT16LADNYM")]
        main._attach_fee_multipliers(markets)
        assert markets[0]._fee_multiplier == 1.0

    @staticmethod
    def _spy_multipliers(monkeypatch) -> list:
        reads: list = []
        real = main.load_series_fee_multipliers

        def load(client, **kwargs):
            # A live run only reads the cache file: it never asks for an upgrade fetch
            assert not kwargs.get("upgrade"), kwargs
            reads.append(client)
            return real(client, **kwargs)

        monkeypatch.setattr(main, "load_series_fee_multipliers", load)
        return reads

    def test_a_production_run_reads_the_multipliers_once_with_its_client(self, monkeypatch):
        client = _live_shape_client(monkeypatch, balance_payload=_LIVE_BALANCE_PAYLOAD)
        # The main pair's two series list a multiplier of 0.5; no other series is listed
        historical._SERIES_CATEGORIES_CACHE.write_text(json.dumps(
            {"fetched_at": datetime.now(UTC).isoformat(),
             "series": {"MAINEVT": ["Sports", ["Baseball"]],
                        "MAINEVTB": ["Sports", ["Baseball"]]},
             "fees": {"MAINEVT": ["quadratic", 0.5], "MAINEVTB": ["quadratic", 0.5]}}))
        reads = self._spy_multipliers(monkeypatch)
        seen: list = []
        real_ts = main.find_time_series_pairs

        def time_series(*args, **kwargs):
            # A production run hands the time-series finder the markets third
            seen.extend(args[2])
            return real_ts(*args, **kwargs)

        monkeypatch.setattr(main, "find_time_series_pairs", time_series)
        monkeypatch.setattr(main, "append_to_prod_log",
                            lambda *a, **k: pathlib.Path("/fake/trade_log.xlsx"))
        main._run_prod(client, _args(dry_run=True))
        assert reads == [client]
        # Every market is filed with a multiplier, 1.0 for every series the map lacks
        assert {m._fee_multiplier for m in seen if m.event_ticker.startswith("MAINEVT")} == {0.5}
        assert {m._fee_multiplier for m in seen
                if not m.event_ticker.startswith("MAINEVT")} == {1.0}

    def test_a_dev_run_reads_the_cached_multipliers_only(self, monkeypatch):
        client = _live_shape_client(monkeypatch, balance_payload=_LIVE_BALANCE_PAYLOAD)
        _capture_dev_simulation(monkeypatch)
        reads = self._spy_multipliers(monkeypatch)
        main._run_dev(client, SimpleNamespace(sandbox_balance=1000.0, max_horizon_days=None))
        # No client: the sandbox key never signs a production request
        assert reads == [None]

    # One question, "Will X happen?", on two events of two series (EXPEVT and
    # CHEAPEVT) closing together: a same-title pair, which would buy NO on
    # SAME-EXP (the pricier YES) and YES on SAME-CHEAP. SAME-EXP's YES bids at
    # 0.55 give its NO ask of 0.45 and SAME-CHEAP's NO bids at 0.80 its YES
    # ask of 0.20, 100 contracts each
    _SAME_TITLE_EVENTS = (
        _ev("Recurring Q", _mk_market(
            "SAME-EXP", "EXPEVT-1", "Will X happen?", "Outcome Main", "0.50", "0.45",
            price_level_structure="linear_cent")),
        _ev("Recurring Q", _mk_market(
            "SAME-CHEAP", "CHEAPEVT-1", "Will X happen?", "Outcome Main", "0.20", "0.75",
            price_level_structure="linear_cent")),
    )
    _SAME_TITLE_BOOKS = {
        "SAME-EXP": {"orderbook_fp": {"yes_dollars": [["0.55", "100"]], "no_dollars": []}},
        "SAME-CHEAP": {"orderbook_fp": {"yes_dollars": [], "no_dollars": [["0.80", "100"]]}},
    }
    _SAME_TITLE_TICKERS = frozenset({"SAME-EXP", "SAME-CHEAP"})

    @pytest.mark.parametrize("mode", ["prod dry run", "prod live", "dev"])
    def test_a_same_title_pair_is_never_priced_or_bought(self, monkeypatch, caplog, mode):
        """
        Pins that no run mode prices or buys a same-title pair.

        The run's market list is one same-title pair and nothing else: the
        list the run hands the time-series finder holds both markets, the
        pair a same-title search would buy (_assert_same_title_pair, the
        positive control). Still, enrich_with_orderbook_prices is handed no
        candidate on either market, nothing is traded or simulated, no order
        is sent, and the run ends on its "No qualifying pairs found" line
        with exit 0.
        """
        # All the cash on shard 0, where both markets are, and nothing held
        client = _live_shape_client(
            monkeypatch, balance_payload={**_SHARD1_EMPTY_BALANCE, "portfolio_value": 0},
            include_held_position=False)
        # The events page lists the pair's two markets alone, so no pair of
        # the fixed set (time-series pairs all) can form beside it
        client.get_events_without_preload_content = MagicMock(
            return_value=_raw_events_page(list(self._SAME_TITLE_EVENTS)))
        client.get_market_orderbook_without_preload_content = MagicMock(
            side_effect=lambda ticker: _raw_json_response(self._SAME_TITLE_BOOKS.get(
                ticker, {"orderbook_fp": {"yes_dollars": [], "no_dollars": []}})))
        searched: list = []
        real_ts = main.find_time_series_pairs

        def time_series(*args, **kwargs):
            # Production passes the markets third, dev by keyword
            searched.append(list(kwargs["markets"] if "markets" in kwargs else args[2]))
            return real_ts(*args, **kwargs)

        priced: list = []
        real_enrich = main.enrich_with_orderbook_prices

        def enrich(client_, pairs, *args, **kwargs):
            # Every candidate a run found is priced here, before it is sized
            priced.append(_candidate_tickers(pairs))
            return real_enrich(client_, pairs, *args, **kwargs)

        executed: list = []
        real_execute = main.execute_trades

        def execute(*args, **kwargs):
            executed.append(args)
            return real_execute(*args, **kwargs)

        logged: list = []
        monkeypatch.setattr(main, "find_time_series_pairs", time_series)
        monkeypatch.setattr(main, "enrich_with_orderbook_prices", enrich)
        monkeypatch.setattr(main, "execute_trades", execute)
        monkeypatch.setattr(main, "append_to_prod_log",
                            lambda *a, **k: logged.append(a) or pathlib.Path("/fake"))
        simulation = _capture_dev_simulation(monkeypatch)
        with caplog.at_level(logging.INFO):
            if mode == "dev":
                code = main._run_dev(client, SimpleNamespace(sandbox_balance=1000.0,
                                                             max_horizon_days=None))
            else:
                code = main._run_prod(client, _args(dry_run=mode == "prod dry run"))
        # Positive control: the list the run searched holds both markets, the
        # pair a same-title search would buy
        [markets] = searched
        by_ticker = {m.ticker: m for m in markets}
        assert self._SAME_TITLE_TICKERS <= set(by_ticker)
        _assert_same_title_pair(by_ticker["SAME-EXP"], by_ticker["SAME-CHEAP"])
        # The run priced no candidate at all, so none on either market
        assert priced == [set()]
        # Nothing traded or simulated, and no order sent
        assert executed == [] and logged == []
        assert client.rest_client.request.call_count == 0
        if mode == "dev":
            assert simulation["results"] == [] and simulation["all_candidates"] == []
        [line] = [r.getMessage() for r in caplog.records
                  if r.getMessage().startswith("No qualifying pairs found")]
        assert "same-title" not in line.lower()
        assert code == EXIT_OK


class TestRunProdLiveV2Replay:
    """dry_run=False replays of the shipped V2 order path end to end.
    Every test tunes the market set down to exactly one tradeable,
    selectable pair, so order counts are fully deterministic: the main
    time-series pair, whose NO leg on MAIN-LATE (market B) is sent first and
    is the leg an unwind closes, and whose YES leg on MAIN-EARLY (market A)
    follows it."""

    @pytest.fixture(autouse=True)
    def _fresh_v2_mapping_latch(self, monkeypatch):
        """Every replay starts as a fresh process does: the V2 NO-leg mapping
        unconfirmed, so trader._confirm_v2_no_mapping's first-fill check is
        genuinely exercised end-to-end. The latch is a process global that real
        execution flips, so monkeypatch also keeps it from leaking between
        tests."""
        monkeypatch.setattr(trader_mod, "_V2_NO_MAPPING_CONFIRMED", False)

    @staticmethod
    def _run(
        monkeypatch,
        fill_pattern,
        position_lookup_responses=None,
        *,
        yes_leg_shard: int = 0,
        balance_payload: dict = _LIVE_BALANCE_PAYLOAD,
        balance_payload_after: dict | None = None,
        order_side_effect=None,
        dry_run: bool = False,
    ):
        # trader's first-fill backstop judges the V2 NO-leg mapping by how the
        # NO-leg position (MAIN-LATE's) MOVED across the fill, not by its
        # absolute sign, so the replay account must model a CHANGE: flat on the
        # baseline read (taken before either order is submitted), then short by
        # exactly the contracts the NO leg bought. A single static payload would
        # give a delta of 0 and stop every pair at manual_review. The moved count
        # is read back from the submitted body rather than hardcoded, so it
        # can't drift out of step with Kelly sizing.
        submitted: dict = {}
        base_orders = (
            order_side_effect if order_side_effect is not None
            else _order_side_effect(fill_pattern)
        )

        def recording_orders(verb, url, headers=None, body=None):
            # First body per ticker is that leg's opening order; a later
            # rollback on the same ticker must not overwrite it.
            if TRANSFER_PATH not in url and isinstance(body, dict):
                submitted.setdefault(body["ticker"], body["count"])
            return base_orders(verb, url, headers=headers, body=body)

        lookups = {
            _TICKER_MAIN_LATE: [
                {"market_positions": []},
                lambda: {
                    "market_positions": [
                        {
                            "ticker": _TICKER_MAIN_LATE,
                            "position_fp": f"-{submitted.get(_TICKER_MAIN_LATE, '0')}",
                        }
                    ]
                },
            ],
        }
        lookups.update(position_lookup_responses or {})
        client = _live_shape_client(
            monkeypatch,
            balance_payload=balance_payload,
            balance_payload_after=balance_payload_after,
            yes_leg_shard=yes_leg_shard,
            order_side_effect=recording_orders,
            position_lookup_responses=lookups,
        )
        captured: dict = {}

        def fake_append_to_prod_log(results, balance_before, balance_after, *, run_note=""):
            captured["results"] = results
            return pathlib.Path("/fake/trade_log.xlsx")

        monkeypatch.setattr(main, "append_to_prod_log", fake_append_to_prod_log)
        args = SimpleNamespace(dry_run=dry_run, max_horizon_days=None)
        main._run_prod(client, args)
        return client, captured

    def test_run_prod_live_v2_all_filled_end_to_end(self, monkeypatch):
        # The replays run under the shipped setting
        assert ORDER_API_VERSION == "v2"

        client, captured = self._run(monkeypatch, ["full", "full"])

        calls = client.rest_client.request.call_args_list
        assert len(calls) == 2
        # The NO leg is the later market (B), sent first; the YES leg is market A
        assert [(c.kwargs["body"]["ticker"], c.kwargs["body"]["side"]) for c in calls] == [
            (_TICKER_MAIN_LATE, "ask"), (_TICKER_MAIN_EARLY, "bid")]

        price_re = re.compile(r"^\d\.\d{4}$")
        count_re = re.compile(r"^\d+\.00$")
        for call in calls:
            url = call.args[1]
            assert V2_ORDER_PATH in url
            body = call.kwargs["body"]
            assert price_re.match(body["price"])
            assert count_re.match(body["count"])
            assert body["time_in_force"] == "fill_or_kill"
            # Required by the V2 endpoint, which rejects a body without it
            assert body["self_trade_prevention_type"] == "taker_at_cross"
            assert body["exchange_index"] == 0

        assert len(captured["results"]) == 1
        assert captured["results"][0].status == "executed"
        client.create_order_without_preload_content.assert_not_called()

    def test_run_prod_live_v2_yes_leg_killed_rolls_back_end_to_end(self, monkeypatch):
        client, captured = self._run(monkeypatch, ["full", "kill", "full"])

        calls = client.rest_client.request.call_args_list
        assert len(calls) == 3

        # Every V2 body carries the endpoint's required self-trade-prevention
        # field, the unwind included
        for call in calls:
            assert call.kwargs["body"]["self_trade_prevention_type"] == "taker_at_cross"
        rollback_body = calls[2].kwargs["body"]
        # The unwind closes the NO leg: the later market (B) of a time-series pair
        assert rollback_body["ticker"] == _TICKER_MAIN_LATE
        assert rollback_body["side"] == "bid"
        assert rollback_body["reduce_only"] is True
        # The endpoint accepts reduce_only only with immediate_or_cancel
        assert rollback_body["time_in_force"] == "immediate_or_cancel"
        # The unwind bids the top of the replay markets' default $0.01 grid,
        # whatever the NO leg paid, so it buys back from every seller at each
        # one's own price
        assert rollback_body["price"] == "0.9900"

        assert captured["results"][0].status == "rolled_back"
        client.create_order_without_preload_content.assert_not_called()

    def test_run_prod_live_v2_no_leg_killed_is_failed_end_to_end(self, monkeypatch):
        client, captured = self._run(monkeypatch, ["kill"])

        assert client.rest_client.request.call_count == 1
        assert captured["results"][0].status == "failed"
        client.create_order_without_preload_content.assert_not_called()

    def test_run_prod_live_v2_no_leg_kill_response_is_failed_end_to_end(
        self, monkeypatch, caplog,
    ):
        # The exchange's real kill: an HTTP 409 through the signed transport,
        # raised by the SDK as its ConflictException. The pair ends "failed" on
        # one order request, with no position read after it and no pause.
        slept: list = []
        monkeypatch.setattr(trader_mod.time, "sleep", lambda s: slept.append(s))
        with caplog.at_level(logging.INFO):
            client, captured = self._run(monkeypatch, ["fok_kill"])

        assert client.rest_client.request.call_count == 1
        result = captured["results"][0]
        assert result.status == "failed"
        assert result.error == "NO leg FoK not filled: status=canceled"
        assert slept == []
        assert "killed by the exchange (HTTP 409" in caplog.text
        # The only per-ticker position reads are the two baselines taken
        # before the NO leg was submitted: none follows the kill
        ticker_reads = [
            c for c in client.get_positions_without_preload_content.call_args_list
            if "ticker" in c.kwargs
        ]
        assert len(ticker_reads) == 2
        client.create_order_without_preload_content.assert_not_called()

    def test_run_prod_live_v2_yes_leg_kill_response_rolls_back_end_to_end(self, monkeypatch):
        client, captured = self._run(monkeypatch, ["full", "fok_kill", "full"])

        calls = client.rest_client.request.call_args_list
        assert len(calls) == 3
        rollback_body = calls[2].kwargs["body"]
        assert rollback_body["reduce_only"] is True
        assert rollback_body["time_in_force"] == "immediate_or_cancel"
        result = captured["results"][0]
        assert result.status == "rolled_back"
        assert result.error == "YES leg FoK not filled: status=canceled"
        client.create_order_without_preload_content.assert_not_called()

    def test_run_prod_live_v2_error_response_routes_to_position_lookup(self, monkeypatch):
        # Record what each order actually asked for, so the modelled position
        # move can be the YES leg's OWN count rather than a hardcoded number that
        # would silently drift with Kelly sizing.
        submitted: list = []
        base_orders = _order_side_effect(["full", "error"])

        def recording_orders(verb, url, headers=None, body=None):
            if TRANSFER_PATH not in url:
                submitted.append(body["count"])
            return base_orders(verb, url, headers=headers, body=body)

        client, captured = self._run(
            monkeypatch,
            ["full", "error"],
            order_side_effect=recording_orders,
            position_lookup_responses={
                # Delta semantics: the baseline read (taken before the NO leg is
                # submitted) must show FLAT, and the post-exception read must
                # show exactly the contracts the YES leg (on MAIN-EARLY, market
                # A) bought. A single static payload would give a delta of 0 — a
                # confirmed non-fill — and roll the NO leg back, the opposite of
                # what this pins.
                _TICKER_MAIN_EARLY: [
                    {"market_positions": []},
                    lambda: {
                        "market_positions": [
                            {"ticker": _TICKER_MAIN_EARLY, "position_fp": submitted[1]}
                        ]
                    },
                ],
            },
        )

        # NO leg filled, YES leg raised — exactly two order POSTs, no rollback.
        assert client.rest_client.request.call_count == 2

        lookup_calls = [
            c for c in client.get_positions_without_preload_content.call_args_list
            if c.kwargs.get("ticker") == _TICKER_MAIN_EARLY
        ]
        assert lookup_calls, "expected a position lookup for the YES-leg ticker"

        result = captured["results"][0]
        assert result.status == "executed"
        assert "ambiguous" in (result.error or "").lower()
        client.create_order_without_preload_content.assert_not_called()

    def test_run_prod_live_v2_routes_each_leg_to_its_own_shard(self, monkeypatch):
        # The behavioral point of multi-shard support: a pair whose legs live
        # on different shards is now tradeable, and each V2 body must carry
        # ITS OWN market's exchange_index — never one shared value, never the
        # -1 auto-route sentinel. Shard 1 is already funded here ($9,999), so
        # no collateral transfer is involved.
        client, captured = self._run(monkeypatch, ["full", "full"], yes_leg_shard=1)

        calls = client.rest_client.request.call_args_list
        assert len(calls) == 2
        assert all(V2_ORDER_PATH in c.args[1] for c in calls)
        assert all(TRANSFER_PATH not in c.args[1] for c in calls)

        # The NO leg on MAIN-LATE (shard 0), the YES leg on MAIN-EARLY (shard 1)
        by_ticker = {c.kwargs["body"]["ticker"]: c.kwargs["body"] for c in calls}
        assert by_ticker[_TICKER_MAIN_LATE]["exchange_index"] == 0
        assert by_ticker[_TICKER_MAIN_EARLY]["exchange_index"] == 1

        assert len(captured["results"]) == 1
        assert captured["results"][0].status == "executed"
        client.create_order_without_preload_content.assert_not_called()

    def test_run_prod_dry_run_plans_but_never_posts_a_collateral_transfer(
        self, monkeypatch, caplog,
    ):
        # The YES leg (MAIN-EARLY, market A) sits on shard 1, which holds $0 —
        # a genuine deficit. In dry-run the plan must be logged and NOTHING
        # posted: not the transfer, not the orders.
        with caplog.at_level(logging.INFO):
            client, _ = self._run(
                monkeypatch,
                [],
                yes_leg_shard=1,
                balance_payload=_SHARD1_EMPTY_BALANCE,
                dry_run=True,
            )

        assert "DRY RUN: would transfer" in caplog.text
        assert "shard 0→1" in caplog.text
        assert client.rest_client.request.call_count == 0
        client.create_order_without_preload_content.assert_not_called()

    def test_run_prod_live_transfers_collateral_before_ordering(self, monkeypatch, caplog):
        # Same deficit, live: the transfer POST must land BEFORE any order
        # POST, and the settlement poll must see the funds actually arrive
        # (the second balance read) before execution proceeds.
        with caplog.at_level(logging.INFO):
            client, captured = self._run(
                monkeypatch,
                ["full", "full"],
                yes_leg_shard=1,
                balance_payload=_SHARD1_EMPTY_BALANCE,
                balance_payload_after=_SHARD1_SETTLED_BALANCE,
                order_side_effect=_transfer_and_order_side_effect(["full", "full"]),
            )

        urls = [c.args[1] for c in client.rest_client.request.call_args_list]
        assert len(urls) == 3
        assert TRANSFER_PATH in urls[0], "collateral must move before any order"
        assert all(V2_ORDER_PATH in u for u in urls[1:])

        transfer_body = client.rest_client.request.call_args_list[0].kwargs["body"]
        assert transfer_body["source_exchange_shard"] == 0
        assert transfer_body["destination_exchange_shard"] == 1
        assert transfer_body["amount"] > 0

        assert "Collateral transfer accepted" in caplog.text
        assert "All shard collateral requirements confirmed funded." in caplog.text

        order_bodies = {
            c.kwargs["body"]["ticker"]: c.kwargs["body"]
            for c in client.rest_client.request.call_args_list[1:]
        }
        assert order_bodies[_TICKER_MAIN_LATE]["exchange_index"] == 0
        assert order_bodies[_TICKER_MAIN_EARLY]["exchange_index"] == 1

        assert captured["results"][0].status == "executed"
        client.create_order_without_preload_content.assert_not_called()

    def test_run_prod_drops_the_trade_when_its_shard_cannot_be_funded(
        self, monkeypatch, caplog,
    ):
        # Transfers reported inactive on shard 1 => the transfer is never
        # attempted, the only selected trade is dropped, and NO order is
        # submitted underfunded.
        client = _live_shape_client(
            monkeypatch,
            balance_payload=_SHARD1_EMPTY_BALANCE,
            yes_leg_shard=1,
            exchange_status_payload=_status_payload(
                _status_entry(0, description="Main"),
                _status_entry(1, transfers_active=False, description="Combos"),
            ),
            order_side_effect=_transfer_and_order_side_effect(["full", "full"]),
        )
        monkeypatch.setattr(
            main, "append_to_prod_log", lambda *a, **k: pathlib.Path("/fake/trade_log.xlsx"),
        )
        args = SimpleNamespace(dry_run=False, max_horizon_days=None)

        with caplog.at_level(logging.INFO):
            main._run_prod(client, args)

        assert "Intra-exchange transfers are not active" in caplog.text
        assert "No selected pair could be funded on its exchange shard" in caplog.text
        assert client.rest_client.request.call_count == 0
        client.create_order_without_preload_content.assert_not_called()


def _run_k_table() -> config.KTable:
    """
    The per-category k table the live-shape replays run on with per-category k on.

    12 candidates make a cell's own k. Economics (the TS pair's series EVT,
    when a test lists it so; its mid spread is 0.30) measured its own k of
    0.6 in the band of mid spread from 0.2 to 0.4, and Politics (the main
    pair's MAINEVT; mid spread 0.45) its own 0.5 in the band from 0.4 to 0.6.
    Every other cell holds too few candidates and reads its band's own k
    (0.65, 0.7, 0.8, 0.85 and 0.95 from the lowest band up), and the whole
    table measured 0.7: no k the replays size a listed pair at is a band's,
    config.py's pinned 0.75 or a run's 0.9.

    Returns:
        config.KTable: The table.
    """
    def own(count: int, k: float) -> config.KCell:
        """
        A cell that uses its own k, measured on `count` candidates.

        Args:
            count (int): How many candidates it measured.
            k (float): Their k.

        Returns:
            config.KCell: The cell.
        """
        return config.KCell(count=count, measured=k, k=k, source="own")

    bands = (own(100, 0.65), own(100, 0.7), own(100, 0.8), own(100, 0.85), own(100, 0.95))

    def few(band: int) -> config.KCell:
        """
        A cell of 5 candidates, too few, so it holds its band's k.

        Args:
            band (int): The band's index, 0 for the lowest mid spreads.

        Returns:
            config.KCell: The cell.
        """
        return config.KCell(count=5, measured=0.3, k=bands[band].k, source="band")

    return config.KTable(
        cells=(("Economics", (few(0), own(40, 0.6), few(2), few(3), few(4))),
               ("Politics", (few(0), few(1), own(40, 0.5), few(3), few(4)))),
        bands=bands, overall=own(500, 0.7), min_count=12.0, built_from="the replays' table")


@pytest.mark.usefixtures("pinned_config_toggles")
class TestLiveSettingsReachEverySite:
    """The runtime tripwire behind test_strategy.py's
    test_ast_live_path_reads_toggles_only_through_live_settings: a prod dry run and a
    dev run handed _SETTINGS (every toggle departing from the pinned config) and an
    explicit reference while live_settings, live_defaults and read_saved_live_defaults
    raise in config, scanner, strategy, trader and main, so a site reading config.py,
    the saved file or the reference raises or hands a spy the wrong value. It runs
    twice: with config.py's toggles as the reference, and with _SETTINGS saved as the
    live defaults and resolved as main() resolves them. _SETTINGS keeps both
    time-series pairs trading (at its k of 0.6 the TS pair's Kelly fraction sits
    between 0.25 and the 0.35 per-trade cap, above config.py's pinned 20% cap,
    and the main pair's own Kelly fraction is above 0.35, so that cap binds it)
    and turns rebalancing on; both seller planners get the run's settings too.
    Its "Skip if closing within" is 3 days, the shortest choice that differs
    from the pinned off. The replay's markets close on fixed dates (_CLOSE,
    2026-12-01, and _CLOSE_LATE), so main's clock is pinned (_MOMENT) well
    before them, and no run here reads today's date.

    A second case, _TABLE_SETTINGS, runs with per-category k on: a k table
    (_run_k_table), with the nine toggles a table holds fixed at their
    fixed values, which leaves eight of them equal to config.py's pinned
    ones, so its check is its own (_assert_the_table_case_departs): every
    toggle a table leaves free, the table and tier floors differ, and the
    nine are at their fixed values. There each pair is filed under its
    listed category and every sizing site reads that category's k, never
    the run's own k of 0.9.

    A third case, _DAYS_SETTINGS, is _SETTINGS with K by days on: every toggle
    but per-category k and model mode departs from the pinned config, and
    every sizing site reads the k of the 10 days between each pair's
    deadlines, never the run's own k of 0.9."""

    # 30 days before the earlier markets close: every "Skip if closing within"
    # choice passes every market of the replay
    _MOMENT = datetime.fromisoformat(_CLOSE) - timedelta(days=30)

    @pytest.fixture(autouse=True)
    def _pinned_clock(self, monkeypatch):
        """Pin main's clock to _MOMENT for every test of the class."""
        monkeypatch.setattr(main, "datetime", _Clock(self._MOMENT))

    _SETTINGS = LiveSettings(tier_floors=False, spread_band=(0.05, 0.9),
                             interval_discount=0.6, size_cap=0.35,
                             exclude_categories=("sports", "WORLD"),
                             exclude_tags=("Hockey", "sports · soccer"),
                             rebalance=True,
                             min_price_move=0.10, rebalance_min_days_to_maturity=7,
                             rebalance_wait_days=2,
                             sell_at=0.85, sell_min_days=3, buy_min_days_to_close=3,
                             pair_choice="expected")

    # Per-category k on: the nine toggles a table holds at their fixed
    # values (so no category is excluded, nothing is sold by the take-profit
    # rule and there is no minimum price move), and the toggles it leaves
    # free moved from config.py's pinned ones as _SETTINGS moves them. The
    # run's own k of 0.9 is kept but never read: at it the main pair's
    # Kelly fraction would fall under the cap and the TS pair's under 0.25
    _TABLE_SETTINGS = LiveSettings(**config.CATEGORY_K_FIXED_TOGGLES, interval_discount=0.9,
                                   size_cap=0.35, rebalance=True,
                                   rebalance_min_days_to_maturity=7,
                                   rebalance_wait_days=2, category_k=_run_k_table(),
                                   pair_choice="expected")
    # K by days on, its values measured under _SETTINGS' own rules: both pairs
    # are 10 days apart, so both read the middle value, 0.6, and no other
    # value nor the run's own k (0.9) would leave the TS pair a trade between
    # 0.25 and the 0.35 cap
    _DAYS_SETTINGS = dataclasses.replace(
        _SETTINGS, interval_discount=0.9, k_by_days=make_k_by_days(
            (0.95, 0.6, 0.85), overall=0.8, tier_floors=False, spread_band=(0.05, 0.9),
            buy_min_days_to_close=3, exclude_categories=("sports", "WORLD"),
            exclude_tags=("Hockey", "sports · soccer")))
    # With _LISTING, the category each pair's earlier market is filed under
    # by mode: the tick pair's under Sports, the shard pair's and (in dev,
    # where the held market is not left out) the held pair's under none
    _TABLE_FILED = {_TICKER_TS_EARLY: "Economics", _TICKER_MAIN_EARLY: "Politics",
                    _TICKER_TICK_A: "Sports", _TICKER_SHARD_A: None}

    # The cached /series listing: the TS pair's two series (EVT, EVTB) and
    # the main pair's (MAINEVT, MAINEVTB) under categories _SETTINGS keeps,
    # the tick pair's under Sports, which it excludes. SHARDEVT, HELDEVT and
    # their later markets' series are unlisted, so while anything is excluded
    # the filter leaves their pairs out too
    _LISTING = {
        "EVT": ["Economics", ["Inflation", "Fed"]],
        "EVTB": ["Economics", ["Inflation", "Fed"]],
        "MAINEVT": ["Politics", ["Elections"]],
        "MAINEVTB": ["Politics", ["Elections"]],
        "TICKEVT": ["Sports", ["Soccer"]],
        "TICKEVTB": ["Sports", ["Soccer"]],
    }

    # (module, spied name) — the CONSUMING modules' own bindings, and
    # config's, for the calls config's helpers make among themselves
    _SPIED = (
        (scanner_mod, ("live_time_series_floor", "max_affordable_pairs",
                       "max_kelly_fraction", "time_series_spread_refusal")),
        (strategy_mod, ("max_affordable_pairs", "time_series_profit_prob", "pair_size_cap")),
        (config, ("live_time_series_floor", "pair_size_cap")),
    )

    def _run_under_the_tripwire(self, monkeypatch, caplog, mode: str, *,
                                settings: LiveSettings | None = None,
                                reference: LiveSettings | None = None,
                                balance_payload: dict | None = None):
        """
        Run one mode under the tripwire, recording every _SPIED call.

        The account holds HELD-A (3 YES, no cost listed). On the default
        balance Kalshi values the open positions at $0, so a production run
        that trims logs one "Not trimming this run" WARNING and never asks
        seller.plan_trims; with a value above $0 it asks once. HELD-A is no
        pair (no cost), so a production run that rebalances asks
        seller.plan_add_ons once with nothing to add to, and the account's
        fills, read only for a held pair to trim or add to, are never read.

        Args:
            monkeypatch (pytest.MonkeyPatch): pytest's per-test patcher.
            caplog (pytest.LogCaptureFixture): Captures the run's log.
            mode (str): "prod" (a dry run) or "dev".
            settings (LiveSettings | None): Keyword-only. The run's toggles;
                None hands _SETTINGS.
            reference (LiveSettings | None): Keyword-only. The defaults the
                run's toggles depart from; None reads config.py's toggles
                (live_settings()) before the tripwire, and every toggle must
                then differ from settings' (with a per-category k table, as
                _assert_the_table_case_departs checks).
            balance_payload (dict | None): Keyword-only. The balance reply;
                None is _LIVE_BALANCE_PAYLOAD.

        Returns:
            tuple: (settings, reference, calls, captured) — calls maps (module
                short name, function name) to each call's (args, kwargs);
                captured holds "results", "filter", "enriched", "client",
                "plan_trims" (each trim planner call's keywords),
                "plan_add_ons" (each add-on planner call's pairs and keywords)
                and, in prod, "run_note".
        """
        settings = self._SETTINGS if settings is None else settings
        balance_payload = _LIVE_BALANCE_PAYLOAD if balance_payload is None else balance_payload
        if reference is None:
            # config.py's toggles, read before the tripwire; every toggle must
            # differ (per-category k is off on both: neither can hold a table),
            # or with a table every one it leaves free
            reference = live_settings()
            if settings.category_k is None:
                _assert_every_toggle_differs(settings, reference)
            else:
                self._assert_the_table_case_departs(settings, reference)

        client = _live_shape_client(
            monkeypatch, balance_payload=balance_payload, include_time_series=True,
        )
        captured: dict = {"client": client, "plan_trims": [], "plan_add_ons": []}
        # A fresh cached listing, so a prod run makes no request for it
        _seed_series_listing(self._LISTING)
        real_filter = main._filter_by_category

        def filter_spy(pairs, settings_, listing_client, **kwargs):
            kept = real_filter(pairs, settings_, listing_client, **kwargs)
            captured.setdefault("filter", []).append(
                (list(pairs), settings_, listing_client, list(kept)))
            return kept

        monkeypatch.setattr(main, "_filter_by_category", filter_spy)
        # Neither mode may request it (recorded: a raise there only WARNs)
        series_requests: list = []

        def no_series_request(client_, path, **params):
            series_requests.append(path)
            raise AssertionError("the fresh /series listing was requested")

        monkeypatch.setattr(historical, "_historical_get", no_series_request)
        # The filter runs first: enrichment must be handed exactly its kept pairs
        real_enrich = main.enrich_with_orderbook_prices

        def enrich_spy(client_, pairs, *args, **kwargs):
            captured.setdefault("enriched", []).append(list(pairs))
            return real_enrich(client_, pairs, *args, **kwargs)

        monkeypatch.setattr(main, "enrich_with_orderbook_prices", enrich_spy)

        def fake_append_to_prod_log(results, balance_before, balance_after, *, run_note=""):
            captured["run_note"] = run_note
            return pathlib.Path("/fake/trade_log.xlsx")

        monkeypatch.setattr(main, "append_to_prod_log", fake_append_to_prod_log)
        monkeypatch.setattr(main, "write_dev_simulation",
                            lambda *a, **k: pathlib.Path("/fake/dev_sim.xlsx"))
        real_execute = main.execute_trades

        def execute_spy(client_, specs, dry_run=False):
            captured["results"] = real_execute(client_, specs, dry_run=dry_run)
            return captured["results"]

        monkeypatch.setattr(main, "execute_trades", execute_spy)
        # The seller is handed the run's settings (a production run only: dev holds nothing)
        real_plan_sales = main.plan_sales

        def plan_sales_spy(client_, positions, labels, by_ticker, *, settings, now,
                           fee_multipliers):
            captured.setdefault("plan_sales", []).append(settings)
            return real_plan_sales(client_, positions, labels, by_ticker, settings=settings,
                                   now=now, fee_multipliers=fee_multipliers)

        monkeypatch.setattr(main, "plan_sales", plan_sales_spy)
        # ... and so is the trim planner, with the run's cash and positions value
        real_plan_trims = main.plan_trims

        def plan_trims_spy(client_, positions, labels, by_ticker, **kwargs):
            captured["plan_trims"].append(kwargs)
            return real_plan_trims(client_, positions, labels, by_ticker, **kwargs)

        monkeypatch.setattr(main, "plan_trims", plan_trims_spy)
        # ... and the add-on planner, with what the run may add to
        real_plan_add_ons = main.plan_add_ons

        def plan_add_ons_spy(client_, pairs, by_ticker, **kwargs):
            captured["plan_add_ons"].append((dict(pairs), kwargs))
            return real_plan_add_ons(client_, pairs, by_ticker, **kwargs)

        monkeypatch.setattr(main, "plan_add_ons", plan_add_ons_spy)

        # The tripwire: no module may resolve config.py's settings, or read the
        # saved defaults, this run
        def tripwire(*args, **kwargs):
            raise AssertionError("settings read during a run handed its settings")

        for module in (config, scanner_mod, strategy_mod, trader_mod, main):
            monkeypatch.setattr(module, "live_settings", tripwire)
        for module, name in ((config, "live_defaults"), (config, "read_saved_live_defaults"),
                             (main, "live_defaults")):
            monkeypatch.setattr(module, name, tripwire)

        calls: dict = {}

        def spy(module, name):
            real = getattr(module, name)
            key = (module.__name__.rsplit(".", 1)[-1], name)

            def wrapper(*args, **kwargs):
                calls.setdefault(key, []).append((args, kwargs))
                return real(*args, **kwargs)

            monkeypatch.setattr(module, name, wrapper)

        for module, names in self._SPIED:
            for name in names:
                spy(module, name)

        with caplog.at_level(logging.INFO):
            if mode == "prod":
                code = main._run_prod(
                    client, SimpleNamespace(dry_run=True, max_horizon_days=None),
                    settings, reference,
                )
            else:
                code = main._run_dev(
                    client, SimpleNamespace(sandbox_balance=1000.0, max_horizon_days=None),
                    settings, reference,
                )
        assert code == EXIT_OK
        # The seller was asked once, with the run's own settings, in production only
        if mode == "prod":
            assert len(captured["plan_sales"]) == 1
            assert captured["plan_sales"][0] is settings
            # A table holds selling off; the sale step is asked all the same,
            # since the run trims
            assert (settings.sell_at is None) is (settings.category_k is not None)
        else:
            assert "plan_sales" not in captured
        # A production run that trims asks the trim planner once when Kalshi's
        # positions value is above $0, and otherwise says why not
        not_trimming = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING
                        and r.getMessage().startswith("Not trimming this run")]
        if mode == "prod" and settings.rebalance and not balance_payload["portfolio_value"]:
            assert not_trimming == [
                "Not trimming this run: Kalshi's value of the open positions is $0.00, and "
                "a trim sized on a value that leaves them out would sell too much"]
            assert captured["plan_trims"] == []
            # Only the run's one fills read, before the market fetch, which
            # names the traded markets the fetch keeps
            assert client.get_fills_without_preload_content.call_count == 1
        elif mode == "prod" and settings.rebalance:
            assert not_trimming == [] and len(captured["plan_trims"]) == 1
        else:
            assert not_trimming == [] and captured["plan_trims"] == []
            client.get_fills_without_preload_content.assert_not_called()
        # A production run that rebalances asks the add-on planner once, with the
        # run's own settings; HELD-A is no pair, so there is nothing to add to and
        # nothing is read for it
        if mode == "prod" and settings.rebalance:
            [(pairs_to_add, add_on_keywords)] = captured["plan_add_ons"]
            assert pairs_to_add == {} and add_on_keywords["settings"] is settings
        else:
            assert captured["plan_add_ons"] == []
        # The filter ran once, on the run's settings
        ((pairs, filter_settings, listing_client, kept),) = captured["filter"]
        assert filter_settings is settings
        assert listing_client is (client if mode == "prod" else None)
        (enriched,) = captured["enriched"]
        if settings.category_k is None:
            # ... keeping both pairs and only them
            assert {p.market_a.ticker for p in kept} == {_TICKER_TS_EARLY, _TICKER_MAIN_EARLY}
            # The markets in an excluded category or tag never reached the finder
            # (the fetch and the run's market filter leave them out), so the pair
            # filter finds only the two pairs it keeps
            assert len(pairs) == len(kept)
            assert (f"Category/tag filter ({config.describe_trade_filter(settings)}): kept 2 "
                    f"of {len(pairs)} candidate pairs") in caplog.text
            # ... before enrichment, which was handed exactly the pairs it kept
            assert [id(p) for p in enriched] == [id(p) for p in kept]
            assert "Per-category k" not in caplog.text
        else:
            # ... excluding nothing, so it kept every pair and said nothing
            assert kept == pairs and "Category/tag filter" not in caplog.text
            # Each was then filed under its earlier market's listed category,
            # and enrichment handed the filed copies, in the same order
            assert [dataclasses.replace(p, category=None) for p in enriched] == kept
            filed = {**self._TABLE_FILED, **({_TICKER_HELD_A: None} if mode == "dev" else {})}
            assert {p.market_a.ticker: p.category for p in enriched} == filed
            unlisted = "SHARDEVT, HELDEVT" if mode == "dev" else "SHARDEVT"
            assert [r.getMessage() for r in caplog.records
                    if r.getMessage().startswith("Per-category k")] == [
                f"Per-category k: {unlisted.count(', ') + 1} candidate pair(s) have no "
                "category, because their series is not in Kalshi's /series listing, so the "
                f"k table gives them no k and they are not bought or added to (series: "
                f"{unlisted})"]
        # The market fetch counted the markets no pair could use, table or not
        assert "Markets no pair could use:" in caplog.text
        # ... from the fresh cached listing, with no request and no WARNING
        assert series_requests == []
        assert "Series category" not in caplog.text
        return settings, reference, calls, captured

    @staticmethod
    def _assert_the_table_case_departs(settings: LiveSettings,
                                       reference: LiveSettings) -> None:
        """
        Assert a run with a k table moves every toggle a table leaves free, and holds the rest.

        A per-category k table needs the nine toggles
        config.CATEGORY_K_FIXED_TOGGLES names at their fixed values, and
        config.py's pinned toggles hold eight of them there too (tier floors
        aside), so _assert_every_toggle_differs cannot pass for such a run.
        This checks that the nine are at their fixed values and that the
        toggles which differ from the reference are exactly every toggle a
        table leaves free, the table itself and tier floors, but model mode,
        which is off on both (model mode holds per-category k off).

        Args:
            settings (LiveSettings): The run's settings, with a table.
            reference (LiveSettings): config.py's pinned toggles, with none.

        Raises:
            AssertionError: When a toggle is not where the case needs it.
        """
        assert settings.category_k is not None and reference.category_k is None
        assert _can_hold_a_table(settings)
        differ = {name for name in config.LIVE_TOGGLE_FIELDS
                  if getattr(settings, name) != getattr(reference, name)}
        free = set(config.LIVE_TOGGLE_FIELDS) - set(config.CATEGORY_K_FIXED_TOGGLES)
        assert free == {"interval_discount", "size_cap", "rebalance",
                        "rebalance_min_days_to_maturity", "rebalance_wait_days", "category_k",
                        "model", "pair_choice"}
        assert settings.model is None and reference.model is None
        assert differ == free - {"model"} | {"tier_floors"}

    @staticmethod
    def _arg(call, index, keyword):
        args, kwargs = call
        return kwargs[keyword] if keyword in kwargs else args[index]

    def _assert_every_site_read_the_runs_settings(self, settings, calls):
        """Every spy got the run's settings (or values); both time-series pairs reached sizing."""
        arg = self._arg
        for module, names in self._SPIED:
            for name in names:
                key = (module.__name__.rsplit(".", 1)[-1], name)
                assert calls.get(key), f"{key} was never called"
        for key, index in ((("scanner", "live_time_series_floor"), 1),
                           (("config", "live_time_series_floor"), 1),
                           (("scanner", "time_series_spread_refusal"), 2),
                           (("scanner", "max_kelly_fraction"), 1)):
            for call in calls[key]:
                assert arg(call, index, "settings") is settings, key
        if settings.k_by_days is not None:
            # Each pair's forecast reads the k of the days between its
            # deadlines, 10 for both, at its own mid spread
            forecasts = {(round(arg(call, 0, "spread"), 9), arg(call, 1, "k"))
                         for call in calls[("strategy", "time_series_profit_prob")]}
            assert forecasts == {(0.3, 0.6), (0.45, 0.6)}
            assert settings.interval_discount != 0.6
        elif settings.category_k is None:
            for call in calls[("strategy", "time_series_profit_prob")]:
                assert arg(call, 1, "k") == settings.interval_discount
        else:
            # Each pair's forecast reads its own cell's k, at its mid spread:
            # the TS pair's Economics 0.6 at 0.30, the main pair's Politics 0.5
            # at 0.45, never the run's own k
            forecasts = {(round(arg(call, 0, "spread"), 9), arg(call, 1, "k"))
                         for call in calls[("strategy", "time_series_profit_prob")]}
            assert forecasts == {(0.3, 0.6), (0.45, 0.5)}
            assert settings.interval_discount not in {k for _spread, k in forecasts}
        for key in (("strategy", "pair_size_cap"), ("config", "pair_size_cap")):
            for call in calls[key]:
                assert arg(call, 1, "size_cap") == settings.size_cap, key
                # The pair type and the per-trade cap, and nothing else
                assert len(call[0]) + len(call[1]) == 2, (key, call)
        # Enrichment's affordability bound is the run's: its 0.35 cap, below
        # the 1 - k every time-series stake stays under (0.4 at the run's k of
        # 0.6 and at the smallest K by days value, 0.6 too; with a table, 0.5
        # at the table's smallest k, Politics' 0.5)
        bounds = {arg(c, 2, "fraction") for c in calls[("scanner", "max_affordable_pairs")]}
        assert bounds == {0.35}
        assert {arg(c, 0, "pair_type") for c in calls[("scanner", "max_kelly_fraction")]} == {
            "time_series"}
        # The sizer's fractions sit under the run's caps, above config.py's: the
        # run's 0.35 cap binds the main pair, and the TS pair sizes below it
        fractions = {arg(c, 2, "fraction") for c in calls[("strategy", "max_affordable_pairs")]}
        assert all(0 < f <= settings.size_cap for f in fractions), fractions
        assert settings.size_cap in fractions
        assert any(0.25 < f < settings.size_cap for f in fractions)
        sized = {arg(c, 0, "pair_type") for c in calls[("strategy", "pair_size_cap")]}
        assert sized == {"time_series"}

    def test_a_run_handed_its_settings_reads_them_at_every_site(self, monkeypatch, caplog):
        settings, reference, calls, captured = self._run_under_the_tripwire(
            monkeypatch, caplog, "prod")
        self._assert_every_site_read_the_runs_settings(settings, calls)

        results = captured["results"]
        assert {r.status for r in results} == {"simulated"}
        by_ticker = {r.spec.pair.market_a.ticker: r.spec for r in results}
        assert set(by_ticker) == {_TICKER_TS_EARLY, _TICKER_MAIN_EARLY}
        ts, main_spec = by_ticker[_TICKER_TS_EARLY], by_ticker[_TICKER_MAIN_EARLY]
        assert ts.pair.pair_type == main_spec.pair.pair_type == "time_series"
        assert ts.kelly_p == pytest.approx(1 - 0.6 * 0.30)
        assert 0.25 < ts.kelly_fraction < 0.35
        # The main pair's own Kelly fraction (at a 0.45 mid spread) is above
        # the run's 35% cap, so it stakes exactly that cap
        assert main_spec.kelly_p == pytest.approx(1 - 0.6 * 0.45)
        assert main_spec.kelly_fraction == settings.size_cap

        # pre_execution_check swallows exceptions — so none may have happened
        assert "Pre-execution check raised" not in caplog.text
        # The run named its rule, its settings (every toggle but per-category k,
        # off on both sides, marked) and the lifted time-series exposure, and no
        # other pair type's
        assert ("Time-series entry rule: "
                + config.describe_time_series_rule(False, (0.05, 0.9))) in caplog.text
        echo = f"Live settings: {describe_live_settings(settings, reference)}"
        assert echo in caplog.text and echo.count("(config:") == 14
        assert "This PRODUCTION run overrides" not in caplog.text
        assert "one time-series pair may stake up to 35%" in caplog.text
        assert "same-title pair may stake" not in caplog.text
        # The workbook's separator row carries the same marked line
        assert captured["run_note"] == f"settings: {describe_live_settings(settings, reference)}"
        assert captured["run_note"].count("(config:") == 14

    def test_a_dev_run_handed_its_settings_reads_them_at_every_site(self, monkeypatch, caplog):
        settings, reference, calls, captured = self._run_under_the_tripwire(
            monkeypatch, caplog, "dev")
        self._assert_every_site_read_the_runs_settings(settings, calls)

        results = captured["results"]
        assert {r.status for r in results} == {"simulated"}
        by_ticker = {r.spec.pair.market_a.ticker: r.spec for r in results}
        assert set(by_ticker) == {_TICKER_TS_EARLY, _TICKER_MAIN_EARLY}
        ts, main_spec = by_ticker[_TICKER_TS_EARLY], by_ticker[_TICKER_MAIN_EARLY]
        assert ts.pair.pair_type == main_spec.pair.pair_type == "time_series"
        assert ts.kelly_p == pytest.approx(1 - 0.6 * 0.30)
        assert 0.25 < ts.kelly_fraction < 0.35
        assert main_spec.kelly_fraction == settings.size_cap
        # No trade stakes more than the run's per-trade cap
        assert all(r.spec.kelly_fraction <= settings.size_cap for r in results)
        assert ("Time-series entry rule: "
                + config.describe_time_series_rule(False, (0.05, 0.9))) in caplog.text
        echo = f"Live settings: {describe_live_settings(settings, reference)}"
        assert echo in caplog.text and echo.count("(config:") == 14
        # Dev never submits an order, so never the production WARNING
        assert "This PRODUCTION run overrides" not in caplog.text

    @pytest.mark.parametrize("mode", ["prod", "dev"])
    def test_a_run_with_a_k_table_sizes_each_pair_at_its_own_k(self, monkeypatch, caplog,
                                                               mode):
        settings, reference, calls, captured = self._run_under_the_tripwire(
            monkeypatch, caplog, mode, settings=self._TABLE_SETTINGS)
        self._assert_every_site_read_the_runs_settings(settings, calls)

        results = captured["results"]
        assert {r.status for r in results} == {"simulated"}
        by_ticker = {r.spec.pair.market_a.ticker: r.spec for r in results}
        assert set(by_ticker) == {_TICKER_TS_EARLY, _TICKER_MAIN_EARLY}
        ts, main_spec = by_ticker[_TICKER_TS_EARLY], by_ticker[_TICKER_MAIN_EARLY]
        # Each pair is sized at its own cell's k, which its spec records: the
        # k the rule gives its category at its mid spread
        assert (ts.pair.category, ts.interval_discount) == ("Economics", 0.6)
        assert (main_spec.pair.category, main_spec.interval_discount) == ("Politics", 0.5)
        for spec in (ts, main_spec):
            assert spec.interval_discount == config.pair_interval_discount(
                settings, spec.pair.category, spec.pair.mid_spread, gap_days=None)
        assert ts.kelly_p == pytest.approx(1 - 0.6 * 0.30)
        assert main_spec.kelly_p == pytest.approx(1 - 0.5 * 0.45)
        # So the TS pair's Kelly fraction sits between 0.25 and the 35% cap,
        # and the main pair's own is above the cap, which binds it
        assert 0.25 < ts.kelly_fraction < 0.35
        assert main_spec.kelly_fraction == settings.size_cap
        assert "No size fits" not in caplog.text and "No k for" not in caplog.text
        assert "Pre-execution check raised" not in caplog.text
        # The echo marks the eight toggles that differ from config.py's (the
        # table, tier floors and the six toggles a table leaves free), and
        # says the run's own k goes unused
        echo = f"Live settings: {describe_live_settings(settings, reference)}"
        assert echo in caplog.text and echo.count("(config:") == 8
        assert "(unused: per-category k on)" in echo
        assert "This PRODUCTION run overrides" not in caplog.text

    @pytest.mark.parametrize("mode", ["prod", "dev"])
    def test_a_run_with_k_by_days_sizes_each_pair_at_the_k_of_its_days(self, monkeypatch,
                                                                       caplog, mode):
        settings, reference, calls, captured = self._run_under_the_tripwire(
            monkeypatch, caplog, mode, settings=self._DAYS_SETTINGS)
        self._assert_every_site_read_the_runs_settings(settings, calls)
        results = captured["results"]
        assert {r.status for r in results} == {"simulated"}
        by_ticker = {r.spec.pair.market_a.ticker: r.spec for r in results}
        assert set(by_ticker) == {_TICKER_TS_EARLY, _TICKER_MAIN_EARLY}
        ts, main_spec = by_ticker[_TICKER_TS_EARLY], by_ticker[_TICKER_MAIN_EARLY]
        assert ts.interval_discount == main_spec.interval_discount == 0.6
        assert ts.kelly_p == pytest.approx(1 - 0.6 * 0.30)
        assert main_spec.kelly_p == pytest.approx(1 - 0.6 * 0.45)
        assert 0.25 < ts.kelly_fraction < 0.35
        assert main_spec.kelly_fraction == settings.size_cap
        # The logs name the group each pair's k came from, and the settings
        # line says the run's own k goes unused; every toggle but per-category
        # k and model mode is marked
        assert caplog.text.count(
            "at k 0.600 (8-15 days between deadlines: the group's own k)") >= 2
        echo = f"Live settings: {describe_live_settings(settings, reference)}"
        assert echo in caplog.text and echo.count("(config:") == 15
        assert "(unused: K by days on)" in echo
        assert "Pre-execution check raised" not in caplog.text

    @pytest.mark.parametrize("case", ["one k", "a k table", "K by days"])
    @pytest.mark.parametrize("mode", ["prod", "dev"])
    def test_the_trim_planner_is_handed_the_runs_settings_cash_and_value(
        self, monkeypatch, caplog, mode, case,
    ):
        table = case == "a k table"
        # Kalshi values the positions at $1.50 (kept: 3 contracts can back $3.00).
        # Production hands the trim planner its settings, the cash on every shard,
        # that value and the run's one read of Kalshi's /series listing (which
        # files each held pair under a category with per-category k on); dev
        # holds nothing and never trims
        balance = {**_LIVE_BALANCE_PAYLOAD, "portfolio_value": 150}
        settings, _reference, calls, captured = self._run_under_the_tripwire(
            monkeypatch, caplog, mode, balance_payload=balance,
            settings={"one k": None, "a k table": self._TABLE_SETTINGS,
                      "K by days": self._DAYS_SETTINGS}[case])
        self._assert_every_site_read_the_runs_settings(settings, calls)
        assert (settings.rebalance, settings.min_price_move) == (
            (True, None) if table else (True, 0.10))
        if mode == "dev":
            assert captured["plan_trims"] == []
            return
        [call] = captured["plan_trims"]
        assert call["settings"] is settings
        assert call["cash_cents"] == 1_024_900 and call["positions_value_cents"] == 150
        assert call["series_categories"] == {
            "EVT": ("Economics", ("Inflation", "Fed")),
            "EVTB": ("Economics", ("Inflation", "Fed")),
            "MAINEVT": ("Politics", ("Elections",)), "MAINEVTB": ("Politics", ("Elections",)),
            "TICKEVT": ("Sports", ("Soccer",)), "TICKEVTB": ("Sports", ("Soccer",))}
        # No take-profit plan, so no pair is left out of the trim
        assert call["skip"] == frozenset()
        # No model scorer out of model mode
        assert call["model_score"] is None
        # HELD-A, held alone with no cost listed, is no pair: nothing is trimmed
        # or added to, and the fills are read only once, before the market fetch
        # (which keeps the markets the account has traded), not by a planner
        assert "Pairs to trim this run: 0 of 0" in caplog.text
        assert captured["client"].get_fills_without_preload_content.call_count == 1

    def _saved_and_resolved(self, saved: LiveSettings) -> tuple[LiveSettings, LiveSettings]:
        """
        Save these settings as the live defaults and resolve them as main() does.

        Through main._resolve_live_settings, with the scheduler's argv plus
        --dry-run (no toggle flag), before any tripwire is in place.

        Args:
            saved (LiveSettings): The settings to save: _SETTINGS,
                _TABLE_SETTINGS or _DAYS_SETTINGS.

        Returns:
            tuple[LiveSettings, LiveSettings]: (the run's settings, the saved
                defaults they were built from).
        """
        cfg = live_settings()
        # Every toggle of the saved defaults differs from config.py's (per-category
        # k is off on both: neither can hold a table), or with a table every
        # one it leaves free
        if saved.category_k is None:
            _assert_every_toggle_differs(saved, cfg)
        else:
            self._assert_the_table_case_departs(saved, cfg)
        config.save_live_defaults(saved, source="a note")
        args = SimpleNamespace(mode="prod", dry_run=True)
        settings, reference = main._resolve_live_settings(args, MagicMock())
        assert settings == reference == saved
        assert reference.origin.startswith("live_defaults.json, saved ")
        assert reference.origin.endswith(" from a note")
        return settings, reference

    @pytest.mark.parametrize("case", ["one k", "a k table", "K by days"])
    @pytest.mark.parametrize("mode", ["prod", "dev"])
    def test_a_run_from_saved_defaults_reads_them_at_every_site(
        self, monkeypatch, caplog, mode, case,
    ):
        table = case == "a k table"
        settings, reference = self._saved_and_resolved({
            "one k": self._SETTINGS, "a k table": self._TABLE_SETTINGS,
            "K by days": self._DAYS_SETTINGS}[case])
        settings, reference, calls, captured = self._run_under_the_tripwire(
            monkeypatch, caplog, mode, settings=settings, reference=reference)
        self._assert_every_site_read_the_runs_settings(settings, calls)
        results = captured["results"]
        assert {r.status for r in results} == {"simulated"}
        assert {r.spec.pair.market_a.ticker for r in results} == {_TICKER_TS_EARLY,
                                                                  _TICKER_MAIN_EARLY}
        assert {r.spec.pair.pair_type for r in results} == {"time_series"}
        # The saved table reached the sizer: each pair at its own cell's k, or
        # every pair at the run's one k (or at the k of their 10 days, 0.6 too)
        assert {r.spec.pair.market_a.ticker: r.spec.interval_discount for r in results} == (
            {_TICKER_TS_EARLY: 0.6, _TICKER_MAIN_EARLY: 0.5} if table
            else dict.fromkeys((_TICKER_TS_EARLY, _TICKER_MAIN_EARLY), 0.6))
        # The run names the saved file, and its settings carry no mark: no flag moved one
        assert f"Live defaults: {reference.origin}" in caplog.text
        echo = f"Live settings: {describe_live_settings(settings, reference)}"
        assert echo in caplog.text
        assert "(default:" not in echo and "(config:" not in echo
        assert "This PRODUCTION run overrides" not in caplog.text
        if mode == "prod":
            # The workbook's separator row names the saved file too
            assert captured["run_note"] == (
                f"settings: {describe_live_settings(settings, reference)} | defaults: "
                f"{reference.origin}")

    @pytest.mark.parametrize("mode", ["prod", "dev"])
    def test_a_run_with_no_pairs_names_its_own_rule(self, monkeypatch, caplog, mode):
        settings = dataclasses.replace(live_settings(), tier_floors=False,
                                       spread_band=(0.0, 0.5))
        reference = live_settings()
        client = _live_shape_client(monkeypatch, balance_payload=_LIVE_BALANCE_PAYLOAD)
        monkeypatch.setattr(main, "enrich_with_orderbook_prices", lambda *a, **k: [])
        monkeypatch.setattr(main, "write_dev_simulation",
                            lambda *a, **k: pathlib.Path("/fake/dev_sim.xlsx"))
        with caplog.at_level(logging.INFO):
            if mode == "prod":
                code = main._run_prod(client, SimpleNamespace(dry_run=True, max_horizon_days=None),
                                      settings, reference)
            else:
                code = main._run_dev(
                    client, SimpleNamespace(sandbox_balance=1000.0, max_horizon_days=None),
                    settings, reference)
        assert code == EXIT_OK
        (line,) = [r.getMessage() for r in caplog.records
                   if r.getMessage().startswith("No qualifying pairs found")]
        assert config.describe_time_series_rule(False, (0.0, 0.5)) in line, line
        assert config.describe_time_series_rule(True, (0.0, 1.0)) not in line, line
        assert ("in sandbox" in line) is (mode == "dev")


@pytest.mark.usefixtures("pinned_config_toggles")
class TestPerCategoryKInARun:
    """With per-category k on, a live run files each pair it may buy or add
    to under its earlier market's category in Kalshi's /series listing
    (main._with_categories, through historical.listed_category) and sizes it
    at that category's k from the table, and a Kelly trim files each held
    pair the same way (seller.plan_trims). A pair whose series the listing
    lacks is neither sized, added to nor trimmed, and one WARNING counts
    such pairs by series; a run whose listing could not be read buys, adds
    to and trims nothing, though with Rebalance on it still asks its sale
    step. With the mode off the listing files nothing: a run trades and
    logs exactly what it would with the filing step left out, whatever the
    listing holds.

    The runs use the live-shape client (_live_shape_client) and _run_k_table:
    the TS pair (series EVT, mid spread 0.30) is sized at Economics' own
    0.6 when EVT is listed under Economics, the main pair (MAINEVT, 0.45)
    at Politics' own 0.5. Per-category k holds "Skip if closing within" off,
    so no run here reads the date."""

    # Kalshi's /series listing for the helper's own pairs, as
    # load_series_categories gives it (series -> (category, tags)): one
    # series under Politics, the later markets' KXLATER under Sports, and
    # one listed with no category
    _LISTING = {"KXPOL": ("Politics", ("Elections",)), "KXLATER": ("Sports", ()),
                "KXBLANK": ("", ())}
    # The live-shape replay's listing with every tradeable pair's series in it
    # (each pair's earlier and later markets' series alike)
    _RUN_LISTING = {"EVT": ["Economics", []], "EVTB": ["Economics", []],
                    "MAINEVT": ["Politics", []], "MAINEVTB": ["Politics", []],
                    "TICKEVT": ["Sports", []], "TICKEVTB": ["Sports", []]}
    _NO_LISTING = ("Per-category k is on but Kalshi's category listing could not be read: no "
                   "pair is bought or added to this run")
    _NO_TRIM_LISTING = ("Not trimming any held pair this run: per-category k is on but "
                        "Kalshi's category listing could not be read, so no held pair's "
                        "category, and so no k to trim it at, is known")
    _TS_TITLE = "ts event | will z happen by ? | outcome"

    @staticmethod
    def _on(**changes) -> LiveSettings:
        """
        config.py's pinned toggles with per-category k on (_run_k_table).

        Args:
            **changes: Other LiveSettings fields to replace.

        Returns:
            LiveSettings: The settings, the nine toggles a table holds at their fixed values.
        """
        return dataclasses.replace(live_settings(), **config.CATEGORY_K_FIXED_TOGGLES,
                                   category_k=_run_k_table(), **changes)

    @staticmethod
    def _unlisted(series: str) -> str:
        """
        The WARNING that counts the pairs with no category, for the series named.

        Args:
            series (str): The series, as the line names them ("A, B").

        Returns:
            str: The line, counting one pair a series.
        """
        return (f"Per-category k: {series.count(', ') + 1} candidate pair(s) have no category, "
                "because their series is not in Kalshi's /series listing, so the k table "
                f"gives them no k and they are not bought or added to (series: {series})")

    @staticmethod
    def _pair(event_ticker, title: str = "pair", *, held=None,
              category: str | None = None) -> scanner_mod.CandidatePair:
        """
        A time-series candidate pair whose earlier market is on event_ticker.

        Its later market is on an event of the KXLATER series, listed under
        another category, so a pair filed by its later market would show.

        Args:
            event_ticker: The earlier market's event ticker (any value).
            title (str): The pair's title, and its markets' ticker stem.
            held (scanner.HeldPair | None): Keyword-only. The held pair it adds to.
            category (str | None): Keyword-only. A category it already carries.

        Returns:
            scanner.CandidatePair: The pair, unpriced.
        """
        return scanner_mod.CandidatePair(
            market_a=SimpleNamespace(ticker=f"{title}-A", event_ticker=event_ticker),
            market_b=SimpleNamespace(ticker=f"{title}-B", event_ticker="KXLATER-26DEC31"),
            pA=0.30, pB=0.60, nA=0.70, tradeable=True, canonical_title=title,
            pair_type="time_series", nB=0.40, held=held, category=category)

    def test_with_the_mode_off_the_pairs_come_back_untouched(self, caplog):
        pairs = [self._pair("KXPOL-26NOV"), self._pair("KXNONE-26", "unlisted")]
        off = live_settings()
        assert off.category_k is None
        with caplog.at_level(logging.DEBUG):
            for listing in (None, {}, self._LISTING):
                assert main._with_categories(pairs, off, listing) is pairs
        assert caplog.records == []
        assert [p.category for p in pairs] == [None, None]

    def test_each_pair_is_filed_by_its_earlier_markets_series(self, caplog):
        held = scanner_mod.HeldPair(sides=(("add-on-A", "yes"), ("add-on-B", "no")), count=30.0,
                                    cost_dollars=18.9, value_dollars=18.0, fees_dollars=0.9)
        pairs = [self._pair("KXPOL-26NOV", "politics"), self._pair("KXLATER-26JAN", "sports"),
                 self._pair("KXPOL-26DEC", "add-on", held=held),
                 self._pair("KXBLANK-26", "blank"),
                 # A category the listing does not give is never kept
                 self._pair("KXPOL-26OCT", "refiled", category="Crypto")]
        with caplog.at_level(logging.DEBUG):
            filed = main._with_categories(pairs, self._on(), self._LISTING)
        # By market A's series, though every market B is on KXLATER (Sports);
        # a series listed with no category reads "Uncategorised"
        assert [p.category for p in filed] == [
            "Politics", "Sports", "Politics", "Uncategorised", "Politics"]
        # Copies, in order, that differ only in their category; an add-on stays one
        assert [p.category for p in pairs] == [None, None, None, None, "Crypto"]
        assert [dataclasses.replace(p, category=None) for p in filed] == [
            dataclasses.replace(p, category=None) for p in pairs]
        assert not any(copy is pair for copy, pair in zip(filed, pairs, strict=True))
        assert filed[2].held is held
        # Every series listed: nothing to say
        assert caplog.records == []

    @pytest.mark.parametrize("listing", [None, {}], ids=["none", "empty"])
    def test_with_no_listing_no_pair_is_kept(self, caplog, listing):
        pairs = [self._pair("KXPOL-26NOV")]
        with caplog.at_level(logging.DEBUG):
            assert main._with_categories(pairs, self._on(), listing) == []
        assert [(r.levelno, r.getMessage()) for r in caplog.records] == [
            (logging.WARNING, self._NO_LISTING)]

    def test_the_pairs_whose_series_is_not_listed_are_counted_by_series(self, monkeypatch,
                                                                        caplog):
        # main binds the most series a line names by value; 3 here. KXB is
        # on three unlisted pairs, KXA and the pairs with no event ticker on
        # two each, five more series on one each: the most frequent first,
        # a tie in the order first met
        monkeypatch.setattr(main, "CATEGORY_FILTER_MAX_NAMED_SERIES", 3)
        events = ["KXA-1", "KXB-1", "KXB-2", "KXA-2", "KXC-1", "KXB-3", "", None, "KXD-1",
                  "KXE-1", "KXF-1", "KXG-1", "KXPOL-26NOV"]
        pairs = [self._pair(event, f"p{i}") for i, event in enumerate(events)]
        with caplog.at_level(logging.DEBUG):
            filed = main._with_categories(pairs, self._on(), self._LISTING)
        assert [p.category for p in filed] == [None] * 12 + ["Politics"]
        assert [(r.levelno, r.getMessage()) for r in caplog.records] == [
            (logging.WARNING, "Per-category k: 12 candidate pair(s) have no category, because "
                              "their series is not in Kalshi's /series listing, so the k table "
                              "gives them no k and they are not bought or added to (series: "
                              "KXB, KXA, (no event ticker), and 5 more)")]

    @staticmethod
    def _prod_dry_run(client, monkeypatch, caplog, settings: LiveSettings) -> tuple[int, dict]:
        """
        Run a production dry run on these settings, recording what three steps were handed.

        Args:
            client: The live-shape client.
            monkeypatch (pytest.MonkeyPatch): pytest's per-test patcher.
            caplog (pytest.LogCaptureFixture): Captures the run's log.
            settings (LiveSettings): The run's toggles.

        Returns:
            tuple[int, dict]: The exit code, and for "plan_sales", "plan_trims"
                and "execute_trades" each call's keywords and what it returned.
        """
        seen: dict = {"plan_sales": [], "plan_trims": [], "execute_trades": []}

        def recorder(name: str):
            """A stand-in for main's `name` that records each call and its result."""
            real = getattr(main, name)

            def spy(*args, **kwargs):
                """Call main's own step, and record its keywords and result."""
                result = real(*args, **kwargs)
                seen[name].append((kwargs, result))
                return result

            return spy

        for name in seen:
            monkeypatch.setattr(main, name, recorder(name))
        monkeypatch.setattr(main, "append_to_prod_log",
                            lambda *a, **k: pathlib.Path("/fake/trade_log.xlsx"))
        caplog.clear()
        with caplog.at_level(logging.INFO):
            code = main._run_prod(client, _args(dry_run=True), settings, live_settings())
        return code, seen

    @staticmethod
    def _dev_run(client, monkeypatch, caplog, settings: LiveSettings) -> tuple[int, list]:
        """
        Run a dev run on these settings.

        Args:
            client: The live-shape client.
            monkeypatch (pytest.MonkeyPatch): pytest's per-test patcher.
            caplog (pytest.LogCaptureFixture): Captures the run's log.
            settings (LiveSettings): The run's toggles.

        Returns:
            tuple[int, list]: The exit code and the simulated results.
        """
        captured = _capture_dev_simulation(monkeypatch)
        caplog.clear()
        with caplog.at_level(logging.INFO):
            code = main._run_dev(client, SimpleNamespace(sandbox_balance=1000.0,
                                                         max_horizon_days=None),
                                 settings, live_settings())
        return code, captured["results"]

    @staticmethod
    def _held_ts_client(monkeypatch):
        """
        The live-shape client holding HELD-A and 30 of each side of the TS pair.

        Kalshi values the open positions at $22.50, which the 63 contracts
        held can back, and every held market last traded ten days ago, so the
        TS pair may be trimmed or added to.

        Args:
            monkeypatch (pytest.MonkeyPatch): pytest's per-test patcher.

        Returns:
            MagicMock: The client.
        """
        return _live_shape_client(
            monkeypatch, balance_payload={**_LIVE_BALANCE_PAYLOAD, "portfolio_value": 2_250},
            include_time_series=True, held_rows=_HELD_TS_PAIR,
            fill_rows=_trim_fills(_TICKER_TS_EARLY, _TICKER_TS_LATE, _TICKER_HELD_A))

    @staticmethod
    def _traded(results) -> dict:
        """Each trade's market A, with the category and k it was sized at."""
        return {r.spec.pair.market_a.ticker: (r.spec.pair.category, r.spec.interval_discount)
                for r in results}

    def test_with_no_listing_a_production_run_buys_adds_to_and_trims_nothing(
            self, monkeypatch, caplog):
        # The account holds the TS pair, which the run could add to and trim;
        # Kalshi's listing comes back empty
        client = self._held_ts_client(monkeypatch)
        _seed_series_listing({})
        code, seen = self._prod_dry_run(client, monkeypatch, caplog,
                                        self._on(rebalance=True))
        assert code == EXIT_OK
        messages = _messages(caplog)
        # Nothing is bought or added to: the time-series finder found the
        # add-on, and the filing step kept nothing
        assert seen["execute_trades"] == []
        assert "Time-series pairs that add to a held pair: 1" in messages
        assert not [m for m in messages if m.startswith(("Trade computed", "Not adding to held",
                                                         "No k for", "No size fits"))]
        # ... nor trimmed: the trim planner was handed the empty listing and
        # planned nothing, before reading anything for a pair
        [(trim_keywords, trims)] = seen["plan_trims"]
        assert trim_keywords["series_categories"] == {} and trims == []
        assert "Pairs to trim this run: 0 of 0" in messages
        assert not [m for m in messages if m.startswith("Kelly trim check")]
        assert [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING
                and ("per-category" in r.getMessage().lower()
                     or r.getMessage().startswith("Not trimming"))] == [
            self._NO_TRIM_LISTING, self._NO_LISTING]
        # The sale step was still asked: per-category k holds selling off, so
        # it planned nothing, but no listing would have stopped it
        [(sale_keywords, sales)] = seen["plan_sales"]
        assert sale_keywords["settings"].sell_at is None and sales == []
        assert "series_categories" not in sale_keywords
        # The run's closing line names the missing listing, not the entry rule
        assert ("No qualifying pairs found ("
                f"{TestNoPairsMsg._NO_LISTING_CLAUSE}).") in messages

    def test_with_no_listing_a_dev_run_buys_nothing(self, monkeypatch, caplog):
        client = _live_shape_client(monkeypatch, balance_payload=_LIVE_BALANCE_PAYLOAD,
                                    include_time_series=True)
        _seed_series_listing({})
        code, results = self._dev_run(client, monkeypatch, caplog, self._on())
        assert code == EXIT_OK and results == []
        assert [r.getMessage() for r in caplog.records
                if r.levelno == logging.WARNING
                and r.getMessage().startswith("Per-category k")] == [self._NO_LISTING]
        # The run's closing line names the missing saved copy, not the entry rule
        assert ("No qualifying pairs found in sandbox ("
                f"{TestNoPairsMsg._NO_LISTING_DEV_CLAUSE}). "
                "Simulation file will contain headers only.") in _messages(caplog)

    @pytest.mark.parametrize("mode", ["prod", "dev"])
    def test_with_the_mode_off_and_no_listing_a_run_buys_as_it_always_has(
            self, monkeypatch, caplog, mode):
        # The same run with an empty listing and with one naming every series:
        # the same trades, at the run's own k, filed under no category
        runs = []
        for listing in ({}, self._RUN_LISTING):
            client = _live_shape_client(monkeypatch, balance_payload=_LIVE_BALANCE_PAYLOAD,
                                        include_time_series=True)
            _seed_series_listing(listing)
            if mode == "prod":
                code, seen = self._prod_dry_run(client, monkeypatch, caplog, live_settings())
                [(_kwargs, results)] = seen["execute_trades"]
            else:
                code, results = self._dev_run(client, monkeypatch, caplog, live_settings())
            assert code == EXIT_OK
            # No line of the filing step's, or of a trim's for it
            assert not [m for m in _messages(caplog) if m.startswith("Per-category k")
                        or "per-category k is on" in m]
            # The trades finish in any order, so they are compared by market A
            runs.append(sorted((r.spec for r in results),
                               key=lambda spec: spec.pair.market_a.ticker))
        empty, listed = runs
        assert empty == listed
        assert {spec.pair.market_a.ticker: (spec.pair.category, spec.interval_discount)
                for spec in empty} == {_TICKER_TS_EARLY: (None, 0.75),
                                       _TICKER_MAIN_EARLY: (None, 0.75)}

    @pytest.mark.parametrize("mode", ["prod", "dev"])
    def test_with_the_mode_off_a_run_is_what_it_is_with_no_filing_step(
            self, monkeypatch, caplog, mode):
        # Three runs on a listing that names every tradeable pair's series:
        # as it is, with the filing step left out, and with a filing step
        # that files whatever the mode (the check's own control)
        def skipped(pairs, settings, series_categories):
            """No filing step: the pairs as they came."""
            return pairs

        def files_anyway(pairs, settings, series_categories):
            """A filing step that files each pair whatever the mode."""
            return [dataclasses.replace(pair, category=historical.listed_category(
                pair.market_a.event_ticker, series_categories)) for pair in pairs]

        def run(step) -> tuple[list, list]:
            """One run with `step` as the filing step (None: main's own); its specs and lines."""
            with monkeypatch.context() as patch:
                if step is not None:
                    patch.setattr(main, "_with_categories", step)
                client = _live_shape_client(patch, balance_payload=_LIVE_BALANCE_PAYLOAD,
                                            include_time_series=True)
                _seed_series_listing(self._RUN_LISTING)
                if mode == "prod":
                    code, seen = self._prod_dry_run(client, patch, caplog, live_settings())
                    [(_kwargs, results)] = seen["execute_trades"]
                else:
                    code, results = self._dev_run(client, patch, caplog, live_settings())
            assert code == EXIT_OK
            # The trades finish in any order, and so do their lines, so both
            # are compared sorted; a line of the process's peak memory varies
            # from run to run
            return (sorted((r.spec for r in results), key=lambda spec: spec.pair.market_a.ticker),
                    sorted(m for m in _messages(caplog) if not m.startswith("Peak RSS")))

        specs, lines = run(None)
        assert {spec.pair.market_a.ticker for spec in specs} == {_TICKER_TS_EARLY,
                                                                 _TICKER_MAIN_EARLY}
        assert (specs, lines) == run(skipped)
        # The control: filing with the mode off would change what is recorded
        filed_specs, _filed_lines = run(files_anyway)
        assert {spec.pair.category for spec in filed_specs} == {"Economics", "Politics"}
        assert filed_specs != specs

    @pytest.mark.parametrize("mode", ["prod", "dev"])
    def test_a_new_pair_whose_series_is_not_listed_is_not_sized(self, monkeypatch, caplog,
                                                                mode):
        # The listing lacks the TS pair's series EVT: the main pair is still
        # sized at Politics' own k, the TS pair at none
        client = _live_shape_client(monkeypatch, balance_payload=_LIVE_BALANCE_PAYLOAD,
                                    include_time_series=True)
        _seed_series_listing({"MAINEVT": ["Politics", []], "MAINEVTB": ["Politics", []],
                              "TICKEVT": ["Sports", []], "TICKEVTB": ["Sports", []]})
        if mode == "prod":
            code, seen = self._prod_dry_run(client, monkeypatch, caplog, self._on())
            [(_kwargs, results)] = seen["execute_trades"]
        else:
            code, results = self._dev_run(client, monkeypatch, caplog, self._on())
        assert code == EXIT_OK
        assert self._traded(results) == {_TICKER_MAIN_EARLY: ("Politics", 0.5)}
        messages = _messages(caplog)
        assert (f"No k for '{self._TS_TITLE}' (TS-EARLY / TS-LATE) (category none, mid spread "
                "0.300): not sized") in messages
        assert not [m for m in messages if m.startswith("No size fits")]
        unlisted = "SHARDEVT, HELDEVT, EVT" if mode == "dev" else "SHARDEVT, EVT"
        assert [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING
                and r.getMessage().startswith("Per-category k")] == [self._unlisted(unlisted)]

    def test_a_held_pair_whose_series_is_not_listed_is_neither_added_to_nor_trimmed(
            self, monkeypatch, caplog):
        def run(listing: dict) -> tuple[dict, list]:
            """A dry run holding the TS pair on this listing: what it traded and logged."""
            with monkeypatch.context() as patch:
                client = self._held_ts_client(patch)
                _seed_series_listing(listing)
                code, seen = self._prod_dry_run(client, patch, caplog,
                                                self._on(rebalance=True))
            assert code == EXIT_OK
            [(_kwargs, results)] = seen["execute_trades"]
            [(trim_keywords, trims)] = seen["plan_trims"]
            assert trim_keywords["series_categories"] == historical._parse_series_categories(
                listing) and trims == []
            return self._traded(results), _messages(caplog)

        # EVT unlisted: the add-on is refused for want of a k, and the held
        # pair is not trimmed
        traded, messages = run({"MAINEVT": ["Politics", []], "MAINEVTB": ["Politics", []],
                                "TICKEVT": ["Sports", []], "TICKEVTB": ["Sports", []]})
        assert traded == {_TICKER_MAIN_EARLY: ("Politics", 0.5)}
        assert (f"Not adding to held pair '{self._TS_TITLE}' (TS-EARLY / TS-LATE): no k "
                "(category none, mid spread 0.300)") in messages
        assert ("Not trimming YES TS-EARLY / NO TS-LATE: the series of TS-EARLY is not in "
                "Kalshi's category listing, so with per-category k on it has no k to be "
                "trimmed at") in messages
        assert "Pairs to trim this run: 0 of 1" in messages
        assert not [m for m in messages if m.startswith("Kelly trim check")]
        assert self._unlisted("SHARDEVT, EVT") in messages
        # EVT listed under Economics: the same held pair is added to at
        # Economics' own k, and looked at for a trim at it (it keeps all 30)
        traded, messages = run(self._RUN_LISTING)
        assert traded == {_TICKER_TS_EARLY: ("Economics", 0.6),
                          _TICKER_MAIN_EARLY: ("Politics", 0.5)}
        [check] = [m for m in messages if m.startswith("Kelly trim check")]
        assert check.startswith("Kelly trim check: YES TS-EARLY / NO TS-LATE (time-series), "
                                "30 each, ")
        assert (" pays 82.0% at k 0.60 ('Economics' in band 0.2-0.4: the cell's own k), "
                in check) and check.endswith(" -> keep")
        assert not [m for m in messages if m.startswith("Not adding to held")]

    def test_a_dry_run_trims_a_held_pair_at_its_cells_k(self, monkeypatch, caplog):
        # 90 of each side of the TS pair, with no size cap: Kelly's own share
        # sets the trim, so its count follows the pair's k. The same run with
        # per-category k off at Economics' 0.6 logs the same check line, less
        # the k's words, and sells as many; at the run's own k (0.75) it sells 31
        def run(**changes) -> tuple[str, list, dict]:
            """A dry run holding 90 of each side; its check line, would-sell lines and trims."""
            with monkeypatch.context() as patch:
                exchange = _trim_exchange(patch, held_rows=_HELD_TS_PAIR_90,
                                          before=_TS90_BEFORE, include_time_series=True)
                _seed_series_listing({"EVT": ["Economics", []], "EVTB": ["Economics", []],
                                      "MAINEVT": ["Politics", []],
                                      "MAINEVTB": ["Politics", []]})
                code, seen, _report = _run_selling(exchange, patch, caplog, dry_run=True,
                                                   rebalance=True, size_cap=1.0, **changes)
            assert code == EXIT_OK
            messages = _messages(caplog)
            [check] = [m for m in messages if m.startswith("Kelly trim check: ")]
            would = [m for m in messages if m.startswith("[DRY RUN] Would sell")]
            [trims] = seen["plan_trims"]
            return check, would, trims

        on_check, on_would, on_trims = run(**config.CATEGORY_K_FIXED_TOGGLES,
                                           category_k=_run_k_table())
        assert on_trims["series_categories"] == {"EVT": ("Economics", ()),
                                                 "EVTB": ("Economics", ()),
                                                 "MAINEVT": ("Politics", ()),
                                                 "MAINEVTB": ("Politics", ())}
        off_check, off_would, off_trims = run(interval_discount=0.6)
        assert off_trims["settings"].category_k is None
        named = " at k 0.60 ('Economics' in band 0.2-0.4: the cell's own k)"
        assert off_check.count("pays 82.0%, ") == 1
        assert on_check == off_check.replace("pays 82.0%, ", f"pays 82.0%{named}, ")
        assert on_would == off_would and len(on_would) == 1
        sold = int(on_check.rsplit("-> sell ", 1)[1])
        assert 0 < sold != 31
        run_k_check, _would, _trims = run()
        assert run_k_check.endswith("-> sell 31")


@pytest.mark.usefixtures("pinned_config_toggles")
class TestSavedLiveDefaults:
    """A live run through main() starts from the saved live defaults: one read of
    the file per run (a counting spy), the file named on a "Live defaults:" line,
    each field a flag moves marked "(default: X)" (plus the production WARNING
    when orders go out), and the trade log's separator note naming the file. The
    saved values differ from the pinned config.py toggles in every field, so a
    site that read config.py instead would show."""

    # Every toggle differs from the pinned constants; both pairs of the
    # live-shape replay trade under it
    _SAVED = TestLiveSettingsReachEverySite._SETTINGS

    @pytest.fixture(autouse=True)
    def _pinned_clock(self, monkeypatch):
        """
        Pin main's clock well before the replay's fixed market closes.

        _SAVED turns "Skip if closing within" on, so a run that reaches the
        market filter must not read today's date.
        """
        monkeypatch.setattr(main, "datetime", _Clock(TestLiveSettingsReachEverySite._MOMENT))

    def _save(self) -> LiveSettings:
        """
        Save _SAVED as this test's live defaults.

        Returns:
            LiveSettings: The saved defaults as read back (their origin names the
                file and the "a note" source).
        """
        cfg = live_settings()
        # Per-category k is off on both: neither can hold a table
        _assert_every_toggle_differs(self._SAVED, cfg)
        return config.save_live_defaults(self._SAVED, source="a note")

    def test_the_schedulers_argv_runs_on_the_saved_defaults_read_once(
        self, monkeypatch, caplog,
    ):
        saved = self._save()
        reads: list = []
        real_read = config.read_saved_live_defaults

        def counting_read():
            """
            Count one read of the saved file, then read it.

            Returns:
                LiveSettings | None: What config.read_saved_live_defaults returns.
            """
            reads.append(1)
            return real_read()

        monkeypatch.setattr(config, "read_saved_live_defaults", counting_read)
        # Every parse of the file's bytes too, so a second read that bypasses the
        # reader would still be counted
        parses: list = []
        real_parse = config._settings_from_bytes

        def counting_parse(data: bytes) -> LiveSettings:
            """
            Count one parse of saved-defaults bytes, then parse them.

            Args:
                data (bytes): The file's bytes.

            Returns:
                LiveSettings: What config._settings_from_bytes returns.
            """
            parses.append(1)
            return real_parse(data)

        monkeypatch.setattr(config, "_settings_from_bytes", counting_parse)
        seen: dict = {}
        real_prod = main._run_prod

        def prod_spy(client, args, settings, reference, report=None, model=None):
            """
            Record what main() hands the production run mode, then run it.

            Args:
                client: The client main() built.
                args (argparse.Namespace): The parsed flags.
                settings (LiveSettings): The run's settings.
                reference (LiveSettings): The saved defaults they were built from.
                report (reporter.RunReport | None): The run report, passed on.

            Returns:
                int: What main._run_prod returns.
            """
            seen.update(settings=settings, reference=reference)
            return real_prod(client, args, settings, reference, report=report)

        with caplog.at_level(logging.INFO):
            out = _main_with(
                monkeypatch, ["--mode", "prod"], _run_prod=prod_spy,
                read_account_balance=lambda client: _account(MIN_BALANCE_CENTS - 1),
            )
        assert out["code"] == EXIT_SKIPPED_LOW_BALANCE
        # One read for the whole run, before logging, the client and the run mode
        assert len(reads) == 1 and len(parses) == 1
        assert seen["settings"] == seen["reference"] == self._SAVED
        assert seen["settings"].origin == seen["reference"].origin == saved.origin
        assert saved.origin.startswith("live_defaults.json, saved ")
        assert saved.origin.endswith(" from a note")
        # The file is named, and the settings line carries no mark
        info = [r.getMessage() for r in caplog.records if r.levelno == logging.INFO]
        assert f"Live defaults: {saved.origin}" in info
        (line,) = [m for m in info if m.startswith("Live settings:")]
        assert line == f"Live settings: {describe_live_settings(self._SAVED)}"
        assert "(default:" not in line and "(config:" not in line
        assert "PRODUCTION run overrides" not in caplog.text

    def test_a_flag_marks_the_saved_default_and_warns(self, monkeypatch, caplog):
        self._save()
        code = _prod_until_the_balance_gate(
            monkeypatch, ["--interval-discount", "0.7"], caplog)
        assert code == EXIT_SKIPPED_LOW_BALANCE
        (line,) = [r.getMessage() for r in caplog.records
                   if r.levelno == logging.INFO and r.getMessage().startswith("Live settings:")]
        assert "k 0.7 (default: 0.6)" in line
        assert line.count("(default:") == 1 and "(config:" not in line
        warned = [r for r in caplog.records if r.levelno == logging.WARNING
                  and "This PRODUCTION run overrides the saved live defaults" in r.getMessage()]
        assert len(warned) == 1

    def test_the_separator_note_names_the_saved_defaults(self, monkeypatch, caplog):
        saved = self._save()
        client = _live_shape_client(
            monkeypatch, balance_payload=_LIVE_BALANCE_PAYLOAD, include_time_series=True)
        # A fresh cached listing for the saved category/tag filter: no request
        _seed_series_listing(TestLiveSettingsReachEverySite._LISTING)
        captured: dict = {}

        def fake_append_to_prod_log(results, balance_before, balance_after, *, run_note=""):
            """
            Record the run's results and separator note instead of writing a workbook.

            Args:
                results (list[TradeResult]): The run's trade results.
                balance_before (float): The balance before the run, in dollars.
                balance_after (float | None): The balance after it, in dollars.
                run_note (str): Keyword-only. The separator row's note.

            Returns:
                pathlib.Path: A path standing in for the workbook.
            """
            captured["results"] = results
            captured["run_note"] = run_note
            return pathlib.Path("/fake/trade_log.xlsx")

        monkeypatch.setattr(main, "append_to_prod_log", fake_append_to_prod_log)
        with caplog.at_level(logging.INFO):
            out = _main_with(monkeypatch, ["--mode", "prod", "--dry-run", "--size-cap", "20"],
                             _run_prod=main._run_prod, build_client=lambda mode: client)
        assert out["code"] == EXIT_OK
        assert {r.status for r in captured["results"]} == {"simulated"}
        note = captured["run_note"]
        assert note.startswith("settings: ")
        assert "per-trade cap 20% (default: 35%)" in note
        assert note.count("(default:") == 1 and "same-title" not in note
        assert note.endswith(f" | defaults: {saved.origin}")


# A third deadline of the TS-EARLY / TS-LATE question, in an event of its own
# on a series of its own (EVTC), so it can pair with either
_TICKER_TS_MID = "TS-MID"
_TS_MID_MARKET = _mk_market(
    _TICKER_TS_MID, "EVTC-TS-MID", "Will Z happen by December 6, 2026?", "Outcome",
    "0.45", "0.55", price_level_structure="linear_cent", close_time="2026-12-06T00:00:00Z",
)


@pytest.mark.usefixtures("pinned_config_toggles")
class TestRunProdHeldLadders:
    """A production run makes no new time-series trade on a ladder it already
    holds, whether or not the held market is in this run's market list. If a
    held market cannot be looked up, the run makes no time-series trade at
    all."""

    @staticmethod
    def _dry_run(client, monkeypatch, caplog, expected_code=EXIT_OK) -> list:
        """Run a production dry run, check its exit code, and return the
        simulated trades' results."""
        captured: dict = {}

        def fake_append_to_prod_log(results, balance_before, balance_after, *, run_note=""):
            captured["results"] = results
            return pathlib.Path("/fake/trade_log.xlsx")

        monkeypatch.setattr(main, "append_to_prod_log", fake_append_to_prod_log)
        with caplog.at_level(logging.INFO):
            code = main._run_prod(client, _args(dry_run=True))
        assert code == expected_code
        return captured.get("results", [])

    @staticmethod
    def _traded(results) -> set:
        return {(r.spec.pair.pair_type, r.spec.pair.market_a.ticker) for r in results}

    def test_the_time_series_pair_trades_when_no_ladder_is_held(self, monkeypatch, caplog):
        # control for the tests below: the same books trade both time-series pairs
        client = _live_shape_client(monkeypatch, balance_payload=_LIVE_BALANCE_PAYLOAD,
                                    include_time_series=True)
        results = self._dry_run(client, monkeypatch, caplog)
        assert self._traded(results) == {("time_series", _TICKER_TS_EARLY),
                                         ("time_series", _TICKER_MAIN_EARLY)}
        # HELD-A is in the market list, so nothing was looked up
        assert ("Open ladder exposure: 1 held market(s) in 1 event(s), asking 1 question(s) "
                "(0 looked up") in caplog.text
        client.get_market_without_preload_content.assert_not_called()

    def test_a_run_that_holds_nothing_still_trades_time_series(self, monkeypatch, caplog):
        # An empty held set is a lookup that worked, not one that failed
        client = _live_shape_client(monkeypatch, balance_payload=_LIVE_BALANCE_PAYLOAD,
                                    include_time_series=True, include_held_position=False)
        results = self._dry_run(client, monkeypatch, caplog)
        assert ("time_series", _TICKER_TS_EARLY) in self._traded(results)
        assert ("Open ladder exposure: 0 held market(s) in 0 event(s), asking 0 question(s) "
                "(0 looked up") in caplog.text
        assert "on a ladder we already hold" not in caplog.text

    def test_a_held_rung_in_the_market_list_blocks_its_ladder(self, monkeypatch, caplog):
        client = _live_shape_client(
            monkeypatch, balance_payload=_LIVE_BALANCE_PAYLOAD, include_time_series=True,
            extra_events=(_ev("TS Event", _TS_MID_MARKET),), extra_held=(_TICKER_TS_MID,),
        )
        results = self._dry_run(client, monkeypatch, caplog)
        # The main pair's trade goes ahead; the TS pair shares the held question
        assert self._traded(results) == {("time_series", _TICKER_MAIN_EARLY)}
        assert ("Open ladder exposure: 2 held market(s) in 2 event(s), asking 2 question(s) "
                "(0 looked up") in caplog.text
        assert ("Time-series candidates refused because one of their markets is on a "
                "ladder we already hold (counted before every other check): 1") in caplog.text
        client.get_market_without_preload_content.assert_not_called()

    def test_a_held_rung_missing_from_the_market_list_is_looked_up(self, monkeypatch, caplog):
        client = _live_shape_client(
            monkeypatch, balance_payload=_LIVE_BALANCE_PAYLOAD, include_time_series=True,
            extra_held=(_TICKER_TS_MID,),
        )
        # The market is closed but not yet paid out, so the run's list lacks it
        client.get_market_without_preload_content = MagicMock(
            return_value=_raw_json_response({"market": {**_TS_MID_MARKET, "status": "closed"}}))
        client.get_event_without_preload_content = MagicMock(
            return_value=_raw_json_response({"event": {"event_ticker": "EVTC-TS-MID",
                                                       "title": "TS Event"}}))
        results = self._dry_run(client, monkeypatch, caplog)
        assert self._traded(results) == {("time_series", _TICKER_MAIN_EARLY)}
        client.get_market_without_preload_content.assert_called_once_with(ticker=_TICKER_TS_MID)
        client.get_event_without_preload_content.assert_called_once_with(
            event_ticker="EVTC-TS-MID")
        assert "(1 looked up because this run's market list did not have them)" in caplog.text
        assert ("ladder we already hold (counted before every other check): 1") in caplog.text

    def test_a_failed_lookup_stops_every_time_series_trade(self, monkeypatch, caplog):
        client = _live_shape_client(
            monkeypatch, balance_payload=_LIVE_BALANCE_PAYLOAD, include_time_series=True,
            extra_held=("TS-GONE",),
        )
        client.get_market_without_preload_content = MagicMock(
            return_value=_raw_json_response({"error": "not found"}, status=404,
                                            reason="Not Found"))
        # The run exits with its own code, so the scheduler's log says so too
        results = self._dry_run(client, monkeypatch, caplog,
                                expected_code=EXIT_TIME_SERIES_SKIPPED)
        # No time-series pair is even searched for, so neither pair trades
        assert self._traded(results) == set()
        errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
        assert any("Could not look up held market 'TS-GONE'" in e
                   and "no time-series trade will be made this run" in e for e in errors), errors
        assert "Time-series entry rule:" not in caplog.text
        assert "Open ladder exposure" not in caplog.text
        # So the run has no pair at all and ends on its "no pairs" line, which
        # does not describe a time-series rule the run never applied
        [line] = [r.getMessage() for r in caplog.records
                  if r.getMessage().startswith("No qualifying pairs found")]
        assert ("time-series: not searched this run, because the run could not tell which "
                "ladders the account holds") in line
        assert "worded as cumulative deadlines" not in line


# The account holds the flow-through time-series pair itself: YES on TS-EARLY
# and NO on TS-LATE, 30 contracts each, with their costs (DR-77)
_HELD_TS_PAIR = (
    {"ticker": _TICKER_TS_EARLY, "position_fp": "30.00",
     "market_exposure_dollars": "9.00", "fees_paid_dollars": "0.45"},
    {"ticker": _TICKER_TS_LATE, "position_fp": "-30.00",
     "market_exposure_dollars": "12.00", "fees_paid_dollars": "0.50"},
)

# Two more deadlines of the Held Event's question ("Will H happen by ...?"),
# on two more events, each of a series of its own (HELDEVTC and HELDEVTD, as
# HELD-B's is HELDEVTB, so that any two rungs can pair): HELD-C by December 6
# and HELD-D by December 16. They are rungs of the same ladder as HELD-A and
# HELD-B, and on
# their own they form a tradeable pair no one holds: YES on HELD-C at 0.55
# and NO on HELD-D at 0.15
_TICKER_HELD_C, _TICKER_HELD_D = "HELD-C", "HELD-D"
_HELD_RUNNER_UP_EVENTS = (
    _ev("Held Event", _mk_market(_TICKER_HELD_C, "HELDEVTC-MID",
                                 "Will H happen by December 6, 2026?", "Outcome", "0.55",
                                 "0.45", price_level_structure="linear_cent",
                                 close_time="2026-12-06T00:00:00Z")),
    _ev("Held Event", _mk_market(_TICKER_HELD_D, "HELDEVTD-LAST",
                                 "Will H happen by December 16, 2026?", "Outcome", "0.85",
                                 "0.15", price_level_structure="linear_cent",
                                 close_time="2026-12-16T00:00:00Z")),
)
# Books for the whole Held Event ladder, 100 contracts a level, each with no
# width: every market's NO bids give its YES ask above and its YES bids its NO
# ask. So HELD-A's YES ask is 0.50 and HELD-B's NO ask 0.15 (a mid spread of
# 0.35), and an ordinary pair on the ladder (HELD-C / HELD-D, say) would
# trade if the run let one through
_HELD_GROUP_BOOKS = {
    _TICKER_HELD_A: {"orderbook_fp": {"yes_dollars": [["0.50", "100"]],
                                      "no_dollars": [["0.50", "100"]]}},
    _TICKER_HELD_B: {"orderbook_fp": {"yes_dollars": [["0.85", "100"]],
                                      "no_dollars": [["0.15", "100"]]}},
    _TICKER_HELD_C: {"orderbook_fp": {"yes_dollars": [["0.55", "100"]],
                                      "no_dollars": [["0.45", "100"]]}},
    _TICKER_HELD_D: {"orderbook_fp": {"yes_dollars": [["0.85", "100"]],
                                      "no_dollars": [["0.15", "100"]]}},
}


@pytest.mark.usefixtures("pinned_config_toggles")
class TestRunProdAddsToHeldPairs:
    """A production run with rebalance on may add to an exact pair the
    account holds (the same two markets, the same side on each), sized on the
    whole position; off, a held market is refused exactly as before. Any
    listing or lookup it cannot trust means no add-on and one WARNING naming
    why; a held pair with no room even at the per-trade cap is left out, its
    markets blocked like any held market's. The whole position is the held
    pair's stake (its worth at today's prices plus the fees paid for it) plus
    the new stake, weighed against the portfolio value (the cash plus
    Kalshi's value of the open positions), so a run that could not count that
    value adds to nothing either."""

    @staticmethod
    def _dry_run(client, monkeypatch, caplog, *, add_on: bool,
                 expected_code=EXIT_OK, loaded=None, **changes) -> tuple[list, dict]:
        """
        Run a production dry run with adding to held pairs on or off.

        Args:
            client: The live-shape client.
            monkeypatch (pytest.MonkeyPatch): pytest's per-test patcher.
            caplog (pytest.LogCaptureFixture): Captures the run's log.
            add_on (bool): Keyword-only. The run's rebalance setting.
            expected_code (int): Keyword-only. The exit code the run must return.
            loaded (model_live.LoadedModel | None): Keyword-only. The loaded
                model handed to the run (model mode: changes must hold its pin).
            **changes: Other LiveSettings fields to replace for this run.

        Returns:
            tuple[list, dict]: The simulated results, and what the run handed
                on: "held_pairs" (each call's positions), "markets" (the
                tickers of each call's market map), "ts" (the add_on_pairs
                the time-series finder was handed, per call), "blocked"
                (each of its calls' blocked tickers and market tickers) and
                "searched" (each of its calls' market list).
        """
        seen: dict = {"held_pairs": [], "markets": [], "ts": [], "blocked": [],
                      "searched": []}
        real_held_pairs = main.held_pairs
        real_ts = main.find_time_series_pairs

        def held_pairs_spy(positions, labels, markets_by_ticker):
            seen["held_pairs"].append(dict(positions))
            seen["markets"].append(set(markets_by_ticker))
            return real_held_pairs(positions, labels, markets_by_ticker)

        def ts_spy(*args, add_on_pairs=None, **kwargs):
            seen["ts"].append(add_on_pairs)
            # (client, blocked tickers, markets)
            seen["blocked"].append((set(args[1]), {m.ticker for m in args[2]}))
            seen["searched"].append(list(args[2]))
            return real_ts(*args, add_on_pairs=add_on_pairs, **kwargs)

        captured: dict = {}

        def fake_append_to_prod_log(results, balance_before, balance_after, *, run_note="",
                                    sales=()):
            # A Kelly trim's sales are written on their own, before the trades
            if not sales:
                captured["results"] = results
            return pathlib.Path("/fake/trade_log.xlsx")

        monkeypatch.setattr(main, "held_pairs", held_pairs_spy)
        monkeypatch.setattr(main, "find_time_series_pairs", ts_spy)
        monkeypatch.setattr(main, "append_to_prod_log", fake_append_to_prod_log)
        reference = live_settings()
        settings = dataclasses.replace(reference, rebalance=add_on, **changes)
        with caplog.at_level(logging.INFO):
            code = main._run_prod(client, _args(dry_run=True), settings, reference, model=loaded)
        assert code == expected_code
        return captured.get("results", []), seen

    # The live-shape client's main pair, which every run here trades unless a
    # held market cannot be identified (then no time-series pair is searched for)
    _MAIN = ("time_series", _TICKER_MAIN_EARLY, _TICKER_MAIN_LATE)

    @staticmethod
    def _traded(results) -> set:
        """Each trade as (pair type, market A, market B): both legs, so a held
        market traded as either leg shows."""
        return {(r.spec.pair.pair_type, r.spec.pair.market_a.ticker,
                 r.spec.pair.market_b.ticker) for r in results}

    @staticmethod
    def _warned(caplog) -> list:
        return [r.getMessage() for r in caplog.records
                if r.levelno == logging.WARNING and "adding to held pairs" in r.getMessage()]

    def _client(self, monkeypatch, *, positions_value=2_250, **kwargs):
        """
        The live-shape client holding HELD-A and the TS pair (unless replaced).

        Kalshi's value of the open positions defaults to $22.50, what they are
        worth at the fixture's asks: 3 YES on HELD-A at 0.50, 30 YES on
        TS-EARLY at 0.30 and 30 NO on TS-LATE at 0.40. The 63 contracts held
        back it (a contract pays at most $1), so the run counts it and sizes
        on the cash plus it. By default every held market last traded ten
        days ago and the fills list reaches back thirty, so a held pair has
        waited out the wait before an add-on.

        Args:
            monkeypatch (pytest.MonkeyPatch): pytest's per-test patcher.
            positions_value (int | None): Keyword-only. The balance reply's
                portfolio_value, in cents; None leaves the field out.
            **kwargs: More _live_shape_client arguments.

        Returns:
            MagicMock: The client.
        """
        kwargs.setdefault("held_rows", _HELD_TS_PAIR)
        held = ([row["ticker"] for row in kwargs["held_rows"]]
                + list(kwargs.get("extra_held", ()))
                + ([_TICKER_HELD_A] if kwargs.get("include_held_position", True) else []))
        kwargs.setdefault("fill_rows", _trim_fills(*held))
        payload = {**_LIVE_BALANCE_PAYLOAD, "portfolio_value": positions_value}
        if positions_value is None:
            del payload["portfolio_value"]
        return _live_shape_client(monkeypatch, balance_payload=payload,
                                  include_time_series=True, **kwargs)

    def test_with_it_on_the_held_pair_is_added_to_on_its_whole_position(
            self, monkeypatch, caplog):
        results, seen = self._dry_run(self._client(monkeypatch), monkeypatch, caplog,
                                      add_on=True)
        assert self._traded(results) == {
            ("time_series", _TICKER_TS_EARLY, _TICKER_TS_LATE), self._MAIN}
        [add_on] = [r for r in results if r.spec.pair.market_a.ticker == _TICKER_TS_EARLY]
        held = scanner_mod.pair_held(add_on.spec.pair)
        assert held.sides == ((_TICKER_TS_EARLY, "yes"), (_TICKER_TS_LATE, "no"))
        assert held.count == 30.0
        assert held.cost_dollars == pytest.approx(21.95)
        # Worth at today's prices: 30 YES at TS-EARLY's 0.30 ask, 30 NO at TS-LATE's 0.40
        assert held.value_dollars == 30 * 0.30 + 30 * 0.40
        # The stake counts the fees paid for the pair too ($0.45 + $0.50)
        assert held.fees_dollars == pytest.approx(0.95)
        assert held.stake_dollars == pytest.approx(21.95)
        assert add_on.spec.pair.market_b.ticker == _TICKER_TS_LATE
        # The portfolio value: the cash plus Kalshi's value of the open positions
        value, cash = 10_271.50, 10_249.0
        assert ("Sizing on portfolio value $10271.50 = cash $10249.00 + open positions "
                "$22.50") in caplog.text
        # Sized on the whole position. The pair's own Kelly fraction at its
        # prices (pA 0.30, pB 0.60, NO ask 0.40, k 0.75): p = 1 - 0.75 x 0.30 =
        # 0.775 and b = 0.2685 / 0.7315 after the $0.0315 fee, so f* = 0.775 -
        # 0.225 / b = 0.16201, under the 20% cap. The add-on takes f* less the
        # stake's share of the portfolio value ($21.95 of $10,271.50), and its
        # cost stays within that share (and the cash); the stake and the new
        # cost together stay within 20% of the portfolio value
        f_star = 0.775 - 0.225 * 0.7315 / 0.2685
        assert add_on.spec.kelly_fraction == pytest.approx(f_star - 21.95 / value)
        assert add_on.spec.kelly_fraction <= 0.20
        assert add_on.spec.total_cost_with_fees <= config.kelly_budget(
            value, add_on.spec.kelly_fraction, cash)
        assert held.stake_dollars + add_on.spec.total_cost_with_fees <= 0.20 * value + 1e-9
        # The book's 100 contracts a level bind, not the $1,642.15 budget: 100
        # pairs at 0.30 + 0.40 plus $1.47 + $1.68 of fees
        assert (add_on.spec.x, add_on.spec.y) == (100, 100)
        assert add_on.spec.total_cost_with_fees == pytest.approx(73.15)
        # One held_pairs call over every held market, and the time-series
        # finder handed its pair
        assert [sorted(positions) for positions in seen["held_pairs"]] == [
            [_TICKER_HELD_A, _TICKER_TS_EARLY, _TICKER_TS_LATE]]
        # ... valued from the whole market list, read before held markets are dropped
        [markets] = seen["markets"]
        assert {_TICKER_HELD_A, _TICKER_TS_EARLY, _TICKER_TS_LATE} <= markets
        key = frozenset((_TICKER_TS_EARLY, _TICKER_TS_LATE))
        assert [set(pairs) for pairs in seen["ts"]] == [{key}]
        # The log names the held pair, its cost and fees, its worth at today's
        # prices and the add-on
        assert ("Held pair to add to: YES TS-EARLY / NO TS-LATE, 30 contracts each, "
                "cost $21.95 (fees $0.95), worth $21.00 at today's prices") in caplog.text
        assert "Held pairs to add to: 1 (other held markets, never added to: 1)" in caplog.text
        assert "Time-series pairs that add to a held pair: 1" in caplog.text
        assert "adds to 30 held" in caplog.text
        assert self._warned(caplog) == []

    def test_a_pair_that_traded_three_days_ago_waits_and_stays_blocked(self, monkeypatch,
                                                                       caplog):
        """
        Pins that a held pair whose markets last traded three days ago is not
        added to: an add-on waits, as a trim does, until 7 calendar days have
        passed since the last fill on its markets. The time-series finder is
        not handed it, its two markets stay blocked from the finder, and the
        main pair still trades. Rested ten days, the same pair is added to.
        """
        held = (_TICKER_HELD_A, _TICKER_TS_EARLY, _TICKER_TS_LATE)
        client = self._client(monkeypatch, fill_rows=_trim_fills(*held, days_ago=3))
        results, seen = self._dry_run(client, monkeypatch, caplog, add_on=True)
        assert self._traded(results) == {self._MAIN}
        assert seen["ts"] == [{}]
        ts = {_TICKER_TS_EARLY, _TICKER_TS_LATE}
        assert len(seen["blocked"]) == 1
        for blocked, markets in seen["blocked"]:
            assert ts <= blocked and not markets & ts
        [line] = [r.getMessage() for r in caplog.records
                  if r.getMessage().startswith("Not adding to YES TS-EARLY / NO TS-LATE: ")]
        assert line.endswith("day(s) ago, and an add-on waits until 7 day(s) have passed "
                             "since a pair's last trade")
        assert "Held pairs that may be added to this run: 0 of 1" in caplog.text
        assert "adds to" not in caplog.text
        assert self._warned(caplog) == []
        # Control: rested ten days, the pair is handed to the finder and added to
        caplog.clear()
        results, seen = self._dry_run(self._client(monkeypatch), monkeypatch, caplog,
                                      add_on=True)
        key = frozenset(ts)
        assert [set(pairs) for pairs in seen["ts"]] == [{key}]
        assert ("time_series", _TICKER_TS_EARLY, _TICKER_TS_LATE) in self._traded(results)
        assert ("Add-on check: YES TS-EARLY / NO TS-LATE, 30 contracts each, last traded "
                in caplog.text)

    def test_a_pair_near_maturity_is_not_added_to_under_rebalance_until(self, monkeypatch,
                                                                        caplog):
        """
        Pins that the held pair TS-EARLY / TS-LATE (its later market closes
        2026-12-11) is not added to 5 days before, under a 7-day minimum:
        the time-series finder is not handed it, its markets stay blocked
        from the finder, and the main pair still trades. Under a 1-day
        minimum, the same pair is added to.
        """
        # Noon, 5 days before TS-LATE closes (_CLOSE_LATE)
        moment = datetime.fromisoformat(_CLOSE_LATE) - timedelta(days=5) + timedelta(hours=12)
        monkeypatch.setattr(main, "datetime", _Clock(moment))
        held = (_TICKER_HELD_A, _TICKER_TS_EARLY, _TICKER_TS_LATE)
        fills = (_fill_row("OLD-MKT", moment - timedelta(days=30)),) + tuple(
            _fill_row(ticker, moment - timedelta(days=10)) for ticker in held)
        client = self._client(monkeypatch, fill_rows=fills)
        results, seen = self._dry_run(client, monkeypatch, caplog, add_on=True,
                                      rebalance_min_days_to_maturity=7)
        assert self._traded(results) == {self._MAIN}
        assert seen["ts"] == [{}]
        ts = {_TICKER_TS_EARLY, _TICKER_TS_LATE}
        for blocked, markets in seen["blocked"]:
            assert ts <= blocked and not markets & ts
        assert ("Not adding to YES TS-EARLY / NO TS-LATE: its later market closes in 5 "
                "day(s), and rebalancing stops 7 day(s) before maturity") in _messages(caplog)
        assert "Held pairs that may be added to this run: 0 of 1" in caplog.text
        assert "adds to" not in caplog.text
        # Control: a 1-day minimum clears 5 days left, and the pair is added to
        caplog.clear()
        client = self._client(monkeypatch, fill_rows=fills)
        results, seen = self._dry_run(client, monkeypatch, caplog, add_on=True,
                                      rebalance_min_days_to_maturity=1)
        assert ("time_series", _TICKER_TS_EARLY, _TICKER_TS_LATE) in self._traded(results)
        assert "rebalancing stops" not in caplog.text

    @staticmethod
    def _candles(quotes: dict):
        """
        A stand-in for client.rest_client.request that serves hourly candles.

        Args:
            quotes (dict): Ticker -> (YES ask, YES bid) closing every hour of
                the window asked for; a ticker not named has none.

        Returns:
            Callable: The request function (a dry run sends no order, so every
                request is a GET for candles).
        """
        def request(verb, url, headers=None, body=None):
            assert verb == "GET", "a dry run sends no order"
            ticker = re.search(r"/markets/([^/?]+)/candlesticks", url).group(1)
            query = parse_qs(urlparse(url).query)
            start, end = int(query["start_ts"][0]), int(query["end_ts"][0])
            closes = quotes.get(ticker)
            candles = [] if closes is None else [
                {"end_period_ts": ts, "yes_ask": {"close_dollars": closes[0]},
                 "yes_bid": {"close_dollars": closes[1]}, "volume": 1}
                for ts in range(start - start % 3600 + 3600, end + 1, 3600)]
            return _raw_json_response({"candlesticks": candles})

        return request

    @pytest.mark.parametrize("minimum, adds", [(0.10, True), (0.15, False)])
    def test_with_a_minimum_the_pair_is_added_to_only_once_its_price_has_moved(
            self, monkeypatch, caplog, minimum, adds):
        """
        Pins that with a minimum price movement a rested held pair is added to
        only once its total price has moved that far, up or down, since its
        last fill. When it last traded the pair stood at $0.60 (YES ask 0.20 on
        TS-EARLY, NO ask 0.40 on TS-LATE, from hourly candles) and it is at
        $0.70 now (the market list's 0.30 and 0.40): the 10c move lets the
        add-on through at a 10c minimum and holds it back at 15c, its markets
        then blocked from the time-series finder.
        """
        client = self._client(monkeypatch)
        client.rest_client.request = MagicMock(side_effect=self._candles({
            _TICKER_TS_EARLY: ("0.20", "0.18"), _TICKER_TS_LATE: ("0.62", "0.60")}))
        results, seen = self._dry_run(client, monkeypatch, caplog, add_on=True,
                                      min_price_move=minimum)
        ts = {_TICKER_TS_EARLY, _TICKER_TS_LATE}
        prices = f"price $0.60 then, $0.70 now (+10c, minimum {minimum * 100:.0f}c)"
        if adds:
            assert [set(pairs) for pairs in seen["ts"]] == [{frozenset(ts)}]
            assert ("time_series", _TICKER_TS_EARLY, _TICKER_TS_LATE) in self._traded(results)
            [line] = [r.getMessage() for r in caplog.records
                      if r.getMessage().startswith("Add-on check: ")]
            assert line.endswith(f"{prices} -> may add")
        else:
            assert seen["ts"] == [{}]
            for blocked, markets in seen["blocked"]:
                assert ts <= blocked and not markets & ts
            assert self._traded(results) == {self._MAIN}
            assert ("Not adding to YES TS-EARLY / NO TS-LATE: its total price has not moved "
                    f"by the minimum since it last traded: {prices}") in caplog.text
        assert f"Held pairs that may be added to this run: {int(adds)} of 1" in caplog.text
        assert self._warned(caplog) == []

    def test_with_a_minimum_unreadable_candles_mean_no_add_on(self, monkeypatch, caplog):
        """
        Pins that a minimum price movement whose price then cannot be read
        (no hourly candles before the pair's last fill) means no add-on, never
        "no minimum": the pair's markets stay blocked.
        """
        client = self._client(monkeypatch)
        client.rest_client.request = MagicMock(side_effect=self._candles({}))
        results, seen = self._dry_run(client, monkeypatch, caplog, add_on=True,
                                      min_price_move=0.10)
        assert seen["ts"] == [{}]
        assert self._traded(results) == {self._MAIN}
        assert ("Not adding to YES TS-EARLY / NO TS-LATE: the YES ask on TS-EARLY when it "
                "last traded (") in caplog.text
        assert "Held pairs that may be added to this run: 0 of 1" in caplog.text

    def test_fills_that_cannot_be_read_mean_no_add_on(self, monkeypatch, caplog):
        """
        Pins that a run whose fills list cannot be read adds to no held pair,
        with one WARNING: when the pair last traded is not known.
        """
        client = self._client(monkeypatch, fill_rows=None)
        del client.get_fills_without_preload_content
        results, seen = self._dry_run(client, monkeypatch, caplog, add_on=True)
        assert seen["ts"] == [{}]
        assert self._traded(results) == {self._MAIN}
        assert self._warned(caplog) == [
            "Not adding to held pairs this run: the account's fills could not be read, so "
            "when each pair last traded is not known"]

    def test_with_it_off_a_held_pair_is_refused_as_before(self, monkeypatch, caplog):
        results, seen = self._dry_run(self._client(monkeypatch), monkeypatch, caplog,
                                      add_on=False)
        assert self._traded(results) == {self._MAIN}
        # No held_pairs call, nothing handed on, no line of the add-on's own
        assert seen["held_pairs"] == []
        assert seen["ts"] == [{}]
        for text in ("Account value for sizing held pairs", "Held pair",
                     "Time-series pairs that add to a held pair", "adds to",
                     "Not adding to held pairs", "at today's prices"):
            assert text not in caplog.text, text
        # Both held markets were dropped before the finder saw them, as before
        assert "Open ladder exposure: 3 held market(s)" in caplog.text

    def test_the_no_flag_turns_saved_defaults_off_for_one_run(self, monkeypatch, caplog):
        # Saved on, --no-rebalance on the command line: no add-on
        _save_live_defaults(rebalance=True)
        client = self._client(monkeypatch)
        captured: dict = {}

        def fake_append_to_prod_log(results, balance_before, balance_after, *, run_note=""):
            captured["results"], captured["run_note"] = results, run_note
            return pathlib.Path("/fake/trade_log.xlsx")

        held_pairs_calls = []
        monkeypatch.setattr(main, "held_pairs", lambda *a: held_pairs_calls.append(a) or {})
        with caplog.at_level(logging.INFO):
            seen = _main_with(monkeypatch, ["--mode", "prod", "--dry-run",
                                            "--no-rebalance"],
                              _run_prod=main._run_prod, build_client=lambda mode: client,
                              append_to_prod_log=fake_append_to_prod_log)
        assert seen["code"] == EXIT_OK
        assert held_pairs_calls == []
        assert self._traded(captured["results"]) == {self._MAIN}
        assert "rebalance no (default: yes)" in captured["run_note"]

    @pytest.mark.parametrize("held_rows, others", [
        # Unequal counts, as a partial unwind would leave them
        ((_HELD_TS_PAIR[0], {**_HELD_TS_PAIR[1], "position_fp": "-29.00"}), 3),
        # One side held twice
        ((_HELD_TS_PAIR[0], {**_HELD_TS_PAIR[1], "position_fp": "30.00"}), 3),
        # A cost the listing does not report
        ((_HELD_TS_PAIR[0], {k: v for k, v in _HELD_TS_PAIR[1].items()
                             if k != "market_exposure_dollars"}), 3),
    ], ids=["unequal counts", "one side twice", "no cost"])
    def test_a_pair_that_is_not_exact_is_never_added_to(self, monkeypatch, caplog,
                                                          held_rows, others):
        results, seen = self._dry_run(self._client(monkeypatch, held_rows=held_rows),
                                      monkeypatch, caplog, add_on=True)
        assert self._traded(results) == {self._MAIN}
        assert seen["ts"] == [{}]
        assert f"Held pairs to add to: 0 (other held markets, never added to: {others})" in (
            caplog.text)
        assert self._warned(caplog) == []

    def test_a_third_held_market_on_the_ladder_means_no_add_on(self, monkeypatch, caplog):
        # A third held market on the pair's ladder: the pair is no longer alone
        # there, so the held position is not one exact pair and is not added to
        client = self._client(
            monkeypatch, extra_events=(_ev("TS Event", _TS_MID_MARKET),),
            held_rows=(*_HELD_TS_PAIR, {"ticker": _TICKER_TS_MID, "position_fp": "2.00",
                                        "market_exposure_dollars": "0.90",
                                        "fees_paid_dollars": "0.05"}))
        results, seen = self._dry_run(client, monkeypatch, caplog, add_on=True)
        assert self._traded(results) == {self._MAIN}
        assert seen["ts"] == [{}]
        assert "Held pairs to add to: 0 (other held markets, never added to: 4)" in caplog.text

    # One question listed on two series, closing at one moment: a same-title
    # pair, bought NO on the pricier ST-A and YES on ST-B
    _SAME_TITLE_EVENTS = tuple(
        _ev("Bitcoin", _mk_market(ticker, event, "Bitcoin high?", "$80,000 by Dec 10, 2026",
                                  yes_ask, no_ask, price_level_structure="linear_cent"))
        for ticker, event, yes_ask, no_ask in (("ST-A", "KXSTA-26DEC10", "0.60", "0.42"),
                                               ("ST-B", "KXSTB-26DEC10", "0.20", "0.82")))

    def test_an_identically_worded_held_same_title_pair_is_never_added_to(
            self, monkeypatch, caplog):
        # That pair held, 30 each, last traded ten days ago: an exact held
        # pair the run may add to. The time-series finder, the one finder a
        # run asks, never pairs two identically worded markets, so nothing is
        # bought on either market
        held_rows = (
            {"ticker": "ST-A", "position_fp": "-30.00", "market_exposure_dollars": "12.60",
             "fees_paid_dollars": "0.30"},
            {"ticker": "ST-B", "position_fp": "30.00", "market_exposure_dollars": "6.00",
             "fees_paid_dollars": "0.30"},
        )
        # Kalshi's value: 30 NO on ST-A at its 0.42 ask and 30 YES on ST-B at 0.20
        client = self._client(monkeypatch, positions_value=1_860, held_rows=held_rows,
                              extra_events=self._SAME_TITLE_EVENTS,
                              include_held_position=False)
        results, seen = self._dry_run(client, monkeypatch, caplog, add_on=True)
        key = frozenset({"ST-A", "ST-B"})
        # It passed every add-on check and was handed to the finder to add to
        [check] = [m for m in caplog.messages if m.startswith("Add-on check: ")]
        assert "ST-A" in check and "ST-B" in check and check.endswith("-> may add")
        [add_on_pairs] = seen["ts"]
        assert set(add_on_pairs) == {key}
        # ... which formed no pair adding to it, and bought nothing on either market
        assert "Time-series pairs that add to a held pair: 0" in caplog.messages
        traded = self._traded(results)
        assert self._MAIN in traded
        assert not {ticker for _, a, b in traded for ticker in (a, b)} & key
        # Control: the very list the finder searched holds both markets,
        # neither blocked: the pair a same-title search would add to, held on
        # the sides such a pair buys (NO on the pricier ST-A, YES on ST-B)
        [searched] = seen["searched"]
        by_ticker = {m.ticker: m for m in searched}
        assert key <= set(by_ticker) and not key & seen["blocked"][0][0]
        _assert_same_title_pair(by_ticker["ST-A"], by_ticker["ST-B"])
        assert add_on_pairs[key].sides == (("ST-A", "no"), ("ST-B", "yes"))

    def test_a_failed_held_market_lookup_means_no_add_on(self, monkeypatch, caplog):
        # A held market that cannot be looked up could share the pair's
        # ladder, so the run adds to nothing and makes no time-series pair:
        # every pair it could trade is one, so nothing trades
        client = self._client(monkeypatch, extra_held=("TS-GONE",))
        client.get_market_without_preload_content = MagicMock(
            return_value=_raw_json_response({"error": "not found"}, status=404,
                                            reason="Not Found"))
        results, seen = self._dry_run(client, monkeypatch, caplog, add_on=True,
                                      expected_code=EXIT_TIME_SERIES_SKIPPED)
        assert self._traded(results) == set()
        assert seen["held_pairs"] == [] and seen["ts"] == []
        assert self._warned(caplog) == [
            "Not adding to held pairs this run: a market the account holds could not "
            "be looked up"]

    def test_a_listing_that_stopped_early_means_no_add_on(self, monkeypatch, caplog):
        real = main.get_held_positions

        def cut_short(client, *, complete_out=None):
            # The whole listing, but reported as a walk a cursor guard stopped
            held = real(client, complete_out=complete_out)
            complete_out["complete"] = False
            return held

        monkeypatch.setattr(main, "get_held_positions", cut_short)
        # A held market missing from the list would have an unknown ladder, so
        # the run buys no time-series pair at all (SW-08) and exits 40
        results, seen = self._dry_run(self._client(monkeypatch), monkeypatch, caplog,
                                      add_on=True, expected_code=EXIT_TIME_SERIES_SKIPPED)
        assert self._traded(results) == set()
        assert seen["held_pairs"] == [] and seen["ts"] == []
        assert self._warned(caplog) == [
            "Not adding to held pairs this run: the list of the account's positions was "
            "cut short, so a held market may be missing from it"]

    def test_a_pair_at_its_cap_is_left_out_and_its_ladder_stays_blocked(self, monkeypatch,
                                                                         caplog):
        # A held time-series pair (YES on HELD-A, the earlier deadline; NO on
        # HELD-B, the later) whose stake is already over 5% of the portfolio
        # value, at a 5% cap: it is left out, so its markets stay blocked, and
        # every other pair on its ladder is refused too (one open time-series
        # trade per ladder). It is worth $1,950.00 at today's asks (3000 YES at
        # 0.50, 3000 NO at 0.15), Kalshi's value of the positions too, so the
        # portfolio value is $12,199.00; with the $30.00 of fees paid for it,
        # its stake is $1,980.00, over the $609.95 that 5% allows and under the
        # $2,439.80 of 20%. Every market of the ladder has a book, and its two
        # other rungs (HELD-C, HELD-D) form a tradeable pair on their own, so a
        # pair on the held ladder would trade if the run let one through
        held_rows = (
            {"ticker": _TICKER_HELD_A, "position_fp": "3000.00",
             "market_exposure_dollars": "1500.00", "fees_paid_dollars": "15.00"},
            {"ticker": _TICKER_HELD_B, "position_fp": "-3000.00",
             "market_exposure_dollars": "450.00", "fees_paid_dollars": "15.00"},
        )
        client = self._client(monkeypatch, include_held_position=False, held_rows=held_rows,
                              extra_events=_HELD_RUNNER_UP_EVENTS, positions_value=195_000)
        books = {**_ORDERBOOK_PAYLOADS, **_HELD_GROUP_BOOKS}
        client.get_market_orderbook_without_preload_content = MagicMock(
            side_effect=lambda ticker: _raw_json_response(books.get(
                ticker, {"orderbook_fp": {"yes_dollars": [], "no_dollars": []}})))
        # An order resting on the account holds the Kelly trim back but not an
        # add-on. Rebalancing is on and both books carry bids on both sides, so
        # without it the trim would pick this pair too, and a pair picked for a
        # trim is also kept out of the add-ons: the at-cap check would then not
        # be the only thing keeping it out
        client.get_orders_without_preload_content = MagicMock(return_value=_raw_json_response(
            {"orders": [_resting_order("OTHER-MKT")], "cursor": None}))
        results, seen = self._dry_run(client, monkeypatch, caplog, add_on=True,
                                      size_cap=0.05)
        assert ("Sizing on portfolio value $12199.00 = cash $10249.00 + open positions "
                "$1950.00") in caplog.text
        assert "Not trimming this run: 1 order(s) rest on the account" in caplog.text
        # held_pairs found it (its stake's two parts: $1,950.00 of worth and
        # $30.00 of fees), then the run left it out as full
        assert ("Held pair to add to: YES HELD-A / NO HELD-B, 3000 contracts each, "
                "cost $1980.00 (fees $30.00), worth $1950.00 at today's prices") in caplog.text
        assert "Held pairs to add to: 1 (other held markets, never added to: 0)" in caplog.text
        assert "Held pairs already at their size cap, not added to this run: 1" in caplog.text
        assert seen["ts"] == [{}]
        # The one pair the ladder's other rungs form (HELD-C / HELD-D) is
        # refused on the held ladder
        assert ("Time-series candidates refused because one of their markets is on a "
                "ladder we already hold (counted before every other check): 1") in caplog.text
        # Exactly the two pairs off the held ladder trade, so no market of the
        # held ladder is traded as either leg of any pair
        traded = self._traded(results)
        assert traded == {self._MAIN, ("time_series", _TICKER_TS_EARLY, _TICKER_TS_LATE)}
        assert "adds to" not in caplog.text
        # Control: at the run's own 20% cap the stake leaves $459.80 of room,
        # so the same pair is handed on
        results, seen = self._dry_run(client, monkeypatch, caplog, add_on=True)
        assert [set(pairs) for pairs in seen["ts"]][-1] == {
            frozenset((_TICKER_HELD_A, _TICKER_HELD_B))}

    def test_the_cap_check_counts_the_fees_paid_for_the_pair(self, monkeypatch, caplog):
        """
        Pins that the at-cap check reads the held pair's stake, its worth at
        today's prices plus the fees paid for it, and not its worth alone.

        The pair (YES on HELD-A, NO on HELD-B, 3900 contracts each) is worth
        $2,535.00 at today's asks (0.50 and 0.15), which is Kalshi's value of
        the positions too, so the portfolio value is $12,784.00 and the run's
        20% cap allows $2,556.80. Its worth alone would leave $21.80 of room,
        but with the $30.00 of fees paid for it the stake is $2,565.00, over
        the cap, so the pair is left out as full and its ladder stays blocked
        (the pair its two other rungs form is refused on it). A check that
        left the fees out would hand the pair on.
        """
        held_rows = (
            {"ticker": _TICKER_HELD_A, "position_fp": "3900.00",
             "market_exposure_dollars": "1950.00", "fees_paid_dollars": "15.00"},
            {"ticker": _TICKER_HELD_B, "position_fp": "-3900.00",
             "market_exposure_dollars": "585.00", "fees_paid_dollars": "15.00"},
        )
        client = self._client(monkeypatch, include_held_position=False, held_rows=held_rows,
                              extra_events=_HELD_RUNNER_UP_EVENTS, positions_value=253_500)
        books = {**_ORDERBOOK_PAYLOADS, **_HELD_GROUP_BOOKS}
        client.get_market_orderbook_without_preload_content = MagicMock(
            side_effect=lambda ticker: _raw_json_response(books.get(
                ticker, {"orderbook_fp": {"yes_dollars": [], "no_dollars": []}})))
        results, seen = self._dry_run(client, monkeypatch, caplog, add_on=True)
        value = 12_784.0
        assert ("Sizing on portfolio value $12784.00 = cash $10249.00 + open positions "
                "$2535.00") in caplog.text
        assert ("Held pair to add to: YES HELD-A / NO HELD-B, 3900 contracts each, "
                "cost $2565.00 (fees $30.00), worth $2535.00 at today's prices") in caplog.text
        # Its worth alone leaves room at the 20% cap; its worth plus its fees does not
        assert config.held_pair_fraction(0.20, 2_535.0, value) > 0
        assert config.held_pair_fraction(0.20, 2_535.0 + 30.0, value) <= 0
        # So the run leaves it out as full: nothing handed on, the pair the
        # ladder's other rungs form is refused on the held ladder, and exactly
        # the two pairs off the ladder trade, so no market of the ladder is
        # traded as either leg
        assert "Held pairs already at their size cap, not added to this run: 1" in caplog.text
        assert seen["ts"] == [{}]
        assert ("Time-series candidates refused because one of their markets is on a "
                "ladder we already hold (counted before every other check): 1") in caplog.text
        traded = self._traded(results)
        assert traded == {self._MAIN, ("time_series", _TICKER_TS_EARLY, _TICKER_TS_LATE)}
        assert "adds to" not in caplog.text

    def test_the_cap_check_reads_the_portfolio_value_and_the_worth_at_todays_prices(
            self, monkeypatch, caplog):
        """
        Pins that the at-cap check weighs the held pair's stake (its worth at
        today's prices plus the fees paid for it) against the portfolio value
        (cash plus Kalshi's value of the open positions), not its cost and not
        the cash alone.

        The pair (YES on HELD-A, NO on HELD-B, 1700 contracts each, the only
        two markets of their ladder) cost $1,200.00, $20.00 of it fees, but is
        worth $1,105.00 at today's asks (0.50 and 0.15), which is Kalshi's
        value of the positions too, so the portfolio value is $11,354.00 and
        the pair's stake $1,125.00. At a 10% cap it has $10.40 of room
        ($1,135.40 less its stake), so it is handed on and added to within
        that room. Weighed at its cost ($1,200.00) against the same value, or
        at its stake against the cash alone ($1,024.90), it would have been
        left out as full.
        """
        held_rows = (
            {"ticker": _TICKER_HELD_A, "position_fp": "1700.00",
             "market_exposure_dollars": "880.00", "fees_paid_dollars": "10.00"},
            {"ticker": _TICKER_HELD_B, "position_fp": "-1700.00",
             "market_exposure_dollars": "300.00", "fees_paid_dollars": "10.00"},
        )
        client = self._client(monkeypatch, include_held_position=False, held_rows=held_rows,
                              positions_value=110_500)
        books = {**_ORDERBOOK_PAYLOADS, **_HELD_GROUP_BOOKS}
        client.get_market_orderbook_without_preload_content = MagicMock(
            side_effect=lambda ticker: _raw_json_response(books.get(
                ticker, {"orderbook_fp": {"yes_dollars": [], "no_dollars": []}})))
        results, seen = self._dry_run(client, monkeypatch, caplog, add_on=True,
                                      size_cap=0.10)
        value = 11_354.0
        assert ("Sizing on portfolio value $11354.00 = cash $10249.00 + open positions "
                "$1105.00") in caplog.text
        assert ("Held pair to add to: YES HELD-A / NO HELD-B, 1700 contracts each, "
                "cost $1200.00 (fees $20.00), worth $1105.00 at today's prices") in caplog.text
        assert "Held pairs already at their size cap" not in caplog.text
        key = frozenset((_TICKER_HELD_A, _TICKER_HELD_B))
        assert [set(pairs) for pairs in seen["ts"]] == [{key}]
        # By cost, or its stake on the cash alone, the same pair has no room at 10%
        assert config.held_pair_fraction(0.10, 1_200.0, value) <= 0
        assert config.held_pair_fraction(0.10, 1_125.0, 10_249.0) <= 0
        # The add-on takes at most the room left: the stake and the new cost
        # within 10% of the portfolio value
        [add_on] = [r for r in results
                    if {r.spec.pair.market_a.ticker, r.spec.pair.market_b.ticker}
                    == {_TICKER_HELD_A, _TICKER_HELD_B}]
        held = scanner_mod.pair_held(add_on.spec.pair)
        assert held.value_dollars == 1700 * 0.50 + 1700 * 0.15
        assert held.fees_dollars == pytest.approx(20.0)
        assert held.stake_dollars == pytest.approx(1_125.0)
        assert add_on.spec.kelly_fraction == config.held_pair_fraction(
            0.10, held.stake_dollars, value)
        # That leaves $10.40 to spend, where the worth alone, without the
        # fees, would have left $30.40
        budget = config.kelly_budget(value, add_on.spec.kelly_fraction, 10_249.0)
        assert budget == pytest.approx(10.40)
        assert config.kelly_budget(value, config.held_pair_fraction(
            0.10, held.value_dollars, value), 10_249.0) == pytest.approx(30.40)
        assert add_on.spec.total_cost_with_fees <= budget
        assert held.stake_dollars + add_on.spec.total_cost_with_fees <= 0.10 * value + 1e-9
        # The $10.40 of room buys 15 pairs at 0.50 + 0.15 with $0.27 + $0.14
        # of fees ($10.16 in all); 16 would cost $10.83
        assert (add_on.spec.x, add_on.spec.y) == (15, 15)
        assert add_on.spec.total_cost_with_fees == pytest.approx(10.16)

    @pytest.mark.parametrize("positions_value, why, cause", [
        (None, "Kalshi's balance reply carried no readable portfolio_value — sizing on "
               "cash alone ($10249.00) this run, as if no position were held",
         "Kalshi's value of the open positions could not be read, so the portfolio "
         "value counts only the cash"),
    ], ids=["not read"])
    def test_an_unread_or_refused_positions_value_means_no_add_on(
            self, monkeypatch, caplog, positions_value, why, cause):
        """
        Pins that a run which holds positions but could not read Kalshi's
        value of them adds to no held pair: an add-on is sized on the
        portfolio value, which then leaves out what the account holds. One
        WARNING names the cause, held_pairs is never called, the time-series
        finder is handed no pair, and the main pair still trades on the cash.
        A value refused as more than the contracts held can be worth stops
        every time-series pair as well (the next test).
        """
        results, seen = self._dry_run(
            self._client(monkeypatch, positions_value=positions_value), monkeypatch, caplog,
            add_on=True)
        assert self._traded(results) == {self._MAIN}
        assert seen["held_pairs"] == [] and seen["ts"] == [{}]
        assert self._warned(caplog) == [f"Not adding to held pairs this run: {cause}"]
        # The one WARNING that says why the run sizes on the cash alone
        assert why in [r.getMessage() for r in caplog.records
                       if r.levelno == logging.WARNING]
        assert ("Kalshi Pair Scan — Portfolio value: $10249.00 (cash $10249.00) | Mode: PROD"
                in caplog.text)
        assert "adds to" not in caplog.text

    @pytest.mark.parametrize("include_held_position, held_rows",
                             [(True, _HELD_TS_PAIR), (False, ())],
                             ids=["holding 63 contracts", "holding nothing"])
    def test_a_value_the_contracts_cannot_back_means_no_add_on_and_no_pair(
            self, monkeypatch, caplog, include_held_position, held_rows):
        """
        Pins that a value refused as more than the contracts held can be
        worth ($10,000.00 against 63 contracts, or against none) adds to no
        held pair and buys no time-series pair at all (SW-08): the list of
        the account's positions may leave out a market the account holds,
        whose ladder the run would not know. The run exits 40, and the
        add-on step's one WARNING names that refusal.
        """
        client = self._client(monkeypatch, positions_value=1_000_000,
                              include_held_position=include_held_position,
                              held_rows=held_rows)
        results, seen = self._dry_run(client, monkeypatch, caplog, add_on=True,
                                      expected_code=EXIT_TIME_SERIES_SKIPPED)
        assert self._traded(results) == set()
        assert seen["held_pairs"] == [] and seen["ts"] == []
        assert self._warned(caplog) == [
            "Not adding to held pairs this run: Kalshi's value of the open positions was "
            "more than the contracts listed could be worth, so a held market may be "
            "missing from the list"]
        assert ("No time-series pair this run: Kalshi's value of the open positions was more "
                "than the contracts in the list of the account's positions could be worth"
                in caplog.text)

    @pytest.mark.parametrize("positions_value", [None], ids=["not read"])
    def test_holding_nothing_the_add_on_check_says_nothing(self, monkeypatch, caplog,
                                                           positions_value):
        """
        Pins that a run holding nothing logs no "Not adding to held pairs"
        WARNING when Kalshi's value of the positions was not read: there is
        no held pair to leave out, so held_pairs runs over nothing. (Holding
        nothing, any value above 0 is refused as more than the contracts held
        can be worth, which stops every time-series pair: the test above.)
        """
        client = self._client(monkeypatch, positions_value=positions_value,
                              include_held_position=False, held_rows=())
        results, seen = self._dry_run(client, monkeypatch, caplog, add_on=True)
        assert self._warned(caplog) == []
        assert seen["held_pairs"] == [{}]
        assert "Held pairs to add to: 0 (other held markets, never added to: 0)" in caplog.text
        assert self._MAIN in self._traded(results)

    def test_a_dev_run_reads_no_positions_even_with_it_on(self, monkeypatch, caplog):
        # A dev run trades the sandbox account, which holds nothing of
        # production's: with the setting on it still reads no positions, looks
        # up no held market and hands the time-series finder no held pair
        calls: list = []
        for name in ("get_held_positions", "resolve_held_ladders", "held_pairs"):
            monkeypatch.setattr(main, name,
                                lambda *a, _name=name, **k: calls.append(_name))
        seen: dict = {"ts": []}
        real_ts = main.find_time_series_pairs

        def ts_spy(*args, add_on_pairs=None, **kwargs):
            seen["ts"].append(add_on_pairs)
            return real_ts(*args, add_on_pairs=add_on_pairs, **kwargs)

        monkeypatch.setattr(main, "find_time_series_pairs", ts_spy)
        captured = _capture_dev_simulation(monkeypatch)
        reference = live_settings()
        settings = dataclasses.replace(reference, rebalance=True)
        with caplog.at_level(logging.INFO):
            code = main._run_dev(self._client(monkeypatch),
                                 SimpleNamespace(sandbox_balance=1000.0, max_horizon_days=None),
                                 settings, reference)
        assert code == EXIT_OK
        assert calls == []
        assert len(seen["ts"]) == 1
        assert not seen["ts"][0]
        # The run still trades as a dev run does, and says nothing of held pairs
        assert captured["results"]
        for text in ("Not adding to held pairs", "Held pair", "adds to"):
            assert text not in caplog.text, text


# One question at three deadlines, as three rungs of one event (a same-event
# ladder): will L happen by Dec 13, by Dec 20, by Dec 27. Their YES asks are
# 0.20, 0.40 and 0.70, so with nothing held the group's widest pair is
# Dec 13 / Dec 27
_TICKER_LAD_13, _TICKER_LAD_20, _TICKER_LAD_27 = "LAD-13", "LAD-20", "LAD-27"
_LADDER_TICKERS = (_TICKER_LAD_13, _TICKER_LAD_20, _TICKER_LAD_27)
_LADDER_EVENTS = (
    {"title": "Ladder Question", "markets": [
        _mk_market(_TICKER_LAD_13, "KXLAD-26", "Will L happen by Dec 13, 2026?", "Outcome",
                   "0.20", "0.80", price_level_structure="linear_cent",
                   close_time="2026-12-13T00:00:00Z"),
        _mk_market(_TICKER_LAD_20, "KXLAD-26", "Will L happen by Dec 20, 2026?", "Outcome",
                   "0.40", "0.60", price_level_structure="linear_cent",
                   close_time="2026-12-20T00:00:00Z"),
        _mk_market(_TICKER_LAD_27, "KXLAD-26", "Will L happen by Dec 27, 2026?", "Outcome",
                   "0.70", "0.30", price_level_structure="linear_cent",
                   close_time="2026-12-27T00:00:00Z"),
    ]},
)
# Each rung's book, 100 contracts a level: its NO bids give the YES asks
# above, and its YES bids the NO asks (each book with no width, so a pair's
# mid spread is its YES-ask gap)
_LADDER_BOOKS = {
    _TICKER_LAD_13: {"orderbook_fp": {"yes_dollars": [["0.20", "100"]],
                                      "no_dollars": [["0.80", "100"]]}},
    _TICKER_LAD_20: {"orderbook_fp": {"yes_dollars": [["0.40", "100"]],
                                      "no_dollars": [["0.60", "100"]]}},
    _TICKER_LAD_27: {"orderbook_fp": {"yes_dollars": [["0.70", "100"]],
                                      "no_dollars": [["0.30", "100"]]}},
}


@pytest.mark.usefixtures("pinned_config_toggles")
class TestRunProdAddsToHeldPairsLive:
    """Live (not dry-run) production runs that add to a held pair, with every
    order body the run sends. The dry runs above send nothing, so they cannot
    show which orders go out, the check just before the NO leg, the V2
    NO-leg mapping check on an add-on's fill, or what an unwind touches.

    The account holds the ladder above: YES on the Dec 13 rung and NO on the
    Dec 20 rung, 30 contracts each (the user's own example); the Dec 27 rung
    is not held. Kalshi's value of those positions is $24.00, what they are
    worth at the rungs' asks (30 YES at 0.20 and 30 NO at 0.60), so the
    portfolio value is $10,273.00: the cash plus that."""

    @staticmethod
    def _run(monkeypatch, caplog, *, add_on: bool, held, killed=frozenset(),
             mapping_confirmed: bool = True, main_pair: bool = True,
             lone_no: str | None = None, fills_days_ago: float = 10):
        """
        Run one live production run against a stand-in exchange that keeps a ledger.

        Every order fills in full, except one whose (ticker, side) is in
        killed, which gets the exchange's HTTP 409 fill-or-kill kill. A fill
        moves its market's position from what the account held at the start
        (a bid by +count, an ask by -count), and every position read returns
        that running position, so each read after a fill sees the fill.

        Args:
            monkeypatch (pytest.MonkeyPatch): pytest's per-test patcher.
            caplog (pytest.LogCaptureFixture): Captures the run's log.
            add_on (bool): Keyword-only. The run's rebalance setting.
            held (tuple[str, str] | None): Keyword-only. The ticker held YES
                and the ticker held NO, 30 contracts each, or None for an
                account that holds nothing. The balance reply values the
                positions at $24.00 when a pair is held, else at $0.
            killed (frozenset): Keyword-only. (ticker, side) of each opening
                order the exchange kills.
            mapping_confirmed (bool): Keyword-only. Whether this process has
                already confirmed the V2 NO-leg mapping (False: the run's first
                NO fill is checked).
            main_pair (bool): Keyword-only. False leaves out the live-shape
                client's main pair, so the ladder pair is the only one sent.
            lone_no (str | None): Keyword-only. With held None, a ticker held
                NO alone (30 contracts; its partner has paid out), valued by
                the balance reply at $18.00.
            fills_days_ago (float): Keyword-only. How many days ago each held
                market last traded (the fills list reaches back thirty); at
                7 or more a held pair has waited out the wait before an add-on.

        Returns:
            tuple[int, list, list, dict]: The exit code, the run's results,
                every order body sent (in order) and each market's position at
                the end.
        """
        positions = {t: Decimal(0) for t in (*_LADDER_TICKERS, _TICKER_MAIN_EARLY,
                                             _TICKER_MAIN_LATE)}
        held_rows = ()
        if held is not None:
            yes_ticker, no_ticker = held
            positions[yes_ticker], positions[no_ticker] = Decimal(30), Decimal(-30)
            held_rows = (
                {"ticker": yes_ticker, "position_fp": "30.00",
                 "market_exposure_dollars": "6.00", "fees_paid_dollars": "0.30"},
                {"ticker": no_ticker, "position_fp": "-30.00",
                 "market_exposure_dollars": "18.00", "fees_paid_dollars": "0.50"},
            )
        elif lone_no is not None:
            positions[lone_no] = Decimal(-30)
            held_rows = ({"ticker": lone_no, "position_fp": "-30.00",
                          "market_exposure_dollars": "18.00", "fees_paid_dollars": "0.50"},)
        sent: list = []

        def orders(verb, url, headers=None, body=None):
            sent.append(dict(body))
            if (body["ticker"], body["side"]) in killed and not body.get("reduce_only"):
                return _raw_json_response(
                    {"error": {"code": "fill_or_kill_insufficient_resting_volume",
                               "message": "fill or kill insufficient resting volume"}},
                    status=409, reason="Conflict")
            count = Decimal(body["count"])
            positions[body["ticker"]] += count if body["side"] == "bid" else -count
            return _raw_json_response({"order": {"order_id": f"ord-{len(sent)}",
                                                 "fill_count": int(count),
                                                 "remaining_count": 0}})

        def reader(ticker):
            return lambda: {"market_positions": [
                {"ticker": ticker, "position_fp": f"{positions[ticker]:.2f}"}]}

        client = _live_shape_client(
            monkeypatch,
            balance_payload={**_LIVE_BALANCE_PAYLOAD,
                             "portfolio_value": (2_400 if held is not None
                                                 else 1_800 if lone_no is not None else 0)},
            include_held_position=False, extra_events=_LADDER_EVENTS, main_pair=main_pair,
            held_rows=held_rows, order_side_effect=orders,
            position_lookup_responses={t: reader(t) for t in positions},
            fill_rows=_trim_fills(*(row["ticker"] for row in held_rows),
                                  days_ago=fills_days_ago))
        books = {**_ORDERBOOK_PAYLOADS, **_LADDER_BOOKS}
        client.get_market_orderbook_without_preload_content = MagicMock(
            side_effect=lambda ticker: _raw_json_response(books.get(
                ticker, {"orderbook_fp": {"yes_dollars": [], "no_dollars": []}})))
        # A run that trims reads the account's settlements to find a lone leg's paid-out
        # partner; this account has none, so the lone leg is left as it is
        client.get_settlements_without_preload_content = MagicMock(
            return_value=_raw_json_response({"settlements": [], "cursor": None}))
        monkeypatch.setattr(trader_mod, "_V2_NO_MAPPING_CONFIRMED", mapping_confirmed)
        captured: dict = {}

        def fake_append_to_prod_log(results, balance_before, balance_after, *, run_note=""):
            captured["results"] = results
            return pathlib.Path("/fake/trade_log.xlsx")

        monkeypatch.setattr(main, "append_to_prod_log", fake_append_to_prod_log)
        reference = live_settings()
        settings = dataclasses.replace(reference, rebalance=add_on)
        caplog.clear()
        with caplog.at_level(logging.INFO):
            code = main._run_prod(client, _args(dry_run=False), settings, reference)
        return code, captured.get("results", []), sent, positions

    @staticmethod
    def _ladder(results) -> list:
        """The run's results on the ladder, either leg on one of its rungs."""
        return [r for r in results
                if {r.spec.pair.market_a.ticker, r.spec.pair.market_b.ticker}
                & set(_LADDER_TICKERS)]

    @staticmethod
    def _ladder_orders(sent) -> list:
        """(ticker, side, reduce_only) of every order sent on the ladder, in order."""
        return [(b["ticker"], b["side"], b["reduce_only"]) for b in sent
                if b["ticker"] in _LADDER_TICKERS]

    def test_a_lone_leg_adds_only_beside_its_held_side(self, monkeypatch, caplog):
        """
        NO is held on Dec 20 alone (the Dec 13 YES it was bought with has
        paid out). Adding on, the run trades YES on Dec 13 beside NO on Dec
        20, for the new contracts only; Dec 20 / Dec 27 would buy YES on Dec
        20 and Dec 13 / Dec 27 holds neither, so neither is sent. Adding off,
        no ladder order is sent.
        """
        l13, l20, _l27 = _LADDER_TICKERS
        _code, results, sent, positions = self._run(
            monkeypatch, caplog, add_on=True, held=None, lone_no=l20, main_pair=False)
        assert self._ladder_orders(sent) == [(l20, "ask", False), (l13, "bid", False)]
        [result] = self._ladder(results)
        assert result.status == "executed"
        held = result.spec.pair.held
        assert held is not None and held.lone and held.sides == ((l20, "no"),)
        # With no paid-out partner among the settlements the lone leg is not trimmed, and
        # no order on it is a sale; the settlements were read, not failed
        assert (f"Not trimming NO {l20} (alone on its ladder): no paid-out partner"
                in caplog.text)
        assert "settlements could not be read" not in caplog.text
        assert not [b for b in sent if b["reduce_only"]]
        # The new contracts only: Dec 20 holds its 30 plus them, Dec 13 only them
        assert positions[l20] == -30 - result.spec.x
        assert positions[l13] == result.spec.x
        assert "Held markets to add to whose partner has paid out: 1" in caplog.text
        # Adding off: Dec 20 stays blocked and nothing is sent on the ladder
        _code, results, sent, _positions = self._run(
            monkeypatch, caplog, add_on=False, held=None, lone_no=l20, main_pair=False)
        assert self._ladder_orders(sent) == []

    def test_a_pair_that_traded_three_days_ago_sends_no_order_on_its_markets(
            self, monkeypatch, caplog):
        """
        YES held on Dec 13 and NO on Dec 20, last traded three days ago: an
        add-on waits 7 calendar days after the pair's last fill, so a live run
        with rebalancing on sends no order on the ladder (the held markets stay
        blocked, and Dec 27 shares their ladder), while the main pair still
        trades. Rested ten days, the same run adds to the pair.
        """
        l13, l20, l27 = _LADDER_TICKERS
        code, results, sent, positions = self._run(monkeypatch, caplog, add_on=True,
                                                   held=(l13, l20), fills_days_ago=3)
        assert code == EXIT_OK
        assert self._ladder_orders(sent) == [] and self._ladder(results) == []
        assert (positions[l13], positions[l20], positions[l27]) == (30, -30, 0)
        [line] = [r.getMessage() for r in caplog.records
                  if r.getMessage().startswith(f"Not adding to YES {l13} / NO {l20}: ")]
        assert line.endswith("and an add-on waits until 7 day(s) have passed since a pair's "
                             "last trade")
        assert "Held pairs that may be added to this run: 0 of 1" in caplog.text
        assert {b["ticker"] for b in sent} == {_TICKER_MAIN_EARLY, _TICKER_MAIN_LATE}
        # Control: rested ten days, the pair is added to
        code, results, sent, _positions = self._run(monkeypatch, caplog, add_on=True,
                                                    held=(l13, l20))
        assert code == EXIT_OK
        assert self._ladder_orders(sent) == [(l20, "ask", False), (l13, "bid", False)]

    def test_on_trades_only_yes_13_and_no_20(self, monkeypatch, caplog):
        """
        The user's own example, live: with YES held on Dec 13 and NO on Dec
        20, adding on trades only that exact pair, buying YES on Dec 13 and NO
        on Dec 20, each order for the new contracts only; it never touches
        Dec 27, though with nothing held Dec 13 / Dec 27 is the pair the run
        would trade. With adding off no ladder order is sent, and with the
        holding the other way round (NO on Dec 13, YES on Dec 20) none is
        either, since buying YES 13 / NO 20 would reverse the held pair.
        """
        l13, l20, l27 = _LADDER_TICKERS
        # Control: holding nothing, the run trades the group's widest pair, so
        # Dec 27 is a rung the run would trade if it were let
        code, results, sent, _ = self._run(monkeypatch, caplog, add_on=True, held=None)
        assert code == EXIT_OK
        assert [(r.spec.pair.market_a.ticker, r.spec.pair.market_b.ticker)
                for r in self._ladder(results)] == [(l13, l27)]

        # Held YES 13 / NO 20, adding on: that pair alone, NO leg first
        code, results, sent, positions = self._run(monkeypatch, caplog, add_on=True,
                                                   held=(l13, l20))
        assert code == EXIT_OK, caplog.text[-3000:]
        [add_on] = self._ladder(results)
        assert add_on.status == "executed", add_on.error
        assert (add_on.spec.pair.market_a.ticker, add_on.spec.pair.market_b.ticker) == (l13, l20)
        # An ask on Dec 20 buys NO, a bid on Dec 13 buys YES; nothing reduce-only
        assert self._ladder_orders(sent) == [(l20, "ask", False), (l13, "bid", False)]
        new = add_on.spec.x
        assert [Decimal(b["count"]) for b in sent if b["ticker"] in _LADDER_TICKERS] == [
            Decimal(new), Decimal(new)]
        assert positions[l13] == 30 + new and positions[l20] == -30 - new
        assert positions[l27] == 0
        # Kelly sizes the whole position. The held pair's stake is its worth
        # at today's prices plus the fees paid for it ($0.30 + $0.50)
        held = scanner_mod.pair_held(add_on.spec.pair)
        assert held.count == 30.0
        assert held.value_dollars == 30 * 0.20 + 30 * 0.60
        assert held.fees_dollars == pytest.approx(0.80)
        assert held.stake_dollars == pytest.approx(24.80)
        value, cash = 10_273.0, 10_249.0
        assert ("Sizing on portfolio value $10273.00 = cash $10249.00 + open positions "
                "$24.00") in caplog.text
        # The pair's own Kelly fraction at its prices (pA 0.20, pB 0.40, NO ask
        # 0.60, k 0.75): p = 1 - 0.75 x 0.20 = 0.85 and b = 0.172 / 0.828
        # after the $0.028 fee, so f* = 0.85 - 0.15 / b = 0.12791, under the
        # 20% cap. The add-on takes f* less the stake's share of the portfolio
        # value ($24.80 of $10,273.00), its cost stays within that share (at
        # most the cash), and the stake and the new cost together stay within
        # 20% of the portfolio value
        f_star = 0.85 - 0.15 * 0.828 / 0.172
        assert add_on.spec.kelly_fraction == pytest.approx(f_star - 24.80 / value)
        assert add_on.spec.total_cost_with_fees <= config.kelly_budget(
            value, add_on.spec.kelly_fraction, cash)
        assert held.stake_dollars + add_on.spec.total_cost_with_fees <= 0.20 * value + 1e-9
        # The rungs' 100 contracts a level bind, not the $1,289.19 budget: 100
        # pairs at 0.20 + 0.60 plus $1.12 + $1.68 of fees
        assert new == 100
        assert add_on.spec.total_cost_with_fees == pytest.approx(82.80)
        assert ("Held pair to add to: YES LAD-13 / NO LAD-20, 30 contracts each, "
                "cost $24.80 (fees $0.80), worth $24.00 at today's prices") in caplog.text
        assert "adds to 30 held" in caplog.text
        # Dec 13 / Dec 27 and Dec 20 / Dec 27 touch the held pair's markets
        assert ("Time-series candidates refused because one of their markets is on a "
                "ladder we already hold") in caplog.text

        # Adding off: every held market is blocked, so nothing on the ladder
        code, results, sent, positions = self._run(monkeypatch, caplog, add_on=False,
                                                   held=(l13, l20))
        assert code == EXIT_OK
        assert self._ladder(results) == [] and self._ladder_orders(sent) == []
        assert (positions[l13], positions[l20]) == (30, -30)

        # Held the other way round: the pair is found, but buying YES 13 /
        # NO 20 would reverse it, so nothing on the ladder either
        code, results, sent, positions = self._run(monkeypatch, caplog, add_on=True,
                                                   held=(l20, l13))
        assert code == EXIT_OK
        assert "Held pairs to add to: 1 (other held markets, never added to: 0)" in (
            caplog.text)
        assert self._ladder(results) == [] and self._ladder_orders(sent) == []
        assert (positions[l20], positions[l13]) == (30, -30)

    def test_the_first_no_fill_of_the_process_is_an_add_on(self, monkeypatch, caplog):
        """
        When an add-on's NO leg is the first NO fill of the process, the V2
        NO-leg mapping check judges the change across that fill (-30 to
        -30 - n), not the position itself, which already read -30 before the
        pair: it confirms the mapping, the YES leg is sent and no alert fires.
        A check that read the older holding as this order's fill would stop a
        sound pair and tell the operator the mapping is wrong.
        """
        l13, l20, _ = _LADDER_TICKERS
        code, results, sent, positions = self._run(
            monkeypatch, caplog, add_on=True, held=(l13, l20),
            mapping_confirmed=False, main_pair=False)
        assert code == EXIT_OK, caplog.text[-3000:]
        [add_on] = results
        assert add_on.status == "executed", add_on.error
        assert self._ladder_orders(sent) == [(l20, "ask", False), (l13, "bid", False)]
        new = add_on.spec.x
        assert positions[l20] == -30 - new and positions[l13] == 30 + new
        assert trader_mod._V2_NO_MAPPING_CONFIRMED is True
        assert f"moved the position on {l20} by -{new}" in caplog.text
        assert not [r for r in caplog.records if r.levelno >= logging.CRITICAL]

    def test_a_killed_yes_leg_unwinds_only_the_new_contracts(self, monkeypatch, caplog):
        """
        When an add-on's YES leg is killed after its NO leg filled, the unwind
        is a reduce-only bid for this pair's NO contracts only (the NO leg's
        count, never a position read), so Dec 20 goes from -30 to -30 - n and
        back to -30: the 30 contracts held before the pair stay open, and the
        Dec 13 holding is untouched.
        """
        l13, l20, _ = _LADDER_TICKERS
        code, results, sent, positions = self._run(
            monkeypatch, caplog, add_on=True, held=(l13, l20), killed={(l13, "bid")})
        assert code == EXIT_OK, caplog.text[-3000:]
        [add_on] = self._ladder(results)
        assert add_on.status == "rolled_back", add_on.error
        assert self._ladder_orders(sent) == [
            (l20, "ask", False), (l13, "bid", False), (l20, "bid", True)]
        new = add_on.spec.x
        ladder_counts = [Decimal(b["count"]) for b in sent if b["ticker"] in _LADDER_TICKERS]
        assert ladder_counts == [Decimal(new)] * 3
        assert positions[l20] == -30 and positions[l13] == 30


# ─── Selling held positions (the take-profit rule) ────────────────────────────
#
# The account holds an exact pair worth selling: YES on SELL-EARLY and NO on
# SELL-LATE, 30 contracts each, one question ("Will S happen by ...") at two
# deadlines, bought for $6.00 + $0.30 of fees and $12.00 + $0.50 ($18.80 in
# all). SELL-EARLY's YES bids are 0.55 and SELL-LATE's NO bids 0.42, now and
# on every hourly candle of the last three days, so selling both returns
# 16.50 - 0.52 + 12.60 - 0.52 = $28.06 after the fees: $9.26 of its $11.20
# potential profit (83%), at or above an 80% level at every check.
_TICKER_SELL_EARLY, _TICKER_SELL_LATE = "SELL-EARLY", "SELL-LATE"
_SELL_TICKERS = {_TICKER_SELL_EARLY, _TICKER_SELL_LATE}
_SELL_ROWS = (
    {"ticker": _TICKER_SELL_EARLY, "position_fp": "30.00",
     "market_exposure_dollars": "6.00", "fees_paid_dollars": "0.30"},
    {"ticker": _TICKER_SELL_LATE, "position_fp": "-30.00",
     "market_exposure_dollars": "12.00", "fees_paid_dollars": "0.50"},
)
_SELL_BOOKS = {
    _TICKER_SELL_EARLY: {"orderbook_fp": {"yes_dollars": [["0.55", "100"]],
                                          "no_dollars": [["0.43", "100"]]}},
    _TICKER_SELL_LATE: {"orderbook_fp": {"yes_dollars": [["0.56", "100"]],
                                         "no_dollars": [["0.42", "100"]]}},
}
# Each market's candles: (YES ask close, YES bid close). SELL-EARLY's YES bid
# is 1 - its NO ask, which is 1 - its YES bid close: 0.55. SELL-LATE's NO bid
# is 1 - its YES ask: 0.42
_SELL_CANDLES = {_TICKER_SELL_EARLY: ("0.57", "0.55"), _TICKER_SELL_LATE: ("0.58", "0.56")}
# What the sale returns, floored to the cent after each market's fee
_SELL_PROCEEDS_CENTS = 1598 + 1208
# The live-shape cash (shards 0 and 1), and the same after the sale lands on shard 0
_CASH_CENTS = 1_024_900
_AFTER_SALE_BALANCE = {
    "balance": 114, "balance_dollars": "10277.0600",
    "balance_breakdown": [{"exchange_index": 0, "balance": "278.0600"},
                          {"exchange_index": 1, "balance": "9999.0000"}],
    "portfolio_value": 0,
}


def _sell_events(closes: tuple | None = None) -> tuple:
    """
    The sellable pair's two markets.

    Args:
        closes (tuple | None): The earlier and the later market's close times,
            as ISO strings; None closes them 30 and 35 days from now.

    Returns:
        tuple: The pair's two events.
    """
    def close(days: int) -> str:
        return (datetime.now(UTC) + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    early, late = closes if closes is not None else (close(30), close(35))
    return (
        _ev("Sell Event", _mk_market(
            _TICKER_SELL_EARLY, "EVS-SELL-EARLY", "Will S happen by November 1, 2026?",
            "Outcome", "0.57", "0.45", price_level_structure="linear_cent",
            close_time=early)),
        _ev("Sell Event", _mk_market(
            _TICKER_SELL_LATE, "EVS-SELL-LATE", "Will S happen by November 6, 2026?",
            "Outcome", "0.58", "0.44", price_level_structure="linear_cent",
            close_time=late)),
    )


def _fill_row(ticker: str, when: datetime) -> dict:
    """
    One record of the account's fills listing, as Kalshi sends it.

    Args:
        ticker (str): The market the fill was on.
        when (datetime): When it filled, with its zone.

    Returns:
        dict: {"ticker", "created_time"}, the time an ISO string in UTC.
    """
    return {"ticker": ticker, "created_time": when.astimezone(UTC).isoformat()}


class _SellExchange:
    """
    A stand-in exchange for a run that sells, keeping a ledger of positions.

    It serves the balance (`before`, then `after`, until set_balance swaps
    them), positions from the ledger, order books, hourly candles, the
    account's settlements (none by default), the account's fills, the orders
    resting on the account, and order submission. An order fills in full
    unless `fills` says otherwise, moves its market's position (a bid by
    +count, an ask by -count) and, if anything filled, adds a fill dated `now`
    (else the real time). The requests listed under `events` are recorded
    there, in order.

    Attributes:
        client (MagicMock): The KalshiClient.
        ledger (dict): Ticker -> signed position.
        fill_rows (list): The fills listing's records (_fill_row), oldest first.
        now (datetime | None): The exchange's clock for the fills its orders
            add; None reads the real time.
        events (list): ("balance",), ("listing",), ("fills",), ("orders", the
            read's query), ("candles", ticker) and ("order", body), in the
            order they happened.
    """

    def __init__(self, monkeypatch, *, held_rows: tuple, before: dict,
                 after: dict | None = None, fills: dict | None = None, raises=(),
                 fills_then_raises=(), unreadable_after: dict | None = None,
                 include_time_series: bool = False, fill_rows: tuple = (),
                 fills_unreadable: bool = False, candles: dict | None = None,
                 books: dict | None = None, resting_orders: tuple = (),
                 orders_unreadable: str | None = None, more_events: tuple = (),
                 settlements: tuple = (), lookups: dict | None = None,
                 sell_closes: tuple | None = None, main_pair: bool = True):
        """
        Build the exchange and its client.

        Args:
            monkeypatch (pytest.MonkeyPatch): pytest's per-test patcher.
            held_rows (tuple): Positions-listing rows the account starts with.
            before (dict): The first balance reply.
            after (dict | None): Every later balance reply; None repeats `before`.
            fills (dict | None): Ticker -> contracts the first order on it fills.
            raises: Tickers whose first order gets an HTTP 500 and moves nothing.
            fills_then_raises: Tickers whose first order fills in full, then
                gets an HTTP 500 all the same.
            unreadable_after (dict | None): Ticker -> how many reads of its
                position succeed; every later one gets an HTTP 400.
            include_time_series (bool): Whether the market list carries TS-EARLY/TS-LATE.
            fill_rows (tuple): The fills listing's records the account starts with.
            fills_unreadable (bool): Whether every fills read gets an HTTP 400.
            candles (dict | None): Ticker -> (YES ask, YES bid) of every hourly
                candle, over _SELL_CANDLES (a ticker named here replaces its entry).
            books (dict | None): Ticker -> order book reply, over the defaults.
            resting_orders (tuple): Orders resting on the account (_resting_order rows).
            orders_unreadable (str | None): How every resting-orders read fails:
                "error" (HTTP 500), "not a list", or "repeated cursor" (each page
                names the same next page); None serves `resting_orders`.
            more_events (tuple): Events (_ev) the market list carries besides
                the sellable pair's.
            settlements (tuple): The account's settlement records
                (_settlement_row), as the settlements listing serves them.
            lookups (dict | None): Market ticker -> (raw market dict, its
                event's title): the markets a single-market lookup finds, such
                as a paid-out partner the market list no longer holds.
            sell_closes (tuple | None): The sellable pair's two close times
                (_sell_events); None closes them 30 and 35 days from now.
            main_pair (bool): Whether the market list carries the live-shape
                client's main pair (MAIN-EARLY / MAIN-LATE), the pair a run
                buys; False leaves a run nothing to buy unless include_time_series
                or more_events offer it.
        """
        self.ledger = {r["ticker"]: Decimal(r["position_fp"]) for r in held_rows}
        self.costs = {r["ticker"]: (r.get("market_exposure_dollars"),
                                    r.get("fees_paid_dollars")) for r in held_rows}
        self.fills = dict(fills or {})
        self.raises = set(raises)
        self.fills_then_raises = set(fills_then_raises)
        self.unreadable_after = dict(unreadable_after or {})
        self.fill_rows = list(fill_rows)
        self.fills_unreadable = fills_unreadable
        self.resting_orders = list(resting_orders)
        self.orders_unreadable = orders_unreadable
        self.candles = {**_SELL_CANDLES, **(candles or {})}
        self.now: datetime | None = None
        self.reads: Counter = Counter()
        self.events: list = []
        client = _live_shape_client(
            monkeypatch, balance_payload=before, balance_payload_after=after,
            include_held_position=False, include_time_series=include_time_series,
            main_pair=main_pair, extra_events=_sell_events(sell_closes) + tuple(more_events))
        self._balance = client.get_balance_without_preload_content.side_effect

        def balance_read(*args, **kwargs):
            self.events.append(("balance",))
            return self._balance(*args, **kwargs)

        client.get_balance_without_preload_content = MagicMock(side_effect=balance_read)
        client.get_positions_without_preload_content = MagicMock(side_effect=self._positions)
        every_book = {**_ORDERBOOK_PAYLOADS, **_SELL_BOOKS, **(books or {})}
        client.get_market_orderbook_without_preload_content = MagicMock(
            side_effect=lambda ticker: _raw_json_response(every_book.get(
                ticker, {"orderbook_fp": {"yes_dollars": [], "no_dollars": []}})))
        client.get_settlements_without_preload_content = MagicMock(
            return_value=_raw_json_response({"settlements": list(settlements),
                                             "cursor": None}))
        if lookups:
            titles = {raw["event_ticker"]: title for raw, title in lookups.values()}
            client.get_market_without_preload_content = MagicMock(
                side_effect=lambda ticker: _raw_json_response({"market": lookups[ticker][0]}))
            client.get_event_without_preload_content = MagicMock(
                side_effect=lambda event_ticker: _raw_json_response(
                    {"event": {"event_ticker": event_ticker, "title": titles[event_ticker]}}))
        client.get_fills_without_preload_content = MagicMock(side_effect=self._fills_page)
        client.get_orders_without_preload_content = MagicMock(side_effect=self._orders_page)
        client.rest_client.request = MagicMock(side_effect=self._request)
        self.client = client

    def set_balance(self, before: dict, after: dict | None = None) -> None:
        """
        Serve these balance replies from the next read on: `before`, then `after`.

        Args:
            before (dict): The next balance reply.
            after (dict | None): Every later one; None repeats `before`.
        """
        self._balance = _balance_side_effect(before, after)

    def _fills_page(self, **kwargs):
        """Serve the account's fills listing: every fill, newest first, on one page."""
        self.events.append(("fills",))
        if self.fills_unreadable:
            return _raw_json_response({"error": "bad request"}, status=400,
                                      reason="Bad Request")
        rows = sorted(self.fill_rows, key=lambda row: row["created_time"], reverse=True)
        return _raw_json_response({"fills": rows, "cursor": None})

    def _orders_page(self, **kwargs):
        """Serve the orders resting on the account, on one page, or a reply that cannot be read."""
        self.events.append(("orders", dict(kwargs)))
        if self.orders_unreadable == "error":
            return _raw_json_response({"error": "internal"}, status=500,
                                      reason="Internal Server Error")
        if self.orders_unreadable == "not a list":
            return _raw_json_response({"orders": "x", "cursor": None})
        if self.orders_unreadable == "repeated cursor":
            return _raw_json_response({"orders": [], "cursor": "C1"})
        return _raw_json_response({"orders": list(self.resting_orders), "cursor": None})

    def _positions(self, **kwargs):
        """Serve one market's position, or the whole listing, from the ledger."""
        if "ticker" in kwargs:
            ticker = kwargs["ticker"]
            self.reads[ticker] += 1
            if self.reads[ticker] > self.unreadable_after.get(ticker, math.inf):
                return _raw_json_response({"error": "bad request"}, status=400,
                                          reason="Bad Request")
            position = self.ledger.get(ticker, Decimal(0))
            return _raw_json_response({"market_positions": [
                {"ticker": ticker, "position_fp": f"{position:.2f}"}]})
        self.events.append(("listing",))
        rows = []
        for ticker, position in self.ledger.items():
            if position:
                row = {"ticker": ticker, "position_fp": f"{position:.2f}"}
                exposure, fees = self.costs.get(ticker, ("1.00", "0.05"))
                if exposure is not None:
                    row.update(market_exposure_dollars=exposure, fees_paid_dollars=fees)
                rows.append(row)
        return _raw_json_response({"market_positions": rows, "cursor": None})

    def _request(self, verb, url, headers=None, body=None):
        """Serve a candle request (a GET) or an order (a POST)."""
        if verb == "GET":
            ticker = re.search(r"/markets/([^/?]+)/candlesticks", url).group(1)
            self.events.append(("candles", ticker))
            query = parse_qs(urlparse(url).query)
            start, end = int(query["start_ts"][0]), int(query["end_ts"][0])
            quotes = self.candles.get(ticker)
            candles = [] if quotes is None else [
                {"end_period_ts": ts, "yes_ask": {"close_dollars": quotes[0]},
                 "yes_bid": {"close_dollars": quotes[1]}, "volume": 1}
                for ts in range(start - start % 3600 + 3600, end + 1, 3600)]
            return _raw_json_response({"candlesticks": candles})
        self.events.append(("order", dict(body)))
        ticker = body["ticker"]
        if ticker in self.raises:
            self.raises.discard(ticker)
            return _raw_json_response({"error": "internal"}, status=500,
                                      reason="Internal Server Error")
        count = Decimal(body["count"])
        fill = Decimal(self.fills.pop(ticker)) if ticker in self.fills else count
        self.ledger[ticker] = (self.ledger.get(ticker, Decimal(0))
                               + (fill if body["side"] == "bid" else -fill))
        if fill:
            # Kalshi lists every fill, the bot's own too
            self.fill_rows.append(_fill_row(
                ticker, self.now if self.now is not None else datetime.now(UTC)))
        if ticker in self.fills_then_raises:
            self.fills_then_raises.discard(ticker)
            return _raw_json_response({"error": "internal"}, status=500,
                                      reason="Internal Server Error")
        return _raw_json_response({"order": {"order_id": f"ord-{len(self.events)}",
                                             "fill_count": int(fill),
                                             "remaining_count": int(count - fill)}})

    def orders(self) -> tuple[list, list]:
        """The sale orders and the buy orders sent, each in order."""
        bodies = [event[1] for event in self.events if event[0] == "order"]
        return ([b for b in bodies if b["reduce_only"]],
                [b for b in bodies if not b["reduce_only"]])


class _TrailingSellExchange(_SellExchange):
    """
    A _SellExchange whose position reads for one market trail its sale order.

    For `lag_reads` reads of `ticker`'s own position after its first order,
    the reads show only `shown_sold` of that order's contracts sold (0: the
    position as it was before the order), as a positions ledger that has not
    caught up with the fills shows it. Later reads, and the positions
    listing, show the ledger as it is.
    """

    def __init__(self, monkeypatch, *, ticker: str, lag_reads: int, shown_sold: int = 0,
                 **kwargs):
        """
        Build the exchange.

        Args:
            monkeypatch (pytest.MonkeyPatch): pytest's per-test patcher.
            ticker (str): The market whose reads trail.
            lag_reads (int): How many reads after its first order trail.
            shown_sold (int): How many of the order's contracts those reads show sold.
            **kwargs: _SellExchange's own arguments.
        """
        super().__init__(monkeypatch, **kwargs)
        self.trailing = ticker
        self.lag_reads = lag_reads
        self.shown_sold = Decimal(shown_sold)
        self.shown: Decimal | None = None

    def _request(self, verb, url, headers=None, body=None):
        """Note what the trailing reads show, then serve the request."""
        if verb == "POST" and body["ticker"] == self.trailing and self.shown is None:
            held = self.ledger.get(self.trailing, Decimal(0))
            # Toward zero by shown_sold: a YES falls, a NO rises
            self.shown = held - self.shown_sold if held > 0 else held + self.shown_sold
        return super()._request(verb, url, headers=headers, body=body)

    def _positions(self, **kwargs):
        """Serve a trailing read, or the ledger as it is."""
        if (kwargs.get("ticker") == self.trailing and self.shown is not None
                and self.lag_reads > 0):
            self.lag_reads -= 1
            return _raw_json_response({"market_positions": [
                {"ticker": self.trailing, "position_fp": f"{self.shown:.2f}"}]})
        return super()._positions(**kwargs)


def _run_selling(exchange: _SellExchange, monkeypatch, caplog, *, dry_run: bool,
                 loaded=None, **changes) -> tuple[int, dict, reporter.RunReport]:
    """
    Run one production run against a _SellExchange, spying on what each step is handed.

    Args:
        exchange (_SellExchange): The exchange.
        monkeypatch (pytest.MonkeyPatch): pytest's per-test patcher.
        caplog (pytest.LogCaptureFixture): Captures the run's log.
        dry_run (bool): Keyword-only. Whether the run sends no orders.
        loaded (model_live.LoadedModel | None): Keyword-only. The loaded model
            handed to the run (model mode: changes must hold its pin as model).
        **changes: LiveSettings fields to replace for this run.

    Returns:
        tuple[int, dict, RunReport]: The exit code; what the run handed on:
            "plan_sales" (each call's settings), "plan_trims" (each call's
            keywords, as a dict), "enrich" and "specs" (each call's portfolio
            value and cash), "portfolio"
            (select_portfolio's cash), "shards" (the shard cash handed to
            ensure_shard_collateral), "ts" (each time-series finder call's
            blocked set, market tickers and add_on_pairs), "ladders" (each
            time-series finder call's held_ladders) and "log" (each trade-log
            write: its trades, cash before and after, and sales); and the run
            result.
    """
    seen: dict = {key: [] for key in ("plan_sales", "plan_trims", "enrich", "specs",
                                      "portfolio", "shards", "ts", "ladders", "log")}
    real_plan, real_enrich = main.plan_sales, main.enrich_with_orderbook_prices
    real_trims = main.plan_trims
    real_specs, real_select = main._compute_trade_specs, main.select_portfolio
    real_collateral = main.ensure_shard_collateral
    real_ts = main.find_time_series_pairs

    def plan_spy(client_, positions, labels, by_ticker, *, settings, now, fee_multipliers):
        seen["plan_sales"].append(settings)
        return real_plan(client_, positions, labels, by_ticker, settings=settings, now=now,
                         fee_multipliers=fee_multipliers)

    def trims_spy(client_, positions, labels, by_ticker, *, settings, now, cash_cents,
                  positions_value_cents, series_categories, model_score, skip=frozenset(),
                  fills=seller_mod.FILLS_NOT_READ):
        seen["plan_trims"].append({"settings": settings, "now": now, "cash_cents": cash_cents,
                                   "positions_value_cents": positions_value_cents,
                                   "series_categories": series_categories,
                                   "model_score": model_score, "skip": skip})
        return real_trims(client_, positions, labels, by_ticker, settings=settings, now=now,
                          cash_cents=cash_cents, positions_value_cents=positions_value_cents,
                          series_categories=series_categories, model_score=model_score,
                          skip=skip, fills=fills)

    def enrich_spy(client_, pairs, value, *, settings, cash_cents):
        seen["enrich"].append((value, cash_cents))
        return real_enrich(client_, pairs, value, settings=settings, cash_cents=cash_cents)

    def specs_spy(pairs, value, settings, *, cash_cents):
        seen["specs"].append((value, cash_cents))
        return real_specs(pairs, value, settings, cash_cents=cash_cents)

    def select_spy(specs, cash, *, pair_choice, held_ladders):
        seen["portfolio"].append(cash)
        return real_select(specs, cash, pair_choice=pair_choice, held_ladders=held_ladders)

    def collateral_spy(client_, portfolio, shards, statuses, *, dry_run, unconfirmed_out=None):
        seen["shards"].append(dict(shards))
        return real_collateral(client_, portfolio, shards, statuses, dry_run=dry_run,
                               unconfirmed_out=unconfirmed_out)

    def ts_spy(client_, blocked, markets, **kwargs):
        seen["ts"].append((set(blocked), {m.ticker for m in markets},
                           kwargs.get("add_on_pairs")))
        seen["ladders"].append(kwargs.get("held_ladders"))
        return real_ts(client_, blocked, markets, **kwargs)

    def fake_log(results, before, after, *, run_note="", sales=()):
        seen["log"].append((list(results), before, after, list(sales)))
        return pathlib.Path("/fake/trade_log.xlsx")

    for name, spy in (("plan_sales", plan_spy), ("plan_trims", trims_spy),
                      ("enrich_with_orderbook_prices", enrich_spy),
                      ("_compute_trade_specs", specs_spy), ("select_portfolio", select_spy),
                      ("ensure_shard_collateral", collateral_spy),
                      ("find_time_series_pairs", ts_spy), ("append_to_prod_log", fake_log)):
        monkeypatch.setattr(main, name, spy)
    # Every NO fill is checked against the ledger once per process; this one has been
    monkeypatch.setattr(trader_mod, "_V2_NO_MAPPING_CONFIRMED", True)
    reference = live_settings()
    settings = dataclasses.replace(reference, **changes)
    report = reporter.RunReport(dry_run=dry_run, started_at=datetime.now(UTC))
    caplog.clear()
    with caplog.at_level(logging.INFO):
        code = main._run_prod(exchange.client, _args(dry_run=dry_run), settings, reference,
                              report=report, model=loaded)
    return code, seen, report


def _messages(caplog) -> list:
    """Every line the run logged, as text."""
    return [record.getMessage() for record in caplog.records]


def _helper_sale(status: str, sold: dict, *, lone: bool = False) -> reporter.SaleResult:
    """
    A sale of 30 YES on SELL-A (shard 1, average bid 0.5553) and 30 NO on SELL-B
    (shard 0, 0.42), or of SELL-A alone beside a paid-out SELL-B.

    Args:
        status (str): The sale's status.
        sold (dict): Contracts sold per held ticker.
        lone (bool): Keyword-only. True for a lone held market and its paid-out partner.

    Returns:
        reporter.SaleResult: The sale.
    """
    def market(ticker: str, shard: int) -> scanner_mod.ApiMarket:
        return scanner_mod.ApiMarket(ticker=ticker, event_ticker=f"EV-{ticker}", title="Q",
                                     subtitle="", status="active", close_time=None,
                                     exchange_index=shard)

    a = seller_mod.SaleLeg("SELL-A", "EV-SELL-A", "yes", 30, 6.3, market=market("SELL-A", 1))
    b = (seller_mod.SaleLeg("SELL-B", "EV-SELL-B", "no", 30, 12.5, payout_dollars=0.0,
                            paid_at=datetime(2026, 10, 1, tzinfo=UTC)) if lone
         else seller_mod.SaleLeg("SELL-B", "EV-SELL-B", "no", 30, 12.5,
                                 market=market("SELL-B", 0)))
    walked = {"SELL-A": (0.5553, 0.55), "SELL-B": (0.42, 0.42)}
    plan = seller_mod.SalePlan(title="Q", legs=(a, b), count=30, cost_dollars=18.8,
                               ladders={}, walked=walked, proceeds_dollars=0.0,
                               profits=((1.0, 11.2),), days_left=9, level=0.8)
    return reporter.SaleResult(plan=plan, status=status, sold=sold)


def _helper_trim(status: str, count: int) -> reporter.SaleResult:
    """
    A Kelly trim selling `count` of the 30 held on each of _helper_sale's markets.

    A "simulated" (dry-run) trim records the count as sold.

    Args:
        status (str): The sale's status.
        count (int): Contract pairs the plan sells (up to the 30 held).

    Returns:
        reporter.SaleResult: The sale.
    """
    whole = _helper_sale(status, {})
    legs = tuple(dataclasses.replace(leg, count=count, held=30) for leg in whole.plan.legs)
    plan = dataclasses.replace(whole.plan, legs=legs, count=count, level=None,
                               kind=config.SALE_KIND_KELLY_TRIM)
    sold = {leg.ticker: count for leg in legs} if status == "simulated" else {}
    return reporter.SaleResult(plan=plan, status=status, sold=sold)


class TestSaleHelpers:
    """The run's sale bookkeeping: which markets its sales block, and the cash
    a dry run adds for its would-be sales."""

    def test_a_dry_runs_proceeds_are_floored_onto_each_markets_shard(self):
        shards = {0: 10_000, 1: 20_000}
        sale = _helper_sale("simulated", {"SELL-A": 30, "SELL-B": 30})
        cash, after = main._with_simulated_proceeds([sale], 30_000, shards)
        # 30 x 0.5553 - $0.52 = $16.139, floored to 1613 cents (rounding
        # would say 1614); 30 x 0.42 - $0.52 = $12.08
        assert after == {0: 10_000 + 1208, 1: 20_000 + 1613}
        assert cash == 30_000 + 1208 + 1613
        assert shards == {0: 10_000, 1: 20_000}

    def test_a_dry_run_trim_adds_what_its_part_sale_returns(self):
        # The 11 sold, not the 30 held: 11 x 0.5553 - $0.20 = $5.9083, floored
        # to 590 cents, and 11 x 0.42 - $0.19 = $4.43
        cash, after = main._with_simulated_proceeds([_helper_trim("simulated", 11)], 30_000,
                                                    {0: 10_000, 1: 20_000})
        assert after == {0: 10_000 + 443, 1: 20_000 + 590} and cash == 30_000 + 443 + 590

    def test_only_a_simulated_sale_of_a_held_market_adds_cash(self):
        shards = {0: 10_000, 1: 20_000}
        sales = [_helper_sale("not_sold", {}),
                 _helper_sale("simulated", {"SELL-A": 30}, lone=True)]
        cash, after = main._with_simulated_proceeds(sales, 30_000, shards)
        assert after == {0: 10_000, 1: 20_000 + 1613} and cash == 31_613

    def test_the_markets_a_dry_run_blocks(self):
        sales = [_helper_sale("simulated", {"SELL-A": 30, "SELL-B": 30}),
                 _helper_sale("not_sold", {})]
        assert main._sold_tickers(sales, dry_run=True) == {"SELL-A", "SELL-B"}

    def test_the_markets_a_live_run_blocks(self):
        # Sold on, or of a sale whose outcome is unknown; a market whose order
        # filled nothing is still held, and blocked as held
        assert main._sold_tickers([_helper_sale("partly_sold", {"SELL-A": 10, "SELL-B": 0})],
                                  dry_run=False) == {"SELL-A"}
        assert main._sold_tickers([_helper_sale("manual_review", {"SELL-B": 0})],
                                  dry_run=False) == {"SELL-A", "SELL-B"}
        # A pair left uneven: the market its second order sold nothing on is
        # still held, but is what a person must sort out, so it is blocked too
        assert main._sold_tickers([_helper_sale("unbalanced", {"SELL-A": 30, "SELL-B": 0})],
                                  dry_run=False) == {"SELL-A", "SELL-B"}
        assert main._sold_tickers([_helper_sale("not_sold", {"SELL-A": 0, "SELL-B": 0})],
                                  dry_run=False) == set()

    def test_every_held_market_of_a_picked_position_is_planned(self):
        # Whatever the sale's outcome; a paid-out partner has no market
        assert main._planned_tickers([_helper_sale("not_sold", {})]) == {"SELL-A", "SELL-B"}
        assert main._planned_tickers(
            [_helper_sale("not_sold", {"SELL-A": 0}, lone=True)]) == {"SELL-A"}
        assert main._planned_tickers([]) == set()
        # A pair picked for a Kelly trim is picked too
        assert main._planned_tickers([_helper_trim("not_sold", 11)]) == {"SELL-A", "SELL-B"}
        assert main._is_trim(_helper_trim("simulated", 11))
        assert not main._is_trim(_helper_sale("simulated", {}))

    def test_the_markets_some_plans_sell_on(self):
        # The take-profit plans' markets, which seller.plan_trims leaves alone
        assert main._plan_tickers([_helper_sale("simulated", {}).plan]) == frozenset(
            {"SELL-A", "SELL-B"})
        assert main._plan_tickers(
            [_helper_sale("simulated", {}, lone=True).plan]) == frozenset({"SELL-A"})
        assert main._plan_tickers([]) == frozenset()

    def test_the_markets_a_dry_runs_sales_would_empty(self):
        # A take-profit sale empties every held market it sells; a Kelly trim
        # only when it sells all that is held; a sale not simulated, none
        assert main._emptied_tickers(
            [_helper_sale("simulated", {"SELL-A": 30, "SELL-B": 30})]) == {"SELL-A", "SELL-B"}
        assert main._emptied_tickers(
            [_helper_sale("simulated", {"SELL-A": 30}, lone=True)]) == {"SELL-A"}
        assert main._emptied_tickers([_helper_trim("simulated", 11)]) == set()
        assert main._emptied_tickers([_helper_trim("simulated", 30)]) == {"SELL-A", "SELL-B"}
        assert main._emptied_tickers([_helper_sale("not_sold", {}),
                                      _helper_trim("not_sold", 11)]) == set()
        # The markets a dry run blocks are still every market it would sell on
        assert main._sold_tickers([_helper_trim("simulated", 11)],
                                  dry_run=True) == {"SELL-A", "SELL-B"}

    def test_the_short_account_decided_sales(self):
        def sale(status, sold, by_account=True):
            return dataclasses.replace(_helper_sale(status, sold),
                                       decided_by_account=by_account)

        assert main._account_decided_short([
            sale("not_sold", {"SELL-A": 0, "SELL-B": 0}),
            sale("sold", {"SELL-C": 30}),
            sale("partly_sold", {"SELL-D": 10}, by_account=False),
        ]) == ["SELL-A", "SELL-B"]
        for status in ("partly_sold", "unbalanced"):
            assert main._account_decided_short([sale(status, {"SELL-A": 10})]) == ["SELL-A"]
        # A sale left for a person already says so; one fully sold cannot be short
        assert main._account_decided_short([sale("manual_review", {"SELL-A": 10})]) == []

    @staticmethod
    def _positions(**counts) -> dict:
        """A positions listing: ticker -> HeldPosition with that signed count."""
        return {ticker.replace("_", "-"): scanner_mod.HeldPosition(
            ticker.replace("_", "-"), count, None, None) for ticker, count in counts.items()}

    def test_the_listing_is_read_in_two_directions(self):
        before = self._positions(SELL_A=30.0, SELL_B=-30.0)

        def sale(sold, by_account):
            return dataclasses.replace(_helper_sale("partly_sold", sold),
                                       decided_by_account=by_account)

        # As recorded: 10 sold on each market
        recorded = [sale({"SELL-A": 10, "SELL-B": 10}, True)]
        assert main._listing_misses_sales(
            recorded, before, self._positions(SELL_A=20.0, SELL_B=-20.0)) == ([], [])
        # Fewer shown than recorded: not shown yet, whoever decided the count
        for by_account in (True, False):
            assert main._listing_misses_sales(
                [sale({"SELL-A": 10, "SELL-B": 10}, by_account)], before,
                self._positions(SELL_A=30.0, SELL_B=-25.0)) == (["SELL-A", "SELL-B"], [])
        # More shown than an account reading recorded: more sold; a market
        # gone from the listing holds nothing
        assert main._listing_misses_sales(
            recorded, before, self._positions(SELL_B=-20.0)) == ([], ["SELL-A"])
        # A count the reply gave is trusted: the other direction is read as not shown
        assert main._listing_misses_sales(
            [sale({"SELL-A": 10, "SELL-B": 10}, False)], before,
            self._positions(SELL_B=-20.0)) == (["SELL-A"], [])

    def test_an_account_decided_zero_is_checked_and_a_reply_zero_is_not(self):
        before = self._positions(SELL_A=30.0, SELL_B=-30.0)
        after = self._positions(SELL_B=-30.0)
        by_account = dataclasses.replace(_helper_sale("not_sold", {"SELL-A": 0, "SELL-B": 0}),
                                         decided_by_account=True)
        assert main._listing_misses_sales([by_account], before, after) == ([], ["SELL-A"])
        by_reply = _helper_sale("not_sold", {"SELL-A": 0, "SELL-B": 0})
        assert main._listing_misses_sales([by_reply], before, after) == ([], [])

    def test_a_market_missing_from_a_listing_cut_short_is_not_checked(self):
        # The listing stopped early, so SELL-A missing from it may still be
        # held: its count is unknown, so neither direction is claimed for it
        # (read as sold out, an account-decided 0 would look like 30 sold).
        # SELL-B, which the listing does name, is still checked
        before = self._positions(SELL_A=30.0, SELL_B=-30.0)
        cut_short = self._positions(SELL_B=-30.0)
        by_account = dataclasses.replace(_helper_sale("not_sold", {"SELL-A": 0, "SELL-B": 0}),
                                         decided_by_account=True)
        assert main._listing_misses_sales([by_account], before, cut_short,
                                          listing_complete=False) == ([], [])
        assert main._listing_misses_sales([by_account], before, cut_short,
                                          listing_complete=True) == ([], ["SELL-A"])
        part = dataclasses.replace(_helper_sale("partly_sold", {"SELL-A": 10, "SELL-B": 10}),
                                   decided_by_account=True)
        assert main._listing_misses_sales([part], before, cut_short,
                                          listing_complete=False) == (["SELL-B"], [])
        assert main._listing_misses_sales(
            [part], before, self._positions(SELL_B=-10.0),
            listing_complete=False) == ([], ["SELL-B"])

    def test_a_sale_the_listing_shows_more_sold_on_is_left_for_a_person(self, caplog):
        before = self._positions(SELL_A=30.0, SELL_B=-30.0)
        after = self._positions(SELL_B=-20.0)
        short = dataclasses.replace(
            _helper_sale("partly_sold", {"SELL-A": 10, "SELL-B": 10}),
            error="sold 10 of 30 on each market", decided_by_account=True)
        other = _helper_sale("sold", {"SELL-C": 30})
        with caplog.at_level(logging.INFO):
            flagged = main._flag_sales_sold_more([short, other], ["SELL-A"], before, after)
        assert flagged[1] is other
        assert flagged[0].status == "manual_review"
        assert flagged[0].sold == {"SELL-A": 10, "SELL-B": 10}
        assert flagged[0].error == (
            "the account shows more sold than recorded: SELL-A held 30 YES: this run "
            "recorded 10 sold, the account now shows 0 left (30 sold) (this replaces what "
            "was recorded before the check: sold 10 of 30 on each market)")
        [critical] = [r.getMessage() for r in caplog.records if r.levelno == logging.CRITICAL]
        assert critical.startswith("SALE RECORDED SHORT for 'Q': SELL-A held 30 YES: this "
                                   "run recorded 10 sold, the account now shows 0 left "
                                   "(30 sold).")
        assert "Kalshi UI" in critical
        # Earlier lines about the sale were built on the short count
        assert ("This replaces every earlier line about this sale, including any extra it "
                "said to sell by hand") in critical
        # Left for a person: its held markets stay out of every purchase
        assert main._sold_tickers(flagged, dry_run=False) == {"SELL-A", "SELL-B", "SELL-C"}

    def test_a_value_that_did_not_fall_after_a_sale_is_refused(self, caplog):
        # 30 contracts held can back up to $30.00, so only the fall is tested
        held = self._positions(SELL_B=-30.0)
        with caplog.at_level(logging.INFO):
            # Not below the $24.00 kept at the start: refused
            assert main._checked_positions_value(
                100_000, 2_400, held, True, value_before_sales=2_400) is None
            # Below it: kept
            assert main._checked_positions_value(
                100_000, 800, held, True, value_before_sales=2_400) == 800
            # A value of 0 adds nothing and is always kept
            assert main._checked_positions_value(
                100_000, 0, held, True, value_before_sales=0) == 0
            # Before the sales (no after_sales) there is nothing to compare with
            assert main._checked_positions_value(100_000, 2_000, held, True) == 2_000
        [warning] = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert warning == (
            "Kalshi's value of the open positions ($24.00) is not used: this run's sales "
            "sold, or may have sold, contracts, yet it is not below the $24.00 it was "
            "before them, so it may still count what was sold — sizing on cash alone "
            "($1000.00) this run, as if no position were held")


@pytest.mark.usefixtures("pinned_config_toggles")
class TestRunProdSellsInADryRun:
    """A production dry run with a sell level sells nothing but sizes its buys
    as if each would-be sale filled: the estimated proceeds (floored to the
    cent) go on the cash and its shard, the portfolio value is never below
    that cash, and the markets it would sell stay out of every purchase. A
    held pair below its level is kept, and stays blocked like any held
    market. With selling off, nothing about the run changes."""

    _BEFORE = {**_LIVE_BALANCE_PAYLOAD, "portfolio_value": 0}

    def test_a_pair_at_its_level_is_sold_before_anything_is_bought(self, monkeypatch, caplog):
        exchange = _SellExchange(monkeypatch, held_rows=_SELL_ROWS + _HELD_TS_PAIR,
                                 before=self._BEFORE, include_time_series=True)
        code, seen, report = _run_selling(exchange, monkeypatch, caplog, dry_run=True,
                                          sell_at=0.80)
        assert code == EXIT_OK
        messages = _messages(caplog)
        # The verdicts: the pair at its level is sold, the one below it kept
        [sold] = [m for m in messages if "YES SELL-EARLY / NO SELL-LATE, 30 each" in m]
        assert sold.startswith("Take-profit check (sell at 80%): ")
        assert "cost $18.80, potential profit $11.20" in sold
        assert sold.endswith("now 83%, 1 day before 83%, 2 days before 83% -> sell")
        [kept] = [m for m in messages if "YES TS-EARLY / NO TS-LATE, 30 each" in m]
        assert "cost $21.95, potential profit $8.05" in kept
        assert kept.endswith("-> keep (now -24%)")
        assert "Positions to sell this run: 1 of 2" in messages
        [would] = [m for m in messages if m.startswith("[DRY RUN] Would sell")]
        assert "30 YES contracts on SELL-EARLY" in would and "30 NO contracts on SELL-LATE" in would
        # Nothing sent; the earlier checks read each sold market's candles once,
        # and an exact pair reads no settlement
        sales, buys = exchange.orders()
        assert sales == [] and buys == []
        assert [e[1] for e in exchange.events if e[0] == "candles"] == [
            _TICKER_SELL_EARLY, _TICKER_SELL_LATE]
        exchange.client.get_settlements_without_preload_content.assert_not_called()
        # The buys are sized on the cash plus exactly the floored proceeds,
        # and shard 0 holds the proceeds. The portfolio value read was the
        # cash alone (Kalshi's value of the positions read $0), so it grows to
        # that cash, as a live run's read back after the sale would
        cash = _CASH_CENTS + _SELL_PROCEEDS_CENTS
        assert seen["enrich"] == [(cash, cash)]
        assert seen["specs"] == [(cash, cash)]
        assert seen["portfolio"] == [cash]
        assert seen["shards"] == [{0: 25_000 + _SELL_PROCEEDS_CENTS, 1: 999_900}]
        assert "Dry run: sizing as if the sales filled — cash $10277.06 (+$28.06)" in messages
        # The markets it would sell, and the held pair below its level, are
        # out of the time-series finder's markets
        held = _SELL_TICKERS | {_TICKER_TS_EARLY, _TICKER_TS_LATE}
        assert len(seen["ts"]) == 1
        # The ladder it would sell is free again; the one it keeps is not
        [ladders] = seen["ladders"]
        assert ("event", "EVS-SELL-EARLY") not in ladders
        assert ("event", "EVT-TS-EARLY") in ladders
        for blocked, markets, add_on_pairs in seen["ts"]:
            assert held <= blocked
            assert not markets & held
            assert not add_on_pairs
        # The sale is on record before the trades: the run result, and its own
        # trade-log write with the cash before and after
        assert report.cash_after_sales == pytest.approx(10_277.06)
        assert report.submission_started is False
        [record] = report.sales
        assert record.status == "simulated" and record.profit == pytest.approx(9.26)
        assert [(leg.ticker, leg.sold, leg.price) for leg in record.legs] == [
            (_TICKER_SELL_EARLY, 30, 0.55), (_TICKER_SELL_LATE, 30, 0.42)]
        (no_trades, before, after, [sale]), (trades, *_rest) = seen["log"]
        assert no_trades == [] and _rest[2] == []
        # The sales' banner shows the cash as Kalshi holds it, before and
        # after: a dry run's sales sent nothing (the estimate is the run
        # result's cash_after_sales and the log line above)
        assert (before, after) == (pytest.approx(10_249.0), pytest.approx(10_249.0))
        assert sale.status == "simulated"
        assert sale.sold == {_TICKER_SELL_EARLY: 30, _TICKER_SELL_LATE: 30}
        assert {r.spec.pair.market_a.ticker for r in trades} == {_TICKER_MAIN_EARLY}
        # The trades' banner shows the cash as Kalshi holds it, before and
        # after: the estimated proceeds were never received, and nothing was spent
        assert _rest[:2] == [pytest.approx(10_249.0), pytest.approx(10_249.0)]
        row = reporter._sale_to_row(sale, datetime.now(UTC))
        assert row[8:16] == [0.55, 0.42, "", 30, 30, 18.8, 9.26, round(9.26 / 18.8, 4)]
        assert row[16] == "simulated"
        assert row[17].startswith("[sale: YES A / NO B, 83% of potential profit "
                                  "(level 80%), 35 days left, fees=$1.04] ")

    def test_a_pair_sold_is_not_added_to(self, monkeypatch, caplog):
        # Every held market last traded ten days ago, so the held pair below its
        # level has waited out the wait before an add-on
        held = _SELL_ROWS + _HELD_TS_PAIR
        exchange = _SellExchange(monkeypatch, held_rows=held, before=self._BEFORE,
                                 include_time_series=True,
                                 fill_rows=_trim_fills(*(row["ticker"] for row in held)))
        code, seen, _report = _run_selling(exchange, monkeypatch, caplog, dry_run=True,
                                           sell_at=0.80, rebalance=True)
        assert code == EXIT_OK
        assert "Held pairs picked for sale this run, not added to: 1" in _messages(caplog)
        ts_key = frozenset((_TICKER_TS_EARLY, _TICKER_TS_LATE))
        assert len(seen["ts"]) == 1
        for blocked, markets, add_on_pairs in seen["ts"]:
            assert set(add_on_pairs) == {ts_key}
            assert _SELL_TICKERS <= blocked and not markets & _SELL_TICKERS
            # The held pair below its level is added to, so its markets are in
            assert {_TICKER_TS_EARLY, _TICKER_TS_LATE} <= markets

    def test_with_selling_off_the_run_is_unchanged(self, monkeypatch, caplog):
        exchange = _SellExchange(monkeypatch, held_rows=_SELL_ROWS + _HELD_TS_PAIR,
                                 before=self._BEFORE, include_time_series=True)
        code, seen, report = _run_selling(exchange, monkeypatch, caplog, dry_run=True)
        assert code == EXIT_OK
        lines = [(r.levelno, r.getMessage()) for r in caplog.records]
        # Neither planner was asked, and nothing they read was requested (nor
        # the resting orders, read only before a trim)
        assert seen["plan_sales"] == [] and seen["plan_trims"] == []
        assert not [e for e in exchange.events if e[0] in ("candles", "fills", "orders")]
        exchange.client.get_settlements_without_preload_content.assert_not_called()
        assert report.sales == [] and report.cash_after_sales is None
        assert [len(call[3]) for call in seen["log"]] == [0]
        assert seen["enrich"] == [(_CASH_CENTS, _CASH_CENTS)]
        # Only the "Live settings:" line speaks of selling
        assert [m for _, m in lines if "sell" in m.lower() or "sale" in m.lower()] == [
            m for _, m in lines if m.startswith("Live settings:")]
        # The same run with every step of selling replaced by one that fails
        # the test logs exactly the same lines
        def never(*args, **kwargs):
            raise AssertionError("a selling step ran with selling off")

        for name in ("plan_sales", "plan_trims", "sell_positions", "report_sales",
                     "_sold_tickers", "_with_simulated_proceeds", "_record_sales",
                     "_positions_after_sales", "_listing_misses_sales", "_value_after_sales",
                     "_planned_tickers", "_plan_tickers", "_emptied_tickers", "_is_trim",
                     "_account_decided_short", "_flag_sales_sold_more",
                     "get_resting_orders"):
            monkeypatch.setattr(main, name, never)
        again = _SellExchange(monkeypatch, held_rows=_SELL_ROWS + _HELD_TS_PAIR,
                              before=self._BEFORE, include_time_series=True)
        assert _run_selling(again, monkeypatch, caplog, dry_run=True)[0] == EXIT_OK
        assert [(r.levelno, r.getMessage()) for r in caplog.records] == lines

    def test_nothing_is_sold_when_a_held_market_cannot_be_identified(self, monkeypatch, caplog):
        exchange = _SellExchange(
            monkeypatch, before=self._BEFORE,
            held_rows=_SELL_ROWS + ({"ticker": "GONE", "position_fp": "2.00"},))
        exchange.client.get_market_without_preload_content = MagicMock(
            return_value=_raw_json_response({"error": "not found"}, status=404,
                                            reason="Not Found"))
        code, seen, report = _run_selling(exchange, monkeypatch, caplog, dry_run=True,
                                          sell_at=0.80)
        assert code == EXIT_TIME_SERIES_SKIPPED
        assert seen["plan_sales"] == [] and report.sales == []
        warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert ("Not selling this run: a market the account holds could not be looked up"
                in warnings)
        assert not [e for e in exchange.events if e[0] == "candles"]

    def test_nothing_is_sold_when_the_positions_listing_was_cut_short(self, monkeypatch,
                                                                       caplog):
        exchange = _SellExchange(monkeypatch, held_rows=_SELL_ROWS, before=self._BEFORE)
        real_positions = main.get_held_positions

        def cut_short(client, *, complete_out=None):
            positions = real_positions(client, complete_out=complete_out)
            complete_out["complete"] = False
            return positions

        monkeypatch.setattr(main, "get_held_positions", cut_short)
        code, seen, report = _run_selling(exchange, monkeypatch, caplog, dry_run=True,
                                          sell_at=0.80)
        # Nor is any time-series pair bought (SW-08), so the run exits 40
        assert code == EXIT_TIME_SERIES_SKIPPED
        assert seen["ts"] == []
        assert seen["plan_sales"] == [] and report.sales == []
        warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert ("Not selling this run: the list of the account's positions was cut short"
                in warnings)


@pytest.mark.usefixtures("pinned_config_toggles")
class TestRunProdSellsLive:
    """A live production run with a sell level sends its sale orders before
    any buy order, then reads the cash, the positions and Kalshi's value of
    them again, and sizes its buys on what the sales left. A sale that leaves
    a pair uneven, or whose outcome cannot be known, makes the run exit 20,
    even when nothing is bought after it."""

    # Kalshi values the 60 contracts held at $24.00 (they back up to $60)
    _BEFORE = {**_LIVE_BALANCE_PAYLOAD, "portfolio_value": 2_400}

    def test_sales_go_before_every_buy_and_the_account_is_read_again(self, monkeypatch,
                                                                      caplog):
        exchange = _SellExchange(monkeypatch, held_rows=_SELL_ROWS, before=self._BEFORE,
                                 after=_AFTER_SALE_BALANCE)
        code, seen, report = _run_selling(exchange, monkeypatch, caplog, dry_run=False,
                                          sell_at=0.80)
        assert code == EXIT_OK, _messages(caplog)[-5:]
        sales, buys = exchange.orders()
        # Two reduce-only immediate-or-cancel orders: the YES sold by an ask,
        # the NO closed by a YES bid, each for the 30 held
        assert [(b["ticker"], b["side"], b["count"], b["time_in_force"]) for b in sales] == [
            (_TICKER_SELL_EARLY, "ask", "30.00", "immediate_or_cancel"),
            (_TICKER_SELL_LATE, "bid", "30.00", "immediate_or_cancel")]
        assert buys, "the main pair should still be bought"
        # Every sale order before the first buy order, and between them the
        # balance and the positions listing read again
        orders = [i for i, e in enumerate(exchange.events) if e[0] == "order"]
        last_sale = max(i for i in orders if exchange.events[i][1]["reduce_only"])
        first_buy = min(i for i in orders if not exchange.events[i][1]["reduce_only"])
        assert last_sale < first_buy
        between = [e[0] for e in exchange.events[last_sale + 1:first_buy]]
        assert "balance" in between and "listing" in between
        assert exchange.ledger[_TICKER_SELL_EARLY] == 0 == exchange.ledger[_TICKER_SELL_LATE]
        # The buys are sized on what the sales left: the cash read back, and
        # nothing held any more
        cash = _CASH_CENTS + _SELL_PROCEEDS_CENTS
        assert seen["enrich"] == [(cash, cash)]
        assert seen["portfolio"] == [cash]
        assert ("After the sales: portfolio value $10277.06 = cash $10277.06 + open "
                "positions $0.00") in _messages(caplog)
        # The pair's ladder is free again, as the backtest frees it; its own
        # markets stay out of the time-series finder
        assert seen["ladders"] == [frozenset()]
        for blocked, markets, _pairs in seen["ts"]:
            assert _SELL_TICKERS <= blocked and not markets & _SELL_TICKERS
        # The sale is on record before any trade, and the run began sending orders
        assert report.submission_started is True
        [record] = report.sales
        assert record.status == "sold"
        assert report.cash_after_sales == pytest.approx(10_277.06)
        (no_trades, before, after, [sale]), (trades, *_rest) = seen["log"]
        assert no_trades == [] and (before, after) == (pytest.approx(10_249.0),
                                                       pytest.approx(10_277.06))
        assert sale.status == "sold" and trades

    def test_an_unbalanced_sale_exits_20_with_nothing_bought(self, monkeypatch, caplog):
        after = {**_AFTER_SALE_BALANCE, "portfolio_value": 800}
        # The main pair is left out, so the run has nothing to buy
        exchange = _SellExchange(monkeypatch, held_rows=_SELL_ROWS, before=self._BEFORE,
                                 after=after, fills={_TICKER_SELL_LATE: 10}, main_pair=False)
        code, _seen, report = _run_selling(exchange, monkeypatch, caplog, dry_run=False,
                                           sell_at=0.80)
        assert code == EXIT_TRADES_NEED_ATTENTION
        sales, buys = exchange.orders()
        assert len(sales) == 2 and buys == []
        assert [r.status for r in report.sales] == ["unbalanced"]
        assert exchange.ledger[_TICKER_SELL_EARLY] == 0
        assert exchange.ledger[_TICKER_SELL_LATE] == -20
        criticals = [r.getMessage() for r in caplog.records if r.levelno == logging.CRITICAL]
        assert any("SALE LEFT A PAIR UNBALANCED" in m for m in criticals)
        # What is left is read back: 20 NO on SELL-LATE, still identified
        assert ("After the sales: portfolio value $10285.06 = cash $10277.06 + open "
                "positions $8.00") in _messages(caplog)
        assert not [r for r in caplog.records if r.levelno == logging.ERROR]
        # The run's closing line says a sale needs a person, not only that
        # nothing was traded
        assert report.message.endswith(
            " Sales that need a person to check: 1 (see the CRITICAL lines above).")
        # The pairs left (the Tick, Shard and Held Event pairs) are found, but
        # none can be traded: the first two leave less than the fee, and the
        # Held Event pair's markets have no order book
        assert report.message.startswith("No executable trades found.")

    def test_the_market_an_uneven_sale_left_is_not_added_to(self, monkeypatch, caplog):
        # The second order of the pair's sale fills nothing: SELL-EARLY is sold
        # out, and SELL-LATE still holds its 30 NO, alone on its ladder. It is
        # what a person must sort out, so it is not added to as a lone held
        # market, nor let into the time-series finder, though adding to held
        # pairs is on and Kalshi's value of it is read and kept
        after = {**_AFTER_SALE_BALANCE, "portfolio_value": 1_200}
        exchange = _SellExchange(monkeypatch, held_rows=_SELL_ROWS, before=self._BEFORE,
                                 after=after, fills={_TICKER_SELL_LATE: 0})
        code, seen, report = _run_selling(exchange, monkeypatch, caplog, dry_run=False,
                                          sell_at=0.80, rebalance=True)
        assert code == EXIT_TRADES_NEED_ATTENTION
        assert [(r.status, r.legs[1].sold) for r in report.sales] == [("unbalanced", 0)]
        assert exchange.ledger[_TICKER_SELL_EARLY] == 0
        assert exchange.ledger[_TICKER_SELL_LATE] == -30
        # Kalshi's value of what is left is kept, so the add-on rule was asked
        assert ("After the sales: portfolio value $10289.06 = cash $10277.06 + open "
                "positions $12.00") in _messages(caplog)
        assert len(seen["ts"]) == 1
        for blocked, markets, add_on_pairs in seen["ts"]:
            assert _SELL_TICKERS <= blocked and not markets & _SELL_TICKERS
            assert not any(_TICKER_SELL_LATE in key for key in add_on_pairs or {})
        _sales, buys = exchange.orders()
        assert not [b for b in buys if b["ticker"] in _SELL_TICKERS]

    def test_a_sale_that_cannot_be_read_back_exits_20(self, monkeypatch, caplog):
        # The first sale order raises, and the position cannot be read after
        # it: how many sold is unknown, so nothing more is sent
        exchange = _SellExchange(monkeypatch, held_rows=_SELL_ROWS, before=self._BEFORE,
                                 raises={_TICKER_SELL_EARLY},
                                 unreadable_after={_TICKER_SELL_EARLY: 1}, main_pair=False)
        code, seen, report = _run_selling(exchange, monkeypatch, caplog, dry_run=False,
                                          sell_at=0.80)
        assert code == EXIT_TRADES_NEED_ATTENTION
        sales, buys = exchange.orders()
        assert [b["ticker"] for b in sales] == [_TICKER_SELL_EARLY] and buys == []
        assert [r.status for r in report.sales] == ["manual_review"]
        criticals = [r.getMessage() for r in caplog.records if r.levelno == logging.CRITICAL]
        assert any("SALE OUTCOME UNKNOWN" in m for m in criticals)
        # Both markets stay out of every purchase, and the account was read again
        for blocked, _markets, _pairs in seen["ts"]:
            assert _SELL_TICKERS <= blocked
        assert [e[0] for e in exchange.events].count("listing") == 2

    def test_a_market_whose_sale_is_unknown_is_not_bought_back(self, monkeypatch, caplog):
        # The first sale order filled but its reply was an error, and the
        # position cannot be read after it: the listing read later shows the
        # market gone, yet the run cannot know it sold there, so the market
        # stays out of every purchase this run
        exchange = _SellExchange(monkeypatch, held_rows=_SELL_ROWS, before=self._BEFORE,
                                 fills_then_raises={_TICKER_SELL_EARLY},
                                 unreadable_after={_TICKER_SELL_EARLY: 1}, main_pair=False)
        code, seen, report = _run_selling(exchange, monkeypatch, caplog, dry_run=False,
                                          sell_at=0.80)
        assert code == EXIT_TRADES_NEED_ATTENTION
        assert [r.status for r in report.sales] == ["manual_review"]
        assert exchange.ledger[_TICKER_SELL_EARLY] == 0
        # Some of it may have sold, so the account is read again ...
        assert [e[0] for e in exchange.events].count("listing") == 2
        assert any(m.startswith("After the sales:") for m in _messages(caplog))
        # ... and the market no longer listed still stays out of every purchase
        [(blocked, markets, _pairs)] = seen["ts"]
        assert _TICKER_SELL_EARLY in blocked and _TICKER_SELL_EARLY not in markets

    def test_a_listing_cut_short_after_the_sales_keeps_their_ladder_blocked(
            self, monkeypatch, caplog):
        # The sale filled, but the listing read after it stopped early: a
        # market it left out may still be held, so adding to held pairs is
        # off and no time-series pair is bought at all (SW-08)
        exchange = _SellExchange(monkeypatch, held_rows=_SELL_ROWS, before=self._BEFORE,
                                 after=_AFTER_SALE_BALANCE)
        real_positions = main.get_held_positions
        reads: list = []

        def second_read_cut_short(client, *, complete_out=None):
            positions = real_positions(client, complete_out=complete_out)
            reads.append(dict(positions))
            if len(reads) == 2:
                complete_out["complete"] = False
            return positions

        monkeypatch.setattr(main, "get_held_positions", second_read_cut_short)
        code, seen, _report = _run_selling(exchange, monkeypatch, caplog, dry_run=False,
                                           sell_at=0.80, rebalance=True)
        assert code == EXIT_TIME_SERIES_SKIPPED
        assert len(reads) == 2 and reads[1] == {}
        assert seen["ts"] == [] and seen["ladders"] == []
        assert any(m.startswith("No time-series pair this run: the list of the account's "
                                "positions was cut short") for m in _messages(caplog))
        assert ("Not adding to held pairs this run: the list of the account's positions was "
                "cut short, so a held market may be missing from it") in _messages(caplog)

    @staticmethod
    def _lagging_listing(monkeypatch, *, stale_reads: int) -> tuple[list, list]:
        """
        Make the positions listing trail the sales: the first `stale_reads`
        reads after the start of the run still show what was held before.

        Returns:
            tuple[list, list]: Each listing read's tickers, and each wait main
                made before reading it again.
        """
        real_positions = main.get_held_positions
        reads: list = []
        sleeps: list = []

        def lagging(client, *, complete_out=None):
            positions = real_positions(client, complete_out=complete_out)
            reads.append(positions)
            if 1 < len(reads) <= 1 + stale_reads:
                return reads[0]
            return positions

        monkeypatch.setattr(main, "get_held_positions", lagging)
        monkeypatch.setattr(main, "time", SimpleNamespace(sleep=sleeps.append))
        return reads, sleeps

    def test_a_listing_that_trails_the_sales_is_read_again_before_the_balance(
            self, monkeypatch, caplog):
        # The first listing read after the sales still shows the pair (the
        # ledger trails a fill). It is read once more after a short wait, and
        # only then is the balance read, so Kalshi's value of the open
        # positions is read once the sales show
        exchange = _SellExchange(monkeypatch, held_rows=_SELL_ROWS, before=self._BEFORE,
                                 after=_AFTER_SALE_BALANCE)
        reads, sleeps = self._lagging_listing(monkeypatch, stale_reads=1)
        code, seen, _report = _run_selling(exchange, monkeypatch, caplog, dry_run=False,
                                           sell_at=0.80)
        assert code == EXIT_OK, _messages(caplog)[-5:]
        assert len(reads) == 3 and sleeps == [config.SALE_READ_BACK_RECHECK_SECONDS]
        assert ("The positions listing does not yet show this run's sales on SELL-EARLY, "
                "SELL-LATE; reading it again in 1 s") in _messages(caplog)
        orders = [i for i, e in enumerate(exchange.events) if e[0] == "order"]
        last_sale = max(i for i in orders if exchange.events[i][1]["reduce_only"])
        assert [e[0] for e in exchange.events[last_sale + 1:last_sale + 4]] == [
            "listing", "listing", "balance"]
        cash = _CASH_CENTS + _SELL_PROCEEDS_CENTS
        assert seen["enrich"] == [(cash, cash)]
        assert not [r for r in caplog.records if r.levelno >= logging.WARNING
                    and "is not used" in r.getMessage()]

    def test_a_listing_that_never_shows_the_sales_sizes_on_the_cash_alone(
            self, monkeypatch, caplog):
        # The listing still shows the sold pair after the wait, and Kalshi's
        # value of the open positions still counts it ($24.00, which the 60
        # contracts the stale listing shows could back): that value is not
        # used, so the buys are sized on the cash alone, never on the sold
        # pair counted twice (as cash and as a position)
        after = {**_AFTER_SALE_BALANCE, "portfolio_value": 2_400}
        exchange = _SellExchange(monkeypatch, held_rows=_SELL_ROWS, before=self._BEFORE,
                                 after=after)
        reads, sleeps = self._lagging_listing(monkeypatch, stale_reads=2)
        code, seen, _report = _run_selling(exchange, monkeypatch, caplog, dry_run=False,
                                           sell_at=0.80, rebalance=True)
        assert code == EXIT_OK, _messages(caplog)[-5:]
        assert len(reads) == 3 and len(sleeps) == 1
        warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert ("Kalshi's value of the open positions ($24.00) is not used: the list of the "
                "account's positions does not yet show this run's sales on SELL-EARLY, "
                "SELL-LATE, so the value may still count what was sold — sizing on cash "
                "alone ($10277.06) this run, as if no position were held") in warnings
        cash = _CASH_CENTS + _SELL_PROCEEDS_CENTS
        assert seen["enrich"] == [(cash, cash)] and seen["portfolio"] == [cash]
        assert ("After the sales: portfolio value $10277.06 = cash $10277.06 + open "
                "positions not used (counted as $0.00)") in _messages(caplog)
        # What the stale listing shows held stays held: its ladder stays
        # blocked, and nothing is added to
        [ladders] = seen["ladders"]
        assert ("event", "EVS-SELL-EARLY") in ladders
        for blocked, _markets, add_on_pairs in seen["ts"]:
            assert _SELL_TICKERS <= blocked and not add_on_pairs

    @staticmethod
    def _pauses(monkeypatch) -> tuple[list, list]:
        """
        Take no pauses: record main's, and the sale re-reads' (one second or
        more; the candle reads' short pauses go through the same time.sleep).
        """
        trader_sleeps: list = []
        main_sleeps: list = []
        monkeypatch.setattr(trader_mod.time, "sleep",
                            lambda s: trader_sleeps.append(s) if s >= 1 else None)
        monkeypatch.setattr(main, "time", SimpleNamespace(sleep=main_sleeps.append))
        return trader_sleeps, main_sleeps

    @pytest.mark.parametrize("shown_sold", [0, 10])
    def test_a_ledger_that_trails_past_the_first_re_read_still_sells_the_pair(
            self, monkeypatch, caplog, shown_sold):
        # SELL-EARLY's order fills all 30 but its reply is an error, and the
        # first two reads of its position after it show none, or only 10, of
        # them sold: the third read shows all 30, so SELL-LATE's order sells
        # 30 too and the pair is sold in full
        trader_sleeps, _main_sleeps = self._pauses(monkeypatch)
        exchange = _TrailingSellExchange(
            monkeypatch, ticker=_TICKER_SELL_EARLY, lag_reads=2, shown_sold=shown_sold,
            held_rows=_SELL_ROWS, before=self._BEFORE, after=_AFTER_SALE_BALANCE,
            fills_then_raises={_TICKER_SELL_EARLY}, main_pair=False)
        code, _seen, report = _run_selling(exchange, monkeypatch, caplog, dry_run=False,
                                           sell_at=0.80)
        assert code == EXIT_OK, _messages(caplog)[-5:]
        assert [r.status for r in report.sales] == ["sold"]
        sales, _buys = exchange.orders()
        assert [(b["ticker"], b["count"]) for b in sales] == [
            (_TICKER_SELL_EARLY, "30.00"), (_TICKER_SELL_LATE, "30.00")]
        assert exchange.ledger[_TICKER_SELL_EARLY] == 0 == exchange.ledger[_TICKER_SELL_LATE]
        assert trader_sleeps == list(config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS[:2])
        assert not [r for r in caplog.records if r.levelno >= logging.CRITICAL]

    @pytest.mark.parametrize("shown_sold, status, late_left, recorded", [
        # Every read shows nothing sold: nothing is sent on SELL-LATE
        (0, "not_sold", -30, "0"),
        # Every read shows 10 of the 30 sold: SELL-LATE sells 10
        (10, "partly_sold", -20, "10"),
    ])
    def test_a_sale_recorded_short_by_a_trailing_ledger_needs_a_person(
            self, monkeypatch, caplog, shown_sold, status, late_left, recorded):
        # The reads of SELL-EARLY's position trail its fill past every
        # re-read, so the run records fewer sold than really were and
        # SELL-LATE's order sells too few: the positions listing read back
        # after the sales shows SELL-EARLY sold out, so the sale is left for a
        # person (a CRITICAL, exit 20), and both its markets stay out of
        # every purchase
        trader_sleeps, main_sleeps = self._pauses(monkeypatch)
        after = {**_AFTER_SALE_BALANCE, "portfolio_value": 800}
        exchange = _TrailingSellExchange(
            monkeypatch, ticker=_TICKER_SELL_EARLY, lag_reads=10, shown_sold=shown_sold,
            held_rows=_SELL_ROWS, before=self._BEFORE, after=after,
            fills_then_raises={_TICKER_SELL_EARLY})
        code, seen, report = _run_selling(exchange, monkeypatch, caplog, dry_run=False,
                                          sell_at=0.80)
        assert code == EXIT_TRADES_NEED_ATTENTION
        assert exchange.ledger[_TICKER_SELL_EARLY] == 0
        assert exchange.ledger[_TICKER_SELL_LATE] == late_left
        assert trader_sleeps == list(config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS)
        # The listing is read back, and once more after the wait
        assert [e[0] for e in exchange.events].count("listing") == 3
        assert main_sleeps == [config.SALE_READ_BACK_RECHECK_SECONDS]
        criticals = [r.getMessage() for r in caplog.records if r.levelno == logging.CRITICAL]
        [short] = [m for m in criticals if m.startswith("SALE RECORDED SHORT")]
        assert (f"SELL-EARLY held 30 YES: this run recorded {recorded} sold, the account "
                f"now shows 0 left (30 sold)") in short
        # The run result and the trade log show it as a sale to check
        [record] = report.sales
        assert record.status == "manual_review"
        assert record.error.startswith("the account shows more sold than recorded: "
                                       "SELL-EARLY held 30 YES")
        [(_no_trades, _before, _after, [logged])] = [w for w in seen["log"] if w[3]]
        assert logged.status == "manual_review"
        row = reporter._sale_to_row(logged, datetime.now(UTC))
        assert row[16] == "check" and "the account shows more sold than recorded" in row[17]
        # Its markets stay out of every purchase, and the closing line says so
        assert len(seen["ts"]) == 1
        for blocked, markets, _pairs in seen["ts"]:
            assert _SELL_TICKERS <= blocked and not markets & _SELL_TICKERS
        _sales, buys = exchange.orders()
        assert not [b for b in buys if b["ticker"] in _SELL_TICKERS]
        assert report.message.endswith(
            " Sales that need a person to check: 1 (see the CRITICAL lines above).")
        # Before the check, the trader recorded what the account showed;
        # the check replaces it, in the error and in the CRITICAL
        assert "(this replaces what was recorded before the check: " in record.error
        assert "This replaces every earlier line about this sale" in short
        assert any(r.getMessage().startswith(
            {"not_sold": "Not sold '", "partly_sold": "Partly sold '"}[status])
            for r in caplog.records)

    def test_the_defaults_server_shows_a_sale_recorded_short(self, monkeypatch, caplog,
                                                             tmp_path):
        from kalshi_betting import defaults_server
        self._pauses(monkeypatch)
        exchange = _TrailingSellExchange(
            monkeypatch, ticker=_TICKER_SELL_EARLY, lag_reads=10, held_rows=_SELL_ROWS,
            before=self._BEFORE, after=_AFTER_SALE_BALANCE,
            fills_then_raises={_TICKER_SELL_EARLY})
        code, _seen, report = _run_selling(exchange, monkeypatch, caplog, dry_run=False,
                                           sell_at=0.80)
        assert code == EXIT_TRADES_NEED_ATTENTION
        reporter.write_run_report(tmp_path / defaults_server._RESULT_NAME, report, code)
        result = defaults_server._read_result(tmp_path)
        assert result.state == "ok"
        page = defaults_server._sales_html(
            result.record["sales"], result.record["cash_after_sales"], dry_run=False)
        assert "<td>check</td>" in page
        assert "the account shows more sold than recorded: SELL-EARLY held 30 YES" in page

    def test_a_part_fill_counted_from_the_account_is_checked_and_stands(
            self, monkeypatch, caplog):
        # SELL-EARLY's order really fills 10 of 30 and its reply is an error:
        # every read shows 10 sold, so SELL-LATE sells 10. The listing read
        # back (again after pauses of 1, 2 and 4 s, since the count came
        # from the account and was short) agrees, so the part-sale stands
        trader_sleeps, main_sleeps = self._pauses(monkeypatch)
        exchange = _SellExchange(monkeypatch, held_rows=_SELL_ROWS, before=self._BEFORE,
                                 after={**_AFTER_SALE_BALANCE, "portfolio_value": 1_600},
                                 fills={_TICKER_SELL_EARLY: 10},
                                 fills_then_raises={_TICKER_SELL_EARLY}, main_pair=False)
        code, _seen, report = _run_selling(exchange, monkeypatch, caplog, dry_run=False,
                                           sell_at=0.80)
        assert code == EXIT_OK
        assert [r.status for r in report.sales] == ["partly_sold"]
        assert exchange.ledger[_TICKER_SELL_EARLY] == 20
        assert exchange.ledger[_TICKER_SELL_LATE] == -20
        assert [e[0] for e in exchange.events].count("listing") == 5
        assert main_sleeps == list(config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS)
        for pause in ("1", "2", "4"):
            assert ("This run's sales on SELL-EARLY, SELL-LATE were counted from the "
                    "account's positions, which can trail a fill; reading the positions "
                    f"listing again in {pause} s to check them") in _messages(caplog)
        assert not [r for r in caplog.records if r.levelno >= logging.CRITICAL]
        # $16.00 is below the $24.00 kept at the start, so it is used
        assert ("After the sales: portfolio value $10293.06 = cash $10277.06 + open "
                "positions $16.00") in _messages(caplog)

    def test_a_sale_that_read_nothing_sold_from_the_account_still_reads_the_listing(
            self, monkeypatch, caplog):
        # The order is refused with an error and fills nothing: the account
        # reads nothing sold, and the run reads its positions back all the
        # same (the reading might have trailed a fill), again after pauses
        # of 1, 2 and 4 s; they show nothing sold, so nothing is flagged and
        # nothing more is sent
        _trader_sleeps, main_sleeps = self._pauses(monkeypatch)
        exchange = _SellExchange(monkeypatch, held_rows=_SELL_ROWS, before=self._BEFORE,
                                 raises={_TICKER_SELL_EARLY}, main_pair=False)
        code, _seen, report = _run_selling(exchange, monkeypatch, caplog, dry_run=False,
                                           sell_at=0.80)
        assert code == EXIT_OK
        assert [r.status for r in report.sales] == ["not_sold"]
        assert [e[0] for e in exchange.events].count("listing") == 5
        assert main_sleeps == list(config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS)
        assert [e[0] for e in exchange.events].count("balance") >= 2
        sales, _buys = exchange.orders()
        assert [b["ticker"] for b in sales] == [_TICKER_SELL_EARLY]
        assert not [r for r in caplog.records if r.levelno >= logging.CRITICAL]

    def _trailing_everywhere(self, monkeypatch, caplog, *, stale_reads: int):
        """
        Run a sale whose short count the account decided, with a listing that trails too.

        SELL-EARLY's order fills all 30 but its reply is an error, and every
        read of its own position trails the fill, so the run records nothing
        sold and sends nothing on SELL-LATE: 30 NO are really held alone. The
        positions listing trails as well, for `stale_reads` reads after the
        sales (each still shows what was held at the start).

        Returns:
            tuple: (exit code, run result, the exchange, each listing read,
                each of main's waits).
        """
        monkeypatch.setattr(trader_mod.time, "sleep", lambda s: None)
        exchange = _TrailingSellExchange(
            monkeypatch, ticker=_TICKER_SELL_EARLY, lag_reads=10, held_rows=_SELL_ROWS,
            before=self._BEFORE, after=_AFTER_SALE_BALANCE,
            fills_then_raises={_TICKER_SELL_EARLY}, main_pair=False)
        reads, sleeps = self._lagging_listing(monkeypatch, stale_reads=stale_reads)
        code, _seen, report = _run_selling(exchange, monkeypatch, caplog, dry_run=False,
                                           sell_at=0.80)
        assert exchange.ledger[_TICKER_SELL_EARLY] == 0
        assert exchange.ledger[_TICKER_SELL_LATE] == -30
        return code, report, exchange, reads, sleeps

    @pytest.mark.parametrize("stale_reads", [1, 2, 3])
    def test_a_listing_that_trails_an_account_decided_sale_is_read_on_the_longer_waits(
            self, monkeypatch, caplog, stale_reads):
        # The short count came from the account, so the listing is read again
        # after pauses of 1, 2 and 4 s; the first read after a pause that
        # shows SELL-EARLY sold out leaves the sale for a person (a CRITICAL,
        # exit 20), and the run reads no further
        code, report, _exchange, reads, sleeps = self._trailing_everywhere(
            monkeypatch, caplog, stale_reads=stale_reads)
        assert code == EXIT_TRADES_NEED_ATTENTION
        assert sleeps == list(config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS)[:stale_reads]
        assert len(reads) == 2 + stale_reads
        assert [r.status for r in report.sales] == ["manual_review"]
        criticals = [r.getMessage() for r in caplog.records if r.levelno == logging.CRITICAL]
        [short] = [m for m in criticals if m.startswith("SALE RECORDED SHORT")]
        assert ("SELL-EARLY held 30 YES: this run recorded 0 sold, the account now shows 0 "
                "left (30 sold)") in short

    def test_a_listing_still_trailing_after_the_last_pause_leaves_the_count_standing(
            self, monkeypatch, caplog):
        # The recorded residual (CLAUDE.md's live-selling paragraph): when the
        # listing still trails after the last pause, nothing the run can read
        # contradicts the short count, so the sale stands as not sold and the
        # run exits 0, although 30 NO are really held alone
        code, report, _exchange, reads, sleeps = self._trailing_everywhere(
            monkeypatch, caplog, stale_reads=4)
        assert code == EXIT_OK
        assert sleeps == list(config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS)
        assert len(reads) == 5
        assert [r.status for r in report.sales] == ["not_sold"]
        assert not [r for r in caplog.records if r.levelno >= logging.CRITICAL]

    def test_a_market_missing_from_a_listing_cut_short_is_not_read_as_sold(
            self, monkeypatch, caplog):
        # SELL-EARLY's order is refused (HTTP 500) and fills nothing, so the
        # account decides: nothing sold. Every listing read after the sales
        # stops early and leaves SELL-EARLY out, though all 30 are still held.
        # A market missing from a listing cut short may still be held, so the
        # run claims nothing about it: no CRITICAL, and the sale stands
        _trader_sleeps, main_sleeps = self._pauses(monkeypatch)
        exchange = _SellExchange(monkeypatch, held_rows=_SELL_ROWS, before=self._BEFORE,
                                 raises={_TICKER_SELL_EARLY}, main_pair=False)
        real_positions = main.get_held_positions
        reads: list = []

        def cut_short(client, *, complete_out=None):
            positions = real_positions(client, complete_out=complete_out)
            reads.append(positions)
            if len(reads) > 1:
                complete_out["complete"] = False
                positions = {t: p for t, p in positions.items() if t != _TICKER_SELL_EARLY}
            return positions

        monkeypatch.setattr(main, "get_held_positions", cut_short)
        code, _seen, report = _run_selling(exchange, monkeypatch, caplog, dry_run=False,
                                           sell_at=0.80)
        assert exchange.ledger[_TICKER_SELL_EARLY] == 30
        # A listing cut short buys no time-series pair either (SW-08)
        assert code == EXIT_TIME_SERIES_SKIPPED
        assert [r.status for r in report.sales] == ["not_sold"]
        assert not [r for r in caplog.records if r.levelno >= logging.CRITICAL]
        assert main_sleeps == list(config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS)
        # The value read with a listing cut short is not used, as at the start
        assert any(r.getMessage().startswith(
            "Kalshi's value of the open positions ($24.00) is not used: the list of the "
            "account's positions was cut short") for r in caplog.records)

    def test_a_second_order_recorded_short_replaces_the_extra_to_sell_by_hand(
            self, monkeypatch, caplog):
        # SELL-EARLY's order sells all 30 and its reply says so. SELL-LATE's
        # sells all 30 too, but its reply is an error and every read of its
        # position trails the fill, so the trader records the pair as uneven
        # and says to sell an extra 30 NO on SELL-LATE by hand. The listing
        # read back shows SELL-LATE sold out: the run's CRITICAL replaces that
        # instruction, since nothing extra is held
        self._pauses(monkeypatch)
        exchange = _TrailingSellExchange(
            monkeypatch, ticker=_TICKER_SELL_LATE, lag_reads=10, held_rows=_SELL_ROWS,
            before=self._BEFORE, after=_AFTER_SALE_BALANCE,
            fills_then_raises={_TICKER_SELL_LATE})
        code, _seen, report = _run_selling(exchange, monkeypatch, caplog, dry_run=False,
                                           sell_at=0.80)
        assert code == EXIT_TRADES_NEED_ATTENTION
        assert exchange.ledger[_TICKER_SELL_EARLY] == 0 == exchange.ledger[_TICKER_SELL_LATE]
        criticals = [r.getMessage() for r in caplog.records if r.levelno == logging.CRITICAL]
        [uneven] = [m for m in criticals if m.startswith("SALE LEFT A PAIR UNBALANCED")]
        assert "Sell the extra 30 NO contracts on SELL-LATE by hand" in uneven
        [short] = [m for m in criticals if m.startswith("SALE RECORDED SHORT")]
        assert ("SELL-LATE held 30 NO: this run recorded 0 sold, the account now shows 0 "
                "left (30 sold)") in short
        assert ("This replaces every earlier line about this sale, including any extra it "
                "said to sell by hand") in short
        [record] = report.sales
        assert record.status == "manual_review"
        assert ("(this replaces what was recorded before the check: sold 30 YES on "
                "SELL-EARLY but only 0 NO on SELL-LATE") in record.error

    def test_a_value_that_still_counts_a_sold_pair_is_not_used(self, monkeypatch, caplog):
        # The listing shows the sale, but Kalshi's value of the open positions
        # still reads $40.00, as it did before the sale (the 60 contracts
        # still held could back up to $60): selling should have lowered it,
        # so it may still count the sold pair, which the cash now holds as
        # proceeds. The buys are sized on the cash alone
        before = {**_LIVE_BALANCE_PAYLOAD, "portfolio_value": 4_000}
        after = {**_AFTER_SALE_BALANCE, "portfolio_value": 4_000}
        exchange = _SellExchange(monkeypatch, held_rows=_SELL_ROWS + _HELD_TS_PAIR,
                                 before=before, after=after, include_time_series=True)
        code, seen, _report = _run_selling(exchange, monkeypatch, caplog, dry_run=False,
                                           sell_at=0.80)
        assert code == EXIT_OK, _messages(caplog)[-5:]
        cash = _CASH_CENTS + _SELL_PROCEEDS_CENTS
        assert seen["enrich"] == [(cash, cash)]
        warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert ("Kalshi's value of the open positions ($40.00) is not used: this run's sales "
                "sold, or may have sold, contracts, yet it is not below the $40.00 it was "
                "before them, so it may still count what was sold — sizing on cash alone "
                "($10277.06) this run, as if no position were held") in warnings
        assert ("After the sales: portfolio value $10277.06 = cash $10277.06 + open "
                "positions not used (counted as $0.00)") in _messages(caplog)


@pytest.mark.usefixtures("pinned_config_toggles")
class TestLiveAndDryRunsAgree:
    """A dry run of an account sizes its buys and picks what it adds to as a
    live run of that account does after the same sales."""

    def test_a_pair_picked_for_sale_is_never_added_to(self, monkeypatch, caplog):
        # Live, the take-profit rule picks the pair but its first order fills
        # nothing (the book moved); a dry run simulates the sale. Neither
        # offers the pair as one to add to
        before = {**_LIVE_BALANCE_PAYLOAD, "portfolio_value": 2_400}
        key = frozenset(_SELL_TICKERS)
        live = _SellExchange(monkeypatch, held_rows=_SELL_ROWS, before=before,
                             fills={_TICKER_SELL_EARLY: 0})
        code, seen, report = _run_selling(live, monkeypatch, caplog, dry_run=False,
                                          sell_at=0.80, rebalance=True)
        assert code == EXIT_OK
        assert [r.status for r in report.sales] == ["not_sold"]
        assert "Held pairs picked for sale this run, not added to: 1" in _messages(caplog)
        dry = _SellExchange(monkeypatch, held_rows=_SELL_ROWS, before=before)
        code2, seen2, report2 = _run_selling(dry, monkeypatch, caplog, dry_run=True,
                                             sell_at=0.80, rebalance=True)
        assert code2 == EXIT_OK
        assert [r.status for r in report2.sales] == ["simulated"]
        assert "Held pairs picked for sale this run, not added to: 1" in _messages(caplog)
        for run in (seen, seen2):
            assert run["ts"]
            for blocked, markets, add_on_pairs in run["ts"]:
                assert key not in (add_on_pairs or {})
                assert _SELL_TICKERS <= blocked and not markets & _SELL_TICKERS

    def test_with_no_value_read_a_dry_run_sizes_as_the_live_run_does(self, monkeypatch,
                                                                      caplog):
        # No portfolio_value in the balance reply: the portfolio value is the
        # cash alone. A dry run adds the sale's estimated proceeds to the
        # cash, and the portfolio value grows with it (it is never below the
        # cash), exactly as the live run's cash read back after the sale
        no_value = {k: v for k, v in _LIVE_BALANCE_PAYLOAD.items() if k != "portfolio_value"}
        dry = _SellExchange(monkeypatch, held_rows=_SELL_ROWS, before=no_value)
        _code, seen, _report = _run_selling(dry, monkeypatch, caplog, dry_run=True,
                                            sell_at=0.80)
        # Copied now: the second run's spies wrap the first run's, which
        # would record the second run's calls here too
        dry_sized = (list(seen["enrich"]), list(seen["specs"]))
        live = _SellExchange(monkeypatch, held_rows=_SELL_ROWS, before=no_value,
                             after={k: v for k, v in _AFTER_SALE_BALANCE.items()
                                    if k != "portfolio_value"})
        _code2, seen2, _report2 = _run_selling(live, monkeypatch, caplog, dry_run=False,
                                               sell_at=0.80)
        cash = _CASH_CENTS + _SELL_PROCEEDS_CENTS
        assert dry_sized == (seen2["enrich"], seen2["specs"]) == ([(cash, cash)],
                                                                  [(cash, cash)])

    def test_a_trimmed_pair_stays_held_and_is_not_added_to_in_both(self, monkeypatch, caplog):
        # With no size cap, Kelly's own share sets the trim (31 of the 90 sold),
        # so the pair is not at its cap: only the trim rule keeps an add-on off
        # it, live and dry alike. (The main pair's own Kelly share, about 21%,
        # keeps its buy within shard 0's cash, so no cash is moved.)
        changes = {"rebalance": True, "size_cap": 1.0}
        ts = {_TICKER_TS_EARLY, _TICKER_TS_LATE}
        live = _trim_exchange(monkeypatch, held_rows=_HELD_TS_PAIR_90, before=_TS90_BEFORE,
                              after=_AFTER_TS90_TRIM_BALANCE, include_time_series=True)
        code, seen, report = _run_selling(live, monkeypatch, caplog, dry_run=False, **changes)
        # Copied now: the second run's spies wrap the first run's, which
        # would record the second run's calls here too
        live_seen = {key: list(value) for key, value in seen.items()}
        live_lines = _messages(caplog)
        assert code == EXIT_OK and [r.status for r in report.sales] == ["sold"]
        assert _sale_orders(live) == [
            (_TICKER_TS_EARLY, "ask", "31.00", "immediate_or_cancel"),
            (_TICKER_TS_LATE, "bid", "31.00", "immediate_or_cancel")]
        assert live.ledger[_TICKER_TS_EARLY] == 59 and live.ledger[_TICKER_TS_LATE] == -59
        dry = _trim_exchange(monkeypatch, held_rows=_HELD_TS_PAIR_90, before=_TS90_BEFORE,
                             include_time_series=True)
        code2, seen2, report2 = _run_selling(dry, monkeypatch, caplog, dry_run=True, **changes)
        assert code2 == EXIT_OK and [r.status for r in report2.sales] == ["simulated"]
        for lines, run in ((live_lines, live_seen), (_messages(caplog), seen2)):
            assert "Held pairs picked for a Kelly trim this run, not added to: 1" in lines
            assert not any(m.startswith("Held pairs already at their size cap") for m in lines)
            assert not any(m.startswith("Held pairs picked for sale this run") for m in lines)
            [ladders] = run["ladders"]
            assert {("event", "EVT-TS-EARLY"), ("event", "EVTB-TS-LATE")} <= ladders
            assert run["ts"]
            for blocked, markets, add_on_pairs in run["ts"]:
                assert not add_on_pairs
                assert ts <= blocked and not markets & ts


# ─── Trimming a held pair to its Kelly size (the Kelly trim) ──────────────────
#
# The account holds the sellable pair (YES SELL-EARLY, NO SELL-LATE, 30 each)
# and $60.00 of cash ($40.00 on shard 0, $20.00 on shard 1); Kalshi values the
# positions at $30.00, more than their bids ($29.10), so a trim is sized on
# $90.00. One contract pair sells for $0.935623 after the fee
# (0.55 + 0.42 - 0.07 x (0.55 x 0.45 + 0.42 x 0.58)) and pays with a chance of
# 99.25% (mid spread 0.01, k 0.75), so Kelly would keep 88% of the $90.00 and
# the 20% cap binds: $18.00 kept is 19 contract pairs, and 11 are sold. Both
# markets last traded ten days ago; the fills list reaches back thirty.
_TRIM_BEFORE = {
    "balance": 114, "balance_dollars": "60.0000",
    "balance_breakdown": [{"exchange_index": 0, "balance": "40.0000"},
                          {"exchange_index": 1, "balance": "20.0000"}],
    "portfolio_value": 3_000,
}
_TRIM_CASH_CENTS = 6_000
# What selling 11 of each returns after each market's fee, floored to the
# cent: 11 x 0.55 - $0.20 and 11 x 0.42 - $0.19
_TRIM_PROCEEDS_CENTS = 585 + 443
# The balance a live run reads back after the trim: the proceeds on shard 0,
# and Kalshi's value of the 38 contracts left
_AFTER_TRIM_BALANCE = {
    "balance": 114, "balance_dollars": "70.2800",
    "balance_breakdown": [{"exchange_index": 0, "balance": "50.2800"},
                          {"exchange_index": 1, "balance": "20.0000"}],
    "portfolio_value": 1_900,
}
# How the trim's sizing is logged: the cash, then the larger of Kalshi's
# value and the bids (30 x 0.55 + 30 x (1 - 0.58) = $29.10)
_TRIM_SIZED = ("Kelly trim sizes on $90.00 = cash $60.00 + open positions $30.00 "
               "(Kalshi's value $30.00; $29.10 at this run's bids)")
# Both held pairs (the sellable one and the time-series one, 30 each): Kalshi
# values the 120 contracts at $52.00, above their bids ($29.10 + 30 x 0.30 +
# 30 x 0.40 = $50.10), so a trim is sized on $112.00
_TWO_PAIRS_BEFORE = {**_TRIM_BEFORE, "portfolio_value": 5_200}
# The time-series pair, 90 contracts each, bought for $27.00 + $1.35 of fees
# and $36.00 + $1.50: with no size cap Kelly's own share binds its trim
# (32% of $123.00 at a chance of 77.5% and $0.6685 a pair), and 31 are sold
_HELD_TS_PAIR_90 = (
    {"ticker": _TICKER_TS_EARLY, "position_fp": "90.00",
     "market_exposure_dollars": "27.00", "fees_paid_dollars": "1.35"},
    {"ticker": _TICKER_TS_LATE, "position_fp": "-90.00",
     "market_exposure_dollars": "36.00", "fees_paid_dollars": "1.50"},
)
# Kalshi values the 180 contracts at what they fetch at the bids, $63.00
_TS90_BEFORE = {**_TRIM_BEFORE, "portfolio_value": 6_300}
# After 31 of each are sold: the proceeds (31 x 0.30 - $0.46 and 31 x 0.40 -
# $0.53) on shard 0, and the 59 contracts left of each valued at $41.30
_AFTER_TS90_TRIM_BALANCE = {
    "balance": 114, "balance_dollars": "80.7100",
    "balance_breakdown": [{"exchange_index": 0, "balance": "60.7100"},
                          {"exchange_index": 1, "balance": "20.0000"}],
    "portfolio_value": 4_130,
}

# A lone leg (the Kelly trim of a held market whose pair-mate paid out). The
# account holds NO on LONE-LATE alone: 100 contracts bought at 0.60 ($60.00 and
# $1.70 of fees). Its pair-mate, YES on the earlier rung LONE-PAID of the same
# event, settled "no" three days ago, so that YES paid $0. LONE-LATE's book is
# a YES bid of 0.10 and a NO bid of 0.88 (a YES ask of 0.12), so Kalshi values
# the 100 contracts at $88.00, and a trim is sized on $148.00 = $60.00 of cash
# + $88.00. By hand, at k 0.75:
#  - The paid-out market reads as its settlement price, a YES bid of 0 and a NO
#    bid of $1, so its midpoint is 0. LONE-LATE's is halfway between its YES ask
#    0.12 and its YES bid 0.10: 0.11. It pays with a chance of
#    1 - 0.75 x 0.11 = 91.75%.
#  - One contract sells for 0.88 less the fee 0.07 x 0.88 x 0.12 = $0.007392:
#    $0.872608. Kelly's hold share is (0.9175 - 0.872608) / (1 - 0.872608) =
#    35.2%.
#  - Under a 10% cap it may keep $14.80: 14.80 / 0.872608 = 16.96, so 16 stay
#    and 84 are sold. Selling 84 returns 84 x 0.88 = $73.92 less the fee
#    ceil(0.07 x 84 x 0.88 x 0.12) = $0.63, $73.29, or $0.8725 a contract, at
#    which 16 is still what it may keep (17 x 0.8725 = $14.83).
#  - With no size cap, Kelly's own share binds: 35.2% of $148.00 = $52.15
#    keeps 59 (52.15 / 0.872608 = 59.8), so 41 are sold: $36.08 less $0.31 is
#    $0.8724 a contract, at which 59 is still what it may keep (60 x 0.8724 =
#    $52.35).
# LONE-LATE last traded ten days ago, so its wait has passed.
_TICKER_LONE_PAID, _TICKER_LONE_LATE = "LONE-PAID", "LONE-LATE"
_LONE_ROWS = (
    {"ticker": _TICKER_LONE_LATE, "position_fp": "-100.00",
     "market_exposure_dollars": "60.00", "fees_paid_dollars": "1.70"},
)
_LONE_BEFORE = {**_TRIM_BEFORE, "portfolio_value": 8_800}
_LONE_BOOKS = {_TICKER_LONE_LATE: {"orderbook_fp": {"yes_dollars": [["0.10", "1000"]],
                                                    "no_dollars": [["0.88", "1000"]]}}}
_LONE_SIZED = ("Kelly trim sizes on $148.00 = cash $60.00 + open positions $88.00 "
               "(Kalshi's value $88.00; $88.00 at this run's bids)")
# What the 84 sold return after the fee, floored to the cent
_LONE_PROCEEDS_CENTS = 7_329
# The balance a live run reads back after selling 84: the proceeds on shard 0,
# and Kalshi's value of the 16 contracts left (16 x 0.88)
_AFTER_LONE_TRIM_BALANCE = {
    "balance": 114, "balance_dollars": "133.2900",
    "balance_breakdown": [{"exchange_index": 0, "balance": "113.2900"},
                          {"exchange_index": 1, "balance": "20.0000"}],
    "portfolio_value": 1_408,
}


def _trim_fills(*tickers: str, days_ago: float = 10, oldest_days_ago: float = 30) -> tuple:
    """
    The account's fills listing: each named market's last fill, and an older one.

    Args:
        *tickers (str): Markets that last traded `days_ago` days ago.
        days_ago (float): Keyword-only. How many days ago they traded.
        oldest_days_ago (float): Keyword-only. How many days ago the oldest
            fill listed was (on a market the account no longer holds).

    Returns:
        tuple: _fill_row records, the oldest first.
    """
    now = datetime.now(UTC)
    return ((_fill_row("OLD-MKT", now - timedelta(days=oldest_days_ago)),)
            + tuple(_fill_row(ticker, now - timedelta(days=days_ago)) for ticker in tickers))


def _trim_exchange(monkeypatch, *, held_rows: tuple = _SELL_ROWS, before: dict = _TRIM_BEFORE,
                   fill_rows: tuple | None = None, **kwargs) -> _SellExchange:
    """
    A _SellExchange for a Kelly trim, holding `held_rows` (the sellable pair by default).

    By default every held market last traded ten days ago, and the fills list
    reaches back thirty.

    Args:
        monkeypatch (pytest.MonkeyPatch): pytest's per-test patcher.
        held_rows (tuple): Keyword-only. The positions listing's rows.
        before (dict): Keyword-only. The first balance reply.
        fill_rows (tuple | None): Keyword-only. The fills listing; None is
            _trim_fills of every held market.
        **kwargs: _SellExchange's other arguments.

    Returns:
        _SellExchange: The exchange.
    """
    if fill_rows is None:
        fill_rows = _trim_fills(*(row["ticker"] for row in held_rows))
    return _SellExchange(monkeypatch, held_rows=held_rows, before=before,
                         fill_rows=fill_rows, **kwargs)


def _settlement_row(ticker: str, event_ticker: str, result: str, *, days_ago: float = 3,
                    count: str = "100.00", cost: str = "30.00", fees: str = "1.40") -> dict:
    """
    One settlement of the account, as the settlements listing sends it (cents for revenue).

    The account held `count` YES on the market (so it paid its count in dollars
    when the market settled "yes", and nothing when it settled "no").

    Args:
        ticker (str): The settled market.
        event_ticker (str): Its event.
        result (str): "yes" or "no".
        days_ago (float): Keyword-only. How many days ago it paid out.
        count (str): Keyword-only. The YES contracts held, as a fixed-point string.
        cost (str): Keyword-only. What they cost, in dollars.
        fees (str): Keyword-only. The fees paid on them, in dollars.

    Returns:
        dict: The settlement record.
    """
    settled = datetime.now(UTC) - timedelta(days=days_ago)
    return {"ticker": ticker, "event_ticker": event_ticker, "market_result": result,
            "yes_count_fp": count, "no_count_fp": "0.00",
            "yes_total_cost_dollars": cost, "no_total_cost_dollars": "0.000000",
            "fee_cost": fees, "revenue": int(Decimal(count) * 100) if result == "yes" else 0,
            "settled_time": settled.isoformat()}


def _lone_exchange(monkeypatch, *, partner_result: str = "no", **kwargs) -> _SellExchange:
    """
    A _SellExchange for the lone leg above: NO on LONE-LATE, its pair-mate paid out.

    The market list holds LONE-LATE (the Nov 6 rung of event EVL-LONE); the
    pair-mate LONE-PAID (the Nov 1 rung, a settled market the list no longer
    holds) is found among the settlements and looked up by ticker.

    Args:
        monkeypatch (pytest.MonkeyPatch): pytest's per-test patcher.
        partner_result (str): Keyword-only. How LONE-PAID settled: "no" (its YES
            paid $0, so LONE-LATE can still win) or "yes".
        **kwargs: _trim_exchange's other arguments (the balance replies, say).

    Returns:
        _SellExchange: The exchange.
    """
    def close(days: int) -> str:
        return (datetime.now(UTC) + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    late = _mk_market(_TICKER_LONE_LATE, "EVL-LONE", "Will L happen by November 6, 2026?",
                      "Outcome", "0.12", "0.90", price_level_structure="linear_cent",
                      close_time=close(35))
    paid = {**_mk_market(_TICKER_LONE_PAID, "EVL-LONE", "Will L happen by November 1, 2026?",
                         "Outcome", "0.00", "1.00", price_level_structure="linear_cent",
                         close_time=close(-3)), "status": "finalized"}
    settlement = _settlement_row(_TICKER_LONE_PAID, "EVL-LONE", partner_result)
    return _trim_exchange(
        monkeypatch, held_rows=_LONE_ROWS, before=kwargs.pop("before", _LONE_BEFORE),
        books=_LONE_BOOKS, more_events=(_ev("Lone Event", late),), settlements=(settlement,),
        lookups={_TICKER_LONE_PAID: (paid, "Lone Event")}, **kwargs)


def _sale_orders(exchange: _SellExchange) -> list:
    """Each sale order sent: (ticker, side, count, time in force), in order."""
    sales, _buys = exchange.orders()
    assert all(body["reduce_only"] for body in sales)
    return [(b["ticker"], b["side"], b["count"], b["time_in_force"]) for b in sales]


def _fills_reads(exchange: _SellExchange) -> int:
    """How many times the run read the account's fills listing."""
    return sum(1 for event in exchange.events if event[0] == "fills")


def _orders_reads(exchange: _SellExchange) -> list:
    """Each read of the orders resting on the account: its query, in order."""
    return [event[1] for event in exchange.events if event[0] == "orders"]


def _resting_order(ticker: str, count: str = "50.00", price: str = "0.5000") -> dict:
    """A hand-placed buy of `count` YES at `price` resting on the account, as
    /portfolio/orders lists it (Kalshi holds its cash: $25.00 by default)."""
    return {"order_id": f"HAND-{ticker}", "ticker": ticker, "side": "yes", "action": "buy",
            "status": "resting", "yes_price_dollars": price, "remaining_count_fp": count}


def _warning_lines(caplog) -> list:
    """Every WARNING line the run logged, as text."""
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]


def _trim_or_value_warnings(caplog) -> list:
    """The WARNING lines about a trim, or about the value a run sizes on."""
    return [line for line in _warning_lines(caplog)
            if "trim" in line.lower() or "value of the open positions" in line]


def _books_read(exchange: _SellExchange) -> set:
    """Every market whose order book the run read."""
    return {call.args[0] if call.args else call.kwargs.get("ticker") for call in
            exchange.client.get_market_orderbook_without_preload_content.call_args_list}


@pytest.mark.usefixtures("pinned_config_toggles")
class TestRunProdTrimsInADryRun:
    """A production dry run with rebalance on plans its Kelly trims, sends
    nothing, and sizes its buys as if the trims filled. A pair trimmed in part
    stays held: its ladder and markets stay blocked and it is not added to.
    Anything unreadable means no trim and one WARNING saying why; an account
    holding nothing trims nothing, silently."""

    def test_a_pair_past_its_share_is_trimmed_before_anything_is_bought(self, monkeypatch,
                                                                        caplog):
        exchange = _trim_exchange(monkeypatch)
        code, seen, report = _run_selling(exchange, monkeypatch, caplog, dry_run=True,
                                          rebalance=True)
        assert code == EXIT_OK
        messages = _messages(caplog)
        # Sized on the cash and the larger of Kalshi's value and the bids
        assert _TRIM_SIZED in messages
        [check] = [m for m in messages if m.startswith("Kelly trim check: ")]
        assert check.startswith("Kelly trim check: YES SELL-EARLY / NO SELL-LATE "
                                "(time-series), 30 each, last traded ")
        assert check.endswith("may keep 20.0% of $90.00 -> sell 11")
        assert "Pairs to trim this run: 1 of 1" in messages
        [would] = [m for m in messages if m.startswith("[DRY RUN] Would sell")]
        assert "11 YES contracts (of 30 held) on SELL-EARLY" in would
        assert "11 NO contracts (of 30 held) on SELL-LATE" in would
        assert _trim_or_value_warnings(caplog) == []
        # Asked once, with the cash and the positions value read at the start;
        # one fills read, no candles (no minimum price move), nothing sent
        [trims] = seen["plan_trims"]
        assert trims["settings"].rebalance is True
        assert (trims["cash_cents"], trims["positions_value_cents"], trims["skip"]) == (
            _TRIM_CASH_CENTS, 3_000, frozenset())
        # No model scorer out of model mode
        assert trims["model_score"] is None
        assert _fills_reads(exchange) == 1
        # The one fills read comes before the market fetch (it names the traded
        # markets the fetch keeps, and serves the planner); one resting-orders
        # read (none found) follows, the last of the trim's gates
        assert _orders_reads(exchange) == [{"status": "resting", "limit": 200}]
        assert ([e[0] for e in exchange.events].index("fills")
                < [e[0] for e in exchange.events].index("orders"))
        assert not [e for e in exchange.events if e[0] == "candles"]
        assert exchange.orders() == ([], [])
        # The buys are sized on the cash plus the trim's estimated proceeds,
        # and on the portfolio value as read
        cash = _TRIM_CASH_CENTS + _TRIM_PROCEEDS_CENTS
        assert seen["enrich"] == [(9_000, cash)] and seen["portfolio"] == [cash]
        assert seen["shards"] == [{0: 4_000 + _TRIM_PROCEEDS_CENTS, 1: 2_000}]
        assert "Dry run: sizing as if the sales filled — cash $70.28 (+$10.28)" in messages
        # The pair stays held, as a live run would read it back: its ladder
        # stays held and its markets stay out of the time-series finder
        [ladders] = seen["ladders"]
        assert {("event", "EVS-SELL-EARLY"), ("event", "EVS-SELL-LATE")} <= ladders
        for blocked, markets, _pairs in seen["ts"]:
            assert _SELL_TICKERS <= blocked and not markets & _SELL_TICKERS
        # On record before any trade: the run result and the trade log's sale row
        [record] = report.sales
        assert (record.status, record.kind, record.level) == (
            "simulated", config.SALE_KIND_KELLY_TRIM, None)
        assert [(leg.ticker, leg.held, leg.sold) for leg in record.legs] == [
            (_TICKER_SELL_EARLY, 30, 11), (_TICKER_SELL_LATE, 30, 11)]
        assert report.cash_after_sales == pytest.approx(70.28)
        assert report.submission_started is False
        (no_trades, _before, _after, [sale]), (trades, *_rest) = seen["log"]
        assert no_trades == []
        assert trades and not {r.spec.pair.market_a.ticker for r in trades} & _SELL_TICKERS
        row = reporter._sale_to_row(sale, datetime.now(UTC))
        assert row[16] == "simulated"
        assert row[17].startswith("[sale: YES A / NO B, Kelly trim: 11 of 30 contract pairs, ")

    def test_a_pair_trimmed_is_not_added_to(self, monkeypatch, caplog):
        # With no size cap, Kelly's own share sets the trim, so the pair is not at
        # its cap: it is left out as picked for a trim, its markets blocked
        exchange = _trim_exchange(monkeypatch, held_rows=_HELD_TS_PAIR_90,
                                  before=_TS90_BEFORE, include_time_series=True)
        code, seen, _report = _run_selling(exchange, monkeypatch, caplog, dry_run=True,
                                           rebalance=True, size_cap=1.0)
        assert code == EXIT_OK
        messages = _messages(caplog)
        [check] = [m for m in messages if m.startswith("Kelly trim check: ")]
        assert check.startswith("Kelly trim check: YES TS-EARLY / NO TS-LATE (time-series), "
                                "90 each, ")
        assert check.endswith("may keep 32.1% of $123.00 -> sell 31")
        assert "Held pairs picked for a Kelly trim this run, not added to: 1" in messages
        assert not any(m.startswith("Held pairs picked for sale this run") for m in messages)
        assert not any(m.startswith("Held pairs already at their size cap") for m in messages)
        ts = {_TICKER_TS_EARLY, _TICKER_TS_LATE}
        assert len(seen["ts"]) == 1
        for blocked, markets, add_on_pairs in seen["ts"]:
            assert not add_on_pairs
            assert ts <= blocked and not markets & ts

    def test_a_fill_three_days_ago_holds_the_trim_back(self, monkeypatch, caplog):
        exchange = _trim_exchange(monkeypatch, fill_rows=_trim_fills(
            _TICKER_SELL_EARLY, _TICKER_SELL_LATE, days_ago=3))
        code, seen, report = _run_selling(exchange, monkeypatch, caplog, dry_run=True,
                                          rebalance=True)
        assert code == EXIT_OK
        messages = _messages(caplog)
        [line] = [m for m in messages if m.startswith("Not trimming YES SELL-EARLY")]
        assert line.endswith("day(s) ago, and a trim waits until 7 day(s) have passed since "
                             "a pair's last trade")
        assert "Pairs to trim this run: 0 of 1" in messages
        # Held back before its books are read: nothing planned or sold, and the
        # buys are sized on the cash as read
        assert not _books_read(exchange) & _SELL_TICKERS
        assert report.sales == [] and [len(write[3]) for write in seen["log"]] == [0]
        assert seen["enrich"] == [(9_000, _TRIM_CASH_CENTS)]
        [ladders] = seen["ladders"]
        assert ("event", "EVS-SELL-EARLY") in ladders

    @pytest.mark.parametrize("before, why, expected_code", [
        ({k: v for k, v in _TRIM_BEFORE.items() if k != "portfolio_value"},
         "could not be read", EXIT_OK),
        # $70.00 is more than the 60 contracts held can be worth at $1 each,
        # which also stops every time-series pair (SW-08): exit 40
        ({**_TRIM_BEFORE, "portfolio_value": 7_000}, "was refused", EXIT_TIME_SERIES_SKIPPED),
        ({**_TRIM_BEFORE, "portfolio_value": 0}, "is $0.00", EXIT_OK),
    ], ids=["not read", "refused", "zero"])
    def test_a_value_that_leaves_the_positions_out_trims_nothing(self, monkeypatch, caplog,
                                                                 before, why, expected_code):
        # A trim grows as the value it is sized on shrinks, so no trim is
        # planned and the fills are not read
        exchange = _trim_exchange(monkeypatch, before=before)
        code, seen, report = _run_selling(exchange, monkeypatch, caplog, dry_run=True,
                                          rebalance=True)
        assert code == expected_code
        assert [w for w in _warning_lines(caplog) if w.startswith("Not trimming")] == [
            f"Not trimming this run: Kalshi's value of the open positions {why}, and a trim "
            "sized on a value that leaves them out would sell too much"]
        # Only the run's one fills read, before the market fetch
        assert seen["plan_trims"] == [] and _fills_reads(exchange) == 1
        # The resting orders are read only once every other gate has passed
        assert _orders_reads(exchange) == []
        assert report.sales == [] and exchange.orders() == ([], [])

    @pytest.mark.parametrize("breakdown, left_out", [
        # Shard 0's balance cannot be read: the read counts $20.00 of the $60.00
        # (with a WARNING of its own)
        ([{"exchange_index": 0, "balance": "forty"},
          {"exchange_index": 1, "balance": "20.0000"}], "shard 0: no readable balance"),
        # Its index cannot be read: the same $20.00, and only this line names it
        ([{"exchange_index": None, "balance": "40.0000"},
          {"exchange_index": 1, "balance": "20.0000"}],
         "entry 0 names no readable exchange_index"),
        # A repeated index: the earlier entry's $40.00 is left out
        ([{"exchange_index": 0, "balance": "40.0000"},
          {"exchange_index": 0, "balance": "20.0000"}],
         "shard 0: an earlier entry, replaced by a later one"),
    ], ids=["balance unreadable", "index unreadable", "index repeated"])
    @pytest.mark.parametrize("dry_run", [True, False], ids=["dry", "live"])
    def test_cash_on_a_shard_that_cannot_be_read_trims_nothing(self, monkeypatch, caplog,
                                                              breakdown, left_out, dry_run):
        # Sized on $50.00 instead of $90.00, the trim would sell 20 of the 30, not
        # 11, so no trim is planned and the fills are not read. The WARNING names
        # the entry left out
        # Nothing is bought (the main pair is left out), so a trim's orders
        # would be the run's only ones
        exchange = _trim_exchange(monkeypatch,
                                  before={**_TRIM_BEFORE, "balance_breakdown": breakdown},
                                  after=_AFTER_TRIM_BALANCE, main_pair=False)
        code, seen, report = _run_selling(exchange, monkeypatch, caplog, dry_run=dry_run,
                                          rebalance=True)
        assert code == EXIT_OK
        assert [w for w in _warning_lines(caplog) if w.startswith("Not trimming")] == [
            "Not trimming this run: the balance reply had a shard entry whose cash could not "
            f"be counted ({left_out}), so the cash may be short, and a trim sized on too "
            "little cash would sell too much"]
        # Only the run's one fills read, before the market fetch
        assert seen["plan_trims"] == [] and _fills_reads(exchange) == 1
        assert _orders_reads(exchange) == []
        assert report.sales == [] and exchange.orders() == ([], [])

    def test_several_shard_entries_left_out_are_named_by_the_first_and_a_count(
            self, monkeypatch, caplog):
        breakdown = [{"exchange_index": 0, "balance": "forty"}, "not-an-entry",
                     {"exchange_index": 1, "balance": "20.0000"}]
        exchange = _trim_exchange(monkeypatch,
                                  before={**_TRIM_BEFORE, "balance_breakdown": breakdown})
        code, seen, _report = _run_selling(exchange, monkeypatch, caplog, dry_run=True,
                                           rebalance=True)
        assert code == EXIT_OK
        assert [w for w in _warning_lines(caplog) if w.startswith("Not trimming")] == [
            "Not trimming this run: the balance reply had 2 shard entries whose cash could "
            "not be counted (shard 0: no readable balance, and 1 more), so the cash may be "
            "short, and a trim sized on too little cash would sell too much"]
        assert seen["plan_trims"] == [] and _orders_reads(exchange) == []

    @pytest.mark.parametrize("problem", ["unreadable", "too short", "empty"])
    def test_a_fills_list_that_cannot_rule_out_a_recent_trade_trims_nothing(
            self, monkeypatch, caplog, problem):
        if problem == "unreadable":
            exchange = _trim_exchange(monkeypatch, fills_unreadable=True)
            expected = ("Not trimming any held pair this run: the account's fills could not "
                        "be read, so when each pair last traded is not known")
        elif problem == "too short":
            # The oldest fill listed is three days old: a trade four days ago
            # might be missing from it
            exchange = _trim_exchange(monkeypatch, fill_rows=_trim_fills(
                _TICKER_SELL_EARLY, _TICKER_SELL_LATE, days_ago=3, oldest_days_ago=3))
            expected = "fewer than 7 day(s) ago, so a trade in the last 7 day(s) cannot be ruled out"
        else:
            exchange = _trim_exchange(monkeypatch, fill_rows=())
            expected = ("Not trimming any held pair this run: the account's fills list is "
                        "empty, so a trade in the last 7 day(s) cannot be ruled out")
        code, seen, report = _run_selling(exchange, monkeypatch, caplog, dry_run=True,
                                          rebalance=True)
        assert code == EXIT_OK
        [trimming] = [w for w in _warning_lines(caplog) if w.startswith("Not trimming")]
        assert trimming.startswith("Not trimming any held pair this run: the account's fills")
        assert trimming.endswith(expected)
        # Asked once, it read the fills once and no order book
        assert len(seen["plan_trims"]) == 1 and _fills_reads(exchange) == 1
        assert not _books_read(exchange) & _SELL_TICKERS
        assert report.sales == []

    def test_nothing_is_trimmed_when_a_held_market_cannot_be_identified(self, monkeypatch,
                                                                       caplog):
        exchange = _trim_exchange(
            monkeypatch, held_rows=_SELL_ROWS + ({"ticker": "GONE", "position_fp": "2.00"},))
        exchange.client.get_market_without_preload_content = MagicMock(
            return_value=_raw_json_response({"error": "not found"}, status=404,
                                            reason="Not Found"))
        code, seen, report = _run_selling(exchange, monkeypatch, caplog, dry_run=True,
                                          rebalance=True)
        assert code == EXIT_TIME_SERIES_SKIPPED
        warnings = _warning_lines(caplog)
        assert "Not trimming this run: a market the account holds could not be looked up" in warnings
        # No sell level: no word about selling
        assert not any(w.startswith("Not selling") for w in warnings)
        # Only the run's one fills read, before the market fetch
        assert seen["plan_trims"] == [] and _fills_reads(exchange) == 1
        assert _orders_reads(exchange) == []
        assert report.sales == []

    def test_nothing_is_trimmed_when_the_positions_listing_was_cut_short(self, monkeypatch,
                                                                        caplog):
        exchange = _trim_exchange(monkeypatch)
        real_positions = main.get_held_positions

        def cut_short(client, *, complete_out=None):
            positions = real_positions(client, complete_out=complete_out)
            complete_out["complete"] = False
            return positions

        monkeypatch.setattr(main, "get_held_positions", cut_short)
        code, seen, report = _run_selling(exchange, monkeypatch, caplog, dry_run=True,
                                          rebalance=True)
        # Nor is any time-series pair bought (SW-08), so the run exits 40
        assert code == EXIT_TIME_SERIES_SKIPPED
        assert seen["ts"] == []
        assert [w for w in _warning_lines(caplog) if w.startswith("Not trimming")] == [
            "Not trimming this run: the list of the account's positions was cut short"]
        # No fills read: nothing held, or the list was cut short
        assert seen["plan_trims"] == [] and _fills_reads(exchange) == 0
        assert _orders_reads(exchange) == []
        assert report.sales == []

    def test_with_a_sell_level_too_the_pair_sold_whole_is_not_trimmed(self, monkeypatch,
                                                                      caplog):
        # The sellable pair reaches its take-profit level and is sold whole; the
        # time-series pair, past its 10% cap of $112.00, has 14 of its 30 trimmed
        exchange = _trim_exchange(monkeypatch, held_rows=_SELL_ROWS + _HELD_TS_PAIR,
                                  before=_TWO_PAIRS_BEFORE, include_time_series=True)
        code, seen, report = _run_selling(exchange, monkeypatch, caplog, dry_run=True,
                                          sell_at=0.80, rebalance=True, size_cap=0.10)
        assert code == EXIT_OK
        messages = _messages(caplog)
        assert "Positions to sell this run: 1 of 2" in messages
        assert ("Not trimming YES SELL-EARLY / NO SELL-LATE: it is picked for a take-profit "
                "sale this run") in messages
        [check] = [m for m in messages if m.startswith("Kelly trim check: ")]
        assert check.startswith("Kelly trim check: YES TS-EARLY / NO TS-LATE ")
        assert check.endswith("may keep 10.0% of $112.00 -> sell 14")
        assert "Pairs to trim this run: 1 of 1" in messages
        [trims] = seen["plan_trims"]
        assert trims["skip"] == frozenset(_SELL_TICKERS)
        # The take-profit sale first, then the trim
        assert [(r.kind, [leg.sold for leg in r.legs], r.status) for r in report.sales] == [
            (config.SALE_KIND_TAKE_PROFIT, [30, 30], "simulated"),
            (config.SALE_KIND_KELLY_TRIM, [14, 14], "simulated")]
        would = [m for m in messages if m.startswith("[DRY RUN] Would sell")]
        assert len(would) == 2
        assert "30 YES contracts on SELL-EARLY" in would[0] and "(of" not in would[0]
        assert "14 YES contracts (of 30 held) on TS-EARLY" in would[1]
        # Both sales' estimated proceeds are in the cash the buys are sized on:
        # 14 x 0.30 - $0.21 and 14 x 0.40 - $0.24 for the trim
        cash = _TRIM_CASH_CENTS + _SELL_PROCEEDS_CENTS + 399 + 536
        assert seen["portfolio"] == [cash]
        # The pair sold whole frees its ladder; the pair trimmed keeps its own
        [ladders] = seen["ladders"]
        assert ("event", "EVS-SELL-EARLY") not in ladders
        assert ("event", "EVT-TS-EARLY") in ladders

    def test_a_lone_leg_past_its_cap_is_trimmed_before_anything_is_bought(self, monkeypatch,
                                                                         caplog):
        # NO on LONE-LATE alone, its pair-mate paid out $0: under a 10% cap 84 of its
        # 100 contracts are sold (worked out above _LONE_ROWS), the paid-out market
        # having no order to send
        exchange = _lone_exchange(monkeypatch)
        code, seen, report = _run_selling(exchange, monkeypatch, caplog, dry_run=True,
                                          rebalance=True, size_cap=0.10)
        assert code == EXIT_OK
        messages = _messages(caplog)
        assert _LONE_SIZED in messages
        [check] = [m for m in messages if m.startswith("Kelly trim check: ")]
        assert check.startswith("Kelly trim check: NO LONE-LATE (alone: YES LONE-PAID paid out "
                                "$0) (time-series), 100 contracts, last traded ")
        assert "pays 91.8%" in check and "$0.87 a contract at the best bids" in check
        assert check.endswith("may keep 10.0% of $148.00 -> sell 84")
        assert "Pairs to trim this run: 0 of 0" in messages
        assert "Lone legs to trim this run (partner paid out): 1 of 1" in messages
        [would] = [m for m in messages if m.startswith("[DRY RUN] Would sell")]
        assert "84 NO contracts (of 100 held) on LONE-LATE" in would
        assert _TICKER_LONE_PAID not in would
        assert _trim_or_value_warnings(caplog) == []
        # The partner was found among the settlements and looked up; only the held
        # market's order book was read, and nothing was sent
        exchange.client.get_settlements_without_preload_content.assert_called_once()
        assert [c.kwargs for c in
                exchange.client.get_market_without_preload_content.call_args_list] == [
            {"ticker": _TICKER_LONE_PAID}]
        assert _TICKER_LONE_LATE in _books_read(exchange)
        assert _TICKER_LONE_PAID not in _books_read(exchange)
        assert exchange.orders() == ([], [])
        # Sized on the cash and Kalshi's value, then the buys on the cash the sale frees:
        # $60.00 + $73.29
        [trims] = seen["plan_trims"]
        assert (trims["cash_cents"], trims["positions_value_cents"]) == (_TRIM_CASH_CENTS, 8_800)
        cash = _TRIM_CASH_CENTS + _LONE_PROCEEDS_CENTS
        assert seen["enrich"] == [(14_800, cash)] and seen["portfolio"] == [cash]
        assert "Dry run: sizing as if the sales filled — cash $133.29 (+$73.29)" in messages
        # The 100 are still held (a dry run takes out only what its sales empty): the
        # ladder stays held and the market stays out of the finder and of add-ons
        [ladders] = seen["ladders"]
        assert ("event", "EVL-LONE") in ladders
        for blocked, markets, add_on_pairs in seen["ts"]:
            assert _TICKER_LONE_LATE in blocked and _TICKER_LONE_LATE not in markets
            assert not add_on_pairs
        assert "Held pairs already at their size cap, not added to this run: 1" in messages
        # On record: one simulated trim whose only leg is the held market
        [record] = report.sales
        assert (record.status, record.kind, record.level) == (
            "simulated", config.SALE_KIND_KELLY_TRIM, None)
        assert [(leg.ticker, leg.held, leg.sold) for leg in record.legs] == [
            (_TICKER_LONE_LATE, 100, 84)]
        assert report.cash_after_sales == pytest.approx(133.29)
        (no_trades, _before, _after, [sale]), (trades, *_rest) = seen["log"]
        assert no_trades == [] and trades
        row = reporter._sale_to_row(sale, datetime.now(UTC))
        assert row[16] == "simulated"
        assert row[17].startswith("[sale: NO A / YES B, Kelly trim: 84 of 100 contracts, ")
        assert row[17].endswith("fees=$0.63] ")

    def test_a_lone_leg_trimmed_is_not_added_to(self, monkeypatch, caplog):
        # With no size cap, Kelly's own share sets the trim (41 of 100), so the leg is
        # not at its cap: it is left out as picked for a trim, its market blocked
        exchange = _lone_exchange(monkeypatch)
        code, seen, _report = _run_selling(exchange, monkeypatch, caplog, dry_run=True,
                                           rebalance=True, size_cap=1.0)
        assert code == EXIT_OK
        messages = _messages(caplog)
        [check] = [m for m in messages if m.startswith("Kelly trim check: ")]
        assert check.endswith("may keep 35.2% of $148.00 -> sell 41")
        [would] = [m for m in messages if m.startswith("[DRY RUN] Would sell")]
        assert "41 NO contracts (of 100 held) on LONE-LATE" in would
        assert "Held pairs picked for a Kelly trim this run, not added to: 1" in messages
        assert not any(m.startswith("Held pairs already at their size cap") for m in messages)
        assert len(seen["ts"]) == 1
        for blocked, markets, add_on_pairs in seen["ts"]:
            assert not add_on_pairs
            assert _TICKER_LONE_LATE in blocked and _TICKER_LONE_LATE not in markets

    def test_a_lone_leg_whose_partner_won_is_not_trimmed(self, monkeypatch, caplog):
        # LONE-PAID settled "yes": its YES paid out, so the event happened by Nov 1
        # and LONE-LATE's NO cannot win. No book is read and nothing is sold
        exchange = _lone_exchange(monkeypatch, partner_result="yes")
        code, seen, report = _run_selling(exchange, monkeypatch, caplog, dry_run=True,
                                          rebalance=True, size_cap=0.10)
        assert code == EXIT_OK
        messages = _messages(caplog)
        assert ("Not trimming NO LONE-LATE (alone on its ladder): its partner LONE-PAID paid "
                "out on its YES side, so this leg cannot win") in messages
        assert "Lone legs to trim this run (partner paid out): 0 of 1" in messages
        assert len(seen["plan_trims"]) == 1
        assert _TICKER_LONE_LATE not in _books_read(exchange)
        assert report.sales == [] and exchange.orders() == ([], [])
        assert not any(m.startswith("[DRY RUN] Would sell") for m in messages)

    def test_an_account_holding_nothing_trims_nothing_and_says_nothing(self, monkeypatch,
                                                                       caplog):
        exchange = _SellExchange(monkeypatch, held_rows=(),
                                 before={**_TRIM_BEFORE, "portfolio_value": 0},
                                 fill_rows=_trim_fills())
        code, seen, report = _run_selling(exchange, monkeypatch, caplog, dry_run=True,
                                          rebalance=True)
        assert code == EXIT_OK
        # No fills read: nothing held, or the list was cut short
        assert seen["plan_trims"] == [] and _fills_reads(exchange) == 0
        assert _orders_reads(exchange) == []
        assert report.sales == []
        assert not [m for m in _messages(caplog)
                    if "trim" in m.lower() and not m.startswith("Live settings:")]


@pytest.mark.usefixtures("pinned_config_toggles")
class TestRunProdTrimsLive:
    """A live production run with rebalance on sends each trim's reduce-only
    orders (two for a pair, one for a lone leg; they can only shrink a
    position), sized to the part sold, before any buy; then it reads its positions and balance again and
    sizes its buys on what is left. The pair stays held. A trim left uneven,
    or of unknown outcome, makes the run exit 20."""

    def test_a_trim_is_sent_before_every_buy_and_the_account_is_read_again(
            self, monkeypatch, caplog):
        exchange = _trim_exchange(monkeypatch, after=_AFTER_TRIM_BALANCE)
        code, seen, report = _run_selling(exchange, monkeypatch, caplog, dry_run=False,
                                          rebalance=True)
        assert code == EXIT_OK, _messages(caplog)[-5:]
        # Two reduce-only immediate-or-cancel orders for the 11 sold: the YES
        # by an ask, the NO closed by a YES bid
        assert _sale_orders(exchange) == [
            (_TICKER_SELL_EARLY, "ask", "11.00", "immediate_or_cancel"),
            (_TICKER_SELL_LATE, "bid", "11.00", "immediate_or_cancel")]
        assert exchange.ledger[_TICKER_SELL_EARLY] == 19
        assert exchange.ledger[_TICKER_SELL_LATE] == -19
        # One resting-orders read, which found none
        assert _orders_reads(exchange) == [{"status": "resting", "limit": 200}]
        # Every sale order before the first buy order, and between them the
        # positions listing and the balance read again
        _sales, buys = exchange.orders()
        assert buys, "the main pair should still be bought"
        orders = [i for i, e in enumerate(exchange.events) if e[0] == "order"]
        last_sale = max(i for i in orders if exchange.events[i][1]["reduce_only"])
        first_buy = min(i for i in orders if not exchange.events[i][1]["reduce_only"])
        assert last_sale < first_buy
        between = [e[0] for e in exchange.events[last_sale + 1:first_buy]]
        assert "balance" in between and "listing" in between
        # The buys are sized on the cash read back and Kalshi's value of what is left
        cash = _TRIM_CASH_CENTS + _TRIM_PROCEEDS_CENTS
        assert seen["enrich"] == [(cash + 1_900, cash)] and seen["portfolio"] == [cash]
        assert ("After the sales: portfolio value $89.28 = cash $70.28 + open positions "
                "$19.00") in _messages(caplog)
        # No WARNING about the trim or the value it is sized on
        assert _trim_or_value_warnings(caplog) == []
        # The 19 of each left are still held: the ladder stays held, and the
        # markets stay out of every purchase
        [ladders] = seen["ladders"]
        assert {("event", "EVS-SELL-EARLY"), ("event", "EVS-SELL-LATE")} <= ladders
        for blocked, markets, _pairs in seen["ts"]:
            assert _SELL_TICKERS <= blocked and not markets & _SELL_TICKERS
        assert not [b for b in buys if b["ticker"] in _SELL_TICKERS]
        # The trim is on record before any trade, and the run began sending orders
        assert report.submission_started is True
        [record] = report.sales
        assert (record.status, record.kind) == ("sold", config.SALE_KIND_KELLY_TRIM)
        assert report.cash_after_sales == pytest.approx(70.28)
        (no_trades, before, after, [sale]), (trades, *_rest) = seen["log"]
        assert no_trades == [] and trades and sale.status == "sold"
        assert (before, after) == (pytest.approx(60.0), pytest.approx(70.28))
        # Kalshi lists the trim's two fills beside the purchase's, as it lists every fill
        filled = [row["ticker"] for row in exchange.fill_rows]
        assert filled.count(_TICKER_SELL_EARLY) == filled.count(_TICKER_SELL_LATE) == 2

    def test_a_trims_only_run_writes_its_result(self, monkeypatch, caplog, tmp_path):
        # Nothing is bought (the main pair is left out), so the trim's orders
        # are the run's only ones
        exchange = _trim_exchange(monkeypatch, after=_AFTER_TRIM_BALANCE, main_pair=False)
        code, _seen, report = _run_selling(exchange, monkeypatch, caplog, dry_run=False,
                                           rebalance=True)
        assert code == EXIT_OK
        assert exchange.orders()[1] == [] and len(_sale_orders(exchange)) == 2
        path = tmp_path / "result.json"
        reporter.write_run_report(path, report, code)
        record = _read_result(path)
        assert record["submission_started"] is True
        assert record["cash_after_sales"] == pytest.approx(70.28)
        [sale] = record["sales"]
        assert (sale["kind"], sale["status"], sale["level"]) == (
            config.SALE_KIND_KELLY_TRIM, "sold", None)
        assert [(leg["ticker"], leg["held"], leg["sold"]) for leg in sale["legs"]] == [
            (_TICKER_SELL_EARLY, 30, 11), (_TICKER_SELL_LATE, 30, 11)]
        assert record["trades"] == []

    def test_a_lone_leg_sends_one_order_on_the_held_market_alone(self, monkeypatch, caplog):
        # NO on LONE-LATE alone, 84 of 100 sold (worked out above _LONE_ROWS): the NO is
        # closed by one reduce-only YES bid for the 84, and nothing is sent on the
        # paid-out pair-mate, which holds nothing to sell
        exchange = _lone_exchange(monkeypatch, after=_AFTER_LONE_TRIM_BALANCE)
        code, seen, report = _run_selling(exchange, monkeypatch, caplog, dry_run=False,
                                          rebalance=True, size_cap=0.10)
        assert code == EXIT_OK, _messages(caplog)[-5:]
        [sale], buys = exchange.orders()
        assert {key: sale[key] for key in ("ticker", "side", "count", "price", "time_in_force",
                                           "reduce_only")} == {
            "ticker": _TICKER_LONE_LATE, "side": "bid", "count": "84.00", "price": "0.1200",
            "time_in_force": "immediate_or_cancel", "reduce_only": True}
        assert _TICKER_LONE_PAID not in {body["ticker"] for body in (sale, *buys)}
        assert exchange.ledger[_TICKER_LONE_LATE] == -16
        # The sale comes before every buy, and the buys are sized on what the account
        # then holds: the proceeds in cash, and Kalshi's value of the 16 left
        assert buys, "the main pair should still be bought"
        orders = [i for i, e in enumerate(exchange.events) if e[0] == "order"]
        assert exchange.events[orders[0]][1]["reduce_only"] is True
        cash = _TRIM_CASH_CENTS + _LONE_PROCEEDS_CENTS
        assert seen["enrich"] == [(cash + 1_408, cash)] and seen["portfolio"] == [cash]
        assert ("After the sales: portfolio value $147.37 = cash $133.29 + open positions "
                "$14.08") in _messages(caplog)
        assert _trim_or_value_warnings(caplog) == []
        # The 16 left are still held: the ladder stays held, the market stays out of
        # every purchase and is not added to
        [ladders] = seen["ladders"]
        assert ("event", "EVL-LONE") in ladders
        for blocked, markets, add_on_pairs in seen["ts"]:
            assert _TICKER_LONE_LATE in blocked and _TICKER_LONE_LATE not in markets
            assert not add_on_pairs
        assert not [b for b in buys if b["ticker"] in (_TICKER_LONE_LATE, _TICKER_LONE_PAID)]
        # On record before any trade: a sold trim of the one held market
        assert report.submission_started is True
        [record] = report.sales
        assert (record.status, record.kind) == ("sold", config.SALE_KIND_KELLY_TRIM)
        assert [(leg.ticker, leg.held, leg.sold) for leg in record.legs] == [
            (_TICKER_LONE_LATE, 100, 84)]
        assert report.cash_after_sales == pytest.approx(133.29)

    @pytest.mark.parametrize("status, exchange_kwargs", [
        # SELL-LATE's order sells only 5 of the 11
        ("unbalanced", {"fills": {_TICKER_SELL_LATE: 5}}),
        # SELL-EARLY's order raises, and its position cannot be read after it
        ("manual_review", {"raises": {_TICKER_SELL_EARLY},
                           "unreadable_after": {_TICKER_SELL_EARLY: 1}}),
    ])
    def test_a_trim_left_for_a_person_exits_20_with_nothing_bought(
            self, monkeypatch, caplog, status, exchange_kwargs):
        exchange = _trim_exchange(monkeypatch, after=_AFTER_TRIM_BALANCE, main_pair=False,
                                  **exchange_kwargs)
        code, seen, report = _run_selling(exchange, monkeypatch, caplog, dry_run=False,
                                          rebalance=True)
        assert code == EXIT_TRADES_NEED_ATTENTION
        assert [r.status for r in report.sales] == [status]
        assert exchange.orders()[1] == []
        criticals = [r.getMessage() for r in caplog.records if r.levelno == logging.CRITICAL]
        if status == "unbalanced":
            [uneven] = [m for m in criticals if m.startswith("SALE LEFT A PAIR UNBALANCED")]
            # What each market holds is counted from the 30 held, not the 11 sold
            assert ("SELL-EARLY now holds 19 YES contracts and SELL-LATE holds 25 NO "
                    "contracts") in uneven
            assert "Sell the extra 6 NO contracts on SELL-LATE by hand" in uneven
        else:
            assert any(m.startswith("SALE OUTCOME UNKNOWN") for m in criticals)
            assert [b["ticker"] for b in exchange.orders()[0]] == [_TICKER_SELL_EARLY]
        # Both markets stay out of every purchase, and the closing line says why it exits 20
        for blocked, _markets, _pairs in seen["ts"]:
            assert _SELL_TICKERS <= blocked
        assert report.message.endswith(
            " Sales that need a person to check: 1 (see the CRITICAL lines above).")

    @pytest.mark.parametrize("value_after", [3_000, 3_001], ids=["equal", "a cent higher"])
    def test_a_value_that_did_not_fall_after_a_trim_sizes_the_buys_on_cash_alone(
            self, monkeypatch, caplog, value_after):
        # A known limit: the check that Kalshi's positions value fell after a
        # sale reads the whole account, so ordinary price moves can trip it
        # after a small trim. The trim still goes out; the buys are sized on
        # cash alone and nothing is added to
        exchange = _trim_exchange(
            monkeypatch, after={**_AFTER_TRIM_BALANCE, "portfolio_value": value_after})
        code, seen, _report = _run_selling(exchange, monkeypatch, caplog, dry_run=False,
                                           rebalance=True)
        assert code == EXIT_OK
        assert _sale_orders(exchange) == [
            (_TICKER_SELL_EARLY, "ask", "11.00", "immediate_or_cancel"),
            (_TICKER_SELL_LATE, "bid", "11.00", "immediate_or_cancel")]
        warnings = _warning_lines(caplog)
        assert (f"Kalshi's value of the open positions (${value_after / 100:.2f}) is not "
                "used: this run's sales sold, or may have sold, contracts, yet it is not below "
                "the $30.00 it was before them, so it may still count what was sold — sizing "
                "on cash alone ($70.28) this run, as if no position were held") in warnings
        assert ("After the sales: portfolio value $70.28 = cash $70.28 + open positions not "
                "used (counted as $0.00)") in _messages(caplog)
        cash = _TRIM_CASH_CENTS + _TRIM_PROCEEDS_CENTS
        assert seen["enrich"] == [(cash, cash)]
        assert ("Not adding to held pairs this run: Kalshi's value of the open positions was "
                "refused, so the portfolio value counts only the cash") in warnings

    def test_with_a_sell_level_too_the_take_profit_orders_go_first(self, monkeypatch, caplog):
        # The sellable pair is sold whole at its take-profit level, then 14 of
        # the time-series pair's 30 are trimmed, each pair's two orders together
        after = {"balance": 114, "balance_dollars": "97.4100",
                 "balance_breakdown": [{"exchange_index": 0, "balance": "77.4100"},
                                       {"exchange_index": 1, "balance": "20.0000"}],
                 "portfolio_value": 1_120}
        exchange = _trim_exchange(monkeypatch, held_rows=_SELL_ROWS + _HELD_TS_PAIR,
                                  before=_TWO_PAIRS_BEFORE, after=after,
                                  include_time_series=True)
        code, seen, report = _run_selling(exchange, monkeypatch, caplog, dry_run=False,
                                          sell_at=0.80, rebalance=True, size_cap=0.10)
        assert code == EXIT_OK, _messages(caplog)[-5:]
        assert _sale_orders(exchange) == [
            (_TICKER_SELL_EARLY, "ask", "30.00", "immediate_or_cancel"),
            (_TICKER_SELL_LATE, "bid", "30.00", "immediate_or_cancel"),
            (_TICKER_TS_EARLY, "ask", "14.00", "immediate_or_cancel"),
            (_TICKER_TS_LATE, "bid", "14.00", "immediate_or_cancel")]
        assert [(r.kind, r.status) for r in report.sales] == [
            (config.SALE_KIND_TAKE_PROFIT, "sold"), (config.SALE_KIND_KELLY_TRIM, "sold")]
        assert (exchange.ledger[_TICKER_SELL_EARLY], exchange.ledger[_TICKER_SELL_LATE]) == (0, 0)
        assert (exchange.ledger[_TICKER_TS_EARLY], exchange.ledger[_TICKER_TS_LATE]) == (16, -16)
        # The pair sold whole frees its ladder; the 16 of each left keep theirs
        [ladders] = seen["ladders"]
        assert ("event", "EVS-SELL-EARLY") not in ladders
        assert ("event", "EVT-TS-EARLY") in ladders

    @pytest.mark.parametrize("dry_run", [True, False], ids=["dry", "live"])
    def test_an_order_resting_on_the_account_trims_nothing(self, monkeypatch, caplog,
                                                           dry_run):
        # A hand-placed buy rests on another market, and Kalshi holds its $25.00
        # in neither the cash nor the positions value. Sized on $90.00, not the
        # $115.00 the account is worth, the trim would sell 11 of the 30, not 6,
        # so nothing is trimmed and the fills are never read
        assert config.kelly_trim_count(
            30, 115.0, 0.9925, 0.20, 0.935623, lambda n: n * 0.935623).sell == 6
        # Nothing is bought (the main pair is left out), so a trim's orders
        # would be the run's only ones
        exchange = _trim_exchange(monkeypatch, after=_AFTER_TRIM_BALANCE,
                                  resting_orders=(_resting_order("OTHER-MKT"),),
                                  main_pair=False)
        code, seen, report = _run_selling(exchange, monkeypatch, caplog, dry_run=dry_run,
                                          rebalance=True)
        assert code == EXIT_OK
        assert _sale_orders(exchange) == [] and exchange.orders() == ([], [])
        assert seen["plan_trims"] == [] and report.sales == []
        assert [w for w in _warning_lines(caplog) if w.startswith("Not trimming")] == [
            "Not trimming this run: 1 order(s) rest on the account, and the cash Kalshi "
            "holds for a resting order is in neither its balance nor its value of the open "
            "positions, so a trim sized on those would sell too much"]
        # Only the run's one fills read, before the market fetch
        assert _fills_reads(exchange) == 1
        assert _orders_reads(exchange) == [{"status": "resting", "limit": 200}]
        assert "Resting orders on the account: 1" in _messages(caplog)

    @pytest.mark.parametrize("unreadable", ["error", "not a list", "repeated cursor"])
    def test_resting_orders_that_cannot_be_read_trim_nothing(self, monkeypatch, caplog,
                                                             unreadable):
        # A server error is retried first, as every read-only GET is
        monkeypatch.setattr("kalshi_betting._http.time.sleep", lambda seconds: None)
        exchange = _trim_exchange(monkeypatch, after=_AFTER_TRIM_BALANCE,
                                  orders_unreadable=unreadable, main_pair=False)
        code, seen, report = _run_selling(exchange, monkeypatch, caplog, dry_run=False,
                                          rebalance=True)
        assert code == EXIT_OK
        assert exchange.orders() == ([], [])
        assert seen["plan_trims"] == [] and report.sales == []
        assert [w for w in _warning_lines(caplog) if w.startswith("Not trimming")] == [
            "Not trimming this run: the account's resting orders could not be read, and the "
            "cash Kalshi holds for a resting order is in neither its balance nor its value "
            "of the open positions, so a trim sized on those would sell too much"]
        # Only the run's one fills read, before the market fetch
        assert _fills_reads(exchange) == 1
        reads = _orders_reads(exchange)
        assert reads and all(read["status"] == "resting" for read in reads)


@pytest.mark.usefixtures("pinned_config_toggles")
class TestRunProdTrimsAfterAPriceMove:
    """--min-price-move CENTS holds back a pair's trim until its total price (the
    ask of the side held on each market, added) has moved that far, up or down,
    since its last fill. The sellable pair is up 13c and the time-series pair
    8c; under a 10% cap of $112.00 both have outgrown their share."""

    # Each market's hourly candles before the last fill: (YES ask, YES bid). A
    # NO ask is 1 minus the YES bid (SELL-LATE's NO stood at 0.38, TS-LATE's at 0.36)
    _CANDLES_THEN = {_TICKER_SELL_EARLY: ("0.50", "0.48"), _TICKER_SELL_LATE: ("0.64", "0.62"),
                     _TICKER_TS_EARLY: ("0.26", "0.24"), _TICKER_TS_LATE: ("0.66", "0.64")}

    def _run(self, monkeypatch, caplog, argv: list) -> tuple:
        """
        Run main() as a production dry run with --rebalance and a 10% cap.

        Args:
            monkeypatch (pytest.MonkeyPatch): pytest's per-test patcher.
            caplog (pytest.LogCaptureFixture): Captures the run's log.
            argv (list): The minimum price move's flags.

        Returns:
            tuple: (the exchange, seen, main's exit code); seen holds
                "plan_sales" (each call's settings), "plan_trims" (each call's
                keywords) and "log" (each trade-log write's sales).
        """
        exchange = _trim_exchange(monkeypatch, held_rows=_SELL_ROWS + _HELD_TS_PAIR,
                                  before=_TWO_PAIRS_BEFORE, include_time_series=True,
                                  candles=self._CANDLES_THEN)
        seen: dict = {"plan_sales": [], "plan_trims": [], "log": []}
        real_sales, real_trims = main.plan_sales, main.plan_trims

        def sales_spy(client_, *args, settings, now, fee_multipliers):
            seen["plan_sales"].append(settings)
            return real_sales(client_, *args, settings=settings, now=now,
                              fee_multipliers=fee_multipliers)

        def trims_spy(client_, *args, **kwargs):
            seen["plan_trims"].append(kwargs)
            return real_trims(client_, *args, **kwargs)

        def fake_log(results, before, after, *, run_note="", sales=()):
            seen["log"].append(list(sales))
            return pathlib.Path("/fake/trade_log.xlsx")

        with caplog.at_level(logging.INFO):
            ran = _main_with(monkeypatch, ["--mode", "prod", "--dry-run", "--rebalance",
                                           "--size-cap", "10", *argv],
                             _run_prod=main._run_prod, build_client=lambda mode: exchange.client,
                             plan_sales=sales_spy, plan_trims=trims_spy,
                             append_to_prod_log=fake_log)
        return exchange, seen, ran["code"]

    def test_only_the_pair_up_by_the_minimum_is_trimmed(self, monkeypatch, caplog):
        exchange, seen, code = self._run(monkeypatch, caplog, ["--min-price-move", "10"])
        assert code == EXIT_OK
        # The flag reached the trim planner through the run's one settings object
        [settings] = seen["plan_sales"]
        [trims] = seen["plan_trims"]
        assert trims["settings"] is settings
        assert (settings.rebalance, settings.min_price_move) == (True, 0.10)
        messages = _messages(caplog)
        [check] = [m for m in messages if m.startswith("Kelly trim check: ")]
        assert check.startswith("Kelly trim check: YES SELL-EARLY / NO SELL-LATE ")
        assert "price $0.88 then, $1.01 now (+13c, minimum 10c)" in check
        assert check.endswith("may keep 10.0% of $112.00 -> sell 19")
        assert ("Not trimming YES TS-EARLY / NO TS-LATE: its total price has not moved by the "
                "minimum since it last traded: price $0.62 then, $0.70 now (+8c, minimum "
                "10c)") in messages
        assert "Pairs to trim this run: 1 of 2" in messages
        [sales] = [written for written in seen["log"] if written]
        assert [(s.plan.legs[0].ticker, s.plan.count) for s in sales] == [
            (_TICKER_SELL_EARLY, 19)]
        # Each market's price then was read once, from its candles
        assert sorted(e[1] for e in exchange.events if e[0] == "candles") == sorted(
            [_TICKER_SELL_EARLY, _TICKER_SELL_LATE, _TICKER_TS_EARLY, _TICKER_TS_LATE])

    def test_with_no_minimum_both_pairs_are_trimmed(self, monkeypatch, caplog):
        exchange, seen, code = self._run(monkeypatch, caplog, ["--no-min-price-move"])
        assert code == EXIT_OK
        [settings] = seen["plan_sales"]
        assert seen["plan_trims"][0]["settings"] is settings
        assert settings.min_price_move is None
        [sales] = [written for written in seen["log"] if written]
        assert [(s.plan.legs[0].ticker, s.plan.count) for s in sales] == [
            (_TICKER_SELL_EARLY, 19), (_TICKER_TS_EARLY, 14)]
        # With no minimum no price history is read
        assert not [e for e in exchange.events if e[0] == "candles"]

    def test_in_model_mode_the_minimum_still_holds_a_trim_back(self, monkeypatch, caplog):
        # main() in model mode as a dry run, from --model: the sellable pair, up
        # 13c, is trimmed at the model's chance; the time-series pair, up 8c,
        # is held back by the minimum before its score is used
        pin = make_model_pin()
        stand_in = _ModelStandIn(held={
            frozenset(_SELL_TICKERS): config.ModelScore(p=0.5, row_quotes=_TRIM_ROW_QUOTES),
            frozenset((_TICKER_TS_EARLY, _TICKER_TS_LATE)): config.ModelScore(
                p=0.5, row_quotes=_TRIM_ROW_QUOTES)}, chance=_at_k(0.75))
        monkeypatch.setattr(main, "model_live", stand_in)
        exchange, seen, code = self._run(monkeypatch, caplog,
                                         ["--min-price-move", "10", "--model", _pin_json(pin)])
        assert code == EXIT_OK
        [trims] = seen["plan_trims"]
        assert (trims["settings"].model, trims["settings"].min_price_move) == (pin, 0.10)
        assert callable(trims["model_score"])
        messages = _messages(caplog)
        [check] = [m for m in messages if m.startswith("Kelly trim check: ")]
        assert check.startswith("Kelly trim check: YES SELL-EARLY / NO SELL-LATE ")
        assert "price $0.88 then, $1.01 now (+13c, minimum 10c)" in check
        assert "model XGBoost 1a2b3c4d: p 0.500 (k " in check
        assert ("Not trimming YES TS-EARLY / NO TS-LATE: its total price has not moved by the "
                "minimum since it last traded: price $0.62 then, $0.70 now (+8c, minimum "
                "10c)") in messages
        assert "Pairs to trim this run: 1 of 2" in messages
        # Both pairs were past their wait, so both were asked for a score
        assert sorted(map(sorted, stand_in.held_asked)) == sorted(
            [sorted(_SELL_TICKERS), sorted((_TICKER_TS_EARLY, _TICKER_TS_LATE))])
        assert exchange.orders() == ([], [])


class _Clock:
    """
    Stands in for main's datetime class: now() reads a moment a test sets.

    Attributes:
        moment (datetime): The time now() answers, with its zone.
    """

    def __init__(self, moment: datetime):
        """Start the clock at `moment`."""
        self.moment = moment

    def now(self, tz=None) -> datetime:
        """The moment, in `tz` when one is given."""
        return self.moment if tz is None else self.moment.astimezone(tz)


@pytest.mark.usefixtures("pinned_config_toggles")
class TestRunProdTrimsOnAnyDay:
    """The wait before a Kelly trim counts calendar days, on the bot's own clock,
    since the pair's last fill by anyone. It reads no schedule, so it holds
    however often the bot runs. Each run here is a live run on one account,
    with the exchange's clock and main's moving together."""

    _ZONE = config.SCHEDULED_RUN.zone()

    @staticmethod
    def _at(monkeypatch, exchange: _SellExchange, moment: datetime) -> None:
        """Set main's clock and the exchange's to `moment`."""
        monkeypatch.setattr(main, "datetime", _Clock(moment))
        exchange.now = moment

    def test_a_run_on_each_of_the_eight_days_after_a_purchase(self, monkeypatch, caplog):
        # Bought on Tuesday 2026-10-06 at 10:00; a run at 09:00 on each of the
        # next eight days. Nothing is bought (the main pair is left out), so a
        # day's only orders are a trim's
        bought = datetime(2026, 10, 6, 10, tzinfo=self._ZONE)
        exchange = _trim_exchange(monkeypatch, main_pair=False, fill_rows=(
            _fill_row("OLD-MKT", bought - timedelta(days=30)),
            _fill_row(_TICKER_SELL_EARLY, bought), _fill_row(_TICKER_SELL_LATE, bought)))
        sent: dict = {}
        lines: dict = {}
        for day in range(1, 9):
            self._at(monkeypatch, exchange, datetime(2026, 10, 6 + day, 9, tzinfo=self._ZONE))
            done = len(exchange.orders()[0])
            code, _seen, _report = _run_selling(exchange, monkeypatch, caplog, dry_run=False,
                                                rebalance=True)
            assert code == EXIT_OK, (day, _messages(caplog)[-5:])
            sent[day] = [(b["ticker"], b["count"]) for b in exchange.orders()[0][done:]]
            lines[day] = _messages(caplog)
        # Days 1 to 6: left alone. Day 7, the next Tuesday: trimmed. Day 8: the
        # trim on day 7 is the pair's last trade, so it waits again
        assert sent == {**{day: [] for day in range(1, 7)},
                        7: [(_TICKER_SELL_EARLY, "11.00"), (_TICKER_SELL_LATE, "11.00")],
                        8: []}
        for day in range(1, 7):
            assert (f"Not trimming YES SELL-EARLY / NO SELL-LATE: it last traded 2026-10-06, "
                    f"{day} day(s) ago, and a trim waits until 7 day(s) have passed since a "
                    "pair's last trade") in lines[day]
        assert any(m.startswith("Kelly trim check: YES SELL-EARLY / NO SELL-LATE (time-series), "
                                "30 each, last traded 2026-10-06, 7 day(s) ago, ")
                   and m.endswith("-> sell 11") for m in lines[7])
        assert ("Not trimming YES SELL-EARLY / NO SELL-LATE: it last traded 2026-10-13, 1 "
                "day(s) ago, and a trim waits until 7 day(s) have passed since a pair's last "
                "trade") in lines[8]
        assert exchange.ledger[_TICKER_SELL_EARLY] == 19

    def test_a_purchase_holds_back_the_trim_of_a_run_an_hour_later(self, monkeypatch, caplog):
        # A live run buys the main pair. A run an hour later, under a cap the
        # pair has outgrown, does not trim it (the purchase's own fills are its
        # last trade); a run a week later does. A trim needs bids on both
        # sides of both books, which the main pair's books carry
        bought = datetime(2026, 10, 6, 9, tzinfo=self._ZONE)
        exchange = _SellExchange(monkeypatch, held_rows=(),
                                 before={**_TRIM_BEFORE, "portfolio_value": 0},
                                 fill_rows=(_fill_row("OLD-MKT", bought - timedelta(days=30)),))
        main_pair = {_TICKER_MAIN_EARLY, _TICKER_MAIN_LATE}
        self._at(monkeypatch, exchange, bought)
        code, seen, _report = _run_selling(exchange, monkeypatch, caplog, dry_run=False,
                                           rebalance=True)
        assert code == EXIT_OK
        # Nothing was held, so nothing was looked at for a trim
        assert seen["plan_trims"] == []
        # YES bought on the earlier market and NO on the later one, equal counts
        held = int(exchange.ledger[_TICKER_MAIN_EARLY])
        assert held > 0 and exchange.ledger[_TICKER_MAIN_LATE] == -held
        # Kalshi values the pair at its bids on the market list: 0.10 for the
        # YES on MAIN-EARLY and 0.45 for the NO on MAIN-LATE
        exchange.set_balance({**_TRIM_BEFORE, "portfolio_value": 55 * held})
        for moment, trims in ((bought + timedelta(hours=1), False),
                              (bought + timedelta(days=7), True)):
            self._at(monkeypatch, exchange, moment)
            done = len(exchange.orders()[0])
            code, seen, _report = _run_selling(exchange, monkeypatch, caplog, dry_run=False,
                                               rebalance=True, size_cap=0.10)
            assert code == EXIT_OK, _messages(caplog)[-5:]
            assert len(seen["plan_trims"]) == 1
            sales = exchange.orders()[0][done:]
            if trims:
                assert {b["ticker"] for b in sales} == main_pair and len(sales) == 2
                assert sales[0]["count"] == sales[1]["count"]
            else:
                assert sales == []
                [line] = [m for m in _messages(caplog)
                          if m.startswith("Not trimming") and "MAIN-EARLY" in m]
                assert line.endswith("it last traded 2026-10-06, 0 day(s) ago, and a trim "
                                     "waits until 7 day(s) have passed since a pair's last "
                                     "trade")


@pytest.mark.usefixtures("pinned_config_toggles")
class TestRunProdRebalanceUntil:
    """--rebalance-min-days-to-maturity (the "Rebalance until" setting) holds back
    a trim, and an add-on, for a position whose later market closes in fewer
    than that many days, counted in whole UTC calendar days from today. It is
    asked first, before the wait, the price move or any order book, and a
    position held back logs why. The run's clock is pinned to 2026-11-21 12:00
    UTC, so the sellable pair (its later market closes 2026-11-26) has 5 days
    left and the time-series pair (its later market closes 2026-12-11) has 20."""

    # Noon, 20 days before the time-series pair's later market closes (_CLOSE_LATE)
    _MOMENT = datetime.fromisoformat(_CLOSE_LATE) - timedelta(days=20) + timedelta(hours=12)
    # The sellable pair's markets close 3 and 5 days after the moment's date
    _SELL_CLOSES = ((_MOMENT.replace(hour=0) + timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    (_MOMENT.replace(hour=0) + timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%SZ"))
    _NEAR = ("Not trimming YES SELL-EARLY / NO SELL-LATE: its later market closes in 5 "
             "day(s), and rebalancing stops {days} day(s) before maturity")

    def _run(self, monkeypatch, caplog, argv: list, sell_closes: tuple | None = None) -> tuple:
        """
        Run main() as a production dry run with --rebalance, a 10% cap and a pinned clock.

        Both pairs are held, rested (last traded ten days before the pinned
        moment) and past their share, so each is trimmed unless held back.

        Args:
            monkeypatch (pytest.MonkeyPatch): pytest's per-test patcher.
            caplog (pytest.LogCaptureFixture): Captures the run's log.
            argv (list): The rebalance-until flags.
            sell_closes (tuple | None): The sellable pair's two close times;
                None closes them 3 and 5 days after the moment's date.

        Returns:
            tuple: (the exchange, seen, main's exit code); seen holds
                "plan_trims" (each call's keywords) and "log" (each trade-log
                write's sales).
        """
        monkeypatch.setattr(main, "datetime", _Clock(self._MOMENT))
        held = (_TICKER_SELL_EARLY, _TICKER_SELL_LATE, _TICKER_TS_EARLY, _TICKER_TS_LATE)
        fills = (_fill_row("OLD-MKT", self._MOMENT - timedelta(days=30)),) + tuple(
            _fill_row(ticker, self._MOMENT - timedelta(days=10)) for ticker in held)
        exchange = _trim_exchange(monkeypatch, held_rows=_SELL_ROWS + _HELD_TS_PAIR,
                                  before=_TWO_PAIRS_BEFORE, include_time_series=True,
                                  fill_rows=fills,
                                  sell_closes=sell_closes or self._SELL_CLOSES)
        seen: dict = {"plan_trims": [], "log": []}
        real_trims = main.plan_trims

        def trims_spy(client_, *args, **kwargs):
            seen["plan_trims"].append(kwargs)
            return real_trims(client_, *args, **kwargs)

        def fake_log(results, before, after, *, run_note="", sales=()):
            seen["log"].append(list(sales))
            return pathlib.Path("/fake/trade_log.xlsx")

        with caplog.at_level(logging.INFO):
            ran = _main_with(monkeypatch, ["--mode", "prod", "--dry-run", "--rebalance",
                                           "--size-cap", "10", *argv],
                             _run_prod=main._run_prod, build_client=lambda mode: exchange.client,
                             plan_trims=trims_spy, append_to_prod_log=fake_log)
        return exchange, seen, ran["code"]

    @staticmethod
    def _trimmed(seen: dict) -> list:
        """Each pair trimmed: (its first market, contract pairs sold), in order."""
        [sales] = [written for written in seen["log"] if written]
        return [(s.plan.legs[0].ticker, s.plan.count) for s in sales]

    @staticmethod
    def _settings_line(caplog) -> str:
        """The run's "Live settings:" line."""
        [line] = [m for m in _messages(caplog) if m.startswith("Live settings:")]
        return line

    def test_seven_days_holds_back_the_pair_closing_in_five_and_trims_the_one_in_twenty(
            self, monkeypatch, caplog):
        exchange, seen, code = self._run(monkeypatch, caplog,
                                         ["--rebalance-min-days-to-maturity", "7"])
        assert code == EXIT_OK
        # The flag reached the trim planner through the run's one settings object
        [trims] = seen["plan_trims"]
        assert (trims["settings"].rebalance, trims["settings"].rebalance_min_days_to_maturity,
                trims["now"]) == (True, 7, self._MOMENT)
        messages = _messages(caplog)
        assert self._NEAR.format(days=7) in messages
        [check] = [m for m in messages if m.startswith("Kelly trim check: ")]
        assert check.startswith("Kelly trim check: YES TS-EARLY / NO TS-LATE (time-series), ")
        # Two pairs were considered; the one held back is not among those trimmed
        assert "Pairs to trim this run: 1 of 2" in messages
        assert self._trimmed(seen) == [(_TICKER_TS_EARLY, 14)]
        # The pair held back is asked nothing: its order books are never read
        assert not _books_read(exchange) & _SELL_TICKERS
        # The setting is on the run's "Live settings:" line, marked as departing
        # from the saved defaults (which rebalance until maturity)
        assert ("rebalance until 7 days before maturity (default: maturity)"
                in self._settings_line(caplog))

    @pytest.mark.parametrize("argv, until", [
        ([], "rebalance until maturity"),
        (["--no-rebalance-min-days-to-maturity"], "rebalance until maturity"),
        (["--rebalance-min-days-to-maturity", "0"], "rebalance until maturity"),
        (["--rebalance-min-days-to-maturity", "1"],
         "rebalance until 1 day before maturity (default: maturity)"),
    ], ids=["saved maturity", "cleared by flag", "0", "1 day"])
    def test_at_maturity_or_one_day_both_pairs_are_trimmed(self, monkeypatch, caplog, argv,
                                                           until):
        # 5 days left clears a 1-day minimum, and no minimum asks nothing
        exchange, seen, code = self._run(monkeypatch, caplog, argv)
        assert code == EXIT_OK
        messages = _messages(caplog)
        assert not any("rebalancing stops" in m for m in messages)
        assert "Pairs to trim this run: 2 of 2" in messages
        assert self._trimmed(seen) == [(_TICKER_SELL_EARLY, 19), (_TICKER_TS_EARLY, 14)]
        line = self._settings_line(caplog)
        assert until in line
        if "(default:" not in until:
            assert "rebalance until maturity (default" not in line


    @pytest.mark.parametrize("left, held_back", [(7, False), (6, True)],
                             ids=["7 days left", "6 days left"])
    def test_seven_days_left_still_rebalances_and_six_does_not(self, monkeypatch, caplog,
                                                               left, held_back):
        # The sellable pair's later market closes `left` whole UTC days after today
        day = self._MOMENT.replace(hour=0)
        closes = tuple((day + timedelta(days=n)).strftime("%Y-%m-%dT%H:%M:%SZ")
                       for n in (3, left))
        _, seen, code = self._run(monkeypatch, caplog,
                                  ["--rebalance-min-days-to-maturity", "7"], closes)
        assert code == EXIT_OK
        near = (f"Not trimming YES SELL-EARLY / NO SELL-LATE: its later market closes in "
                f"{left} day(s), and rebalancing stops 7 day(s) before maturity")
        assert (near in _messages(caplog)) is held_back
        trimmed = [(_TICKER_TS_EARLY, 14)]
        if not held_back:
            trimmed.insert(0, (_TICKER_SELL_EARLY, 19))
        assert self._trimmed(seen) == trimmed


# A fourth and fifth deadline of the TS-EARLY / TS-LATE question, in events of
# their own (each on a series of its own, as every rung of the question is):
# TS-MID by December 6 (_TS_MID_MARKET above) and TS-LAST by
# December 16. Neither is held, and together they form a pair on the held
# TS pair's ladder, which the finder's held-ladder guard refuses
_TICKER_TS_LAST = "TS-LAST"
_TS_LAST_MARKET = _mk_market(
    _TICKER_TS_LAST, "EVTD-TS-LAST", "Will Z happen by December 16, 2026?", "Outcome",
    "0.70", "0.30", price_level_structure="linear_cent", close_time="2026-12-16T00:00:00Z",
)


@pytest.mark.usefixtures("pinned_config_toggles")
class TestRunProdSkipClosing:
    """"Skip if closing within" (LiveSettings.buy_min_days_to_close) in whole
    runs. A pair is bought, and a held pair or lone leg added to, only when
    both its markets close at least that many 24-hour spans after the moment
    the run reads the markets; exactly that many passes. Sales and trims are
    never held back, and a held pair with a market closing too soon reads
    nothing for an add-on. Off, a market closing tomorrow is bought as
    before. main's clock is pinned in every run here, each moment set against
    the fixture markets' fixed closes, so no test reads today's date."""

    # The main pair's earlier market (MAIN-EARLY), the TS pair's (TS-EARLY) and
    # the tick, shard and held pairs' close at _CLOSE, 2026-12-01 00:00 UTC
    _EARLY_CLOSE = datetime.fromisoformat(_CLOSE)
    # 3.5 days before that: the TS pair's earlier market closes too soon for a
    # 7-day minimum, its later one (2026-12-11) and TS-MID (2026-12-06) do not
    _NEAR = _EARLY_CLOSE - timedelta(days=4) + timedelta(hours=12)

    @staticmethod
    def _freeze(monkeypatch, moment: datetime) -> None:
        """Pin main's clock to `moment`."""
        monkeypatch.setattr(main, "datetime", _Clock(moment))

    @staticmethod
    def _fills(moment: datetime, *tickers: str) -> tuple:
        """
        The fills listing: each named market last traded ten days before `moment`.

        Args:
            moment (datetime): The run's pinned moment.
            *tickers (str): The markets that traded.

        Returns:
            tuple: _fill_row records; the oldest, on a market no longer held,
                thirty days before `moment`, so the list reaches back past the wait.
        """
        return ((_fill_row("OLD-MKT", moment - timedelta(days=30)),)
                + tuple(_fill_row(ticker, moment - timedelta(days=10)) for ticker in tickers))

    @staticmethod
    def _run(monkeypatch, caplog, client, mode: str, **changes) -> tuple:
        """
        Run one mode (a production dry run, or a dev run) with these settings.

        Args:
            monkeypatch (pytest.MonkeyPatch): pytest's per-test patcher.
            caplog (pytest.LogCaptureFixture): Captures the run's log.
            client: The live-shape client.
            mode (str): "prod" or "dev".
            **changes: LiveSettings fields replaced in the pinned config's toggles.

        Returns:
            tuple: (exit code, the market tickers each time-series finder call
                read, and the tickers of each trade's markets A and B, in the
                order the run traded or simulated them).
        """
        searched: list = []
        real_ts = main.find_time_series_pairs

        def ts_spy(*args, **kwargs):
            # (client, blocked tickers, markets) in prod; markets by keyword in dev
            markets = kwargs["markets"] if "markets" in kwargs else args[2]
            searched.append([m.ticker for m in markets])
            return real_ts(*args, **kwargs)

        captured: dict = {"results": []}

        def fake_log(results, balance_before, balance_after, *, run_note="", sales=()):
            if not sales:
                captured["results"] = results
            return pathlib.Path("/fake/trade_log.xlsx")

        def fake_simulation(results, candidates, balance_cents):
            captured["results"] = results
            return pathlib.Path("/fake/dev_sim.xlsx")

        monkeypatch.setattr(main, "find_time_series_pairs", ts_spy)
        monkeypatch.setattr(main, "append_to_prod_log", fake_log)
        monkeypatch.setattr(main, "write_dev_simulation", fake_simulation)
        reference = live_settings()
        settings = dataclasses.replace(reference, **changes)
        caplog.clear()
        with caplog.at_level(logging.INFO):
            if mode == "prod":
                code = main._run_prod(client, _args(dry_run=True), settings, reference)
            else:
                code = main._run_dev(
                    client, SimpleNamespace(sandbox_balance=1000.0, max_horizon_days=None),
                    settings, reference)
        traded = [(r.spec.pair.market_a.ticker, r.spec.pair.market_b.ticker)
                  for r in captured["results"]]
        return code, searched, traded

    @staticmethod
    def _filter_lines(caplog) -> list:
        """The run's "Skip if closing within" filter lines."""
        return [m for m in _messages(caplog) if m.startswith("Skip if closing within")]

    @staticmethod
    def _no_pairs_line(caplog) -> str:
        """The run's one "No qualifying pairs found" line."""
        [line] = [m for m in _messages(caplog) if m.startswith("No qualifying pairs found")]
        return line

    @pytest.mark.parametrize("mode", ["prod", "dev"])
    @pytest.mark.parametrize("days_left, bought", [(7, True), (6, False)],
                             ids=["7 days", "6 days"])
    def test_a_pair_closing_in_six_days_is_not_bought_and_one_in_seven_is(
            self, monkeypatch, caplog, mode, days_left, bought):
        # The main pair's earlier market closes exactly 7, or 6, days after the moment
        moment = self._EARLY_CLOSE - timedelta(days=days_left)
        self._freeze(monkeypatch, moment)
        client = _live_shape_client(monkeypatch, balance_payload=_LIVE_BALANCE_PAYLOAD)
        code, searched, traded = self._run(monkeypatch, caplog, client, mode,
                                           buy_min_days_to_close=7)
        assert code == EXIT_OK
        main_pair = (_TICKER_MAIN_EARLY, _TICKER_MAIN_LATE)
        assert (main_pair in traded) is bought
        # The cutoff is the moment plus 7 x 24 hours. A production run reads the
        # filter after HELD-A, which the account holds, is dropped; a dev run
        # holds nothing
        total = 7 if mode == "prod" else 8
        cutoff = (moment + timedelta(days=7)).isoformat(timespec="seconds")
        # 6 days before, only the four markets closing on 2026-12-11 are kept;
        # the market fetch already left out the rest (they close too soon), so
        # the filter sees only those four
        kept = total if bought else 4
        total = total if bought else kept
        assert self._filter_lines(caplog) == [
            f"Skip if closing within 7 days: kept {kept} of {total} markets closing on or "
            f"after {cutoff} (0 with no readable close)"]
        [markets] = searched
        if bought:
            assert _TICKER_MAIN_EARLY in markets
            assert "No qualifying pairs found" not in caplog.text
        else:
            # Every market closing on 2026-12-01 is left out of the finder's list,
            # so the run ends on its no-pairs line, naming the rule
            assert not {_TICKER_MAIN_EARLY, _TICKER_TICK_A, _TICKER_SHARD_A,
                        _TICKER_HELD_A} & set(markets)
            assert _TICKER_MAIN_LATE in markets
            assert traded == []
            line = self._no_pairs_line(caplog)
            assert " — and both markets closing at least 7 days after this run)." in line
            assert ("in sandbox" in line) is (mode == "dev")
        # The rule is on the run's "Live settings:" line, marked as departing
        [line] = [m for m in _messages(caplog) if m.startswith("Live settings:")]
        assert "skip if closing within 7 days (config: off)" in line

    @pytest.mark.parametrize("mode", ["prod", "dev"])
    def test_off_a_market_closing_tomorrow_is_bought(self, monkeypatch, caplog, mode):
        # The main pair's earlier market closes a day after the moment. With the
        # setting off nothing is held back and no filter line is logged; at 3
        # days, the shortest choice, the same pair is not bought
        self._freeze(monkeypatch, self._EARLY_CLOSE - timedelta(days=1))
        main_pair = (_TICKER_MAIN_EARLY, _TICKER_MAIN_LATE)
        for days, bought in ((None, True), (3, False)):
            client = _live_shape_client(monkeypatch, balance_payload=_LIVE_BALANCE_PAYLOAD)
            code, searched, traded = self._run(monkeypatch, caplog, client, mode,
                                               buy_min_days_to_close=days)
            assert code == EXIT_OK
            assert (main_pair in traded) is bought, days
            assert (_TICKER_MAIN_EARLY in searched[0]) is bought, days
            assert bool(self._filter_lines(caplog)) is (days is not None)
            [line] = [m for m in _messages(caplog) if m.startswith("Live settings:")]
            assert ("skip if closing within off" in line) is (days is None)

    def test_off_a_live_run_sends_the_orders_of_a_pair_closing_tomorrow(self, monkeypatch,
                                                                        caplog):
        # A live (not dry-run) production run with the setting off, as the
        # pinned config.py's toggles have it: the main pair, whose earlier
        # market closes a day after the moment, is sent
        self._freeze(monkeypatch, self._EARLY_CLOSE - timedelta(days=1))
        code, results, sent, _positions = TestRunProdAddsToHeldPairsLive._run(
            monkeypatch, caplog, add_on=False, held=None)
        assert code == EXIT_OK
        assert {_TICKER_MAIN_EARLY, _TICKER_MAIN_LATE} <= {b["ticker"] for b in sent}
        assert any(r.spec.pair.market_a.ticker == _TICKER_MAIN_EARLY
                   and r.status == "executed" for r in results)
        assert not self._filter_lines(caplog)
        assert "skip if closing within off" in caplog.text

    def test_an_add_on_near_close_reads_nothing_while_the_sale_goes_out(self, monkeypatch,
                                                                       caplog):
        """
        A live run with a sell level, rebalancing and a 7-day minimum, 3.5
        days before the held TS pair's earlier market closes. The sellable
        pair, whose markets close 2 and 3 days after the moment, is sold all
        the same: the rule never holds back a sale. The TS pair is not added
        to, and nothing is read for it: no fills list (the add-on wait's only
        read here, since Kalshi values the positions at $0 and no trim is
        planned), no candles of its markets, and the add-on planner is handed
        nothing. Its markets stay blocked. With the setting off, the same run
        reads the fills and adds to the pair.
        """
        moment = self._NEAR
        held = _SELL_ROWS + _HELD_TS_PAIR
        sell_closes = tuple((moment + timedelta(days=d)).strftime("%Y-%m-%dT%H:%M:%SZ")
                            for d in (2, 3))
        ts_key = frozenset((_TICKER_TS_EARLY, _TICKER_TS_LATE))
        real_add_ons = main.plan_add_ons
        # What each run handed the add-on planner
        handed: list = []

        def add_ons_spy(client_, pairs, by_ticker, **kwargs):
            handed.append(dict(pairs))
            return real_add_ons(client_, pairs, by_ticker, **kwargs)

        monkeypatch.setattr(main, "plan_add_ons", add_ons_spy)
        for days in (7, None):
            self._freeze(monkeypatch, moment)
            exchange = _SellExchange(
                monkeypatch, held_rows=held, before={**_LIVE_BALANCE_PAYLOAD, "portfolio_value": 0},
                after=_AFTER_SALE_BALANCE, include_time_series=True, sell_closes=sell_closes,
                fill_rows=self._fills(moment, *(row["ticker"] for row in held)))
            exchange.now = moment
            handed.clear()
            code, seen, report = _run_selling(exchange, monkeypatch, caplog, dry_run=False,
                                              sell_at=0.80, rebalance=True,
                                              buy_min_days_to_close=days)
            assert code == EXIT_OK, _messages(caplog)[-5:]
            messages = _messages(caplog)
            sales, buys = exchange.orders()
            # The take-profit sale goes out either way, though its markets close within 7 days
            assert [(b["ticker"], b["count"]) for b in sales] == [
                (_TICKER_SELL_EARLY, "30.00"), (_TICKER_SELL_LATE, "30.00")]
            assert [r.status for r in report.sales] == ["sold"]
            fills_read = [e for e in exchange.events if e[0] == "fills"]
            [(_blocked, markets, add_on_pairs)] = seen["ts"]
            if days == 7:
                assert ("Not adding to 1 held pair(s) and 0 lone leg(s) this run: a held "
                        "market of each closes within 7 days, or its close cannot be read "
                        "(\"Skip if closing within\")") in messages
                assert handed == [{}] and add_on_pairs == {}
                # Only the run's one fills read, before the market fetch
                assert len(fills_read) == 1
                assert not any(m.startswith("Add-on check:") for m in messages)
                # Only the sold pair's candles were read, for the take-profit checks
                assert {e[1] for e in exchange.events if e[0] == "candles"} == _SELL_TICKERS
                # The TS pair's markets stay out of the finder, and nothing is bought:
                # every market left closes on 2026-12-01, too soon
                assert not markets & set(ts_key)
                assert buys == []
            else:
                # Control: off, the add-on planner is handed the pair and reads the
                # fills for its wait, and the pair is added to
                assert set(handed[0]) == {ts_key} and set(add_on_pairs) == {ts_key}
                assert fills_read
                assert any(m.startswith("Add-on check: YES TS-EARLY / NO TS-LATE")
                           for m in messages)
                assert {_TICKER_TS_EARLY, _TICKER_TS_LATE} <= {b["ticker"] for b in buys}
                assert not any(m.startswith("Not adding to 1 held pair(s)") for m in messages)

    def test_a_trim_still_goes_out_for_pairs_closing_within_the_days(self, monkeypatch,
                                                                     caplog):
        # TestRunProdRebalanceUntil's run (a production dry run through main(),
        # rebalancing at a 10% cap), with a 14-day minimum set by its flag: the
        # sellable pair, whose markets close 2.5 and 4.5 days after the moment
        # (3 and 5 days after its date), and the TS pair (9.5 days) are both
        # trimmed as without it, while nothing closing within 14 days is bought
        until = TestRunProdRebalanceUntil()
        _exchange, seen, code = until._run(monkeypatch, caplog,
                                           ["--buy-min-days-to-close", "14"])
        assert code == EXIT_OK
        messages = _messages(caplog)
        assert "Pairs to trim this run: 2 of 2" in messages
        assert until._trimmed(seen) == [(_TICKER_SELL_EARLY, 19), (_TICKER_TS_EARLY, 14)]
        assert any(m.startswith("Skip if closing within 14 days: kept ") for m in messages)
        assert self._no_pairs_line(caplog).endswith(
            " — and both markets closing at least 14 days after this run).")
        assert ("skip if closing within 14 days (default: off)"
                in until._settings_line(caplog))

    def test_a_held_pair_held_back_frees_no_new_pair_on_its_later_market(self, monkeypatch,
                                                                         caplog):
        """
        The account holds the TS pair (YES TS-EARLY, NO TS-LATE) on a ladder
        that also lists TS-MID (2026-12-06) and TS-LAST (2026-12-16), neither
        held. 3.5 days before TS-EARLY closes, under a 7-day minimum, the pair
        is not added to, so TS-EARLY and TS-LATE both stay blocked: no
        candidate pair is formed on TS-LATE, and the finder's held-ladder
        guard refuses the one pair the ladder's other rungs form (TS-MID /
        TS-LAST). With the setting off, the held pair is added to and the
        guard still refuses every other pair on the ladder.
        """
        moment = self._NEAR
        ladder = {_TICKER_TS_EARLY, _TICKER_TS_MID, _TICKER_TS_LATE, _TICKER_TS_LAST}
        adds = TestRunProdAddsToHeldPairs()
        real_filter = main._filter_by_category
        # The time-series finder's candidates, as the category/tag filter gets them
        formed: list = []

        def filter_spy(pairs, settings_, listing_client, **kwargs):
            formed.extend((p.market_a.ticker, p.market_b.ticker) for p in pairs)
            return real_filter(pairs, settings_, listing_client, **kwargs)

        monkeypatch.setattr(main, "_filter_by_category", filter_spy)
        for days in (7, None):
            self._freeze(monkeypatch, moment)
            client = adds._client(
                monkeypatch, extra_events=(_ev("TS Event", _TS_MID_MARKET),
                                           _ev("TS Event", _TS_LAST_MARKET)),
                fill_rows=self._fills(moment, _TICKER_HELD_A, _TICKER_TS_EARLY,
                                      _TICKER_TS_LATE))
            formed.clear()
            caplog.clear()
            results, seen = adds._dry_run(client, monkeypatch, caplog, add_on=True,
                                          buy_min_days_to_close=days)
            [(blocked, markets)] = seen["blocked"]
            refused = ("Time-series candidates refused because one of their markets is on a "
                       "ladder we already hold (counted before every other check): ")
            if days == 7:
                assert seen["ts"] == [{}]
                assert {_TICKER_TS_EARLY, _TICKER_TS_LATE} <= blocked
                assert not markets & {_TICKER_TS_EARLY, _TICKER_TS_LATE}
                assert {_TICKER_TS_MID, _TICKER_TS_LAST} <= markets
                # No candidate on the ladder, TS-LATE's included, reaches the
                # filter, and the guard refused TS-MID / TS-LAST
                assert not [pair for pair in formed if set(pair) & ladder]
                assert f"{refused}1" in _messages(caplog)
                assert results == []
            else:
                key = frozenset((_TICKER_TS_EARLY, _TICKER_TS_LATE))
                assert [set(pairs) for pairs in seen["ts"]] == [{key}]
                # The one candidate formed on the ladder is the add-on itself
                assert [pair for pair in formed if set(pair) & ladder] == [
                    (_TICKER_TS_EARLY, _TICKER_TS_LATE)]
                assert any(m.startswith(refused) for m in _messages(caplog))
                assert ((_TICKER_TS_EARLY, _TICKER_TS_LATE)
                        in {(r.spec.pair.market_a.ticker, r.spec.pair.market_b.ticker)
                            for r in results})

    def test_a_lone_legs_new_partner_closing_too_soon_is_not_bought(self, monkeypatch,
                                                                    caplog):
        """
        NO is held on the Dec 20 rung alone (its Dec 13 partner paid out). 6
        days before the Dec 13 rung closes, under a 7-day minimum, the lone
        leg itself passes (it closes in 13 days) and is handed to the finder,
        but its new partner, the Dec 13 rung, is left out of the finder's list,
        so no pair is bought beside it; Dec 20 / Dec 27 would buy YES on Dec
        20, against the held side, so none is. With the setting off, the run
        buys YES on Dec 13 beside the held NO on Dec 20.
        """
        l13, l20, l27 = _LADDER_TICKERS
        moment = datetime(2026, 12, 7, tzinfo=UTC)
        lone = ({"ticker": l20, "position_fp": "-30.00",
                 "market_exposure_dollars": "18.00", "fees_paid_dollars": "0.50"},)
        books = {**_ORDERBOOK_PAYLOADS, **_LADDER_BOOKS}
        real_ts = main.find_time_series_pairs
        # What each run handed the finder (its add-on keys and market tickers),
        # and the trades it simulated
        handed: list = []
        captured: dict = {}

        def ts_spy(*args, add_on_pairs=None, **kwargs):
            handed.append((set(add_on_pairs), {m.ticker for m in args[2]}))
            return real_ts(*args, add_on_pairs=add_on_pairs, **kwargs)

        def fake_log(results, balance_before, balance_after, *, run_note="", sales=()):
            if not sales:
                captured["results"] = results
            return pathlib.Path("/fake/trade_log.xlsx")

        monkeypatch.setattr(main, "find_time_series_pairs", ts_spy)
        monkeypatch.setattr(main, "append_to_prod_log", fake_log)
        for days in (7, None):
            self._freeze(monkeypatch, moment)
            client = _live_shape_client(
                monkeypatch, balance_payload={**_LIVE_BALANCE_PAYLOAD, "portfolio_value": 1_800},
                include_held_position=False, extra_events=_LADDER_EVENTS, main_pair=False,
                held_rows=lone, fill_rows=self._fills(moment, l20))
            client.get_market_orderbook_without_preload_content = MagicMock(
                side_effect=lambda ticker: _raw_json_response(books.get(
                    ticker, {"orderbook_fp": {"yes_dollars": [], "no_dollars": []}})))
            # A run that trims reads the settlements for a lone leg's paid-out
            # partner; there is none, so the lone leg is not trimmed
            client.get_settlements_without_preload_content = MagicMock(
                return_value=_raw_json_response({"settlements": [], "cursor": None}))
            handed.clear()
            captured["results"] = []
            reference = live_settings()
            settings = dataclasses.replace(reference, rebalance=True,
                                           buy_min_days_to_close=days)
            caplog.clear()
            with caplog.at_level(logging.INFO):
                code = main._run_prod(client, _args(dry_run=True), settings, reference)
            assert code == EXIT_OK
            [(add_on_keys, markets)] = handed
            # The lone leg passes the add-on step either way: its own market closes in 13 days
            assert add_on_keys == {frozenset((l20,))}
            traded = {(r.spec.pair.market_a.ticker, r.spec.pair.market_b.ticker)
                      for r in captured["results"]}
            if days == 7:
                assert l13 not in markets and {l20, l27} <= markets
                assert traded == set()
                assert not any(m.startswith("Not adding to") and "lone leg" in m
                               for m in _messages(caplog))
            else:
                assert l13 in markets
                assert traded == {(l13, l20)}

    # The add-on step's line for a held pair or lone leg it takes out
    _NOT_ADDING = ("Not adding to {pairs} held pair(s) and {lone} lone leg(s) this run: a held "
                   "market of each closes within 7 days, or its close cannot be read "
                   "(\"Skip if closing within\")")

    @classmethod
    def _add_on_step_runs(cls, monkeypatch, caplog, make_client, moment: datetime) -> dict:
        """
        Run a production dry run with rebalancing on, under a 7-day minimum and then off.

        Each run gets a fresh client from make_client, on main's clock pinned
        to `moment`, through TestRunProdAddsToHeldPairs' dry run, with a spy
        on the add-on planner (seller.plan_add_ons, as main binds it).

        Args:
            monkeypatch (pytest.MonkeyPatch): pytest's per-test patcher.
            caplog (pytest.LogCaptureFixture): Captures each run's log.
            make_client (Callable[[], MagicMock]): Builds one run's client.
            moment (datetime): The run's pinned moment.

        Returns:
            dict: 7 and None (the setting) -> a dict with "handed" (what each
                planner call was handed, as a dict), "fills" (how many times
                the account's fills list was read), "seen" (the dry run's
                record of the finder's inputs) and "messages" (the run's log).
        """
        real_add_ons = main.plan_add_ons
        handed: list = []

        def add_ons_spy(client_, pairs, by_ticker, **kwargs):
            handed.append(dict(pairs))
            return real_add_ons(client_, pairs, by_ticker, **kwargs)

        monkeypatch.setattr(main, "plan_add_ons", add_ons_spy)
        runs: dict = {}
        for days in (7, None):
            cls._freeze(monkeypatch, moment)
            client = make_client()
            handed.clear()
            caplog.clear()
            _results, seen = TestRunProdAddsToHeldPairs._dry_run(
                client, monkeypatch, caplog, add_on=True, buy_min_days_to_close=days)
            # Copied now: the next run's spies call through this run's, so they
            # would add that run's calls to these lists
            runs[days] = {"handed": list(handed),
                          "fills": client.get_fills_without_preload_content.call_count,
                          "seen": {name: list(calls) for name, calls in seen.items()},
                          "messages": _messages(caplog)}
        return runs

    def test_a_lone_leg_closing_too_soon_is_not_added_to_and_reads_nothing(self, monkeypatch,
                                                                           caplog):
        """
        NO is held on the Dec 13 rung alone (its partner paid out), and the
        run looks 6 days before that rung closes, under a 7-day minimum. The
        add-on step judges a lone leg's own held market, so it takes the lone
        leg out: one line counting it as a lone leg, the add-on planner is
        handed nothing, no fills list is read (Kalshi values the positions at
        $0, so no trim reads one either) and the rung stays blocked. With the
        setting off, the planner is handed the lone leg and reads the fills.
        """
        l13, _l20, _l27 = _LADDER_TICKERS
        moment = datetime(2026, 12, 7, tzinfo=UTC)
        key = frozenset((l13,))
        lone = ({"ticker": l13, "position_fp": "-30.00",
                 "market_exposure_dollars": "24.00", "fees_paid_dollars": "0.50"},)
        books = {**_ORDERBOOK_PAYLOADS, **_LADDER_BOOKS}

        def make_client():
            client = _live_shape_client(
                monkeypatch, balance_payload={**_LIVE_BALANCE_PAYLOAD, "portfolio_value": 0},
                include_held_position=False, extra_events=_LADDER_EVENTS, main_pair=False,
                held_rows=lone, fill_rows=self._fills(moment, l13))
            client.get_market_orderbook_without_preload_content = MagicMock(
                side_effect=lambda ticker: _raw_json_response(books.get(
                    ticker, {"orderbook_fp": {"yes_dollars": [], "no_dollars": []}})))
            return client

        runs = self._add_on_step_runs(monkeypatch, caplog, make_client, moment)
        on, off = runs[7], runs[None]
        # Found as a lone leg either way, before the step
        for run in (on, off):
            assert any(m.startswith(f"Held market to add to (its partner has paid out): NO {l13}")
                       for m in run["messages"])
        assert self._NOT_ADDING.format(pairs=0, lone=1) in on["messages"]
        assert on["handed"] == [{}] and on["seen"]["ts"] == [{}]
        # Only the run's one fills read, before the market fetch
        assert on["fills"] == 1
        [(blocked, markets)] = on["seen"]["blocked"]
        assert l13 in blocked and l13 not in markets
        # Control: off, the planner is handed the lone leg and reads the fills for its wait
        assert [set(pairs) for pairs in off["handed"]] == [{key}]
        assert off["fills"] >= 1
        assert not any(m.startswith("Not adding to 0 held pair(s)") for m in off["messages"])

    def test_a_held_pair_missing_from_the_market_list_is_not_added_to(self, monkeypatch,
                                                                      caplog):
        """
        The account holds YES on TS-EARLY and NO on TS-MID, 30 contracts
        each: an exact pair. TS-MID is closed but not yet paid out, so the
        run's market list lacks it; the run looks it up to learn its ladder
        (and that lookup says it closes 15 days later), but the add-on step
        reads each held market's close from the run's list only, where TS-MID
        has none. So under a 7-day minimum, 10 days before TS-EARLY closes,
        the pair is taken out: one line counting it as a held pair, the
        add-on planner is handed nothing and no fills list is read. With the
        setting off, the planner is handed the pair and reads the fills.
        """
        moment = self._EARLY_CLOSE - timedelta(days=10)
        key = frozenset((_TICKER_TS_EARLY, _TICKER_TS_MID))
        held = ({"ticker": _TICKER_TS_EARLY, "position_fp": "30.00",
                 "market_exposure_dollars": "9.00", "fees_paid_dollars": "0.45"},
                {"ticker": _TICKER_TS_MID, "position_fp": "-30.00",
                 "market_exposure_dollars": "16.50", "fees_paid_dollars": "0.50"})

        def make_client():
            client = TestRunProdAddsToHeldPairs()._client(
                monkeypatch, positions_value=0, held_rows=held, include_held_position=False,
                fill_rows=self._fills(moment, _TICKER_TS_EARLY, _TICKER_TS_MID))
            client.get_market_without_preload_content = MagicMock(
                return_value=_raw_json_response({"market": {**_TS_MID_MARKET,
                                                             "status": "closed"}}))
            client.get_event_without_preload_content = MagicMock(
                return_value=_raw_json_response({"event": {"event_ticker": "EVTC-TS-MID",
                                                           "title": "TS Event"}}))
            return client

        runs = self._add_on_step_runs(monkeypatch, caplog, make_client, moment)
        on, off = runs[7], runs[None]
        for run in (on, off):
            # TS-MID was looked up, and the two held markets form one exact pair
            assert any("(1 looked up because this run's market list did not have them)" in m
                       for m in run["messages"])
            assert any(m.startswith("Held pair to add to: YES TS-EARLY / NO TS-MID")
                       for m in run["messages"])
        assert self._NOT_ADDING.format(pairs=1, lone=0) in on["messages"]
        assert on["handed"] == [{}] and on["seen"]["ts"] == [{}]
        # Only the run's one fills read, before the market fetch
        assert on["fills"] == 1
        [(blocked, markets)] = on["seen"]["blocked"]
        assert key <= blocked and _TICKER_TS_EARLY not in markets
        # Control: off, the planner is handed the pair and reads the fills for its wait
        assert [set(pairs) for pairs in off["handed"]] == [{key}]
        assert off["fills"] >= 1
        assert not any(m.startswith("Not adding to 1 held pair(s)") for m in off["messages"])

    @pytest.mark.parametrize("mode", ["prod", "dev"])
    @pytest.mark.parametrize("horizon, days, warned", [
        (5, 7, "below"), (13, 14, "below"), (2, 3, "below"),
        (7, 7, "equal"), (14, 14, "equal"), (3, 3, "equal"),
        (8, 7, None), (30, 7, None), (5, None, None), (None, 7, None)],
        ids=["5 under 7", "13 under 14", "2 under 3", "7 at 7", "14 at 14", "3 at 3",
             "8 over 7", "30 over 7", "5, off", "no horizon"])
    def test_a_horizon_at_or_below_the_minimum_warns_and_runs_on(self, monkeypatch, caplog,
                                                                 mode, horizon, days, warned):
        # Below the minimum no market can pass both filters; at the minimum
        # only one closing in the short gap between the run reading the
        # markets and applying the horizon can, so both warn. A dev run makes
        # no sale or trim, so only a production run's warning mentions them
        argv = ["--mode", mode]
        if horizon is not None:
            argv += ["--max-horizon-days", str(horizon)]
        argv += (["--buy-min-days-to-close", str(days)] if days is not None
                 else ["--no-buy-min-days-to-close"])
        logged_from: list = []

        def record_logging(path):
            # Where the log stood when logging was set up
            logged_from.append(len(caplog.records))

        with caplog.at_level(logging.INFO):
            out = _main_with(monkeypatch, argv, _setup_logging=record_logging)
        # A warning, never a refusal: the run mode is called as always
        assert out["code"] == EXIT_OK and out["mode"] == mode
        assert out["settings"].buy_min_days_to_close == days
        lines = [(i, r) for i, r in enumerate(caplog.records)
                 if r.getMessage().startswith("--max-horizon-days")]
        if warned is None:
            assert lines == []
            return
        [(index, record)] = lines
        assert record.levelno == logging.WARNING
        assert index >= logged_from[0]
        if warned == "below":
            why = (f"is below this run's \"Skip if closing within\" of {days} days: no "
                   f"market closes within {horizon} days and also at least {days} days "
                   "after this run, so it buys nothing")
        else:
            why = (f"equals this run's \"Skip if closing within\" of {days} days: a market "
                   f"must close at least {days} days after this run reads the markets and "
                   f"at most {horizon} days after it applies the horizon, a little later, "
                   "so it buys next to nothing")
        tail = " (its sales and trims are not held back)" if mode == "prod" else ""
        assert record.getMessage() == f"--max-horizon-days {horizon} {why}{tail}"


class TestLiveRebalanceTextsSayWhatARunDoes:
    """The docs and docstrings must describe what a rebalancing run does: one
    setting, rebalance, both trims held pairs and adds to them; a pair trimmed
    whole is no longer held, trims are planned before any sale is sent, a live
    run can sell with no sell level saved, and each planner does its own reads;
    and a file an older version saved is refused until it is saved again. The
    texts quoted from the code are checked against the code itself.
    Whitespace is collapsed first, so wrapped sentences match."""

    @staticmethod
    def _raw(doc: str) -> str:
        """A document of the repo root; "CLAUDE.md" is the notes as a whole, the
        root file and every file under docs/claude/."""
        if doc == "CLAUDE.md":
            return claude_docs.notes_text()
        return (pathlib.Path(__file__).resolve().parent.parent / doc).read_text(
            encoding="utf-8")

    @classmethod
    def _text(cls, doc: str) -> str:
        """A document of the repo root, its whitespace collapsed."""
        return " ".join(cls._raw(doc).split())

    @classmethod
    def _lines(cls, doc: str) -> list[str]:
        """A document of the repo root, as its lines."""
        return cls._raw(doc).splitlines()

    @classmethod
    def _readme_section(cls, heading: str) -> str:
        """One section of README.md, from its heading to the next heading of its level."""
        return "\n".join(cls._lines("README.md")).split(heading, 1)[1].split("\n### ", 1)[0]

    @staticmethod
    def _source_text(obj) -> str:
        """An object's source as running text: string literals continued on the
        next line are joined, and runs of whitespace become single spaces, so a
        message split over lines reads as one sentence."""
        source = re.sub(r'(?<!\\)"\s*\n\s*(?:f|r|rf|fr)?"', "", inspect.getsource(obj))
        return " ".join(source.split())

    @classmethod
    def _rebalance_steps(cls) -> str:
        """CLAUDE.md's first-run order for rebalancing, the one line that holds it."""
        [steps] = [line for line in cls._lines("CLAUDE.md")
                   if line.startswith("**First-run order for rebalancing.**")]
        return steps

    def test_only_a_pair_trimmed_in_part_is_said_to_stay_held(self):
        # Kelly keeps nothing once a pair's sale value reaches its chance of
        # paying, so a trim can sell all 30, and a dry run then frees the pair's
        # ladder, as a live run's read-back does
        assert config.kelly_trim_count(30, 100.0, 0.95, 0.2, 0.96, lambda n: n * 0.96).sell == 30
        assert main._emptied_tickers([_helper_trim("simulated", 30)]) == {"SELL-A", "SELL-B"}
        for doc in (main.__doc__, main._run_prod.__doc__):
            assert "A trimmed pair is still held" not in " ".join(doc.split())

    def test_the_header_says_trims_are_planned_before_any_sale_is_sent(self):
        # Trims are planned right after the take-profit plans, on the value
        # read at the start of the run, before sell_positions sends any sale
        assert "planned after the take-profit sales" not in " ".join(main.__doc__.split())

    @pytest.mark.parametrize("doc, stale", [
        # A run with rebalancing on and no sell level sells part of a held pair
        ("README.md", "A live run sells only when a sell level is saved"),
        # A live run with a minimum set holds its trims back by the same test
        ("CLAUDE.md", "`trim_min_rise` (backtest only).**"),
        ("CLAUDE.md", "it needs the Kelly trim itself brought to live first"),
    ])
    def test_the_docs_do_not_say_a_live_run_cannot_trim(self, doc, stale):
        assert stale not in self._text(doc)

    @staticmethod
    def _running_text(path: pathlib.Path) -> str:
        """A file as running text: a string literal continued on the next line is
        joined to it, and line breaks (with any comment marker after them) and runs
        of spaces become single spaces, so a sentence wrapped over lines reads as one."""
        text = path.read_text(encoding="utf-8")
        text = re.sub(r'(?<!\\)"\s*\n\s*(?:f|r|rf|fr)?"', "", text)
        text = re.sub(r"\s*\n\s*(?:#\s*)?", " ", text)
        return re.sub(r"\s+", " ", text)

    @pytest.mark.parametrize("stale", [
        # Phrases that would say live trading cannot trim
        r"\b(live|production)( trading| runs?)? (does|do|did) not (yet )?trim",
        r"\bno run acts on\b",
        r"\bBringing it to live\b",
        r"\bonly the backtest (calls|decides|trims)\b",
        r"\b(is|are) called by no run\b",
        r"\bnothing (yet )?calls (it|them)\b",
    ])
    def test_no_document_or_module_says_live_trading_does_not_trim(self, stale):
        root = pathlib.Path(__file__).resolve().parent.parent
        paths = [root / "README.md", *claude_docs.notes_paths(),
                 *sorted((root / "kalshi_betting").glob("*.py"))]
        for path in paths:
            found = re.search(stale, self._running_text(path), re.IGNORECASE)
            assert found is None, f"{path.name} still says {found.group(0)!r}"

    @pytest.mark.parametrize("doc", ["CLAUDE.md", "README.md"])
    def test_no_document_names_a_flag_main_py_no_longer_has(self, doc):
        # Rebalance replaced the adding and trimming flags; a document that
        # still gives one would send a reader to a usage error
        flags = {action for parser_action in main._build_parser()._actions
                 for action in parser_action.option_strings}
        for old in ("--add-to-held-pairs", "--no-add-to-held-pairs", "--trim-to-kelly",
                    "--no-trim-to-kelly", "--trim-min-rise", "--no-trim-min-rise"):
            assert old not in flags
            assert old not in self._text(doc), f"{doc} still names {old}"
        for new in ("--rebalance", "--no-rebalance", "--min-price-move", "--no-min-price-move"):
            assert new in flags

    def test_the_run_commands_and_the_first_run_steps_cover_rebalancing(self):
        # CLAUDE.md's Run Commands give a rebalancing dry run, with and without a
        # minimum price movement, and one with rebalancing off; and the first-run
        # order for turning rebalancing on, in its five steps
        claude = self._text("CLAUDE.md")
        for command in ("python3 -m kalshi_betting.main --mode prod --dry-run --rebalance ",
                        "python3 -m kalshi_betting.main --mode prod --dry-run --rebalance "
                        "--min-price-move 10 ",
                        "python3 -m kalshi_betting.main --mode prod --dry-run --no-rebalance "):
            assert command in claude
        # The first-run orders for adding and for trimming are one order now
        assert "**First-run order for trimming.**" not in claude
        steps = self._rebalance_steps()
        order = [
            "(1) save the live defaults with rebalancing off",
            "/confirm?tier_floors=off&spread_min=0.0&spread_max=0.5&k=0.8&size_cap=0.1"
            "&rebalance=off`",
            "(2) you run `python3 -m kalshi_betting.v2_probe",
            "--step yes-close` (about one cent",
            "(3) run `python3 -m kalshi_betting.main --mode prod --dry-run --rebalance "
            "--min-price-move 10`",
            "the `Sizing on portfolio value $X = cash $Y + open positions $Z` line",
            "each `Held pair to add to: …` line's",
            "each `Add-on check: … -> may add` line",
            "each `Not adding to …: <reason>` line",
            "then `Held pairs that may be added to this run: N of M`",
            "the `Resting orders on the account: N` line",
            "the `Fills read: …` line",
            "each `Kelly trim check` line",
            "(4) turn it on: `./start_dashboard.sh --seed`",
            "`rebalance=on` in place of `rebalance=off`",
            "`Live settings:` line reads `rebalance yes | min price movement any`",
            "(5) after the first live trim",
        ]
        places = [steps.index(part) for part in order]
        assert places == sorted(places)
        # README gives the same steps in a section beside live selling's
        readme = self._text("README.md")
        assert "### Turn on live trimming" not in readme
        section = self._readme_section("### Turn on live rebalancing")
        assert ("python3 -m kalshi_betting.main --mode prod --dry-run --rebalance "
                "--min-price-move 10") in section
        heads = ["1. **Save the live defaults with rebalancing off.**",
                 "2. **Verify the sale orders.**", "3. **Dry-run the rule.**",
                 "4. **Save the setting.**", "5. **Watch the first live trim.**"]
        places = [section.index(head) for head in heads]
        assert places == sorted(places)
        # The data-flow diagram has the trim step between the take-profit plans and
        # the sales, under the one setting
        assert (readme.index("seller.plan_sales()")
                < readme.index("seller.plan_trims() — with rebalance on")
                < readme.index("trader.sell_positions()"))
        # ... and the add-on step after the held pairs are found, before the finder
        assert (readme.index("scanner.held_pairs() — with rebalance on")
                < readme.index("seller.plan_add_ons() — with rebalance on")
                < readme.index("scanner.find_time_series_pairs()"))

    def test_the_step_texts_are_what_the_code_says(self):
        # The "Live settings:" words the steps tell a reader to look for, and the
        # number of settings the seed page shows changing after step (1)
        steps = self._rebalance_steps()
        line = config.describe_live_settings(config.LIVE_DEFAULTS_SEED)
        assert "| rebalance yes | min price movement any |" in line
        assert "| rebalance yes | min price movement 10c |" in config.describe_live_settings(
            dataclasses.replace(config.LIVE_DEFAULTS_SEED, min_price_move=0.1))
        assert "or the minimum chosen, `min price movement 10c`" in steps
        step_one = dataclasses.replace(config.LIVE_DEFAULTS_SEED, rebalance=False)
        rows = config.live_settings_changes(step_one, config.LIVE_DEFAULTS_SEED)
        changed = sum(1 for *_, change in rows if change)
        assert f"the page shows {changed} of {len(rows)} settings change" in steps
        section = self._readme_section("### Turn on live rebalancing")
        assert f"the page shows {changed} of {len(rows)} settings change" in section
        # The add-on lines step (3) names, as seller logs them
        assert '"Add-on check: %s' in self._source_text(seller_mod._add_on_one)
        assert '"Not adding to %s: %s"' in self._source_text(seller_mod._add_on_one)
        assert ('"Held pairs that may be added to this run: %d of %d"'
                in self._source_text(seller_mod._log_add_on_summary))

    def test_the_old_file_s_remedy_is_quoted_as_the_code_says_it(self):
        # main.py's usage error and the confirmation page's notice, as the docs
        # quote them, and the docs' instruction not to delete the file
        from kalshi_betting import defaults_server

        claude = self._text("CLAUDE.md")
        remedy = "do not delete the file: a Confirm and save on those pages replaces it"
        assert remedy in self._source_text(main._resolve_live_settings)
        assert remedy in claude
        assert remedy in self._text("README.md")
        notice = ("The saved live defaults were saved before Rebalance. Below: their values, "
                  "read as")
        # Rendered for a file saved before Rebalance, proposing exactly its values
        proposal = dataclasses.replace(config.LIVE_DEFAULTS_SEED, min_price_move=0.1)
        outdated = config.LiveDefaultsOutdated(
            "m", proposal, ("add_to_held_pairs", "trim_to_kelly", "trim_min_rise"))
        assert notice in html.unescape(
            defaults_server._outdated_confirm_html(outdated, proposal))
        assert notice in claude
        link = "this link was built before Rebalance (it names"
        assert link in self._source_text(defaults_server._proposal)
        assert link in claude
        section = " ".join(self._readme_section(
            "### Save the live defaults (do this first after upgrading)").split())
        assert "Do not delete the file" in section
        # A file that did only one of the two is saved as Rebalance no and turned on
        # through the rebalancing steps from the probe, never by editing its link
        assert "`rebalance=on` in place of `rebalance=off`" not in section
        assert "from its step 2: the probe's `yes-close` step must PASS" in section

    def test_each_save_step_says_what_the_button_does_to_the_other_setting(self):
        # On a backtest page showing both, a choice on the filter bar passes the
        # dashboard's Trading tab the other setting off (Rebalance yes shuts
        # Sell, and Sell needs Rebalance no); a /confirm link that leaves it out
        # keeps it. Each save step says so
        claude = self._lines("CLAUDE.md")
        [sell] = [x for x in claude
                  if x.startswith("**Measured and first-run order for selling.**")]

        def readme_step(heading: str, start: str) -> str:
            [line] = [x for x in self._readme_section(heading).splitlines()
                      if x.startswith(start)]
            return line

        for step in (self._rebalance_steps().split("(4) ", 1)[1].split("(5) ", 1)[0],
                     readme_step("### Turn on live rebalancing", "4. **Save the setting.**")):
            assert "also sends no selling" in step
            assert "names no sell level" in step
            assert "sends `rebalance` and `min_price_move` together" in step
        for step in (sell.split("(3) ", 1)[1],
                     readme_step("### Turn on live selling", "3. **Save the level.**")):
            assert "also sends rebalancing off" in step
            assert "names no rebalance setting" in step

    def test_the_trading_tab_is_said_to_follow_the_rebalance_choices(self):
        # From a backtest page that simulated rebalancing, a choice on its filter
        # bar passes the dashboard's Trading tab the Rebalance choice and the Min.
        # price movement together, as the two live settings, so a scenario with
        # Rebalance no, saved there, turns a saved live rebalance off; the wait
        # after a trade has no off, so Rebalance no leaves the tab's own wait
        section = self._readme_section("### The Trading tab")
        bullet = " ".join(section.split("- **A choice on the Backtest tab's bar**", 1)[1]
                          .split("- **A change on the Trading tab**", 1)[0].split())
        assert "rebalance, Min. price movement and Wait after a trade, Sell level" in bullet
        assert "sent as `rebalance_wait_days`" in bullet
        assert "with Rebalance no it is not sent" in bullet
        assert "the Rebalance choice with the Min. price movement shown" in bullet
        assert "sent as `rebalance` and `min_price_move`" in bullet

    def test_the_live_tab_counts_a_trim_among_the_bots_sales(self):
        # A run with rebalance on and no sell level sells part of held pairs
        # before it buys, and its trim rows start "[sale: " like any sale row
        section = " ".join(self._readme_section("### Live trading tab").split())
        assert "(a run with a sell level saved sells before it buys)" not in section
        bullet = section.split("- **The bot's sales**", 1)[1].split(" - **", 1)[0]
        assert "`rebalance`" in bullet

    @pytest.mark.parametrize("doc", ["CLAUDE.md", "README.md"])
    def test_the_config_rows_say_a_live_run_reads_the_saved_rebalance_settings(self, doc):
        # The live trim and add-ons read the run's LiveSettings, never config.py's
        # own REBALANCE or MIN_PRICE_MOVE, and the config.py rows must say so
        for module in (seller_mod, main):
            source = inspect.getsource(module)
            assert not re.search(r"\b(REBALANCE|MIN_PRICE_MOVE)\b", source), module.__name__
        [row] = [x for x in self._lines(doc) if x.startswith("| `config.py` |")]
        part = row.split("`MIN_PRICE_MOVE` (", 1)[1].split(")", 1)[0]
        assert "`seller.plan_trims` reads" not in part
        assert "`LiveSettings.rebalance`" in part
        assert "`TRIM_TO_KELLY`" not in row and "`ADD_TO_HELD_PAIRS`" not in row

    def test_the_historical_row_names_the_trims_read_of_recent_candles(self):
        # The trim's price then reads a held market's candles over the days before
        # its pair's last fill, which can be weeks back, through recent_candles
        assert "recent_candles(" in inspect.getsource(seller_mod._Reads.ask_then)
        [row] = [x for x in self._lines("README.md") if x.startswith("| `historical.py` |")]
        candles = row.split("`recent_candles()`", 1)[1]
        assert "last few days" not in candles
        assert "a trim's price then" in candles

    def test_claude_md_names_this_class_among_the_tests_that_read_the_docs(self):
        # This class reads the docs and every module, so an edit can fail it.
        # CLAUDE.md's list of such tests must name it, give no count a new test
        # would make wrong, and name only tests that exist
        [line] = [x for x in self._lines("CLAUDE.md") if "read the project's own text" in x]
        assert re.match(r"- (\d+|two|three|four|five|six|seven|eight|nine|ten) tests ",
                        line, re.IGNORECASE) is None
        named = re.findall(r"`tests/(test_\w+\.py)::(\w+)(?:::(\w+))?`", line)
        assert ("test_main.py", type(self).__name__, "") in named
        assert ("test_v2_probe.py", "TestYesCloseDispatch",
                "test_the_header_the_help_and_the_closing_line_name_rebalancing_beside_selling"
                ) in named
        tests = pathlib.Path(__file__).resolve().parent
        for module, cls, test in named:
            text = (tests / module).read_text(encoding="utf-8")
            assert re.search(rf"^class {cls}\b", text, re.M), f"{module} has no class {cls}"
            # A reference to a whole class names no test of its own
            assert not test or re.search(rf"^\s+def {test}\(", text, re.M), (
                f"{module} has no test {test}")

    def test_claude_md_names_the_planners_among_the_live_settings_sites(self):
        # plan_trims reads the rebalance settings, k and the per-trade cap off the
        # run's one LiveSettings, and plan_add_ons the rebalance settings, so the
        # rule's list of where the toggles reach names both
        lines = claude_docs.notes_lines()
        [rule] = [line for line in lines
                  if line.startswith("- **Do not read a live toggle anywhere but through")]
        sites = rule.split("Never read")[0]
        assert "plan_trims" in sites and "plan_add_ons" in sites

    def test_seller_says_each_planner_reads_for_itself(self):
        # A run that sells and trims makes one _Reads per planner, and reads the
        # books of a pair the take-profit rule keeps in both
        assert "made at most once per run" not in " ".join(seller_mod.__doc__.split())
        assert "This run's reads beyond" not in " ".join(seller_mod._Reads.__doc__.split())


def _args(dry_run: bool = False, max_horizon_days=None) -> SimpleNamespace:
    """Minimal stand-in for the argparse.Namespace _run_prod/_run_dev read."""
    return SimpleNamespace(dry_run=dry_run, max_horizon_days=max_horizon_days)


def make_spec() -> SimpleNamespace:
    """Minimal TradeSpec-like stub with concrete (non-Mock) scalar fields.

    print_pairs_table / _print_portfolio format several fields with a format
    spec (e.g. f"{pair.pA:.2%}") — a bare MagicMock's default __format__
    support is unreliable, so pair/spec fields are plain SimpleNamespace
    values instead of auto-attributing MagicMocks.
    """
    # A coherent time-series pair under the 2026-09 direction: the LATER
    # contract (B) is priced above the earlier (pA=0.30 -> pB=0.60); the legs
    # bought are YES on A at pA and NO on B at nB=0.40; nA=0.70 is A's
    # reporting-only NO ask. nB is a REAL float: print_pairs_table renders it
    # and scanner.leg_prices reads it directly (no getattr default). Market A's
    # event ticker is what main._pair_labels files the pair by (series KXRAIN).
    pair = SimpleNamespace(
        pair_type="time_series",
        market_a=SimpleNamespace(
            ticker="TICK-A", event_ticker="KXRAIN-26OCT01", title="Market A", subtitle="",
            close_time=None, exchange_index=DEFAULT_EXCHANGE_INDEX,
        ),
        market_b=SimpleNamespace(
            ticker="TICK-B", event_ticker="KXRAIN-26OCT08", title="Market B", subtitle="",
            close_time=None, exchange_index=DEFAULT_EXCHANGE_INDEX,
        ),
        pA=0.30,
        pB=0.60,
        nA=0.70,
        nB=0.40,
        tradeable=True,
        canonical_title="Test pair",
    )
    return SimpleNamespace(
        pair=pair,
        x=5,
        y=5,
        total_cost=2.0,
        # Fee-INCLUSIVE, and deliberately different from total_cost: every
        # human-facing cost line reports this one (TS-12), so a fixture where
        # the two matched would let a regression back to total_cost pass.
        # Equals cost_with_fees_a + cost_with_fees_b, the documented invariant.
        total_cost_with_fees=2.30,
        # Per-leg fee-inclusive costs — trader._required_cents_by_shard reads
        # these to total the collateral each shard must hold before execution
        cost_with_fees_a=1.15,
        cost_with_fees_b=1.15,
        min_payoff=0.50,
        profit_ratio=0.10,
        monthly_profit_ratio=0.20,
        expected_monthly_return=0.0345,
        kelly_fraction=0.10,
        kelly_p=0.60,
    )


class TestPairsTableExpectedReturn:
    """The pairs table shows each sized trade's expected monthly return, the
    score the "Highest expected return" pair choice ranks by, beside its profit
    if it wins."""

    @staticmethod
    def _rows(caplog, pairs, specs) -> list[dict]:
        """Render the table and return each row as a dict of column name -> cell."""
        caplog.clear()
        with caplog.at_level(logging.INFO):
            main.print_pairs_table(pairs, {id(spec.pair): spec for spec in specs})
        lines = [line for line in caplog.text.splitlines() if "\u2502" in line]
        cells = [[c.strip() for c in line.split("\u2502")[1:-1]] for line in lines]
        return [dict(zip(cells[0], row, strict=True)) for row in cells[1:]]

    def test_a_sized_trade_shows_its_expected_monthly_return(self, caplog):
        spec = make_spec()
        [row] = self._rows(caplog, [spec.pair], [spec])
        assert row["Expected Monthly Return"] == "3.45%/mo"

    def test_a_pair_with_no_trade_or_no_score_shows_a_dash(self, caplog):
        spec = make_spec()
        [row] = self._rows(caplog, [spec.pair], [])
        assert row["Expected Monthly Return"] == "\u2014"
        spec.expected_monthly_return = None
        [row] = self._rows(caplog, [spec.pair], [spec])
        assert row["Expected Monthly Return"] == "\u2014"


class TestPairsTableOutcomeColumns:
    """DR-17: the outcome label gets its own pair of table cells.

    Appending it to the title cell alone is not enough — _truncate cuts the
    two title cells at 40 characters (the outcome cells it adds get their own
    24), and a real display_title ("<event title>: <market title> —
    <subtitle>") is well past that, so two strikes of one daily family render
    as the same truncated string. The reviewer of the 2026-09-15 dry run could
    not tell the four cross-strike trades apart for exactly that reason.
    """

    @staticmethod
    def _cells(caplog, sub_a: str, sub_b: str) -> dict:
        """Render one candidate row and return {header: cell text}."""
        pair = make_spec().pair
        pair.market_a.subtitle = sub_a
        pair.market_b.subtitle = sub_b
        caplog.clear()
        with caplog.at_level(logging.INFO):
            main.print_pairs_table([pair], {})
        # tabulate's "rounded_outline" draws the header row and the single data
        # row as the only lines carrying cell separators.
        lines = [line for line in caplog.text.splitlines() if "\u2502" in line]
        assert len(lines) == 2, lines
        headers = [c.strip() for c in lines[0].split("\u2502")[1:-1]]
        values = [c.strip() for c in lines[1].split("\u2502")[1:-1]]
        assert len(headers) == len(values)
        return dict(zip(headers, values, strict=True))

    def test_outcome_cells_carry_the_subtitles(self, caplog):
        cells = self._cells(caplog, "$82,750 or above", "$78,500 or above")
        assert cells["Outcome A"] == "$82,750 or above"
        assert cells["Outcome B"] == "$78,500 or above"

    def test_two_strikes_of_one_family_are_distinguishable(self, caplog):
        # The titles are identical by construction here (make_spec's stub pair
        # uses "Market A"/"Market B"); the outcome cells are the only thing
        # that separates one strike from another.
        cells = self._cells(caplog, "$82,750 or above", "$82,750 or above")
        same = self._cells(caplog, "$82,750 or above", "$78,500 or above")
        assert cells["Outcome A"] == cells["Outcome B"]
        assert same["Outcome A"] != same["Outcome B"]

    def test_missing_subtitle_renders_a_placeholder(self, caplog):
        cells = self._cells(caplog, "", "")
        assert cells["Outcome A"] == "\u2014"
        assert cells["Outcome B"] == "\u2014"

    def test_headers_and_row_stay_aligned(self, caplog):
        # The row cells and the header list are built in two separate places;
        # a column added to one and not the other silently shifts every price
        # column. tabulate pads the SHORTER list (with a blank header at the
        # front), so the two stay the same length and neither the length
        # assertion nor the strict zip in _cells fires — the shift surfaces as
        # a known header carrying its neighbour's value, which is what the
        # per-value assertions below catch.
        cells = self._cells(caplog, "Yes", "Yes")
        assert cells["Market A"].startswith("Market A")
        assert cells["pA (YES)"] == "30.00%"
        assert cells["pB (YES)"] == "60.00%"
        assert cells["nB (NO)"] == "40.00%"


class TestAddOnMarkers:
    """A trade that adds to a pair the account already holds says so, in
    plain words, in the pairs table's Recommended Trade cell and on its
    portfolio line; an ordinary trade's cell and line are unchanged."""

    @staticmethod
    def _add_on(spec) -> SimpleNamespace:
        """
        Make make_spec()'s pair an add-on to a held pair of 30 a side.

        Args:
            spec (SimpleNamespace): A make_spec() stub.

        Returns:
            SimpleNamespace: The same stub, its pair carrying a HeldPair.
        """
        spec.pair.held = scanner_mod.HeldPair(
            sides=(("TICK-A", "yes"), ("TICK-B", "no")), count=30.0,
            cost_dollars=18.9, value_dollars=18.0, fees_dollars=0.9)
        return spec

    @staticmethod
    def _trade_cell(caplog, spec) -> str:
        """
        Render one selected row of the pairs table and return its Recommended Trade cell.

        Args:
            caplog: pytest's log capture.
            spec (SimpleNamespace): The row's spec.

        Returns:
            str: The cell's text.
        """
        caplog.clear()
        with caplog.at_level(logging.INFO):
            main.print_pairs_table([spec.pair], {id(spec.pair): spec})
        lines = [line for line in caplog.text.splitlines() if "\u2502" in line]
        headers = [c.strip() for c in lines[0].split("\u2502")[1:-1]]
        values = [c.strip() for c in lines[1].split("\u2502")[1:-1]]
        return dict(zip(headers, values, strict=True))["Recommended Trade"]

    def test_the_pairs_table_names_the_held_count(self, caplog):
        """Pins the Recommended Trade cell's "(adds to 30 held)" for an add-on
        and an ordinary trade's cell left exactly as it was."""
        assert self._trade_cell(caplog, make_spec()) == "5× YES(A) + 5× NO(B)"
        assert self._trade_cell(caplog, self._add_on(make_spec())) == (
            "5× YES(A) + 5× NO(B) (adds to 30 held)")

    def test_the_portfolio_line_names_the_held_count(self, caplog):
        """Pins that an add-on's portfolio line is an ordinary trade's line
        followed by " — adds to 30 held", and nothing else changes."""
        with caplog.at_level(logging.INFO):
            main._print_portfolio([make_spec(), self._add_on(make_spec())], "Executing")
        ordinary, add_on = [r.getMessage() for r in caplog.records
                            if r.getMessage().startswith("  [")]
        assert ordinary.endswith("(10.0% return)")
        assert add_on == ordinary + " — adds to 30 held"

    def test_a_shrunk_add_on_shows_its_own_count_and_the_held_count(self, caplog):
        """Pins that an add-on select_portfolio shrank to 2 contract pairs to fit
        the cash shows in the pairs table at that count and still says
        "(adds to 30 held)": the shrunk spec is a new copy on a copy of the
        pair, which keeps the held pair, and _display_specs finds it by its
        tickers."""
        candidate = self._add_on(make_spec()).pair
        # compute_trade returns a re-priced copy of the candidate, never the candidate
        spec = SimpleNamespace(**{**vars(make_spec()), "pair": SimpleNamespace(**vars(candidate))})
        # select_portfolio's shrink is a new, smaller spec on another copy of the pair
        shrunk = SimpleNamespace(**{**vars(spec), "x": 2, "y": 2,
                                    "pair": SimpleNamespace(**vars(spec.pair))})
        shown = main._display_specs({id(candidate): spec}, [shrunk])
        assert shown == {id(candidate): shrunk}
        caplog.clear()
        with caplog.at_level(logging.INFO):
            main.print_pairs_table([candidate], shown)
        lines = [line for line in caplog.text.splitlines() if "\u2502" in line]
        headers = [c.strip() for c in lines[0].split("\u2502")[1:-1]]
        values = [c.strip() for c in lines[1].split("\u2502")[1:-1]]
        cell = dict(zip(headers, values, strict=True))["Recommended Trade"]
        assert cell == "2× YES(A) + 2× NO(B) (adds to 30 held)"


class TestRunProdExitCodes:
    @patch("kalshi_betting.main.read_account_balance")
    def test_low_balance_returns_skip_code(self, mock_read_balance):
        # Balance below MIN_BALANCE_CENTS must short-circuit before any scan —
        # the bare `return` this used to be silently exited 0.
        mock_read_balance.return_value = _account(MIN_BALANCE_CENTS - 1)
        client = MagicMock()

        code = main._run_prod(client, _args())

        assert code == EXIT_SKIPPED_LOW_BALANCE
        assert code == 10

    @patch("kalshi_betting.main.append_to_prod_log")
    @patch("kalshi_betting.main.execute_trades")
    @patch("kalshi_betting.main.pre_execution_check")
    @patch("kalshi_betting.main.select_portfolio")
    @patch("kalshi_betting.main.compute_trade")
    @patch("kalshi_betting.main.enrich_with_orderbook_prices")
    @patch("kalshi_betting.main.find_time_series_pairs")
    @patch("kalshi_betting.main.filter_markets_within_horizon")
    @patch("kalshi_betting.main.fetch_shard_statuses", return_value=None)
    @patch("kalshi_betting.main.fetch_open_events_with_markets")
    @patch("kalshi_betting.main.get_held_positions")
    @patch("kalshi_betting.main.read_account_balance")
    def test_manual_review_result_returns_attention_code(
        self,
        mock_read_balance,
        mock_held,
        mock_fetch,
        mock_shard_statuses,
        mock_filter_horizon,
        mock_find_ts,
        mock_enrich,
        mock_compute,
        mock_select,
        mock_pre_exec,
        mock_execute,
        mock_append_log,
    ):
        # Two balance reads: pre-trade balance, then post-trade balance
        # for the log's separator row.
        mock_read_balance.side_effect = [_account(100_000), _account(100_000)]
        mock_held.side_effect = _held_positions()
        mock_fetch.side_effect = _fake_fetch(_stub_ingest())
        mock_filter_horizon.side_effect = lambda markets, days: markets
        # make_spec's time-series pair, the one pair the run finds
        spec = make_spec()
        mock_find_ts.return_value = [spec.pair]
        mock_enrich.return_value = [spec.pair]
        mock_compute.return_value = spec
        mock_select.return_value = [spec]
        mock_pre_exec.side_effect = lambda client, portfolio, *, settings: portfolio
        mock_execute.return_value = [
            TradeResult(spec=spec, status="manual_review", error="position lookup failed"),
        ]
        mock_append_log.return_value = "trade_log.xlsx"

        client = MagicMock()
        code = main._run_prod(client, _args(dry_run=False))

        assert code == EXIT_TRADES_NEED_ATTENTION
        assert code == 20

    @patch("kalshi_betting.main.append_to_prod_log")
    @patch("kalshi_betting.main.execute_trades")
    @patch("kalshi_betting.main.pre_execution_check")
    @patch("kalshi_betting.main.select_portfolio")
    @patch("kalshi_betting.main.compute_trade")
    @patch("kalshi_betting.main.enrich_with_orderbook_prices")
    @patch("kalshi_betting.main.find_time_series_pairs")
    @patch("kalshi_betting.main.filter_markets_within_horizon")
    @patch("kalshi_betting.main.fetch_shard_statuses", return_value=None)
    @patch("kalshi_betting.main.fetch_open_events_with_markets")
    @patch("kalshi_betting.main.get_held_positions")
    @patch("kalshi_betting.main.read_account_balance")
    def test_a_disproof_with_the_rest_of_the_run_stopped_returns_attention_code(
        self,
        mock_read_balance,
        mock_held,
        mock_fetch,
        mock_shard_statuses,
        mock_filter_horizon,
        mock_find_ts,
        mock_enrich,
        mock_compute,
        mock_select,
        mock_pre_exec,
        mock_execute,
        mock_append_log,
        caplog,
    ):
        # After a V2 NO-leg mapping disproof, trader stops every later pair
        # with status "failed" (nothing sent). The run still exits 20 through
        # the disproving pair's manual_review, and the undetermined-fill count
        # names only that one pair, not the pairs that sent nothing.
        mock_read_balance.side_effect = [_account(100_000), _account(100_000)]
        mock_held.side_effect = _held_positions()
        mock_fetch.side_effect = _fake_fetch(_stub_ingest())
        mock_filter_horizon.side_effect = lambda markets, days: markets
        # make_spec's time-series pair, the one pair the run finds
        spec = make_spec()
        mock_find_ts.return_value = [spec.pair]
        mock_enrich.return_value = [spec.pair]
        mock_compute.return_value = spec
        mock_select.return_value = [spec]
        mock_pre_exec.side_effect = lambda client, portfolio, *, settings: portfolio
        stopped = (
            "NO leg not sent: V2 NO-leg mapping disproven earlier in this run;"
            " nothing submitted"
        )
        mock_execute.return_value = [
            TradeResult(spec=spec, status="manual_review", error="V2 NO-leg mapping disproven"),
            TradeResult(spec=spec, status="failed", error=stopped),
            TradeResult(spec=spec, status="failed", error=stopped),
        ]
        mock_append_log.return_value = "trade_log.xlsx"

        with caplog.at_level(logging.INFO, logger="root"):
            code = main._run_prod(MagicMock(), _args(dry_run=False))

        assert code == EXIT_TRADES_NEED_ATTENTION
        assert any(
            "0 pair(s) may have ORPHANED positions and 1 pair(s) have an UNDETERMINED"
            in r.getMessage()
            for r in caplog.records
        )

    @patch("kalshi_betting.main.append_to_prod_log")
    @patch("kalshi_betting.main.execute_trades")
    @patch("kalshi_betting.main.pre_execution_check")
    @patch("kalshi_betting.main.select_portfolio")
    @patch("kalshi_betting.main.compute_trade")
    @patch("kalshi_betting.main.enrich_with_orderbook_prices")
    @patch("kalshi_betting.main.find_time_series_pairs")
    @patch("kalshi_betting.main.filter_markets_within_horizon")
    @patch("kalshi_betting.main.fetch_shard_statuses", return_value=None)
    @patch("kalshi_betting.main.fetch_open_events_with_markets")
    @patch("kalshi_betting.main.get_held_positions")
    @patch("kalshi_betting.main.read_account_balance")
    def test_clean_dry_run_returns_ok_code(
        self,
        mock_read_balance,
        mock_held,
        mock_fetch,
        mock_shard_statuses,
        mock_filter_horizon,
        mock_find_ts,
        mock_enrich,
        mock_compute,
        mock_select,
        mock_pre_exec,
        mock_execute,
        mock_append_log,
    ):
        mock_read_balance.side_effect = [_account(100_000), _account(100_000)]
        mock_held.side_effect = _held_positions()
        mock_fetch.side_effect = _fake_fetch(_stub_ingest())
        mock_filter_horizon.side_effect = lambda markets, days: markets
        # make_spec's time-series pair, the one pair the run finds
        spec = make_spec()
        mock_find_ts.return_value = [spec.pair]
        mock_enrich.return_value = [spec.pair]
        mock_compute.return_value = spec
        mock_select.return_value = [spec]
        mock_pre_exec.side_effect = lambda client, portfolio, *, settings: portfolio
        mock_execute.return_value = [TradeResult(spec=spec, status="simulated")]
        mock_append_log.return_value = "trade_log.xlsx"

        client = MagicMock()
        code = main._run_prod(client, _args(dry_run=True))

        assert code == EXIT_OK
        assert code == 0

    @patch("kalshi_betting.main.read_account_balance")
    def test_no_qualifying_pairs_returns_ok_code(self, mock_read_balance):
        # No-pairs / no-executable-trades paths must also resolve to EXIT_OK,
        # not just the low-balance and post-execution paths.
        mock_read_balance.return_value = _account(100_000)
        with (
            patch("kalshi_betting.main.get_held_positions", side_effect=_held_positions()),
            patch("kalshi_betting.main.fetch_shard_statuses", return_value=None),
            patch(
                "kalshi_betting.main.fetch_open_events_with_markets",
                side_effect=_fake_fetch(_stub_ingest()),
            ),
            patch("kalshi_betting.main.filter_markets_within_horizon", side_effect=lambda m, d: m),
            patch("kalshi_betting.main.find_time_series_pairs", return_value=[]),
        ):
            code = main._run_prod(MagicMock(), _args())

        assert code == EXIT_OK


class TestRunProdTimeSeriesSkippedCode:
    """A production run that could not identify a held market makes no
    time-series trade and exits EXIT_TIME_SERIES_SKIPPED, not EXIT_OK, so the
    scheduler's own log says so. A sale that needs a human still wins."""

    @staticmethod
    def _run(monkeypatch, *, dry_run, status="simulated", held_ladders=None, sale_status=None):
        """
        Run _run_prod with every request stubbed and return what it did.

        The time-series finder, when the run asks it, finds make_spec()'s
        time-series pair, and every trade ends with the given status. A run
        that never asks the finder therefore has no pair at all to trade.
        Without sale_status the account holds HELD-X and the held-market
        lookup returns held_ladders (None: it failed). With it, the lookup
        works at the start, and the run's sell level picks one sale
        (_helper_sale's: 30 YES on SELL-A and 30 NO on SELL-B), which ends
        with sale_status. The positions read after the sale list NEW-X alone,
        a market the run did not hold at the start, so the run cannot identify
        its ladder and asks the time-series finder nothing.

        Args:
            monkeypatch (pytest.MonkeyPatch): For the stand-ins.
            dry_run (bool): Keyword-only. Run as --dry-run.
            status (str): Keyword-only. The status every trade ends with.
            held_ladders (frozenset | None): Keyword-only. What the held-market
                lookup returns when there is no sale; None means it failed.
            sale_status (str | None): Keyword-only. The sale's status ("sold",
                "manual_review"), or None for a run that sells nothing.

        Returns:
            tuple[int, list]: The exit code, and the keywords of each call to
                the time-series finder.
        """
        spec = make_spec()
        ts_calls = []
        settings = live_settings()
        monkeypatch.setattr(main, "read_account_balance",
                            lambda client: _account(100_000))
        if sale_status is None:
            monkeypatch.setattr(main, "get_held_positions", _held_positions("HELD-X"))
            monkeypatch.setattr(main, "resolve_held_ladders",
                                lambda client, markets, held, *, labels_out=None: held_ladders)
        else:
            # What the sale recorded sold on each market: all 30, or none
            count = 30 if sale_status == "sold" else 0
            sale = _helper_sale(sale_status, {"SELL-A": count, "SELL-B": count})
            # The positions listing at the start, then after the sale
            listings = iter([{"SELL-A": 30.0, "SELL-B": -30.0}, {"NEW-X": 1.0}])

            def held_positions(client, *, complete_out=None):
                """Serve the next positions listing, read to its end."""
                complete_out["complete"] = True
                return {ticker: scanner_mod.HeldPosition(ticker, n, None, None)
                        for ticker, n in next(listings).items()}

            def resolve(client, markets, held, *, labels_out=None):
                """Identify every market held at the start, each in an event of its own."""
                labels_out.update({ticker: frozenset({("event", f"EV-{ticker}")})
                                   for ticker in held})
                return frozenset().union(*labels_out.values())

            monkeypatch.setattr(main, "get_held_positions", held_positions)
            monkeypatch.setattr(main, "resolve_held_ladders", resolve)
            monkeypatch.setattr(main, "plan_sales",
                                lambda client, positions, labels, by_ticker, *, settings, now,
                                fee_multipliers: [sale.plan])
            monkeypatch.setattr(main, "sell_positions",
                                lambda client, plans, *, dry_run: [sale])
            settings = dataclasses.replace(settings, sell_at=0.80)
        monkeypatch.setattr(main, "fetch_shard_statuses", lambda client: None)
        monkeypatch.setattr(main, "fetch_open_events_with_markets",
                            _fake_fetch(_stub_ingest()))
        monkeypatch.setattr(main, "filter_markets_within_horizon", lambda m, d: m)

        def time_series(*args, **kwargs):
            """Record the call's keywords, then find make_spec()'s pair."""
            ts_calls.append(kwargs)
            return [spec.pair]

        monkeypatch.setattr(main, "find_time_series_pairs", time_series)
        monkeypatch.setattr(main, "enrich_with_orderbook_prices",
                            lambda client, pairs, value, *, settings, cash_cents: pairs)
        monkeypatch.setattr(main, "compute_trade",
                            lambda pair, value, *, settings, cash_cents: spec)
        monkeypatch.setattr(main, "select_portfolio",
                            lambda specs, cash, *, pair_choice, held_ladders: specs)
        monkeypatch.setattr(main, "pre_execution_check",
                            lambda client, portfolio, *, settings: portfolio)
        monkeypatch.setattr(main, "execute_trades", lambda client, portfolio, *, dry_run: [
            TradeResult(spec=s, status=status) for s in portfolio])
        monkeypatch.setattr(main, "append_to_prod_log",
                            lambda *a, **k: pathlib.Path("/fake/trade_log.xlsx"))
        return main._run_prod(MagicMock(), _args(dry_run=dry_run), settings), ts_calls

    @pytest.mark.parametrize("dry_run", [True, False], ids=["dry", "live"])
    def test_a_failed_lookup_exits_with_its_own_code(self, monkeypatch, dry_run):
        # The time-series finder would find a pair, but the run never asks it,
        # so it has no pair at all to trade, and it still exits 40
        code, ts_calls = self._run(monkeypatch, dry_run=dry_run)
        assert code == EXIT_TIME_SERIES_SKIPPED == 40
        assert ts_calls == []

    @pytest.mark.parametrize("dry_run, status", [(True, "simulated"), (False, "executed")])
    def test_a_lookup_that_worked_still_exits_ok(self, monkeypatch, dry_run, status):
        code, ts_calls = self._run(monkeypatch, dry_run=dry_run, status=status,
                                   held_ladders=frozenset())
        assert code == EXIT_OK
        assert len(ts_calls) == 1

    def test_a_sale_needing_a_human_wins(self, monkeypatch, caplog):
        # The lookup works at the start, so the sale step runs, and the sale
        # ends needing a person. The positions read after it show NEW-X, which
        # the run did not hold at the start: its ladder is unknown, so no
        # time-series pair is searched for, which alone would exit 40. The
        # sale that needs a person wins
        with caplog.at_level(logging.INFO):
            code, ts_calls = self._run(monkeypatch, dry_run=False, sale_status="manual_review")
        assert code == EXIT_TRADES_NEED_ATTENTION
        assert ts_calls == []
        assert any(r.levelno == logging.ERROR and r.getMessage().startswith(
            "Held market 'NEW-X' was not held when this run started") for r in caplog.records)
        # Control: the same run, its sale gone through, exits 40
        code, ts_calls = self._run(monkeypatch, dry_run=False, sale_status="sold")
        assert code == EXIT_TIME_SERIES_SKIPPED
        assert ts_calls == []

    def test_every_clean_exit_after_the_lookup_uses_the_run_code(self):
        # Every return in _run_prod after clean_exit is set returns it or the
        # manual-review code, so no later path can report EXIT_OK instead.
        tree = ast.parse(inspect.getsource(main._run_prod).lstrip())
        fn = tree.body[0]
        assigned = sorted((n for n in ast.walk(fn) if isinstance(n, ast.Assign)
                           and any(isinstance(t, ast.Name) and t.id == "clean_exit"
                                   for t in n.targets)), key=lambda n: n.lineno)
        # Set once, then only ever raised to the manual-review code (a
        # collateral transfer a person must check), never lowered
        first, *later = assigned
        assert len(later) == 1
        assert all(isinstance(n.value, ast.Name)
                   and n.value.id == "EXIT_TRADES_NEED_ATTENTION" for n in later)
        after = first.lineno
        returns = [n for n in ast.walk(fn) if isinstance(n, ast.Return) and n.lineno > after]
        assert len(returns) >= 7
        for ret in returns:
            assert isinstance(ret.value, ast.Name), ast.dump(ret)
            assert ret.value.id in {"clean_exit", "EXIT_TRADES_NEED_ATTENTION"}, ret.value.id


class TestUntrustedPositionsBuyNoPair:
    """
    A production run buys no time-series pair when the list of the account's
    positions cannot be trusted (SW-08): when it was cut short, at the start
    or when read back after the run's sales, or when Kalshi's value of the
    open positions is more than the listed contracts can be worth, at either
    value check. Such a list may leave out a market the account holds, whose
    ladder the run would then not know, so it could open a second trade on a
    held ladder. The run asks the time-series finder nothing, sizes nothing,
    logs one ERROR saying why and exits EXIT_TIME_SERIES_SKIPPED, as when a
    held market cannot be identified; a sale that needs a person still wins
    with EXIT_TRADES_NEED_ATTENTION. A value refused for any other reason
    sizes on the cash alone and still buys. The same harness checks the value
    read after a live run's sales (SW-15): it must have fallen below the one
    kept at the start, for every sale that sold or may have sold, a sale an
    account read found unsold included, and with none kept it is not used.
    """

    _CUT_SHORT = ("No time-series pair this run: the list of the account's positions was "
                  "cut short, so the account may hold a market the list leaves out, and the "
                  "run cannot tell which questions it already has a trade on")
    _UNBACKED = ("No time-series pair this run: Kalshi's value of the open positions was more "
                 "than the contracts in the list of the account's positions could be worth, so "
                 "the account may hold a market the list leaves out, and the run cannot tell "
                 "which questions it already has a trade on")

    @staticmethod
    def _run(monkeypatch, caplog, *, listings, values, sale_status=None, dry_run=False,
             rebalance=False, sold=None, decided=False, transfers=(), funded=True):
        """
        Run _run_prod with every request stubbed and return what it did.

        The time-series finder, when the run asks it, finds make_spec()'s pair,
        and the run trades it. Every market held at the start is identified,
        each in an event of its own.

        Args:
            monkeypatch (pytest.MonkeyPatch): For the stand-ins.
            caplog (pytest.LogCaptureFixture): Captures the run's log.
            listings (list): The positions listings the run reads, in order:
                each a (ticker -> signed contract count, read to its end?)
                tuple; the last one is served again once they run out.
            values (list): Kalshi's value of the open positions, in cents, for
                each balance read in order, beside $1,000.00 of cash; the last
                one is served again once they run out.
            sale_status (str | None): Keyword-only. None: the run sells
                nothing. Otherwise the run's sell level picks _helper_sale's
                sale (30 YES on SELL-A, 30 NO on SELL-B), which ends with this
                status, recording all 30 sold on each when "sold".
            dry_run (bool): Keyword-only. Run as --dry-run.
            rebalance (bool): Keyword-only. Turn rebalancing on (no fills read).
            sold (int | None): Keyword-only. Contracts the sale records sold on
                each market, in place of the count its status gives.
            decided (bool): Keyword-only. Mark the sale as one whose count an
                account read decided (its order raised, or its reply did not say).
            transfers (tuple): Keyword-only. The lines the collateral step
                reports as transfers a person must check.
            funded (bool): Keyword-only. False: the collateral step funds no
                trade, so nothing is traded.

        Returns:
            tuple[int, list, dict]: The exit code, the keywords of each call to
                the time-series finder, and what the stand-ins saw:
                "compute_trade" (the portfolio value and cash it sized on) and
                "sale_plans" (the plans sent to sale, when sale_status is given).
        """
        spec = make_spec()
        ts_calls: list = []
        seen: dict = {}
        settings = live_settings()
        listing_reads = iter(listings)
        value_reads = iter(values)
        last: dict = {}

        def held_positions(client, *, complete_out=None):
            """Serve the next positions listing."""
            last["listing"] = next(listing_reads, last.get("listing"))
            counts, complete = last["listing"]
            if complete_out is not None:
                complete_out["complete"] = complete
            return {ticker: scanner_mod.HeldPosition(ticker, n, None, None)
                    for ticker, n in counts.items()}

        def balance(client):
            """Serve the next balance read."""
            last["value"] = next(value_reads, last.get("value"))
            return _account(100_000, last["value"])

        def resolve(client, markets, held, *, labels_out=None):
            """Identify every market held at the start, each in an event of its own."""
            labels_out.update({ticker: frozenset({("event", f"EV-{ticker}")})
                               for ticker in held})
            return frozenset().union(*labels_out.values())

        def time_series(*args, **kwargs):
            """Record the call's keywords, then find make_spec()'s pair."""
            ts_calls.append(kwargs)
            return [spec.pair]

        def sized(pair, value, *, settings, cash_cents):
            seen["compute_trade"] = (value, cash_cents)
            return spec

        monkeypatch.setattr(main, "read_account_balance", balance)
        monkeypatch.setattr(main, "get_held_positions", held_positions)
        monkeypatch.setattr(main, "resolve_held_ladders", resolve)
        monkeypatch.setattr(main, "_markets_always_kept",
                            lambda client, settings, held, complete: (None, None))
        if sale_status is not None:
            count = sold if sold is not None else 30 if sale_status == "sold" else 0
            sale = dataclasses.replace(
                _helper_sale(sale_status, {"SELL-A": count, "SELL-B": count}),
                decided_by_account=decided)
            monkeypatch.setattr(main, "plan_sales",
                                lambda client, positions, labels, by_ticker, *, settings, now,
                                fee_multipliers: [sale.plan])

            def sell(client, plans, *, dry_run):
                """Record the plans sent to sale, then report the sale."""
                seen["sale_plans"] = list(plans)
                return [sale] if plans else []

            monkeypatch.setattr(main, "sell_positions", sell)
            settings = dataclasses.replace(settings, sell_at=0.80)
        else:
            monkeypatch.setattr(main, "plan_sales", lambda *a, **k: [])
            monkeypatch.setattr(main, "sell_positions", lambda client, plans, *, dry_run: [])
        if rebalance:
            settings = dataclasses.replace(settings, rebalance=True)
        monkeypatch.setattr(main, "fetch_shard_statuses", lambda client: None)
        monkeypatch.setattr(main, "fetch_open_events_with_markets",
                            _fake_fetch(_stub_ingest()))
        monkeypatch.setattr(main, "filter_markets_within_horizon", lambda m, d: m)
        monkeypatch.setattr(main, "find_time_series_pairs", time_series)
        monkeypatch.setattr(main, "enrich_with_orderbook_prices",
                            lambda client, pairs, value, *, settings, cash_cents: pairs)
        monkeypatch.setattr(main, "compute_trade", sized)
        monkeypatch.setattr(main, "select_portfolio",
                            lambda specs, cash, *, pair_choice, held_ladders: specs)
        monkeypatch.setattr(main, "pre_execution_check",
                            lambda client, portfolio, *, settings: portfolio)

        def collateral(client, portfolio, balances, statuses, *, dry_run, unconfirmed_out):
            """Report the transfers to check; fund every trade, or none."""
            unconfirmed_out.extend(transfers)
            return portfolio if funded else []

        monkeypatch.setattr(main, "ensure_shard_collateral", collateral)
        monkeypatch.setattr(main, "execute_trades", lambda client, portfolio, *, dry_run: [
            TradeResult(spec=s, status="simulated" if dry_run else "executed")
            for s in portfolio])
        monkeypatch.setattr(main, "append_to_prod_log",
                            lambda *a, **k: pathlib.Path("/fake/trade_log.xlsx"))
        monkeypatch.setattr(main, "load_series_categories",
                            lambda client: {"KXNOTLISTED": ("Other", ())})
        with caplog.at_level(logging.INFO):
            code = main._run_prod(MagicMock(), _args(dry_run=dry_run), settings)
        return code, ts_calls, seen

    @staticmethod
    def _errors(caplog) -> list:
        """The run's ERROR lines, as logged."""
        return [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]

    @pytest.mark.parametrize("dry_run", [True, False], ids=["dry", "live"])
    def test_a_listing_cut_short_at_the_start_buys_no_pair(self, monkeypatch, caplog, dry_run):
        # The listing stopped early: HELD-X is listed, but another held market
        # may not be, and its ladder would then be unknown
        code, ts_calls, seen = self._run(monkeypatch, caplog, dry_run=dry_run,
                                         listings=[({"HELD-X": 1.0}, False)], values=[0])
        assert code == EXIT_TIME_SERIES_SKIPPED
        assert ts_calls == [] and "compute_trade" not in seen
        assert self._errors(caplog) == [self._CUT_SHORT]
        assert ("No qualifying pairs found (time-series: not searched this run, because the "
                "run could not tell which ladders the account holds (see the ERROR above)).")\
            in caplog.text

    @pytest.mark.parametrize("dry_run", [True, False], ids=["dry", "live"])
    def test_a_value_the_listed_contracts_cannot_back_buys_no_pair(
            self, monkeypatch, caplog, dry_run):
        # $5.00 of positions, but the list shows one contract, worth at most $1.00
        code, ts_calls, seen = self._run(monkeypatch, caplog, dry_run=dry_run,
                                         listings=[({"HELD-X": 1.0}, True)], values=[500])
        assert code == EXIT_TIME_SERIES_SKIPPED
        assert ts_calls == [] and "compute_trade" not in seen
        assert self._errors(caplog) == [self._UNBACKED]

    def test_holding_nothing_any_value_above_zero_buys_no_pair(self, monkeypatch, caplog):
        code, ts_calls, _ = self._run(monkeypatch, caplog, listings=[({}, True)], values=[1])
        assert code == EXIT_TIME_SERIES_SKIPPED
        assert ts_calls == []
        assert self._errors(caplog) == [self._UNBACKED]

    def test_a_value_the_listed_contracts_back_buys(self, monkeypatch, caplog):
        # Control: the same account whose list shows enough contracts trades
        code, ts_calls, seen = self._run(monkeypatch, caplog,
                                         listings=[({"HELD-X": 5.0}, True)], values=[500])
        assert code == EXIT_OK
        assert len(ts_calls) == 1
        assert seen["compute_trade"] == (100_500, 100_000)
        assert self._errors(caplog) == []

    @pytest.mark.parametrize("counts", [{"HELD-X": None}, {"HELD-X": 1.0, "HELD-Y": None}],
                             ids=["one unreadable", "one of two unreadable"])
    def test_a_value_refused_for_an_unreadable_count_still_buys(
            self, monkeypatch, caplog, counts):
        # A count that cannot be read refuses the value, but every held
        # market is listed, so the run sizes on the cash alone and buys
        code, ts_calls, seen = self._run(monkeypatch, caplog,
                                         listings=[(counts, True)], values=[500])
        assert code == EXIT_OK
        assert len(ts_calls) == 1
        assert seen["compute_trade"] == (100_000, 100_000)
        assert self._errors(caplog) == []

    def test_a_listing_cut_short_after_the_sales_buys_no_pair(self, monkeypatch, caplog):
        # The listing read at the start is whole; the one read back after the
        # sale stops early, so a held market may be missing from it
        code, ts_calls, seen = self._run(
            monkeypatch, caplog, sale_status="sold", values=[6_000, 0],
            listings=[({"SELL-A": 30.0, "SELL-B": -30.0}, True), ({}, False)])
        assert code == EXIT_TIME_SERIES_SKIPPED
        assert ts_calls == [] and "compute_trade" not in seen
        assert self._errors(caplog) == [self._CUT_SHORT]

    def test_a_value_unbacked_after_the_sales_buys_no_pair(self, monkeypatch, caplog):
        # At the start 61 contracts back $61.00. The sale sells 60 of them, and
        # the list read after it is whole but shows nothing: HELD-X, never
        # sold, is missing from it. The value read then has fallen, to $60.50,
        # yet that is more than even the 60 contracts just sold can be worth
        code, ts_calls, seen = self._run(
            monkeypatch, caplog, sale_status="sold", values=[6_100, 6_050],
            listings=[({"SELL-A": 30.0, "SELL-B": -30.0, "HELD-X": 1.0}, True), ({}, True)])
        assert code == EXIT_TIME_SERIES_SKIPPED
        assert ts_calls == [] and "compute_trade" not in seen
        assert self._errors(caplog) == [self._UNBACKED]

    @pytest.mark.parametrize("start", [4_000, None],
                             ids=["did not fall", "none kept at the start"])
    def test_a_value_that_did_not_fall_and_is_unbacked_after_the_sales_buys_no_pair(
            self, monkeypatch, caplog, start):
        # At the start 61 contracts held ($40.00, or a value not read). The
        # sale sells the pair's 60, and the list read after it is whole but
        # shows nothing: HELD-X, never sold, is missing from it. The value
        # read then ($70.00) did not fall, or nothing kept shows it fell,
        # which alone refuses it; but it is also more than even the 60
        # contracts just sold can be worth, so the list may leave a held
        # market out, and the WARNING names that, with its figures
        code, ts_calls, seen = self._run(
            monkeypatch, caplog, sale_status="sold", values=[start, 7_000],
            listings=[({"SELL-A": 30.0, "SELL-B": -30.0, "HELD-X": 1.0}, True), ({}, True)])
        assert code == EXIT_TIME_SERIES_SKIPPED
        assert ts_calls == [] and "compute_trade" not in seen
        assert self._errors(caplog) == [self._UNBACKED]
        assert ("Kalshi's value of the open positions ($70.00) is not used: that is more "
                "than the 0 contract(s) held and the 60 this run's sales sold can be worth "
                "at $1.00 each — sizing on cash alone ($1000.00) this run, as if no "
                "position were held") in _messages(caplog)

    @pytest.mark.parametrize("sold, after, value", [
        (30, {}, 4_000),
        (10, {"SELL-A": 20.0, "SELL-B": -20.0}, 4_500),
    ], ids=["the whole pair sold", "a third of each side sold"])
    def test_a_value_that_lags_the_sales_still_buys(self, monkeypatch, caplog, sold, after,
                                                    value):
        # Kalshi's value has not caught up with the sale: it reads as before,
        # more than the contracts left can be worth, but within them and the
        # contracts just sold. It is refused as not below the value before
        # the sales, the run sizes on the cash alone, and it still buys
        code, ts_calls, seen = self._run(
            monkeypatch, caplog, sale_status="sold", sold=sold, values=[value, value],
            listings=[({"SELL-A": 30.0, "SELL-B": -30.0}, True), (after, True)])
        assert code == EXIT_OK
        assert len(ts_calls) == 1
        assert seen["compute_trade"] == (100_000, 100_000)
        assert self._errors(caplog) == []

    def test_a_value_unbacked_at_the_start_buys_no_pair_though_backed_after_the_sales(
            self, monkeypatch, caplog):
        # $100.00 of positions against the 60 contracts listed at the start;
        # after the sale nothing is held and the value reads $0. The listing
        # at the start may have left out a held market, so no pair is bought
        # this run, and the take-profit sale still goes ahead
        code, ts_calls, seen = self._run(
            monkeypatch, caplog, sale_status="sold", values=[10_000, 0],
            listings=[({"SELL-A": 30.0, "SELL-B": -30.0}, True), ({}, True)])
        assert code == EXIT_TIME_SERIES_SKIPPED
        assert ts_calls == [] and "compute_trade" not in seen
        assert self._errors(caplog) == [self._UNBACKED]
        assert [plan.title for plan in seen["sale_plans"]] == ["Q"]

    def test_a_listing_with_no_word_on_whether_it_is_whole_buys_no_pair(
            self, monkeypatch, caplog):
        # A listing that does not say it was read to its end counts as cut short
        code, ts_calls, _ = self._run(monkeypatch, caplog,
                                      listings=[({"HELD-X": 1.0}, None)], values=[0])
        assert code == EXIT_TIME_SERIES_SKIPPED
        assert ts_calls == []
        assert self._errors(caplog) == [self._CUT_SHORT]

    def test_a_value_backed_after_the_sales_buys(self, monkeypatch, caplog):
        # Control: the same sale, the value after it within what is left
        code, ts_calls, seen = self._run(
            monkeypatch, caplog, sale_status="sold", values=[6_000, 100],
            listings=[({"SELL-A": 30.0, "SELL-B": -30.0, "HELD-X": 1.0}, True),
                      ({"HELD-X": 1.0}, True)])
        assert code == EXIT_OK
        assert len(ts_calls) == 1
        assert self._errors(caplog) == []

    @pytest.mark.parametrize("values, why", [
        ([2_400, 2_400], "yet it is not below the $24.00 it was before them"),
        ([None, 400], "no value was kept before them to show it has fallen since"),
    ], ids=["not below the start", "none kept at the start"])
    def test_a_sale_an_account_read_found_unsold_still_checks_the_value(
            self, monkeypatch, caplog, values, why):
        # The sale's order raised and a read of the account found nothing
        # sold, so no market counts as sold; but the account can lag, so the
        # value read after the sale must still have fallen below the one kept
        # at the start, and with none kept it is not used: the buys are
        # sized on the cash alone
        code, ts_calls, seen = self._run(
            monkeypatch, caplog, sale_status="not_sold", decided=True, values=values,
            listings=[({"SELL-A": 30.0, "SELL-B": -30.0, "HELD-X": 5.0}, True)])
        assert code == EXIT_OK
        assert len(ts_calls) == 1
        assert seen["compute_trade"] == (100_000, 100_000)
        assert any(why in m for m in _messages(caplog))

    @pytest.mark.parametrize("start, count", [(None, 5.0), (2_400, None)],
                             ids=["not read at the start", "refused at the start"])
    def test_with_no_value_kept_at_the_start_the_value_after_a_sale_is_not_used(
            self, monkeypatch, caplog, start, count):
        # No value was kept at the start (none was read, or one count could
        # not be read), so nothing shows the value read after the sale has
        # fallen: the buys are sized on the cash alone
        code, ts_calls, seen = self._run(
            monkeypatch, caplog, sale_status="sold", values=[start, 400],
            listings=[({"SELL-A": 30.0, "SELL-B": -30.0, "HELD-X": count}, True),
                      ({"HELD-X": 5.0}, True)])
        assert code == EXIT_OK
        assert len(ts_calls) == 1
        assert seen["compute_trade"] == (100_000, 100_000)
        assert any("no value was kept before them to show it has fallen since" in m
                   for m in _messages(caplog))

    def test_a_sale_needing_a_person_still_wins(self, monkeypatch, caplog):
        # The sale's outcome is unknown and the listing after it was cut
        # short: no pair is bought, and the sale's code wins
        code, ts_calls, _ = self._run(
            monkeypatch, caplog, sale_status="manual_review", values=[6_000, 0],
            listings=[({"SELL-A": 30.0, "SELL-B": -30.0}, True), ({}, False)])
        assert code == EXIT_TRADES_NEED_ATTENTION
        assert ts_calls == []
        assert self._CUT_SHORT in self._errors(caplog)

    def test_the_add_on_warning_names_the_unbacked_value(self, monkeypatch, caplog):
        # With rebalancing on, the add-on step says why it adds nothing in
        # the same words, not as "could not be looked up"
        code, ts_calls, _ = self._run(monkeypatch, caplog, rebalance=True,
                                      listings=[({"HELD-X": 1.0}, True)], values=[500])
        assert code == EXIT_TIME_SERIES_SKIPPED
        assert ("Not adding to held pairs this run: Kalshi's value of the open positions was "
                "more than the contracts listed could be worth, so a held market may be "
                "missing from the list") in caplog.text
        assert "could not be looked up" not in caplog.text

    def test_the_add_on_warning_names_a_listing_cut_short(self, monkeypatch, caplog):
        code, ts_calls, _ = self._run(monkeypatch, caplog, rebalance=True,
                                      listings=[({"HELD-X": 1.0}, False)], values=[0])
        assert code == EXIT_TIME_SERIES_SKIPPED
        assert ("Not adding to held pairs this run: the list of the account's positions was "
                "cut short, so a held market may be missing from it") in caplog.text
        assert "could not be looked up" not in caplog.text

    def test_the_refusal_comes_after_the_sales_rebuild_the_held_ladders(self):
        # The sales' read-back rebuilds held_ladders; the refusal must come
        # after the last place that does, or the rebuild would undo it
        tree = ast.parse(inspect.getsource(main._run_prod).lstrip())
        rebuilds = [n.lineno for n in ast.walk(tree) if isinstance(n, ast.Assign)
                    and any(isinstance(t, ast.Name) and t.id == "held_ladders"
                            for t in n.targets)
                    and not (isinstance(n.value, ast.Constant) and n.value.value is None)]
        refusals = [n for n in ast.walk(tree) if isinstance(n, ast.If)
                    and isinstance(n.test, ast.Compare)
                    and isinstance(n.test.left, ast.Name) and n.test.left.id == "untrusted"]
        assert len(refusals) == 1
        assert max(rebuilds) < refusals[0].lineno


class TestTransfersAPersonMustCheck:
    """
    A production run whose collateral step reports a transfer between
    exchange shards that a person must check (one Kalshi accepted with no
    transfer ID, or one not seen to arrive) logs one ERROR naming it, says so
    in its closing line and exits EXIT_TRADES_NEED_ATTENTION, whatever it
    trades (SW-19).
    """

    _TRANSFER = "$14.00 from shard 1 to shard 0 (no transfer ID), not seen to arrive within 30s"

    @staticmethod
    def _run(monkeypatch, caplog, **kwargs):
        """Run TestUntrustedPositionsBuyNoPair's harness with nothing held."""
        return TestUntrustedPositionsBuyNoPair._run(
            monkeypatch, caplog, listings=[({}, True)], values=[0], **kwargs)

    def test_a_transfer_to_check_exits_20_after_trading(self, monkeypatch, caplog):
        code, ts_calls, seen = self._run(monkeypatch, caplog, transfers=[self._TRANSFER])
        assert code == EXIT_TRADES_NEED_ATTENTION
        assert "compute_trade" in seen
        errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
        assert errors == [
            "Collateral transfers between exchange shards that need a person to check each "
            "shard's cash in the Kalshi UI: $14.00 from shard 1 to shard 0 (no transfer ID), "
            "not seen to arrive within 30s. The run ends needing a person (exit 20) unless "
            "an error stops it first"]
        assert _messages(caplog)[-1].endswith(
            " Collateral transfers that need a person to check: 1 (see the ERROR above).")

    def test_a_transfer_to_check_exits_20_when_nothing_could_be_funded(
            self, monkeypatch, caplog):
        code, _ts, _seen = self._run(monkeypatch, caplog, funded=False, transfers=[
            self._TRANSFER, "$2.00 from shard 3 to shard 0 (transfer ID tr_2), not seen to "
            "arrive within 30s"])
        assert code == EXIT_TRADES_NEED_ATTENTION
        assert ("No selected pair could be funded on its exchange shard — no trades "
                "submitted. Collateral transfers that need a person to check: 2 (see the "
                "ERROR above).") in _messages(caplog)

    @pytest.mark.parametrize("funded", [True, False], ids=["traded", "nothing funded"])
    def test_with_no_transfer_to_check_the_run_exits_as_before(self, monkeypatch, caplog,
                                                               funded):
        code, _ts, _seen = self._run(monkeypatch, caplog, funded=funded)
        assert code == EXIT_OK
        assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


class TestSizesOnPortfolioValue:
    """
    A production run sizes every Kelly fraction on the portfolio value — the
    cash on every shard plus Kalshi's value of the open positions — and
    spends only the cash: enrichment and compute_trade get both numbers,
    select_portfolio gets the cash, the MIN_BALANCE_CENTS gate reads the
    portfolio value, and the pairs table shows the size that trades, a spec
    select_portfolio shrank included. A dev run spends its virtual balance as
    both.
    """

    @staticmethod
    def _run(monkeypatch, caplog, account, *, dry_run=True, portfolio=None, report=None,
             positions=None):
        """
        Run _run_prod with every request stubbed and one pair the time-series finder found.

        Args:
            monkeypatch (pytest.MonkeyPatch): For the stubs.
            caplog (pytest.LogCaptureFixture): Captures the run's log.
            account (AccountBalance): What the one balance read before trading
                returns. The read after trading returns the same cash beside a
                different positions value, so a figure that wrongly added the
                positions to the cash after trading would show.
            dry_run (bool): Keyword-only. Run as --dry-run.
            portfolio (Callable | None): Keyword-only. Maps select_portfolio's
                specs to the portfolio it returns; None keeps them all.
            report (RunReport | None): Keyword-only. The report to fill.
            positions (Callable | None): Keyword-only. The stand-in for
                get_held_positions; None holds just enough contracts on one
                market to back the account's positions value (a contract
                pays at most $1), so the run counts that value.

        Returns:
            tuple[int, dict]: The exit code, and what the stand-ins saw, by
                name: "enrich" and "compute_trade" (the portfolio value and
                cash each was handed), "select_portfolio" (the cash),
                "trade_log" (append_to_prod_log's positional arguments),
                "held" (whether the positions were read) and "held_at" (how
                many log records the run had written when it read them).
        """
        spec = make_spec()
        seen: dict = {"held": False}
        if positions is None:
            contracts = math.ceil((account.positions_value_cents or 0) / 100)
            positions = _held_positions(*(["HELD-X"] if contracts else []),
                                        count=float(contracts))

        def held(client, *, complete_out=None):
            seen["held"] = True
            seen["held_at"] = len(caplog.records)
            return positions(client, complete_out=complete_out)

        def enrich(client, pairs, value, *, settings, cash_cents):
            seen["enrich"] = (value, cash_cents)
            return pairs

        def sized(pair, value, *, settings, cash_cents):
            seen["compute_trade"] = (value, cash_cents)
            return spec

        def select(specs, cash, *, pair_choice, held_ladders):
            seen["select_portfolio"] = cash
            return specs if portfolio is None else portfolio(specs)

        def trade_log(*args, **kwargs):
            seen["trade_log"] = args
            return pathlib.Path("/fake/trade_log.xlsx")

        reads = iter([account, _account(sum(account.shard_cash_cents.values()), 7_000)])
        monkeypatch.setattr(main, "read_account_balance", lambda client: next(reads))
        monkeypatch.setattr(main, "get_held_positions", held)
        monkeypatch.setattr(main, "fetch_shard_statuses", lambda client: None)
        monkeypatch.setattr(main, "fetch_open_events_with_markets",
                            _fake_fetch(_stub_ingest()))
        monkeypatch.setattr(main, "resolve_held_ladders",
                            lambda client, markets, held, *, labels_out=None: frozenset())
        monkeypatch.setattr(main, "filter_markets_within_horizon", lambda m, d: m)
        monkeypatch.setattr(main, "find_time_series_pairs", lambda *a, **k: [spec.pair])
        monkeypatch.setattr(main, "enrich_with_orderbook_prices", enrich)
        monkeypatch.setattr(main, "compute_trade", sized)
        monkeypatch.setattr(main, "select_portfolio", select)
        monkeypatch.setattr(main, "pre_execution_check",
                            lambda client, portfolio, *, settings: portfolio)
        monkeypatch.setattr(main, "ensure_shard_collateral",
                            lambda client, portfolio, balances, statuses, *, dry_run, unconfirmed_out=None: portfolio)
        monkeypatch.setattr(main, "execute_trades", lambda client, portfolio, *, dry_run: [
            TradeResult(spec=s, status="simulated" if dry_run else "executed")
            for s in portfolio])
        monkeypatch.setattr(main, "append_to_prod_log", trade_log)
        # Kalshi's /series listing, which every run reads right after the
        # market fetch: a stand-in listing no market of the run, so no request
        # reaches the fake client and the run has a listing to file by
        monkeypatch.setattr(main, "load_series_categories",
                            lambda client: {"KXNOTLISTED": ("Other", ())})
        with caplog.at_level(logging.INFO):
            code = main._run_prod(MagicMock(), _args(dry_run=dry_run), report=report)
        return code, seen

    @staticmethod
    def _warnings(caplog) -> list:
        """The run's WARNING lines, as logged."""
        return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]

    @staticmethod
    def _table_row(caplog) -> str:
        """The pairs table's one data row: the table's lines carry cell separators."""
        (row,) = [line for line in caplog.text.splitlines()
                  if "\u2502" in line and "Market A" in line and "Type" not in line]
        return row

    def test_the_portfolio_value_is_the_cash_plus_the_open_positions(self, caplog):
        with caplog.at_level(logging.WARNING):
            assert main._bankroll_cents(1_000, 10_000) == 11_000
            assert main._bankroll_cents(1_000, 0) == 1_000
        # A value that was read, zero included, draws no WARNING
        assert not caplog.records

    def test_an_unreadable_positions_value_sizes_on_the_cash_alone(self, caplog):
        with caplog.at_level(logging.WARNING):
            assert main._bankroll_cents(1_000, None) == 1_000
        assert [r.getMessage() for r in caplog.records] == [
            "Kalshi's balance reply carried no readable portfolio_value — sizing on "
            "cash alone ($10.00) this run, as if no position were held"]

    def test_the_positions_carry_a_small_cash_balance_over_the_minimum(
        self, monkeypatch, caplog,
    ):
        # Cash $10 is under the $50 minimum; with $100 of positions the
        # portfolio value is $110, so the run scans, WARNS that only the cash
        # is spent, and sizes on $110 while spending at most $10
        report = main.RunReport(dry_run=True, started_at=datetime.now(UTC))
        code, seen = self._run(monkeypatch, caplog, _account(1_000, 10_000), report=report)
        assert code == EXIT_OK
        assert seen["held"] is True
        assert seen["enrich"] == (11_000, 1_000)
        assert seen["compute_trade"] == (11_000, 1_000)
        assert seen["select_portfolio"] == 1_000
        assert ("Cash $10.00 is below the $50.00 minimum but the portfolio value is not: "
                "the run goes on, and no trade spends more than the cash left"
                ) in self._warnings(caplog)
        assert ("Sizing on portfolio value $110.00 = cash $10.00 + open positions $100.00"
                in caplog.text)
        assert ("Kalshi Pair Scan — Portfolio value: $110.00 (cash $10.00) | Mode: PROD"
                in caplog.text)
        # The run result names both: the cash before, and what was sized on
        assert report.balance_before == 10.0
        assert report.portfolio_value_before == 110.0

    def test_the_gate_reads_the_portfolio_value(self, monkeypatch, caplog):
        # $10 of cash and $39.99 of positions: $49.99 in all, one cent short
        report = main.RunReport(dry_run=True, started_at=datetime.now(UTC))
        code, seen = self._run(monkeypatch, caplog, _account(1_000, 3_999), report=report)
        assert code == EXIT_SKIPPED_LOW_BALANCE
        # Stopped before any scan
        assert seen["held"] is False and "enrich" not in seen
        message = ("Portfolio value $49.99 (cash $10.00) is below minimum $50.00 "
                   "— skipping run.")
        assert message in self._warnings(caplog)
        assert report.message == message
        assert report.balance_before == 10.0
        assert report.portfolio_value_before == 49.99
        # The cash WARNING belongs to a run that goes on, and this one did not
        assert not any(w.startswith("Cash $") for w in self._warnings(caplog))
        # The sizing line is logged on every production run, a skipped one too
        assert ("Sizing on portfolio value $49.99 = cash $10.00 + open positions $39.99"
                in caplog.text)

    def test_with_no_readable_positions_value_the_gate_reads_the_cash(
        self, monkeypatch, caplog,
    ):
        # Kalshi's value of the positions could not be read: $10 of cash alone
        # is under the minimum, so the run stops, saying why it sized on cash
        code, seen = self._run(monkeypatch, caplog, _account(1_000, None))
        assert code == EXIT_SKIPPED_LOW_BALANCE
        assert seen["held"] is False
        warnings = self._warnings(caplog)
        assert any("no readable portfolio_value" in w for w in warnings)
        assert ("Portfolio value $10.00 (cash $10.00) is below minimum $50.00 "
                "— skipping run.") in warnings

    def test_a_portfolio_value_of_exactly_the_minimum_is_traded(self, monkeypatch, caplog):
        code, seen = self._run(monkeypatch, caplog, _account(MIN_BALANCE_CENTS - 1, 1))
        assert code == EXIT_OK
        assert seen["enrich"] == (MIN_BALANCE_CENTS, MIN_BALANCE_CENTS - 1)

    def test_the_trade_log_and_the_run_result_balances_stay_on_cash(
        self, monkeypatch, caplog,
    ):
        # The workbook's separator row and the run result's before and after
        # figures are cash, as they always were; only sizing reads the
        # portfolio value. Both reads carry open positions, so a figure that
        # added them in, before or after trading, would not equal the cash
        report = main.RunReport(dry_run=False, started_at=datetime.now(UTC))
        code, seen = self._run(monkeypatch, caplog, _account(100_000, 50_000),
                               dry_run=False, report=report)
        assert code == EXIT_OK
        assert seen["trade_log"][1:] == (1_000.0, 1_000.0)
        assert report.balance_before == 1_000.0
        assert report.balance_after == 1_000.0
        assert report.portfolio_value_before == 1_500.0

    def test_a_shrunk_spec_shows_in_the_pairs_table(self, monkeypatch, caplog):
        # select_portfolio hands back a spec it shrank to fit the cash as a new,
        # smaller spec; the table shows that size, not "—" and not the old one
        def shrink(specs):
            [spec] = specs
            return [SimpleNamespace(**{**vars(spec), "x": 2, "y": 2})]

        code, _ = self._run(monkeypatch, caplog, _account(100_000), portfolio=shrink)
        assert code == EXIT_OK
        row = self._table_row(caplog)
        assert "2× YES(A) + 2× NO(B)" in row and "5×" not in row, row

    def test_display_specs_matches_the_selected_spec_to_its_candidate_by_tickers(self):
        candidate_1, candidate_2 = make_spec().pair, make_spec().pair
        candidate_2.market_a.ticker, candidate_2.market_b.ticker = "TICK-C", "TICK-D"
        # compute_trade returns a re-priced copy of each candidate, never the candidate
        spec_1 = SimpleNamespace(pair=SimpleNamespace(**vars(candidate_1)), x=5)
        spec_2 = SimpleNamespace(pair=SimpleNamespace(**vars(candidate_2)), x=7)
        trade_specs = {id(candidate_1): spec_1, id(candidate_2): spec_2}
        # Unshrunk: the very spec compute_trade returned, and only it
        shown = main._display_specs(trade_specs, [spec_2])
        assert list(shown) == [id(candidate_2)] and shown[id(candidate_2)] is spec_2
        # Shrunk into a new object with the same two tickers: the new one shows
        shrunk = SimpleNamespace(pair=SimpleNamespace(**vars(spec_1.pair)), x=2)
        shown = main._display_specs(trade_specs, [shrunk, spec_2])
        assert set(shown) == {id(candidate_1), id(candidate_2)}
        assert shown[id(candidate_1)] is shrunk and shown[id(candidate_2)] is spec_2
        # Nothing selected, nothing shown
        assert main._display_specs(trade_specs, []) == {}

    def test_a_live_shape_balance_with_a_portfolio_value_sizes_on_both(
        self, monkeypatch, caplog,
    ):
        # The balance reply carries portfolio_value as Kalshi sends it: integer
        # cents, the positions alone. $50.00 of positions beside $10,249.00 of
        # cash (the breakdown's sum) is a $10,299.00 portfolio value. The
        # account holds 100 YES on HELD-A, worth $50.00 at its 0.50 ask: a
        # contract pays at most $1, so the run counts the value only when that
        # many contracts back it
        client = _live_shape_client(
            monkeypatch, balance_payload={**_LIVE_BALANCE_PAYLOAD, "portfolio_value": 5_000},
            include_held_position=False,
            held_rows=({"ticker": _TICKER_HELD_A, "position_fp": "100.00"},))
        monkeypatch.setattr(main, "append_to_prod_log",
                            lambda *a, **k: pathlib.Path("/fake/trade_log.xlsx"))
        seen: dict = {"enrich": [], "compute_trade": []}
        real_enrich, real_compute = main.enrich_with_orderbook_prices, main.compute_trade

        def enrich(client_, pairs, value, *, settings, cash_cents):
            seen["enrich"].append((value, cash_cents))
            return real_enrich(client_, pairs, value, settings=settings, cash_cents=cash_cents)

        def sized(pair, value, *, settings, cash_cents):
            seen["compute_trade"].append((value, cash_cents))
            return real_compute(pair, value, settings=settings, cash_cents=cash_cents)

        monkeypatch.setattr(main, "enrich_with_orderbook_prices", enrich)
        monkeypatch.setattr(main, "compute_trade", sized)
        # A run handed a report reads Kalshi's /series listing: a fresh cached
        # copy, so no request reaches the fake client
        _seed_series_listing(TestLiveSettingsReachEverySite._LISTING)
        report = main.RunReport(dry_run=True, started_at=datetime.now(UTC))
        with caplog.at_level(logging.INFO):
            code = main._run_prod(client, SimpleNamespace(dry_run=True, max_horizon_days=None),
                                  report=report)
        assert code == EXIT_OK
        assert ("Sizing on portfolio value $10299.00 = cash $10249.00 + open positions $50.00"
                in caplog.text)
        assert "no readable portfolio_value" not in caplog.text
        assert seen["enrich"] == [(1_029_900, 1_024_900)]
        assert seen["compute_trade"]
        assert set(seen["compute_trade"]) == {(1_029_900, 1_024_900)}
        assert report.balance_before == 10_249.0
        assert report.portfolio_value_before == 10_299.0
        # The read after trading reports the cash, never the positions
        assert report.balance_after == 10_249.0
        assert report.trades and {t.status for t in report.trades} == {"simulated"}

    def test_a_live_shape_balance_without_a_portfolio_value_sizes_on_cash(
        self, monkeypatch, caplog,
    ):
        # The same reply with no portfolio_value: the run sizes on its cash,
        # says so, and trades as it did before the positions were counted
        payload = {key: value for key, value in _LIVE_BALANCE_PAYLOAD.items()
                   if key != "portfolio_value"}
        client = _live_shape_client(monkeypatch, balance_payload=payload)
        monkeypatch.setattr(main, "append_to_prod_log",
                            lambda *a, **k: pathlib.Path("/fake/trade_log.xlsx"))
        # A run handed a report reads Kalshi's /series listing: a fresh cached
        # copy, so no request reaches the fake client
        _seed_series_listing(TestLiveSettingsReachEverySite._LISTING)
        report = main.RunReport(dry_run=True, started_at=datetime.now(UTC))
        with caplog.at_level(logging.INFO):
            code = main._run_prod(client, SimpleNamespace(dry_run=True, max_horizon_days=None),
                                  report=report)
        assert code == EXIT_OK
        assert any("no readable portfolio_value" in r.getMessage()
                   for r in caplog.records if r.levelno == logging.WARNING)
        # The unread value is said to be unread, never printed as a measured $0.00
        assert ("Sizing on portfolio value $10249.00 = cash $10249.00 + open positions "
                "not read (counted as $0.00)" in caplog.text)
        assert report.portfolio_value_before == report.balance_before == 10_249.0

    def test_a_live_shape_account_short_of_cash_but_not_of_value_scans(
        self, monkeypatch, caplog,
    ):
        # $8.00 of cash, under the minimum, beside $100.00 of positions: 200
        # YES on HELD-A, worth $100.00 at its 0.50 ask, which the contracts
        # held can back (a contract pays at most $1)
        client = _live_shape_client(
            monkeypatch, balance_payload={**_LOW_BALANCE_PAYLOAD, "portfolio_value": 10_000},
            include_held_position=False,
            held_rows=({"ticker": _TICKER_HELD_A, "position_fp": "200.00"},))
        monkeypatch.setattr(main, "append_to_prod_log",
                            lambda *a, **k: pathlib.Path("/fake/trade_log.xlsx"))
        with caplog.at_level(logging.INFO):
            code = main._run_prod(client, SimpleNamespace(dry_run=True, max_horizon_days=None))
        assert code == EXIT_OK
        assert "below minimum" not in caplog.text
        assert ("Cash $8.00 is below the $50.00 minimum but the portfolio value is not"
                in caplog.text)
        client.get_events_without_preload_content.assert_called()
        # No trade spends more than the cash: at most $8.00 in all, at the
        # orders' limit prices
        (portfolio_line,) = [r.getMessage() for r in caplog.records
                             if r.getMessage().startswith("Portfolio: ")]
        spent = float(portfolio_line.rsplit("up to $", 1)[1].split(" ", 1)[0])
        assert spent <= 8.00, portfolio_line

    def test_a_dev_run_spends_its_virtual_balance_as_cash(self, monkeypatch, caplog):
        # Dev holds nothing: the virtual balance is both the portfolio value
        # and the cash, for enrichment, the sizer and the portfolio walk
        spec = make_spec()
        seen: dict = {}

        def enrich(client, pairs, value, *, settings, cash_cents):
            seen["enrich"] = (value, cash_cents)
            return pairs

        def sized(pair, value, *, settings, cash_cents):
            seen["compute_trade"] = (value, cash_cents)
            return spec

        def select(specs, cash, **kwargs):
            seen["select_portfolio"] = (cash, kwargs)
            return [SimpleNamespace(**{**vars(specs[0]), "x": 3, "y": 3})]

        monkeypatch.setattr(main, "fetch_shard_statuses", lambda client: None)
        monkeypatch.setattr(main, "fetch_open_events_with_markets",
                            _fake_fetch(_stub_ingest()))
        monkeypatch.setattr(main, "filter_markets_within_horizon", lambda m, d: m)
        monkeypatch.setattr(main, "find_time_series_pairs", lambda *a, **k: [spec.pair])
        monkeypatch.setattr(main, "enrich_with_orderbook_prices", enrich)
        monkeypatch.setattr(main, "compute_trade", sized)
        monkeypatch.setattr(main, "select_portfolio", select)
        monkeypatch.setattr(main, "execute_trades", lambda client, portfolio, *, dry_run: [
            TradeResult(spec=s, status="simulated") for s in portfolio])
        monkeypatch.setattr(main, "write_dev_simulation", lambda *a, **k: pathlib.Path("/f"))
        with caplog.at_level(logging.INFO):
            code = main._run_dev(
                MagicMock(), SimpleNamespace(sandbox_balance=1234.5, max_horizon_days=None))
        assert code == EXIT_OK
        assert seen["enrich"] == (123_450, 123_450)
        assert seen["compute_trade"] == (123_450, 123_450)
        # Dev holds nothing, so no held ladders are passed
        assert seen["select_portfolio"] == (123_450, {"pair_choice": "widest"})
        # The shrunk spec is what the pairs table shows
        row = self._table_row(caplog)
        assert "3× YES(A) + 3× NO(B)" in row, row


class TestPositionsValueCheck:
    """
    Kalshi's value of the open positions counts in the portfolio value only
    when the contracts held can back it: a contract pays at most
    config.CONTRACT_PAYOUT_DOLLARS ($1), so the value may be at most that
    much per contract held, counted over a positions listing read to its end
    whose every count can be read (main._checked_positions_value). A refused
    value draws one WARNING, and the run sizes on the cash alone, records the
    cash as its portfolio value and applies the $50 minimum to it again. The
    check runs once the positions are read, after the first minimum, and
    #86's low-cash WARNING comes after it.
    """

    @staticmethod
    def _positions(*counts, complete=True):
        """
        Build a stand-in for get_held_positions holding one market per count.

        Args:
            *counts (float | None): Each market's signed contract count (None: unreadable).
            complete (bool): Keyword-only. Whether the listing reads as read to its end.

        Returns:
            callable: (client, *, complete_out=None) -> {ticker: HeldPosition}.
        """
        def fake(client, *, complete_out=None):
            if complete_out is not None:
                complete_out["complete"] = complete
            return {f"HELD-{i}": scanner_mod.HeldPosition(f"HELD-{i}", count, None, None)
                    for i, count in enumerate(counts)}
        return fake

    @staticmethod
    def _check(value, *counts, complete=True, cash=10_000):
        """
        Call main._checked_positions_value on markets held with these counts.

        Args:
            value (int | None): Kalshi's value of the open positions, in cents.
            *counts (float | None): Each held market's signed contract count.
            complete (bool): Keyword-only. Whether the listing was read to its end.
            cash (int): Keyword-only. The cash, in cents, named in the WARNING.

        Returns:
            int | None: What the check returns.
        """
        held = {f"HELD-{i}": scanner_mod.HeldPosition(f"HELD-{i}", count, None, None)
                for i, count in enumerate(counts)}
        return main._checked_positions_value(cash, value, held, complete)

    @staticmethod
    def _warnings(caplog) -> list:
        """The WARNING lines logged, as written."""
        return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]

    def test_a_value_the_contracts_can_back_is_kept(self, caplog):
        # 30 YES and 30 NO held: 60 contracts can be worth at most $60.00
        with caplog.at_level(logging.WARNING):
            assert self._check(2_250, 30.0, -30.0) == 2_250
            assert self._check(6_000, 30.0, -30.0) == 6_000
        assert not caplog.records

    def test_a_value_above_what_the_contracts_can_pay_is_refused(self, caplog):
        with caplog.at_level(logging.WARNING):
            assert self._check(6_001, 30.0, -30.0) is None
        assert self._warnings(caplog) == [
            "Kalshi's value of the open positions ($60.01) is not used: that is more than "
            "the 60 contract(s) held can be worth at $1.00 each — sizing on cash alone "
            "($100.00) this run, as if no position were held"]

    def test_fractional_counts_are_summed_without_float_noise(self, caplog):
        # 0.7 + 0.1 contracts sums to 0.7999999999999999 in floating point;
        # exactly 80 cents is still within what they can pay, and 81 is not
        with caplog.at_level(logging.WARNING):
            assert self._check(80, 0.7, 0.1) == 80
            assert not caplog.records
            assert self._check(81, 0.7, 0.1) is None
        assert self._warnings(caplog) == [
            "Kalshi's value of the open positions ($0.81) is not used: that is more than "
            "the 0.8 contract(s) held can be worth at $1.00 each — sizing on cash alone "
            "($100.00) this run, as if no position were held"]

    def test_holding_nothing_keeps_a_zero_value_and_refuses_any_other(self, caplog):
        with caplog.at_level(logging.WARNING):
            assert self._check(0) == 0
            assert not caplog.records
            assert self._check(1) is None
        assert self._warnings(caplog) == [
            "Kalshi's value of the open positions ($0.01) is not used: that is more than "
            "the 0 contract(s) held can be worth at $1.00 each — sizing on cash alone "
            "($100.00) this run, as if no position were held"]

    def test_an_unread_value_is_left_to_the_balance_read_s_own_warning(self, caplog):
        # _bankroll_cents already counted it as $0 and said so; nothing to check
        with caplog.at_level(logging.WARNING):
            assert self._check(None, 30.0, None, complete=False) is None
        assert not caplog.records

    def test_a_cut_short_listing_refuses_any_value_but_zero(self, caplog):
        with caplog.at_level(logging.WARNING):
            assert self._check(0, 30.0, complete=False) == 0
            assert not caplog.records
            assert self._check(100, 300.0, complete=False) is None
        assert self._warnings(caplog) == [
            "Kalshi's value of the open positions ($1.00) is not used: the list of the "
            "account's positions was cut short, so not every contract held is known — "
            "sizing on cash alone ($100.00) this run, as if no position were held"]

    def test_an_unreadable_count_refuses_the_value(self, caplog):
        with caplog.at_level(logging.WARNING):
            assert self._check(100, 300.0, None) is None
        assert self._warnings(caplog) == [
            "Kalshi's value of the open positions ($1.00) is not used: the contract count "
            "of 1 held market(s) could not be read — sizing on cash alone ($100.00) this "
            "run, as if no position were held"]

    @pytest.mark.parametrize("value, counts, kwargs, expected", [
        (6_001, (30.0, -30.0), {}, ["unbacked"]),
        (1, (), {}, ["unbacked"]),
        (500, (1.0,), {"value_before_sales": 6_000}, ["unbacked"]),
        (6_000, (30.0, -30.0), {}, []),
        (0, (), {}, []),
        (None, (1.0,), {}, []),
        (6_001, (30.0, None), {}, []),
        (6_001, (30.0, -30.0), {"listing_complete": False}, []),
        (6_001, (30.0, -30.0), {"not_shown": ["HELD-0"]}, ["unbacked"]),
        (6_000, (30.0, -30.0), {"not_shown": ["HELD-0"]}, []),
        (6_001, (30.0, -30.0), {"value_before_sales": 6_001}, ["unbacked"]),
        (6_000, (30.0, -30.0), {"value_before_sales": 6_000}, []),
        (6_100, (30.0, -30.0), {"contracts_sold": 1.0}, []),
        (6_101, (30.0, -30.0), {"contracts_sold": 1.0}, ["unbacked"]),
        (math.nan, (1.0,), {}, ["unbacked"]),
        (500, (math.nan,), {}, ["unbacked"]),
    ], ids=["over the bound", "holding nothing", "over the bound after sales", "at the bound",
            "zero", "unread", "unreadable count", "cut short",
            "a sale not shown, over the bound", "a sale not shown, at the bound",
            "not below the value before the sales, over the bound",
            "not below the value before the sales, at the bound",
            "at the bound with the contracts sold", "over it with the contracts sold",
            "a value that is not a number", "a count that is not a number"])
    def test_a_value_the_listed_contracts_cannot_back_is_reported_whatever_refuses_it(
            self, value, counts, kwargs, expected):
        # why_out gets "unbacked" whenever a listing read to its end, with
        # every count readable, cannot back the value, even when another
        # reason refuses it first: the listing may then leave out a held
        # market, so the run buys no time-series pair
        held = {f"HELD-{i}": scanner_mod.HeldPosition(f"HELD-{i}", count, None, None)
                for i, count in enumerate(counts)}
        complete = kwargs.pop("listing_complete", True)
        why: list = []
        main._checked_positions_value(10_000, value, held, complete, why_out=why, **kwargs)
        assert why == expected

    @pytest.mark.parametrize("value, count", [(math.nan, 1.0), (500, math.nan)],
                             ids=["value", "count"])
    def test_a_number_that_is_not_a_number_is_refused(self, value, count):
        held = {"HELD-0": scanner_mod.HeldPosition("HELD-0", count, None, None)}
        assert main._checked_positions_value(10_000, value, held, True) is None

    def test_the_warning_names_the_contracts_the_sales_sold(self, caplog):
        held = {"HELD-0": scanner_mod.HeldPosition("HELD-0", 20.0, None, None)}
        with caplog.at_level(logging.WARNING):
            assert main._checked_positions_value(
                100_000, 6_100, held, True, contracts_sold=40.0) is None
        assert self._warnings(caplog) == [
            "Kalshi's value of the open positions ($61.00) is not used: that is more than "
            "the 20 contract(s) held and the 40 this run's sales sold can be worth at $1.00 "
            "each — sizing on cash alone ($1000.00) this run, as if no position were held"]

    def test_value_after_sales_hands_on_the_contracts_sold(self):
        held = {"HELD-0": scanner_mod.HeldPosition("HELD-0", 1.0, None, None)}
        why: list = []
        assert main._value_after_sales(10_000, 500, held, True, [], contracts_sold=4.0,
                                       value_before_sales=600, why_out=why) == (500, 10_500)
        assert why == []

    def test_a_value_with_none_kept_before_the_sales_is_refused(self, caplog):
        # Nothing was kept at the start to show the value has fallen since,
        # so it may still count what was sold
        held = {"SELL-B": scanner_mod.HeldPosition("SELL-B", -20.0, None, None)}
        with caplog.at_level(logging.WARNING):
            assert main._checked_positions_value(
                100_000, 800, held, True, after_sales=True) is None
            # A value of 0, or one not read, is returned as before
            assert main._checked_positions_value(100_000, 0, held, True, after_sales=True) == 0
            assert main._checked_positions_value(
                100_000, None, held, True, after_sales=True) is None
            # With a value kept before them, one that fell is kept
            assert main._checked_positions_value(
                100_000, 800, held, True, after_sales=True, value_before_sales=2_400) == 800
        assert self._warnings(caplog) == [
            "Kalshi's value of the open positions ($8.00) is not used: this run's sales "
            "sold, or may have sold, contracts, and no value was kept before them to show "
            "it has fallen since, so it may still count what was sold — sizing on cash "
            "alone ($1000.00) this run, as if no position were held"]

    def test_any_value_above_zero_with_none_kept_before_the_sales_is_refused(self):
        held = {"SELL-B": scanner_mod.HeldPosition("SELL-B", -20.0, None, None)}
        assert main._checked_positions_value(100_000, 1, held, True, after_sales=True) is None

    def test_an_unreadable_count_is_named_before_no_value_kept(self, caplog):
        # Both reasons apply after the sales; the unreadable count tells a
        # person more about what to check
        held = {"SELL-B": scanner_mod.HeldPosition("SELL-B", None, None, None)}
        with caplog.at_level(logging.WARNING):
            assert main._checked_positions_value(
                100_000, 800, held, True, after_sales=True) is None
        [warning] = self._warnings(caplog)
        assert "the contract count of 1 held market(s) could not be read" in warning
        assert "no value was kept" not in warning

    def test_value_after_sales_checks_as_after_the_sales(self):
        # Called only after sales that sold or may have sold: with no value
        # kept before them, the value read after them is not used
        held = {"HELD-0": scanner_mod.HeldPosition("HELD-0", 20.0, None, None)}
        assert main._value_after_sales(100_000, 800, held, True, []) == (None, 100_000)

    def test_value_after_sales_hands_on_why_out(self):
        held = {"HELD-0": scanner_mod.HeldPosition("HELD-0", 1.0, None, None)}
        why: list = []
        assert main._value_after_sales(10_000, 500, held, True, [], why_out=why) == (
            None, 10_000)
        assert why == ["unbacked"]

    def test_a_refused_value_sizes_on_the_cash_alone(self, monkeypatch, caplog):
        # $500.00 of positions beside $1,000.00 of cash, but one held market's
        # count cannot be read, so the value cannot be checked. (A value more
        # than the contracts held can be worth buys no time-series pair at
        # all: TestUntrustedPositionsBuyNoPair)
        report = main.RunReport(dry_run=True, started_at=datetime.now(UTC))
        code, seen = TestSizesOnPortfolioValue._run(
            monkeypatch, caplog, _account(100_000, 50_000), report=report,
            positions=self._positions(400.0, None))
        assert code == EXIT_OK
        assert seen["enrich"] == seen["compute_trade"] == (100_000, 100_000)
        assert seen["select_portfolio"] == 100_000
        # The one WARNING that says why, after the line that read the value
        assert ("Sizing on portfolio value $1500.00 = cash $1000.00 + open positions $500.00"
                in caplog.text)
        assert [w for w in self._warnings(caplog) if "is not used" in w] == [
            "Kalshi's value of the open positions ($500.00) is not used: the contract count "
            "of 1 held market(s) could not be read — sizing on cash alone ($1000.00) this "
            "run, as if no position were held"]
        # ... and it comes after that line and after the positions were read,
        # since the check needs the contracts the account holds
        messages = [r.getMessage() for r in caplog.records]
        sizing = messages.index("Sizing on portfolio value $1500.00 = cash $1000.00 + "
                                "open positions $500.00")
        [refused] = [i for i, m in enumerate(messages) if "is not used" in m]
        assert sizing < seen["held_at"] <= refused
        assert ("Kalshi Pair Scan — Portfolio value: $1000.00 (cash $1000.00) | Mode: PROD"
                in caplog.text)
        # The run result records the cash as what the run sized on
        assert report.balance_before == 1_000.0
        assert report.portfolio_value_before == 1_000.0

    def test_a_value_the_contracts_back_is_counted(self, monkeypatch, caplog):
        # The same account holding 500 contracts: the value is counted
        report = main.RunReport(dry_run=True, started_at=datetime.now(UTC))
        code, seen = TestSizesOnPortfolioValue._run(
            monkeypatch, caplog, _account(100_000, 50_000), report=report,
            positions=self._positions(250.0, -250.0))
        assert code == EXIT_OK
        assert seen["enrich"] == seen["compute_trade"] == (150_000, 100_000)
        assert not [w for w in self._warnings(caplog) if "is not used" in w]
        assert report.portfolio_value_before == 1_500.0

    @pytest.mark.parametrize("positions, expected_code", [
        (_positions(1_000.0, complete=False), EXIT_TIME_SERIES_SKIPPED),
        (_positions(1_000.0, None), EXIT_OK),
    ], ids=["cut short", "unreadable count"])
    def test_a_cut_short_listing_or_an_unreadable_count_refuses_the_value(
            self, monkeypatch, caplog, positions, expected_code):
        # 1,000 contracts would back the $500.00, but the listing stopped
        # early or a count could not be read, so the check cannot count them.
        # A listing cut short also buys no time-series pair (SW-08): the run
        # sizes nothing and exits 40
        report = main.RunReport(dry_run=True, started_at=datetime.now(UTC))
        code, seen = TestSizesOnPortfolioValue._run(
            monkeypatch, caplog, _account(100_000, 50_000), report=report,
            positions=positions)
        assert code == expected_code
        assert seen["enrich"] == (100_000, 100_000)
        assert seen.get("compute_trade") == (
            (100_000, 100_000) if expected_code == EXIT_OK else None)
        assert len([w for w in self._warnings(caplog) if "is not used" in w]) == 1
        assert report.portfolio_value_before == report.balance_before == 1_000.0

    def test_holding_nothing_a_value_above_zero_is_refused(self, monkeypatch, caplog):
        # More than the no contracts listed can be worth: the list may leave
        # out a held market, so no time-series pair is bought (SW-08)
        code, seen = TestSizesOnPortfolioValue._run(
            monkeypatch, caplog, _account(100_000, 1), positions=self._positions())
        assert code == EXIT_TIME_SERIES_SKIPPED
        assert seen["enrich"] == (100_000, 100_000) and "compute_trade" not in seen
        assert len([w for w in self._warnings(caplog) if "is not used" in w]) == 1
        # ... while a value of 0 holding nothing is counted as it is, silently
        caplog.clear()
        code, seen = TestSizesOnPortfolioValue._run(
            monkeypatch, caplog, _account(100_000, 0), positions=self._positions())
        assert code == EXIT_OK
        assert seen["enrich"] == (100_000, 100_000)
        assert self._warnings(caplog) == ["Running in PRODUCTION mode — real money will be used!"]

    def test_a_refused_value_with_the_cash_under_the_minimum_skips_the_run(
            self, monkeypatch, caplog):
        # $10.00 of cash and $100.00 of positions pass the first minimum, but
        # only 50 contracts are held: on the cash alone the run is under $50
        report = main.RunReport(dry_run=True, started_at=datetime.now(UTC))
        code, seen = TestSizesOnPortfolioValue._run(
            monkeypatch, caplog, _account(1_000, 10_000), report=report,
            positions=self._positions(50.0))
        assert code == EXIT_SKIPPED_LOW_BALANCE
        # The positions were read, then the run stopped before any scan
        assert seen["held"] is True and "enrich" not in seen
        message = ("Portfolio value $10.00 (cash $10.00) is below minimum $50.00 "
                   "— skipping run.")
        assert self._warnings(caplog)[-1] == message
        assert report.message == message
        assert report.balance_before == report.portfolio_value_before == 10.0
        # The low-cash WARNING comes after the check, so a run the check
        # stopped never logs it
        assert not any(w.startswith("Cash $") for w in self._warnings(caplog))

    def test_a_run_stopped_by_the_first_minimum_reads_no_positions(self, monkeypatch, caplog):
        # $49.99 in all, holding nothing that could back the $39.99: the run
        # stops at the first minimum, before the positions or the check
        code, seen = TestSizesOnPortfolioValue._run(
            monkeypatch, caplog, _account(1_000, 3_999), positions=self._positions())
        assert code == EXIT_SKIPPED_LOW_BALANCE
        assert seen["held"] is False
        assert not [w for w in self._warnings(caplog) if "is not used" in w]

    def test_the_low_cash_warning_comes_after_the_check(self, monkeypatch, caplog):
        # $10.00 of cash under the minimum beside $100.00 of positions the 100
        # contracts held back: the run goes on, and says so once the check has run
        code, seen = TestSizesOnPortfolioValue._run(
            monkeypatch, caplog, _account(1_000, 10_000), positions=self._positions(100.0))
        assert code == EXIT_OK
        assert seen["enrich"] == (11_000, 1_000)
        [index] = [i for i, r in enumerate(caplog.records)
                   if r.getMessage().startswith("Cash $10.00 is below the $50.00 minimum")]
        assert index >= seen["held_at"]


class TestBlindRunReason:
    """VI-02: a run whose ingest produced nothing scanned nothing, and must
    report EXIT_NO_TRADEABLE_SHARDS rather than EXIT_OK. EXIT_OK claims
    "scanned everything, found no edge", which lets scheduler.run_job record
    the slot as satisfied by a run that never looked at a single order
    book — TS-01's bug surviving through a second door, because
    scanner.fetch_shard_statuses is fail-soft and returns None on ANY internal
    failure, which makes the all-shards-halted test unevaluable.
    """

    _HALTED = {0: {"trading_active": False}, 1: {"trading_active": False}}
    _ACTIVE = {0: {"trading_active": True}, 1: {"trading_active": True}}

    def test_halt_fires_even_when_a_stray_market_survived_ingest(self):
        # The disjunct that must NEVER be collapsed into a bare census test.
        # /exchange/status can advertise every shard halted while a market
        # tagged with an UNADVERTISED shard still survives ingest:
        # scanner._shard_index only defaults a MISSING/unparseable index to
        # DEFAULT_EXCHANGE_INDEX, so an explicit shard 9 stays 9, and 9 is not
        # in inactive_shards. Reading that run as healthy would carry it into
        # pair discovery, Kelly sizing and — on a live scheduled run — order
        # submission with an explicit exchange_index during an exchange-wide
        # halt.
        reason = main._blind_run_reason(1, self._HALTED, {0, 1})
        assert reason is not None
        assert "Every advertised exchange shard is trading-inactive ([0, 1])" in reason

    def test_zero_census_fires_when_status_was_unavailable(self):
        # The VI-02 hole itself: status is None, so the halt disjunct cannot
        # fire, and an ingest that came back empty used to exit EXIT_OK.
        assert main._blind_run_reason(0, None, set()) == (
            "Ingest produced zero markets — nothing can be scanned this run"
        )

    def test_zero_census_fires_on_a_fully_active_exchange(self):
        # Nothing halted, nothing ingested — API drift (a renamed events or
        # markets key empties the ingest silently) rather than a halt, but
        # equally blind.
        assert main._blind_run_reason(0, self._ACTIVE, set()) is not None

    def test_halt_is_reported_in_preference_to_the_census(self):
        # Both causes hold during a real halt; the halt is the more specific
        # diagnosis, so that is the sentence an operator reads.
        reason = main._blind_run_reason(0, self._HALTED, {0, 1})
        assert "trading-inactive" in reason
        assert "Ingest produced zero markets" not in reason

    def test_a_run_that_ingested_something_is_never_blind(self):
        # Judged on what the fetch READ: a run that read markets is not blind
        # even when the fetch left every one of them out as unbuyable
        markets = 1
        assert main._blind_run_reason(markets, self._ACTIVE, set()) is None
        assert main._blind_run_reason(markets, None, set()) is None
        # One halted shard out of two is a PARTIAL ingest — reported by the
        # coverage check, never by this gate.
        partial = {0: {"trading_active": True}, 1: {"trading_active": False}}
        assert main._blind_run_reason(markets, partial, {1}) is None

    def test_empty_status_dict_cannot_fire_the_halt_disjunct(self):
        # fetch_shard_statuses never returns {} (it returns None for that
        # shape), but the `shard_statuses and` guard is what stops
        # set() == set({}) from reading as "every advertised shard halted".
        assert main._blind_run_reason(1, {}, set()) is None


class TestBlindRunCensusEndToEnd:
    def test_run_prod_zero_market_ingest_returns_blind_code(self, caplog):
        # An empty prod ingest with the status breakdown unavailable: the
        # all-halted disjunct cannot fire, so only the census catches it.
        with (
            patch(
                "kalshi_betting.main.read_account_balance",
                return_value=_account(MIN_BALANCE_CENTS * 10),
            ),
            patch("kalshi_betting.main.get_held_positions", side_effect=_held_positions()),
            patch("kalshi_betting.main.fetch_shard_statuses", return_value=None),
            patch("kalshi_betting.main.fetch_open_events_with_markets", side_effect=_fake_fetch([])),
            patch("kalshi_betting.main.enrich_with_orderbook_prices") as mock_enrich,
        ):
            with caplog.at_level(logging.INFO):
                code = main._run_prod(MagicMock(), _args())

        assert code == EXIT_NO_TRADEABLE_SHARDS
        assert "Ingest produced zero markets" in caplog.text
        assert mock_enrich.call_count == 0, "a blind run short-circuits before enrichment"

    def test_run_dev_zero_market_ingest_returns_blind_code(self, caplog):
        wrote: list = []
        with (
            patch("kalshi_betting.main.fetch_shard_statuses", return_value=None),
            patch("kalshi_betting.main.fetch_open_events_with_markets", side_effect=_fake_fetch([])),
            patch(
                "kalshi_betting.main.write_dev_simulation",
                side_effect=lambda *a, **k: wrote.append(a),
            ),
        ):
            with caplog.at_level(logging.INFO):
                code = main._run_dev(
                    MagicMock(),
                    SimpleNamespace(sandbox_balance=1000.0, max_horizon_days=None),
                )

        assert code == EXIT_NO_TRADEABLE_SHARDS
        assert "Ingest produced zero markets" in caplog.text
        # Same rule test_run_dev_all_shards_inactive_returns_blind_code already
        # pins for the halt path: the empty simulation file records a run that
        # SCANNED and found no pairs, never one that never looked.
        assert not wrote, "a blind run must short-circuit before the simulation write"


class TestRunDevExitCode:
    def test_run_dev_returns_ok_code(self):
        client = MagicMock()
        with (
            patch("kalshi_betting.main.fetch_shard_statuses", return_value=None),
            patch(
                "kalshi_betting.main.fetch_open_events_with_markets",
                side_effect=_fake_fetch(_stub_ingest()),
            ),
            patch("kalshi_betting.main.filter_markets_within_horizon", side_effect=lambda m, d: m),
            patch("kalshi_betting.main.find_time_series_pairs", return_value=[]),
            patch("kalshi_betting.main.enrich_with_orderbook_prices", return_value=[]),
            patch("kalshi_betting.main.write_dev_simulation", return_value="dev_sim.xlsx"),
        ):
            code = main._run_dev(client, SimpleNamespace(sandbox_balance=1000.0, max_horizon_days=None))

        assert code == EXIT_OK


# main.main() starts only from saved live defaults: config.py's, saved first
@pytest.mark.usefixtures("saved_live_defaults")
class TestMainEntryPoint:
    @patch("kalshi_betting.main.write_dev_simulation")
    @patch("kalshi_betting.main.enrich_with_orderbook_prices")
    @patch("kalshi_betting.main.find_time_series_pairs")
    @patch("kalshi_betting.main.filter_markets_within_horizon")
    @patch("kalshi_betting.main.fetch_shard_statuses", return_value=None)
    @patch("kalshi_betting.main.fetch_open_events_with_markets")
    @patch("kalshi_betting.main.build_client")
    def test_main_dev_mode_exits_ok(
        self,
        mock_build_client,
        mock_fetch,
        mock_shard_statuses,
        mock_filter_horizon,
        mock_find_ts,
        mock_enrich,
        mock_write_sim,
        tmp_path,
        monkeypatch,
    ):
        mock_build_client.return_value = MagicMock()
        mock_fetch.side_effect = _fake_fetch(_stub_ingest())
        mock_filter_horizon.side_effect = lambda m, d: m
        mock_find_ts.return_value = []
        mock_enrich.return_value = []
        mock_write_sim.return_value = "dev_sim.xlsx"

        # main() configures logging with a FileHandler under PROJECT_ROOT —
        # point that at tmp_path so this test never touches the real
        # repo-root kalshi_arb.log.
        monkeypatch.setattr(main, "PROJECT_ROOT", tmp_path)
        monkeypatch.setattr(sys, "argv", ["kalshi_betting.main", "--mode", "dev"])

        with pytest.raises(SystemExit) as exc_info:
            main.main()

        assert exc_info.value.code == EXIT_OK

    @patch("kalshi_betting.main.read_account_balance")
    @patch("kalshi_betting.main.build_client")
    def test_main_prod_mode_low_balance_exits_skip_code(
        self, mock_build_client, mock_read_balance, tmp_path, monkeypatch,
    ):
        mock_build_client.return_value = MagicMock()
        mock_read_balance.return_value = _account(MIN_BALANCE_CENTS - 1)

        monkeypatch.setattr(main, "PROJECT_ROOT", tmp_path)
        monkeypatch.setattr(sys, "argv", ["kalshi_betting.main", "--mode", "prod"])

        with pytest.raises(SystemExit) as exc_info:
            main.main()

        assert exc_info.value.code == EXIT_SKIPPED_LOW_BALANCE
        assert exc_info.value.code == 10

    @patch("kalshi_betting.main.fetch_open_events_with_markets", side_effect=_fake_fetch([]))
    @patch("kalshi_betting.main.fetch_shard_statuses")
    @patch("kalshi_betting.main.get_held_positions", side_effect=_held_positions())
    @patch("kalshi_betting.main.read_account_balance")
    @patch("kalshi_betting.main.build_client")
    def test_main_prod_mode_blind_run_exits_no_tradeable_shards_code(
        self, mock_build_client, mock_read_balance, mock_held, mock_shard_statuses,
        mock_fetch, tmp_path, monkeypatch,
    ):
        # _run_prod's exit-30 return is covered directly elsewhere, but nothing
        # asserted that main() actually propagates it to sys.exit — and that
        # process code is the ONLY signal scheduler.run_job has that the weekly
        # slot went unscanned rather than merely finding no edge (TS-01).
        mock_build_client.return_value = MagicMock()
        mock_read_balance.return_value = _account(MIN_BALANCE_CENTS * 10)
        # Every advertised shard halted: ingest drops every market, so nothing
        # could be scanned this run.
        mock_shard_statuses.return_value = {
            0: {"exchange_index": 0, "trading_active": False},
            1: {"exchange_index": 1, "trading_active": False},
        }

        monkeypatch.setattr(main, "PROJECT_ROOT", tmp_path)
        monkeypatch.setattr(
            sys, "argv", ["kalshi_betting.main", "--mode", "prod", "--dry-run"],
        )

        with pytest.raises(SystemExit) as exc_info:
            main.main()

        assert exc_info.value.code == EXIT_NO_TRADEABLE_SHARDS
        assert exc_info.value.code == 30


@pytest.mark.usefixtures("saved_live_defaults")
class TestRunLock:
    """
    main() holds the machine-wide live-run lock (run_lock) through a
    production run that sends orders, from before it builds a client until the
    run mode returns or raises, and stops with EXIT_RUN_IN_PROGRESS, before
    building a client, when another run still holds it. A prod dry run and a
    dev run neither take the lock nor wait for it. tests/conftest.py's
    _isolate_live_runs points the lock at this test's tmp_path and shortens
    the wait, so holding it here (run_lock.acquire on a second open of the
    file, which an flock refuses even within one process) stands in for
    another run on the machine.
    """

    def test_a_held_lock_stops_a_production_run_before_any_client(self, monkeypatch, caplog):
        holder = run_lock.acquire()
        try:
            with caplog.at_level(logging.INFO):
                seen = _main_with(monkeypatch, ["--mode", "prod"])
        finally:
            os.close(holder)
        assert seen["code"] == EXIT_RUN_IN_PROGRESS == 50
        # Logged (the WARNING lands in kalshi_arb.log), then stopped: no
        # client, no run mode, no request
        assert seen["logging_set_up"] is True
        assert seen["client_built"] is False
        assert "mode" not in seen
        warned = [r for r in caplog.records if r.levelno == logging.WARNING
                  and "Another live trading run is in progress" in r.getMessage()]
        assert len(warned) == 1
        message = warned[0].getMessage()
        assert f"process {os.getpid()} in {config.PROJECT_ROOT}, since " in message
        assert "without contacting Kalshi" in message
        assert f"(exit {EXIT_RUN_IN_PROGRESS})" in message

    def test_two_production_runs_in_one_process_each_take_the_lock(self, monkeypatch):
        seen_during_run = []

        def prod_run(client, args, settings, reference, report=None, model=None):
            """
            Record whether the lock is held while the run mode runs, and by whom.

            Args:
                client: The client main() built.
                args (argparse.Namespace): The parsed flags.
                settings (LiveSettings): The run's settings.
                reference (LiveSettings): The saved defaults they were built from.
                report (reporter.RunReport | None): The run report (unused).

            Returns:
                int: EXIT_OK.
            """
            seen_during_run.append((run_lock.held(), run_lock.holder().pid))
            return EXIT_OK

        first = _main_with(monkeypatch, ["--mode", "prod"], _run_prod=prod_run)
        second = _main_with(monkeypatch, ["--mode", "prod"], _run_prod=prod_run)
        assert first["code"] == second["code"] == EXIT_OK
        # Held through each run, by this process, and released after each
        assert seen_during_run == [(True, os.getpid()), (True, os.getpid())]
        assert run_lock.held() is False

    def test_a_run_that_raises_still_releases_the_lock(self, monkeypatch):
        def failing_run(client, args, settings, reference, report=None, model=None):
            """
            Fail the way an unhandled error in the run mode would.

            Args:
                client: The client main() built.
                args (argparse.Namespace): The parsed flags.
                settings (LiveSettings): The run's settings.
                reference (LiveSettings): The saved defaults they were built from.
                report (reporter.RunReport | None): The run report (unused).

            Raises:
                RuntimeError: Always.
            """
            raise RuntimeError("run failed")

        with pytest.raises(RuntimeError, match="run failed"):
            _main_with(monkeypatch, ["--mode", "prod"], _run_prod=failing_run)
        assert run_lock.held() is False

    @pytest.mark.parametrize("argv", [["--mode", "prod", "--dry-run"], ["--mode", "dev"],
                                      ["--mode", "dev", "--dry-run"]],
                             ids=["prod-dry-run", "dev", "dev-dry-run"])
    def test_a_run_that_sends_no_orders_neither_takes_nor_waits_for_the_lock(
        self, monkeypatch, argv,
    ):
        # Another run holds the lock, and taking it would fail this test
        holder = run_lock.acquire()

        def no_acquire() -> int | None:
            """
            Stand in for run_lock.acquire, which a run that sends no orders never calls.

            Returns:
                int | None: Never returns.

            Raises:
                AssertionError: Always, so the test fails if the run takes the lock.
            """
            raise AssertionError("a run that sends no orders took the live-run lock")

        monkeypatch.setattr(run_lock, "acquire", no_acquire)
        try:
            seen = _main_with(monkeypatch, argv)
        finally:
            os.close(holder)
        assert seen["code"] == EXIT_OK
        assert seen["client_built"] is True
        assert seen["mode"] == argv[1]

    def test_an_unwritable_lock_folder_stops_the_run_with_an_error(self, monkeypatch, tmp_path):
        # Not EXIT_RUN_IN_PROGRESS, which the scheduler counts as a done slot:
        # the error propagates and the interpreter exits 1
        locked = tmp_path / "read-only"
        locked.mkdir()
        locked.chmod(0o500)
        monkeypatch.setattr(config, "LIVE_RUN_LOCK_FILE", locked / "sub" / "live_run.lock")
        built = []
        try:
            with pytest.raises(PermissionError):
                _main_with(monkeypatch, ["--mode", "prod"],
                           build_client=lambda mode: built.append(mode))
        finally:
            locked.chmod(0o700)
        assert built == []


@pytest.mark.usefixtures("saved_live_defaults")
class TestKeepMacAwake:
    """
    A real-money production run, once it holds the live-run lock and before
    it builds a client, starts config.KEEP_AWAKE_COMMAND (macOS's caffeinate
    -i) with -w and its own process id, so the Mac does not idle to sleep
    until the run's process exits; it never waits for it or stops it, and
    checks once, as the run ends, whether it has already exited (one WARNING
    if so). A run that sends no orders, or one the lock refuses, starts
    nothing. A command that cannot start is one WARNING, and the run goes
    on. Every Popen here
    is a mock (tests/conftest.py's _no_keep_awake_process puts a stand-in
    there for every other test), so no test starts a process.
    """

    @staticmethod
    def _popen(**kwargs) -> MagicMock:
        """
        Build a mock Popen whose process has a pid, is still running and records every call.

        Args:
            **kwargs: Passed to MagicMock (side_effect, say).

        Returns:
            MagicMock: The mock Popen; its return_value is the process.
        """
        popen = MagicMock(**kwargs)
        popen.return_value.pid = 4321
        popen.return_value.poll.return_value = None
        return popen

    def test_the_command_is_caffeinate_holding_off_idle_sleep(self):
        assert config.KEEP_AWAKE_COMMAND == ("/usr/bin/caffeinate", "-i")
        # main binds it by value, so its binding is what runs
        assert main.KEEP_AWAKE_COMMAND is config.KEEP_AWAKE_COMMAND

    def test_a_real_money_run_starts_it_once_and_never_waits_on_or_stops_it(
        self, monkeypatch, caplog,
    ):
        popen = self._popen()
        held_at_start = []
        popen.side_effect = lambda *a, **k: (held_at_start.append(run_lock.held()),
                                             popen.return_value)[1]
        with caplog.at_level(logging.INFO):
            seen = _main_with(monkeypatch, ["--mode", "prod"], Popen=popen)
        assert seen["code"] == EXIT_OK and seen["client_built"] is True
        command = [*config.KEEP_AWAKE_COMMAND, "-w", str(os.getpid())]
        assert popen.call_args_list == [((command,), {
            "stdin": main.DEVNULL, "stdout": main.DEVNULL, "stderr": main.DEVNULL,
            "close_fds": True, "start_new_session": True})]
        assert main.DEVNULL == subprocess.DEVNULL
        # Started while the run held the lock
        assert held_at_start == [True]
        # One check that it has not ended early, which never blocks; nothing
        # waits for it or stops it: it ends with the run's process
        assert popen.return_value.method_calls == [mock_call.poll()]
        lines = [r.getMessage() for r in caplog.records
                 if "Keeping the Mac from idling to sleep" in r.getMessage()]
        assert lines == ["Keeping the Mac from idling to sleep while this run lasts "
                         f"({config.KEEP_AWAKE_COMMAND[0]}, pid 4321)"]
        assert not [r for r in caplog.records if r.levelno >= logging.WARNING
                    and ("idling to sleep" in r.getMessage() or "caffeinate" in r.getMessage())]

    def test_a_caffeinate_that_ended_early_is_one_warning_in_the_result(
        self, monkeypatch, caplog, tmp_path,
    ):
        popen = self._popen()
        popen.return_value.poll.return_value = 1
        popen.return_value.returncode = 1
        path = tmp_path / "result.json"
        with caplog.at_level(logging.INFO):
            seen = _main_with(monkeypatch, ["--mode", "prod", "--result-file", str(path)],
                              Popen=popen)
        assert seen["code"] == EXIT_OK
        assert popen.return_value.method_calls == [mock_call.poll()]
        text = ("caffeinate ended before this run did (exit code 1): idle sleep could pause "
                "the run after that")
        assert [r.getMessage() for r in caplog.records
                if r.levelno == logging.WARNING and "caffeinate" in r.getMessage()] == [text]
        # The result file keeps each line with its level in front
        assert [w for w in _read_result(path)["warnings"] if "caffeinate" in w] == [
            f"WARNING: {text}"]

    @pytest.mark.parametrize("argv", [["--mode", "prod", "--dry-run"], ["--mode", "dev"],
                                      ["--mode", "dev", "--dry-run"]],
                             ids=["prod-dry-run", "dev", "dev-dry-run"])
    def test_a_run_that_sends_no_orders_starts_nothing(self, monkeypatch, argv):
        popen = self._popen()
        seen = _main_with(monkeypatch, argv, Popen=popen)
        assert seen["code"] == EXIT_OK and seen["mode"] == argv[1]
        popen.assert_not_called()

    def test_a_run_the_lock_refuses_starts_nothing(self, monkeypatch):
        popen = self._popen()
        holder = run_lock.acquire()
        try:
            seen = _main_with(monkeypatch, ["--mode", "prod"], Popen=popen)
        finally:
            os.close(holder)
        assert seen["code"] == EXIT_RUN_IN_PROGRESS
        popen.assert_not_called()

    @pytest.mark.parametrize("error", [
        FileNotFoundError(2, "No such file or directory"),
        PermissionError(13, "Permission denied"),
        OSError(35, "Resource temporarily unavailable"),
    ], ids=["missing", "not-allowed", "other-os-error"])
    def test_a_command_that_cannot_start_is_one_warning_and_the_run_goes_on(
        self, monkeypatch, caplog, error,
    ):
        popen = self._popen(side_effect=error)
        with caplog.at_level(logging.INFO):
            seen = _main_with(monkeypatch, ["--mode", "prod"], Popen=popen)
        assert seen["code"] == EXIT_OK
        assert seen["client_built"] is True and seen["mode"] == "prod"
        popen.assert_called_once()
        warned = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING
                  and ("idling to sleep" in r.getMessage() or "caffeinate" in r.getMessage())]
        assert warned == [
            "Could not keep the Mac from idling to sleep during this run "
            f"({type(error).__name__}: {error}): idle sleep can pause it, between a pair's "
            "two orders too, until the Mac wakes"]
        assert not [r for r in caplog.records
                    if "Keeping the Mac from idling to sleep" in r.getMessage()]

    def test_a_caffeinate_that_never_started_is_not_checked_at_the_end(
        self, monkeypatch, caplog, tmp_path,
    ):
        popen = self._popen(side_effect=FileNotFoundError(2, "No such file or directory"))
        path = tmp_path / "result.json"
        with caplog.at_level(logging.INFO):
            seen = _main_with(monkeypatch, ["--mode", "prod", "--result-file", str(path)],
                              Popen=popen)
        assert seen["code"] == EXIT_OK
        popen.return_value.poll.assert_not_called()
        assert not [r for r in caplog.records if "ended before this run" in r.getMessage()]
        warnings = _read_result(path)["warnings"]
        assert [w for w in warnings if "idling to sleep" in w or "caffeinate" in w] == [
            "WARNING: Could not keep the Mac from idling to sleep during this run "
            "(FileNotFoundError: "
            "[Errno 2] No such file or directory): idle sleep can pause it, between a "
            "pair's two orders too, until the Mac wakes"]

    def test_it_starts_after_the_lock_and_before_any_request(self, monkeypatch):
        # The order of the steps, up to the first market fetch, where the run
        # is stopped
        steps = []

        class _Stop(Exception):
            """Ends the run at its first market fetch."""

        real_acquire = run_lock.acquire

        def acquire() -> int | None:
            """
            Take the real (redirected) lock and record the step.

            Returns:
                int | None: The lock's file descriptor.
            """
            steps.append("lock")
            return real_acquire()

        def popen(*args, **kwargs):
            """
            Record the keep-awake start.

            Returns:
                MagicMock: A process with a pid.
            """
            steps.append("keep awake")
            return MagicMock(pid=4321, **{"poll.return_value": None})

        def client(mode):
            """
            Record the client build.

            Returns:
                MagicMock: The client.
            """
            steps.append("client")
            return MagicMock()

        def balance(client):
            """
            Record the balance read, the run's first request.

            Returns:
                AccountBalance: Enough to trade.
            """
            steps.append("balance read")
            return _account(MIN_BALANCE_CENTS * 10)

        def fetch(*args, **kwargs):
            """
            Record the first market fetch and stop the run there.

            Raises:
                _Stop: Always.
            """
            steps.append("market fetch")
            raise _Stop

        monkeypatch.setattr(run_lock, "acquire", acquire)
        monkeypatch.setattr(main, "Popen", popen)
        monkeypatch.setattr(main, "build_client", client)
        monkeypatch.setattr(main, "read_account_balance", balance)
        monkeypatch.setattr(main, "get_held_positions", _held_positions())
        monkeypatch.setattr(main, "fetch_shard_statuses", lambda *a, **k: None)
        monkeypatch.setattr(main, "fetch_open_events_with_markets", fetch)
        monkeypatch.setattr(main, "_setup_logging", lambda path: None)
        monkeypatch.setattr(sys, "argv", ["kalshi_betting.main", "--mode", "prod"])
        with pytest.raises(_Stop):
            main.main()
        assert steps[:4] == ["lock", "keep awake", "client", "balance read"]
        assert steps[-1] == "market fetch" and steps.count("keep awake") == 1

    def test_every_test_gets_a_stand_in_that_starts_nothing(self):
        # tests/conftest.py's _no_keep_awake_process, in force for this test
        # too; called with a harmless command, never caffeinate's
        assert main.Popen is conftest._NoKeepAwakeProcess
        process = main.Popen(["/usr/bin/true"], stdin=subprocess.DEVNULL)
        assert process.pid == 99_999_999
        assert process.poll() is None and process.returncode is None

    def test_main_starts_no_other_process_and_calls_popen_by_its_name(self):
        # conftest's stand-in replaces main.Popen; a process started any other
        # way would get past it
        tree = ast.parse(inspect.getsource(main))
        imports = [node for node in ast.walk(tree)
                   if isinstance(node, (ast.Import, ast.ImportFrom))]
        whole = {alias.name.split(".")[0] for node in imports if isinstance(node, ast.Import)
                 for alias in node.names}
        named = {(node.module or "").split(".")[0] for node in imports
                 if isinstance(node, ast.ImportFrom) and node.level == 0}
        # No module whose job includes starting processes, whole or by name
        assert not (whole | named) & {"pty", "multiprocessing", "asyncio", "concurrent",
                                      "ctypes"}
        assert "subprocess" not in whole
        # From subprocess, exactly DEVNULL and Popen, never renamed
        assert sorted((alias.name, alias.asname) for node in imports
                      if isinstance(node, ast.ImportFrom) and node.module == "subprocess"
                      for alias in node.names) == [("DEVNULL", None), ("Popen", None)]
        # Nothing taken from os by name, and none of os's process starters used
        assert not [node for node in imports
                    if isinstance(node, ast.ImportFrom) and node.module == "os"]
        assert not [node for node in ast.walk(tree) if isinstance(node, ast.Attribute)
                    and isinstance(node.value, ast.Name) and node.value.id == "os"
                    and node.attr.startswith(("system", "spawn", "posix_spawn", "exec",
                                              "popen", "fork"))]
        calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                 and isinstance(node.func, ast.Name) and node.func.id == "Popen"]
        assert len(calls) == 1


def _read_result(path: pathlib.Path) -> dict:
    """
    Parse a run result file as strict JSON.

    Args:
        path (pathlib.Path): The result file.

    Returns:
        dict: The parsed record.

    Raises:
        AssertionError: If the file holds NaN or an infinity, which strict JSON has not.
    """
    def refuse(token):
        """
        Fail on a constant strict JSON has not.

        Args:
            token (str): "NaN", "Infinity" or "-Infinity".

        Raises:
            AssertionError: Always.
        """
        raise AssertionError(f"the run result is not strict JSON: {token}")

    return json.loads(path.read_text(encoding="utf-8"), parse_constant=refuse)


def _no_report_handler() -> bool:
    """
    Whether the root logger carries no run-report handler.

    Returns:
        bool: True when no reporter.RunReportHandler is attached to the root logger.
    """
    return not any(isinstance(h, main.RunReportHandler) for h in logging.getLogger().handlers)


# Kalshi's /series listing as load_series_categories returns it (series
# ticker -> (category, tags)), filing make_spec()'s pair (series KXRAIN)
_RESULT_FILE_LISTING = {"KXRAIN": ("Climate and Weather", ("Rain", "Weather")),
                        "KXOTHER": ("Sports", ("Soccer",))}

# The record make_spec()'s pair gives in a run result: a time-series pair
# buying YES on A at pA and NO on B at nB, five contracts a side, filed by
# _RESULT_FILE_LISTING under its series' category and first tag
_MAKE_SPEC_TRADE = {
    "pair_type": "time_series", "title": "Test pair",
    "a": {"ticker": "TICK-A", "market": "Market A", "side": "yes", "count": 5, "price": 0.3},
    "b": {"ticker": "TICK-B", "market": "Market B", "side": "no", "count": 5, "price": 0.4},
    "cost_with_fees": 2.3, "profit_if_won": 0.5, "adds_to_held": None,
    "category": "Climate and Weather", "tag": "Rain",
}


def _peak_lines(records) -> list:
    """
    Return the run's memory lines as (label, detail suffix, level) tuples, in order.

    Args:
        records (list[logging.LogRecord]): The run's log records.

    Returns:
        list[tuple[str, str, int]]: One tuple per "Peak RSS" line.
    """
    return [(r.args[0], r.args[2], r.levelno) for r in records
            if r.getMessage().startswith("Peak RSS")]


def _broken_getrusage(_who):
    """
    Fail the way a broken memory read would.

    Args:
        _who (int): Which process to read (ignored).

    Raises:
        OSError: Always.
    """
    raise OSError("getrusage failed")


@pytest.mark.usefixtures("saved_live_defaults")
class TestPeakMemoryLines:
    """
    Every live run logs its peak memory (memory_use.log_peak_rss): after the
    market fetch, beside the numbers of markets read and kept; after pair finding; and
    once at the end of main(), whatever the outcome. The lines never change an
    exit code, even when the memory read fails, and the end line is a WARNING
    at or above main.LIVE_PEAK_RSS_WARN_MIB, which then reaches the run result.
    """

    def test_a_dev_run_logs_the_fetch_and_pair_finding_lines(self, caplog):
        ingest = _stub_ingest()
        with (
            patch("kalshi_betting.main.fetch_shard_statuses", return_value=None),
            patch("kalshi_betting.main.fetch_open_events_with_markets",
                  side_effect=_fake_fetch(ingest)),
            patch("kalshi_betting.main.filter_markets_within_horizon", side_effect=lambda m, d: m),
            patch("kalshi_betting.main.find_time_series_pairs", return_value=[]),
            patch("kalshi_betting.main.enrich_with_orderbook_prices", return_value=[]),
            patch("kalshi_betting.main.write_dev_simulation", return_value="dev_sim.xlsx"),
            caplog.at_level(logging.INFO),
        ):
            code = main._run_dev(MagicMock(),
                                 SimpleNamespace(sandbox_balance=1000.0, max_horizon_days=None))
        assert code == EXIT_OK
        assert _peak_lines(caplog.records) == [
            ("after the market fetch", f" ({len(ingest)} markets read, {len(ingest)} kept)",
             logging.INFO),
            ("after pair finding", " (0 pairs found)", logging.INFO),
        ]

    def test_a_prod_dry_run_logs_all_three_lines_in_order(self, monkeypatch, tmp_path, caplog):
        seen, _, records = TestResultFile._run(
            TestResultFile(), monkeypatch, tmp_path, caplog, dry_run=True, status="simulated",
            result_file=False)
        assert seen["code"] == EXIT_OK
        assert _peak_lines(records) == [
            ("after the market fetch",
             f" ({len(_stub_ingest())} markets read, {len(_stub_ingest())} kept)", logging.INFO),
            ("after pair finding", " (1 pairs found)", logging.INFO),
            ("at the end of the run", " (exit 0)", logging.INFO),
        ]
        # Both of the run's own lines come before anything is sent
        messages = [r.getMessage() for r in records]
        pairs_at = next(i for i, m in enumerate(messages)
                        if m.startswith("Peak RSS after pair finding"))
        assert pairs_at < messages.index("[DRY RUN] No orders were actually submitted.")

    def test_a_prod_run_that_searched_no_time_series_says_so(
        self, monkeypatch, tmp_path, caplog,
    ):
        seen, _, records = TestResultFile._run(
            TestResultFile(), monkeypatch, tmp_path, caplog, dry_run=True, status="simulated",
            result_file=False,
            resolve_held_ladders=lambda client, markets, held, *, labels_out=None: None)
        assert seen["code"] == EXIT_TIME_SERIES_SKIPPED
        assert ("after pair finding", " (time-series not searched)", logging.INFO) \
            in _peak_lines(records)

    def test_a_blind_prod_run_logs_the_fetch_line_only(self, caplog):
        with (
            patch("kalshi_betting.main.read_account_balance",
                  return_value=_account(MIN_BALANCE_CENTS * 10)),
            patch("kalshi_betting.main.get_held_positions", side_effect=_held_positions()),
            patch("kalshi_betting.main.fetch_shard_statuses", return_value=None),
            patch("kalshi_betting.main.fetch_open_events_with_markets",
                  side_effect=_fake_fetch([])),
            caplog.at_level(logging.INFO),
        ):
            code = main._run_prod(MagicMock(), _args())
        assert code == EXIT_NO_TRADEABLE_SHARDS
        assert _peak_lines(caplog.records) == [
            ("after the market fetch", " (0 markets read, 0 kept)", logging.INFO)]

    @staticmethod
    def _fetch_reading(read: int, markets: list, *, fill: bool = True):
        """
        Build a fetch stand-in that reports `read` markets read but returns `markets`.

        Like the real fetch, it fills ingest_out with what it read, the
        markets it left out included; with fill=False it leaves ingest_out
        empty, as a fetch that failed to report would.

        Args:
            read (int): How many markets the fetch says it read.
            markets (list): The markets it keeps and returns.
            fill (bool): Whether to fill ingest_out at all.

        Returns:
            Callable: A function with the fetch's signature.
        """
        def fetch(client, inactive_shards=None, **kwargs):
            """
            Report `read` markets read and return the kept ones.

            Args:
                client: The client (unused).
                inactive_shards (set | None): Shards left out (unused).
                **kwargs: The fetch's keywords; ingest_out is filled when given.

            Returns:
                list: The kept markets.
            """
            ingest = kwargs.get("ingest_out")
            if fill and ingest is not None:
                ingest["read"] = read
                ingest["read_shards"] = {m.exchange_index for m in markets}
                ingest["never_paired"] = read - len(markets)
            return markets
        return fetch

    def test_the_fetch_line_shows_markets_read_and_kept_in_dev(self, caplog):
        kept = _stub_ingest()
        with (
            patch("kalshi_betting.main.fetch_shard_statuses", return_value=None),
            patch("kalshi_betting.main.fetch_open_events_with_markets",
                  side_effect=self._fetch_reading(len(kept) + 7, kept)),
            patch("kalshi_betting.main.filter_markets_within_horizon", side_effect=lambda m, d: m),
            patch("kalshi_betting.main.find_time_series_pairs", return_value=[]),
            patch("kalshi_betting.main.enrich_with_orderbook_prices", return_value=[]),
            patch("kalshi_betting.main.write_dev_simulation", return_value="dev_sim.xlsx"),
            caplog.at_level(logging.INFO),
        ):
            main._run_dev(MagicMock(),
                          SimpleNamespace(sandbox_balance=1000.0, max_horizon_days=None))
        assert _peak_lines(caplog.records)[0] == (
            "after the market fetch", f" ({len(kept) + 7} markets read, {len(kept)} kept)",
            logging.INFO)

    def test_the_fetch_line_shows_markets_read_and_kept_in_prod(
        self, monkeypatch, tmp_path, caplog,
    ):
        kept = _stub_ingest()
        _, _, records = TestResultFile._run(
            TestResultFile(), monkeypatch, tmp_path, caplog, dry_run=True, status="simulated",
            result_file=False,
            fetch_open_events_with_markets=self._fetch_reading(10, kept))
        assert _peak_lines(records)[0] == (
            "after the market fetch", f" (10 markets read, {len(kept)} kept)", logging.INFO)

    def test_a_fetch_that_reports_nothing_still_gets_its_memory_line(self, caplog):
        # The memory line reads the count softly; the run's own next use of the
        # count is what stops on a fetch that reported nothing
        with (
            patch("kalshi_betting.main.read_account_balance",
                  return_value=_account(MIN_BALANCE_CENTS * 10)),
            patch("kalshi_betting.main.get_held_positions", side_effect=_held_positions()),
            patch("kalshi_betting.main.fetch_shard_statuses", return_value=None),
            patch("kalshi_betting.main.fetch_open_events_with_markets",
                  side_effect=self._fetch_reading(0, [], fill=False)),
            caplog.at_level(logging.INFO),
            pytest.raises(KeyError),
        ):
            main._run_prod(MagicMock(), _args())
        assert _peak_lines(caplog.records) == [
            ("after the market fetch", " (? markets read, 0 kept)", logging.INFO)]

    def test_a_low_balance_run_logs_only_the_end_line(self, monkeypatch, caplog):
        with caplog.at_level(logging.INFO):
            seen = _main_with(
                monkeypatch, ["--mode", "prod"], _run_prod=main._run_prod,
                read_account_balance=lambda client: _account(MIN_BALANCE_CENTS - 1))
        assert seen["code"] == EXIT_SKIPPED_LOW_BALANCE
        assert _peak_lines(caplog.records) == [
            ("at the end of the run", f" (exit {EXIT_SKIPPED_LOW_BALANCE})", logging.INFO)]

    @pytest.mark.parametrize("mode", ["dev", "prod", "prod-dry-run"])
    @pytest.mark.parametrize("code", [EXIT_OK, EXIT_SKIPPED_LOW_BALANCE,
                                      EXIT_TRADES_NEED_ATTENTION, EXIT_NO_TRADEABLE_SHARDS,
                                      EXIT_TIME_SERIES_SKIPPED])
    def test_every_exit_code_passes_through_with_one_end_line(
        self, monkeypatch, caplog, mode, code,
    ):
        argv = {"dev": ["--mode", "dev"], "prod": ["--mode", "prod"],
                "prod-dry-run": ["--mode", "prod", "--dry-run"]}[mode]
        with caplog.at_level(logging.INFO):
            seen = _main_with(monkeypatch, argv, _run_dev=lambda *a, **k: code,
                              _run_prod=lambda *a, **k: code)
        assert seen["code"] == code
        assert _peak_lines(caplog.records) == [
            ("at the end of the run", f" (exit {code})", logging.INFO)]

    @pytest.mark.parametrize("code", [EXIT_OK, EXIT_SKIPPED_LOW_BALANCE,
                                      EXIT_TRADES_NEED_ATTENTION, EXIT_NO_TRADEABLE_SHARDS,
                                      EXIT_TIME_SERIES_SKIPPED])
    def test_a_failed_memory_read_changes_no_exit_code(self, monkeypatch, caplog, code):
        monkeypatch.setattr(memory_use, "resource",
                            SimpleNamespace(RUSAGE_SELF=0, getrusage=_broken_getrusage))
        with caplog.at_level(logging.INFO):
            seen = _main_with(monkeypatch, ["--mode", "prod"],
                              _run_prod=lambda *a, **k: code)
        assert seen["code"] == code
        assert not _peak_lines(caplog.records)

    def test_a_lock_refusal_logs_the_end_line(self, monkeypatch, caplog):
        holder = run_lock.acquire()
        try:
            with caplog.at_level(logging.INFO):
                seen = _main_with(monkeypatch, ["--mode", "prod"])
        finally:
            os.close(holder)
        assert seen["code"] == EXIT_RUN_IN_PROGRESS
        assert _peak_lines(caplog.records) == [
            ("at the end of the run", f" (exit {EXIT_RUN_IN_PROGRESS})", logging.INFO)]

    def test_a_run_that_raises_logs_the_end_line_and_still_raises(self, monkeypatch, caplog):
        def failing_run(client, args, settings, reference, report=None, model=None):
            """
            Fail the way an unhandled error in the run mode would.

            Args:
                client: The client main() built.
                args (argparse.Namespace): The parsed flags.
                settings (LiveSettings): The run's settings.
                reference (LiveSettings): The saved defaults they were built from.
                report (reporter.RunReport | None): The run report (unused).

            Raises:
                RuntimeError: Always.
            """
            raise RuntimeError("run failed")

        with caplog.at_level(logging.INFO), pytest.raises(RuntimeError, match="run failed"):
            _main_with(monkeypatch, ["--mode", "prod"], _run_prod=failing_run)
        assert _peak_lines(caplog.records) == [
            ("at the end of the run", " (stopped by an error)", logging.INFO)]

    def test_a_peak_at_the_warning_level_is_a_warning_in_the_run_result(
        self, monkeypatch, tmp_path, caplog,
    ):
        seen, result, records = TestResultFile._run(
            TestResultFile(), monkeypatch, tmp_path, caplog, dry_run=True, status="simulated",
            LIVE_PEAK_RSS_WARN_MIB=0)
        assert seen["code"] == EXIT_OK
        lines = _peak_lines(records)
        # Only the end line is checked against the level
        assert [level for _, _, level in lines] == [logging.INFO, logging.INFO, logging.WARNING]
        (end,) = [r.getMessage() for r in records
                  if r.getMessage().startswith("Peak RSS at the end of the run")]
        assert end.endswith("(exit 0), at or above the 0 MiB warning level: "
                            "a machine with little memory may stop a run")
        # The run result keeps each WARNING line with its level in front
        assert f"WARNING: {end}" in result["warnings"]

    def test_with_the_level_off_the_run_result_has_no_memory_warning(
        self, monkeypatch, tmp_path, caplog,
    ):
        _, result, _ = TestResultFile._run(
            TestResultFile(), monkeypatch, tmp_path, caplog, dry_run=True, status="simulated",
            LIVE_PEAK_RSS_WARN_MIB=None)
        assert not [w for w in result["warnings"] if "Peak RSS" in w]


@pytest.mark.usefixtures("saved_live_defaults")
class TestResultFile:
    """
    main.py --result-file writes what a production run did as JSON, however
    it ends once logging is set up: one test per way _run_prod ends, each
    checking the exit code, the message (the line the run logged, word for
    word), the trades and the balances; then an exception, a run stopped
    while sending orders, an undescribable pair, the Kalshi category and tag
    each trade is filed under (Kalshi's /series listing, read once by every
    run, right after the market fetch), a lock refusal, a usage
    error (exit 2, no file, an older one removed), the flag in dev, no flag,
    and the handler's removal.
    """

    # The balance before trading and after it, in cents
    _BEFORE = 100_000
    _AFTER = 99_000

    def _run(self, monkeypatch, tmp_path, caplog, *, dry_run=False, status="executed",
             error=None, sent=None, argv=(), result_file=True,
             **stubs) -> tuple[dict, dict | None, list]:
        """
        Run main.main() in production with --result-file and every request stubbed.

        By default one pair the time-series finder found (make_spec's) is
        sized, passes every check and ends with the given status, and
        Kalshi's /series listing is _RESULT_FILE_LISTING. Each keyword in
        stubs replaces one of main's names for this run.

        Args:
            monkeypatch (pytest.MonkeyPatch): For the stubs.
            tmp_path (pathlib.Path): Where the result file goes.
            caplog (pytest.LogCaptureFixture): Captures the run's log lines.
            dry_run (bool): Pass --dry-run.
            status (str): The status execute_trades gives each pair.
            error (str | None): The error execute_trades gives each pair.
            sent (bool | None): Whether execute_trades says each pair sent an
                order; None says so for every status but "simulated", as the
                trader does for a pair it took to its orders.
            argv (tuple): More command-line flags, e.g. ("--exclude-category", "Sports").
            result_file (bool): Pass --result-file; without it no file is read back.
            **stubs: main's names to replace, e.g. read_account_balance=...

        Returns:
            tuple[dict, dict | None, list]: What _main_with saw, the parsed
                result file (None without --result-file), and the run's log
                records.
        """
        spec = make_spec()
        path = tmp_path / "result.json"
        balances = iter([_account(self._BEFORE), _account(self._AFTER)])
        logged = []
        patches = {
            "_run_prod": main._run_prod,
            "read_account_balance": lambda client: next(balances),
            "get_held_positions": _held_positions(),
            "fetch_shard_statuses": lambda client: None,
            "fetch_open_events_with_markets": _fake_fetch(_stub_ingest()),
            "resolve_held_ladders":
                lambda client, markets, held, *, labels_out=None: frozenset(),
            "filter_markets_within_horizon": lambda markets, days: markets,
            "find_time_series_pairs": lambda *a, **k: [spec.pair],
            "enrich_with_orderbook_prices":
                lambda client, pairs, value, *, settings, cash_cents: pairs,
            "compute_trade": lambda pair, value, *, settings, cash_cents: spec,
            "select_portfolio": lambda specs, cash, *, pair_choice, held_ladders: specs,
            "pre_execution_check": lambda client, portfolio, *, settings: portfolio,
            "ensure_shard_collateral":
                lambda client, portfolio, balances, statuses, *, dry_run, unconfirmed_out=None: portfolio,
            "execute_trades": lambda client, portfolio, *, dry_run: [
                TradeResult(spec=s, status=status, error=error,
                            sent=status != "simulated" if sent is None else sent)
                for s in portfolio],
            "append_to_prod_log": lambda *a, **k: logged.append(a) or pathlib.Path("/fake"),
            # Kalshi's /series listing, which the run reads to file each trade
            "load_series_categories": lambda client: _RESULT_FILE_LISTING,
        }
        patches.update(stubs)
        argv = (["--mode", "prod"] + (["--result-file", str(path)] if result_file else [])
                + (["--dry-run"] if dry_run else []) + list(argv))
        with caplog.at_level(logging.INFO):
            seen = _main_with(monkeypatch, argv, **patches)
        assert _no_report_handler()
        seen["trade_log_calls"] = logged
        return seen, _read_result(path) if result_file else None, list(caplog.records)

    @staticmethod
    def _logged_once(records, message: str, level: int) -> None:
        """
        Assert the result's message is exactly one line the run logged, at that level.

        Args:
            records (list[logging.LogRecord]): The run's log records.
            message (str): The result's message.
            level (int): The level it must have been logged at.
        """
        matches = [r for r in records if r.getMessage() == message]
        assert len(matches) == 1, message
        assert matches[0].levelno == level

    @staticmethod
    def _trade(status: str, error=None, sent=None) -> dict:
        """
        The run result's record of make_spec()'s pair with this outcome.

        Args:
            status (str): The trader's status.
            error (str | None): The trader's error.
            sent (bool | None): Whether it sent an order; None is True for
                every status but "simulated", as _run's default.

        Returns:
            dict: The trade as the result file holds it.
        """
        return {"status": status, "error": error, **_MAKE_SPEC_TRADE,
                "sent": status != "simulated" if sent is None else sent}

    def test_the_record_names_the_run(self, monkeypatch, tmp_path, caplog):
        seen, result, _ = self._run(monkeypatch, tmp_path, caplog)
        saved = config.read_saved_live_defaults()
        assert set(result) == {
            "format", "mode", "dry_run", "started_at", "finished_at", "exit_code",
            "settings", "defaults", "message", "balance_before", "balance_after",
            "portfolio_value_before", "submission_started", "trades", "warnings",
            "warnings_dropped", "error", "sales", "cash_after_sales"}
        assert result["format"] == config.LIVE_RUN_RESULT_FORMAT
        assert result["mode"] == "prod" and result["dry_run"] is False
        assert result["settings"] == describe_live_settings(saved, saved)
        assert result["defaults"] == saved.origin
        for key in ("started_at", "finished_at"):
            assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", result[key]), result[key]
        assert result["started_at"] <= result["finished_at"]
        assert result["error"] is None
        # The portfolio value the run sized on: its cash, since it holds nothing
        assert result["portfolio_value_before"] == self._BEFORE / 100
        # The result's exit code is the one main() exited with
        assert seen["code"] == result["exit_code"] == EXIT_OK

    def test_low_balance(self, monkeypatch, tmp_path, caplog):
        seen, result, records = self._run(
            monkeypatch, tmp_path, caplog,
            read_account_balance=lambda client: _account(MIN_BALANCE_CENTS - 1))
        assert seen["code"] == result["exit_code"] == EXIT_SKIPPED_LOW_BALANCE
        assert result["message"] == (
            f"Portfolio value ${(MIN_BALANCE_CENTS - 1) / 100:.2f} (cash "
            f"${(MIN_BALANCE_CENTS - 1) / 100:.2f}) is below minimum "
            f"${MIN_BALANCE_CENTS / 100:.2f} — skipping run.")
        self._logged_once(records, result["message"], logging.WARNING)
        assert result["trades"] == []
        assert result["balance_before"] == (MIN_BALANCE_CENTS - 1) / 100
        assert result["portfolio_value_before"] == (MIN_BALANCE_CENTS - 1) / 100
        assert result["balance_after"] is None
        assert result["submission_started"] is False
        assert f"WARNING: {result['message']}" in result["warnings"]

    def test_the_portfolio_value_names_the_open_positions(self, monkeypatch, tmp_path, caplog):
        # With positions held, the result names the cash and, beside it, the
        # cash plus Kalshi's value of the positions: what Kelly was sized on.
        # The 250 contracts held back the $250.00 (a contract pays at most $1)
        reads = iter([_account(self._BEFORE, 25_000), _account(self._AFTER, 26_000)])
        seen, result, _ = self._run(monkeypatch, tmp_path, caplog,
                                    read_account_balance=lambda client: next(reads),
                                    get_held_positions=_held_positions("HELD-X", count=250.0))
        assert seen["code"] == result["exit_code"] == EXIT_OK
        assert result["balance_before"] == self._BEFORE / 100
        assert result["portfolio_value_before"] == (self._BEFORE + 25_000) / 100
        # The balance after trading is the cash alone
        assert result["balance_after"] == self._AFTER / 100

    def test_blind_run(self, monkeypatch, tmp_path, caplog):
        seen, result, records = self._run(
            monkeypatch, tmp_path, caplog,
            fetch_open_events_with_markets=_fake_fetch([]))
        assert seen["code"] == result["exit_code"] == EXIT_NO_TRADEABLE_SHARDS
        assert result["message"] == main._blind_run_reason(0, None, set())
        self._logged_once(records, result["message"], logging.WARNING)
        assert result["trades"] == []
        assert result["balance_before"] == self._BEFORE / 100
        assert result["balance_after"] is None

    def test_no_pairs(self, monkeypatch, tmp_path, caplog):
        seen, result, records = self._run(
            monkeypatch, tmp_path, caplog, find_time_series_pairs=lambda *a, **k: [])
        assert seen["code"] == result["exit_code"] == EXIT_OK
        assert result["message"].startswith("No qualifying pairs found (")
        self._logged_once(records, result["message"], logging.INFO)
        assert result["trades"] == []
        assert result["balance_before"] == self._BEFORE / 100
        assert result["balance_after"] is None

    def test_empty_portfolio(self, monkeypatch, tmp_path, caplog):
        seen, result, records = self._run(
            monkeypatch, tmp_path, caplog,
            select_portfolio=lambda specs, cash, *, pair_choice, held_ladders: [])
        assert seen["code"] == result["exit_code"] == EXIT_OK
        assert result["message"] == "No executable trades found."
        self._logged_once(records, result["message"], logging.INFO)
        assert result["trades"] == [] and result["balance_after"] is None

    def test_failed_pre_execution_check(self, monkeypatch, tmp_path, caplog):
        seen, result, records = self._run(
            monkeypatch, tmp_path, caplog,
            pre_execution_check=lambda client, portfolio, *, settings: [])
        assert seen["code"] == result["exit_code"] == EXIT_OK
        assert result["message"] == (
            "All selected pairs failed pre-execution price check — no trades submitted.")
        self._logged_once(records, result["message"], logging.INFO)
        assert result["trades"] == [] and result["balance_after"] is None

    def test_collateral(self, monkeypatch, tmp_path, caplog):
        seen, result, records = self._run(
            monkeypatch, tmp_path, caplog,
            ensure_shard_collateral=lambda client, portfolio, balances, statuses, *, dry_run, unconfirmed_out=None: [])
        assert seen["code"] == result["exit_code"] == EXIT_OK
        assert result["message"] == (
            "No selected pair could be funded on its exchange shard — no trades submitted.")
        self._logged_once(records, result["message"], logging.INFO)
        assert result["trades"] == [] and result["balance_after"] is None
        # Stopped before any order was sent
        assert result["submission_started"] is False

    def test_dry_run(self, monkeypatch, tmp_path, caplog):
        seen, result, records = self._run(
            monkeypatch, tmp_path, caplog, dry_run=True, status="simulated")
        assert seen["code"] == result["exit_code"] == EXIT_OK
        assert result["dry_run"] is True
        # A dry run sends no orders, so it never records starting to
        assert result["submission_started"] is False
        assert result["message"] == "[DRY RUN] No orders were actually submitted."
        self._logged_once(records, result["message"], logging.INFO)
        assert result["trades"] == [self._trade("simulated")]
        assert result["balance_before"] == self._BEFORE / 100
        assert result["balance_after"] == self._AFTER / 100
        # The trade log is still written
        assert len(seen["trade_log_calls"]) == 1

    def test_executed(self, monkeypatch, tmp_path, caplog):
        seen, result, records = self._run(monkeypatch, tmp_path, caplog)
        assert seen["code"] == result["exit_code"] == EXIT_OK
        assert result["message"] == (
            "Submitted 1 of 1 order pair(s) successfully. 0 rolled back, "
            "0 rollback failure(s), 0 unknown fill state(s).")
        self._logged_once(records, result["message"], logging.INFO)
        assert result["trades"] == [self._trade("executed")]
        assert result["balance_before"] == self._BEFORE / 100
        assert result["balance_after"] == self._AFTER / 100
        assert result["submission_started"] is True
        # A real-money run's first WARNING, copied in as it was logged
        assert result["warnings"][0] == (
            "WARNING: Running in PRODUCTION mode — real money will be used!")
        assert result["warnings_dropped"] == 0

    def test_needs_attention(self, monkeypatch, tmp_path, caplog):
        seen, result, records = self._run(monkeypatch, tmp_path, caplog, status="manual_review")
        assert seen["code"] == result["exit_code"] == EXIT_TRADES_NEED_ATTENTION
        assert result["message"] == (
            "Submitted 0 of 1 order pair(s) successfully. 0 rolled back, "
            "0 rollback failure(s), 1 unknown fill state(s).")
        self._logged_once(records, result["message"], logging.INFO)
        assert result["trades"] == [self._trade("manual_review")]
        assert result["balance_after"] == self._AFTER / 100
        assert ("CRITICAL: 0 pair(s) may have ORPHANED positions and 1 pair(s) have an "
                "UNDETERMINED fill state — manual review required (see trade log)."
                ) in result["warnings"]

    def test_a_failed_unwind_alone_needs_attention(self, monkeypatch, tmp_path, caplog):
        # The second contract was not bought and selling back the first failed,
        # so the account holds half a pair. No pair has an unknown outcome:
        # the failed unwind by itself must make the run exit 20, the code that
        # tells the scheduler a person has to look at the account.
        seen, result, records = self._run(monkeypatch, tmp_path, caplog, status="rollback_failed")
        assert seen["code"] == result["exit_code"] == EXIT_TRADES_NEED_ATTENTION
        assert result["message"] == (
            "Submitted 0 of 1 order pair(s) successfully. 0 rolled back, "
            "1 rollback failure(s), 0 unknown fill state(s).")
        self._logged_once(records, result["message"], logging.INFO)
        assert result["trades"] == [self._trade("rollback_failed")]
        assert ("CRITICAL: 1 pair(s) may have ORPHANED positions and 0 pair(s) have an "
                "UNDETERMINED fill state — manual review required (see trade log)."
                ) in result["warnings"]

    def test_a_pair_stopped_before_its_first_order_is_recorded_as_sending_nothing(
            self, monkeypatch, tmp_path, caplog):
        # The run began sending (submission_started), but the trader stopped
        # its one pair before the first order: the record says the pair sent
        # nothing, so this clean run cannot clear the attention warning
        error = ("not sent: the position on TICK-B could not be read before the pair;"
                 " nothing submitted")
        seen, result, _ = self._run(monkeypatch, tmp_path, caplog, status="failed",
                                    error=error, sent=False)
        assert seen["code"] == result["exit_code"] == EXIT_OK
        assert result["submission_started"] is True
        assert result["trades"] == [self._trade("failed", error, sent=False)]
        assert result["trades"][0]["sent"] is False

    def test_time_series_skipped(self, monkeypatch, tmp_path, caplog):
        # A held market could not be identified, so the run never asks the
        # time-series finder, whose pair is the only one this run could trade
        seen, result, records = self._run(
            monkeypatch, tmp_path, caplog,
            resolve_held_ladders=lambda client, markets, held, *, labels_out=None: None)
        assert seen["code"] == result["exit_code"] == EXIT_TIME_SERIES_SKIPPED
        assert result["message"].startswith(
            "No qualifying pairs found (time-series: not searched this run, because the "
            "run could not tell which ladders the account holds")
        self._logged_once(records, result["message"], logging.INFO)
        assert result["trades"] == []
        assert result["balance_after"] is None

    def test_a_failed_balance_read_after_trading_is_not_known(self, monkeypatch, tmp_path,
                                                              caplog):
        reads = []

        def read_account_balance(client):
            """
            Read the balance once, then fail as a lost connection would.

            Args:
                client: The run's client.

            Returns:
                AccountBalance: The balance before trading, on the first read.

            Raises:
                ConnectionError: On every later read.
            """
            reads.append(1)
            if len(reads) > 1:
                raise ConnectionError("connection reset")
            # Open positions beside the cash, so a fallback to the portfolio
            # value rather than the cash would show in the trade log
            return _account(self._BEFORE, 25_000)

        # The 250 contracts held back the $250.00 of positions, so the run
        # sizes on the cash plus them, and the two figures differ
        seen, result, _ = self._run(monkeypatch, tmp_path, caplog,
                                    read_account_balance=read_account_balance,
                                    get_held_positions=_held_positions("HELD-X", count=250.0))
        assert seen["code"] == result["exit_code"] == EXIT_OK
        assert result["portfolio_value_before"] == (self._BEFORE + 25_000) / 100
        # The trade log falls back to the cash before trading (never the
        # portfolio value); the result does not claim a balance it never read
        assert seen["trade_log_calls"][0][1:] == (self._BEFORE / 100, self._BEFORE / 100)
        assert result["balance_before"] == self._BEFORE / 100
        assert result["balance_after"] is None
        assert any(w.startswith("ERROR: Post-trade balance fetch failed")
                   for w in result["warnings"])

    @pytest.mark.parametrize("error, text", [
        (RuntimeError("run failed\nsecond line"), "RuntimeError: run failed"),
        (KeyboardInterrupt(), "KeyboardInterrupt"),
    ], ids=["error", "ctrl-c"])
    def test_a_run_that_raises_writes_no_exit_code_and_one_line(self, monkeypatch, tmp_path,
                                                                error, text):
        path = tmp_path / "result.json"

        def failing_run(client, args, settings, reference, report=None, model=None):
            """
            Stop the way an unhandled error or a Ctrl-C in the run mode would.

            Args:
                client: The client main() built.
                args (argparse.Namespace): The parsed flags.
                settings (LiveSettings): The run's settings.
                reference (LiveSettings): The saved defaults they were built from.
                report (reporter.RunReport | None): The run report main() handed over.

            Raises:
                BaseException: Always, the test's error.
            """
            assert report is not None
            report.balance_before = 12.5
            raise error

        with pytest.raises(type(error)):
            _main_with(monkeypatch, ["--mode", "prod", "--result-file", str(path)],
                       _run_prod=failing_run)
        result = _read_result(path)
        assert result["exit_code"] is None
        assert result["error"] == text
        assert result["balance_before"] == 12.5
        assert _no_report_handler()
        assert run_lock.held() is False

    @pytest.mark.parametrize("error, text", [
        (KeyboardInterrupt(), "KeyboardInterrupt"),
        (RuntimeError("worker crashed"), "RuntimeError: worker crashed"),
    ], ids=["ctrl-c", "error"])
    def test_a_run_stopped_while_sending_says_orders_may_have_been_placed(
        self, monkeypatch, tmp_path, caplog, error, text,
    ):
        def stopped_while_sending(client, portfolio, *, dry_run):
            """
            Stop the way a Ctrl-C or a crash inside execute_trades would.

            Args:
                client: The run's client.
                portfolio (list): The selected specs.
                dry_run (bool): False here.

            Raises:
                BaseException: Always, the test's error.
            """
            raise error

        path = tmp_path / "result.json"
        with pytest.raises(type(error)):
            self._run(monkeypatch, tmp_path, caplog, execute_trades=stopped_while_sending)
        result = _read_result(path)
        assert result["exit_code"] is None and result["error"] == text
        # No trade is recorded, yet the record says sending had begun
        assert result["trades"] == [] and result["message"] == ""
        assert result["submission_started"] is True
        assert run_lock.held() is False

    def test_a_dry_run_stopped_while_simulating_records_no_sending(
        self, monkeypatch, tmp_path, caplog,
    ):
        def stopped(client, portfolio, *, dry_run):
            """
            Stop inside execute_trades on a dry run.

            Args:
                client: The run's client.
                portfolio (list): The selected specs.
                dry_run (bool): True here.

            Raises:
                KeyboardInterrupt: Always.
            """
            raise KeyboardInterrupt

        path = tmp_path / "result.json"
        with pytest.raises(KeyboardInterrupt):
            self._run(monkeypatch, tmp_path, caplog, dry_run=True, execute_trades=stopped)
        assert _read_result(path)["submission_started"] is False

    @pytest.mark.parametrize("argv, remove_saved, reason", [
        (["--size-cap", "7"], False, "invalid live setting for this run (--size-cap)"),
        ([], True, "live_defaults.json"),
        (["--max-horizon-days", "0"], False, "--max-horizon-days must be a positive integer"),
    ], ids=["bad-flag", "no-saved-defaults", "bad-horizon"])
    def test_a_usage_error_leaves_no_file_not_an_older_one(
        self, monkeypatch, tmp_path, capsys, argv, remove_saved, reason,
    ):
        # Exit 2 before logging is set up writes no result; an older result
        # already at the path is removed first, so it cannot pass for this run's
        path = tmp_path / "result.json"
        path.write_text('{"exit_code": 0, "trades": []}', encoding="utf-8")
        if remove_saved:
            config.LIVE_DEFAULTS_FILE.unlink()
        seen = _main_with(monkeypatch, ["--mode", "prod", "--result-file", str(path), *argv])
        assert seen["code"] == 2
        assert seen["logging_set_up"] is False and "mode" not in seen
        assert reason in capsys.readouterr().err
        assert not path.exists()
        assert _no_report_handler()

    def test_an_older_result_is_replaced_by_this_runs(self, monkeypatch, tmp_path):
        path = tmp_path / "result.json"
        path.write_text('{"exit_code": 20, "trades": ["old"]}', encoding="utf-8")
        seen = _main_with(monkeypatch, ["--mode", "prod", "--dry-run", "--result-file", str(path)])
        result = _read_result(path)
        assert seen["code"] == result["exit_code"] == EXIT_OK
        assert result["trades"] == [] and result["dry_run"] is True

    def test_a_folder_at_the_path_is_not_removed_and_the_run_goes_on(
        self, monkeypatch, tmp_path, caplog,
    ):
        # What cannot be removed is left to the final write, which logs why
        path = tmp_path / "result.json"
        path.mkdir()
        with caplog.at_level(logging.INFO):
            seen = _main_with(
                monkeypatch, ["--mode", "prod", "--dry-run", "--result-file", str(path)])
        assert seen["code"] == EXIT_OK
        assert path.is_dir()
        assert any(r.levelno == logging.ERROR
                   and r.getMessage().startswith(f"Could not write the run result to {path}")
                   for r in caplog.records)

    def test_the_result_is_written_before_the_lock_is_released(self, monkeypatch, tmp_path):
        path = tmp_path / "result.json"
        at_write = []

        def spy(where, report, exit_code):
            """
            Record the lock and the handler as the result is written, then write it.

            Args:
                where (pathlib.Path): The result file.
                report (reporter.RunReport): The report.
                exit_code (int | None): The run's exit code.
            """
            at_write.append((run_lock.held(), _no_report_handler(), exit_code))
            reporter.write_run_report(where, report, exit_code)

        seen = _main_with(monkeypatch, ["--mode", "prod", "--result-file", str(path)],
                          write_run_report=spy)
        assert seen["code"] == EXIT_OK
        # Written once, while this run still held the lock and the handler was attached
        assert at_write == [(True, False, EXIT_OK)]
        assert run_lock.held() is False and _no_report_handler()
        assert _read_result(path)["exit_code"] == EXIT_OK

    def test_a_trade_log_that_cannot_be_written_still_leaves_a_result(
        self, monkeypatch, tmp_path, caplog,
    ):
        def failing_log(*args, **kwargs):
            """
            Fail the way a trade log open in another program would.

            Args:
                *args: append_to_prod_log's positional arguments.
                **kwargs: Its keyword arguments.

            Raises:
                PermissionError: Always.
            """
            raise PermissionError("trade_log.xlsx is open elsewhere")

        path = tmp_path / "result.json"
        with pytest.raises(PermissionError):
            self._run(monkeypatch, tmp_path, caplog, append_to_prod_log=failing_log)
        result = _read_result(path)
        # The trades were recorded before the trade log, and the rescue dump ran
        assert result["exit_code"] is None
        assert result["error"] == "PermissionError: trade_log.xlsx is open elsewhere"
        assert result["trades"] == [self._trade("executed")]
        assert result["balance_after"] == self._AFTER / 100
        assert result["message"] == ""
        assert any(w.startswith("CRITICAL:   RESCUE | executed | Test pair")
                   for w in result["warnings"])
        assert _no_report_handler()

    def test_the_rescue_dump_names_an_add_ons_held_count(self, monkeypatch, tmp_path, caplog):
        """Pins that the trade log's rescue dump marks a trade that added to a
        held pair "(adds to 30 held)" right after its counts, so x=5 y=5 is
        never read as the whole position, and leaves an ordinary line as it was."""
        add_on = make_spec()
        add_on.pair.held = scanner_mod.HeldPair(
            sides=(("TICK-A", "yes"), ("TICK-B", "no")), count=30.0,
            cost_dollars=18.9, value_dollars=18.0, fees_dollars=0.9)

        def executed(client, portfolio, *, dry_run):
            """
            Stand in for trader.execute_trades: the run's pair, then an add-on, both executed.

            Args:
                client: The run's client (unused).
                portfolio (list): The run's selected specs.
                dry_run (bool): Whether the run is a dry run (unused).

            Returns:
                list[TradeResult]: One executed result per spec.
            """
            return [TradeResult(spec=s, status="executed") for s in (*portfolio, add_on)]

        def failing_log(*args, **kwargs):
            """
            Fail the way a trade log open in another program would.

            Args:
                *args: append_to_prod_log's positional arguments.
                **kwargs: Its keyword arguments.

            Raises:
                PermissionError: Always.
            """
            raise PermissionError("trade_log.xlsx is open elsewhere")

        with pytest.raises(PermissionError):
            self._run(monkeypatch, tmp_path, caplog, execute_trades=executed,
                      append_to_prod_log=failing_log)
        rescue = [r.getMessage() for r in caplog.records if "RESCUE |" in r.getMessage()]
        assert rescue == [
            "  RESCUE | executed | Test pair | A=TICK-A B=TICK-B | x=5 y=5 cost=$2.30 incl."
            " fees | ",
            "  RESCUE | executed | Test pair | A=TICK-A B=TICK-B | x=5 y=5 (adds to 30 held)"
            " cost=$2.30 incl. fees | ",
        ]

    def test_a_pair_that_cannot_be_described_still_reaches_the_trade_log(
        self, monkeypatch, tmp_path, caplog,
    ):
        def fail(result):
            """
            Stand in for reporter.trade_record, failing on every pair.

            Args:
                result (TradeResult): A pair's outcome.

            Raises:
                KeyError: Always.
            """
            raise KeyError("no such field")

        first, second = make_spec(), make_spec()
        second.pair.market_a.ticker, second.pair.market_b.ticker = "TICK-C", "TICK-D"
        monkeypatch.setattr(reporter, "trade_record", fail)
        seen, result, records = self._run(
            monkeypatch, tmp_path, caplog,
            execute_trades=lambda client, portfolio, *, dry_run: [
                TradeResult(spec=first, status="manual_review", error="lookup failed"),
                TradeResult(spec=second, status="executed")])
        # The run went on: the trade log was written, and the exit code is the run's
        assert len(seen["trade_log_calls"]) == 1
        assert [r.status for r in seen["trade_log_calls"][0][0]] == ["manual_review",
                                                                     "executed"]
        assert seen["code"] == result["exit_code"] == EXIT_TRADES_NEED_ATTENTION
        # Each pair is still listed, with what could be read of it
        assert [(t["status"], t["error"], t["a"]["ticker"], t["b"]["ticker"],
                 t["a"]["count"], t["b"]["count"]) for t in result["trades"]] == [
            ("manual_review", "lookup failed", "TICK-A", "TICK-B", 5, 5),
            ("executed", None, "TICK-C", "TICK-D", 5, 5)]
        assert all(t["cost_with_fees"] is None and t["a"]["price"] is None
                   for t in result["trades"])
        # ... still filed under its category and tag, since its pair can be read
        assert [(t["category"], t["tag"]) for t in result["trades"]] == [
            ("Climate and Weather", "Rain")] * 2
        errors = [r for r in records if r.levelno == logging.ERROR
                  and r.getMessage().startswith("Could not describe a pair for the run result")]
        assert len(errors) == 2

    @pytest.mark.parametrize("argv", [(), ("--exclude-category", "Sports")],
                             ids=["no-filter", "category-filter"])
    def test_the_listing_is_read_once_before_any_book(self, monkeypatch, tmp_path, caplog,
                                                       argv):
        # One read with the run's own client, before enrichment reads a book
        # for the pairs the finder found, even when a category filter needs
        # the listing too
        client = MagicMock()
        events = []

        def listing(client_):
            """
            Record a read of Kalshi's /series listing, then return it.

            Args:
                client_: The client the run reads it with.

            Returns:
                dict: _RESULT_FILE_LISTING.
            """
            events.append(("listing", client_))
            return _RESULT_FILE_LISTING

        def enrich(client_, pairs, value, *, settings, cash_cents):
            """
            Record that the books are being read, and price nothing.

            Args:
                client_: The run's client.
                pairs (list): The candidate pairs the filter kept.
                value (int): The portfolio value, in cents.
                settings (LiveSettings): Keyword-only. The run's settings.
                cash_cents (int): Keyword-only. The cash, in cents.

            Returns:
                list: The pairs, unchanged.
            """
            events.append(("enrich", [p.market_a.ticker for p in pairs]))
            return pairs

        seen, result, records = self._run(
            monkeypatch, tmp_path, caplog, dry_run=True, status="simulated", argv=argv,
            build_client=lambda mode: client, load_series_categories=listing,
            enrich_with_orderbook_prices=enrich)
        assert seen["code"] == result["exit_code"] == EXIT_OK
        # The filter kept the pair from the listing already read
        assert events == [("listing", client), ("enrich", ["TICK-A"])]
        assert result["trades"] == [self._trade("simulated")]
        filtered = [r.getMessage() for r in records
                    if r.getMessage().startswith("Category/tag filter (")]
        assert filtered == ([] if not argv else [
            "Category/tag filter (exclude categories Sports; exclude tags none): kept 1 of 1 "
            "candidate pairs"])

    def test_with_no_listing_a_trade_has_no_category(self, monkeypatch, tmp_path, caplog):
        # The listing could not be read and no copy is cached: each trade's
        # category and tag are null, not infer_category's "Other"
        seen, result, _ = self._run(monkeypatch, tmp_path, caplog,
                                    load_series_categories=lambda client: {})
        assert seen["code"] == result["exit_code"] == EXIT_OK
        assert result["trades"] == [{**self._trade("executed"), "category": None, "tag": None}]

    def test_a_run_with_no_candidate_pairs_reads_the_listing_once(self, monkeypatch,
                                                                  tmp_path, caplog):
        # Every run reads the listing once, right after the market fetch, and
        # files each market by it before any pair is found, so a run that
        # finds none still read it
        reads = []
        seen, result, _ = self._run(
            monkeypatch, tmp_path, caplog, find_time_series_pairs=lambda *a, **k: [],
            load_series_categories=lambda client: reads.append(client) or {})
        assert seen["code"] == result["exit_code"] == EXIT_OK
        assert len(reads) == 1 and result["trades"] == []

    def test_a_run_without_the_flag_reads_the_listing_once(self, monkeypatch, tmp_path,
                                                           caplog):
        # A scheduled run writes no result and sets no category/tag filter, and
        # still reads the listing once, fetched again (so a series Kalshi added
        # since the last run is filed by its real category and tag): each
        # market's fee multiplier is read from the copy that fetch saves
        reads = []
        seen, result, _ = self._run(
            monkeypatch, tmp_path, caplog, result_file=False,
            load_series_categories=lambda client: reads.append(client) or {})
        assert seen["code"] == EXIT_OK and result is None
        assert len(reads) == 1
        # ... and it traded and wrote its trade log as before
        assert len(seen["trade_log_calls"]) == 1
        assert not (tmp_path / "result.json").exists()

    def test_a_live_shape_run_files_each_trade_from_the_cached_listing(
        self, monkeypatch, tmp_path, caplog,
    ):
        # The real listing read, from a fresh cached copy (no request), and the
        # real filing of each pair by its market A's series: EVT-TS-EARLY is
        # series EVT, MAIN-EARLY's event MAINEVT-EARLY is series MAINEVT
        client = _live_shape_client(
            monkeypatch, balance_payload=_LIVE_BALANCE_PAYLOAD, include_time_series=True)
        _seed_series_listing(TestLiveSettingsReachEverySite._LISTING)
        requests = []

        def no_request(client_, path, **params):
            """
            Record a request for the listing; a fresh cached copy needs none.

            Args:
                client_: The client it would be signed with.
                path (str): The API path.
                **params: The query parameters.

            Raises:
                AssertionError: Always.
            """
            requests.append(path)
            raise AssertionError("the fresh /series listing was requested")

        monkeypatch.setattr(historical, "_historical_get", no_request)
        path = tmp_path / "result.json"
        with caplog.at_level(logging.INFO):
            seen = _main_with(monkeypatch, ["--mode", "prod", "--dry-run", "--result-file",
                                            str(path)],
                              _run_prod=main._run_prod, build_client=lambda mode: client,
                              append_to_prod_log=lambda *a, **k: pathlib.Path("/fake"))
        result = _read_result(path)
        assert seen["code"] == result["exit_code"] == EXIT_OK
        assert requests == []
        filed = {t["a"]["ticker"]: (t["category"], t["tag"]) for t in result["trades"]}
        assert filed == {_TICKER_TS_EARLY: ("Economics", "Inflation"),
                         _TICKER_MAIN_EARLY: ("Politics", "Elections")}

    def test_a_lock_refusal_writes_50_and_its_message(self, monkeypatch, tmp_path, caplog):
        path = tmp_path / "result.json"
        holder = run_lock.acquire()
        try:
            with caplog.at_level(logging.INFO):
                seen = _main_with(monkeypatch, ["--mode", "prod", "--result-file", str(path)])
        finally:
            os.close(holder)
        result = _read_result(path)
        assert seen["code"] == result["exit_code"] == EXIT_RUN_IN_PROGRESS
        assert "mode" not in seen and seen["client_built"] is False
        assert result["message"].startswith("Another live trading run is in progress (process ")
        assert result["message"].endswith(
            f"— this run stops without contacting Kalshi, so nothing is sent "
            f"(exit {EXIT_RUN_IN_PROGRESS}).")
        self._logged_once(caplog.records, result["message"], logging.WARNING)
        assert result["warnings"] == [f"WARNING: {result['message']}"]
        assert result["trades"] == [] and result["balance_before"] is None
        assert _no_report_handler()

    def test_the_flag_is_refused_in_dev(self, monkeypatch, tmp_path, capsys):
        path = tmp_path / "result.json"
        seen = _main_with(monkeypatch, ["--mode", "dev", "--result-file", str(path)])
        assert seen["code"] == 2
        assert "--result-file is for --mode prod only" in capsys.readouterr().err
        # Refused before logging, the client or the run mode
        assert seen["logging_set_up"] is False and "mode" not in seen
        assert not path.exists()

    def test_the_dev_refusal_leaves_a_file_at_the_path_alone(self, monkeypatch, tmp_path):
        path = tmp_path / "result.json"
        path.write_text("not this run's", encoding="utf-8")
        seen = _main_with(monkeypatch, ["--mode", "dev", "--result-file", str(path)])
        assert seen["code"] == 2
        assert path.read_text(encoding="utf-8") == "not this run's"

    def test_without_the_flag_nothing_is_written(self, monkeypatch):
        def no_write(path, report, exit_code):
            """
            Stand in for write_run_report, which a run without --result-file never calls.

            Args:
                path (pathlib.Path): The result file.
                report (reporter.RunReport): The report.
                exit_code (int | None): The exit code.

            Raises:
                AssertionError: Always.
            """
            raise AssertionError("a run without --result-file wrote a result")

        for argv in (["--mode", "prod"], ["--mode", "prod", "--dry-run"]):
            seen = _main_with(monkeypatch, argv, write_run_report=no_write)
            assert seen["code"] == EXIT_OK
            assert seen["mode"] == "prod" and seen["report"] is None
            assert _no_report_handler()

    def test_the_report_reaches_the_run_mode_and_its_warnings_stop_at_the_end(
        self, monkeypatch, tmp_path,
    ):
        path = tmp_path / "result.json"
        seen = _main_with(monkeypatch, ["--mode", "prod", "--dry-run", "--result-file", str(path)])
        report = seen["report"]
        assert isinstance(report, main.RunReport) and report.dry_run is True
        assert _no_report_handler()
        # A line logged after main() returns is not the run's
        logging.getLogger().warning("after the run")
        assert "WARNING: after the run" not in report.warnings
        assert _read_result(path)["exit_code"] == EXIT_OK


def _can_hold_a_table(settings: LiveSettings) -> bool:
    """
    Say whether settings hold every toggle a per-category k table needs at its fixed value.

    Args:
        settings (LiveSettings): The settings.

    Returns:
        bool: True when each toggle config.CATEGORY_K_FIXED_TOGGLES names is
            at its value there, so a table could be laid over them.
    """
    return all(getattr(settings, name) == value
               for name, value in config.CATEGORY_K_FIXED_TOGGLES.items())


def _can_hold_a_model(settings: LiveSettings) -> bool:
    """
    Say whether settings hold every toggle model mode fixes at its value there.

    Args:
        settings (LiveSettings): The settings.

    Returns:
        bool: True when each toggle config.MODEL_FIXED_TOGGLES names holds its
            value there, so the settings could hold a model.
    """
    return all(getattr(settings, name) == value
               for name, value in config.MODEL_FIXED_TOGGLES.items())


def _assert_every_toggle_differs(settings: LiveSettings, reference: LiveSettings) -> None:
    """
    Assert two sets of live settings differ in every toggle but a per-category k or model neither can hold.

    Per-category k needs every toggle config.CATEGORY_K_FIXED_TOGGLES names at
    its value there, so when each side moves at least one of them, neither
    can hold a table and per-category k is off on both. Model mode likewise
    needs every toggle config.MODEL_FIXED_TOGGLES names at its value. Those
    are the toggles left equal, and K by days when it is off on both, since
    the tests that turn it on (_DAYS_SETTINGS) pass settings with it.

    Args:
        settings (LiveSettings): The run's settings.
        reference (LiveSettings): The defaults they must depart from.

    Raises:
        AssertionError: Naming the first toggle that does not differ.
    """
    for name in config.LIVE_TOGGLE_FIELDS:
        if (name == "category_k" and not _can_hold_a_table(settings)
                and not _can_hold_a_table(reference)):
            assert settings.category_k is None and reference.category_k is None
            continue
        if (name == "model" and not _can_hold_a_model(settings)
                and not _can_hold_a_model(reference)):
            assert settings.model is None and reference.model is None
            continue
        if name == "k_by_days" and settings.k_by_days is None:
            assert reference.k_by_days is None
            continue
        assert getattr(settings, name) != getattr(reference, name), name


def _other_toggles(target: LiveSettings) -> LiveSettings:
    """
    Build live defaults that differ from target in every one of the seventeen toggles.

    All but five cases: a target that rebalances with no minimum price move, or
    with no days to maturity, meets defaults that do not rebalance, and so hold
    neither (test_rebalancing_with_no_minimum_clears_a_saved_one and
    test_rebalancing_with_no_days_to_maturity_clears_saved_days cover clearing them);
    a target with per-category k off meets defaults with it off too unless
    the target moves every toggle a table holds fixed
    (config.CATEGORY_K_FIXED_TOGGLES), since only then can defaults that
    differ from it in each of those hold a table; and a target with model
    mode off meets defaults with it off too, since defaults holding a model
    hold tier floors off and no table (config.MODEL_FIXED_TOGGLES), and a
    target that differs in both would hold a table, which holds tier floors
    off too (TestModelModeLoads covers --no-model over a saved model). A
    target with a table, or a model, meets defaults with none. A target with
    K by days off meets defaults with it on wherever those can hold it (its
    pair choice is the other one, and they hold no table), and with it off
    elsewhere; a target with it on meets defaults with none.

    Args:
        target (LiveSettings): The settings a run should trade.

    Returns:
        LiveSettings: Saved defaults under which every one of target's flags
            has to take effect for the run to trade target.
    """
    band = (0.2, 0.3) if target.spread_band != (0.2, 0.3) else (0.25, 0.4)
    other = LiveSettings(
        tier_floors=not target.tier_floors,
        spread_band=band,
        interval_discount=0.55 if target.interval_discount != 0.55 else 0.65,
        size_cap=0.5 if target.size_cap != 0.5 else 0.6,
        exclude_categories=None if target.exclude_categories is not None else ("Saved",),
        exclude_tags=None if target.exclude_tags is not None else ("Saved",),
        # The opposite rebalance switch; a 25c minimum when rebalancing here
        rebalance=not target.rebalance,
        min_price_move=None if target.rebalance else 0.25,
        # Days to maturity likewise: only where the saved defaults rebalance
        rebalance_min_days_to_maturity=None if target.rebalance else 7,
        # The wait after a trade, always another choice (it has no off)
        rebalance_wait_days=3 if target.rebalance_wait_days != 3 else 1,
        # Always selling, so a target that sells nothing needs --no-sell and
        # --no-sell-min-days to win over them
        sell_at=0.5 if target.sell_at != 0.5 else 0.6,
        sell_min_days=2 if target.sell_min_days != 2 else 3,
        # Skipping 3 days (off for a target of 3), so a target that skips
        # nothing needs --no-buy-min-days-to-close to win over it
        buy_min_days_to_close=3 if target.buy_min_days_to_close != 3 else None,
        # The other of the two pair choices (it has no off)
        pair_choice="expected" if target.pair_choice == "widest" else "widest",
    )
    fixed = config.CATEGORY_K_FIXED_TOGGLES
    # Defaults that differ from the target in each toggle a table holds fixed
    # can hold one only when the target moves every one of them, both ends
    # of the spread band included (K by days aside: it is off beside a table)
    opposable = (all(getattr(target, name) != value for name, value in fixed.items()
                     if name != "k_by_days")
                 and target.spread_band[0] != fixed["spread_band"][0]
                 and target.spread_band[1] != fixed["spread_band"][1])
    if target.category_k is None and opposable:
        # So --no-category-k has to win over a saved table
        other = dataclasses.replace(other, category_k=make_k_table(0.9), **fixed)
    # Defaults ranking pairs by expected return, with no table, can hold K by
    # days, its values measured under their own rules, so --no-k-by-days has
    # to win over them
    with_days = (target.k_by_days is None and other.pair_choice == "expected"
                 and other.category_k is None)
    if with_days:
        other = dataclasses.replace(other, k_by_days=make_k_by_days(
            tier_floors=other.tier_floors, spread_band=other.spread_band,
            buy_min_days_to_close=other.buy_min_days_to_close,
            exclude_categories=other.exclude_categories, exclude_tags=other.exclude_tags))
    for name in config.LIVE_TOGGLE_FIELDS:
        if name == "min_price_move" and target.rebalance and target.min_price_move is None:
            continue
        if (name == "rebalance_min_days_to_maturity" and target.rebalance
                and target.rebalance_min_days_to_maturity is None):
            continue
        if name == "category_k" and target.category_k is None and not opposable:
            # Off on both: the target keeps one of those toggles at its fixed
            # value, so defaults that differ from it there cannot hold a table
            assert other.category_k is None
            continue
        if name == "model" and target.model is None:
            # Off on both: no target can differ from defaults holding a model
            # in every toggle (see above)
            assert other.model is None
            continue
        if name == "k_by_days" and target.k_by_days is None and not with_days:
            assert other.k_by_days is None
            continue
        assert getattr(other, name) != getattr(target, name), name
    assert other.spread_band[0] != target.spread_band[0]
    assert other.spread_band[1] != target.spread_band[1]
    return other


def _varied_k_table() -> config.KTable:
    """
    Build a per-category k table whose cells differ, for the flags' round trip.

    One category has too few candidates in its lowest band (its band's k),
    the top band holds none (every candidate's k), k-hats above 1 are held at
    1, a k needs every digit of its float, and the names hold a space, a
    comma, quotes and a character outside ASCII.

    Returns:
        config.KTable: The table.
    """
    def own(count: int, measured: float) -> config.KCell:
        """
        Build one cell that uses its own k-hat.

        Args:
            count (int): How many candidates it measured.
            measured (float): Their k-hat; the cell's k is it held at 1 at most.

        Returns:
            config.KCell: The cell.
        """
        return config.KCell(count=count, measured=measured, k=min(1.0, measured), source="own")

    def band(count: int, measured: float | None, k: float) -> config.KCell:
        """
        Build one cell with too few candidates, at its band's k.

        Args:
            count (int): How many candidates it measured.
            measured (float | None): Their k-hat; None with none.
            k (float): Its band's k.

        Returns:
            config.KCell: The cell.
        """
        return config.KCell(count=count, measured=measured, k=k, source="band")

    long_k = 0.7123456789012345
    bands = (own(90, 0.5), own(80, 0.6), own(70, long_k), own(60, 1.3),
             config.KCell(count=0, measured=None, k=0.65, source="overall"))
    climate = (band(5, 0.2, 0.5), own(40, 0.3), own(30, 0.9), own(20, 1.5),
               band(0, None, 0.65))
    sports = (own(50, 0.4), own(25, 1 / 3), band(11, 0.95, long_k), own(12, 0.8),
              band(0, None, 0.65))
    return config.KTable(
        cells=(('Sports · Basketball, "pro"', sports), ("Climate and Weather", climate)),
        bands=bands, overall=own(300, 0.65), min_count=12.0,
        built_from="backtest 2025-12-01 to 2026-12-07 (365 days)")


# Settings config.live_settings_argv must spell so a run trades them exactly
_ARGV_TARGETS = {
    "seed": config.LIVE_DEFAULTS_SEED,
    "k-with-many-decimals-tier-floors-on": LiveSettings(
        tier_floors=True, spread_band=(0.15, 0.85), interval_discount=0.7123456789012345,
        size_cap=0.05, exclude_categories=("Economics",), exclude_tags=None,
        rebalance=True),
    "tier-floors-off-no-cap": LiveSettings(
        tier_floors=False, spread_band=(0.0, 1.0), interval_discount=1.0,
        size_cap=1.0,
        exclude_categories=("Economics", "Sports", "Climate and Weather"), exclude_tags=("Soccer",)),
    "names-starting-with-a-dash": LiveSettings(
        tier_floors=True, spread_band=(0.1234567, 0.6543210987654321),
        interval_discount=1 / 3, size_cap=0.35,
        exclude_categories=("-Minus", "Politics"), exclude_tags=("-Dash", "Basketball", "Pro Football")),
    "several-tags-no-excluded-category": LiveSettings(
        tier_floors=False, spread_band=(0.05, 0.5), interval_discount=0.8,
        size_cap=0.2, exclude_categories=None,
        exclude_tags=("Soccer", "Basketball", "--double dash")),
    # Tags tied to a category ("Category · Tag"), beside a plain one
    "tags-tied-to-a-category": LiveSettings(
        tier_floors=False, spread_band=(0.0, 0.5), interval_discount=0.8,
        size_cap=0.1,
        exclude_categories=("Economics", "Politics"),
        exclude_tags=("Sports · Basketball", "Sports · Pro Football",
              "climate and weather · Hurricanes", "Fed")),
    # Selling on: a level and a minimum, the smallest and the largest level, and
    # a level alone (so --no-sell-min-days has to clear a saved minimum)
    "selling-at-85-with-a-minimum": LiveSettings(
        tier_floors=False, spread_band=(0.0, 0.5), interval_discount=0.8,
        size_cap=0.1, sell_at=0.85, sell_min_days=7),
    "selling-at-1-percent-of-profit": LiveSettings(
        tier_floors=True, spread_band=(0.0, 1.0), interval_discount=0.75,
        size_cap=0.2, sell_at=0.01),
    "selling-at-100-with-a-day": LiveSettings(
        tier_floors=False, spread_band=(0.0, 0.5), interval_discount=0.8,
        size_cap=1.0, rebalance=True,
        sell_at=1.0, sell_min_days=1),
    # Rebalancing on with a minimum price move: the smallest step, a middle
    # step (15c), and a whole dollar beside selling
    "rebalancing-after-a-5c-move": LiveSettings(
        tier_floors=False, spread_band=(0.0, 0.5), interval_discount=0.8,
        size_cap=0.1, rebalance=True, min_price_move=0.05),
    "rebalancing-after-a-15c-move": LiveSettings(
        tier_floors=True, spread_band=(0.0, 1.0), interval_discount=0.75,
        size_cap=0.2, rebalance=True, min_price_move=0.15),
    "selling-and-rebalancing-after-a-dollar": LiveSettings(
        tier_floors=False, spread_band=(0.0, 0.5), interval_discount=0.8,
        size_cap=0.1, rebalance=True, min_price_move=1.0,
        sell_at=0.85, sell_min_days=7),
    # Rebalancing only while the later market is still 1 or 7 days from its close,
    # alone and beside a minimum price move and selling
    "rebalancing-until-1-day-before-maturity": LiveSettings(
        tier_floors=False, spread_band=(0.0, 0.5), interval_discount=0.8,
        size_cap=0.1, rebalance=True,
        rebalance_min_days_to_maturity=1),
    # Each wait after a trade: 1, 2 and 3 days beside rebalancing, and 3 with
    # rebalancing off, where it is still saved and spelled
    "rebalancing-a-day-after-a-trade": LiveSettings(
        tier_floors=False, spread_band=(0.0, 0.5), interval_discount=0.8,
        size_cap=0.1, rebalance=True, rebalance_wait_days=1),
    "rebalancing-two-days-after-a-trade-with-a-move": LiveSettings(
        tier_floors=True, spread_band=(0.0, 1.0), interval_discount=0.75,
        size_cap=0.2, rebalance=True, min_price_move=0.10, rebalance_wait_days=2),
    "a-three-day-wait-with-rebalancing-off": LiveSettings(
        tier_floors=False, spread_band=(0.0, 0.5), interval_discount=0.8,
        size_cap=0.1, rebalance_wait_days=3),
    "rebalancing-until-7-days-with-a-move-and-selling": LiveSettings(
        tier_floors=True, spread_band=(0.0, 1.0), interval_discount=0.75,
        size_cap=0.2, rebalance=True, min_price_move=0.10,
        rebalance_min_days_to_maturity=7, sell_at=0.85, sell_min_days=3),
    # "Skip if closing within": the shortest and longest choices, beside
    # rebalancing and selling; off is every target above but the seed (7 days)
    "skipping-if-closing-within-3-days": LiveSettings(
        tier_floors=False, spread_band=(0.0, 0.5), interval_discount=0.8,
        size_cap=0.1, buy_min_days_to_close=3),
    "skipping-if-closing-within-14-days-rebalancing-and-selling": LiveSettings(
        tier_floors=True, spread_band=(0.0, 1.0), interval_discount=0.75,
        size_cap=0.2, rebalance=True, rebalance_min_days_to_maturity=7,
        sell_at=0.85, sell_min_days=3, buy_min_days_to_close=14),
    # Per-category k on: the seed's free toggles with the held ones fixed, and
    # a table whose cells differ beside rebalancing until 7 days
    "per-category-k-on": dataclasses.replace(
        config.LIVE_DEFAULTS_SEED, category_k=make_k_table(0.8), **config.CATEGORY_K_FIXED_TOGGLES),
    "per-category-k-varied-rebalancing-until-7-days": LiveSettings(
        tier_floors=False, spread_band=(0.0, 1.0), interval_discount=0.65, size_cap=0.35,
        rebalance=True, rebalance_min_days_to_maturity=7, category_k=_varied_k_table()),
    # Per-category k off with every toggle a table holds fixed moved, so the
    # saved defaults hold a table that --no-category-k has to turn off
    "per-category-k-off-over-a-saved-table": LiveSettings(
        tier_floors=True, spread_band=(0.1, 0.9), interval_discount=0.75, size_cap=0.2,
        exclude_categories=("Economics",), exclude_tags=("Soccer",), rebalance=True,
        min_price_move=0.10, sell_at=0.85, sell_min_days=3, buy_min_days_to_close=14),
    # Model mode on: the seed's free toggles with the fixed ones at their values,
    # and another kind of model beside rebalancing, a move and exclusions (main()
    # refuses both; the flags still read back as these settings)
    "model-mode-on": dataclasses.replace(
        config.LIVE_DEFAULTS_SEED, model=make_model_pin(), **config.MODEL_FIXED_TOGGLES),
    "model-mode-a-logit-rebalancing-with-exclusions": LiveSettings(
        **config.MODEL_FIXED_TOGGLES, interval_discount=0.65, size_cap=0.35,
        exclude_categories=("Economics",), exclude_tags=("Sports · Soccer",), rebalance=True,
        min_price_move=0.10, rebalance_min_days_to_maturity=7, rebalance_wait_days=2,
        model=make_model_pin("logit", "0f1e2d3c")),
    # The "Highest expected return" pair choice alone, beside a table, and
    # beside a model: no other setting holds it
    "highest-expected-return": dataclasses.replace(
        config.LIVE_DEFAULTS_SEED, pair_choice="expected"),
    "highest-expected-return-with-per-category-k": dataclasses.replace(
        config.LIVE_DEFAULTS_SEED, category_k=make_k_table(0.8), pair_choice="expected",
        **config.CATEGORY_K_FIXED_TOGGLES),
    "highest-expected-return-in-model-mode": dataclasses.replace(
        config.LIVE_DEFAULTS_SEED, model=make_model_pin(), pair_choice="expected",
        **config.MODEL_FIXED_TOGGLES),
    # K by days on: the seed's rules, and values that need every digit of their
    # float beside exclusions, rebalancing and selling
    "k-by-days-on": dataclasses.replace(
        config.LIVE_DEFAULTS_SEED, pair_choice="expected", k_by_days=make_k_by_days(
            tier_floors=False, spread_band=(0.0, 0.5), buy_min_days_to_close=7)),
    "k-by-days-with-exclusions-rebalancing-and-selling": LiveSettings(
        tier_floors=True, spread_band=(0.1234567, 0.85), interval_discount=0.75, size_cap=0.35,
        exclude_categories=("-Minus", 'Quoted "name", with a comma'),
        exclude_tags=("Sports · Basketball",), rebalance=True, min_price_move=0.10,
        rebalance_min_days_to_maturity=7, sell_at=0.85, sell_min_days=3, pair_choice="expected",
        k_by_days=make_k_by_days(
            (0.7123456789012345, 1.0, None), overall=1 / 3, tier_floors=True,
            spread_band=(0.1234567, 0.85),
            exclude_categories=("-Minus", 'Quoted "name", with a comma'),
            exclude_tags=("Sports · Basketball",))),
}


class TestLiveSettingsArgv:
    """
    config.live_settings_argv spells settings as main.py's toggle flags so a
    run trades exactly them: parsed by main._build_parser and laid over saved
    defaults that differ in every toggle by main._resolve_live_settings, they
    give back the same settings.
    """

    @pytest.mark.parametrize("target", _ARGV_TARGETS.values(), ids=_ARGV_TARGETS.keys())
    def test_the_flags_round_trip_over_different_saved_defaults(self, target):
        saved = config.save_live_defaults(_other_toggles(target), source="")
        parser = main._build_parser()
        args = parser.parse_args(["--mode", "prod", *config.live_settings_argv(target)])
        settings, reference = main._resolve_live_settings(args, parser)
        assert settings == target
        for name in config.LIVE_TOGGLE_FIELDS:
            assert getattr(settings, name) == getattr(target, name), name
        # The reference is still the saved file, which the run names
        assert reference == saved and settings.origin == saved.origin
        # Every toggle was given as a flag
        assert args.tier_floors is target.tier_floors
        assert args.spread_min is not None and args.spread_max is not None
        assert args.interval_discount is not None
        assert args.size_cap is not None
        # ... and never the same-title cap's retired flag
        assert args.retired_same_title_size_cap is None
        assert (args.exclude_category is not None) or args.no_exclude_category
        assert (args.exclude_tag is not None) or args.no_exclude_tag
        # The rebalance settings are given either way: the switch on or off,
        # whole cents or --no-min-price-move
        assert args.rebalance is target.rebalance
        if target.min_price_move is None:
            assert args.min_price_move is None and args.no_min_price_move is True
        else:
            assert args.min_price_move == round(target.min_price_move * 100)
            assert args.no_min_price_move is None
        # ... and so are the days to maturity: a number or the flag that clears it
        if target.rebalance_min_days_to_maturity is None:
            assert (args.rebalance_min_days_to_maturity is None
                    and args.no_rebalance_min_days_to_maturity is True)
        else:
            assert args.rebalance_min_days_to_maturity == target.rebalance_min_days_to_maturity
            assert args.no_rebalance_min_days_to_maturity is None
        # ... and so is the wait after a trade, which has no off
        assert args.rebalance_wait_days == target.rebalance_wait_days
        # The sell settings are given either way: a percent or --no-sell, a
        # number of days or --no-sell-min-days
        if target.sell_at is None:
            assert args.sell_at is None and args.no_sell is True
        else:
            assert args.sell_at == round(target.sell_at * 100) and args.no_sell is None
        if target.sell_min_days is None:
            assert args.sell_min_days is None and args.no_sell_min_days is True
        else:
            assert args.sell_min_days == target.sell_min_days
            assert args.no_sell_min_days is None
        # "Skip if closing within" is given either way: its days or the flag that
        # turns it off, so a saved value (a file without it reads 7) never decides it
        if target.buy_min_days_to_close is None:
            assert (args.buy_min_days_to_close is None
                    and args.no_buy_min_days_to_close is True)
        else:
            assert args.buy_min_days_to_close == target.buy_min_days_to_close
            assert args.no_buy_min_days_to_close is None
        # Per-category k is given either way: the table's text or the flag
        # that turns it off, so a saved table never decides it
        if target.category_k is None:
            assert args.category_k is None and args.no_category_k is True
        else:
            assert args.category_k == config.k_table_text(target.category_k)
            assert args.no_category_k is None
        # A target with a table is laid over saved defaults with none
        assert target.category_k is None or saved.category_k is None
        # Model mode is given either way: the pin's JSON or the flag that turns
        # it off, so a saved model never decides it; a target with a model is
        # laid over saved defaults with none
        if target.model is None:
            assert args.model is None and args.no_model is True
        else:
            assert config.model_pin_from_json(args.model) == target.model
            assert args.no_model is None and saved.model is None
        # K by days is given either way: the values' text or the flag that
        # turns it off, so saved values never decide it
        if target.k_by_days is None:
            assert args.k_by_days is None and args.no_k_by_days is True
        else:
            assert args.k_by_days == config.k_by_days_text(target.k_by_days)
            assert args.no_k_by_days is None and saved.k_by_days is None

    def test_the_round_trip_covers_a_model_on_its_side(self):
        # Three targets in model mode, each over defaults with none
        models = [name for name, target in _ARGV_TARGETS.items() if target.model is not None]
        assert models == ["model-mode-on", "model-mode-a-logit-rebalancing-with-exclusions",
                          "highest-expected-return-in-model-mode"]
        for name in models:
            assert _other_toggles(_ARGV_TARGETS[name]).model is None

    def test_the_round_trip_covers_a_table_on_either_side(self):
        # A target with a table over defaults with none, and one with none over
        # defaults holding a table (so --no-category-k takes effect)
        assert _other_toggles(_ARGV_TARGETS["per-category-k-on"]).category_k is None
        assert _other_toggles(
            _ARGV_TARGETS["per-category-k-off-over-a-saved-table"]).category_k is not None

    def test_the_round_trip_covers_k_by_days_on_either_side(self):
        # Two targets with it on, over defaults with none, and most targets
        # with it off over defaults that have it on
        on = [name for name, target in _ARGV_TARGETS.items() if target.k_by_days is not None]
        assert on == ["k-by-days-on", "k-by-days-with-exclusions-rebalancing-and-selling"]
        assert all(_other_toggles(_ARGV_TARGETS[name]).k_by_days is None for name in on)
        over = [name for name, target in _ARGV_TARGETS.items()
                if _other_toggles(target).k_by_days is not None]
        assert {"seed", "per-category-k-on", "model-mode-on"} <= set(over) and len(over) > 15

    @pytest.mark.parametrize("name", [
        "k-by-days-on", "k-by-days-with-exclusions-rebalancing-and-selling"])
    def test_k_by_days_is_spelled_as_one_argument_after_the_pair_choice(self, name):
        values = _ARGV_TARGETS[name].k_by_days
        argv = config.live_settings_argv(_ARGV_TARGETS[name])
        at = argv.index("--pair-choice=expected")
        assert argv[at + 1] == f"--k-by-days={config.k_by_days_text(values)}"
        assert [flag for flag in argv if "k-by-days" in flag] == [argv[at + 1]]
        assert config.load_k_by_days_json(argv[at + 1].removeprefix("--k-by-days=")) == values

    def test_the_seed_is_spelled_flag_by_flag(self):
        assert config.live_settings_argv(config.LIVE_DEFAULTS_SEED) == [
            "--no-tier-floors", "--spread-min=0.0", "--spread-max=0.5",
            "--interval-discount=0.8", "--size-cap=10",
            "--rebalance", "--no-min-price-move", "--no-rebalance-min-days-to-maturity",
            "--rebalance-wait-days=7",
            "--no-sell", "--no-sell-min-days", "--buy-min-days-to-close=7",
            "--pair-choice=widest", "--no-k-by-days",
            "--no-exclude-category", "--no-exclude-tag", "--no-category-k", "--no-model"]

    @pytest.mark.parametrize("name", ["per-category-k-on",
                                      "per-category-k-varied-rebalancing-until-7-days"])
    def test_a_table_is_spelled_as_one_argument_just_before_model_mode(self, name):
        # The table's compact JSON after "=", one argument whatever its names
        # hold, read back by the one strict reader as an equal table; only
        # model mode's flag comes after it
        table = _ARGV_TARGETS[name].category_k
        argv = config.live_settings_argv(_ARGV_TARGETS[name])
        assert argv[-2:] == [f"--category-k={config.k_table_text(table)}", "--no-model"]
        assert [flag for flag in argv if "category-k" in flag] == [argv[-2]]
        assert config.load_k_table_json(argv[-2].removeprefix("--category-k=")) == table
        args = main._build_parser().parse_args(["--mode", "prod", *argv])
        assert args.category_k == config.k_table_text(table)

    @pytest.mark.parametrize("days", [1, 2, 3, 7])
    def test_the_wait_after_a_trade_is_spelled_after_rebalance_until(self, days):
        # One flag, right after "Rebalance until" and before the sell flags, read
        # back by main's parser over saved defaults that hold another wait
        target = dataclasses.replace(config.LIVE_DEFAULTS_SEED, rebalance_wait_days=days)
        argv = config.live_settings_argv(target)
        at = argv.index("--no-rebalance-min-days-to-maturity")
        assert argv[at:at + 3] == ["--no-rebalance-min-days-to-maturity",
                                   f"--rebalance-wait-days={days}", "--no-sell"]
        assert len([flag for flag in argv if "rebalance-wait-days" in flag]) == 1
        saved = config.save_live_defaults(_other_toggles(target), source="")
        parser = main._build_parser()
        settings, reference = main._resolve_live_settings(
            parser.parse_args(["--mode", "prod", *argv]), parser)
        assert settings == target and settings.rebalance_wait_days == days
        assert reference == saved and reference.rebalance_wait_days != days

    @pytest.mark.parametrize("value", ["0", "4", "8", "30"])
    def test_a_wait_no_saved_file_may_hold_is_refused_by_name(self, value, capsys):
        config.save_live_defaults(config.LIVE_DEFAULTS_SEED, source="")
        parser = main._build_parser()
        args = parser.parse_args(["--mode", "prod", f"--rebalance-wait-days={value}"])
        with pytest.raises(SystemExit) as exc:
            main._resolve_live_settings(args, parser)
        assert exc.value.code == 2
        err = capsys.readouterr().err
        assert "invalid live setting for this run (--rebalance-wait-days)" in err
        assert f"rebalance_wait_days must be 1, 2, 3 or 7 days, got {value}" in err

    def test_no_rebalance_leaves_the_saved_wait_as_it_is(self):
        saved = config.save_live_defaults(
            dataclasses.replace(config.LIVE_DEFAULTS_SEED, rebalance_wait_days=2), source="")
        parser = main._build_parser()
        settings, _ = main._resolve_live_settings(
            parser.parse_args(["--mode", "prod", "--no-rebalance"]), parser)
        assert not settings.rebalance and settings.rebalance_wait_days == 2 == (
            saved.rebalance_wait_days)

    @pytest.mark.parametrize("days, spelled", [
        (None, "--no-buy-min-days-to-close"), (3, "--buy-min-days-to-close=3"),
        (7, "--buy-min-days-to-close=7"), (14, "--buy-min-days-to-close=14")])
    def test_skip_if_closing_within_is_spelled_after_the_sell_flags(self, days, spelled):
        # One flag, right after the sell flags and before the pair choice, read
        # back by main's parser over saved defaults that hold another value
        target = dataclasses.replace(config.LIVE_DEFAULTS_SEED, buy_min_days_to_close=days)
        argv = config.live_settings_argv(target)
        at = argv.index("--no-sell-min-days")
        assert argv[at:at + 5] == ["--no-sell-min-days", spelled, "--pair-choice=widest",
                                   "--no-k-by-days", "--no-exclude-category"]
        assert len([flag for flag in argv if "buy-min-days-to-close" in flag]) == 1
        saved = config.save_live_defaults(_other_toggles(target), source="")
        parser = main._build_parser()
        settings, reference = main._resolve_live_settings(
            parser.parse_args(["--mode", "prod", *argv]), parser)
        assert settings == target and settings.buy_min_days_to_close == days
        assert reference == saved and reference.buy_min_days_to_close != days

    @pytest.mark.parametrize("target", _ARGV_TARGETS.values(), ids=_ARGV_TARGETS.keys())
    def test_no_flag_names_the_same_title_cap(self, target):
        # main.py refuses that flag, so a run command holding it would never start
        argv = config.live_settings_argv(target)
        assert not any(flag.startswith("--same-title") for flag in argv), argv
        assert len([flag for flag in argv if flag.startswith("--size-cap=")]) == 1

    def test_rebalancing_is_spelled_as_a_switch_and_whole_cents(self):
        argv = config.live_settings_argv(_ARGV_TARGETS["rebalancing-after-a-15c-move"])
        assert argv[argv.index("--size-cap=20"):][:6] == [
            "--size-cap=20", "--rebalance", "--min-price-move=15",
            "--no-rebalance-min-days-to-maturity", "--rebalance-wait-days=7", "--no-sell"]
        # Every 5c step is spelled as exact whole cents and reads back the same
        # (0.55 * 100 is 55.00000000000001, so a plain product would not do)
        assert [c for c in range(5, 101, 5) if c / 100 * 100 != c] == [55]
        parser = main._build_parser()
        for cents in range(5, 101, 5):
            target = dataclasses.replace(_ARGV_TARGETS["seed"], min_price_move=cents / 100)
            argv = config.live_settings_argv(target)
            assert "--rebalance" in argv and f"--min-price-move={cents}" in argv
            assert "--no-rebalance" not in argv and "--no-min-price-move" not in argv
            args = parser.parse_args(["--mode", "prod", *argv])
            assert args.min_price_move / 100 == target.min_price_move

    def test_rebalancing_with_no_minimum_clears_a_saved_one(self):
        # Rebalancing with no minimum is spelled --rebalance --no-min-price-move,
        # which must clear a saved minimum (_other_toggles cannot hold one here:
        # saved defaults holding a minimum must rebalance too)
        target = config.LIVE_DEFAULTS_SEED
        assert target.rebalance and target.min_price_move is None
        argv = config.live_settings_argv(target)
        assert argv[argv.index("--rebalance"):][:2] == ["--rebalance", "--no-min-price-move"]
        saved = config.save_live_defaults(
            dataclasses.replace(target, min_price_move=0.25), source="")
        parser = main._build_parser()
        args = parser.parse_args(["--mode", "prod", *argv])
        settings, reference = main._resolve_live_settings(args, parser)
        assert settings == target and settings.min_price_move is None
        assert reference == saved and reference.min_price_move == 0.25

    @pytest.mark.parametrize("days, text", [(1, "1"), (7, "7")])
    def test_the_days_to_maturity_are_spelled_as_a_number_after_the_minimum_move(
        self, days, text,
    ):
        target = dataclasses.replace(_ARGV_TARGETS["seed"], min_price_move=0.10,
                                     rebalance_min_days_to_maturity=days)
        argv = config.live_settings_argv(target)
        assert argv[argv.index("--rebalance"):][:5] == [
            "--rebalance", "--min-price-move=10",
            f"--rebalance-min-days-to-maturity={text}", "--rebalance-wait-days=7", "--no-sell"]
        assert "--no-rebalance-min-days-to-maturity" not in argv
        args = main._build_parser().parse_args(["--mode", "prod", *argv])
        assert args.rebalance_min_days_to_maturity == days
        assert args.no_rebalance_min_days_to_maturity is None

    def test_rebalancing_with_no_days_to_maturity_clears_saved_days(self):
        # "maturity" (always rebalance) is spelled --no-rebalance-min-days-to-maturity,
        # which must clear saved days (_other_toggles cannot hold any here:
        # saved defaults holding days must rebalance too)
        target = config.LIVE_DEFAULTS_SEED
        assert target.rebalance and target.rebalance_min_days_to_maturity is None
        argv = config.live_settings_argv(target)
        assert argv[argv.index("--no-min-price-move"):][:2] == [
            "--no-min-price-move", "--no-rebalance-min-days-to-maturity"]
        saved = config.save_live_defaults(
            dataclasses.replace(target, rebalance_min_days_to_maturity=7), source="")
        parser = main._build_parser()
        args = parser.parse_args(["--mode", "prod", *argv])
        settings, reference = main._resolve_live_settings(args, parser)
        assert settings == target and settings.rebalance_min_days_to_maturity is None
        assert reference == saved and reference.rebalance_min_days_to_maturity == 7

    def test_selling_is_spelled_as_whole_percents_and_days(self):
        argv = config.live_settings_argv(_ARGV_TARGETS["selling-at-85-with-a-minimum"])
        assert argv[argv.index("--no-rebalance"):][:6] == [
            "--no-rebalance", "--no-min-price-move", "--no-rebalance-min-days-to-maturity",
            "--rebalance-wait-days=7", "--sell-at=85", "--sell-min-days=7"]
        # Every level of the grid is spelled as its exact whole percent (0.29 * 100
        # is 28.999999999999996) and reads back as the same level
        parser = main._build_parser()
        for percent in range(1, 101):
            target = dataclasses.replace(_ARGV_TARGETS["seed"], sell_at=percent / 100)
            argv = config.live_settings_argv(target)
            assert f"--sell-at={percent}" in argv and "--no-sell" not in argv
            assert "--no-sell-min-days" in argv
            args = parser.parse_args(["--mode", "prod", *argv])
            assert args.sell_at / 100 == target.sell_at

    def test_a_name_that_begins_with_a_dash_is_read_as_a_name(self):
        target = _ARGV_TARGETS["names-starting-with-a-dash"]
        argv = config.live_settings_argv(target)
        assert "--exclude-category=-Minus" in argv and "--exclude-tag=-Dash" in argv
        args = main._build_parser().parse_args(["--mode", "prod", *argv])
        assert args.exclude_category == ["-Minus", "Politics"]
        assert args.exclude_tag == ["-Dash", "Basketball", "Pro Football"]

    def test_main_trades_the_spelled_settings(self, monkeypatch):
        target = _ARGV_TARGETS["k-with-many-decimals-tier-floors-on"]
        saved = config.save_live_defaults(_other_toggles(target), source="")
        seen = _main_with(monkeypatch, ["--mode", "prod", "--dry-run",
                                        *config.live_settings_argv(target)])
        assert seen["code"] == EXIT_OK
        assert seen["settings"] == target and seen["reference"] == saved

    @pytest.mark.parametrize("name", ["model-mode-on",
                                      "model-mode-a-logit-rebalancing-with-exclusions"])
    def test_a_model_is_spelled_last_and_main_loads_it(
            self, monkeypatch, capsys, name):
        # The pin's compact JSON after "=", one argument, read back by the one
        # strict reader as an equal pin
        target = _ARGV_TARGETS[name]
        argv = config.live_settings_argv(target)
        assert argv[-1] == ("--model=" + json.dumps(config.model_pin_to_json(target.model),
                                                    separators=(",", ":")))
        assert [flag for flag in argv if "model" in flag] == [argv[-1]]
        # The real-money run that command starts, and its dry run, each trade
        # the spelled settings with the model loaded
        config.save_live_defaults(_other_toggles(target), source="")
        for dry in ([], ["--dry-run"]):
            loaded = []
            seen = _main_with(monkeypatch, ["--mode", "prod", *dry, *argv],
                              model_live=_model_loader(loaded.append))
            assert seen["code"] == EXIT_OK and seen["settings"] == target
            assert loaded == [target.model] and seen["model"].pin == target.model


def _pin_json(pin: config.ModelPin) -> str:
    """A model pin as the JSON text --model takes (config.model_pin_to_json's object)."""
    return json.dumps(config.model_pin_to_json(pin))


def _loaded_model(pin: config.ModelPin) -> model_live.LoadedModel:
    """A stand-in for the model load_pinned_model loads by pin: no estimator, never scores."""
    return model_live.LoadedModel(pin=pin, estimator=None, columns=("mid_spread",), onehot={},
                                  built_with={}, trained_at="20261216T093000Z",
                                  data_through="2026-12-15")


def _model_loader(on_load, *, refuse: str | None = None) -> SimpleNamespace:
    """
    A stand-in for main's model_live module whose load_pinned_model never reads a file.

    Hand it to _main_with as model_live=...: main() loads through it. Every
    other name main reads from model_live (ModelLoadError) is the real one.

    Args:
        on_load: Called with the pin each load is asked for (to record it, or
            to fail a test that must not load).
        refuse (str | None): Keyword-only. When set, every load raises
            ModelLoadError with this reason after on_load.

    Returns:
        SimpleNamespace: load_pinned_model and ModelLoadError.
    """
    def load(pin):
        on_load(pin)
        if refuse is not None:
            raise model_live.ModelLoadError(refuse)
        return _loaded_model(pin)

    return SimpleNamespace(load_pinned_model=load, ModelLoadError=model_live.ModelLoadError)


@pytest.mark.usefixtures("pinned_config_toggles")
class TestModelModeLoads:
    """Every run in model mode, real-money and scheduled runs included,
    loads the pinned model right after the run's settings are resolved,
    before logging is set up, a client is built or a run mode starts,
    whether the saved live defaults or --model turn it on, and hands it to
    the run; a file the loader refuses is exit 2, naming the problem, with
    nothing logged or requested.
    --model lays the toggles model mode holds fixed
    (config.MODEL_FIXED_TOGGLES) over the saved defaults and keeps the rest;
    --no-model turns a saved model off."""

    @staticmethod
    def _resolved(monkeypatch) -> list:
        """Record every settings main._resolve_live_settings hands back, still resolving them."""
        resolved = []
        real = main._resolve_live_settings

        def spy(args, parser):
            settings, reference = real(args, parser)
            resolved.append(settings)
            return settings, reference

        monkeypatch.setattr(main, "_resolve_live_settings", spy)
        return resolved

    @pytest.mark.parametrize("argv", [["--mode", "dev"], ["--mode", "prod"],
                                      ["--mode", "prod", "--dry-run"],
                                      ["--mode", "dev", "--dry-run"]])
    def test_every_run_mode_loads_the_saved_model_and_hands_it_on(
            self, monkeypatch, argv):
        pin = make_model_pin()
        saved = _save_live_defaults(**config.MODEL_FIXED_TOGGLES, model=pin)
        loads = []
        seen = _main_with(monkeypatch, argv, model_live=_model_loader(loads.append))
        assert seen["code"] == EXIT_OK and seen["mode"] == argv[1]
        assert seen["settings"] == saved and seen["model"].pin == pin
        assert loads == [pin]

    def test_a_scheduled_run_over_saved_defaults_in_model_mode_trades_the_model(
            self, monkeypatch, tmp_path):
        # The scheduler starts main.py with exactly these arguments, pinned on
        # its source: no --dry-run and no model flag, so every scheduled run
        # trades real money, and over saved defaults in model mode it loads
        # the saved model and hands it to the run
        tree = ast.parse(inspect.getsource(scheduler.run_job))
        [spawn] = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                   and isinstance(node.func, ast.Attribute) and node.func.attr == "Popen"]
        spawned = spawn.args[0].elts
        assert len(spawned) == 7
        assert [ast.literal_eval(part) for part in spawned[1:6]] == [
            "-m", "kalshi_betting.main", "--mode", "prod", "--result-file"]
        pin = make_model_pin()
        _save_live_defaults(**config.MODEL_FIXED_TOGGLES, model=pin)
        result = tmp_path / "result.json"
        loads = []
        seen = _main_with(monkeypatch, ["--mode", "prod", "--result-file", str(result)],
                          model_live=_model_loader(loads.append))
        assert seen["code"] == EXIT_OK and seen["mode"] == "prod"
        assert loads == [pin] and seen["model"].pin == pin

    def test_the_model_is_loaded_before_logging_or_a_client(self, monkeypatch):
        _save_live_defaults(**config.MODEL_FIXED_TOGGLES, model=make_model_pin())
        order = []
        monkeypatch.setattr(main, "_setup_logging", lambda path: order.append("logging"))
        monkeypatch.setattr(main, "build_client", lambda mode: order.append("client"))
        monkeypatch.setattr(main, "_run_prod",
                            lambda *a, **k: order.append(("run", k["model"].pin)) or EXIT_OK)
        monkeypatch.setattr(main, "model_live",
                            _model_loader(lambda pin: order.append(("load", pin))))
        monkeypatch.setattr(sys, "argv", ["kalshi_betting.main", "--mode", "prod", "--dry-run"])
        with pytest.raises(SystemExit) as exit_info:
            main.main()
        assert exit_info.value.code == EXIT_OK
        pin = make_model_pin()
        assert order == [("load", pin), "logging", "client", ("run", pin)]

    @pytest.mark.parametrize("argv", [["--mode", "dev"], ["--mode", "prod"],
                                      ["--mode", "prod", "--dry-run"]])
    def test_a_model_file_refused_is_exit_2_naming_the_problem(self, monkeypatch, capsys, argv):
        _save_live_defaults(**config.MODEL_FIXED_TOGGLES, model=make_model_pin())
        seen = _main_with(monkeypatch, argv, model_live=_model_loader(
            lambda pin: None, refuse="the model file x.joblib is not a regular file"))
        assert seen["code"] == 2 and "settings" not in seen
        assert not seen["logging_set_up"] and not seen["client_built"]
        assert ("the model file cannot be used: the model file x.joblib is not a regular "
                "file") in " ".join(capsys.readouterr().err.split())

    def test_a_missing_model_file_is_refused_by_the_real_loader(self, monkeypatch, capsys,
                                                                tmp_path):
        # No stand-in: the real loader, with the models folder empty
        monkeypatch.setattr(config, "MODELS_DIR", tmp_path)
        _save_live_defaults(**config.MODEL_FIXED_TOGGLES, model=make_model_pin())
        seen = _main_with(monkeypatch, ["--mode", "prod", "--dry-run"])
        assert seen["code"] == 2 and "settings" not in seen
        assert not seen["logging_set_up"] and not seen["client_built"]
        assert "the model file cannot be used: " in " ".join(capsys.readouterr().err.split())

    @pytest.mark.parametrize("argv", [["--mode", "dev"], ["--mode", "prod"],
                                      ["--mode", "prod", "--dry-run"]])
    def test_out_of_model_mode_nothing_is_loaded(self, monkeypatch, argv):
        _save_live_defaults()
        seen = _main_with(monkeypatch, argv,
                          model_live=_model_loader(lambda pin: pytest.fail("loaded")))
        assert seen["code"] == EXIT_OK and seen["model"] is None

    def test_a_model_flag_over_saved_defaults_in_model_mode_trades_the_flag_s_model(
            self, monkeypatch):
        saved = _save_live_defaults(**config.MODEL_FIXED_TOGGLES, model=make_model_pin())
        pin = make_model_pin("logit", "0f1e2d3c")
        loads = []
        seen = _main_with(monkeypatch, ["--mode", "prod", "--model", _pin_json(pin)],
                          model_live=_model_loader(loads.append))
        assert seen["code"] == EXIT_OK and seen["reference"] == saved
        assert seen["settings"] == dataclasses.replace(saved, model=pin)
        assert loads == [pin] and seen["model"].pin == pin

    def test_no_model_turns_a_saved_model_off_and_keeps_the_rest(self, monkeypatch):
        pin = make_model_pin("random_forest", "abcdef01")
        saved = _save_live_defaults(**config.MODEL_FIXED_TOGGLES, model=pin, rebalance=True,
                                    size_cap=0.10, exclude_categories=("Sports",))
        seen = _main_with(monkeypatch, ["--mode", "prod", "--no-model"])
        assert seen["code"] == EXIT_OK and seen["reference"] == saved
        assert seen["settings"] == dataclasses.replace(saved, model=None)
        # Only its own row is marked, and k is no longer noted unused
        line = describe_live_settings(seen["settings"], seen["reference"])
        assert "pair choice Widest gap | K by days off" in line
        assert line.removesuffix(" | pair choice Widest gap | K by days off").endswith(
            "| model off (default: Random forest (file "
            "random_forest-20261216T093000Z-abcdef01.joblib, fingerprint abcdef01\u2026))")
        assert line.count("(default:") == 1 and "unused" not in line
        # ... while the saved defaults, model on, note it
        assert f"| k {saved.interval_discount:g} (unused: model mode on) |" in (
            describe_live_settings(saved))

    def test_the_model_flag_keeps_every_toggle_it_does_not_fix(self, monkeypatch):
        # Saved defaults shaped like a real account's: tier floors off, band
        # 0.2-0.8, k 0.75, a 10% cap, rebalancing on with a 7-day wait, one
        # excluded category and a 7-day "Skip if closing within"
        saved = config.save_live_defaults(LiveSettings(
            tier_floors=False, spread_band=(0.2, 0.8), interval_discount=0.75, size_cap=0.10,
            exclude_categories=("Sports",), exclude_tags=None, rebalance=True,
            rebalance_wait_days=7, buy_min_days_to_close=7), source="")
        pin = make_model_pin()
        parser = main._build_parser()
        settings, reference = main._resolve_live_settings(
            parser.parse_args(["--mode", "prod", "--model", _pin_json(pin)]), parser)
        assert reference == saved
        assert settings == dataclasses.replace(saved, **config.MODEL_FIXED_TOGGLES, model=pin)
        assert (settings.size_cap, settings.rebalance, settings.rebalance_wait_days,
                settings.exclude_categories, settings.interval_discount) == (
            0.10, True, 7, ("Sports",), 0.75)
        assert (settings.spread_band, settings.buy_min_days_to_close) == ((0.0, 1.0), None)
        # ... and the real-money run it starts trades exactly those settings
        resolved = self._resolved(monkeypatch)
        seen = _main_with(monkeypatch, ["--mode", "prod", "--model", _pin_json(pin)],
                          model_live=_model_loader(lambda pin: None))
        assert seen["code"] == EXIT_OK and seen["settings"] == settings
        assert resolved == [settings] and seen["model"].pin == pin

    @pytest.mark.parametrize("flags, given, named", [
        (["--tier-floors"], "--tier-floors/--no-tier-floors", "tier_floors True"),
        # The side not given is model mode's, not the saved band's
        (["--spread-min", "0.2"], "--spread-min", "spread_band (0.2, 1.0)"),
        (["--sell-at", "85"], "--sell-at", "sell_at 0.85"),
        (["--buy-min-days-to-close", "3"], "--buy-min-days-to-close",
         "buy_min_days_to_close 3"),
    ])
    def test_a_flag_that_moves_a_toggle_it_fixes_is_refused_by_name(
            self, monkeypatch, capsys, flags, given, named):
        _save_live_defaults(spread_band=(0.1, 0.9))
        seen = _main_with(monkeypatch, ["--mode", "prod", "--model",
                                        _pin_json(make_model_pin()), *flags])
        assert seen["code"] == 2 and not seen["logging_set_up"] and "settings" not in seen
        err = " ".join(capsys.readouterr().err.split())
        assert f"invalid live setting for this run ({given}, --model): " in err
        assert "model mode needs tier_floors False, spread_band (0.0, 1.0), " in err
        assert f"; got {named}" in err

    @pytest.mark.parametrize("text", [
        "not json",
        '{"kind": "xgboost"}',
        '{"kind": "xgboost", "file": "xgboost-20261216T093000Z-1a2b3c4d.joblib", '
        '"digest": "' + "0" * 64 + '"}',
        '{"kind": "xgboost", "kind": "logit", "file": "x", "digest": "y"}',
        '{"kind": "gbm", "file": "gbm-20261216T093000Z-1a2b3c4d.joblib", '
        '"digest": "1a2b3c4d' + "e" * 56 + '"}',
    ])
    def test_a_pin_that_cannot_be_read_is_refused_naming_the_problem(
            self, monkeypatch, capsys, text):
        with pytest.raises(ValueError) as problem:
            config.model_pin_from_json(text)
        seen = _main_with(monkeypatch, ["--mode", "prod", "--model", text])
        assert seen["code"] == 2 and not seen["logging_set_up"] and "settings" not in seen
        assert f"--model: {problem.value}" in capsys.readouterr().err

    def test_model_and_no_model_together_are_a_usage_error(self, monkeypatch, capsys):
        seen = _main_with(monkeypatch, ["--mode", "prod", "--model",
                                        _pin_json(make_model_pin()), "--no-model"])
        assert seen["code"] == 2 and not seen["logging_set_up"]
        assert "not allowed with argument" in capsys.readouterr().err

    def test_the_load_is_one_step_right_after_the_settings_are_resolved(self):
        # The one load of the model straight after the settings are read, a
        # usage error when it fails, and no check that refuses model mode for
        # a kind of run. No other part of main() reads the model, and it comes
        # before logging, a client or a run
        tree = ast.parse(inspect.getsource(main.main))
        body = tree.body[0].body
        (at,) = [i for i, node in enumerate(body) if isinstance(node, ast.Assign)
                 and ast.unparse(node) == "settings, reference = "
                                          "_resolve_live_settings(args, parser)"]
        assert ast.unparse(body[at + 1]) == "model = None"
        load = body[at + 2]
        assert isinstance(load, ast.If) and ast.unparse(load.test) == "settings.model is not None"
        assert not load.orelse
        (attempt,) = load.body
        assert isinstance(attempt, ast.Try) and not attempt.orelse and not attempt.finalbody
        assert [ast.unparse(node) for node in attempt.body] == [
            "model = model_live.load_pinned_model(settings.model)"]
        (handler,) = attempt.handlers
        assert ast.unparse(handler.type) == "model_live.ModelLoadError"
        assert ast.unparse(handler.body[-1]).startswith("parser.error(")
        reads = [node for node in ast.walk(tree) if isinstance(node, ast.Attribute)
                 and node.attr == "model" and ast.unparse(node.value) == "settings"]
        # The load's test and its pin
        assert len(reads) == 2
        assert all(load.lineno <= node.lineno <= load.end_lineno for node in reads)
        # Before logging is set up: nothing but the load between the settings
        # and the first line that logs
        (logs,) = [i for i, node in enumerate(body)
                   if "_setup_logging(" in ast.unparse(node)]
        assert logs == at + 3


class _ModelStandIn:
    """
    A stand-in for main's model_live module in a model-mode run: it scores from fixed answers, never from candles.

    main reads model_live's CandleReads and scoring_hour (the real ones
    here), HeldScorer (for the trims) and score_pairs (for the buys and
    add-ons). This one records what each was handed and answers from
    `held` and `pairs`, so a test pins main's wiring and the sizer's and the
    trim's use of a score; tests/test_model_live.py tests the real scoring.

    Attributes:
        held (dict): frozenset of a held pair's two tickers -> the
            config.ModelScore (or reason string) its scorer answers.
        chance (Callable): (CandidatePair) -> the chance score_pairs gives
            it, or None to leave it unscored.
        held_scorers (list): Each HeldScorer built: its keyword arguments.
        held_asked (list): Each held pair a scorer was asked about, as the
            frozenset of its tickers.
        scored (list): Each score_pairs call: its pairs, now, series
            categories and reads.
    """

    ModelLoadError = model_live.ModelLoadError
    CandleReads = model_live.CandleReads
    scoring_hour = staticmethod(model_live.scoring_hour)

    def __init__(self, *, held: dict | None = None, chance=None) -> None:
        """
        Set the answers.

        Args:
            held (dict | None): Keyword-only. The held pairs' answers (see
                the class); a pair not in it gets a reason, no score.
            chance: Keyword-only. (CandidatePair) -> chance or None; None
                scores no pair.
        """
        self.held = held or {}
        self.chance = chance or (lambda pair: None)
        self.held_scorers: list = []
        self.held_asked: list = []
        self.scored: list = []

    def load_pinned_model(self, pin: config.ModelPin) -> model_live.LoadedModel:
        """The stand-in model for pin, as main() loads it."""
        return _loaded_model(pin)

    def HeldScorer(self, client, model, *, hour, series_categories, markets_by_ticker,  # noqa: N802
                   reads):
        """Record the scorer main builds for its trims and return one that answers from held."""
        self.held_scorers.append({"client": client, "model": model, "hour": hour,
                                  "series_categories": series_categories,
                                  "markets_by_ticker": markets_by_ticker, "reads": reads})

        def score(pair):
            key = frozenset(ticker for ticker, _side in pair.sides)
            self.held_asked.append(key)
            return self.held.get(key, "the stand-in has no score for it")

        return score

    def score_pairs(self, client, pairs, model, *, now, series_categories, reads=None):
        """Give each pair the chance `chance` names (model_p), as model_live.score_pairs does."""
        self.scored.append({"pairs": list(pairs), "now": now,
                            "series_categories": series_categories, "reads": reads})
        out, scored, not_scored = [], [], []
        for pair in pairs:
            tickers = (pair.market_a.ticker, pair.market_b.ticker)
            p = self.chance(pair)
            out.append(dataclasses.replace(pair, model_p=p))
            if p is None:
                not_scored.append((*tickers, "the stand-in has no score for it"))
                continue
            scored.append(model_live.ScoredPair(
                ticker_a=tickers[0], ticker_b=tickers[1], p=p, row_mid_spread=pair.mid_spread,
                live_mid_spread=pair.mid_spread, a_quote_age_h=1.0, b_quote_age_h=2.0,
                largest_drift=0.01, add_on=pair.held is not None))
        hour = model_live.scoring_hour(now)
        return out, model_live.ScoreReport(hour_ts=hour, scored=tuple(scored),
                                           not_scored=tuple(not_scored))


def _at_k(k: float):
    """A stand-in chance: the one the run's k gives the pair at its mid spread (1 - k x mid)."""
    return lambda pair: (None if pair.mid_spread is None
                         else 1.0 - k * pair.mid_spread)


# A model-mode run's settings: the toggles model mode holds fixed, and the pin
_MODEL_MODE = {**config.MODEL_FIXED_TOGGLES, "model": make_model_pin()}


@pytest.mark.usefixtures("pinned_config_toggles")
class TestModelModeRuns:
    """A production run in model mode prices every pair at the loaded
    model's chance: its Kelly trims ask a scorer (model_live.HeldScorer) for
    each held pair past its wait, and each priced pair to buy or add to is
    scored (model_live.score_pairs) after enrichment and before sizing, both
    on the run's one set of candle reads at its scoring hour. A pair the
    model does not score is not bought, added to or trimmed. At the chance
    the run's k gives each pair, it plans exactly what the same dry run at k
    plans. A real-money run sends that trim and those buys."""

    def test_a_held_pair_is_trimmed_at_the_model_s_chance(self, monkeypatch, caplog):
        exchange = _trim_exchange(monkeypatch)
        model = _loaded_model(_MODEL_MODE["model"])
        stand_in = _ModelStandIn(held={frozenset(_SELL_TICKERS): config.ModelScore(
            p=0.5, row_quotes=_TRIM_ROW_QUOTES)}, chance=_at_k(0.75))
        monkeypatch.setattr(main, "model_live", stand_in)
        code, seen, report = _run_selling(exchange, monkeypatch, caplog, dry_run=True,
                                          loaded=model, rebalance=True, **_MODEL_MODE)
        assert code == EXIT_OK
        messages = _messages(caplog)
        [check] = [m for m in messages if m.startswith("Kelly trim check: ")]
        assert "model XGBoost 1a2b3c4d: p 0.500 (k " in check
        assert "Pairs to trim this run: 1 of 1" in messages
        # The trim planner got the scorer, built on the run's one set of reads
        [trims] = seen["plan_trims"]
        assert callable(trims["model_score"])
        [built] = stand_in.held_scorers
        assert built["model"] is model and built["reads"].hour_ts == built["hour"]
        assert built["series_categories"] is trims["series_categories"]
        assert stand_in.held_asked == [frozenset(_SELL_TICKERS)]
        # ... the very reads the buys were scored on, at the same hour
        [buys] = stand_in.scored
        assert buys["reads"] is built["reads"]
        assert model_live.scoring_hour(buys["now"]) == built["hour"]
        # Nothing sent
        assert exchange.orders() == ([], [])
        [record] = report.sales
        assert (record.status, record.kind) == ("simulated", config.SALE_KIND_KELLY_TRIM)

    def test_a_held_pair_the_model_does_not_score_is_not_trimmed(self, monkeypatch, caplog):
        exchange = _trim_exchange(monkeypatch)
        stand_in = _ModelStandIn(held={frozenset(_SELL_TICKERS): "its candles could not "
                                       "be read"}, chance=_at_k(0.75))
        monkeypatch.setattr(main, "model_live", stand_in)
        code, seen, report = _run_selling(exchange, monkeypatch, caplog, dry_run=True,
                                          loaded=_loaded_model(_MODEL_MODE["model"]),
                                          rebalance=True, **_MODEL_MODE)
        assert code == EXIT_OK
        messages = _messages(caplog)
        assert any(m.startswith("Not trimming YES SELL-EARLY") and m.endswith(
            "the model gave it no score: its candles could not be read") for m in messages)
        assert "Pairs to trim this run: 0 of 1" in messages
        assert report.sales == [] and exchange.orders() == ([], [])

    def test_at_the_chance_k_gives_it_plans_what_the_run_at_k_plans(self, monkeypatch, caplog):
        # The held pair's chance at k 0.75 and its mid spread of 1c, and every
        # pair to buy at 1 - 0.75 x its mid spread: the same trim, sizes and buys
        runs = []
        for model in (None, _loaded_model(_MODEL_MODE["model"])):
            exchange = _trim_exchange(monkeypatch)
            changes = dict(_MODEL_MODE) if model else {
                **config.MODEL_FIXED_TOGGLES, "model": None}
            if model:
                monkeypatch.setattr(main, "model_live", _ModelStandIn(
                    held={frozenset(_SELL_TICKERS): config.ModelScore(
                        p=1.0 - 0.75 * 0.01, row_quotes=_TRIM_ROW_QUOTES)},
                    chance=_at_k(0.75)))
            code, seen, report = _run_selling(exchange, monkeypatch, caplog, dry_run=True,
                                              loaded=model, rebalance=True,
                                              interval_discount=0.75, **changes)
            assert code == EXIT_OK
            # Copied now: the next run's spies wrap this run's
            runs.append(({key: list(value) for key, value in seen.items()},
                         [(s.status, [(leg.ticker, leg.sold) for leg in s.legs])
                          for s in report.sales]))
        (at_k, sales_k), (at_model, sales_model) = runs
        assert sales_k == sales_model and sales_k
        assert at_k["enrich"] == at_model["enrich"] and at_k["portfolio"] == at_model["portfolio"]
        bought_k = [[(r.spec.pair.market_a.ticker, r.spec.x, r.spec.y) for r in results]
                    for results, *_rest in at_k["log"]]
        bought_model = [[(r.spec.pair.market_a.ticker, r.spec.x, r.spec.y) for r in results]
                        for results, *_rest in at_model["log"]]
        assert bought_k == bought_model and any(bought_k)

    def test_a_pair_the_model_does_not_score_is_not_bought(self, monkeypatch, caplog):
        exchange = _trim_exchange(monkeypatch)
        monkeypatch.setattr(main, "model_live", _ModelStandIn(chance=lambda pair: None))
        code, seen, _report = _run_selling(exchange, monkeypatch, caplog, dry_run=True,
                                           loaded=_loaded_model(_MODEL_MODE["model"]),
                                           **_MODEL_MODE)
        assert code == EXIT_OK
        assert [results for results, *_rest in seen["log"]] in ([], [[]])
        assert any(m.startswith("Model scoring summary: 0 pair(s) scored (0 picked to buy, "
                                "0 picked to add to); ") for m in _messages(caplog))

    def test_each_scored_pair_is_logged_with_whether_it_was_picked(self, monkeypatch, caplog):
        exchange = _trim_exchange(monkeypatch)
        monkeypatch.setattr(main, "model_live", _ModelStandIn(chance=_at_k(0.75)))
        code, seen, _report = _run_selling(exchange, monkeypatch, caplog, dry_run=True,
                                           loaded=_loaded_model(_MODEL_MODE["model"]),
                                           **_MODEL_MODE)
        assert code == EXIT_OK
        messages = _messages(caplog)
        scored = [m for m in messages if m.startswith("Model score ")]
        assert scored and all(" XGBoost 1a2b3c4d: p " in m for m in scored)
        picked = [m for m in scored if m.endswith(": picked to buy")]
        [(results, *_rest)] = seen["log"]
        assert len(picked) == len(results) >= 1
        [summary] = [m for m in messages if m.startswith("Model scoring summary: ")]
        assert summary.startswith(f"Model scoring summary: {len(scored)} pair(s) scored "
                                  f"({len(picked)} picked to buy, 0 picked to add to); ")
        assert summary.endswith("quote ages 1.0 to 2.0 hours (median 1.5); quotes moved 1.0 "
                                "to 1.0 cents (median 1.0)")

    def test_out_of_model_mode_nothing_is_scored(self, monkeypatch, caplog):
        exchange = _trim_exchange(monkeypatch)
        monkeypatch.setattr(main, "model_live", SimpleNamespace())
        code, seen, _report = _run_selling(exchange, monkeypatch, caplog, dry_run=True,
                                           rebalance=True)
        assert code == EXIT_OK
        [trims] = seen["plan_trims"]
        assert trims["model_score"] is None
        assert not any(m.startswith(("Model score", "Model scoring"))
                       for m in _messages(caplog))

    def test_a_real_money_run_sends_the_trim_and_the_buys(self, monkeypatch, caplog):
        exchange = _trim_exchange(monkeypatch, after=_AFTER_TRIM_BALANCE)
        stand_in = _ModelStandIn(held={frozenset(_SELL_TICKERS): config.ModelScore(
            p=0.5, row_quotes=_TRIM_ROW_QUOTES)}, chance=_at_k(0.75))
        monkeypatch.setattr(main, "model_live", stand_in)
        code, _seen, report = _run_selling(exchange, monkeypatch, caplog, dry_run=False,
                                           loaded=_loaded_model(_MODEL_MODE["model"]),
                                           rebalance=True, **_MODEL_MODE)
        assert code == EXIT_OK, _messages(caplog)[-5:]
        # The trim at the model's chance: the YES sold by an ask and the NO
        # closed by a YES bid, reduce-only, before any buy
        assert [(ticker, side) for ticker, side, _count, _tif in _sale_orders(exchange)] == [
            (_TICKER_SELL_EARLY, "ask"), (_TICKER_SELL_LATE, "bid")]
        assert stand_in.held_asked == [frozenset(_SELL_TICKERS)]
        [record] = report.sales
        assert record.kind == config.SALE_KIND_KELLY_TRIM and record.status != "simulated"
        # ... and the scored pairs bought
        _sales, buys = exchange.orders()
        assert buys and stand_in.scored

    @pytest.mark.parametrize("model_on, handed, why", [
        (True, False, "no loaded model was handed in"),
        (False, True, "while model mode is off"),
        (True, "other", "is not the one the run's settings name"),
    ])
    def test_a_run_whose_model_and_settings_disagree_reads_nothing(
            self, monkeypatch, caplog, model_on, handed, why):
        exchange = _trim_exchange(monkeypatch)
        monkeypatch.setattr(main, "model_live", _ModelStandIn())
        model = (None if handed is False
                 else _loaded_model(make_model_pin("logit", "0f1e2d3c")) if handed == "other"
                 else _loaded_model(_MODEL_MODE["model"]))
        changes = _MODEL_MODE if model_on else {}
        for run_dev in (False, True):
            with pytest.raises(ValueError, match=why):
                if run_dev:
                    main._run_dev(exchange.client, _args(dry_run=True),
                                  dataclasses.replace(live_settings(), **changes), model=model)
                else:
                    _run_selling(exchange, monkeypatch, caplog, dry_run=True, loaded=model,
                                 **changes)
        assert exchange.events == []

    def test_an_add_on_is_sized_at_the_model_s_chance_as_at_k(self, monkeypatch, caplog):
        # The held TS pair's chance at k 0.75 and its mid spread, and the main
        # pair's: the add-on and the buy come out as the same run at k sizes them
        cls = TestRunProdAddsToHeldPairs
        runs = []
        for model in (None, _loaded_model(_MODEL_MODE["model"])):
            changes = dict(_MODEL_MODE) if model else {
                **config.MODEL_FIXED_TOGGLES, "model": None}
            if model:
                monkeypatch.setattr(main, "model_live", _ModelStandIn(chance=_at_k(0.75)))
            results, _seen = cls._dry_run(cls()._client(monkeypatch), monkeypatch, caplog,
                                          add_on=True, loaded=model, interval_discount=0.75,
                                          **changes)
            runs.append(sorted((r.spec.pair.market_a.ticker, r.spec.x, r.spec.y,
                                round(r.spec.kelly_fraction, 9)) for r in results))
        assert runs[0] == runs[1]
        assert _TICKER_TS_EARLY in {ticker for ticker, *_rest in runs[1]}
        assert any(m.startswith("Model score TS-EARLY") and m.endswith(": picked to add to")
                   for m in _messages(caplog))

    def test_a_dev_run_scores_its_pairs_at_its_start_on_the_cached_listing(
            self, monkeypatch, caplog):
        # A dev run in model mode, at the chance k gives each pair, buys what
        # the same dev run at k buys; its pairs are scored on the run's own
        # client and the cached /series listing, at the scoring hour of its start
        runs = []
        listings = []
        real_listing = main.load_series_categories

        def listing(client):
            listings.append(real_listing(client))
            return listings[-1]

        monkeypatch.setattr(main, "load_series_categories", listing)
        for model in (None, _loaded_model(_MODEL_MODE["model"])):
            client = _live_shape_client(monkeypatch, balance_payload=_LIVE_BALANCE_PAYLOAD)
            captured = _capture_dev_simulation(monkeypatch)
            stand_in = _ModelStandIn(chance=_at_k(0.75))
            monkeypatch.setattr(main, "model_live", stand_in)
            settings = dataclasses.replace(live_settings(), interval_discount=0.75,
                                           **(_MODEL_MODE if model else {
                                               **config.MODEL_FIXED_TOGGLES, "model": None}))
            before = datetime.now(UTC)
            with caplog.at_level(logging.INFO):
                code = main._run_dev(client, SimpleNamespace(sandbox_balance=1000.0,
                                                             max_horizon_days=None),
                                     settings, model=model)
            assert code == EXIT_OK
            runs.append(sorted((r.spec.pair.market_a.ticker, r.spec.x, r.spec.y)
                               for r in captured["results"]))
            if model is None:
                assert stand_in.scored == []
            else:
                [call] = stand_in.scored
                assert call["series_categories"] is listings[-1]
                assert before - timedelta(seconds=1) <= call["now"] <= datetime.now(UTC)
                assert call["reads"] is None
        assert runs[0] == runs[1] and runs[0]

    def test_an_add_on_the_model_does_not_score_is_not_made(self, monkeypatch, caplog):
        cls = TestRunProdAddsToHeldPairs
        monkeypatch.setattr(main, "model_live", _ModelStandIn(
            chance=lambda pair: None if pair.held is not None else _at_k(0.75)(pair)))
        results, _seen = cls._dry_run(cls()._client(monkeypatch), monkeypatch, caplog,
                                      add_on=True, loaded=_loaded_model(_MODEL_MODE["model"]),
                                      **_MODEL_MODE)
        assert cls._MAIN in cls._traded(results)
        assert not {r for r in results if r.spec.pair.market_a.ticker == _TICKER_TS_EARLY}


# The held sellable pair's four asks as the trim reads them off its best bids
# (SELL-EARLY's YES and NO asks, then SELL-LATE's): the model's row, unmoved
_TRIM_ROW_QUOTES = (0.57, 0.45, 0.58, 0.44)


def _fake_write_dev_simulation(results, candidate_pairs, balance_cents):
    """Stand-in for reporter.write_dev_simulation() that reproduces its one
    real log line (reporter.py:544, "Dev simulation written: %s") so the
    BS-26 tests below can assert main._run_dev's caller side does not log a
    duplicate of it on any exit path.
    """
    logging.info("Dev simulation written: %s", "dev_sim.xlsx")
    return "dev_sim.xlsx"


class TestDevSimulationLoggedOnce:
    """BS-26: write_dev_simulation() already logs "Dev simulation written: %s"
    itself — main._run_dev must not repeat that line (with or without an
    "(empty)"/"(candidates only)" qualifier) on any of its three exit paths.
    """

    def test_empty_candidate_pairs_logs_written_once(self, caplog):
        caplog.set_level(logging.INFO)
        client = MagicMock()
        with (
            patch("kalshi_betting.main.fetch_shard_statuses", return_value=None),
            patch(
                "kalshi_betting.main.fetch_open_events_with_markets",
                side_effect=_fake_fetch(_stub_ingest()),
            ),
            patch("kalshi_betting.main.filter_markets_within_horizon", side_effect=lambda m, d: m),
            patch("kalshi_betting.main.find_time_series_pairs", return_value=[]),
            patch("kalshi_betting.main.enrich_with_orderbook_prices", return_value=[]),
            patch("kalshi_betting.main.write_dev_simulation", side_effect=_fake_write_dev_simulation),
        ):
            code = main._run_dev(client, SimpleNamespace(sandbox_balance=1000.0, max_horizon_days=None))

        assert code == EXIT_OK
        assert caplog.text.count("Dev simulation written:") == 1

    def test_empty_portfolio_logs_written_once(self, caplog):
        caplog.set_level(logging.INFO)
        client = MagicMock()
        pair = make_spec().pair
        with (
            patch("kalshi_betting.main.fetch_shard_statuses", return_value=None),
            patch(
                "kalshi_betting.main.fetch_open_events_with_markets",
                side_effect=_fake_fetch(_stub_ingest()),
            ),
            patch("kalshi_betting.main.filter_markets_within_horizon", side_effect=lambda m, d: m),
            patch("kalshi_betting.main.find_time_series_pairs", return_value=[pair]),
            patch("kalshi_betting.main.enrich_with_orderbook_prices", return_value=[pair]),
            patch("kalshi_betting.main.compute_trade", return_value=None),
            patch("kalshi_betting.main.select_portfolio", return_value=[]),
            patch("kalshi_betting.main.write_dev_simulation", side_effect=_fake_write_dev_simulation),
        ):
            code = main._run_dev(client, SimpleNamespace(sandbox_balance=1000.0, max_horizon_days=None))

        assert code == EXIT_OK
        assert caplog.text.count("Dev simulation written:") == 1

    def test_full_run_logs_written_once(self, caplog):
        caplog.set_level(logging.INFO)
        client = MagicMock()
        spec = make_spec()
        with (
            patch("kalshi_betting.main.fetch_shard_statuses", return_value=None),
            patch(
                "kalshi_betting.main.fetch_open_events_with_markets",
                side_effect=_fake_fetch(_stub_ingest()),
            ),
            patch("kalshi_betting.main.filter_markets_within_horizon", side_effect=lambda m, d: m),
            patch("kalshi_betting.main.find_time_series_pairs", return_value=[spec.pair]),
            patch("kalshi_betting.main.enrich_with_orderbook_prices", return_value=[spec.pair]),
            patch("kalshi_betting.main.compute_trade", return_value=spec),
            patch("kalshi_betting.main.select_portfolio", return_value=[spec]),
            patch(
                "kalshi_betting.main.execute_trades",
                return_value=[TradeResult(spec=spec, status="simulated")],
            ),
            patch("kalshi_betting.main.write_dev_simulation", side_effect=_fake_write_dev_simulation),
        ):
            code = main._run_dev(client, SimpleNamespace(sandbox_balance=1000.0, max_horizon_days=None))

        assert code == EXIT_OK
        assert caplog.text.count("Dev simulation written:") == 1


class TestLoggingRotation:
    """BS-25: kalshi_arb.log must rotate (5MB x 3 backups) instead of growing
    unbounded — a scheduler daemon re-runs this process every hour.

    Targets _setup_logging() directly rather than main(): logging.basicConfig()
    is a no-op once the root logger already has handlers (pytest installs its
    own), so the root logger is cleared first to actually exercise the handler
    configuration.
    """

    def test_setup_logging_file_handler_rotates(self, tmp_path):
        root = logging.getLogger()
        saved_handlers = root.handlers[:]
        saved_level = root.level
        root.handlers = []
        try:
            main._setup_logging(tmp_path / "kalshi_arb.log")

            file_handlers = [
                h for h in root.handlers
                if isinstance(h, logging.handlers.RotatingFileHandler)
            ]
            assert len(file_handlers) == 1
            handler = file_handlers[0]
            assert handler.maxBytes == 5 * 1024 * 1024
            assert handler.backupCount == 3
            # A plain FileHandler would satisfy isinstance(h, FileHandler) too,
            # so pin the concrete type — that is the whole point of BS-25
            assert type(handler) is logging.handlers.RotatingFileHandler
        finally:
            for h in root.handlers:
                h.close()
            root.handlers = saved_handlers
            root.level = saved_level

    @pytest.mark.usefixtures("saved_live_defaults")
    def test_main_installs_the_rotating_handler(self, tmp_path, monkeypatch):
        # End-to-end: main() must route through _setup_logging, so the
        # rotating handler is what a real run actually gets.
        root = logging.getLogger()
        saved_handlers = root.handlers[:]
        saved_level = root.level
        for h in saved_handlers:
            root.removeHandler(h)

        try:
            monkeypatch.setattr(main, "PROJECT_ROOT", tmp_path)
            monkeypatch.setattr(sys, "argv", ["kalshi_betting.main", "--mode", "dev"])
            with (
                patch("kalshi_betting.main.build_client", return_value=MagicMock()),
                patch("kalshi_betting.main.fetch_shard_statuses", return_value=None),
                patch(
                    "kalshi_betting.main.fetch_open_events_with_markets",
                    side_effect=_fake_fetch(_stub_ingest()),
                ),
                patch("kalshi_betting.main.filter_markets_within_horizon", side_effect=lambda m, d: m),
                patch("kalshi_betting.main.find_time_series_pairs", return_value=[]),
                patch("kalshi_betting.main.enrich_with_orderbook_prices", return_value=[]),
                patch("kalshi_betting.main.write_dev_simulation", return_value="dev_sim.xlsx"),
            ):
                with pytest.raises(SystemExit):
                    main.main()

            file_handlers = [
                h for h in root.handlers
                if isinstance(h, logging.handlers.RotatingFileHandler)
            ]
            assert len(file_handlers) == 1
        finally:
            # Close whatever main() attached so tmp_path teardown isn't blocked
            # by an open file handle on any platform, then restore the root
            # logger exactly as pytest had it configured.
            for h in root.handlers[:]:
                h.close()
                root.removeHandler(h)
            for h in saved_handlers:
                root.addHandler(h)
            root.setLevel(saved_level)


@pytest.mark.usefixtures("saved_live_defaults")
class TestDryRunInertInDev:
    """BS-32: --dry-run has no effect in dev mode (dev always simulates), so
    main() logs a warning naming that rather than leaving it silently
    ignored.
    """

    def test_dev_dry_run_logs_inert_warning(self, tmp_path, monkeypatch, caplog):
        caplog.set_level(logging.WARNING)
        monkeypatch.setattr(main, "PROJECT_ROOT", tmp_path)
        monkeypatch.setattr(sys, "argv", ["kalshi_betting.main", "--mode", "dev", "--dry-run"])

        with (
            patch("kalshi_betting.main.build_client", return_value=MagicMock()),
            patch("kalshi_betting.main.fetch_shard_statuses", return_value=None),
            patch(
                "kalshi_betting.main.fetch_open_events_with_markets",
                side_effect=_fake_fetch(_stub_ingest()),
            ),
            patch("kalshi_betting.main.filter_markets_within_horizon", side_effect=lambda m, d: m),
            patch("kalshi_betting.main.find_time_series_pairs", return_value=[]),
            patch("kalshi_betting.main.enrich_with_orderbook_prices", return_value=[]),
            patch("kalshi_betting.main.write_dev_simulation", return_value="dev_sim.xlsx"),
        ):
            with pytest.raises(SystemExit) as exc_info:
                main.main()

        assert exc_info.value.code == EXIT_OK
        assert "--dry-run is inert in dev mode" in caplog.text

    def test_prod_dry_run_does_not_log_inert_warning(self, tmp_path, monkeypatch, caplog):
        caplog.set_level(logging.WARNING)
        monkeypatch.setattr(main, "PROJECT_ROOT", tmp_path)
        monkeypatch.setattr(sys, "argv", ["kalshi_betting.main", "--mode", "prod", "--dry-run"])

        with (
            patch("kalshi_betting.main.build_client", return_value=MagicMock()),
            patch(
                "kalshi_betting.main.read_account_balance",
                return_value=_account(MIN_BALANCE_CENTS - 1),
            ),
        ):
            with pytest.raises(SystemExit):
                main.main()

        assert "--dry-run is inert in dev mode" not in caplog.text


def test_exit_code_constants_distinct():
    # Guard against a future accidental collision between the codes — the
    # scheduler's log-level mapping depends on them being distinguishable,
    # and EXIT_NO_TRADEABLE_SHARDS additionally drives its retry (TS-01).
    assert len({
        EXIT_OK,
        EXIT_SKIPPED_LOW_BALANCE,
        EXIT_TRADES_NEED_ATTENTION,
        EXIT_NO_TRADEABLE_SHARDS,
    }) == 4


@pytest.mark.usefixtures("saved_live_defaults")
class TestSandboxBalanceInertInProd:
    """
    TS-19: --sandbox-balance is read only by _run_dev. Passing it in prod
    silently did nothing, so an operator who meant to cap their exposure got
    full-size live orders. Mirrors the --dry-run-in-dev twin beside it.
    """

    @staticmethod
    def _run(argv, caplog):
        with patch.object(sys, "argv", argv), \
             patch("kalshi_betting.main.build_client", return_value=MagicMock()), \
             patch("kalshi_betting.main._run_prod", return_value=0), \
             patch("kalshi_betting.main._run_dev", return_value=0), \
             patch("kalshi_betting.main._setup_logging"), \
             caplog.at_level(logging.WARNING), \
             pytest.raises(SystemExit):
            main.main()
        return caplog.text

    def test_warns_when_passed_in_prod(self, caplog):
        text = self._run(
            ["main", "--mode", "prod", "--sandbox-balance", "50"], caplog)
        assert "--sandbox-balance is inert in prod mode" in text
        # It says what prod sizes on instead: the account's own portfolio value
        assert ("prod sizes on the account's portfolio value (its cash plus its open "
                "positions' value) and spends only its cash") in text

    def test_silent_when_not_passed_in_prod(self, caplog):
        text = self._run(["main", "--mode", "prod"], caplog)
        assert "--sandbox-balance" not in text

    def test_silent_in_dev(self, caplog):
        text = self._run(
            ["main", "--mode", "dev", "--sandbox-balance", "50"], caplog)
        assert "--sandbox-balance is inert" not in text


class TestMarketsAlwaysKept:
    """main._markets_always_kept names the markets the fetch keeps whatever
    their price or close: every held market and, when a trim or add-on would
    wait on the account's fills, every market it has traded, read once and
    handed back for both planners. It fails closed (None: keep every market)
    when the positions list was cut short or the fills cannot be read."""

    @staticmethod
    def _settings(rebalance, min_price_move=None):
        return config.LiveSettings(tier_floors=True, spread_band=(0.0, 1.0),
                                   interval_discount=0.75, size_cap=0.20,
                                   rebalance=rebalance,
                                   min_price_move=min_price_move if rebalance else None)

    def test_listing_cut_short_keeps_everything_and_reads_nothing(self, monkeypatch):
        reads = MagicMock()
        monkeypatch.setattr(main, "get_fill_times", reads)
        keep, fills = main._markets_always_kept(MagicMock(), self._settings(True, 0.1),
                                                {"H1": object()}, False)
        assert keep is None and fills is seller_mod.FILLS_NOT_READ
        reads.assert_not_called()

    def test_without_rebalancing_only_held_markets(self, monkeypatch):
        reads = MagicMock()
        monkeypatch.setattr(main, "get_fill_times", reads)
        keep, fills = main._markets_always_kept(MagicMock(), self._settings(False, 0.1),
                                                {"H1": object(), "H2": object()}, True)
        assert keep == frozenset({"H1", "H2"}) and fills is seller_mod.FILLS_NOT_READ
        reads.assert_not_called()

    def test_nothing_to_wait_for_reads_no_fills(self, monkeypatch):
        # With no wait and no minimum price move, neither planner reads fills.
        # The wait is set past LiveSettings' own check, since no saved file can hold 0
        settings = self._settings(True)
        object.__setattr__(settings, "rebalance_wait_days", 0)
        reads = MagicMock()
        monkeypatch.setattr(main, "get_fill_times", reads)
        keep, fills = main._markets_always_kept(MagicMock(), settings, {"H1": object()}, True)
        assert keep == frozenset({"H1"}) and fills is seller_mod.FILLS_NOT_READ
        reads.assert_not_called()

    @pytest.mark.parametrize("days", config.REBALANCE_WAIT_DAYS_CHOICES)
    def test_every_wait_the_run_can_have_reads_the_fills(self, monkeypatch, days):
        # The run's own "Wait after a trade" decides, with no minimum price move
        read = scanner_mod.FillTimes(latest={"T1": datetime(2026, 11, 1, tzinfo=UTC)},
                                     oldest=datetime(2026, 11, 1, tzinfo=UTC))
        reads = MagicMock(return_value=read)
        monkeypatch.setattr(main, "get_fill_times", reads)
        settings = dataclasses.replace(self._settings(True), rebalance_wait_days=days)
        keep, fills = main._markets_always_kept(MagicMock(), settings, {"H1": object()}, True)
        assert keep == frozenset({"H1", "T1"}) and fills is read
        reads.assert_called_once()

    def test_nothing_held_reads_no_fills(self, monkeypatch):
        reads = MagicMock()
        monkeypatch.setattr(main, "get_fill_times", reads)
        keep, fills = main._markets_always_kept(MagicMock(), self._settings(True, 0.1), {}, True)
        assert keep == frozenset() and fills is seller_mod.FILLS_NOT_READ
        reads.assert_not_called()

    def test_rebalancing_keeps_every_traded_market_and_hands_back_the_read(self, monkeypatch):
        read = scanner_mod.FillTimes(
            latest={"T1": datetime(2026, 11, 1, tzinfo=UTC), "H1": datetime(2026, 11, 2, tzinfo=UTC)},
            oldest=datetime(2026, 11, 1, tzinfo=UTC))
        reads = MagicMock(return_value=read)
        monkeypatch.setattr(main, "get_fill_times", reads)
        keep, fills = main._markets_always_kept(MagicMock(), self._settings(True, 0.1),
                                                {"H1": object()}, True)
        assert keep == frozenset({"H1", "T1"}) and fills is read
        reads.assert_called_once()

    def test_unreadable_fills_keep_everything(self, monkeypatch, caplog):
        monkeypatch.setattr(main, "get_fill_times", lambda client: None)
        with caplog.at_level(logging.INFO):
            keep, fills = main._markets_always_kept(MagicMock(), self._settings(True, 0.1),
                                                    {"H1": object()}, True)
        assert keep is None and fills is None
        assert any("Keeping every market this run" in m for m in caplog.messages)


class TestMarketExclusion:
    """A run never buys a market in an excluded category or tag, as either leg:
    main._market_exclusion judges each market by its own series, the fetch
    leaves such markets out, and _filter_markets_by_category takes out any the
    fetch kept. It fails closed on a series the listing lacks."""

    _LISTING = {
        "KXSKI": ("Climate and Weather", ("Ski Resorts",)),
        "KXBTC": ("Crypto", ("BTC",)),
    }

    @staticmethod
    def _settings(**changes):
        return config.LiveSettings(tier_floors=True, spread_band=(0.0, 1.0),
                                   interval_discount=0.75, size_cap=0.20, **changes)

    def test_no_filter_builds_no_test(self):
        assert main._market_exclusion(self._settings(), self._LISTING) is None
        markets = [SimpleNamespace(ticker="A", event_ticker="KXSKI-26DEC01")]
        assert main._filter_markets_by_category(markets, None) is markets

    def test_a_market_is_judged_by_its_own_series(self):
        excluded = main._market_exclusion(
            self._settings(exclude_tags=("Climate and Weather · Ski Resorts",)), self._LISTING)
        assert excluded(SimpleNamespace(event_ticker="KXSKI-26DEC01")) is True
        assert excluded(SimpleNamespace(event_ticker="KXBTC-26DEC01")) is False
        # Fails closed: a series the listing lacks, or no event ticker
        assert excluded(SimpleNamespace(event_ticker="KXNEW-26DEC01")) is True
        assert excluded(SimpleNamespace(event_ticker="")) is True

    def test_no_listing_excludes_every_market(self):
        excluded = main._market_exclusion(self._settings(exclude_categories=("Crypto",)), None)
        assert excluded(SimpleNamespace(event_ticker="KXBTC-26DEC01")) is True

    def test_the_market_filter_keeps_order_and_logs(self, caplog):
        excluded = main._market_exclusion(self._settings(exclude_categories=("Crypto",)),
                                          self._LISTING)
        markets = [SimpleNamespace(ticker=t, event_ticker=e) for t, e in
                   (("S1", "KXSKI-1"), ("B1", "KXBTC-1"), ("S2", "KXSKI-2"))]
        with caplog.at_level(logging.INFO):
            kept = main._filter_markets_by_category(markets, excluded)
        assert [m.ticker for m in kept] == ["S1", "S2"]
        assert any(m.startswith("Category/tag filter: 2 of 3 markets left for the finder")
                   for m in caplog.messages)

    _UNLISTED = ("Category/tag filter: {n} open market(s) left out because their series is not "
                 "in Kalshi's /series listing, so their category and tag are not known and may "
                 "be ones this run excludes (series: {series})")

    def _unlisted_lines(self, caplog):
        return [(r.levelno, r.getMessage()) for r in caplog.records
                if "/series listing" in r.getMessage()]

    def test_markets_with_no_listed_series_are_named_in_one_warning(self, caplog):
        # The fetch asks first and drops them, so the filter's list never held
        # them; a market both asked about counts once, and the series with the
        # most markets is named first
        unlisted: dict = {}
        excluded = main._market_exclusion(self._settings(exclude_categories=("Crypto",)),
                                          self._LISTING, unlisted_out=unlisted)
        market = lambda ticker, event: SimpleNamespace(ticker=ticker, event_ticker=event)  # noqa: E731
        dropped_by_the_fetch = [market("N1", "KXAAA-1"), market("N2", "KXNEW-1"),
                                market("N3", "KXNEW-1"), market("B1", "KXBTC-1")]
        assert all(excluded(m) for m in dropped_by_the_fetch)
        with caplog.at_level(logging.INFO):
            kept = main._filter_markets_by_category(
                [market("S1", "KXSKI-1"), market("N3", "KXNEW-1")], excluded, unlisted=unlisted)
        assert [m.ticker for m in kept] == ["S1"]
        assert self._unlisted_lines(caplog) == [
            (logging.WARNING, self._UNLISTED.format(n=3, series="KXNEW, KXAAA"))]

    def test_the_unlisted_warning_names_at_most_the_configured_number(self, caplog):
        unlisted = {f"KX{i:02d}": {f"M{i}"}
                    for i in range(config.CATEGORY_FILTER_MAX_NAMED_SERIES + 2)}
        with caplog.at_level(logging.INFO):
            main._filter_markets_by_category([], lambda m: True, unlisted=unlisted)
        named = ", ".join(sorted(unlisted)[:config.CATEGORY_FILTER_MAX_NAMED_SERIES])
        assert self._unlisted_lines(caplog) == [
            (logging.WARNING, self._UNLISTED.format(n=len(unlisted), series=f"{named}, and 2 more"))]

    def test_no_unlisted_warning_when_every_series_is_listed_or_none_is(self, caplog):
        # With no listing at all the pair filter's own WARNING says so: naming
        # every open market's series here would say nothing more
        for listing in (self._LISTING, None, {}):
            unlisted: dict = {}
            excluded = main._market_exclusion(self._settings(exclude_categories=("Crypto",)),
                                              listing, unlisted_out=unlisted)
            with caplog.at_level(logging.INFO):
                main._filter_markets_by_category(
                    [SimpleNamespace(ticker="B1", event_ticker="KXBTC-1")], excluded,
                    unlisted=unlisted)
            assert unlisted == {}
        assert self._unlisted_lines(caplog) == []

    @pytest.mark.parametrize("mode", ["prod", "dev"])
    def test_a_run_warns_of_the_markets_the_fetch_dropped_for_no_listed_series(
        self, monkeypatch, caplog, mode,
    ):
        # End to end: the fetch asks the run's own test and returns none of
        # them, and the run still says how many it left out
        settings = self._settings(exclude_categories=("Crypto",))
        new = SimpleNamespace(ticker="N1", event_ticker="KXNEW-1",
                              exchange_index=DEFAULT_EXCHANGE_INDEX)

        def fetch(client, inactive_shards=None, **kwargs):
            """Ask the run's test of one market with no listed series, and leave it out."""
            assert kwargs["excluded"](new) is True
            kwargs["ingest_out"].update(read=1, read_shards={DEFAULT_EXCHANGE_INDEX},
                                        never_paired=1)
            return []

        _seed_series_listing(self._LISTING)
        monkeypatch.setattr(main, "fetch_open_events_with_markets", fetch)
        monkeypatch.setattr(main, "fetch_shard_statuses", lambda client: None)
        monkeypatch.setattr(main, "get_held_positions", _held_positions())
        monkeypatch.setattr(main, "read_account_balance",
                            lambda client: _account(MIN_BALANCE_CENTS * 10))
        monkeypatch.setattr(main, "write_dev_simulation", lambda *a, **k: "dev_sim.xlsx")
        with caplog.at_level(logging.INFO):
            if mode == "prod":
                code = main._run_prod(MagicMock(), _args(), settings)
            else:
                code = main._run_dev(
                    MagicMock(), SimpleNamespace(sandbox_balance=1000.0, max_horizon_days=None),
                    settings)
        assert code == EXIT_OK
        assert self._unlisted_lines(caplog) == [
            (logging.WARNING, self._UNLISTED.format(n=1, series="KXNEW"))]

    def test_an_excluded_later_market_forms_no_pair(self):
        # The pair filter files a pair by its earlier market only; leaving out
        # an excluded later market means that pair is never formed at all
        early = scanner_mod._market_from_dict({
            "ticker": "BTC-MAR01", "event_ticker": "KXBTC-26MAR01",
            "title": "Will BTC exceed $80k by March 1, 2026?", "status": "active",
            "close_time": "2026-03-01T00:00:00Z", "yes_ask_dollars": "0.20",
            "no_ask_dollars": "0.80"}, "Bitcoin record")
        late = scanner_mod._market_from_dict({
            "ticker": "BTC-MAR11", "event_ticker": "KXSKI-26MAR11",
            "title": "Will BTC exceed $80k by March 11, 2026?", "status": "active",
            "close_time": "2026-03-11T00:00:00Z", "yes_ask_dollars": "0.70",
            "no_ask_dollars": "0.30"}, "Bitcoin record")
        settings = self._settings(exclude_tags=("Ski Resorts",))
        found = scanner_mod.find_time_series_pairs(MagicMock(), held_tickers=set(),
                                                   markets=[early, late], settings=settings)
        assert [(p.market_a.ticker, p.market_b.ticker) for p in found] == [
            ("BTC-MAR01", "BTC-MAR11")]
        kept = main._filter_markets_by_category(
            [early, late], main._market_exclusion(settings, self._LISTING))
        assert scanner_mod.find_time_series_pairs(MagicMock(), held_tickers=set(),
                                                  markets=kept, settings=settings) == []
