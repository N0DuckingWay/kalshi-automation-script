"""Tests for reporter.py — sidecar locking, atomic save, and lock-timeout
fallback around append_to_prod_log() (BS-18), the run note (main._run_prod's
live toggles) it appends to the separator row on both paths, plus the row/Notes/candidates
sheet layout after the 2026-09 strategy change (side-neutral x/y headers, the
"[<pair_type>: <SIDE_A> A / <SIDE_B> B nB=… fees=$…] " Notes prefix, and the
"nB (NO ask)" candidates column), and the run result main.py --result-file writes
(trade_record, report_trades — with the Kalshi category and tag it files each
record under — write_run_report and RunReportHandler). All tests run offline
against tmp_path; no real Kalshi API interaction.

The lock-timeout test pre-acquires the sidecar lock file from a *separate*
open() call in the test itself. This genuinely conflicts with reporter's own
_acquire_lock() even though both run in the same process: flock() locks are
scoped to the open file description, not the process, so two independent
open() calls on the same path do contend for the lock.
"""
import dataclasses
import fcntl
import json
import logging
import re
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

import openpyxl
import pytest

from kalshi_betting import config, reporter, seller
from kalshi_betting.reporter import TradeResult
from kalshi_betting.scanner import ApiMarket, CandidatePair, HeldPair, leg_prices, leg_sides
from kalshi_betting.strategy import TradeSpec

from .test_scheduler import _host_zone

_STATUS_COL_INDEX = 16  # 0-based index of the "Status" column in a data row tuple


def make_market(ticker: str) -> ApiMarket:
    """Build a minimal real ApiMarket (not a MagicMock) so display_title() and
    the close_time formatting in _result_to_row behave exactly as in prod."""
    return ApiMarket(
        ticker=ticker,
        event_ticker=f"EVT-{ticker}",
        title=f"Will {ticker} happen?",
        subtitle="",
        status="active",
        close_time=None,
    )


def make_result(
    ticker_suffix: str,
    status: str = "executed",
    pair_type: str = "time_series",
    error: str | None = None,
) -> TradeResult:
    """Factory for a valid TradeResult with a real CandidatePair/TradeSpec,
    matching the fields reporter._result_to_row reads off spec.pair and spec.

    The default pair is a coherent time-series pair under the 2026-09
    direction: the LATER contract (market_b) is priced above the earlier
    (pA=0.30 → pB=0.60), the legs bought are YES on A at pA=0.30 and NO on B at
    nB=0.40, and nA=0.70 is A's reporting-only NO ask. `pair_type` can be set
    to another type to check how reporter handles a result the side helpers
    cannot describe."""
    pair = CandidatePair(
        market_a=make_market(f"TICK-A-{ticker_suffix}"),
        market_b=make_market(f"TICK-B-{ticker_suffix}"),
        pA=0.30,
        pB=0.60,
        nA=0.70,
        tradeable=True,
        canonical_title="test pair",
        pair_type=pair_type,
        nB=0.40,
    )
    spec = TradeSpec(
        pair=pair,
        x=5,
        y=5,
        total_cost=4.75,
        total_cost_with_fees=4.85,
        min_payoff=0.25,
        profit_ratio=0.05,
        days_to_close=10,
        monthly_profit_ratio=0.15,
        kelly_p=0.6,
        kelly_fraction=0.1,
    )
    return TradeResult(spec=spec, status=status, error=error)


def _count_data_rows(path) -> int:
    """Count actual trade data rows in a saved log, distinguishing them from
    the header row and the run-separator banner rows (which only populate
    column 1, leaving the Status column empty)."""
    wb = openpyxl.load_workbook(path)
    ws = wb.active
    count = 0
    for row in ws.iter_rows(min_row=2, values_only=True):
        if row[_STATUS_COL_INDEX]:
            count += 1
    return count


@pytest.fixture
def reporter_paths(tmp_path, monkeypatch):
    """Point reporter's module-level path constants at tmp_path so tests never
    touch the real repo-root trade_log.xlsx."""
    log_path = tmp_path / "trade_log.xlsx"
    lock_path = tmp_path / "trade_log.xlsx.lock"
    monkeypatch.setattr(reporter, "PROD_LOG_PATH", log_path)
    monkeypatch.setattr(reporter, "_LOCK_PATH", lock_path)
    monkeypatch.setattr(reporter, "PROJECT_ROOT", tmp_path)
    return log_path, lock_path


class TestAppendToProdLog:
    def test_two_sequential_appends_preserve_all_rows(self, reporter_paths):
        log_path, _ = reporter_paths
        run1 = [make_result("1"), make_result("2")]
        run2 = [make_result("3")]

        reporter.append_to_prod_log(run1, balance_before=100.0, balance_after=95.0)
        reporter.append_to_prod_log(run2, balance_before=95.0, balance_after=90.0)

        assert _count_data_rows(log_path) == 3

    def test_no_tmp_residue_after_save(self, reporter_paths):
        log_path, _ = reporter_paths
        reporter.append_to_prod_log([make_result("1")], balance_before=100.0, balance_after=95.0)

        tmp_file = log_path.with_name(log_path.name + ".tmp")
        assert not tmp_file.exists()
        assert log_path.exists()

    def test_returns_prod_log_path_on_success(self, reporter_paths):
        log_path, _ = reporter_paths
        result_path = reporter.append_to_prod_log([make_result("1")], 100.0, 95.0)
        assert result_path == log_path

    def test_lock_timeout_writes_fallback_and_warns(self, reporter_paths, monkeypatch, caplog, tmp_path):
        log_path, lock_path = reporter_paths
        # Small deadline/poll so the test doesn't actually wait ~30s.
        monkeypatch.setattr(reporter, "_LOCK_TIMEOUT_SECONDS", 0.2)
        monkeypatch.setattr(reporter, "_LOCK_POLL_SECONDS", 0.05)

        lock_path.touch()
        held_fh = open(lock_path, "r+")
        fcntl.flock(held_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            with caplog.at_level(logging.WARNING):
                result_path = reporter.append_to_prod_log([make_result("x")], 50.0, 45.0)
        finally:
            fcntl.flock(held_fh.fileno(), fcntl.LOCK_UN)
            held_fh.close()

        # Never touches the shared log — a fresh timestamped file instead.
        assert result_path != log_path
        assert not log_path.exists()
        assert result_path.parent == tmp_path
        assert result_path.name.startswith("trade_log_")
        assert result_path.exists()
        assert _count_data_rows(result_path) == 1

        assert any(
            rec.levelno == logging.WARNING and "Could not acquire lock" in rec.message
            for rec in caplog.records
        )

        # No .tmp residue from the fallback path either.
        assert not result_path.with_name(result_path.name + ".tmp").exists()

    def test_lock_open_oserror_falls_back_without_raising(
        self, reporter_paths, monkeypatch, caplog, tmp_path
    ):
        # A filesystem error while creating/opening the sidecar (read-only
        # mount, permissions, ENOSPC) must not kill the save — it degrades to
        # the lock-free standalone fallback file.
        log_path, _ = reporter_paths

        def boom(*args, **kwargs):
            raise OSError(30, "Read-only file system")

        # reporter's module globals are consulted before builtins, so this
        # replaces only reporter's own open() call in _acquire_lock — openpyxl
        # still saves normally through its own module's open().
        monkeypatch.setattr(reporter, "open", boom, raising=False)

        with caplog.at_level(logging.WARNING):
            result_path = reporter.append_to_prod_log([make_result("x")], 50.0, 45.0)

        assert result_path != log_path
        assert not log_path.exists()
        assert result_path.parent == tmp_path
        assert result_path.name.startswith("trade_log_")
        assert _count_data_rows(result_path) == 1

        assert any(
            rec.levelno == logging.WARNING and "Could not open lock file" in rec.message
            for rec in caplog.records
        )


class TestResultToRow:
    """The 18-column row contract and the Notes prefix that names each
    market's side (from scanner.leg_sides) — the only place a workbook whose
    header row predates the side-neutral x/y headers records which side each
    count bought, and the only place a time-series row records nB."""

    def test_row_has_18_values_in_column_order(self):
        result = make_result("1", error="YES leg FoK not filled")
        run_ts = datetime(2026, 9, 8, 9, 0, 0)

        row = reporter._result_to_row(result, run_ts)

        assert len(row) == 18
        assert len(row) == len(reporter._TRADE_COLUMNS)
        assert row[0] == "2026-09-08"
        assert row[1] == "09:00:00"
        assert row[3] == "TICK-A-1"
        assert row[5] == "TICK-B-1"
        # pA, pB, nA in MARKET order; x/y are market A's and market B's counts
        assert row[8] == pytest.approx(0.30)
        assert row[9] == pytest.approx(0.60)
        assert row[10] == pytest.approx(0.70)
        assert row[11] == 5
        assert row[12] == 5
        # TS-12: the column is fee-INCLUSIVE now (total_cost_with_fees,
        # 4.85), not the contract-only total_cost of 4.75.
        assert row[13] == pytest.approx(4.85)
        assert row[14] == pytest.approx(0.25)
        assert row[15] == pytest.approx(0.05)
        assert row[16] == "executed"
        # Notes = prefix + the trader's error text, verbatim
        assert row[17] == "[time_series: YES A / NO B nB=0.4000 fees=$0.10] YES leg FoK not filled"

    def test_notes_prefix_time_series_names_sides_and_nb(self):
        row = reporter._result_to_row(make_result("1"), datetime(2026, 9, 8))
        assert row[17] == "[time_series: YES A / NO B nB=0.4000 fees=$0.10] "

    def test_a_result_of_another_pair_type_is_given_no_sides(self):
        # scanner.leg_sides gives sides to time-series pairs only, so a row
        # is never written for another type with the NO-on-A, YES-on-B sides;
        # a run hands the trade log none (select_portfolio refuses such a
        # pair before any order)
        with pytest.raises(ValueError,
                           match=re.escape("not a time-series pair type: 'same_title'")):
            reporter._result_to_row(make_result("1", pair_type="same_title"),
                                    datetime(2026, 9, 8))

    @pytest.mark.parametrize("pair_type, prefix", [
        ("time_series", "[time_series: YES A / NO B nB=0.4000 fees=$0.10 adds to 30 held] "),
    ])
    def test_an_add_on_row_names_the_held_count(self, pair_type, prefix):
        # A trade adding to a held pair says so inside the Notes bracket; no
        # column is added and every other cell is as for an ordinary row
        result = make_result("1", pair_type=pair_type, error="YES leg FoK not filled")
        ordinary = reporter._result_to_row(result, datetime(2026, 9, 8))
        result.spec.pair.held = HeldPair(
            sides=(("TICK-A-1", "yes"), ("TICK-B-1", "no")), count=30.0,
            cost_dollars=18.9, value_dollars=18.0, fees_dollars=0.9)
        row = reporter._result_to_row(result, datetime(2026, 9, 8))
        assert len(row) == 18
        assert row[17] == prefix + "YES leg FoK not filled"
        assert row[:17] == ordinary[:17]

    def test_trade_column_headers_are_side_neutral(self):
        headers = [h for h, _ in reporter._TRADE_COLUMNS]
        assert len(headers) == 18
        assert headers[11] == "x — A leg"
        assert headers[12] == "y — B leg"
        assert headers[14] == "Profit if won ($)"
        # _apply_number_formats' hardcoded indices depend on this order
        assert headers[8:11] == ["pA (YES ask)", "pB (YES ask)", "nA (NO ask)"]
        assert headers[13] == "Total Cost incl. fees ($)"
        assert headers[15] == "Profit Ratio (%)"


class TestExistingWorkbookHeaderRow:
    def test_second_append_leaves_original_header_row_untouched(self, reporter_paths):
        # _append_locked writes headers only when it CREATES the workbook, so a
        # shared log written under an older header vocabulary keeps it — the
        # per-row Notes prefix is what disambiguates the new rows.
        log_path, _ = reporter_paths
        reporter.append_to_prod_log([make_result("1")], balance_before=100.0, balance_after=95.0)

        legacy_headers = [f"Legacy header {i}" for i in range(1, 19)]
        wb = openpyxl.load_workbook(log_path)
        ws = wb.active
        for col_idx, header in enumerate(legacy_headers, start=1):
            ws.cell(row=1, column=col_idx, value=header)
        wb.save(log_path)

        reporter.append_to_prod_log([make_result("2")], balance_before=95.0, balance_after=90.0)

        ws = openpyxl.load_workbook(log_path).active
        assert [ws.cell(row=1, column=c).value for c in range(1, 19)] == legacy_headers
        assert _count_data_rows(log_path) == 2

    def test_fallback_workbook_gets_the_new_headers(self, reporter_paths):
        _, lock_path = reporter_paths
        # A fresh workbook — the fallback path always creates one — carries
        # the current header vocabulary.
        path = reporter._write_fallback_log([make_result("1")], 100.0, 95.0)
        ws = openpyxl.load_workbook(path).active
        headers = [ws.cell(row=1, column=c).value for c in range(1, 19)]
        assert headers == [h for h, _ in reporter._TRADE_COLUMNS]
        assert headers[11] == "x — A leg"


def _separator_rows(path) -> list:
    """Every run-separator banner in a saved log, in order: the column-1
    values beginning "── Run:" (a banner populates column 1 only)."""
    ws = openpyxl.load_workbook(path).active
    return [row[0] for row in ws.iter_rows(min_row=2, values_only=True)
            if isinstance(row[0], str) and row[0].startswith("── Run:")]


class TestSeparatorRunNote:
    """append_to_prod_log's run_note (main._run_prod passes the run's live
    toggles) is appended to the separator banner on BOTH paths — the shared
    log and the lock-timeout fallback file — never as a column; with no note
    the banner ends at its trade count."""

    _NOTE = "settings: tier floors off | spread band 0-0.5 | k 0.8"
    _BANNER = re.compile(
        r"^── Run: \d{4}-\d{2}-\d{2} \d{2}:\d{2} P[SD]T  \|  Balance before: \$100\.00  →  "
        r"after: \$95\.00  \|  1 trade\(s\)$")

    def test_the_shared_log_carries_the_note(self, reporter_paths):
        log_path, _ = reporter_paths
        reporter.append_to_prod_log([make_result("1")], 100.0, 95.0, run_note=self._NOTE)
        (banner,) = _separator_rows(log_path)
        assert banner.endswith(f"1 trade(s)  |  {self._NOTE}")
        assert self._BANNER.match(banner.removesuffix(f"  |  {self._NOTE}"))

    def test_no_note_leaves_the_banner_as_it_was(self, reporter_paths):
        log_path, _ = reporter_paths
        reporter.append_to_prod_log([make_result("1")], 100.0, 95.0)
        reporter.append_to_prod_log([make_result("2")], 100.0, 95.0, run_note="")
        banners = _separator_rows(log_path)
        assert len(banners) == 2
        assert all(self._BANNER.match(b) for b in banners), banners

    def test_the_note_adds_no_column(self, reporter_paths):
        log_path, _ = reporter_paths
        reporter.append_to_prod_log([make_result("1")], 100.0, 95.0, run_note=self._NOTE)
        ws = openpyxl.load_workbook(log_path).active
        assert ws.max_column == len(reporter._TRADE_COLUMNS)
        assert _count_data_rows(log_path) == 1

    def test_the_fallback_file_carries_the_note(self, reporter_paths):
        path = reporter._write_fallback_log([make_result("1")], 100.0, 95.0, run_note=self._NOTE)
        (banner,) = _separator_rows(path)
        assert banner.endswith(f"1 trade(s)  |  {self._NOTE}")
        path = reporter._write_fallback_log([make_result("2")], 100.0, 95.0)
        (banner,) = _separator_rows(path)
        assert self._BANNER.match(banner)

    def test_a_lock_timeout_hands_the_note_to_the_fallback(self, reporter_paths, monkeypatch):
        # The path append_to_prod_log takes when another process holds the log
        _, lock_path = reporter_paths
        monkeypatch.setattr(reporter, "_LOCK_TIMEOUT_SECONDS", 0.2)
        monkeypatch.setattr(reporter, "_LOCK_POLL_SECONDS", 0.05)
        lock_path.touch()
        held_fh = open(lock_path, "r+")
        fcntl.flock(held_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            path = reporter.append_to_prod_log([make_result("x")], 100.0, 95.0,
                                               run_note=self._NOTE)
        finally:
            fcntl.flock(held_fh.fileno(), fcntl.LOCK_UN)
            held_fh.close()
        (banner,) = _separator_rows(path)
        assert banner.endswith(f"  |  {self._NOTE}")


def _clock_at(at: datetime) -> type:
    """A stand-in for reporter's `datetime` whose now() is `at` (in the zone asked for)."""
    class _Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return at if tz is None else at.astimezone(tz)
    return _Clock


class TestTimesAreOnTheBotsClock:
    """Every time reporter writes is Pacific time, the bot's own clock, whatever
    zone this computer is set to, so live_portfolio (which reads the trade log's
    times back as Pacific) still matches each purchase to its Kalshi order after
    the computer moves to another zone. The banner names the zone."""

    # 06:05:59 UTC on 2026-11-23 is 22:05:59 the day before in Pacific standard time
    _WINTER = datetime(2026, 11, 23, 6, 5, 59, 123456, tzinfo=UTC)

    @staticmethod
    def _first_row(path) -> tuple:
        """The banner and the first data row's Date and Time."""
        ws = openpyxl.load_workbook(path).active
        rows = list(ws.iter_rows(min_row=2, values_only=True))
        return rows[0][0], rows[1][0], rows[1][1]

    @pytest.mark.parametrize("host", ["America/Phoenix", "UTC", "Asia/Tokyo",
                                      "America/Los_Angeles"])
    def test_the_shared_log_is_in_pacific_time(self, reporter_paths, monkeypatch, host):
        log_path, _ = reporter_paths
        monkeypatch.setattr(reporter, "datetime", _clock_at(self._WINTER))
        with _host_zone(host):
            reporter.append_to_prod_log([make_result("1")], 100.0, 95.0)
        banner, day, clock = self._first_row(log_path)
        assert banner.startswith("── Run: 2026-11-22 22:05 PST  |  ")
        assert (day, clock) == ("2026-11-22", "22:05:59")

    def test_daylight_time_is_named_pdt(self, reporter_paths, monkeypatch):
        log_path, _ = reporter_paths
        summer = datetime(2026, 7, 1, 16, 30, tzinfo=UTC)
        monkeypatch.setattr(reporter, "datetime", _clock_at(summer))
        with _host_zone("America/Phoenix"):
            reporter.append_to_prod_log([make_result("1")], 100.0, 95.0)
        banner, day, clock = self._first_row(log_path)
        assert banner.startswith("── Run: 2026-07-01 09:30 PDT  |  ")
        assert (day, clock) == ("2026-07-01", "09:30:00")

    def test_the_fallback_file_is_in_pacific_time(self, reporter_paths, monkeypatch):
        monkeypatch.setattr(reporter, "datetime", _clock_at(self._WINTER))
        with _host_zone("America/Phoenix"):
            path = reporter._write_fallback_log([make_result("1")], 100.0, 95.0)
        assert path.name == "trade_log_2026-11-22_220559_123456.xlsx"
        banner, day, clock = self._first_row(path)
        assert banner.startswith("── Run: 2026-11-22 22:05 PST  |  ")
        assert (day, clock) == ("2026-11-22", "22:05:59")

    def test_the_dev_simulation_is_in_pacific_time(self, reporter_paths, monkeypatch):
        monkeypatch.setattr(reporter, "datetime", _clock_at(self._WINTER))
        with _host_zone("America/Phoenix"):
            path = reporter.write_dev_simulation([make_result("1")], [], balance_cents=100_000)
        assert path.name == "dev_simulation_2026-11-22_220559_123456.xlsx"
        summary = openpyxl.load_workbook(path)["Simulated Trades"].cell(row=2, column=1).value
        assert summary.startswith("DEV SIMULATION  |  Run: 2026-11-22 22:05 PST  |  ")

    def test_a_zone_that_cannot_load_falls_back_to_this_computers(
        self, reporter_paths, monkeypatch, caplog
    ):
        # A row an hour off beats a trade-log write that fails after real orders
        log_path, _ = reporter_paths
        monkeypatch.setattr(reporter, "datetime", _clock_at(self._WINTER))
        monkeypatch.setattr(reporter, "SCHEDULED_RUN",
                            dataclasses.replace(config.SCHEDULED_RUN, timezone="Nowhere/Missing"))
        with _host_zone("America/Phoenix"), caplog.at_level(logging.WARNING):
            reporter.append_to_prod_log([make_result("1")], 100.0, 95.0)
        banner, day, clock = self._first_row(log_path)
        assert banner.startswith("── Run: 2026-11-22 23:05 MST  |  ")
        assert (day, clock) == ("2026-11-22", "23:05:59")
        assert any("'Nowhere/Missing' could not be loaded" in r.getMessage()
                   for r in caplog.records)


class TestWriteDevSimulationCandidatesSheet:
    def test_candidates_sheet_has_nb_column_and_percent_formats(self, reporter_paths):
        ts_result = make_result("1")
        path = reporter.write_dev_simulation(
            [ts_result], [ts_result.spec.pair], balance_cents=100_000,
        )

        wb = openpyxl.load_workbook(path)
        ws = wb["All Candidates"]
        # 1-based worksheet columns throughout, matching _apply_number_formats
        header = lambda col: ws.cell(row=1, column=col).value  # noqa: E731
        assert ws.max_column == 13
        assert header(10) == "nA (NO ask)"
        assert header(11) == "nB (NO ask)"
        assert header(12) == "Price Diff"
        assert header(13) == "Tradeable?"

        # Row 2 is the time-series candidate
        assert ws.cell(row=2, column=1).value == "time_series"
        assert ws.cell(row=2, column=11).value == pytest.approx(0.40)
        # Price Diff is the gap the finder tested: the later market's YES ask
        # above the earlier's, pB − pA
        assert ws.cell(row=2, column=12).value == pytest.approx(0.30)
        assert ws.max_row == 2

        # Percent formats on the five price columns pA, pB, nA, nB, Price Diff
        for col in (8, 9, 10, 11, 12):
            assert ws.cell(row=2, column=col).number_format == "0.00%"
        assert ws.cell(row=2, column=13).number_format != "0.00%"

    def test_simulated_trades_sheet_rows_carry_notes_prefix(self, reporter_paths):
        result = make_result("1")
        path = reporter.write_dev_simulation([result], [result.spec.pair], balance_cents=100_000)
        ws = openpyxl.load_workbook(path)["Simulated Trades"]
        # Row 1 headers, row 2 the merged summary banner, row 3 the trade
        assert ws.cell(row=3, column=17).value == "executed"
        assert ws.cell(row=3, column=18).value == "[time_series: YES A / NO B nB=0.4000 fees=$0.10] "


class _FrozenDatetime:
    """datetime stand-in whose now() always returns one fixed instant.

    Installed over reporter's module-global `datetime` (reporter.py imports it
    at module scope), so two successive writes render the IDENTICAL filename
    timestamp. That forces the TS-18 collision deterministically instead of
    waiting for two real writes to land in one microsecond — which is only a
    workable test because the fix is exclusive creation, not merely a finer
    timestamp. Under a microseconds-only fix this fixture would make even
    correct code emit a single filename.
    """

    FIXED = datetime(2026, 9, 13, 1, 2, 3, 456789, tzinfo=UTC)

    @classmethod
    def now(cls, tz=None):
        return cls.FIXED


class TestOutputFilenameCollisions:
    """TS-18: a second output written in the same instant must never overwrite
    the first. The fallback log is the sharpest case — it exists precisely to
    guarantee 'this run's rows are never silently dropped' (reporter.py module
    docstring), and before this fix it was the one write path in the module with
    neither a lock, an atomic rename, nor a unique name."""

    def test_fallback_filename_carries_microseconds(self, reporter_paths):
        # Six extra zero-padded digits keep two near-simultaneous fallbacks off
        # the collision path at all. %f is always six digits, so this pins the
        # format with no clock control.
        path = reporter._write_fallback_log([make_result("1")], 100.0, 95.0)
        assert re.fullmatch(r"trade_log_\d{4}-\d{2}-\d{2}_\d{6}_\d{6}\.xlsx", path.name)

    def test_two_fallback_writes_at_one_instant_both_survive(
        self, reporter_paths, monkeypatch
    ):
        # The load-bearing test: distinct paths alone would only restate that a
        # suffix was typed. Each file must still hold ITS OWN row — that is what
        # proves no run's rows were dropped.
        monkeypatch.setattr(reporter, "datetime", _FrozenDatetime)

        first = reporter._write_fallback_log([make_result("A")], 100.0, 95.0)
        second = reporter._write_fallback_log([make_result("B")], 95.0, 90.0)

        assert first != second
        assert second.name.endswith("-1.xlsx")
        assert first.exists()
        assert second.exists()
        assert _count_data_rows(first) == 1
        assert _count_data_rows(second) == 1

    def test_two_dev_simulations_at_one_instant_both_survive(
        self, reporter_paths, monkeypatch
    ):
        monkeypatch.setattr(reporter, "datetime", _FrozenDatetime)

        first = reporter.write_dev_simulation(
            [make_result("A")], [], balance_cents=100_000
        )
        second = reporter.write_dev_simulation(
            [make_result("B")], [], balance_cents=100_000
        )

        assert first != second
        assert second.name.endswith("-1.xlsx")
        assert first.exists()
        assert second.exists()


# ─────────────────────────────────────────────
# Run result (main.py --result-file)
# ─────────────────────────────────────────────

def _strict_json(path) -> dict:
    """
    Parse a run result file as strict JSON.

    Args:
        path (Path): The result file.

    Returns:
        dict: The parsed record.

    Raises:
        AssertionError: If the file holds NaN or an infinity.
    """
    def refuse(token):
        """
        Fail on a constant strict JSON has not.

        Args:
            token (str): "NaN", "Infinity" or "-Infinity".

        Raises:
            AssertionError: Always.
        """
        raise AssertionError(f"not strict JSON: {token}")

    return json.loads(path.read_text(encoding="utf-8"), parse_constant=refuse)


def _run_report(**changes) -> reporter.RunReport:
    """
    Build a filled-in RunReport for write_run_report.

    Args:
        **changes: Fields to set instead of the defaults here.

    Returns:
        reporter.RunReport: A report of a real-money run with one executed pair.
    """
    fields = {
        "dry_run": False, "started_at": datetime(2026, 9, 28, 16, 0, 5, tzinfo=UTC),
        "settings": "tier floors off | spread band 0-0.5",
        "defaults": "live_defaults.json, saved …",
        "message": "Submitted 1 of 1 order pair(s) successfully.",
        "balance_before": 100.0, "balance_after": 99.5, "portfolio_value_before": 180.25,
        "trades": [reporter.trade_record(make_result("R"))],
        "warnings": ["WARNING: Running in PRODUCTION mode — real money will be used!"],
    }
    fields.update(changes)
    return reporter.RunReport(**fields)


class TestTradeRecord:
    """trade_record describes a pair in the trade log's terms: market A then
    B, the side each leg bought (scanner.leg_sides) and the price it was sized
    at (scanner.leg_prices)."""

    @pytest.mark.parametrize("pair_type, sides, prices", [
        ("time_series", ("yes", "no"), (0.30, 0.40)),
    ])
    def test_each_leg_is_described_by_the_pair_type(self, pair_type, sides, prices):
        result = make_result("X", status="rolled_back", pair_type=pair_type,
                             error="YES leg FoK not filled")
        pair = result.spec.pair
        record = reporter.trade_record(result)
        # The one source of truth for sides and prices, and what they give here
        assert (record.a.side, record.b.side) == leg_sides(pair_type) == sides
        assert (record.a.price, record.b.price) == tuple(
            round(p, 4) for p in leg_prices(pair)) == prices
        assert record == reporter.TradeRecord(
            status="rolled_back", error="YES leg FoK not filled", pair_type=pair_type,
            title="test pair",
            a=reporter.LegRecord("TICK-A-X", "Will TICK-A-X happen?", sides[0], 5, prices[0]),
            b=reporter.LegRecord("TICK-B-X", "Will TICK-B-X happen?", sides[1], 5, prices[1]),
            cost_with_fees=4.85, profit_if_won=0.25)

    def test_a_figure_that_is_not_finite_is_recorded_as_not_known(self, tmp_path):
        result = make_result("N")
        result.spec.total_cost_with_fees = float("nan")
        result.spec.min_payoff = float("inf")
        record = reporter.trade_record(result)
        assert record.cost_with_fees is None and record.profit_if_won is None
        # So the result can still be written as strict JSON
        path = tmp_path / "result.json"
        reporter.write_run_report(path, _run_report(trades=[record]), 0)
        assert _strict_json(path)["trades"][0]["cost_with_fees"] is None

    def test_an_add_on_records_the_held_count(self, tmp_path):
        # A trade adding to a held pair records the count held on each
        # market; any other trade records None, and both write as JSON
        result = make_result("H")
        assert reporter.trade_record(result).adds_to_held is None
        result.spec.pair.held = HeldPair(
            sides=(("TICK-A-H", "yes"), ("TICK-B-H", "no")), count=30.0,
            cost_dollars=18.9, value_dollars=18.0, fees_dollars=0.9)
        record = reporter.trade_record(result)
        assert record.adds_to_held == 30.0
        assert dataclasses.replace(record, adds_to_held=None) == reporter.trade_record(
            make_result("H"))
        path = tmp_path / "result.json"
        reporter.write_run_report(path, _run_report(trades=[record]), 0)
        assert _strict_json(path)["trades"][0]["adds_to_held"] == 30.0

    def test_records_are_frozen(self):
        record = reporter.trade_record(make_result("F"))
        with pytest.raises(dataclasses.FrozenInstanceError):
            record.status = "executed"
        with pytest.raises(dataclasses.FrozenInstanceError):
            record.a.count = 0


class TestReportTrades:
    """report_trades never raises: a pair trade_record cannot describe is
    logged as an ERROR and kept, in its place, as what could be read of it."""

    def test_a_pair_that_cannot_be_described_is_logged_and_kept_in_order(self, caplog):
        first = make_result("1")
        last = make_result("3", status="failed", error="NO leg FoK not filled")
        # leg_prices reads nB directly, so a pair without it cannot be priced
        broken_pair = SimpleNamespace(
            pair_type="time_series", canonical_title="broken pair", pA=0.3,
            market_a=SimpleNamespace(ticker="TA"), market_b=SimpleNamespace(ticker="TB"))
        broken = TradeResult(spec=SimpleNamespace(pair=broken_pair, x=3, y=4),
                             status="manual_review", error="position lookup failed")
        with caplog.at_level(logging.ERROR):
            records = reporter.report_trades([first, broken, last])
        assert [r.status for r in records] == ["executed", "manual_review", "failed"]
        assert records[0] == reporter.trade_record(first)
        assert records[2] == reporter.trade_record(last)
        assert records[1] == reporter.TradeRecord(
            status="manual_review", error="position lookup failed", pair_type="time_series",
            title="broken pair", a=reporter.LegRecord("TA", None, None, 3, None),
            b=reporter.LegRecord("TB", None, None, 4, None),
            cost_with_fees=None, profit_if_won=None)
        errors = [r for r in caplog.records if r.levelno == logging.ERROR]
        assert len(errors) == 1
        assert errors[0].getMessage().startswith("Could not describe a pair for the run result:")

    def test_a_pair_of_another_type_is_kept_as_any_pair_it_cannot_describe(self, caplog):
        # scanner.leg_sides gives sides to time-series pairs only, so
        # trade_record cannot describe a pair of another type. A run hands
        # report_trades none (select_portfolio refuses such a pair before any
        # order), but one handed over anyway is logged and kept in its place
        # as what could be read of it, and every other record is whole
        first = make_result("1")
        other = make_result("2", status="manual_review", pair_type="same_title",
                            error="Unhandled exception in _execute_one")
        last = make_result("3", status="failed", error="NO leg FoK not filled")
        with pytest.raises(ValueError,
                           match=re.escape("not a time-series pair type: 'same_title'")):
            reporter.trade_record(other)
        with caplog.at_level(logging.ERROR):
            records = reporter.report_trades([first, other, last])
        assert records[0] == reporter.trade_record(first)
        assert records[2] == reporter.trade_record(last)
        assert records[1] == reporter.TradeRecord(
            status="manual_review", error="Unhandled exception in _execute_one",
            pair_type="same_title", title="test pair",
            a=reporter.LegRecord("TICK-A-2", None, None, 5, None),
            b=reporter.LegRecord("TICK-B-2", None, None, 5, None),
            cost_with_fees=None, profit_if_won=None)
        errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
        assert errors == ["Could not describe a pair for the run result: not a time-series "
                          "pair type: 'same_title'"]

    def test_only_plain_values_are_kept_from_a_result_it_cannot_read(self, caplog):
        # A result that is not a TradeResult at all, and one whose fields are
        # mocks: neither raises, and nothing kept would stop the JSON
        # A pair with no nB, so leg_prices raises; every other field is a mock
        pair = MagicMock(spec=["pair_type", "pA", "canonical_title", "market_a", "market_b"])
        pair.pair_type = "time_series"
        mocked = TradeResult(spec=MagicMock(pair=pair), status="executed")
        with caplog.at_level(logging.ERROR):
            records = reporter.report_trades([object(), mocked])
        assert records[0] == reporter.TradeRecord(
            status="unknown", error=None, pair_type=None, title=None, a=None, b=None,
            cost_with_fees=None, profit_if_won=None)
        assert records[1].status == "executed" and records[1].pair_type == "time_series"
        # A mock's ticker and counts are not text or ints, so no leg is kept
        assert records[1].title is None and records[1].a is None and records[1].b is None
        json.dumps([dataclasses.asdict(r) for r in records], allow_nan=False)
        assert len([r for r in caplog.records if r.levelno == logging.ERROR]) == 2

    def test_no_results_give_no_records(self):
        assert reporter.report_trades([]) == []

    def test_a_result_whose_fields_raise_when_read_keeps_its_place(self, caplog):
        # getattr's default covers only a missing field; a field that raises
        # anything else when read must not escape either, or the trade log
        # after it would never be written
        class Unreadable:
            """A result whose every field raises when read."""

            def __getattr__(self, name):
                """
                Fail on every field, the way a broken property would.

                Args:
                    name (str): The field read.

                Raises:
                    RuntimeError: Always.
                """
                raise RuntimeError(f"cannot read {name}")

        first = make_result("1")
        with caplog.at_level(logging.ERROR):
            records = reporter.report_trades([first, Unreadable()])
        assert records[0] == reporter.trade_record(first)
        assert records[1] == reporter.TradeRecord(
            status="unknown", error=None, pair_type=None, title=None, a=None, b=None,
            cost_with_fees=None, profit_if_won=None)
        errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
        assert errors == ["Could not describe a pair for the run result: cannot read spec"]

    # The Kalshi category and first tag each pair's market A is filed under,
    # as main._pair_labels would give them, by market A's ticker
    _LABELS = {"TICK-A-1": ("Sports", "Basketball"), "TICK-A-2": ("Economics", "Fed"),
               "TA": ("Politics", "Congress")}

    def _labels_of(self, pair) -> tuple:
        """
        Stand in for main._pair_labels: file a pair by its market A's ticker.

        Args:
            pair: The pair report_trades hands over.

        Returns:
            tuple: (category, tag) from _LABELS.

        Raises:
            KeyError: For a ticker _LABELS does not name.
        """
        return self._LABELS[pair.market_a.ticker]

    def test_each_record_names_the_category_and_tag_it_is_filed_under(self, tmp_path):
        first, second = make_result("1"), make_result("2", status="failed")
        handed = []

        def labels_of(pair):
            """
            Record which pair was handed over, then file it.

            Args:
                pair: The pair report_trades hands over.

            Returns:
                tuple: (category, tag).
            """
            handed.append(pair)
            return self._labels_of(pair)

        records = reporter.report_trades([first, second], labels_of=labels_of)
        # Each result's own pair, once, in order
        assert [id(p) for p in handed] == [id(first.spec.pair), id(second.spec.pair)]
        assert records == [
            dataclasses.replace(reporter.trade_record(first), category="Sports",
                                tag="Basketball"),
            dataclasses.replace(reporter.trade_record(second), category="Economics",
                                tag="Fed")]
        # ... and the result file carries both
        path = tmp_path / "result.json"
        reporter.write_run_report(path, _run_report(trades=records), 0)
        assert [(t["category"], t["tag"]) for t in _strict_json(path)["trades"]] == [
            ("Sports", "Basketball"), ("Economics", "Fed")]

    def test_without_a_way_to_file_them_no_record_names_a_category(self, tmp_path):
        result = make_result("1")
        record = reporter.trade_record(result)
        assert record.category is None and record.tag is None
        assert reporter.report_trades([result]) == [record]
        path = tmp_path / "result.json"
        reporter.write_run_report(path, _run_report(trades=[record]), 0)
        trade = _strict_json(path)["trades"][0]
        assert trade["category"] is None and trade["tag"] is None

    def test_a_pair_that_cannot_be_filed_keeps_its_record_and_says_so(self, caplog):
        def fail(pair):
            """
            Fail to file any pair.

            Args:
                pair: The pair report_trades hands over.

            Raises:
                KeyError: Always.
            """
            raise KeyError("no event ticker")

        first = make_result("1")
        # A result with no spec at all: reading its pair fails too
        with caplog.at_level(logging.INFO):
            records = reporter.report_trades([first, object()], labels_of=fail)
        assert records[0] == reporter.trade_record(first)
        assert records[1] == reporter.TradeRecord(
            status="unknown", error=None, pair_type=None, title=None, a=None, b=None,
            cost_with_fees=None, profit_if_won=None)
        filed = [r for r in caplog.records if r.getMessage().startswith("Could not file pair")]
        assert [(r.levelno, r.getMessage()) for r in filed] == [
            (logging.INFO, "Could not file pair 'test pair' under a Kalshi category for "
                           "the run result: 'no event ticker'"),
            (logging.INFO, "Could not file pair None under a Kalshi category for the run "
                           "result: 'object' object has no attribute 'spec'")]

    @pytest.mark.parametrize("labels", [
        ("Sports", None), (None, "Basketball"), (1, 2), ("Sports",),
        ("Sports", "Basketball", "Extra"), None,
    ], ids=["no-tag", "no-category", "numbers", "one-label", "three-labels", "none"])
    def test_labels_that_are_not_two_strings_are_left_out(self, labels):
        result = make_result("1")
        records = reporter.report_trades([result], labels_of=lambda pair: labels)
        assert records == [reporter.trade_record(result)]

    def test_a_pair_it_could_not_describe_is_still_filed(self, caplog):
        # The fallback record of a pair trade_record cannot read still gets its
        # labels when its pair can be read, and one whose pair cannot keeps none
        class Unreadable:
            """A result whose every field raises when read."""

            def __getattr__(self, name):
                """
                Fail on every field, the way a broken property would.

                Args:
                    name (str): The field read.

                Raises:
                    RuntimeError: Always.
                """
                raise RuntimeError(f"cannot read {name}")

        broken_pair = SimpleNamespace(
            pair_type="time_series", canonical_title="broken pair", pA=0.3,
            market_a=SimpleNamespace(ticker="TA"), market_b=SimpleNamespace(ticker="TB"))
        broken = TradeResult(spec=SimpleNamespace(pair=broken_pair, x=3, y=4),
                             status="manual_review", error="position lookup failed")
        with caplog.at_level(logging.INFO):
            records = reporter.report_trades([broken, Unreadable()], labels_of=self._labels_of)
        assert records[0] == reporter.TradeRecord(
            status="manual_review", error="position lookup failed", pair_type="time_series",
            title="broken pair", a=reporter.LegRecord("TA", None, None, 3, None),
            b=reporter.LegRecord("TB", None, None, 4, None),
            cost_with_fees=None, profit_if_won=None, category="Politics", tag="Congress")
        assert records[1].status == "unknown"
        assert records[1].category is None and records[1].tag is None


def _sale_market(ticker: str, day: int) -> ApiMarket:
    """A held market of the sold position, closing on November `day`, 2026."""
    return ApiMarket(ticker=ticker, event_ticker=f"EV-{ticker}",
                     title=f"Will S happen by November {day}, 2026?", subtitle="",
                     status="active", close_time=datetime(2026, 11, day, tzinfo=UTC))


def make_sale(status: str = "sold", *, sold: dict | None = None, error: str | None = None,
              lone: bool = False, days_left: int | None = 9) -> reporter.SaleResult:
    """
    Build a sale of a held position as trader.sell_positions returns it.

    The position holds 30 YES on SELL-A (sold at an average bid of 0.55) and
    30 NO on SELL-B (0.42), costing $18.80 in all. Selling both returns
    16.50 - 0.52 + 12.60 - 0.52 = $28.06 after the fees, so it realizes
    $9.26 of its $11.20 potential profit. With lone=True, SELL-B is a
    paid-out partner instead (it paid $0), and only SELL-A is sold.

    Args:
        status (str): The sale's status.
        sold (dict | None): Keyword-only. Contracts sold per held ticker;
            None for 30 on each held market.
        error (str | None): Keyword-only. The sale's error.
        lone (bool): Keyword-only. True for a lone held market with a paid-out partner.
        days_left (int | None): Keyword-only. Days left before its last market stops trading.

    Returns:
        reporter.SaleResult: The sale.
    """
    a = seller.SaleLeg("SELL-A", "EV-SELL-A", "yes", 30, 6.30, market=_sale_market("SELL-A", 1))
    if lone:
        b = seller.SaleLeg("SELL-B", "EV-SELL-B", "no", 30, 12.50, payout_dollars=0.0,
                           paid_at=datetime(2026, 10, 1, tzinfo=UTC))
        walked = {"SELL-A": (0.55, 0.55)}
        proceeds, realized = 15.98, 15.98 - 18.80
    else:
        b = seller.SaleLeg("SELL-B", "EV-SELL-B", "no", 30, 12.50,
                           market=_sale_market("SELL-B", 6))
        walked = {"SELL-A": (0.55, 0.55), "SELL-B": (0.42, 0.42)}
        proceeds, realized = 28.06, 28.06 - 18.80
    plan = seller.SalePlan(
        title="Will S happen by November 1, 2026?", legs=(a, b), count=30, cost_dollars=18.80,
        ladders={t: [[w[0], 100.0]] for t, w in walked.items()}, walked=walked,
        proceeds_dollars=proceeds, profits=((realized, 11.20),) * 3, days_left=days_left,
        level=0.80)
    held = [leg.ticker for leg in (a, b) if leg.market is not None]
    return reporter.SaleResult(plan=plan, status=status,
                               sold=dict.fromkeys(held, 30) if sold is None else sold,
                               error=error)


def make_trim(status: str = "sold", *, sold: dict | None = None, error: str | None = None,
              sell: int = 13, held: int = 30) -> reporter.SaleResult:
    """
    Build a Kelly trim of make_sale's pair, as trader.sell_positions returns it.

    The account holds `held` YES on SELL-A and NO on SELL-B, costing $18.80 in
    all; the trim sells `sell` of each at bids of 0.55 and 0.42. At the defaults
    (13 of 30) its cost is 18.80 x 13 / 30 and it returns
    13 x 0.55 + 13 x 0.42 - $0.46 of fees = $12.15.

    Args:
        status (str): The sale's status.
        sold (dict | None): Keyword-only. Contracts sold per ticker; None for
            `sell` on each.
        error (str | None): Keyword-only. The sale's error.
        sell (int): Keyword-only. Contract pairs the trim sells.
        held (int): Keyword-only. Contract pairs the account holds.

    Returns:
        reporter.SaleResult: The trim.
    """
    share = sell / held
    a = seller.SaleLeg("SELL-A", "EV-SELL-A", "yes", sell, 6.30 * share,
                       market=_sale_market("SELL-A", 1), held=held)
    b = seller.SaleLeg("SELL-B", "EV-SELL-B", "no", sell, 12.50 * share,
                       market=_sale_market("SELL-B", 6), held=held)
    walked = {"SELL-A": (0.55, 0.55), "SELL-B": (0.42, 0.42)}
    cost = 18.80 * share
    proceeds = sum(sell * bid - config.fee_leg_exact(sell, bid) for bid, _ in walked.values())
    plan = seller.SalePlan(
        title="Will S happen by November 1, 2026?", legs=(a, b), count=sell, cost_dollars=cost,
        ladders={t: [[w[0], 100.0]] for t, w in walked.items()}, walked=walked,
        proceeds_dollars=proceeds, profits=((proceeds - cost, sell * 1.0 - cost),),
        days_left=9, level=None, kind=config.SALE_KIND_KELLY_TRIM)
    return reporter.SaleResult(plan=plan, status=status,
                               sold={"SELL-A": sell, "SELL-B": sell} if sold is None else sold,
                               error=error)


def make_lone_trim(status: str = "sold", *, sold: dict | None = None,
                   error: str | None = None, sell: int = 43,
                   held: int = 129) -> reporter.SaleResult:
    """
    Build a Kelly trim of a lone leg, as trader.sell_positions returns it.

    The account holds `held` NO on SELL-B, the later market, whose earlier
    partner SELL-A (YES) paid out $0. The position cost $100.00 on SELL-B and
    $38.70 on SELL-A, fees included; the trim sells `sell` NO at a bid of
    0.86, with that share of both costs. The partner is the plan's second leg,
    with no market, as seller.plan_trims builds it.

    Args:
        status (str): The sale's status.
        sold (dict | None): Keyword-only. Contracts sold per held ticker; None
            for `sell` on SELL-B.
        error (str | None): Keyword-only. The sale's error.
        sell (int): Keyword-only. Contracts the trim sells.
        held (int): Keyword-only. Contracts the account holds on SELL-B.

    Returns:
        reporter.SaleResult: The trim.
    """
    share = sell / held
    held_leg = seller.SaleLeg("SELL-B", "EV-SELL-B", "no", sell, 100.0 * share,
                              market=_sale_market("SELL-B", 6), held=held)
    partner = seller.SaleLeg("SELL-A", "EV-SELL-A", "yes", sell, 38.70 * share,
                             payout_dollars=0.0, paid_at=datetime(2026, 10, 1, tzinfo=UTC))
    walked = {"SELL-B": (0.86, 0.86)}
    cost = (100.0 + 38.70) * share
    proceeds = sell * 0.86 - config.fee_leg_exact(sell, 0.86)
    plan = seller.SalePlan(
        title="Will S happen by November 6, 2026?", legs=(held_leg, partner), count=sell,
        cost_dollars=cost, ladders={"SELL-B": [[0.86, 1000.0]]}, walked=walked,
        proceeds_dollars=proceeds, profits=((proceeds - cost, sell * 1.0 - cost),),
        days_left=9, level=None, kind=config.SALE_KIND_KELLY_TRIM)
    return reporter.SaleResult(plan=plan, status=status,
                               sold={"SELL-B": sell} if sold is None else sold, error=error)


class TestSaleRows:
    """A sale's row in the trade log, under the trade columns: the position's
    markets, the bids it was priced at, the contracts sold, its cost and the
    profit it realizes, a plain status word and a "[sale: ...]" Notes prefix."""

    def test_a_sold_pair(self):
        row = reporter._sale_to_row(make_sale(), datetime(2026, 10, 8, 16, 0, tzinfo=UTC))
        assert row == [
            "2026-10-08", "16:00:00",
            "Will S happen by November 1, 2026?", "SELL-A",
            "Will S happen by November 6, 2026?", "SELL-B",
            "2026-11-01", "2026-11-06", 0.55, 0.42, "", 30, 30,
            18.8, 9.26, round(9.26 / 18.80, 4), "sold",
            "[sale: YES A / NO B, 83% of potential profit (level 80%), 9 days left, "
            "fees=$1.04] ",
        ]
        assert len(row) == len(reporter._TRADE_COLUMNS)

    def test_a_lone_market_names_its_paid_out_partner(self):
        row = reporter._sale_to_row(make_sale(lone=True, days_left=1),
                                    datetime(2026, 10, 8, 16, 0, tzinfo=UTC))
        assert row[2:13] == ["Will S happen by November 1, 2026?", "SELL-A", "(paid out)",
                             "SELL-B", "2026-11-01", "", 0.55, "", "", 30, ""]
        assert row[17] == ("[sale: YES A / NO B, -25% of potential profit (level 80%), "
                           "1 day left, fees=$0.52] ")

    @pytest.mark.parametrize("status, word", [
        ("sold", "sold"), ("partly_sold", "partly sold"), ("not_sold", "not sold"),
        ("unbalanced", "unbalanced"), ("manual_review", "check"), ("simulated", "simulated")])
    def test_each_status_has_a_plain_word(self, status, word):
        row = reporter._sale_to_row(make_sale(status), datetime(2026, 10, 8, tzinfo=UTC))
        assert row[_STATUS_COL_INDEX] == word

    @pytest.mark.parametrize("status, shown", [
        ("sold", True), ("simulated", True), ("partly_sold", False), ("not_sold", False),
        ("unbalanced", False), ("manual_review", False)])
    def test_the_profit_is_shown_only_when_the_whole_position_sold(self, status, shown):
        # The profit and its ratio are the plan's figures: what selling all of
        # it at those bids realizes, so a sale that sold less leaves them blank
        row = reporter._sale_to_row(make_sale(status), datetime(2026, 10, 8, tzinfo=UTC))
        assert row[13] == 18.8
        assert row[14:16] == ([9.26, round(9.26 / 18.80, 4)] if shown else ["", ""])

    def test_an_unknown_count_and_the_error_are_shown(self):
        sale = make_sale("manual_review", sold={"SELL-B": 0}, days_left=None,
                         error="could not tell how many sold")
        row = reporter._sale_to_row(sale, datetime(2026, 10, 8, tzinfo=UTC))
        assert row[11:13] == ["", 0]
        assert row[17].endswith("days left unknown, fees=$1.04] could not tell how many sold")

    def test_a_kelly_trim_says_how_many_of_the_pairs_held_it_sells(self):
        row = reporter._sale_to_row(make_trim(), datetime(2026, 10, 8, 16, 0, tzinfo=UTC))
        # Each market's fee on selling 13, by hand, rounded up to the cent:
        # 0.07 x 13 x 0.55 x 0.45 = 0.2252 and 0.07 x 13 x 0.42 x 0.58 = 0.2217
        assert (config.fee_leg_exact(13, 0.55), config.fee_leg_exact(13, 0.42)) == (0.23, 0.23)
        cost = 18.80 * 13 / 30
        realized = 13 * 0.55 + 13 * 0.42 - 0.46 - cost
        assert row == [
            "2026-10-08", "16:00:00",
            "Will S happen by November 1, 2026?", "SELL-A",
            "Will S happen by November 6, 2026?", "SELL-B",
            "2026-11-01", "2026-11-06", 0.55, 0.42, "", 13, 13,
            round(cost, 2), round(realized, 2), round(realized / cost, 4), "sold",
            "[sale: YES A / NO B, Kelly trim: 13 of 30 contract pairs, 9 days left, "
            "fees=$0.46] ",
        ]
        assert (round(cost, 2), round(realized, 2)) == (8.15, 4.0)
        assert len(row) == len(reporter._TRADE_COLUMNS)
        # Not the fee on all 30 held, which a take-profit sale of the pair pays
        assert "fees=$1.04" in reporter._sale_to_row(make_sale(), datetime(2026, 10, 8,
                                                                           tzinfo=UTC))[17]

    def test_a_kelly_trim_that_sold_less_shows_what_sold_and_no_profit(self):
        trim = make_trim("partly_sold", sold={"SELL-A": 10, "SELL-B": 10},
                         error="sold 10 of 13 on each market")
        row = reporter._sale_to_row(trim, datetime(2026, 10, 8, tzinfo=UTC))
        assert row[11:13] == [10, 10]
        assert row[14:17] == ["", "", "partly sold"]
        # The Notes still name what it set out to sell of what was held
        assert row[17] == ("[sale: YES A / NO B, Kelly trim: 13 of 30 contract pairs, "
                           "9 days left, fees=$0.46] sold 10 of 13 on each market")

    def test_a_lone_leg_trim_says_how_many_contracts_it_sells(self):
        # The one held market sells contracts, not contract pairs; the paid-out
        # partner is listed with its share of the cost and sells nothing
        row = reporter._sale_to_row(make_lone_trim(), datetime(2026, 10, 8, 16, 0, tzinfo=UTC))
        # 0.07 x 43 x 0.86 x 0.14 = 0.3624, rounded up to the cent
        assert config.fee_leg_exact(43, 0.86) == 0.37
        cost = (100.0 + 38.70) * 43 / 129
        realized = 43 * 0.86 - 0.37 - cost
        assert row == [
            "2026-10-08", "16:00:00",
            "Will S happen by November 6, 2026?", "SELL-B", "(paid out)", "SELL-A",
            "2026-11-06", "", 0.86, "", "", 43, "",
            round(cost, 2), round(realized, 2), round(realized / cost, 4), "sold",
            "[sale: NO A / YES B, Kelly trim: 43 of 129 contracts, 9 days left, "
            "fees=$0.37] ",
        ]
        assert (round(cost, 2), round(realized, 2)) == (46.23, -9.62)
        assert len(row) == len(reporter._TRADE_COLUMNS)

    def test_a_lone_leg_trim_that_sold_less_shows_what_sold_and_no_profit(self):
        trim = make_lone_trim("partly_sold", sold={"SELL-B": 30},
                              error="sold 30 of 43 on SELL-B")
        row = reporter._sale_to_row(trim, datetime(2026, 10, 8, tzinfo=UTC))
        assert row[11:13] == [30, ""]
        assert row[14:17] == ["", "", "partly sold"]
        assert row[17] == ("[sale: NO A / YES B, Kelly trim: 43 of 129 contracts, "
                           "9 days left, fees=$0.37] sold 30 of 43 on SELL-B")

    def test_a_lone_leg_trim_of_every_contract_held_is_still_a_trim(self):
        row = reporter._sale_to_row(make_lone_trim(sell=129), datetime(2026, 10, 8, tzinfo=UTC))
        assert row[17] == ("[sale: NO A / YES B, Kelly trim: 129 of 129 contracts, "
                           f"9 days left, fees=${config.fee_leg_exact(129, 0.86):.2f}] ")

    def test_every_sale_row_starts_as_the_live_trading_tab_reads_it(self):
        # live_portfolio tells a sale row by this start of its Notes, whatever its kind
        for sale in (make_sale(), make_sale(lone=True), make_trim(), make_trim(sell=30),
                     make_lone_trim()):
            assert reporter._sale_to_row(sale, datetime(2026, 10, 8, tzinfo=UTC))[17].startswith(
                "[sale: ")

    def test_a_trim_of_every_pair_held_is_still_a_trim(self):
        row = reporter._sale_to_row(make_trim(sell=30), datetime(2026, 10, 8, tzinfo=UTC))
        assert row[17] == ("[sale: YES A / NO B, Kelly trim: 30 of 30 contract pairs, "
                           "9 days left, fees=$1.04] ")

    def test_a_plan_with_no_kind_is_a_take_profit_sale(self):
        # A plan with no `kind` field is written as a take-profit sale
        sale = make_sale()
        bare = SimpleNamespace(**{name: getattr(sale.plan, name) for name in (
            "title", "legs", "count", "cost_dollars", "ladders", "walked",
            "proceeds_dollars", "profits", "days_left", "level")})
        at = datetime(2026, 10, 8, tzinfo=UTC)
        assert reporter._sale_to_row(dataclasses.replace(sale, plan=bare), at) == (
            reporter._sale_to_row(sale, at))

    def test_sales_go_in_the_log_under_their_own_banner(self, reporter_paths):
        log_path, _ = reporter_paths
        reporter.append_to_prod_log([], 100.0, 128.06, run_note="settings: x",
                                    sales=[make_sale(), make_sale("unbalanced")])
        reporter.append_to_prod_log([make_result("1")], 128.06, 120.0)
        banners = _separator_rows(log_path)
        assert banners[0].endswith("after: $128.06  |  0 trade(s), 2 sale(s)  |  settings: x")
        assert banners[1].endswith("1 trade(s)")
        ws = openpyxl.load_workbook(log_path).active
        rows = [r for r in ws.iter_rows(min_row=2) if r[_STATUS_COL_INDEX].value]
        assert [r[_STATUS_COL_INDEX].value for r in rows] == ["sold", "unbalanced", "executed"]
        # Sold like executed, an uneven pair as strong as a failed rollback
        colours = [r[0].fill.fgColor.rgb[-6:] for r in rows]
        assert colours == ["E2EFDA", "F4B7B4", "E2EFDA"]
        assert ws.max_column == len(reporter._TRADE_COLUMNS)

    def test_the_fallback_file_carries_the_sales(self, reporter_paths):
        path = reporter._write_fallback_log([], 100.0, 128.06,
                                            sales=[make_sale("manual_review")])
        (banner,) = _separator_rows(path)
        assert banner.endswith("0 trade(s), 1 sale(s)")
        assert _count_data_rows(path) == 1


class TestReportSales:
    """report_sales describes each sale for the run result and never raises."""

    def test_a_sale_is_recorded_with_its_figures(self):
        [record] = reporter.report_sales([make_sale(sold={"SELL-A": 30, "SELL-B": 10},
                                                    status="unbalanced", error="uneven")])
        # Only part of it sold, so the plan's profit is not what it realized
        assert record == reporter.SaleRecord(
            title="Will S happen by November 1, 2026?", status="unbalanced", level=0.8,
            days_left=9, cost=18.8, proceeds=28.06, profit=None, realized_percent=82.68,
            legs=(reporter.SaleLegRecord("SELL-A", "yes", 30, 30, 0.55),
                  reporter.SaleLegRecord("SELL-B", "no", 30, 10, 0.42)),
            error="uneven")

    @pytest.mark.parametrize("status", ["sold", "simulated"])
    def test_a_whole_sale_records_its_profit(self, status):
        [record] = reporter.report_sales([make_sale(status)])
        assert record.profit == 9.26

    def test_a_paid_out_partner_is_not_a_leg(self):
        [record] = reporter.report_sales([make_sale(lone=True)])
        assert [leg.ticker for leg in record.legs] == ["SELL-A"]

    def test_a_take_profit_sale_is_recorded_as_one(self):
        [record] = reporter.report_sales([make_sale()])
        assert record.kind == config.SALE_KIND_TAKE_PROFIT == "take_profit"
        assert (record.level, record.realized_percent) == (0.8, 82.68)

    def test_a_kelly_trim_is_recorded_with_what_it_held_and_no_level(self):
        [record] = reporter.report_sales([make_trim()])
        cost = 18.80 * 13 / 30
        # A trim has no sell level and checks no share of potential profit
        assert record == reporter.SaleRecord(
            title="Will S happen by November 1, 2026?", status="sold", level=None,
            days_left=9, cost=round(cost, 2), proceeds=12.15,
            profit=round(12.15 - cost, 2), realized_percent=None,
            legs=(reporter.SaleLegRecord("SELL-A", "yes", 30, 13, 0.55),
                  reporter.SaleLegRecord("SELL-B", "no", 30, 13, 0.42)),
            error=None, kind="kelly_trim")
        assert record.kind == config.SALE_KIND_KELLY_TRIM

    def test_a_lone_leg_trim_records_its_one_held_market(self):
        [record] = reporter.report_sales([make_lone_trim()])
        cost = (100.0 + 38.70) * 43 / 129
        proceeds = 43 * 0.86 - 0.37
        # One held market, with the contracts held there; the paid-out partner is no leg
        assert record == reporter.SaleRecord(
            title="Will S happen by November 6, 2026?", status="sold", level=None,
            days_left=9, cost=round(cost, 2), proceeds=round(proceeds, 2),
            profit=round(proceeds - cost, 2), realized_percent=None,
            legs=(reporter.SaleLegRecord("SELL-B", "no", 129, 43, 0.86),),
            error=None, kind="kelly_trim")

    def test_a_kelly_trim_that_sold_less_records_no_profit(self):
        [record] = reporter.report_sales([make_trim(
            "unbalanced", sold={"SELL-A": 13, "SELL-B": 9}, error="uneven")])
        assert (record.kind, record.profit, record.status) == ("kelly_trim", None, "unbalanced")
        assert [(leg.held, leg.sold) for leg in record.legs] == [(30, 13), (30, 9)]

    def test_a_trim_that_cannot_be_described_is_still_a_trim(self, caplog):
        broken = reporter.SaleResult(
            plan=SimpleNamespace(title="Broken", kind=config.SALE_KIND_KELLY_TRIM),
            status="not_sold", sold={}, error="not sent")
        with caplog.at_level(logging.ERROR):
            [record] = reporter.report_sales([broken])
        assert record == reporter.SaleRecord(
            title="Broken", status="not_sold", level=None, days_left=None, cost=None,
            proceeds=None, profit=None, realized_percent=None, legs=(), error="not sent",
            kind="kelly_trim")

    def test_the_run_result_carries_a_trims_kind_and_holding(self, tmp_path):
        path = tmp_path / "result.json"
        report = _run_report(sales=reporter.report_sales([make_sale(), make_trim()]),
                             cash_after_sales=140.21)
        reporter.write_run_report(path, report, 0)
        sale, trim = _strict_json(path)["sales"]
        assert (sale["kind"], sale["level"], sale["realized_percent"]) == (
            "take_profit", 0.8, 82.68)
        assert (trim["kind"], trim["level"], trim["realized_percent"]) == (
            "kelly_trim", None, None)
        assert trim["legs"] == [
            {"ticker": "SELL-A", "side": "yes", "held": 30, "sold": 13, "price": 0.55},
            {"ticker": "SELL-B", "side": "no", "held": 30, "sold": 13, "price": 0.42}]

    def test_a_sale_that_cannot_be_described_keeps_its_place(self, caplog):
        broken = reporter.SaleResult(plan=SimpleNamespace(title="Broken"), status="not_sold",
                                     sold={}, error="not sent")
        with caplog.at_level(logging.ERROR):
            records = reporter.report_sales([broken, object(), make_sale()])
        assert records[0] == reporter.SaleRecord(
            title="Broken", status="not_sold", level=None, days_left=None, cost=None,
            proceeds=None, profit=None, realized_percent=None, legs=(), error="not sent")
        assert records[1].status == "unknown" and records[1].title is None
        assert records[2] == reporter.sale_record(make_sale())
        assert len([r for r in caplog.records if r.levelno == logging.ERROR]) == 2

    def test_the_run_result_carries_the_sales(self, tmp_path):
        path = tmp_path / "result.json"
        report = _run_report(sales=reporter.report_sales([make_sale()]),
                             cash_after_sales=128.06)
        reporter.write_run_report(path, report, 0)
        record = _strict_json(path)
        assert record["cash_after_sales"] == 128.06
        [sale] = record["sales"]
        assert sale["status"] == "sold" and sale["profit"] == 9.26
        assert sale["legs"] == [
            {"ticker": "SELL-A", "side": "yes", "held": 30, "sold": 30, "price": 0.55},
            {"ticker": "SELL-B", "side": "no", "held": 30, "sold": 30, "price": 0.42}]


class TestWriteRunReport:
    """write_run_report writes the whole record as strict JSON, replacing the
    file at once, and never raises: a failure is an ERROR and leaves no
    staging file."""

    def test_the_record_is_strict_json_with_every_field(self, tmp_path):
        path = tmp_path / "result.json"
        report = _run_report()
        reporter.write_run_report(path, report, 20)
        record = _strict_json(path)
        assert record == {
            "format": config.LIVE_RUN_RESULT_FORMAT, "mode": "prod", "dry_run": False,
            "started_at": "2026-09-28T16:00:05Z", "finished_at": record["finished_at"],
            "exit_code": 20, "settings": report.settings, "defaults": report.defaults,
            "message": report.message, "balance_before": 100.0, "balance_after": 99.5,
            "portfolio_value_before": 180.25, "submission_started": False,
            "trades": [dataclasses.asdict(t) for t in report.trades],
            "warnings": report.warnings, "warnings_dropped": 0, "error": None,
            "sales": [], "cash_after_sales": None,
        }
        assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", record["finished_at"])
        assert record["trades"][0]["a"]["ticker"] == "TICK-A-R"
        # Only the result is left in its folder
        assert list(tmp_path.iterdir()) == [path]

    def test_a_run_that_never_read_the_balance_records_no_portfolio_value(self, tmp_path):
        # The field defaults to None, written as null, never as 0: a run that
        # stopped before its balance read sized on nothing
        path = tmp_path / "result.json"
        report = reporter.RunReport(dry_run=True,
                                    started_at=datetime(2026, 9, 28, 16, 0, 5, tzinfo=UTC))
        reporter.write_run_report(path, report, 0)
        record = _strict_json(path)
        assert record["portfolio_value_before"] is None
        assert record["balance_before"] is None

    def test_an_exception_is_written_as_no_exit_code(self, tmp_path):
        path = tmp_path / "result.json"
        reporter.write_run_report(path, _run_report(error="RuntimeError: boom"), None)
        record = _strict_json(path)
        assert record["exit_code"] is None and record["error"] == "RuntimeError: boom"

    def test_an_old_file_is_replaced_whole(self, tmp_path):
        path = tmp_path / "result.json"
        path.write_text("x" * 100_000, encoding="utf-8")
        reporter.write_run_report(path, _run_report(trades=[]), 0)
        assert _strict_json(path)["trades"] == []
        assert list(tmp_path.iterdir()) == [path]

    @pytest.mark.parametrize("folder", ["missing", "read-only"])
    def test_an_unwritable_path_is_an_error_not_an_exception(self, tmp_path, caplog, folder):
        where = tmp_path / folder
        if folder == "read-only":
            where.mkdir()
            where.chmod(0o500)
        path = where / "result.json"
        try:
            with caplog.at_level(logging.ERROR):
                reporter.write_run_report(path, _run_report(), 0)
        finally:
            if where.exists():
                where.chmod(0o700)
        assert not path.exists()
        assert [p for p in tmp_path.rglob("*") if p.name.endswith(".tmp")] == []
        errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
        assert len(errors) == 1 and errors[0].startswith(
            f"Could not write the run result to {path}")

    @pytest.mark.parametrize("value", [Decimal("1.50"), float("nan")], ids=["decimal", "nan"])
    def test_a_value_strict_json_cannot_hold_keeps_the_old_file(self, tmp_path, caplog, value):
        path = tmp_path / "result.json"
        path.write_text('{"old": true}', encoding="utf-8")
        with caplog.at_level(logging.ERROR):
            reporter.write_run_report(path, _run_report(balance_before=value), 0)
        assert path.read_text(encoding="utf-8") == '{"old": true}'
        assert list(tmp_path.iterdir()) == [path]
        assert any(r.levelno == logging.ERROR and "Could not write the run result" in
                   r.getMessage() for r in caplog.records)

    def test_a_rename_that_fails_removes_its_staging_file(self, tmp_path, caplog):
        # A folder where the file should be: the staging file is written, the
        # rename over the folder fails, and the staging file is removed
        path = tmp_path / "result.json"
        path.mkdir()
        with caplog.at_level(logging.ERROR):
            reporter.write_run_report(path, _run_report(), 0)
        assert path.is_dir() and list(tmp_path.iterdir()) == [path]
        assert any("Could not write the run result" in r.getMessage() for r in caplog.records)

    def test_a_report_that_cannot_be_read_is_an_error_not_an_exception(self, tmp_path, caplog):
        path = tmp_path / "result.json"
        with caplog.at_level(logging.ERROR):
            reporter.write_run_report(path, _run_report(started_at="not a datetime",
                                                        trades=[object()]), 0)
        assert not path.exists()
        assert any("Could not write the run result" in r.getMessage() for r in caplog.records)


class TestTheRunResultSaysWhatWasSent:
    """Each pair and sale in a run result says whether it sent an order
    (sent), as the trader's result says; the defaults server's attention
    warning reads it. Only a result whose sent is True says it did, so a
    value that cannot be read records nothing sent."""

    _REFUSED = ("not sent: the position on TICK-B-2 could not be read before the pair;"
                " nothing submitted")

    def test_the_flag_survives_the_json_round_trip(self, tmp_path):
        sent = dataclasses.replace(make_result("1"), sent=True)
        refused = dataclasses.replace(make_result("2", status="failed", error=self._REFUSED),
                                      sent=False)
        sold = dataclasses.replace(make_sale(), sent=True)
        not_sent = dataclasses.replace(
            make_sale("not_sold", sold={}, error="not sent: SELL-A now holds 3 YES contracts;"
                      " the plan holds 30 YES contracts"), sent=False)
        report = _run_report(trades=reporter.report_trades([sent, refused]),
                             sales=reporter.report_sales([sold, not_sent]),
                             submission_started=True)
        path = tmp_path / "result.json"
        reporter.write_run_report(path, report, 0)
        record = _strict_json(path)
        assert [t["sent"] for t in record["trades"]] == [True, False]
        assert [s["sent"] for s in record["sales"]] == [True, False]
        # Read back, each record is the one written
        trades = [reporter.TradeRecord(**{**t, "a": reporter.LegRecord(**t["a"]),
                                          "b": reporter.LegRecord(**t["b"])})
                  for t in record["trades"]]
        assert trades == report.trades
        sales = [reporter.SaleRecord(**{**s, "legs": tuple(reporter.SaleLegRecord(**leg)
                                                           for leg in s["legs"])})
                 for s in record["sales"]]
        assert sales == report.sales

    def test_a_result_that_says_nothing_of_it_records_nothing_sent(self):
        # The trader's results set it; one built without it (a dry run's) and
        # one whose value is not True record nothing sent
        assert reporter.trade_record(make_result("1")).sent is False
        assert reporter.sale_record(make_sale()).sent is False
        truthy = dataclasses.replace(make_result("1"), sent=MagicMock())
        assert reporter.trade_record(truthy).sent is False

    def test_a_pair_or_a_sale_it_cannot_describe_keeps_its_flag(self, caplog):
        # The fallback records keep what can be read, the flag included
        broken = TradeResult(spec=SimpleNamespace(pair=None, x=1, y=1), status="manual_review",
                             error="Unhandled exception in _execute_one", sent=True)
        unreadable_sale = reporter.SaleResult(plan=SimpleNamespace(title="Broken"),
                                              status="manual_review", sold={}, sent=True)
        with caplog.at_level(logging.ERROR):
            [trade] = reporter.report_trades([broken])
            [sale] = reporter.report_sales([unreadable_sale])
        assert (trade.status, trade.sent) == ("manual_review", True)
        assert (sale.status, sale.sent) == ("manual_review", True)
        # A record that cannot be read at all records nothing sent
        [unknown] = reporter.report_trades([object()])
        assert (unknown.status, unknown.sent) == ("unknown", False)


class TestRunReportHandler:
    """RunReportHandler copies each WARNING-or-worse line into the report,
    first line only: every ERROR and CRITICAL line whole, and the first
    config.RUN_REPORT_MAX_WARNINGS WARNING lines, each cut at
    config.RUN_REPORT_LINE_MAX_CHARS with "…" as its last character; the
    WARNING lines left out are counted."""

    @staticmethod
    def _log(emit) -> reporter.RunReport:
        """
        Attach a handler to a logger of its own, log through it, and detach it.

        Args:
            emit (Callable[[logging.Logger], None]): Logs through the logger.

        Returns:
            reporter.RunReport: The report the handler filled.
        """
        report = reporter.RunReport(dry_run=True, started_at=datetime.now(UTC))
        logger = logging.getLogger("test_reporter.run_report_handler")
        logger.setLevel(logging.DEBUG)
        logger.propagate = False
        handler = reporter.RunReportHandler(report)
        logger.addHandler(handler)
        try:
            emit(logger)
        finally:
            logger.removeHandler(handler)
        return report

    def test_it_keeps_warning_and_worse_only(self):
        def emit(logger):
            """
            Log one line at each level.

            Args:
                logger (logging.Logger): The logger to log through.
            """
            logger.debug("debug")
            logger.info("info")
            logger.warning("warned %d", 1)
            logger.error("errored")
            logger.critical("critical")

        report = self._log(emit)
        assert report.warnings == ["WARNING: warned 1", "ERROR: errored", "CRITICAL: critical"]
        assert report.warnings_dropped == 0

    def test_a_warning_is_cut_to_length_and_marked(self):
        limit = config.RUN_REPORT_LINE_MAX_CHARS
        report = self._log(lambda logger: (
            logger.warning("x" * (limit + 100) + "\nthe second line"),
            logger.warning("y" * limit),
            logger.error(""),
            logger.error("short\nsecond")))
        cut = "x" * (limit - 1) + "…"
        assert len(cut) == limit
        # A line of exactly the limit is not cut
        assert report.warnings == ["WARNING: " + cut, "WARNING: " + "y" * limit,
                                   "ERROR: ", "ERROR: short"]

    @pytest.mark.parametrize("level", [logging.ERROR, logging.CRITICAL])
    def test_an_error_or_critical_line_is_kept_whole(self, level):
        long_line = "z" * (config.RUN_REPORT_LINE_MAX_CHARS * 3) + " END"
        report = self._log(lambda logger: logger.log(level, "%s\nsecond line", long_line))
        assert report.warnings == [f"{logging.getLevelName(level)}: {long_line}"]

    def test_it_stops_at_the_cap_and_counts_the_rest(self):
        cap = config.RUN_REPORT_MAX_WARNINGS
        report = self._log(lambda logger: [logger.warning("line %d", i) for i in range(cap + 3)])
        assert report.warnings == [f"WARNING: line {i}" for i in range(cap)]
        assert report.warnings_dropped == 3

    def test_the_cap_counts_warnings_only_and_never_drops_an_error_or_critical(self):
        cap = config.RUN_REPORT_MAX_WARNINGS

        def emit(logger):
            """
            Log two ERRORs among the WARNINGs, then a burst of WARNINGs past
            the cap, then a CRITICAL and one more WARNING.

            Args:
                logger (logging.Logger): The logger to log through.
            """
            logger.error("early error")
            for i in range(cap + 10):
                logger.warning("retry %d", i)
                if i == 5:
                    logger.error("error among the retries")
            logger.critical("late critical")
            logger.warning("late warning")

        report = self._log(emit)
        assert [w for w in report.warnings if not w.startswith("WARNING: ")] == [
            "ERROR: early error", "ERROR: error among the retries", "CRITICAL: late critical"]
        # Oldest first, the WARNINGs capped at their own count
        assert report.warnings[-1] == "CRITICAL: late critical"
        assert sum(w.startswith("WARNING: ") for w in report.warnings) == cap
        assert report.warnings_dropped == 11

    def test_a_real_v2_disproof_critical_survives_a_burst_of_retry_warnings(self, monkeypatch):
        # The disproof CRITICAL names every earlier pair that went ahead on the
        # same mapping; those pairs are "executed" in the result, so this line
        # is the only record of them. It is far longer than a WARNING's cut.
        from kalshi_betting import trader

        spec = make_result("D").spec
        no_leg, _ = trader._ordered_legs(spec)
        unchecked = [f"KXSENATEREC-26MAY-LONGTICKER{i:02d}" for i in range(12)]
        monkeypatch.setattr(trader, "_V2_UNCHECKED_NO_LEGS", list(unchecked))
        monkeypatch.setattr(trader, "_V2_NO_MAPPING_CONFIRMED", False)
        monkeypatch.setattr(trader, "_V2_NO_MAPPING_DISPROVEN", False)
        # The NO buy moved the position the wrong way: a disproof
        monkeypatch.setattr(trader, "_position_count_once",
                            lambda client, ticker: float(no_leg.count))
        report = reporter.RunReport(dry_run=False, started_at=datetime.now(UTC))
        handler = reporter.RunReportHandler(report)
        root = logging.getLogger()
        root.addHandler(handler)
        try:
            for i in range(60):
                logging.warning("HTTP 429 on attempt %d, retrying", i)
            outcome = trader._confirm_v2_no_mapping(MagicMock(), spec, no_leg, 0.0)
        finally:
            root.removeHandler(handler)
        assert outcome.status == "manual_review"
        critical = [w for w in report.warnings if w.startswith("CRITICAL: ")]
        assert len(critical) == 1
        assert len(critical[0]) > config.RUN_REPORT_LINE_MAX_CHARS
        assert "flatten this position by hand in the Kalshi UI" in critical[0]
        assert all(ticker in critical[0] for ticker in unchecked)
        assert critical[0].endswith(" too.")
        assert report.warnings_dropped == 60 - config.RUN_REPORT_MAX_WARNINGS

    def test_a_line_that_cannot_be_formatted_does_not_raise(self, monkeypatch):
        # logging's own handleError reports it (silenced here); the run goes on
        monkeypatch.setattr(logging, "raiseExceptions", False)
        report = self._log(lambda logger: logger.warning("%d", "not a number"))
        assert report.warnings == [] and report.warnings_dropped == 0


class TestFeeMultipliersInTheTradeLog:
    """A trade priced at a reduced fee on either leg says so in its Notes
    (" fee_mult=A/B", market order); every other row is unchanged."""

    def test_a_full_fee_row_is_unchanged(self):
        row = reporter._result_to_row(make_result("1"), datetime(2026, 9, 8))
        assert row[17] == "[time_series: YES A / NO B nB=0.4000 fees=$0.10] "

    def test_a_reduced_fee_row_names_both_multipliers(self):
        result = make_result("1")
        result.spec = dataclasses.replace(result.spec, fee_multipliers=(1.0, 0.5))
        row = reporter._result_to_row(result, datetime(2026, 9, 8))
        assert row[17] == "[time_series: YES A / NO B nB=0.4000 fees=$0.10 fee_mult=1/0.5] "

    def test_a_spec_without_real_multipliers_adds_nothing(self):
        for mults in (None, MagicMock(), (1.0,), ("0.5", 1.0), (True, 1.0)):
            spec = SimpleNamespace(fee_multipliers=mults)
            assert reporter._fee_mult_note(spec) == "", mults

    def test_a_sale_row_charges_each_market_its_own_multiplier(self, monkeypatch):
        sale = make_sale()
        full = reporter._sale_to_row(sale, datetime(2026, 10, 9))
        assert "fees=$1.04]" in full[17]
        # Unconfirmed, a listed multiplier is charged in full
        sale.plan.legs[0].market._fee_multiplier = 0.5
        assert reporter._sale_to_row(sale, datetime(2026, 10, 9))[17] == full[17]
        # Confirmed, SELL-A's fee halves (0.52 -> 0.26) and SELL-B's does not
        monkeypatch.setattr(config, "CONFIRMED_FEE_MULTIPLIERS", frozenset({1.0, 0.5}))
        assert "fees=$0.78]" in reporter._sale_to_row(sale, datetime(2026, 10, 9))[17]
