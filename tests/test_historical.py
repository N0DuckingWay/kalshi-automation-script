"""Tests for historical.py — event-title cache and dict serialization."""
import copy
import gzip
import json
import logging
import math
import os
import random
import subprocess
import sys
import threading
import weakref
import zlib
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from kalshi_betting import config, historical

from .conftest import SHIPPED_CACHE_DIR, SHIPPED_CANDLES_DIR


def _read_slice_file(path) -> list[dict]:
    """Read a day-slice file's records with no help from historical.py.

    Understands both on-disk formats so slice-content assertions stay
    independent of which writer produced the file (legacy single JSON document
    vs. streamed "jsonl-v1" lines).
    """
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        lines = fh.read().splitlines()
    head = json.loads(lines[0])
    if "markets" in head:
        return json.loads("\n".join(lines))["markets"]
    return [json.loads(line) for line in lines[1:] if line.strip()]


def _raw_resp(payload: dict) -> SimpleNamespace:
    """RESTResponse stand-in for the raw signed-GET path (_signed_raw_get)."""
    return SimpleNamespace(status=200, data=json.dumps(payload).encode("utf-8"))


class _FakeApiException(Exception):
    """Stand-in for the SDK's ApiException, including its five-line __str__.

    The real one renders the status, the reason, the ENTIRE HTTP header dict
    and the body across five lines (~900 bytes) and its own FIRST line is only
    "(404)" — the reason lives on line two. That shape is the whole point of
    TS-02, so it is reproduced here rather than approximated.
    """

    def __init__(self, status: int = 404, reason: str = "Not Found"):
        self.status = status
        self.reason = reason
        self.headers = {"X-Big-Header": "x" * 500}
        self.body = '{"error": {"code": "not_found"}}'
        super().__init__(f"({status})")

    def __str__(self) -> str:
        return (f"({self.status})\n"
                f"Reason: {self.reason}\n"
                f"HTTP response headers: {self.headers}\n"
                f"HTTP response body: {self.body}\n")


def _make_client_with_event_pages(non_mve_pages: list[list[tuple[str, str]]],
                                  mve_pages: list[list[tuple[str, str]]] | None = None):
    """Build a MagicMock client whose raw get_events /
    get_multivariate_events variants return paginated event listings.

    Each page is a list of (event_ticker, title) tuples. The mock walks the pages
    in order until exhausted, then returns an empty page with cursor=None.

    Both listings go through the `*_without_preload_content` raw variants: the
    live API sends `category: null` on some events, which the pinned SDK's
    EventData model (category typed as a required str) rejects with a pydantic
    ValidationError. The `category` key below is deliberately null so these
    fixtures carry the shape that broke the modeled calls.
    """
    mve_pages = mve_pages or []

    def _build_resp(page):
        events = [{"event_ticker": tkr, "title": title, "category": None}
                  for tkr, title in page]
        return _raw_resp({"events": events, "cursor": None})

    client = MagicMock()
    # Each call returns the next page; pad with empty page when exhausted.
    non_mve_iter = iter(non_mve_pages + [[]])
    mve_iter = iter(mve_pages + [[]])

    def get_events(status=None, limit=None, cursor=None):
        try:
            return _build_resp(next(non_mve_iter))
        except StopIteration:
            return _build_resp([])

    def get_multivariate_events(limit=None, cursor=None):
        try:
            return _build_resp(next(mve_iter))
        except StopIteration:
            return _build_resp([])

    client.get_events_without_preload_content = MagicMock(side_effect=get_events)
    client.get_multivariate_events_without_preload_content = MagicMock(
        side_effect=get_multivariate_events)
    return client


def _patch_single_event_lookups(monkeypatch,
                                single_lookups: dict[str, str] | None = None,
                                single_failures: set[str] | None = None) -> MagicMock:
    """Patch the raw signed-GET seam used by the per-ticker /events/{tkr}
    fallback (the modeled get_event can no longer deserialize live payloads,
    so historical.py fetches raw JSON via _signed_raw_get)."""
    single_lookups = single_lookups or {}
    single_failures = single_failures or set()

    def fake_signed_get(client, path, **params):
        tkr = path.rsplit("/", 1)[-1]
        if tkr in single_failures:
            raise RuntimeError(f"simulated 404 for {tkr}")
        return _raw_resp({"event": {"title": single_lookups.get(tkr, "")}})

    mock = MagicMock(side_effect=fake_signed_get)
    monkeypatch.setattr(historical, "_signed_raw_get", mock)
    return mock


@pytest.fixture
def isolated_cache(tmp_path, monkeypatch):
    """Redirect the event-title accumulator (event_titles_v2.json) and its
    legacy file (event_titles.json) to temp files so tests don't touch the real
    cache, and return the accumulator's path. tests/conftest.py already applies
    the same redirect to every test; this fixture names the path for the tests
    that seed or read the file."""
    cache_file = tmp_path / "event_titles_v2.json"
    monkeypatch.setattr(historical, "_EVENT_TITLES_CACHE", cache_file)
    monkeypatch.setattr(historical, "_LEGACY_EVENT_TITLES_CACHE",
                        tmp_path / "event_titles.json")
    return cache_file


@pytest.fixture(autouse=True)
def _unpaced_title_lookups(monkeypatch):
    """Zero the per-lookup pause of the event-title fallback (DR-51) for every
    test in this module, so lookups cost no wall time; the pacing test sets its
    own value."""
    monkeypatch.setattr(historical, "EVENT_TITLE_FALLBACK_RATE_LIMIT_SLEEP_SECONDS", 0)


@pytest.fixture(autouse=True)
def _archive_first_day_near_the_fixtures(monkeypatch):
    """Start the archive day slices on 2026-06-01, just below every fake
    archive record in this module (the oldest is created 2026-06-02), instead
    of config's 2021-06-01: otherwise every sharded fetch here would ask the
    fake archive for ~1,800 empty days. A window that starts earlier still
    starts its slices at its own start, as in production; a test of the first
    day itself sets its own."""
    monkeypatch.setattr(historical, "ARCHIVE_FIRST_CREATED_DATE", date(2026, 6, 1))


@pytest.fixture
def combo_markets_read(monkeypatch):
    """Read combo (MVE) markets for one test.

    config.INCLUDE_MVE_MARKETS is off, so the backtest skips the combo
    event-title listing; the tests of that listing's own handling (its
    fallback, bail-out, raw calls and page size) turn it on through
    historical's binding, the one the lookup reads.
    """
    monkeypatch.setattr(historical, "INCLUDE_MVE_MARKETS", True)


class TestEventTitlesCache:
    def test_resolves_from_bulk_events_endpoint(self, isolated_cache, monkeypatch):
        # Single page with both tickers, no MVE, no fallback needed
        client = _make_client_with_event_pages(
            non_mve_pages=[[("E1", "Event One Title"), ("E2", "Event Two Title")]],
        )
        fallback = _patch_single_event_lookups(monkeypatch)
        result = historical._load_or_build_event_titles(client, {"E1", "E2"})
        assert result == {"E1": "Event One Title", "E2": "Event Two Title"}
        # The per-ticker fallback must NOT be called when bulk satisfies all misses
        assert fallback.call_count == 0

    @pytest.mark.usefixtures("combo_markets_read")
    def test_falls_back_to_multivariate_endpoint(self, isolated_cache, monkeypatch):
        # First-tier (get_events) misses E2; it shows up in the MVE endpoint
        client = _make_client_with_event_pages(
            non_mve_pages=[[("E1", "Event One Title")]],
            mve_pages=[[("E2", "MVE Event Two")]],
        )
        fallback = _patch_single_event_lookups(monkeypatch)
        result = historical._load_or_build_event_titles(client, {"E1", "E2"})
        assert result["E1"] == "Event One Title"
        assert result["E2"] == "MVE Event Two"
        # Both bulk endpoints used; single lookup not needed
        assert fallback.call_count == 0

    def test_falls_back_to_single_event_lookup(self, isolated_cache, monkeypatch):
        # Bulk endpoints return nothing; per-ticker fallback resolves the title
        client = _make_client_with_event_pages(non_mve_pages=[], mve_pages=[])
        fallback = _patch_single_event_lookups(
            monkeypatch, single_lookups={"OLD-1": "Archived Event Title"},
        )
        result = historical._load_or_build_event_titles(client, {"OLD-1"})
        assert result == {"OLD-1": "Archived Event Title"}
        # Exactly one per-ticker fallback call
        assert fallback.call_count == 1

    def test_poison_pill_on_lookup_failure(self, isolated_cache, monkeypatch):
        # When the per-ticker fallback raises, ticker maps to "" and is persisted
        client = _make_client_with_event_pages(non_mve_pages=[], mve_pages=[])
        _patch_single_event_lookups(monkeypatch, single_failures={"BAD-1"})
        result = historical._load_or_build_event_titles(client, {"BAD-1"})
        assert result == {"BAD-1": ""}

    def test_lookup_failure_logs_one_line_without_header_dump(
        self, isolated_cache, monkeypatch, caplog,
    ):
        # TS-02: this warning fires once per unresolved ticker, up to
        # EVENT_TITLE_FALLBACK_MAX_LOOKUPS (5000) of them per run. Logging the
        # SDK exception whole would dump the entire HTTP header dict each time.
        client = _make_client_with_event_pages(non_mve_pages=[], mve_pages=[])

        def fake_signed_get(_client, _path, **_params):
            raise _FakeApiException()

        monkeypatch.setattr(historical, "_signed_raw_get",
                            MagicMock(side_effect=fake_signed_get))
        with caplog.at_level(logging.WARNING):
            result = historical._load_or_build_event_titles(client, {"BAD-1"})

        assert result == {"BAD-1": ""}          # poison pill unchanged
        msgs = [r.getMessage() for r in caplog.records
                if "Could not resolve event title" in r.getMessage()]
        assert len(msgs) == 1
        assert "BAD-1" in msgs[0]
        assert "HTTP 404 Not Found" in msgs[0]
        assert "\n" not in msgs[0]
        assert "X-Big-Header" not in msgs[0]
        assert "HTTP response headers" not in msgs[0]

    @pytest.mark.usefixtures("combo_markets_read")
    def test_mve_bulk_scan_bails_out_on_barren_pages(self, isolated_cache, monkeypatch):
        # The MVE listing is effectively unbounded — a ticker that never
        # appears must not page forever. Two bounds apply: the productivity
        # bail-out (stop once N consecutive pages resolve nothing) and the hard
        # MVE_TITLE_LOOKUP_MAX_PAGES backstop. The bail-out fires first, which
        # matters because live-measured 2026-08-03 the listings kept scanning
        # long after they had stopped resolving anything.
        from kalshi_betting.config import (
            EVENT_TITLE_LISTING_MAX_BARREN_PAGES,
            MVE_TITLE_LOOKUP_MAX_PAGES,
        )

        client = _make_client_with_event_pages(non_mve_pages=[])

        def endless_mve(limit=None, cursor=None):
            # Cursor always set, ticker never found — an unbounded listing
            return _raw_resp({
                "events": [{"event_ticker": "OTHER", "title": "x", "category": None}],
                "cursor": "NEXT",
            })
        client.get_multivariate_events_without_preload_content = MagicMock(
            side_effect=endless_mve)
        fallback = _patch_single_event_lookups(
            monkeypatch, single_lookups={"DEEP-1": "Deep Title"},
        )
        result = historical._load_or_build_event_titles(client, {"DEEP-1"})
        assert result == {"DEEP-1": "Deep Title"}
        pages = client.get_multivariate_events_without_preload_content.call_count
        assert pages == EVENT_TITLE_LISTING_MAX_BARREN_PAGES
        assert pages < MVE_TITLE_LOOKUP_MAX_PAGES  # backstop never needed here
        # Still resolved, via the per-ticker fallback.
        assert fallback.call_count == 1

    def test_status_listing_bails_out_on_barren_pages(self, isolated_cache, monkeypatch):
        # Same bail-out on the settled/closed/open listings. These are an
        # O(all events) scan for a specific ticker set, and get_events EXCLUDES
        # MVE events by API design — so for an MVE-heavy miss set they can
        # never resolve anything and must not page indefinitely (live-measured
        # 2026-08-03: 80,000 events scanned resolved 9 tickers).
        from kalshi_betting.config import EVENT_TITLE_LISTING_MAX_BARREN_PAGES

        client = _make_client_with_event_pages(non_mve_pages=[], mve_pages=[])

        def endless_events(status=None, limit=None, cursor=None):
            return _raw_resp({
                "events": [{"event_ticker": "OTHER", "title": "x", "category": None}],
                "cursor": "NEXT",
            })
        client.get_events_without_preload_content = MagicMock(side_effect=endless_events)
        fallback = _patch_single_event_lookups(
            monkeypatch, single_lookups={"DEEP-1": "Deep Title"},
        )
        result = historical._load_or_build_event_titles(client, {"DEEP-1"})
        assert result == {"DEEP-1": "Deep Title"}
        # One bail-out per status (settled, closed, open) — bounded, not endless.
        assert (client.get_events_without_preload_content.call_count
                == 3 * EVENT_TITLE_LISTING_MAX_BARREN_PAGES)
        assert fallback.call_count == 1

    @pytest.mark.usefixtures("combo_markets_read")
    def test_bulk_listings_use_raw_variants_not_modeled_calls(self, isolated_cache,
                                                              monkeypatch):
        # Regression: the bulk event listings used the MODELED get_events /
        # get_multivariate_events. The live API now sends `category: null`,
        # which the pinned SDK's EventData model (category: required str)
        # rejects with a pydantic ValidationError — observed 2026-08-03 killing
        # a backtest after a 28-minute fetch had already succeeded. Both must
        # go through the raw *_without_preload_content variants, which never
        # touch the response models.
        client = _make_client_with_event_pages(
            non_mve_pages=[[("E1", "Event One")]], mve_pages=[[("E2", "MVE Two")]],
        )
        # Modeled calls are booby-trapped: touching either is the bug.
        def _modeled_is_broken(*_a, **_k):
            raise AssertionError("modeled SDK call used; it cannot parse live events")

        client.get_events = MagicMock(side_effect=_modeled_is_broken)
        client.get_multivariate_events = MagicMock(side_effect=_modeled_is_broken)
        _patch_single_event_lookups(monkeypatch)

        result = historical._load_or_build_event_titles(client, {"E1", "E2"})
        assert result == {"E1": "Event One", "E2": "MVE Two"}
        assert client.get_events_without_preload_content.call_count >= 1
        assert client.get_multivariate_events_without_preload_content.call_count >= 1

    def test_per_ticker_fallback_is_capped(self, isolated_cache, monkeypatch, caplog):
        # The per-ticker fallback costs one HTTP round trip each. It was
        # written for a handful of stragglers, but a 21-day window measured
        # 289,235 unresolved tickers live (2026-08-03) — uncapped and
        # sequential that is hours of silent grinding. Past the cap, tickers
        # are "" for this run, exactly as after a failed lookup — but since
        # DR-51 they are DEFERRED, not stored (see TestEventTitleAccumulatorBound).
        monkeypatch.setattr(historical, "EVENT_TITLE_FALLBACK_MAX_LOOKUPS", 3)
        client = _make_client_with_event_pages(non_mve_pages=[], mve_pages=[])
        wanted = {f"E{i:02d}" for i in range(10)}
        fallback = _patch_single_event_lookups(
            monkeypatch, single_lookups={t: f"Title {t}" for t in wanted},
        )

        with caplog.at_level(logging.WARNING):
            result = historical._load_or_build_event_titles(client, wanted)

        # Every requested ticker is present — deferred ones as "" this run.
        assert set(result) == wanted
        assert fallback.call_count == 3
        resolved = {t for t, v in result.items() if v}
        assert len(resolved) == 3
        assert all(result[t] == "" for t in wanted - resolved)
        # The cap is deterministic (sorted), so a re-run can't shuffle coverage.
        assert resolved == {"E00", "E01", "E02"}
        # And it must never be silent about what it skipped — these are
        # non-combo tickers, whose titles can change a pair, so it WARNs.
        assert any("deferring the other 7 non-combo tickers" in r.getMessage()
                   and r.levelno == logging.WARNING for r in caplog.records)
        # DR-51: the deferred seven were never looked up, so nothing is stored
        # for them — only the three genuine answers reach the accumulator.
        assert json.loads(isolated_cache.read_text()) == {
            t: f"Title {t}" for t in ("E00", "E01", "E02")
        }

    def test_per_ticker_fallback_runs_in_parallel(self, isolated_cache, monkeypatch):
        # Each lookup is an independent read-only GET, so they must overlap
        # rather than run one-at-a-time.
        import threading

        monkeypatch.setattr(historical, "EVENT_TITLE_FALLBACK_MAX_WORKERS", 4)
        client = _make_client_with_event_pages(non_mve_pages=[], mve_pages=[])
        wanted = {f"E{i:02d}" for i in range(8)}

        concurrent = 0
        peak = 0
        lock = threading.Lock()
        barrier_wait = threading.Event()

        def slow_get(_client, path, **_params):
            nonlocal concurrent, peak
            with lock:
                concurrent += 1
                peak = max(peak, concurrent)
            # Hold the "connection" until enough workers pile up (or we give
            # up), so peak concurrency is observable without a fixed sleep.
            barrier_wait.wait(timeout=2.0)
            with lock:
                if peak >= 4:
                    barrier_wait.set()
                concurrent -= 1
            tkr = path.rsplit("/", 1)[-1]
            return _raw_resp({"event": {"title": f"Title {tkr}"}})

        monkeypatch.setattr(historical, "_signed_raw_get", MagicMock(side_effect=slow_get))
        result = historical._load_or_build_event_titles(client, wanted)

        assert set(result) == wanted
        assert all(v.startswith("Title ") for v in result.values())
        assert peak > 1, f"lookups ran sequentially (peak concurrency {peak})"

    def test_cache_hit_skips_api(self, isolated_cache):
        # First call populates the cache; second call should not touch the API
        client1 = _make_client_with_event_pages(non_mve_pages=[[("E1", "Title One")]])
        historical._load_or_build_event_titles(client1, {"E1"})

        client2 = _make_client_with_event_pages(non_mve_pages=[])
        result = historical._load_or_build_event_titles(client2, {"E1"})
        assert result == {"E1": "Title One"}
        # No API calls on the cache hit
        assert client2.get_events_without_preload_content.call_count == 0
        assert client2.get_multivariate_events_without_preload_content.call_count == 0

    def test_use_cache_false_bypasses_disk(self, isolated_cache):
        # Pre-populate disk cache with a stale value
        client1 = _make_client_with_event_pages(non_mve_pages=[[("E1", "Old Title")]])
        historical._load_or_build_event_titles(client1, {"E1"})

        # use_cache=False should re-fetch — assert get_events is called
        client2 = _make_client_with_event_pages(non_mve_pages=[[("E1", "Fresh Title")]])
        result = historical._load_or_build_event_titles(client2, {"E1"}, use_cache=False)
        assert result["E1"] == "Fresh Title"
        assert client2.get_events_without_preload_content.call_count >= 1

    def test_corrupt_cache_is_treated_as_miss(self, isolated_cache, monkeypatch, caplog):
        # A truncated accumulator (interrupted write from an older build, OOM
        # kill mid-run) must read back as "no cache", not crash the backtest
        # before it has issued a single request.
        isolated_cache.write_text('{"E1": "Half A Titl')
        client = _make_client_with_event_pages(non_mve_pages=[[("E1", "Recovered Title")]])
        _patch_single_event_lookups(monkeypatch)

        with caplog.at_level(logging.WARNING):
            result = historical._load_or_build_event_titles(client, {"E1"})

        assert result == {"E1": "Recovered Title"}
        assert any("Corrupt JSON cache" in r.getMessage() for r in caplog.records)
        # And the damaged file is replaced by a well-formed one.
        assert json.loads(isolated_cache.read_text()) == {"E1": "Recovered Title"}

    def test_no_cache_run_preserves_unrelated_disk_titles(self, isolated_cache, monkeypatch):
        # BS-09: the on-disk map is a cross-run ACCUMULATOR. A --no-cache run
        # resolves its own tickers from scratch, but must not wipe titles other
        # runs paid a round trip each for.
        _patch_single_event_lookups(monkeypatch)
        client1 = _make_client_with_event_pages(non_mve_pages=[[("E1", "Title One")]])
        historical._load_or_build_event_titles(client1, {"E1"})

        client2 = _make_client_with_event_pages(non_mve_pages=[[("E2", "Title Two")]])
        result = historical._load_or_build_event_titles(client2, {"E2"}, use_cache=False)

        # This run's return value covers only this run's tickers...
        assert result == {"E2": "Title Two"}
        # ...but the accumulator on disk keeps both.
        assert json.loads(isolated_cache.read_text()) == {
            "E1": "Title One", "E2": "Title Two",
        }

    def test_fresh_non_empty_title_wins_over_disk(self, isolated_cache, monkeypatch):
        # A re-resolved title is the newer truth — it must overwrite the disk
        # value, otherwise --no-cache could never correct a stale title.
        _patch_single_event_lookups(monkeypatch)
        isolated_cache.write_text(json.dumps({"E1": "Stale Title"}))
        client = _make_client_with_event_pages(non_mve_pages=[[("E1", "Fresh Title")]])

        result = historical._load_or_build_event_titles(client, {"E1"}, use_cache=False)

        assert result["E1"] == "Fresh Title"
        assert json.loads(isolated_cache.read_text()) == {"E1": "Fresh Title"}

    def test_fresh_poison_pill_does_not_clobber_disk_title(self, isolated_cache, monkeypatch):
        # A failed lookup / cap-skipped ticker resolves to "" for THIS run, but
        # "" is an absence of information — it must never overwrite a real
        # title an earlier run resolved.
        isolated_cache.write_text(json.dumps({"E1": "Good Title"}))
        client = _make_client_with_event_pages(non_mve_pages=[], mve_pages=[])
        _patch_single_event_lookups(monkeypatch, single_failures={"E1"})

        result = historical._load_or_build_event_titles(client, {"E1"}, use_cache=False)

        # TS-11: this RUN could not resolve it, but an earlier one did, and the
        # accumulator exists precisely so that answer is not thrown away. The
        # return is the MERGED view — returning "" here is what dropped the
        # event title from the grouping key under --no-cache.
        assert result == {"E1": "Good Title"}
        assert json.loads(isolated_cache.read_text()) == {"E1": "Good Title"}

    def test_fresh_poison_pill_stored_for_ticker_unknown_to_disk(self, isolated_cache,
                                                                 monkeypatch):
        # Poison-pill semantics survive the merge: an unresolvable ticker disk
        # has never seen is still recorded as "", so later runs don't re-pay
        # the failing round trip.
        isolated_cache.write_text(json.dumps({"E1": "Good Title"}))
        client = _make_client_with_event_pages(non_mve_pages=[], mve_pages=[])
        fallback = _patch_single_event_lookups(monkeypatch, single_failures={"NEW-1"})

        result = historical._load_or_build_event_titles(client, {"NEW-1"}, use_cache=False)

        assert result == {"NEW-1": ""}
        assert fallback.call_count == 1
        assert json.loads(isolated_cache.read_text()) == {
            "E1": "Good Title", "NEW-1": "",
        }
        # The pill is honored on the next cached run — no repeat lookup.
        client2 = _make_client_with_event_pages(non_mve_pages=[], mve_pages=[])
        fallback2 = _patch_single_event_lookups(monkeypatch, single_failures={"NEW-1"})
        # Restricted to the tickers ASKED about, not the whole accumulator:
        # that file holds every ticker every past run resolved (hundreds of
        # thousands), and a caller asking about one must not receive them all.
        assert historical._load_or_build_event_titles(client2, {"NEW-1"}) == {"NEW-1": ""}
        assert fallback2.call_count == 0

    @pytest.mark.usefixtures("combo_markets_read")
    def test_listing_pages_request_market_page_size_limit(self, isolated_cache, monkeypatch):
        # BS-22: both bulk listing loops used to hardcode limit=200 rather than
        # importing the shared MARKET_PAGE_SIZE constant. Assert the kwargs
        # actually sent match the constant itself (not just today's value of
        # 200), so a future change to MARKET_PAGE_SIZE stays honored here.
        client = _make_client_with_event_pages(
            non_mve_pages=[[("E1", "Event One")]], mve_pages=[[("E2", "MVE Two")]],
        )
        historical._load_or_build_event_titles(client, {"E1", "E2"})

        events_calls = client.get_events_without_preload_content.call_args_list
        mve_calls = client.get_multivariate_events_without_preload_content.call_args_list
        assert events_calls, "status listing was never called"
        assert mve_calls, "MVE listing was never called"
        for call in events_calls:
            assert call.kwargs["limit"] == historical.MARKET_PAGE_SIZE
        for call in mve_calls:
            assert call.kwargs["limit"] == historical.MARKET_PAGE_SIZE


def _raw_market_dict(**overrides) -> dict:
    """A raw market JSON dict as the current API sends it (ISO time strings,
    *_dollars price strings, no legacy integer fields)."""
    m = {
        "ticker": "T1",
        "event_ticker": "E1",
        "title": "Market Title",
        "result": "yes",
        "yes_ask_dollars": "0.45",
        "no_ask_dollars": "0.55",
        "yes_bid_dollars": "0.43",
        "open_time": "2024-12-01T00:00:00Z",
        "close_time": "2025-01-01T00:00:00Z",
        "settlement_ts": "2025-01-02T00:00:00Z",
        "status": "finalized",
    }
    m.update(overrides)
    return m


class TestMarketToDict:
    def test_carries_event_title(self):
        d = historical._market_to_dict(_raw_market_dict(), "Some Event Title")
        assert d["event_title"] == "Some Event Title"
        assert d["event_ticker"] == "E1"
        assert d["title"] == "Market Title"
        assert d["close_time"] == "2025-01-01T00:00:00Z"

    def test_event_title_defaults_to_empty_when_missing(self):
        # No event title resolved
        d = historical._market_to_dict(_raw_market_dict())
        assert d["event_title"] == ""

    def test_missing_subtitle_maps_to_none(self):
        # The current API omits subtitle entirely — the cached dict must carry
        # None, matching what the old SDK-model path produced
        d = historical._market_to_dict(_raw_market_dict())
        assert d["subtitle"] is None

    def test_yes_sub_title_maps_to_subtitle_key(self):
        # 2026-08 drift: the archive now carries the outcome label in
        # yes_sub_title. It must land on the `subtitle` cache key so the
        # backtester's (event_title, title, subtitle) grouping keeps its
        # intra-title discriminator without a cache-shape change.
        d = historical._market_to_dict(
            _raw_market_dict(yes_sub_title="Pierbattista Pizzaballa")
        )
        assert d["subtitle"] == "Pierbattista Pizzaballa"

    def test_explicit_subtitle_wins_over_yes_sub_title(self):
        d = historical._market_to_dict(
            _raw_market_dict(subtitle="Legacy Label", yes_sub_title="New Label")
        )
        assert d["subtitle"] == "Legacy Label"

    def test_no_sub_title_is_not_used_as_subtitle(self):
        # no_sub_title is the negated phrasing — using it would produce a
        # grouping key that differs between the YES and NO framings.
        d = historical._market_to_dict(_raw_market_dict(no_sub_title="Someone else"))
        assert d["subtitle"] is None

    def test_carries_open_time(self):
        # open_time feeds backtester._can_ever_enter()'s eligibility prefilter
        d = historical._market_to_dict(_raw_market_dict())
        assert d["open_time"] == "2024-12-01T00:00:00Z"

    def test_missing_open_time_maps_to_none(self):
        # Pre-existing cache files / payloads without open_time must not crash
        # the pipeline — _can_ever_enter treats None as "can't prove ineligibility"
        raw = _raw_market_dict()
        del raw["open_time"]
        d = historical._market_to_dict(raw)
        assert d["open_time"] is None

    def test_tick_structure_fields_pass_through_raw(self):
        # price_level_structure/price_ranges (2026-08 groundwork) must be
        # stored RAW — not parsed into scanner.PriceRange objects — since this
        # dict is JSON-serialized straight into the backtest cache.
        raw = _raw_market_dict(
            price_level_structure="deci_cent",
            price_ranges=[{"start": "0.0000", "end": "1.0000", "step": "0.0010"}],
        )
        d = historical._market_to_dict(raw)
        assert d["price_level_structure"] == "deci_cent"
        assert d["price_ranges"] == [{"start": "0.0000", "end": "1.0000", "step": "0.0010"}]

    def test_missing_tick_structure_fields_map_to_none(self):
        d = historical._market_to_dict(_raw_market_dict())
        assert d["price_level_structure"] is None
        assert d["price_ranges"] is None

    def test_market_to_dict_passes_exchange_index_through(self):
        # Shard fidelity (2026-08): stored raw so backtest data can
        # distinguish exchange shards; never filtered on the backtest path.
        d = historical._market_to_dict(_raw_market_dict(exchange_index=1))
        assert d["exchange_index"] == 1

    def test_missing_exchange_index_maps_to_none(self):
        # Pre-existing cache records lack the key and must read back as None
        d = historical._market_to_dict(_raw_market_dict())
        assert d["exchange_index"] is None

    def test_stored_record_is_json_serializable(self):
        # The produced dict is gzip+json-dumped straight into the cache — a
        # non-JSON-native value here (e.g. an accidentally-parsed PriceRange
        # dataclass) would blow up at cache-write time, not at read time.
        raw = _raw_market_dict(
            price_level_structure="tapered_deci_cent",
            price_ranges=[
                {"start": "0.0000", "end": "0.1000", "step": "0.0010"},
                {"start": "0.1000", "end": "0.9000", "step": "0.0100"},
            ],
        )
        d = historical._market_to_dict(raw, "Some Event Title")
        round_tripped = json.loads(json.dumps(d))
        assert round_tripped == d


class TestFetchAllSettledMarkets:
    def test_archive_pages_past_barren_page_and_dict_output(self, tmp_path, monkeypatch):
        # The /historical/markets archive ignores settlement-time filters, so
        # the sequential walk needs SOME stop rule or it walks the whole
        # multi-million-market archive. BS-02: that rule is no longer "the
        # first page whose newest-created record predates start_date" — the
        # archive is created-ordered, so such a page proves nothing about
        # deeper ones. The walk pages past it (up to ARCHIVE_MAX_BARREN_PAGES
        # consecutive unproductive pages) and still collects the long-lived
        # market behind it. These fake pages use opaque cursors and records
        # without created_time, so the sharded path's synthesis check fails and
        # the fetch exercises the sequential fallback — the path this stop rule
        # lives on. Also verifies dicts flow through to the cached format.
        monkeypatch.setattr(historical, "CACHE_DIR", tmp_path / "cache")
        monkeypatch.setattr(historical, "INCLUDE_MVE_MARKETS", False)
        # Title resolution is not under test here (live is a bare MagicMock).
        monkeypatch.setattr(historical, "_load_or_build_event_titles", lambda *a, **k: {})
        from datetime import date

        def market(tkr, settled):
            return {"ticker": tkr, "event_ticker": f"EV-{tkr}", "title": f"Q {tkr}",
                    "result": "yes", "yes_ask_dollars": "0.40", "no_ask_dollars": "0.60",
                    "yes_bid_dollars": "0.38", "close_time": settled,
                    "settlement_ts": settled, "status": "finalized"}

        # Archive pages newest-CREATED first: page1 in-window, page2 predates
        # start_date entirely (barren — but not a stop signal), page3 holds a
        # long-lived in-window settler and ends the chain; then the live
        # endpoint returns one post-cutoff market.
        pages = {
            "cutoff": {"market_settled_ts": "2026-03-01T00:00:00Z"},
            "hist1": {"markets": [market("IN-WINDOW", "2026-02-15T00:00:00Z")], "cursor": "C2"},
            "hist2": {"markets": [market("TOO-OLD", "2026-01-01T00:00:00Z")], "cursor": "C3"},
            "hist3": {"markets": [market("LONGLIVED", "2026-02-20T00:00:00Z")], "cursor": None},
        }
        calls = {"hist": 0}
        by_cursor = {"C2": pages["hist2"], "C3": pages["hist3"]}

        def fake_signed_get(client, path, **params):
            if path.endswith("/historical/cutoff"):
                return _raw_resp(pages["cutoff"])
            assert path.endswith("/historical/markets")
            calls["hist"] += 1
            return _raw_resp(by_cursor.get(params.get("cursor"), pages["hist1"]))

        monkeypatch.setattr(historical, "_signed_raw_get", fake_signed_get)
        live = MagicMock()
        live.get_markets_without_preload_content = MagicMock(return_value=_raw_resp(
            {"markets": [market("RECENT", "2026-03-05T00:00:00Z")], "cursor": None}
        ))

        out = historical.fetch_all_settled_markets(
            MagicMock(), live, start_date=date(2026, 2, 1), use_cache=False,
        )
        # 4 archive calls: 1 synthesis probe (fails — opaque cursor), then the
        # sequential walk's three pages. Page 2 is barren but its cursor is
        # followed (one barren page is far below ARCHIVE_MAX_BARREN_PAGES);
        # page 3's null cursor is what ends the walk.
        assert calls["hist"] == 4
        tickers = {m["ticker"] for m in out}
        assert tickers == {"IN-WINDOW", "LONGLIVED", "RECENT"}
        # Output dicts carry the exact cached format
        m = next(mm for mm in out if mm["ticker"] == "IN-WINDOW")
        assert m["yes_ask_dollars"] == "0.40"
        assert m["settlement_ts"] == "2026-02-15T00:00:00Z"
        assert m["event_title"] == ""

    def test_corrupt_assembled_cache_falls_through_to_refetch(self, tmp_path, monkeypatch,
                                                              caplog):
        # BS-08: a truncated assembled cache (the multi-hour fetch's final
        # write, historically interrupted by OOM kills) must never raise
        # before a single request is issued. This one is a LEGACY (pre-SS-1)
        # single-document cache, which is no longer read at all — it records
        # nothing an extension could start from — so the window is simply
        # re-assembled; the streamed format's own corruption tests are in
        # TestStreamedAssembledCache.
        from datetime import date

        cache_dir = tmp_path / "cache"
        monkeypatch.setattr(historical, "CACHE_DIR", cache_dir)
        monkeypatch.setattr(historical, "INCLUDE_MVE_MARKETS", False)
        # Title resolution is not under test here (live is a bare MagicMock).
        monkeypatch.setattr(historical, "_load_or_build_event_titles", lambda *a, **k: {})
        cache_dir.mkdir(parents=True)
        # INCLUDE_MVE_MARKETS is False above, so the assembled cache this run
        # looks for carries the DR-57 _nomve marker; seeding the unmarked name
        # would be a plain cache miss and would not exercise the corrupt-cache
        # fall-through this test is named for.
        corrupt = cache_dir / "settled_markets_2026-02-01_nomve.json"
        corrupt.write_text('[{"ticker": "T1"')

        def fake_signed_get(client, path, **params):
            if path.endswith("/historical/cutoff"):
                return _raw_resp({"market_settled_ts": "2026-03-01T00:00:00Z"})
            return _raw_resp({"markets": [], "cursor": None})

        monkeypatch.setattr(historical, "_signed_raw_get", fake_signed_get)
        live = MagicMock()
        live.get_markets_without_preload_content = MagicMock(return_value=_raw_resp({
            "markets": [{"ticker": "RECENT", "event_ticker": "EV", "title": "Q",
                         "result": "yes", "yes_ask_dollars": "0.40",
                         "no_ask_dollars": "0.60", "yes_bid_dollars": "0.38",
                         "close_time": "2026-03-05T00:00:00Z",
                         "settlement_ts": "2026-03-05T00:00:00Z",
                         "status": "finalized"}],
            "cursor": None,
        }))

        with caplog.at_level(logging.INFO):
            out = historical.fetch_all_settled_markets(
                MagicMock(), live, start_date=date(2026, 2, 1), use_cache=True,
            )

        assert {m["ticker"] for m in out} == {"RECENT"}
        assert ("Legacy assembled cache settled_markets_2026-02-01_nomve.json cannot "
                "be brought up to date") in caplog.text
        # Never even parsed, so its damage is not reported
        assert "Corrupt JSON cache" not in caplog.text
        # A well-formed cache is written for the next run — in the streamed
        # format (SS-1), which the next run prefers — and the damaged legacy
        # file is gone, as the old code's rebuild overwrote it: nothing writes
        # that format any more, and the committed rebuild retires it.
        streamed = cache_dir / "settled_markets_2026-02-01_nomve.jsonl.gz"
        assert _read_slice_file(streamed) == list(out)
        assert not corrupt.exists()

    def test_event_titles_resolved_when_mve_excluded(self, tmp_path, monkeypatch,
                                                     isolated_cache):
        # E2: INCLUDE_MVE_MARKETS=False must narrow WHICH markets are fetched,
        # never how the remaining ones are grouped. The live scanner attaches
        # every market's parent event title in both modes
        # (scanner._market_from_dict on the binary listing path), so skipping
        # event-title resolution here dropped the event title from the
        # backtester's grouping key and grouped binary markets under different
        # events that live keeps apart.
        # The MVE *listing* phase is the only thing the flag may gate.
        from datetime import date

        monkeypatch.setattr(historical, "CACHE_DIR", tmp_path / "cache")
        monkeypatch.setattr(historical, "INCLUDE_MVE_MARKETS", False)

        def fake_signed_get(client, path, **params):
            if path.endswith("/historical/cutoff"):
                return _raw_resp({"market_settled_ts": "2026-03-01T00:00:00Z"})
            return _raw_resp({"markets": [], "cursor": None})

        monkeypatch.setattr(historical, "_signed_raw_get", fake_signed_get)

        # Bulk (non-MVE) events listing resolves EV; the MVE listing must not run.
        live = _make_client_with_event_pages([[("EV", "Event EV")]])
        live.get_markets_without_preload_content = MagicMock(return_value=_raw_resp({
            "markets": [{"ticker": "RECENT", "event_ticker": "EV", "title": "Q",
                         "result": "yes", "yes_ask_dollars": "0.40",
                         "no_ask_dollars": "0.60", "yes_bid_dollars": "0.38",
                         "close_time": "2026-03-05T00:00:00Z",
                         "settlement_ts": "2026-03-05T00:00:00Z",
                         "status": "finalized"}],
            "cursor": None,
        }))

        out = historical.fetch_all_settled_markets(
            MagicMock(), live, start_date=date(2026, 2, 1), use_cache=False,
        )

        rows = list(out)  # a streamed corpus since SS-1: iterate, never index
        assert [m["ticker"] for m in rows] == ["RECENT"]
        assert rows[0]["event_title"] == "Event EV"
        # No MVE ticker can be wanted when every market fetch excluded them.
        assert live.get_multivariate_events_without_preload_content.call_count == 0

    def test_live_sweep_bounds_min_settled_ts_to_start_date(self, tmp_path, monkeypatch):
        # Regression: min_settled_ts used to be hardcoded to cutoff_ts, so a
        # narrow recent start_date still forced the live endpoint to walk the
        # ENTIRE [cutoff_ts, now) range server-side (observed: 20k+ pages,
        # 20M+ records scanned just to reach a one-week window) even though
        # the server honors min_settled_ts and could narrow it directly. When
        # start_date is LATER than the API cutoff, no live window may reach
        # below start_ts (the windowed sweep issues one call per settled-day,
        # so the assertion covers the minimum across all calls).
        from datetime import UTC, date, datetime

        monkeypatch.setattr(historical, "CACHE_DIR", tmp_path / "cache")

        def fake_signed_get(client, path, **params):
            if path.endswith("/historical/cutoff"):
                return _raw_resp({"market_settled_ts": "2026-03-01T00:00:00Z"})
            assert path.endswith("/historical/markets")
            return _raw_resp({"markets": [], "cursor": None})

        monkeypatch.setattr(historical, "_signed_raw_get", fake_signed_get)
        live = MagicMock()
        live.get_markets_without_preload_content = MagicMock(
            return_value=_raw_resp({"markets": [], "cursor": None})
        )

        start_date = date(2026, 7, 6)
        historical.fetch_all_settled_markets(
            MagicMock(), live, start_date=start_date, use_cache=False,
        )
        expected_min_ts = int(datetime(2026, 7, 6, tzinfo=UTC).timestamp())
        seen_min_ts = [kwargs["min_settled_ts"] for _, kwargs
                       in live.get_markets_without_preload_content.call_args_list]
        assert min(seen_min_ts) == expected_min_ts

    def test_live_sweep_min_settled_ts_falls_back_to_cutoff_when_later(self, tmp_path, monkeypatch):
        # When start_date is EARLIER than the API cutoff (the common case —
        # default start_date is 2024-01-01), the live sweep must still start
        # at cutoff_ts, not start_date — the archive already covers everything
        # before cutoff, and the live endpoint does not even serve pre-cutoff
        # settlements (they migrate to the archive; live-verified 2026-07-13).
        from datetime import UTC, date, datetime

        monkeypatch.setattr(historical, "CACHE_DIR", tmp_path / "cache")

        def fake_signed_get(client, path, **params):
            if path.endswith("/historical/cutoff"):
                return _raw_resp({"market_settled_ts": "2026-03-01T00:00:00Z"})
            assert path.endswith("/historical/markets")
            return _raw_resp({"markets": [], "cursor": None})

        monkeypatch.setattr(historical, "_signed_raw_get", fake_signed_get)
        live = MagicMock()
        live.get_markets_without_preload_content = MagicMock(
            return_value=_raw_resp({"markets": [], "cursor": None})
        )

        historical.fetch_all_settled_markets(
            MagicMock(), live, start_date=date(2024, 1, 1), use_cache=False,
        )
        expected_min_ts = int(datetime(2026, 3, 1, tzinfo=UTC).timestamp())
        seen_min_ts = [kwargs["min_settled_ts"] for _, kwargs
                       in live.get_markets_without_preload_content.call_args_list]
        assert min(seen_min_ts) == expected_min_ts

    def test_start_date_at_or_after_cutoff_does_not_warn(self, tmp_path, monkeypatch, caplog):
        # BS-11 used to WARN that such a window was structurally 0-trade:
        # live-era markets 404 on the historical candlesticks endpoint. They
        # are priced from the live endpoint now (fetch_candlesticks' 404
        # fallback), so the window is an ordinary one: no WARNING, and the
        # fetch runs to completion.
        monkeypatch.setattr(historical, "CACHE_DIR", tmp_path / "cache")

        def fake_signed_get(client, path, **params):
            if path.endswith("/historical/cutoff"):
                return _raw_resp({"market_settled_ts": "2026-03-01T00:00:00Z"})
            assert path.endswith("/historical/markets")
            return _raw_resp({"markets": [], "cursor": None})

        monkeypatch.setattr(historical, "_signed_raw_get", fake_signed_get)
        live = MagicMock()
        live.get_markets_without_preload_content = MagicMock(
            return_value=_raw_resp({"markets": [], "cursor": None})
        )

        with caplog.at_level(logging.WARNING):
            out = historical.fetch_all_settled_markets(
                MagicMock(), live, start_date=date(2026, 7, 6), use_cache=False,
            )

        # The fetch completes and returns normally, and says nothing about it.
        assert list(out) == []
        assert len(out) == 0
        assert not any("archive cutoff" in r.getMessage() for r in caplog.records
                       if r.levelname == "WARNING")

    def test_start_date_before_cutoff_does_not_warn(self, tmp_path, monkeypatch, caplog):
        # The common case (default start_date 2024-01-01, cutoff far later)
        # draws no warning either.
        monkeypatch.setattr(historical, "CACHE_DIR", tmp_path / "cache")

        def fake_signed_get(client, path, **params):
            if path.endswith("/historical/cutoff"):
                return _raw_resp({"market_settled_ts": "2026-03-01T00:00:00Z"})
            assert path.endswith("/historical/markets")
            return _raw_resp({"markets": [], "cursor": None})

        monkeypatch.setattr(historical, "_signed_raw_get", fake_signed_get)
        live = MagicMock()
        live.get_markets_without_preload_content = MagicMock(
            return_value=_raw_resp({"markets": [], "cursor": None})
        )

        with caplog.at_level(logging.WARNING):
            historical.fetch_all_settled_markets(
                MagicMock(), live, start_date=date(2024, 1, 1), use_cache=False,
            )

        assert not any("archive cutoff" in r.getMessage() for r in caplog.records
                       if r.levelname == "WARNING")


# ─── Sharded-fetch fakes ──────────────────────────────────────────────────────
#
# _FakeArchive reproduces the real /historical/markets contract established by
# live probing (2026-07-13): records paged in (created_time DESC, ticker DESC)
# order behind a protobuf keyset cursor of the last record's position, with
# every time-filter param ignored. _FakeLive reproduces /markets?status=settled:
# settle-DESC ordering with min/max_settled_ts honored server-side. Together
# they let the sharded fetch (cursor synthesis, day slicing, windowing,
# fallbacks) be exercised entirely offline.

def _mk_raw_market(tkr, created, settled, result="yes", **overrides):
    m = {"ticker": tkr, "event_ticker": f"EV-{tkr}", "title": f"Q {tkr}",
         "result": result, "yes_ask_dollars": "0.40", "no_ask_dollars": "0.60",
         "yes_bid_dollars": "0.38", "created_time": created, "open_time": created,
         "close_time": settled, "settlement_ts": settled, "status": "finalized"}
    m.update(overrides)
    return m


def _created_key(m):
    parts = historical._iso_epoch_parts(m["created_time"])
    return (parts[0] + parts[1] / 1e9, m["ticker"])


class _FakeArchive:
    """In-memory /historical/markets: (created DESC, ticker DESC) keyset pages."""

    def __init__(self, markets, page_size=3, opaque_cursors=False, fail_after=None):
        self.markets = sorted(markets, key=_created_key, reverse=True)
        self.page_size = page_size
        self.opaque = opaque_cursors
        self.fail_after = fail_after  # raise RuntimeError after N page calls
        self.calls = 0

    def page(self, cursor=None, **_):
        self.calls += 1
        if self.fail_after is not None and self.calls > self.fail_after:
            raise RuntimeError("simulated network failure")
        idx = 0
        if cursor:
            if self.opaque:
                idx = int(cursor[1:])
            else:
                seconds, nanos, ticker = historical._decode_archive_cursor(cursor)
                cursor_key = (seconds + nanos / 1e9, ticker)
                # Keyset: first record strictly AFTER the cursor position in
                # descending order, i.e. with a smaller (created, ticker) key.
                idx = len(self.markets)
                for i, m in enumerate(self.markets):
                    if _created_key(m) < cursor_key:
                        idx = i
                        break
        page = self.markets[idx: idx + self.page_size]
        nxt = None
        if page and idx + self.page_size < len(self.markets):
            if self.opaque:
                nxt = f"@{idx + self.page_size}"
            else:
                last = page[-1]
                sec, nanos = historical._iso_epoch_parts(last["created_time"])
                nxt = historical._encode_archive_cursor(sec, nanos, last["ticker"])
        return {"markets": page, "cursor": nxt}


class _FakeLive:
    """In-memory /markets?status=settled honoring min/max_settled_ts."""

    def __init__(self, markets, page_size=3, ignore_max=False):
        self.markets = sorted(
            markets, key=lambda m: historical._iso_epoch(m["settlement_ts"]),
            reverse=True,
        )
        self.page_size = page_size
        self.ignore_max = ignore_max
        self.calls = 0

    def get_markets_without_preload_content(self, min_settled_ts=None,
                                            max_settled_ts=None, cursor=None, **_):
        self.calls += 1
        if self.ignore_max:
            max_settled_ts = None
        pool = [
            m for m in self.markets
            if (min_settled_ts is None
                or historical._iso_epoch(m["settlement_ts"]) >= min_settled_ts)
            and (max_settled_ts is None
                 or historical._iso_epoch(m["settlement_ts"]) <= max_settled_ts)
        ]
        idx = int(cursor) if cursor else 0
        page = pool[idx: idx + self.page_size]
        nxt = str(idx + self.page_size) if page and idx + self.page_size < len(pool) else None
        return _raw_resp({"markets": page, "cursor": nxt})


def _install_sharded_fakes(monkeypatch, tmp_path, archive, cutoff_iso):
    """Wire a _FakeArchive behind _signed_raw_get, isolate CACHE_DIR, and stub
    out event-title resolution (network-only concern, tested separately)."""
    monkeypatch.setattr(historical, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(historical, "_load_or_build_event_titles",
                        lambda *a, **k: {})

    def fake_signed_get(client, path, **params):
        if path.endswith("/historical/cutoff"):
            return _raw_resp({"market_settled_ts": cutoff_iso})
        assert path.endswith("/historical/markets")
        return _raw_resp(archive.page(**params))

    monkeypatch.setattr(historical, "_signed_raw_get", fake_signed_get)


def _expected_in_window(archive_markets, live_markets, start_ts, cutoff_ts):
    """Oracle: ground truth computed DIRECTLY from the fixture records — every
    binary market that settled inside the backtest window, whichever endpoint
    serves it.

    Deliberately not a re-implementation of the page walk. The previous oracle
    replayed the walk's own early-stop rule, so it shared BS-02's bug (it
    sorted by created_time DESC but stopped on a settlement comparison) and the
    parity tests could never disagree with the code they were checking. Ground
    truth here is a plain predicate over the fixture, so a walk that drops a
    record now fails the test.

    Archive side: result in ("yes", "no") and start_ts <= settle < cutoff_ts.
    Live side: result in ("yes", "no") and settle >= max(cutoff_ts, start_ts) —
    the live endpoint does not serve pre-cutoff settlements at all.
    """
    def _binary_settles_in(markets, lo, hi):
        out = set()
        for m in markets:
            if m["result"] not in ("yes", "no"):
                continue
            settle = historical._iso_epoch(m["settlement_ts"])
            if settle is None:
                continue
            if lo <= settle and (hi is None or settle < hi):
                out.add(m["ticker"])
        return out

    expected = _binary_settles_in(archive_markets, start_ts, cutoff_ts)
    expected |= _binary_settles_in(live_markets, max(cutoff_ts, start_ts), None)
    return expected


class _PagedArchive:
    """Serves a fixed list of hand-built pages in order, ignoring the cursor.

    Both archive walks are strictly linear (one cursor chain, no jumps once
    started), so call N is page N. Used where the page BOUNDARIES themselves
    are the thing under test — the stop rule counts pages, so the fixture has
    to control exactly which records share one.
    """

    def __init__(self, pages):
        self.pages = pages
        self.calls = 0

    def page(self, **_):
        idx = self.calls
        self.calls += 1
        assert idx < len(self.pages), (
            f"page {idx} requested — the walk paged past every page the "
            f"fixture defines"
        )
        # Always advertise a next page: the stop rule, not exhaustion, is what
        # must end the walk (the last page's cursor still points onward).
        return {"markets": self.pages[idx], "cursor": f"CUR{idx + 1}"}


class TestShardedFetch:
    """The parallel day-sliced fetch must return the same market set as the
    original sequential walks, resume from day-slice files, and degrade to the
    sequential paths whenever a runtime self-check fails."""

    START = "2026-06-05"
    CUTOFF = "2026-06-10T00:00:00Z"

    @staticmethod
    def _ts(iso):
        from datetime import datetime
        return int(datetime.fromisoformat(iso).timestamp())

    def _fixture_markets(self):
        # Archive spread over several created-days with edge cases:
        # multiple pages per day, a created_time tie, a non-binary result, a
        # record with no settlement_ts, a long-lived market created BEFORE
        # start_date settling inside the window (read from its created-day's
        # slice, below start_date), and fast-settled pre-start markets.
        #
        # BS-02 arrangement (load-bearing): the five PRE* records sit between
        # start_date and LONGLIVED in created order so that — at page_size 3,
        # in the top-down sequential walk — LONGLIVED lands on the page
        # immediately AFTER a page whose records all settled before the
        # window. The old "stop when page[0] settled pre-window" rule
        # therefore provably drops LONGLIVED there; the barren-page rule
        # finds it. Changing the count or the created_time
        # ordering of the PRE* records breaks that alignment.
        archive = [
            # day 2026-06-09 (top day, 4 records → 2 pages at page_size 3)
            _mk_raw_market("A1", "2026-06-09T20:00:00.500000Z", "2026-06-09T22:00:00Z"),
            _mk_raw_market("A2", "2026-06-09T20:00:00.500000Z", "2026-06-09T21:00:00Z"),
            _mk_raw_market("A3", "2026-06-09T10:00:00Z", "2026-06-09T12:00:00Z"),
            _mk_raw_market("VOID", "2026-06-09T09:00:00Z", "2026-06-09T11:00:00Z",
                           result="void"),
            # day 2026-06-08
            _mk_raw_market("B1", "2026-06-08T15:00:00Z", "2026-06-08T18:00:00Z"),
            _mk_raw_market("NOSETTLE", "2026-06-08T14:00:00Z", "2026-06-08T16:00:00Z",
                           settlement_ts=None),
            # day 2026-06-07 (empty), day 2026-06-06
            _mk_raw_market("C1", "2026-06-06T08:00:00Z", "2026-06-06T09:00:00Z"),
            # day 2026-06-05 (bottom slice, record at the exact day boundary)
            _mk_raw_market("D1", "2026-06-05T00:00:00Z", "2026-06-05T02:00:00Z"),
            # Short-lived pre-window settlers created just below start_date:
            # these fill the barren page that used to end both walks.
            _mk_raw_market("PRE1", "2026-06-04T23:50:00Z", "2026-06-04T23:55:00Z"),
            _mk_raw_market("PRE2", "2026-06-04T23:45:00Z", "2026-06-04T23:50:00Z"),
            _mk_raw_market("PRE3", "2026-06-04T23:40:00Z", "2026-06-04T23:45:00Z"),
            _mk_raw_market("PRE4", "2026-06-04T23:35:00Z", "2026-06-04T23:40:00Z"),
            _mk_raw_market("PRE5", "2026-06-04T23:30:00Z", "2026-06-04T23:35:00Z"),
            # created before start_date but settled inside the window — the
            # sequential walk reaches it only by paging PAST the
            # all-pre-window page above
            _mk_raw_market("LONGLIVED", "2026-06-04T23:00:00Z", "2026-06-06T10:00:00Z"),
            # more pre-start fast markets below it
            _mk_raw_market("OLD1", "2026-06-04T20:00:00Z", "2026-06-04T21:00:00Z"),
            _mk_raw_market("OLD2", "2026-06-04T10:00:00Z", "2026-06-04T11:00:00Z"),
            _mk_raw_market("OLD3", "2026-06-03T10:00:00Z", "2026-06-03T11:00:00Z"),
            _mk_raw_market("OLD4", "2026-06-02T10:00:00Z", "2026-06-02T11:00:00Z"),
        ]
        # Live: post-cutoff settles across two days (frontier day is empty)
        live = [
            _mk_raw_market("L1", "2026-06-10T01:00:00Z", "2026-06-10T03:00:00Z"),
            _mk_raw_market("L2", "2026-06-10T04:00:00Z", "2026-06-10T06:00:00Z"),
            _mk_raw_market("L3", "2026-06-11T01:00:00Z", "2026-06-11T02:00:00Z"),
            _mk_raw_market("LVOID", "2026-06-11T03:00:00Z", "2026-06-11T04:00:00Z",
                           result="void"),
        ]
        return archive, live

    def _run(self, monkeypatch, tmp_path, archive, live):
        from datetime import date
        _install_sharded_fakes(monkeypatch, tmp_path, archive, self.CUTOFF)
        return historical.fetch_all_settled_markets(
            MagicMock(), live, start_date=date(2026, 6, 5), use_cache=False,
        )

    def test_sharded_matches_sequential_semantics(self, tmp_path, monkeypatch):
        archive_markets, live_markets = self._fixture_markets()
        archive = _FakeArchive(archive_markets)
        live = _FakeLive(live_markets)
        out = self._run(monkeypatch, tmp_path, archive, live)

        expected = _expected_in_window(
            archive_markets, live_markets,
            self._ts(self.START + "T00:00:00+00:00"), self._ts(self.CUTOFF),
        )
        assert {m["ticker"] for m in out} == expected
        # BS-02: the long-lived settler must be in the RESULT, not merely
        # in the oracle's set — it sits behind an all-pre-window page that the
        # old early-stop rule never paged past.
        assert "LONGLIVED" in {m["ticker"] for m in out}
        # No duplicate tickers despite deliberately overlapping slice boundaries
        assert len(out) == len({m["ticker"] for m in out})
        # Compact dict format survives the day store round-trip
        a1 = next(m for m in out if m["ticker"] == "A1")
        assert a1["open_time"] == "2026-06-09T20:00:00.500000Z"
        assert a1["yes_ask_dollars"] == "0.40"

    def test_a_long_lived_market_created_before_start_is_found(self, tmp_path,
                                                                monkeypatch):
        # BS-02, headline regression. The archive is ordered by created_time,
        # so page[0] is only the newest-CREATED record — its settlement time
        # says nothing about the rest of the page, let alone deeper pages. The
        # old rule stopped the walk at the first page whose page[0] settled
        # pre-window, which (most markets being short-lived) fires almost
        # immediately and silently drops long-lived in-window settlers.
        archive_markets, live_markets = self._fixture_markets()

        # Sharded path — LONGLIVED is read from its created-day's slice
        # (2026-06-04, below start_date); no walk below start_date stops early.
        out = self._run(monkeypatch, tmp_path / "sharded",
                        _FakeArchive(archive_markets), _FakeLive(live_markets))
        assert "LONGLIVED" in {m["ticker"] for m in out}

        # Sequential fallback — LONGLIVED sits one page BEHIND a page whose
        # records all settled before the window; the barren-page rule pages
        # past it. Opaque cursors defeat cursor synthesis, forcing the fallback.
        out_seq = self._run(monkeypatch, tmp_path / "sequential",
                            _FakeArchive(archive_markets, opaque_cursors=True),
                            _FakeLive(live_markets))
        assert "LONGLIVED" in {m["ticker"] for m in out_seq}

    def _deep_long_lived_markets(self):
        """An in-window market created far below start_date, behind three full
        pages (at page_size 3) of markets that settled before the window."""
        pre = [_mk_raw_market(f"PRE{i}", f"2026-06-04T{22 - i:02d}:00:00Z",
                              f"2026-06-04T{22 - i:02d}:30:00Z") for i in range(9)]
        deep = _mk_raw_market("DEEPLONG", "2026-06-02T08:00:00Z", "2026-06-07T00:00:00Z")
        near = _mk_raw_market("NEAR", "2026-06-06T08:00:00Z", "2026-06-06T09:00:00Z")
        return [near] + pre + [deep]

    def test_a_market_behind_a_run_of_empty_pages_is_found(self, tmp_path, monkeypatch):
        # 2026-10-01: a walk below start_date that stopped after 50 pages in a
        # row with nothing in the window missed 60 in-window markets created
        # in 2023-2024. The sharded path reads every created-day from the
        # archive's first instead, so no run of empty pages can hide one.
        monkeypatch.setattr(historical, "ARCHIVE_MAX_BARREN_PAGES", 2)
        markets = self._deep_long_lived_markets()

        out = self._run(monkeypatch, tmp_path / "sharded", _FakeArchive(markets),
                        _FakeLive([]))
        assert {m["ticker"] for m in out} == {"NEAR", "DEEPLONG"}

        # GUARD: the fixture really does hide DEEPLONG from a walk that stops
        # after two empty pages — the sequential fallback, which keeps that
        # rule, misses it.
        out_seq = self._run(monkeypatch, tmp_path / "sequential",
                            _FakeArchive(markets, opaque_cursors=True), _FakeLive([]))
        assert {m["ticker"] for m in out_seq} == {"NEAR"}

    def test_the_day_slices_start_at_the_archive_first_day(self, tmp_path, monkeypatch,
                                                           caplog):
        archive_markets, live_markets = self._fixture_markets()
        with caplog.at_level(logging.INFO):
            self._run(monkeypatch, tmp_path / "first", _FakeArchive(archive_markets),
                      _FakeLive(live_markets))
        assert ("Archive day slices (created-days 2026-06-01 to 2026-06-09): "
                "0 reused from disk, 9 to fetch") in caplog.text
        assert historical._day_store_path("archive_days", _day_lo("2026-06-01")).exists()

        # A first day after start_date: the slices start at start_date itself.
        caplog.clear()
        monkeypatch.setattr(historical, "ARCHIVE_FIRST_CREATED_DATE", date(2026, 6, 7))
        with caplog.at_level(logging.INFO):
            self._run(monkeypatch, tmp_path / "later", _FakeArchive(archive_markets),
                      _FakeLive(live_markets))
        assert ("Archive day slices (created-days 2026-06-05 to 2026-06-09): "
                "0 reused from disk, 5 to fetch") in caplog.text

    def test_a_market_created_before_the_first_day_is_reported(self, tmp_path,
                                                               monkeypatch, caplog):
        archive_markets, live_markets = self._fixture_markets()
        older = _mk_raw_market("ANCIENT", "2026-05-20T08:00:00Z", "2026-06-07T00:00:00Z")
        with caplog.at_level(logging.WARNING):
            out = self._run(monkeypatch, tmp_path, _FakeArchive(archive_markets + [older]),
                            _FakeLive(live_markets))
        warnings = [r.getMessage() for r in caplog.records
                    if r.levelname == "WARNING" and "Archive first day" in r.getMessage()]
        assert len(warnings) == 1
        assert "created before 2026-06-01" in warnings[0]
        assert "ANCIENT" in warnings[0]
        assert "ARCHIVE_FIRST_CREATED_DATE" in warnings[0]
        # Below the first day it is not read, and the WARNING says so.
        assert "ANCIENT" not in {m["ticker"] for m in out}

    def test_a_malformed_first_day_page_is_a_warning_not_a_crash(self, monkeypatch,
                                                                 caplog):
        monkeypatch.setattr(historical, "_historical_get",
                            lambda *a, **k: {"markets": ["not an object", None]})
        with caplog.at_level(logging.WARNING):
            historical._check_archive_floor(MagicMock(), _day_lo("2026-06-01"),
                                            {"limit": 1000})
        assert "Archive first day" not in caplog.text
        monkeypatch.setattr(historical, "_historical_get",
                            lambda *a, **k: ["not", "an", "object"])
        with caplog.at_level(logging.WARNING):
            historical._check_archive_floor(MagicMock(), _day_lo("2026-06-01"),
                                            {"limit": 1000})
        assert "Archive first day: could not check" in caplog.text

    def test_the_first_day_check_is_silent_when_nothing_is_older(self, tmp_path,
                                                                 monkeypatch, caplog):
        archive_markets, live_markets = self._fixture_markets()
        with caplog.at_level(logging.WARNING):
            self._run(monkeypatch, tmp_path, _FakeArchive(archive_markets),
                      _FakeLive(live_markets))
        assert "Archive first day" not in caplog.text

    def test_a_failed_first_day_check_warns_and_the_fetch_goes_on(self, tmp_path,
                                                                  monkeypatch, caplog):
        archive_markets, live_markets = self._fixture_markets()
        archive = _FakeArchive(archive_markets)
        real_page = archive.page
        # Only the first-day check asks for a page at the first day's midnight
        # (the 2026-06-01 slice itself starts its walk at 2026-06-02).
        first_day = historical._encode_archive_cursor(
            _day_lo("2026-06-01"), 0, historical._CURSOR_TICKER_SENTINEL)

        def page(**params):
            if params.get("cursor") == first_day:
                raise RuntimeError("simulated failure")
            return real_page(**params)

        archive.page = page
        with caplog.at_level(logging.WARNING):
            out = self._run(monkeypatch, tmp_path, archive, _FakeLive(live_markets))
        assert ("Archive first day: could not check for markets created before "
                "2026-06-01 (simulated failure)") in caplog.text
        assert "LONGLIVED" in {m["ticker"] for m in out}

    def _walk_paged(self, monkeypatch, walk, pages):
        """Run one archive walk against hand-built pages; return (kept, calls)."""
        paged = _PagedArchive(pages)
        monkeypatch.setattr(
            historical, "_signed_raw_get",
            lambda client, path, **params: _raw_resp(paged.page(**params)),
        )
        start_ts = self._ts(self.START + "T00:00:00+00:00")
        cutoff_ts = self._ts(self.CUTOFF)
        kept = walk(MagicMock(), start_ts, cutoff_ts, {"limit": 1000})
        return {m["ticker"] for m in kept}, paged.calls

    def test_archive_walk_stops_after_max_barren_pages(self, monkeypatch):
        # No exact stop rule exists on a created-ordered walk, so the
        # sequential fallback is bounded by productivity instead:
        # ARCHIVE_MAX_BARREN_PAGES consecutive pages with zero in-window
        # settlements ends the walk. Deeper pages must never be requested
        # (_PagedArchive asserts if they are).
        monkeypatch.setattr(historical, "ARCHIVE_MAX_BARREN_PAGES", 3)
        pages = [
            # Productive page: resets/holds the counter at 0.
            [_mk_raw_market("NEAR", "2026-06-04T23:00:00Z", "2026-06-06T00:00:00Z")],
            # Three consecutive barren pages → counter reaches the cap.
            [_mk_raw_market("PB1", "2026-06-04T22:00:00Z", "2026-06-04T22:30:00Z")],
            [_mk_raw_market("PB2", "2026-06-04T21:00:00Z", "2026-06-04T21:30:00Z")],
            [_mk_raw_market("PB3", "2026-06-04T20:00:00Z", "2026-06-04T20:30:00Z")],
            # Beyond the cap: an in-window settler the walk must NOT reach.
            [_mk_raw_market("DEEP", "2026-06-01T00:00:00Z", "2026-06-07T00:00:00Z")],
        ]
        kept, calls = self._walk_paged(monkeypatch, historical._fetch_archive_sequential,
                                       pages)
        assert kept == {"NEAR"}
        assert calls == 4  # the fourth barren-capped page is the last fetched

    def test_barren_counter_is_consecutive_and_result_agnostic(self, monkeypatch):
        # Two things at once: the counter RESETS on a productive page (so the
        # bound is consecutive, not cumulative), and productivity is judged on
        # ANY in-window settlement — the reset page here holds only a VOIDED
        # market, which the walk does not keep. Pages full of voided records
        # must not spuriously trip the counter.
        monkeypatch.setattr(historical, "ARCHIVE_MAX_BARREN_PAGES", 2)
        pages = [
            [_mk_raw_market("NEAR", "2026-06-04T23:00:00Z", "2026-06-06T00:00:00Z")],
            [_mk_raw_market("PB1", "2026-06-04T22:00:00Z", "2026-06-04T22:30:00Z")],
            # Not kept, but proof the walk is still in productive
            # created-time territory → counter back to 0.
            [_mk_raw_market("VOIDED", "2026-06-04T21:00:00Z", "2026-06-06T05:00:00Z",
                            result="void")],
            [_mk_raw_market("PB2", "2026-06-04T20:00:00Z", "2026-06-04T20:30:00Z")],
            [_mk_raw_market("PB3", "2026-06-04T19:00:00Z", "2026-06-04T19:30:00Z")],
            # Never reached: the cap is hit on the page above.
            [_mk_raw_market("DEEP", "2026-06-01T00:00:00Z", "2026-06-07T00:00:00Z")],
        ]
        kept, calls = self._walk_paged(monkeypatch, historical._fetch_archive_sequential,
                                       pages)
        assert kept == {"NEAR"}
        assert calls == 5

    def test_second_run_reuses_day_slices(self, tmp_path, monkeypatch):
        archive_markets, live_markets = self._fixture_markets()
        archive = _FakeArchive(archive_markets)
        live = _FakeLive(live_markets)
        out1 = self._run(monkeypatch, tmp_path, archive, live)
        cold_archive_calls, cold_live_calls = archive.calls, live.calls

        archive.calls = live.calls = 0
        out2 = self._run(monkeypatch, tmp_path, archive, live)
        assert {m["ticker"] for m in out2} == {m["ticker"] for m in out1}
        # Run 2 skips every stored day slice: archive pays only the synthesis
        # probe + the first-day check; live pays only the frontier window.
        assert archive.calls < cold_archive_calls
        assert live.calls < cold_live_calls
        assert (tmp_path / "cache" / "archive_days").exists()
        assert (tmp_path / "cache" / "live_days").exists()
        # BS-15: the fetch workers persist through _DayStreamWriter, so every
        # slice they wrote is in the streamed format — and run 2 proves those
        # files are what the reuse prescan accepts.
        for path in (tmp_path / "cache").glob("*_days/*.json.gz"):
            with gzip.open(path, "rt", encoding="utf-8") as fh:
                assert json.loads(fh.readline())["meta"]["format"] == "jsonl-v1"

    def test_interrupted_run_resumes_from_day_slices(self, tmp_path, monkeypatch):
        # Serialize the workers so the interruption point is deterministic:
        # synthesis probe (1 call) + top day slice (2 pages) complete, then
        # the next slice's first call dies.
        monkeypatch.setattr(historical, "SETTLED_FETCH_MAX_WORKERS", 1)
        archive_markets, live_markets = self._fixture_markets()

        # Baseline: how many archive pages a cold, uninterrupted run costs.
        cold_archive = _FakeArchive(archive_markets)
        self._run(monkeypatch, tmp_path / "cold", cold_archive, _FakeLive(live_markets))
        cold_calls = cold_archive.calls

        archive = _FakeArchive(archive_markets, fail_after=3)
        live = _FakeLive(live_markets)
        with pytest.raises(RuntimeError):
            self._run(monkeypatch, tmp_path / "warm", archive, live)
        saved_before_crash = list(
            (tmp_path / "warm" / "cache" / "archive_days").glob("*.json.gz"))
        assert saved_before_crash  # at least one completed slice persisted

        # Retry without the fault: completed slices are reused, result is whole.
        archive.fail_after = None
        archive.calls = 0
        out = self._run(monkeypatch, tmp_path / "warm", archive, live)
        expected = _expected_in_window(
            archive_markets, live_markets,
            self._ts(self.START + "T00:00:00+00:00"), self._ts(self.CUTOFF),
        )
        assert {m["ticker"] for m in out} == expected
        # The resumed run skips the slice(s) persisted before the crash, so it
        # refetches strictly fewer archive pages than the cold run did.
        assert archive.calls < cold_calls

    def test_opaque_cursor_falls_back_to_sequential(self, tmp_path, monkeypatch):
        # If the cursor format drifts, the synthesis probe must fail closed:
        # no day slicing, no synthesized jumps — just the original walk.
        archive_markets, live_markets = self._fixture_markets()
        archive = _FakeArchive(archive_markets, opaque_cursors=True)
        live = _FakeLive(live_markets)
        out = self._run(monkeypatch, tmp_path, archive, live)
        expected = _expected_in_window(
            archive_markets, live_markets,
            self._ts(self.START + "T00:00:00+00:00"), self._ts(self.CUTOFF),
        )
        assert {m["ticker"] for m in out} == expected
        # The sequential path must not fabricate day-slice files
        assert not (tmp_path / "cache" / "archive_days").exists()

    def test_cutoff_advance_invalidates_archive_slices(self, tmp_path, monkeypatch):
        # When Kalshi advances the archive cutoff, markets that settled in the
        # gap MIGRATE from the live endpoint into the archive (and stop being
        # served by the live endpoint — verified 2026-07-13). Day-slice files
        # stamped with the old cutoff would silently miss them, so they must
        # be refetched, not reused.
        from datetime import date
        archive_markets, live_markets = self._fixture_markets()
        archive = _FakeArchive(archive_markets)
        live = _FakeLive(live_markets)
        out1 = self._run(monkeypatch, tmp_path, archive, live)
        assert "L1" in {m["ticker"] for m in out1}  # served by live pre-advance

        # Advance the cutoff past 2026-06-11: L1/L2/L3 migrate to the archive.
        new_cutoff = "2026-06-12T00:00:00Z"
        migrated = _FakeArchive(archive_markets + live_markets)
        empty_live = _FakeLive([])
        _install_sharded_fakes(monkeypatch, tmp_path, migrated, new_cutoff)
        out2 = historical.fetch_all_settled_markets(
            MagicMock(), empty_live, start_date=date(2026, 6, 5), use_cache=False,
        )
        assert {m["ticker"] for m in out2} == _expected_in_window(
            archive_markets + live_markets, [],
            self._ts(self.START + "T00:00:00+00:00"), self._ts(new_cutoff),
        )
        # The migrated markets must come from the refetched archive slices
        assert {"L1", "L2", "L3"} <= {m["ticker"] for m in out2}

    def test_assembly_streams_slices_from_disk(self, tmp_path, monkeypatch):
        # Peak memory must not scale with the number of days fetched, so no
        # phase may retain slice records: every day — including ones fetched
        # moments earlier in this same run — is re-read from its file at
        # assembly. Verified by counting COMPLETE reads of each path through
        # _day_store_iter, the one reader every slice read goes through (the
        # prescan's _day_store_load included).
        archive_markets, live_markets = self._fixture_markets()
        real_iter = historical._day_store_iter
        reads: list[str] = []

        def counting_iter(path, expect_meta, keep=None):
            yield from real_iter(path, expect_meta, keep)
            reads.append(str(path))  # only reached by a read that completed

        monkeypatch.setattr(historical, "_day_store_iter", counting_iter)
        out = self._run(monkeypatch, tmp_path, _FakeArchive(archive_markets),
                        _FakeLive(live_markets))
        assert len(out) > 0  # sanity: the run actually produced records
        # Nothing iterated the returned corpus, so no read of the assembled
        # cache can be in the log; every completed read is a day slice.
        assert all("_days" in p for p in reads)

        # Cold run: the prescan found nothing on disk (no completed read), so
        # every completed read is an assembly read — and since SS-1 the
        # assembly walks its sources TWICE (count and collect event tickers,
        # then write the cache), each re-reading the slice from disk. Exactly
        # two reads per written slice: never zero (retained in memory) and
        # never more (read eagerly as well).
        written = {str(p) for p in
                   (tmp_path / "cache").glob("*_days/*.json.gz")}
        assert written, "expected day slices to have been persisted"
        assert set(reads) == written
        assert all(reads.count(p) == 2 for p in written)
        assert len(reads) == 2 * len(written)

    def test_prefilter_assembly_equals_postfilter(self, tmp_path, monkeypatch):
        # The result-neutrality proof for pushing the backtester's eligibility
        # filter into the fetch: filtering DURING assembly must produce exactly
        # what filtering the unfiltered result afterwards would — same records,
        # same order. run_backtest still applies the predicate itself, so this
        # equality is what makes the optimization invisible to backtest output.
        from datetime import date

        archive_markets, live_markets = self._fixture_markets()

        def pred(m):
            # Discriminating on purpose: keeps a mix of archive-day (window
            # and pre-start) and live records so every code path is
            # exercised, not just one.
            return not m["ticker"].endswith("1")

        _install_sharded_fakes(monkeypatch, tmp_path / "full",
                               _FakeArchive(archive_markets), self.CUTOFF)
        out_full = historical.fetch_all_settled_markets(
            MagicMock(), _FakeLive(live_markets),
            start_date=date(2026, 6, 5), use_cache=False,
        )

        _install_sharded_fakes(monkeypatch, tmp_path / "pref",
                               _FakeArchive(archive_markets), self.CUTOFF)
        out_pref = historical.fetch_all_settled_markets(
            MagicMock(), _FakeLive(live_markets),
            start_date=date(2026, 6, 5), use_cache=False,
            prefilter=pred, prefilter_tag="testpred",
        )

        assert list(out_pref) == [m for m in out_full if pred(m)]
        # Sanity: the predicate actually removed something, and kept something.
        assert 0 < len(out_pref) < len(out_full)
        _assert_counts_cover_the_prefilter(out_full, out_pref)

        # The day-slice FILES must stay complete — they are shared across start
        # dates and other callers, so filtering them would corrupt the cache.
        slices = sorted((tmp_path / "pref" / "cache" / "archive_days").glob("*.json.gz"))
        assert slices
        stored = set()
        for path in slices:
            stored |= {m["ticker"] for m in _read_slice_file(path)}
        dropped = {m["ticker"] for m in out_full if not pred(m)}
        assert dropped & stored, "filtered-out records must still be on disk"

    def test_prefiltered_cache_filename_and_isolation(self, tmp_path, monkeypatch):
        # A prefiltered result is a strict subset, so it must never be served
        # to an unfiltered caller (or to one using different filter semantics).
        from datetime import date

        archive_markets, live_markets = self._fixture_markets()

        def pred(m):
            return not m["ticker"].endswith("1")

        archive = _FakeArchive(archive_markets)
        _install_sharded_fakes(monkeypatch, tmp_path, archive, self.CUTOFF)
        out1 = historical.fetch_all_settled_markets(
            MagicMock(), _FakeLive(live_markets), start_date=date(2026, 6, 5),
            use_cache=False, prefilter=pred, prefilter_tag="testpred",
        )
        cache_dir = tmp_path / "cache"
        assert (cache_dir / "settled_markets_2026-06-05_testpred_nomve.jsonl.gz").exists()
        assert not (cache_dir / "settled_markets_2026-06-05_nomve.jsonl.gz").exists()
        # SS-1: new runs never write the legacy single-document format.
        assert not list(cache_dir.glob("settled_markets_*.json"))

        # Second prefiltered run hits the tagged cache: zero API calls.
        archive.calls = 0
        out2 = historical.fetch_all_settled_markets(
            MagicMock(), _FakeLive(live_markets), start_date=date(2026, 6, 5),
            use_cache=True, prefilter=pred, prefilter_tag="testpred",
        )
        assert list(out2) == list(out1)
        assert archive.calls == 0

        # An unfiltered caller must NOT read the prefiltered cache.
        out_full = historical.fetch_all_settled_markets(
            MagicMock(), _FakeLive(live_markets), start_date=date(2026, 6, 5),
            use_cache=True,
        )
        assert len(out_full) > len(out1)

        # The tag is what keys the cache, so it can't be omitted.
        with pytest.raises(ValueError):
            historical.fetch_all_settled_markets(
                MagicMock(), _FakeLive(live_markets), start_date=date(2026, 6, 5),
                use_cache=False, prefilter=pred,
            )
        with pytest.raises(ValueError):
            historical.fetch_all_settled_markets(
                MagicMock(), _FakeLive(live_markets), start_date=date(2026, 6, 5),
                use_cache=False, prefilter_tag="testpred",
            )

    def test_mve_included_keeps_the_legacy_unmarked_cache_filename(self, tmp_path,
                                                                   monkeypatch):
        # DR-57, backward-compatibility half: the assembled caches built while
        # combos were read (there is a multi-GB one) were built with MVE
        # included, so the INCLUDE_MVE_MARKETS=True filename must stay
        # byte-identical to the pre-DR-57 name. If this ever changes, every
        # such cache is silently orphaned and a run that turns combos back on
        # re-pays a multi-hour fetch.
        # This one deliberately passes both BEFORE and AFTER the DR-57 fix — it
        # pins the unchanged half. The two that fail pre-fix (i.e. the DR-57
        # regression tests proper) are test_mve_flag_separates_assembled_cache_
        # filenames and test_cache_written_under_one_mve_setting_is_not_served_
        # to_the_other; don't delete this one as redundant with them.
        from datetime import date

        archive_markets, live_markets = self._fixture_markets()
        monkeypatch.setattr(historical, "INCLUDE_MVE_MARKETS", True)
        _install_sharded_fakes(monkeypatch, tmp_path,
                               _FakeArchive(archive_markets), self.CUTOFF)
        historical.fetch_all_settled_markets(
            MagicMock(), _FakeLive(live_markets), start_date=date(2026, 6, 5),
            use_cache=False,
        )
        cache_dir = tmp_path / "cache"
        # SS-1 changed the EXTENSION (the streamed .jsonl.gz format), not the
        # stem this test pins: the default True case is still unmarked, and a
        # legacy .json of that same stem is still what a hit falls back to.
        assert (cache_dir / "settled_markets_2026-06-05.jsonl.gz").exists()
        assert not (cache_dir / "settled_markets_2026-06-05_nomve.jsonl.gz").exists()

    def test_mve_flag_separates_assembled_cache_filenames(self, tmp_path, monkeypatch):
        # DR-57: the flag changes WHAT IS FETCHED (mve_filter="exclude" on the
        # archive query and on every live page), so the two settings must never
        # share a cache file — and the marker must compose with prefilter_tag,
        # which keys the same file on a different axis.
        from datetime import date

        archive_markets, live_markets = self._fixture_markets()

        def pred(m):
            return not m["ticker"].endswith("1")

        for flag, sub in ((True, "on"), (False, "off")):
            monkeypatch.setattr(historical, "INCLUDE_MVE_MARKETS", flag)
            _install_sharded_fakes(monkeypatch, tmp_path / sub,
                                   _FakeArchive(archive_markets), self.CUTOFF)
            historical.fetch_all_settled_markets(
                MagicMock(), _FakeLive(live_markets), start_date=date(2026, 6, 5),
                use_cache=False, prefilter=pred, prefilter_tag="testpred",
            )

        on_files = {p.name for p in (tmp_path / "on" / "cache").glob("settled_markets_*")}
        off_files = {p.name for p in (tmp_path / "off" / "cache").glob("settled_markets_*")}
        assert on_files == {"settled_markets_2026-06-05_testpred.jsonl.gz"}
        assert off_files == {"settled_markets_2026-06-05_testpred_nomve.jsonl.gz"}
        assert on_files.isdisjoint(off_files)

    def test_cache_written_under_one_mve_setting_is_not_served_to_the_other(
            self, tmp_path, monkeypatch):
        # The real-money-adjacent half of DR-57: before the marker existed, an
        # INCLUDE_MVE_MARKETS=False run loaded the MVE-INCLUSIVE assembly and
        # analysed an almost entirely MVE corpus while believing it had
        # excluded them — with nothing abnormal in the output to show for it.
        from datetime import date

        archive_markets, live_markets = self._fixture_markets()
        archive = _FakeArchive(archive_markets)

        monkeypatch.setattr(historical, "INCLUDE_MVE_MARKETS", True)
        _install_sharded_fakes(monkeypatch, tmp_path, archive, self.CUTOFF)
        historical.fetch_all_settled_markets(
            MagicMock(), _FakeLive(live_markets), start_date=date(2026, 6, 5),
            use_cache=False,
        )

        # Same flag, use_cache=True: the assembled cache is served, zero calls.
        archive.calls = 0
        historical.fetch_all_settled_markets(
            MagicMock(), _FakeLive(live_markets), start_date=date(2026, 6, 5),
            use_cache=True,
        )
        assert archive.calls == 0

        # Flipping the flag must MISS that cache and refetch.
        monkeypatch.setattr(historical, "INCLUDE_MVE_MARKETS", False)
        archive.calls = 0
        historical.fetch_all_settled_markets(
            MagicMock(), _FakeLive(live_markets), start_date=date(2026, 6, 5),
            use_cache=True,
        )
        assert archive.calls > 0
        cache_dir = tmp_path / "cache"
        assert (cache_dir / "settled_markets_2026-06-05.jsonl.gz").exists()
        assert (cache_dir / "settled_markets_2026-06-05_nomve.jsonl.gz").exists()

    def test_probe_exception_falls_back_to_sequential(self, tmp_path, monkeypatch, caplog):
        # The cursor-synthesis probe issues a real request, so it can fail for
        # reasons unrelated to cursor format. Such a failure used to escape the
        # phase and kill the run with no warning; it must degrade to the
        # sequential walk exactly like a format mismatch does.
        archive_markets, live_markets = self._fixture_markets()

        def exploding_probe(*_a, **_k):
            raise RuntimeError("probe blew up")

        monkeypatch.setattr(historical, "_archive_cursor_synthesis_ok", exploding_probe)
        with caplog.at_level(logging.WARNING):
            out = self._run(monkeypatch, tmp_path, _FakeArchive(archive_markets),
                            _FakeLive(live_markets))

        assert {m["ticker"] for m in out} == _expected_in_window(
            archive_markets, live_markets,
            self._ts(self.START + "T00:00:00+00:00"), self._ts(self.CUTOFF),
        )
        assert any("probe blew up" in r.getMessage() for r in caplog.records)
        # Fail closed: the sequential path must not fabricate day-slice files.
        assert not (tmp_path / "cache" / "archive_days").exists()

    def test_worker_failure_cancels_queued_days(self, tmp_path, monkeypatch):
        # A failing worker must abandon the remaining queued days instead of
        # letting the executor drain them (hundreds of days = hours) before the
        # fallback is reached.
        recorded: list[dict] = []
        real_pool_cls = historical.ThreadPoolExecutor

        class RecordingPool(real_pool_cls):
            def shutdown(self, wait=True, *, cancel_futures=False):
                recorded.append({"wait": wait, "cancel_futures": cancel_futures})
                return super().shutdown(wait=wait, cancel_futures=cancel_futures)

        monkeypatch.setattr(historical, "ThreadPoolExecutor", RecordingPool)
        monkeypatch.setattr(historical, "SETTLED_FETCH_MAX_WORKERS", 1)
        archive_markets, live_markets = self._fixture_markets()

        # Fail the first day worker, the way a server that ignores a
        # synthesized cursor would. Patched at the worker seam so the
        # sequential fallback (which pages normally) still works.
        def failing_worker(*_a, **_k):
            raise historical._ShardedFetchUnsupported("synthesized cursor rejected")

        monkeypatch.setattr(historical, "_fetch_and_store_archive_day", failing_worker)
        out = self._run(monkeypatch, tmp_path, _FakeArchive(archive_markets),
                        _FakeLive(live_markets))

        # The pool was torn down with cancel_futures, not drained.
        assert any(c["cancel_futures"] and not c["wait"] for c in recorded), recorded
        # And the fallback still produced the correct, complete result.
        assert {m["ticker"] for m in out} == _expected_in_window(
            archive_markets, live_markets,
            self._ts(self.START + "T00:00:00+00:00"), self._ts(self.CUTOFF),
        )

    def test_slice_progress_reports_position_and_eta(self, tmp_path, monkeypatch, caplog):
        # Each completed slice logs N/M plus a rate and ETA, so a multi-hour
        # fetch reports how far along it actually is. This fixture completes
        # its handful of slices essentially instantly, so the observed rate
        # is always comfortably above the 0.1 slices/min cutoff — the
        # "fast" branch, rendered as slices/min. See
        # test_slow_slice_progress_reports_slices_per_hour for the other branch.
        archive_markets, live_markets = self._fixture_markets()
        with caplog.at_level(logging.INFO):
            self._run(monkeypatch, tmp_path, _FakeArchive(archive_markets),
                      _FakeLive(live_markets))
        slice_lines = [r.getMessage() for r in caplog.records
                       if "Archive day slices:" in r.getMessage() and "complete" in r.getMessage()]
        assert slice_lines
        assert all("ETA" in line and "slices/min" in line for line in slice_lines)
        assert all("slices/hour" not in line for line in slice_lines)
        # Counter runs 1..N over the days actually fetched, never exceeding N.
        total = len(slice_lines)
        assert slice_lines[-1].split("complete")[0].strip().endswith(f"{total}/{total}")

    def test_slow_slice_progress_reports_slices_per_hour(self, monkeypatch, caplog):
        # BS-27: at rate < 0.1 slices/min, "%.1f slices/min" rounds to "0.0"
        # beside a perfectly finite ETA — reads as broken math, not "just
        # slow". Below that threshold the rate must render as slices/hour
        # instead; "0.0 slices/min" must never appear. Call the logger
        # directly with a huge elapsed time so the rate is controlled exactly,
        # rather than relying on real wall-clock slowness in a test.
        started = 0.0
        monkeypatch.setattr(historical.time, "monotonic", lambda: 100_000.0)
        with caplog.at_level(logging.INFO):
            historical._log_slice_progress("Archive day slices", 1, 1000, 0, 5, started)
        lines = [r.getMessage() for r in caplog.records
                 if "Archive day slices:" in r.getMessage() and "complete" in r.getMessage()]
        assert lines
        assert "slices/hour" in lines[0]
        assert "0.0 slices/min" not in lines[0]
        assert "ETA" in lines[0]

    def test_live_ignoring_max_settled_ts_falls_back(self, tmp_path, monkeypatch):
        # If the live endpoint stops honoring max_settled_ts, every window
        # would silently re-walk the whole range; the first window detects it
        # and the phase degrades to the original single sequential sweep.
        archive_markets, live_markets = self._fixture_markets()
        archive = _FakeArchive(archive_markets)
        live = _FakeLive(live_markets, ignore_max=True)
        out = self._run(monkeypatch, tmp_path, archive, live)
        expected = _expected_in_window(
            archive_markets, live_markets,
            self._ts(self.START + "T00:00:00+00:00"), self._ts(self.CUTOFF),
        )
        assert {m["ticker"] for m in out} == expected


class TestArchiveCursorCodec:
    def test_roundtrip(self):
        cursor = historical._encode_archive_cursor(
            1778713796, 165186000, "KXMVECROSSCATEGORY-S2026AED5FC84CB7-70D7C8ECAC6",
        )
        assert historical._decode_archive_cursor(cursor) == (
            1778713796, 165186000, "KXMVECROSSCATEGORY-S2026AED5FC84CB7-70D7C8ECAC6",
        )

    def test_known_bytes(self):
        # Hand-computed protobuf: field 1 = Timestamp{seconds=1} (2-byte nested
        # message 08 01), field 2 = "A" → 0a 02 08 01 12 01 41 → base64url
        # "CgIIARIBQQ" (padding stripped).
        assert historical._encode_archive_cursor(1, 0, "A") == "CgIIARIBQQ"

    def test_zero_nanos_omitted(self):
        # Synthesized boundary cursors carry nanos=0, which protobuf encoders
        # omit; the decoder must default it back to 0.
        cursor = historical._encode_archive_cursor(1_750_000_000, 0, "TICK")
        assert historical._decode_archive_cursor(cursor) == (1_750_000_000, 0, "TICK")

    def test_garbage_cursor_returns_none(self):
        assert historical._decode_archive_cursor("!!not-base64!!") is None

    def test_negative_varint_raises_instead_of_hanging(self):
        # Python's arithmetic right shift never carries a negative value to 0,
        # so without the guard a negative input (e.g. a pre-1970 timestamp)
        # would spin the encoding loop forever inside a fetch worker.
        with pytest.raises(ValueError):
            historical._pb_varint(-1)
        with pytest.raises(ValueError):
            historical._encode_archive_cursor(-100, 0, "T")

    def test_iso_epoch_parts_microsecond_to_nanos(self):
        seconds, nanos = historical._iso_epoch_parts("2026-05-13T23:09:56.165186Z")
        assert nanos == 165186000
        from datetime import UTC, datetime
        assert seconds == int(datetime(2026, 5, 13, 23, 9, 56, tzinfo=UTC).timestamp())


class TestProgressLabels:
    """The sharded and sequential paths emit the same progress-line SHAPE, so
    their labels are the only thing telling them apart in a log. When the
    labels were identical, a live run on the sharded path was misdiagnosed as
    having fallen back to the sequential walk."""

    def test_fetch_progress_logs_its_label_every_100_pages(self, caplog):
        progress = historical._FetchProgress("Historical archive [sharded]")
        with caplog.at_level(logging.INFO):
            for _ in range(100):
                progress.tick(2)
        messages = [r.getMessage() for r in caplog.records]
        assert messages == [
            "Historical archive [sharded]: 100 pages scanned, 200 markets kept so far"
        ]

    def test_sharded_and_sequential_labels_differ(self):
        # Guards against a future edit re-converging the two labels.
        import inspect

        source = inspect.getsource(historical)
        assert 'Historical archive [sharded]' in source
        assert 'Historical archive [sequential]' in source
        assert 'Live settled sweep [windowed]' in source
        assert 'Live settled sweep [sequential]' in source
        # No un-suffixed variant left behind.
        assert '"Historical archive: %d pages' not in source
        assert '"Live settled sweep: %d pages' not in source


class TestFormatDuration:
    def test_renders_compact_units(self):
        assert historical._format_duration(0) == "0s"
        assert historical._format_duration(45.4) == "45s"
        assert historical._format_duration(90) == "1m30s"
        assert historical._format_duration(3600) == "1h00m"
        assert historical._format_duration(13_260) == "3h41m"

    def test_negative_clamps_to_zero(self):
        assert historical._format_duration(-5) == "0s"


class TestDayStore:
    def test_meta_mismatch_rejects_file(self, tmp_path):
        path = tmp_path / "2026-06-09.json.gz"
        meta = {"kind": "archive_created_day", "cutoff_ts": 100,
                "include_mve": True, "complete": True}
        historical._day_store_save(path, meta, [{"ticker": "T1"}])
        assert historical._day_store_load(path, meta) == [{"ticker": "T1"}]
        # Any drifted expectation (advanced cutoff, flipped MVE flag) → refetch
        assert historical._day_store_load(path, {**meta, "cutoff_ts": 200}) is None
        assert historical._day_store_load(path, {**meta, "include_mve": False}) is None

    def test_missing_or_corrupt_file(self, tmp_path):
        path = tmp_path / "2026-06-09.json.gz"
        assert historical._day_store_load(path, {}) is None
        path.write_bytes(b"not gzip")
        assert historical._day_store_load(path, {}) is None

    def test_day_store_roundtrip_interoperates_with_stdlib_json(self, tmp_path):
        # The store may be written by orjson (optional `perf` extra) or the
        # stdlib. Both must produce files the other can read, or installing /
        # removing orjson would silently invalidate every cached day slice.
        meta = {"kind": "archive_created_day", "cutoff_ts": 100,
                "include_mve": True, "complete": True}
        markets = [{"ticker": "T1", "result": "yes", "settlement_ts": "2026-06-09T00:00:00Z"},
                   {"ticker": "T2", "result": "no", "open_time": None}]

        # Whatever _day_store_save used, plain stdlib json must read it back.
        written = tmp_path / "written.json.gz"
        historical._day_store_save(written, meta, markets)
        with gzip.open(written, "rt", encoding="utf-8") as fh:
            assert json.load(fh) == {"meta": meta, "markets": markets}

        # And a slice hand-written by the stdlib must load through the shim —
        # this is the contract that keeps pre-existing caches on disk usable.
        legacy = tmp_path / "legacy.json.gz"
        with gzip.open(legacy, "wt", encoding="utf-8") as fh:
            json.dump({"meta": meta, "markets": markets}, fh)
        assert historical._day_store_load(legacy, meta) == markets


class TestPruneStaleLiveDays:
    """BS-32: once Kalshi advances the archive cutoff, every day that now
    lies entirely before it is served (and cached) exclusively via
    archive_days/ from then on — the old live_days/ slice for that day is
    never read again by any future run and must be pruned."""

    def _day_ts(self, iso_date: str) -> int:
        d = date.fromisoformat(iso_date)
        return int(datetime(d.year, d.month, d.day, tzinfo=UTC).timestamp())

    def _write_fake_slice(self, day_lo: int) -> Path:
        path = historical._day_store_path("live_days", day_lo)
        meta = {"kind": "live_settled_day", "cutoff_ts": 0,
                "include_mve": True, "complete": True}
        historical._day_store_save(path, meta, [{"ticker": "T1"}])
        return path

    def test_prunes_only_fully_pre_cutoff_days(self, tmp_path, monkeypatch, caplog):
        monkeypatch.setattr(historical, "CACHE_DIR", tmp_path)
        # Cutoff at noon on the 15th: the 14th is entirely archive-covered,
        # the 15th itself still has an afternoon that's live-only, the 16th
        # is entirely still live.
        cutoff_ts = self._day_ts("2026-08-15") + 12 * 3600

        pre_cutoff = self._write_fake_slice(self._day_ts("2026-08-14"))
        straddling = self._write_fake_slice(self._day_ts("2026-08-15"))
        post_cutoff = self._write_fake_slice(self._day_ts("2026-08-16"))

        with caplog.at_level(logging.INFO):
            pruned = historical._prune_stale_live_days(cutoff_ts)

        assert pruned == 1
        assert not pre_cutoff.exists()
        assert straddling.exists()
        assert post_cutoff.exists()
        assert any("Pruned 1 stale pre-cutoff live day slice" in r.getMessage()
                   for r in caplog.records)

    def test_missing_live_days_dir_is_a_noop(self, tmp_path, monkeypatch, caplog):
        # Fresh cache dir, or nothing fetched into live_days/ yet.
        monkeypatch.setattr(historical, "CACHE_DIR", tmp_path)
        with caplog.at_level(logging.INFO):
            pruned = historical._prune_stale_live_days(cutoff_ts=99_999_999_999)
        assert pruned == 0
        assert not any("Pruned" in r.getMessage() for r in caplog.records)

    def test_no_stale_days_logs_nothing(self, tmp_path, monkeypatch, caplog):
        monkeypatch.setattr(historical, "CACHE_DIR", tmp_path)
        cutoff_ts = self._day_ts("2026-08-15")
        kept = self._write_fake_slice(self._day_ts("2026-08-16"))

        with caplog.at_level(logging.INFO):
            pruned = historical._prune_stale_live_days(cutoff_ts)

        assert pruned == 0
        assert kept.exists()
        assert not any("Pruned" in r.getMessage() for r in caplog.records)

    def test_unlink_failure_is_logged_and_does_not_raise(self, tmp_path, monkeypatch, caplog):
        monkeypatch.setattr(historical, "CACHE_DIR", tmp_path)
        cutoff_ts = self._day_ts("2026-08-20")
        stale = self._write_fake_slice(self._day_ts("2026-08-14"))

        real_unlink = Path.unlink

        def failing_unlink(self, *a, **k):
            if self == stale:
                raise OSError("permission denied")
            return real_unlink(self, *a, **k)

        monkeypatch.setattr(Path, "unlink", failing_unlink)

        with caplog.at_level(logging.WARNING):
            pruned = historical._prune_stale_live_days(cutoff_ts)

        assert pruned == 0
        assert stale.exists()
        assert any("Failed to prune stale live-day slice" in r.getMessage()
                   for r in caplog.records)


class TestDayStreamWriter:
    """BS-15: day slices are streamed out in chunks so no fetch worker ever
    holds a whole UTC day (millions of records at 2026-08 volumes) in memory.

    The streamed "jsonl-v1" format and the legacy single-document format must
    both stay readable — hundreds of MB of legacy slices already sit in
    backtest_cache/ and refetching them costs hours.
    """

    META = {"kind": "archive_created_day", "cutoff_ts": 100,
            "include_mve": True, "complete": True}

    @staticmethod
    def _markets(n: int) -> list[dict]:
        return [{"ticker": f"T{i}", "result": "yes", "open_time": None} for i in range(n)]

    def test_jsonl_roundtrip_preserves_order(self, tmp_path):
        # Record order IS the contract: the server returns each window
        # newest-first and the caller's ticker dedup is first-wins, so a
        # reordering writer would silently change which duplicate survives.
        path = tmp_path / "2026-06-09.json.gz"
        markets = self._markets(5)
        with historical._DayStreamWriter(path, self.META) as writer:
            writer.write_records(markets[:2])
            writer.write_records(markets[2:])
            assert writer.commit() == 5
        assert historical._day_store_load(path, self.META) == markets
        # Line framing is real JSONL, not an implementation detail of ours
        assert _read_slice_file(path) == markets

    def test_jsonl_meta_carries_format_tag(self, tmp_path):
        path = tmp_path / "2026-06-09.json.gz"
        with historical._DayStreamWriter(path, self.META) as writer:
            writer.commit()
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            head = json.loads(fh.readline())
        assert head["meta"]["format"] == "jsonl-v1"
        # The tag rides along inside meta, so identity gating is unaffected
        assert all(head["meta"][k] == v for k, v in self.META.items())

    def test_empty_day_is_meta_only_and_loads_as_zero_records(self, tmp_path):
        # Routing edge: a meta-only file whole-parses as a perfectly good JSON
        # dict, so routing on "did json.loads succeed" would call this legacy
        # and report no markets key. It must route on CONTENT and load as [].
        path = tmp_path / "2026-06-07.json.gz"
        with historical._DayStreamWriter(path, self.META) as writer:
            writer.commit()
        assert historical._day_store_load(path, self.META) == []
        # ...and specifically not None, which would mean "refetch this day"
        assert historical._day_store_load(path, self.META) is not None

    def test_legacy_dict_slice_still_loads(self, tmp_path):
        # Written the way every pre-BS-15 slice on disk was written.
        path = tmp_path / "legacy.json.gz"
        markets = self._markets(3)
        with gzip.open(path, "wt", encoding="utf-8") as fh:
            json.dump({"meta": self.META, "markets": markets}, fh)
        assert historical._day_store_load(path, self.META) == markets
        # Legacy empty day too — the other empty-file routing case
        empty = tmp_path / "legacy_empty.json.gz"
        with gzip.open(empty, "wt", encoding="utf-8") as fh:
            json.dump({"meta": self.META, "markets": []}, fh)
        assert historical._day_store_load(empty, self.META) == []

    def test_meta_mismatch_rejects_both_formats(self, tmp_path):
        drifted = {**self.META, "cutoff_ts": 200}
        jsonl = tmp_path / "jsonl.json.gz"
        with historical._DayStreamWriter(jsonl, self.META) as writer:
            writer.write_records(self._markets(2))
            writer.commit()
        legacy = tmp_path / "legacy.json.gz"
        historical._day_store_save(legacy, self.META, self._markets(2))

        assert historical._day_store_load(jsonl, drifted) is None
        assert historical._day_store_load(legacy, drifted) is None
        # Sanity: both load fine under the matching expectation
        assert historical._day_store_load(jsonl, self.META)
        assert historical._day_store_load(legacy, self.META)

    def test_abort_leaves_no_visible_file(self, tmp_path):
        # The atomicity contract: an interrupted worker must not publish a
        # partial slice that a later run would trust as complete.
        path = tmp_path / "2026-06-09.json.gz"
        with pytest.raises(RuntimeError):
            with historical._DayStreamWriter(path, self.META) as writer:
                writer.write_records(self._markets(2))
                raise RuntimeError("worker died mid-day")
        assert not path.exists()
        assert not list(tmp_path.glob("*.tmp"))
        assert historical._day_store_load(path, self.META) is None

    def test_truncated_jsonl_is_a_whole_slice_miss(self, tmp_path):
        # A slice cut mid-record must fail entirely (→ refetch), never return
        # the records that happened to survive.
        path = tmp_path / "2026-06-09.json.gz"
        with historical._DayStreamWriter(path, self.META) as writer:
            writer.write_records(self._markets(4))
            writer.commit()
        with gzip.open(path, "rb") as fh:
            raw = fh.read()
        cut = raw[: raw.rindex(b"\n", 0, len(raw) - 1) + 25]  # mid-line
        with gzip.open(path, "wb") as fh:
            fh.write(cut)
        assert historical._day_store_load(path, self.META) is None

    def test_keep_predicate_filters_during_load(self, tmp_path):
        # Pushed down so a multi-million-record day is never materialized just
        # to be filtered afterwards; must equal filtering the full list.
        path = tmp_path / "2026-06-09.json.gz"
        markets = self._markets(6)
        with historical._DayStreamWriter(path, self.META) as writer:
            writer.write_records(markets)
            writer.commit()

        def keep(m):
            return m["ticker"] in ("T1", "T4")

        assert historical._day_store_load(path, self.META, keep) == [
            m for m in markets if keep(m)
        ]
        # The same equality must hold for legacy slices
        legacy = tmp_path / "legacy.json.gz"
        historical._day_store_save(legacy, self.META, markets)
        assert historical._day_store_load(legacy, self.META, keep) == [
            m for m in markets if keep(m)
        ]
        # _discard_all is the prescan's "parse but retain nothing" probe
        assert historical._day_store_load(path, self.META, historical._discard_all) == []

    def test_worker_chunks_a_large_day(self, tmp_path, monkeypatch):
        # The point of BS-15: the worker's buffer is bounded by the chunk size,
        # not by how big the day is. Verified through the real worker with a
        # small chunk — emit must fire repeatedly, never once at the end.
        from datetime import UTC, datetime

        monkeypatch.setattr(historical, "SETTLED_FETCH_CHUNK_RECORDS", 3)
        monkeypatch.setattr(historical, "CACHE_DIR", tmp_path)

        day_lo = int(datetime(2026, 6, 9, tzinfo=UTC).timestamp())
        page_size = 2
        pages = [
            {"markets": [_mk_raw_market(f"T{i}", "2026-06-09T12:00:00Z",
                                        "2026-06-09T13:00:00Z")
                         for i in range(p * page_size, (p + 1) * page_size)],
             "cursor": "next"}
            for p in range(5)
        ]
        pages.append({"markets": [], "cursor": None})
        calls = iter(pages)
        monkeypatch.setattr(historical, "_historical_get",
                            lambda *a, **k: next(calls))

        batches: list[int] = []
        real_write = historical._DayStreamWriter.write_records

        def spy_write(self, batch):
            batches.append(len(batch))
            real_write(self, batch)

        monkeypatch.setattr(historical._DayStreamWriter, "write_records", spy_write)

        count = historical._fetch_and_store_archive_day(
            MagicMock(), day_lo, {"limit": 1000},
            historical._FetchProgress("test"), self.META,
        )

        assert count == 10
        # More than one flush, and no buffer grew past the chunk size plus the
        # page in flight (flushes land on page boundaries, so that — not the
        # size of the day — is the worker's memory bound).
        assert len(batches) > 1
        assert max(batches) <= 3 + page_size
        assert sum(batches) == 10
        # The published slice is complete and in fetch order
        path = historical._day_store_path("archive_days", day_lo)
        loaded = historical._day_store_load(path, self.META)
        assert [m["ticker"] for m in loaded] == [f"T{i}" for i in range(10)]

    def test_no_emit_returns_the_list_unchanged(self, tmp_path, monkeypatch):
        # Direct callers rely on the list-returning behavior — chunking must be
        # strictly opt-in. (No production path passes None since SS-1: the
        # frontier day streams through a keep-filtering sink, see
        # TestFrontierStreamsThroughKeep; the sequential fallbacks never call
        # this function.)
        pages = [
            {"markets": [_mk_raw_market("F1", "2026-06-12T01:00:00Z",
                                        "2026-06-12T02:00:00Z")],
             "cursor": None},
        ]
        calls = iter(pages)
        monkeypatch.setattr(
            historical, "api_call_with_retry",
            lambda fn, *a, **k: next(calls),
        )
        out = historical._fetch_live_window(
            MagicMock(), 0, None, historical._FetchProgress("test"),
        )
        assert isinstance(out, list)
        assert [m["ticker"] for m in out] == ["F1"]


class TestExtendKept:
    """The frontier's emit-sink body (SS-1): append only keep-passing records,
    in batch order, and never the batch list itself."""

    @staticmethod
    def _keep(m):
        return m["ticker"] != "B"

    def test_rejected_records_are_never_appended_and_order_holds(self):
        dest: list[dict] = []
        historical._extend_kept(dest, self._keep, [{"ticker": "A"}, {"ticker": "B"}])
        historical._extend_kept(dest, self._keep, [{"ticker": "C"}, {"ticker": "B"},
                                                   {"ticker": "D"}])
        assert [m["ticker"] for m in dest] == ["A", "C", "D"]

    def test_keep_none_appends_every_record_in_order(self):
        dest: list[dict] = [{"ticker": "X"}]
        batch = [{"ticker": "B"}, {"ticker": "A"}]
        historical._extend_kept(dest, None, batch)
        assert [m["ticker"] for m in dest] == ["X", "B", "A"]
        # The records are appended, not the batch list: the window drops its
        # buffer after each emit, and dest must not keep that list alive.
        assert all(m is not batch for m in dest)

    def test_the_same_record_objects_are_kept(self):
        # A filter, not a copy: downstream (title patching, first-wins dedup)
        # sees exactly the dicts the window produced.
        rec = {"ticker": "A"}
        dest: list[dict] = []
        historical._extend_kept(dest, self._keep, [rec])
        assert dest[0] is rec


class TestFrontierStreamsThroughKeep:
    """SS-1: the frontier (current UTC, never-persisted) day used to be held
    UNFILTERED in memory and filtered only after the whole pool drained — at
    real volumes a partial day of millions of records, for any window length.
    It now streams through _fetch_live_window's emit contract into a sink that
    keeps only `keep`-passing records as each batch lands. Membership and
    order must be exactly what the old post-hoc filter produced; only the peak
    changes."""

    NOW = "2026-09-24T12:00:00+00:00"
    TODAY = "2026-09-24T00:00:00+00:00"

    @staticmethod
    def _ts(iso):
        return int(datetime.fromisoformat(iso).timestamp())

    @staticmethod
    def _keep(m):
        # Discriminating on purpose: rejects roughly a third of every day's
        # records, on every page boundary pattern the fixtures produce.
        return not m["ticker"].endswith(("0", "3", "6", "9"))

    @staticmethod
    def _frontier_markets(n=11):
        # Settled across the frontier day before NOW, newest-first on the wire
        # (the fake sorts by settlement DESC), never on a midnight boundary.
        return [
            _mk_raw_market(f"F{i:02d}", "2026-09-23T00:00:00Z",
                           f"2026-09-24T{i + 1:02d}:00:00Z")
            for i in range(n)
        ]

    def _oracle(self, markets, keep):
        """The OLD frontier expression, literally: fetch the whole window as a
        list (emit=None), then filter it afterwards."""
        frontier = historical._fetch_live_window(
            _FakeLive(markets, page_size=2), self._ts(self.TODAY), None,
            historical._FetchProgress("oracle"),
        )
        assert isinstance(frontier, list)
        if keep is not None:
            frontier = [m for m in frontier if keep(m)]
        return frontier

    def test_frontier_equals_the_old_post_hoc_filter(self, tmp_path, monkeypatch):
        # Small chunks so the frontier is emitted as SEVERAL batches — a sink
        # that reordered or dropped a batch boundary would show up here.
        monkeypatch.setattr(historical, "CACHE_DIR", tmp_path)
        monkeypatch.setattr(historical, "SETTLED_FETCH_CHUNK_RECORDS", 3)
        markets = self._frontier_markets()
        expected = self._oracle(markets, self._keep)

        # live_min_ts inside today => no past days, so the result IS the frontier.
        out = list(historical._fetch_live_phase(
            _FakeLive(markets, page_size=2), self._ts(self.TODAY) + 60,
            self._ts(self.NOW), self._keep,
        ))
        assert out == expected
        assert [m["ticker"] for m in out] == [m["ticker"] for m in expected]
        # Sanity: the predicate removed something and kept something.
        assert 0 < len(out) < len(markets)

    def test_keep_none_keeps_every_frontier_record(self, tmp_path, monkeypatch):
        monkeypatch.setattr(historical, "CACHE_DIR", tmp_path)
        monkeypatch.setattr(historical, "SETTLED_FETCH_CHUNK_RECORDS", 3)
        markets = self._frontier_markets()
        out = list(historical._fetch_live_phase(
            _FakeLive(markets, page_size=2), self._ts(self.TODAY) + 60,
            self._ts(self.NOW), None,
        ))
        assert out == self._oracle(markets, None)
        assert len(out) == len(markets)

    def test_whole_phase_filters_only_the_frontier_and_counts_its_rejections(
            self, tmp_path, monkeypatch):
        # With past days on disk as well: frontier first, then past days
        # newest-first. Only the frontier is filtered by the phase (its records
        # would otherwise be spooled); the past days come back UNFILTERED since
        # M9, because the assembly applies the same predicate to them and
        # counts what it rejects — so filtering the phase's output still
        # equals filtering the unfiltered phase, and the tally holds exactly
        # the frontier's rejections, the only ones the assembly never sees.
        monkeypatch.setattr(historical, "SETTLED_FETCH_CHUNK_RECORDS", 3)
        past = [
            _mk_raw_market(f"P{d}{i}", "2026-09-21T00:00:00Z",
                           f"2026-09-2{d}T{i + 1:02d}:00:00Z")
            for d in (2, 3) for i in range(7)
        ]
        markets = self._frontier_markets() + past
        live_min_ts = self._ts("2026-09-22T00:00:00+00:00")

        monkeypatch.setattr(historical, "CACHE_DIR", tmp_path / "all")
        unfiltered = historical._fetch_live_phase(
            _FakeLive(markets, page_size=2), live_min_ts, self._ts(self.NOW), None,
        )
        monkeypatch.setattr(historical, "CACHE_DIR", tmp_path / "kept")
        tally = historical._AssemblyTally()
        filtered = historical._fetch_live_phase(
            _FakeLive(markets, page_size=2), live_min_ts, self._ts(self.NOW),
            self._keep, tally=tally,
        )

        everything, got = list(unfiltered), list(filtered)
        # What the assembly can keep is unchanged: it re-applies `keep`.
        assert [m for m in got if self._keep(m)] == [
            m for m in everything if self._keep(m)]
        tickers = [m["ticker"] for m in everything]
        # Frontier first, then 09-23, then 09-22 — the contract the merge's
        # first-wins dedup depends on.
        assert tickers[:11] == [f"F{i:02d}" for i in range(10, -1, -1)]
        assert tickers[11:18] == [f"P3{i}" for i in range(6, -1, -1)]
        assert tickers[18:] == [f"P2{i}" for i in range(6, -1, -1)]
        # The frontier is filtered where it is fetched; the past days are not.
        frontier_kept = [m for m in everything[:11] if self._keep(m)]
        assert got == frontier_kept + everything[11:]
        # The predicate bit on the frontier, and the past days still carry
        # records it rejects — they reach the assembly, which counts them.
        rejected_at_fetch = 11 - len(frontier_kept)
        assert rejected_at_fetch > 0
        assert any(not self._keep(m) for m in got[len(frontier_kept):])
        assert tally == historical._AssemblyTally(
            settled=rejected_at_fetch, rejected=rejected_at_fetch, duplicates=0)

    def test_rejected_frontier_record_is_never_retained(self, tmp_path, monkeypatch):
        # The point of SS-1. Every compact record is made weakly referenceable
        # (a plain dict is not), and each time the window requests its next
        # page we count how many REJECTED records are still alive. With one
        # flush per page, a record the predicate rejected must already be
        # garbage by the next request. The old code kept every rejected record
        # alive in the unfiltered frontier list until the pool drained, so this
        # count would climb page by page.
        import weakref

        monkeypatch.setattr(historical, "CACHE_DIR", tmp_path)
        monkeypatch.setattr(historical, "SETTLED_FETCH_CHUNK_RECORDS", 1)

        class _Tracked(dict):
            """A compact record that supports weak references."""

        rejected_refs: list = []
        real_to_dict = historical._market_to_dict

        def tracking_to_dict(m, *args, **kwargs):
            rec = _Tracked(real_to_dict(m, *args, **kwargs))
            if not self._keep(rec):
                rejected_refs.append(weakref.ref(rec))
            return rec

        monkeypatch.setattr(historical, "_market_to_dict", tracking_to_dict)

        consulted: list[str] = []

        def keep(m):
            consulted.append(m["ticker"])
            return self._keep(m)

        alive_at_request: list[int] = []

        class _ObservedLive(_FakeLive):
            def get_markets_without_preload_content(self, *args, **kwargs):
                alive_at_request.append(
                    sum(ref() is not None for ref in rejected_refs))
                return super().get_markets_without_preload_content(*args, **kwargs)

        markets = self._frontier_markets()
        out = historical._fetch_live_phase(
            _ObservedLive(markets, page_size=2), self._ts(self.TODAY) + 60,
            self._ts(self.NOW), keep,
        )

        assert rejected_refs, "the fixture must produce rejected frontier records"
        assert len(alive_at_request) >= 3, "the frontier must span several pages"
        # Never a rejected record alive when the next page is requested...
        assert alive_at_request == [0] * len(alive_at_request)
        # ...and none survives the phase either.
        assert all(ref() is None for ref in rejected_refs)
        # Each frontier record was consulted exactly once, in fetch order, and
        # nothing the predicate rejected reached the result.
        assert consulted == [f"F{i:02d}" for i in range(10, -1, -1)]
        assert [m["ticker"] for m in out] == [t for t in consulted
                                              if self._keep({"ticker": t})]

    # ── Failure propagation (frontier_future.result() is load-bearing) ────────

    class _FailingFrontierLive(_FakeLive):
        """A live fake whose FRONTIER window (no max_settled_ts) raises on its
        Nth request; past-day windows (which send max_settled_ts) are served
        normally."""

        def __init__(self, markets, fail_on, exc, **kwargs):
            super().__init__(markets, **kwargs)
            self.fail_on = fail_on
            self.exc = exc
            self.frontier_calls = 0

        def get_markets_without_preload_content(self, min_settled_ts=None,
                                                max_settled_ts=None, cursor=None,
                                                **kwargs):
            if max_settled_ts is None:
                self.frontier_calls += 1
                if self.frontier_calls == self.fail_on:
                    raise self.exc
            return super().get_markets_without_preload_content(
                min_settled_ts=min_settled_ts, max_settled_ts=max_settled_ts,
                cursor=cursor, **kwargs)

    def _past_days(self):
        return [
            _mk_raw_market(f"P{d}{i}", "2026-09-21T00:00:00Z",
                           f"2026-09-2{d}T{i + 1:02d}:00:00Z")
            for d in (2, 3) for i in range(4)
        ]

    def test_a_frontier_fetch_failure_after_a_batch_is_raised(self, tmp_path,
                                                              monkeypatch):
        # The frontier's records reach `frontier` through the sink, so
        # frontier_future.result() no longer DELIVERS them — it is only there to
        # re-raise the window's failure. The pool's __exit__ waits for the
        # worker either way, so without it a frontier that dies part-way would
        # come back as the batches already appended plus every past day: a
        # silently SHORT corpus. A non-transient error (RuntimeError: no status,
        # not a transport class) is not retried, so it surfaces on its page.
        monkeypatch.setattr(historical, "CACHE_DIR", tmp_path)
        monkeypatch.setattr(historical, "SETTLED_FETCH_CHUNK_RECORDS", 1)
        consulted: list[str] = []

        def keep(m):
            consulted.append(m["ticker"])
            return self._keep(m)

        live = self._FailingFrontierLive(
            self._frontier_markets() + self._past_days(), fail_on=4,
            exc=RuntimeError("frontier page 4 failed"), page_size=2,
        )
        with pytest.raises(RuntimeError, match="frontier page 4 failed"):
            historical._fetch_live_phase(
                live, self._ts("2026-09-22T00:00:00+00:00"), self._ts(self.NOW),
                keep,
            )
        # Batches really had been appended before the failure (pages 1-3 of
        # the frontier, one flush each) — the state a swallowed failure would
        # have returned as if it were the whole frontier.
        frontier_seen = [t for t in consulted if t.startswith("F")]
        assert frontier_seen == [f"F{i:02d}" for i in range(10, 4, -1)]
        assert any(self._keep({"ticker": t}) for t in frontier_seen)

    def test_keep_raising_on_the_frontier_worker_is_raised(self, tmp_path,
                                                           monkeypatch):
        # `keep` now runs on the frontier's WORKER thread, so its failure lands
        # in frontier_future, not in this thread — the same result() call is
        # the only thing that brings it back. Before SS-1 it raised here too,
        # from the post-hoc filter.
        monkeypatch.setattr(historical, "CACHE_DIR", tmp_path)
        monkeypatch.setattr(historical, "SETTLED_FETCH_CHUNK_RECORDS", 1)

        def keep(m):
            if m["ticker"] == "F05":
                raise ValueError("keep failed on F05")
            return self._keep(m)

        with pytest.raises(ValueError, match="keep failed on F05"):
            historical._fetch_live_phase(
                _FakeLive(self._frontier_markets() + self._past_days(),
                          page_size=2),
                self._ts("2026-09-22T00:00:00+00:00"), self._ts(self.NOW), keep,
            )

    # ── Windowed-path fallback ────────────────────────────────────────────────

    def test_fallback_releases_the_partial_frontier_and_applies_keep(
            self, tmp_path, monkeypatch):
        # When the server stops honoring max_settled_ts, every past-day window
        # raises _ShardedFetchUnsupported and the phase falls back to the
        # sequential sweep — which refetches today too. By then the frontier
        # worker has run its whole window (the pool's __exit__ joins it), so
        # the keep-passing frontier used to sit beside the fallback's own copy
        # of the same day for the entire serial walk. It is released first now
        # (since the SS-1 review its records are never resident at all — they
        # are spooled — and the spool itself is closed, freeing its disk), and
        # the fallback gets the same `keep`.
        import weakref

        monkeypatch.setattr(historical, "CACHE_DIR", tmp_path)
        monkeypatch.setattr(historical, "SETTLED_FETCH_CHUNK_RECORDS", 1)
        spools: list = []
        real_init = historical._FrontierSpool.__init__

        def recording_init(spool, directory):
            real_init(spool, directory)
            spools.append(spool)

        monkeypatch.setattr(historical._FrontierSpool, "__init__", recording_init)

        class _Tracked(dict):
            """A compact record that supports weak references."""

        kept_refs: list = []
        real_to_dict = historical._market_to_dict

        def tracking_to_dict(m, *args, **kwargs):
            rec = _Tracked(real_to_dict(m, *args, **kwargs))
            if self._keep(rec):
                kept_refs.append(weakref.ref(rec))
            return rec

        monkeypatch.setattr(historical, "_market_to_dict", tracking_to_dict)

        alive_at_fallback: list[int] = []
        real_sequential = historical._fetch_live_sequential

        def spy_sequential(live_client, live_min_ts, keep=None, **kwargs):
            # Every tracked record made so far came from the frontier window
            # (each past-day window raises on its first record, before
            # building one), so this counts the frontier still resident.
            alive_at_fallback.append(sum(r() is not None for r in kept_refs))
            return real_sequential(live_client, live_min_ts, keep, **kwargs)

        monkeypatch.setattr(historical, "_fetch_live_sequential", spy_sequential)

        markets = self._frontier_markets() + self._past_days()
        live_min_ts = self._ts("2026-09-22T00:00:00+00:00")
        tally = historical._AssemblyTally()
        out = historical._fetch_live_phase(
            _FakeLive(markets, page_size=2, ignore_max=True), live_min_ts,
            self._ts(self.NOW), self._keep, tally=tally,
        )

        # The frontier's first page is F10 and F09, and `keep` rejects F09, so
        # a spooled frontier record means the frontier had rejected one too.
        assert kept_refs, "the frontier must have kept records before the fallback"
        assert alive_at_fallback == [0]
        assert len(spools) == 1 and spools[0]._closed and len(spools[0]) > 0
        # The fallback result is exactly the sequential sweep, filtered.
        unfiltered = real_sequential(_FakeLive(markets, page_size=2), live_min_ts)
        assert out == [m for m in unfiltered if self._keep(m)]
        assert 0 < len(out) < len(unfiltered)
        # M9: only the sequential walk's rejections are counted — the
        # discarded frontier had rejected some of the same day's records too,
        # and counting them as well would report them twice.
        rejected = len(unfiltered) - len(out)
        assert tally == historical._AssemblyTally(
            settled=rejected, rejected=rejected, duplicates=0)


class TestSequentialFallbacksApplyKeep:
    """The two sequential fallbacks have no emit sink and hold their whole
    result in memory. They apply the caller's prefilter per record as each
    page arrives, so a record the merge would discard is never retained —
    and that must be exact: the same records in the same order as filtering
    the unfiltered result afterwards, with byte-identical progress lines (the
    "markets kept so far" count is taken before `keep`)."""

    START = "2026-09-17T00:00:00+00:00"
    CUTOFF = "2026-09-20T00:00:00+00:00"

    @staticmethod
    def _ts(iso):
        return int(datetime.fromisoformat(iso).timestamp())

    @staticmethod
    def _keep(m):
        return not m["ticker"].endswith(("0", "3", "6", "9"))

    @staticmethod
    def _stamp(base_iso, minutes):
        base = datetime.fromisoformat(base_iso)
        return (base + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def _markets(self, prefix, base_iso, n=105, step=1):
        # page_size=1 below, so n pages: past the 100-page progress cadence.
        # One voided record so the walk's own result filter bites as well.
        # `step` spaces the records in minutes (a multi-day spread is what lets
        # an ignored max_settled_ts trip the windowed path's fallback).
        out = [
            _mk_raw_market(f"{prefix}{i:03d}", self._stamp(base_iso, i * step),
                           self._stamp(base_iso, i * step + 30))
            for i in range(n)
        ]
        out[7]["result"] = "void"
        return out

    @staticmethod
    def _progress_lines(caplog, label):
        return [r.getMessage() for r in caplog.records if label in r.getMessage()]

    def test_live_sequential_applies_keep_exactly(self, caplog):
        markets = self._markets("L", "2026-09-22T00:00:00+00:00")
        live_min_ts = self._ts("2026-09-22T00:00:00+00:00")
        label = "Live settled sweep [sequential]"

        with caplog.at_level(logging.INFO):
            unfiltered = historical._fetch_live_sequential(
                _FakeLive(markets, page_size=1), live_min_ts)
        lines_none = self._progress_lines(caplog, label)
        caplog.clear()
        tally = historical._AssemblyTally()
        with caplog.at_level(logging.INFO):
            filtered = historical._fetch_live_sequential(
                _FakeLive(markets, page_size=1), live_min_ts, self._keep, tally=tally)
        lines_keep = self._progress_lines(caplog, label)

        assert filtered == [m for m in unfiltered if self._keep(m)]
        # M9: the assembly never sees what this walk dropped, so the walk
        # reports it — every one a record settled in the window
        dropped = len(unfiltered) - len(filtered)
        assert tally == historical._AssemblyTally(
            settled=dropped, rejected=dropped, duplicates=0)
        # The returned list IS what the walk retained: nothing rejected in it.
        assert all(self._keep(m) for m in filtered)
        assert 0 < len(filtered) < len(unfiltered)
        assert lines_keep == lines_none == [
            f"{label}: 100 pages scanned, 99 markets kept so far"
        ]

    def test_archive_sequential_applies_keep_exactly(self, monkeypatch, caplog):
        markets = self._markets("A", "2026-09-17T06:00:00+00:00")
        label = "Historical archive [sequential]"

        def run(keep, tally=None):
            archive = _FakeArchive(markets, page_size=1)
            monkeypatch.setattr(
                historical, "_signed_raw_get",
                lambda client, path, **params: _raw_resp(archive.page(**params)),
            )
            return historical._fetch_archive_sequential(
                MagicMock(), self._ts(self.START), self._ts(self.CUTOFF),
                {"limit": 1000}, keep, tally=tally)

        with caplog.at_level(logging.INFO):
            unfiltered = run(None)
        lines_none = self._progress_lines(caplog, label)
        caplog.clear()
        tally = historical._AssemblyTally()
        with caplog.at_level(logging.INFO):
            filtered = run(self._keep, tally)
        lines_keep = self._progress_lines(caplog, label)

        assert filtered == [m for m in unfiltered if self._keep(m)]
        # M9: the in-window records `keep` dropped, which the assembly never sees
        dropped = len(unfiltered) - len(filtered)
        assert tally == historical._AssemblyTally(
            settled=dropped, rejected=dropped, duplicates=0)
        assert all(self._keep(m) for m in filtered)
        assert 0 < len(filtered) < len(unfiltered)
        assert lines_keep == lines_none == [
            f"{label}: 100 pages scanned, 99 markets kept so far"
        ]

    def test_archive_phase_fallback_passes_keep(self, monkeypatch):
        # Opaque cursors defeat cursor synthesis, so the phase takes the
        # sequential fallback; its first list must already be keep-filtered.
        markets = self._markets("A", "2026-09-17T06:00:00+00:00", n=12)

        def run(keep):
            archive = _FakeArchive(markets, page_size=2, opaque_cursors=True)
            monkeypatch.setattr(
                historical, "_signed_raw_get",
                lambda client, path, **params: _raw_resp(archive.page(**params)),
            )
            return historical._fetch_archive_phase(
                MagicMock(), self._ts(self.START), self._ts(self.CUTOFF),
                {"limit": 1000}, keep)

        unfiltered = run(None)
        filtered = run(self._keep)
        assert filtered == [m for m in unfiltered if self._keep(m)]
        assert 0 < len(filtered) < len(unfiltered)

    @pytest.mark.parametrize("opaque, ignore_max", [
        (True, False), (False, True), (True, True),
    ])
    def test_prefilter_through_the_fallbacks_equals_postfilter(
            self, tmp_path, monkeypatch, caplog, opaque, ignore_max):
        # End to end: whichever fallback fires, fetch_all_settled_markets with
        # a prefilter returns exactly the unfiltered result filtered afterwards.
        archive_markets = self._markets("A", "2026-09-17T06:00:00+00:00", n=12)
        # 3-hour spacing: 09-20 06:30 through 09-21 15:30, so with max_settled_ts
        # ignored the 09-20 window's first record lands a day past its ceiling.
        live_markets = self._markets("L", "2026-09-20T06:00:00+00:00", n=12,
                                     step=180)

        def fetch(sub, **kwargs):
            _install_sharded_fakes(
                monkeypatch, tmp_path / sub,
                _FakeArchive(archive_markets, page_size=2, opaque_cursors=opaque),
                "2026-09-20T00:00:00Z",
            )
            return historical.fetch_all_settled_markets(
                MagicMock(),
                _FakeLive(live_markets, page_size=2, ignore_max=ignore_max),
                start_date=date(2026, 9, 17), use_cache=False, **kwargs,
            )

        out_full = fetch("full")
        with caplog.at_level(logging.WARNING):
            out_pref = fetch("pref", prefilter=self._keep,
                             prefilter_tag="testpred")
        assert list(out_pref) == [m for m in out_full if self._keep(m)]
        assert 0 < len(out_pref) < len(out_full)
        _assert_counts_cover_the_prefilter(out_full, out_pref)
        assert {m["ticker"][0] for m in out_pref} == {"A", "L"}
        # The fixture really did take the fallback(s) it is parametrized for.
        assert ("Archive fetch: sharded path unavailable" in caplog.text) is opaque
        assert ("Live fetch: windowed path unavailable" in caplog.text) is ignore_max

    @pytest.mark.parametrize("opaque, ignore_max", [
        (False, False), (True, False), (False, True), (True, True),
    ])
    def test_a_frontier_that_rejects_records_is_counted_once_on_every_path(
            self, tmp_path, monkeypatch, caplog, opaque, ignore_max):
        # M9 end to end with a NON-EMPTY frontier. Every other end-to-end
        # count test runs at the real "now", whose frontier day holds no
        # fixture record, so the frontier's own rejections (its window's
        # emitted count minus the spool's length) were pinned only at phase
        # level. "Now" is pinned to 2026-09-21 12:00 UTC here: the 09-20
        # records are a past day (walk A counts their rejections), the 09-21
        # ones the frontier (its sink drops L006, L009 and L010 before the
        # assembly sees them). With max_settled_ts ignored, the past day trips
        # the live fallback AFTER the frontier has spooled — the ordering is
        # forced below — so a frontier whose rejections were counted anyway
        # would show 14 settled records instead of 11.
        archive_markets = self._markets("A", "2026-09-17T06:00:00+00:00", n=12)
        live_markets = self._markets("L", "2026-09-20T06:00:00+00:00", n=12,
                                     step=180)
        now_ts = self._ts("2026-09-21T12:00:00+00:00")
        real_phase = historical._fetch_live_phase
        monkeypatch.setattr(
            historical, "_fetch_live_phase",
            lambda client, lo, _now, keep=None, **kw: real_phase(
                client, lo, now_ts, keep, **kw),
        )
        real_extend = historical._extend_kept
        real_store = historical._fetch_and_store_live_window

        def fetch(sub, **kwargs):
            sink_dropped: list[int] = []
            frontier_done = threading.Event()

            def spy_extend(dest, keep, batch):
                # The frontier's sink: record what it drops, then let the
                # past-day windows run, so the fallback (when it fires) always
                # discards a frontier that has already spooled its batch.
                real_extend(dest, keep, batch)
                sink_dropped.append(0 if keep is None
                                    else sum(1 for m in batch if not keep(m)))
                frontier_done.set()

            def past_day_after_the_frontier(*args, **kw):
                assert frontier_done.wait(timeout=30), "the frontier never emitted"
                return real_store(*args, **kw)

            monkeypatch.setattr(historical, "_extend_kept", spy_extend)
            monkeypatch.setattr(historical, "_fetch_and_store_live_window",
                                past_day_after_the_frontier)
            _install_sharded_fakes(
                monkeypatch, tmp_path / sub,
                _FakeArchive(archive_markets, page_size=2, opaque_cursors=opaque),
                "2026-09-20T00:00:00Z",
            )
            out = historical.fetch_all_settled_markets(
                MagicMock(),
                _FakeLive(live_markets, page_size=2, ignore_max=ignore_max),
                start_date=date(2026, 9, 17), use_cache=False, **kwargs,
            )
            return out, sink_dropped

        with caplog.at_level(logging.INFO):
            out_full, dropped_full = fetch("full")
        full_text = caplog.text
        caplog.clear()
        with caplog.at_level(logging.INFO):
            out_pref, dropped_pref = fetch("pref", prefilter=self._keep,
                                           prefilter_tag="testpred")
        pref_text = caplog.text

        # The frontier really held records, and the prefilter really dropped
        # three of them in its sink (L007, voided, never reaches it).
        assert dropped_full == [0] and dropped_pref == [3]
        assert list(out_pref) == [m for m in out_full if self._keep(m)]
        _assert_counts_cover_the_prefilter(out_full, out_pref)
        # Exact, per endpoint: 11 binary live records, 5 of them rejected —
        # L000/L003 by walk A (past day, or the fallback's own walk) and
        # L006/L009/L010 in the frontier's sink (or, on the fallback, the
        # sequential walk that refetched the day). Counted once either way.
        assert ("Live endpoint: 11 settled markets of 11 recently settled records "
                "in the window (0 duplicate or blank tickers)") in full_text
        assert ("Live endpoint: 6 eligible markets of 11 recently settled records "
                "in the window (5 rejected by the prefilter testpred, 0 duplicate "
                "or blank tickers)") in pref_text
        assert ("Live fetch: windowed path unavailable" in pref_text) is ignore_max
        assert ("Archive fetch: sharded path unavailable" in pref_text) is opaque


class TestJsonCacheDurability:
    """BS-08: the plain-JSON cache helpers must fail safe, not fail loud.

    These caches are written at the end of multi-hour fetches that have
    historically been killed by OOM and SIGKILL, so a half-written file is a
    realistic on-disk state. Reads treat it as a miss; writes can never produce
    it in the first place.
    """

    def test_missing_file_is_a_miss(self, tmp_path):
        assert historical._load_json_cache(tmp_path / "nope.json") is None

    def test_roundtrip(self, tmp_path):
        path = tmp_path / "sub" / "cache.json"  # parent dirs created on save
        historical._save_json_cache(path, {"a": [1, 2]})
        assert historical._load_json_cache(path) == {"a": [1, 2]}

    def test_corrupt_file_is_a_miss_with_warning(self, tmp_path, caplog):
        path = tmp_path / "cache.json"
        path.write_text('[{"ticker": "T1"')  # truncated mid-write
        with caplog.at_level(logging.WARNING):
            assert historical._load_json_cache(path) is None
        assert any("Corrupt JSON cache" in r.getMessage() and "cache.json" in r.getMessage()
                   for r in caplog.records)

    def test_leftover_tmp_without_real_file_is_a_miss(self, tmp_path):
        # A run killed between the tmp write and the rename leaves only the
        # sidecar. The real path is still absent, so this is a plain miss —
        # the partial tmp must never be read as if it were the cache.
        path = tmp_path / "cache.json"
        historical._temporary_path(path).write_text('[{"ticker": "T1"')
        assert historical._load_json_cache(path) is None

    def test_serializer_failure_leaves_no_partial_file(self, tmp_path):
        # json.dumps calls default=str for unserializable values; this one
        # explodes there, i.e. mid-save.
        class _Boom:
            def __str__(self):
                raise RuntimeError("serializer blew up")

        path = tmp_path / "cache.json"
        historical._save_json_cache(path, {"good": 1})
        with pytest.raises(RuntimeError):
            historical._save_json_cache(path, {"bad": _Boom()})
        # The previously good file is intact — no truncation in place.
        assert historical._load_json_cache(path) == {"good": 1}

    def test_write_crash_never_reaches_the_real_path(self, tmp_path, monkeypatch):
        # Simulate the disk-full / SIGKILL case: half the bytes land, then the
        # write raises. With tmp+replace, the damaged bytes are confined to the
        # sidecar and the real path never becomes visible-but-truncated.
        real_write_text = Path.write_text

        def half_then_die(self, data, *args, **kwargs):
            real_write_text(self, data[: len(data) // 2])
            raise OSError("no space left on device")

        path = tmp_path / "cache.json"
        monkeypatch.setattr(Path, "write_text", half_then_die)
        with pytest.raises(OSError):
            historical._save_json_cache(path, {"ticker": "T1", "candles": [1, 2, 3]})
        monkeypatch.undo()

        assert not path.exists()
        assert historical._load_json_cache(path) is None


def _ended_process() -> int:
    """The number of a process that has just ended, so no file of it is in use."""
    finished = subprocess.Popen([sys.executable, "-c", ""])
    finished.wait()
    return finished.pid


class TestTemporaryNames:
    """Every cache writer writes to a temporary file that carries its own
    process's number, so a backtest and a data pull that save the same file at
    the same time never write into each other's copy."""

    META = {"kind": "live_settled_day", "include_mve": False, "complete": True}

    def test_the_name_carries_the_process_number_and_is_hidden(self, tmp_path):
        path = tmp_path / "live_days" / "2026-06-10.json.gz"
        assert historical._temporary_path(path) == (
            tmp_path / "live_days" / f".2026-06-10.json.gz.{os.getpid()}.tmp")

    @pytest.mark.parametrize("save", [
        lambda path: historical._save_json_cache(path, {"a": 1}),
        lambda path: historical._save_gz_json_cache(path, {"a": 1}),
        lambda path: historical._day_store_save(path, {}, []),
    ], ids=["json", "gzipped json", "whole day"])
    def test_a_whole_file_save_is_written_there_first(self, tmp_path, monkeypatch, save):
        path = tmp_path / "saved.json.gz"
        renamed = []
        real_replace = Path.replace

        def recording(self, target):
            renamed.append((self.name, Path(target).name))
            return real_replace(self, target)

        monkeypatch.setattr(Path, "replace", recording)
        save(path)
        assert renamed == [(f".saved.json.gz.{os.getpid()}.tmp", "saved.json.gz")]
        assert [p.name for p in tmp_path.iterdir()] == ["saved.json.gz"]

    def test_a_streamed_file_is_written_there_first(self, tmp_path):
        path = tmp_path / "saved.json.gz"
        with historical._DayStreamWriter(path, self.META) as writer:
            assert [p.name for p in tmp_path.iterdir()] == [
                f".saved.json.gz.{os.getpid()}.tmp"]
            writer.commit()
        assert [p.name for p in tmp_path.iterdir()] == ["saved.json.gz"]

    def test_two_programs_streaming_the_same_file_both_finish(self, tmp_path, monkeypatch):
        # Under one shared temporary name the second to open it would empty the
        # first one's copy, and the first to finish would rename it away.
        path = tmp_path / "saved.json.gz"
        ours = historical._DayStreamWriter(path, self.META)
        monkeypatch.setattr(historical.os, "getpid", lambda: 4242)
        theirs = historical._DayStreamWriter(path, self.META)
        ours.write_records([{"ticker": "A"}])
        theirs.write_records([{"ticker": "A"}, {"ticker": "B"}])
        ours.commit()
        assert historical._day_store_load(path, self.META) == [{"ticker": "A"}]
        theirs.commit()
        assert historical._day_store_load(path, self.META) == [{"ticker": "A"},
                                                               {"ticker": "B"}]
        assert [p.name for p in tmp_path.iterdir()] == ["saved.json.gz"]


class TestCompletedDaySavedTwice:
    """A backtest and a data pull can download the same finished day at the
    same time. The first good file stays: a backtest reads a day's file twice
    and stops when the two readings differ."""

    DAY = "2026-06-10"
    META = {"kind": "live_settled_day", "include_mve": False, "complete": True}

    def _download(self, monkeypatch, tmp_path, tickers, while_downloading=None):
        """Download DAY through the real worker from a stand-in serving `tickers`."""
        monkeypatch.setattr(historical, "CACHE_DIR", tmp_path)
        live = _FakeLive([_mk_raw_market(t, f"{self.DAY}T01:00:00Z", f"{self.DAY}T12:00:00Z")
                          for t in tickers])

        class _Interrupted:
            def get_markets_without_preload_content(self, **kw):
                if while_downloading is not None:
                    while_downloading()
                return live.get_markets_without_preload_content(**kw)

        day_lo = _day_lo(self.DAY)
        count = historical._fetch_and_store_live_window(
            _Interrupted(), day_lo, historical._FetchProgress("test"), self.META)
        return count, historical._day_store_path("live_days", day_lo)

    @staticmethod
    def _write(path, meta, tickers):
        """Save the day as another program would: under its own process number."""
        with pytest.MonkeyPatch.context() as other:
            other.setattr(historical.os, "getpid", lambda: 4242)
            with historical._DayStreamWriter(path, meta) as writer:
                writer.write_records([{"ticker": t} for t in tickers])
                writer.commit()

    def test_a_good_file_saved_meanwhile_is_kept(self, tmp_path, monkeypatch, caplog):
        path = tmp_path / "live_days" / f"{self.DAY}.json.gz"
        with caplog.at_level(logging.INFO):
            count, saved = self._download(
                monkeypatch, tmp_path, ["LATE"],
                while_downloading=lambda: self._write(path, self.META, ["FIRST"]))
        assert saved == path and count == 1
        assert historical._day_store_load(path, self.META) == [{"ticker": "FIRST"}]
        assert [p.name for p in path.parent.iterdir()] == [path.name]
        assert any(self.DAY in r.getMessage() and "its file is kept" in r.getMessage()
                   for r in caplog.records)

    @pytest.mark.parametrize("damage", ["cut short", "other combo setting"])
    def test_an_unusable_file_is_replaced(self, tmp_path, monkeypatch, damage):
        path = tmp_path / "live_days" / f"{self.DAY}.json.gz"

        def write():
            meta = self.META if damage == "cut short" else {**self.META, "include_mve": True}
            self._write(path, meta, ["BAD"])
            if damage == "cut short":
                path.write_bytes(path.read_bytes()[:-12])

        _, saved = self._download(monkeypatch, tmp_path, ["GOOD"], while_downloading=write)
        assert [m["ticker"] for m in historical._day_store_load(saved, self.META)] == ["GOOD"]
        assert [p.name for p in path.parent.iterdir()] == [path.name]

    def test_a_disk_without_links_still_saves(self, tmp_path, monkeypatch):
        def no_links(*_args, **_kwargs):
            raise OSError("links are not supported here")

        monkeypatch.setattr(historical.os, "link", no_links)
        _, saved = self._download(monkeypatch, tmp_path, ["GOOD"])
        assert [m["ticker"] for m in historical._day_store_load(saved, self.META)] == ["GOOD"]
        assert [p.name for p in saved.parent.iterdir()] == [saved.name]


class TestProcessHasEnded:
    """Whether a process still runs. Only the system's own "no such process"
    counts as ended, so a file that may still be being written is never taken
    for one left behind."""

    def test_this_process_runs_and_a_finished_one_does_not(self):
        assert historical._process_has_ended(os.getpid()) is False
        assert historical._process_has_ended(_ended_process()) is True

    def test_another_users_process_counts_as_running(self, monkeypatch):
        # The system refuses even to ask it anything
        def refused(pid, number):
            assert (pid, number) == (321, 0)
            raise PermissionError("not permitted")

        monkeypatch.setattr(historical.os, "kill", refused)
        assert historical._process_has_ended(321) is False

    def test_a_number_too_large_for_a_process_counts_as_running(self):
        assert historical._process_has_ended(10 ** 30) is False


class TestOldTemporaryFiles:
    """A run killed while it saves leaves its temporary copy behind. Only such
    files go: over a day old, named as this module names them, and not of a
    process that still runs."""

    @pytest.fixture(autouse=True)
    def _cache(self, tmp_path, monkeypatch):
        self.cache = tmp_path / "cache"
        monkeypatch.setattr(historical, "CACHE_DIR", self.cache)
        monkeypatch.setattr(historical, "_CANDLES_DIR", self.cache / "candlesticks_v3")
        self.ended = _ended_process()

    def _leave(self, name, *, hours_old=25.0):
        path = self.cache / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"half a file")
        written = datetime.now(UTC).timestamp() - hours_old * 3600
        os.utime(path, (written, written))
        return path

    def test_old_files_of_ended_runs_go_from_every_folder(self, caplog):
        left = [self._leave(name) for name in (
            f".settled_markets_2026-06-05_binary.jsonl.gz.{self.ended}.tmp",
            f".event_titles_v2.json.{self.ended}.tmp",
            f"live_days/.2026-06-10.json.gz.{self.ended}.tmp",
            f"archive_days/.2026-06-01.json.gz.{self.ended}.tmp",
            f"candlesticks_v3/.KXA-1.json.gz.{self.ended}.tmp",
            # As a version before the process number was in the name left them
            "settled_markets_2026-06-05_binary.jsonl.gz.tmp",
            "live_days/2026-06-09.json.gz.tmp",
        )]
        with caplog.at_level(logging.INFO):
            assert historical.remove_old_temporary_files() == len(left)
        assert [p for p in left if p.exists()] == []
        assert any("Removed 7 temporary file(s)" in r.getMessage() for r in caplog.records)

    def test_everything_else_stays(self, caplog):
        kept = [
            self._leave(f"live_days/.2026-06-10.json.gz.{self.ended}.tmp", hours_old=23.0),
            # Still being written: this very process, and one that is not ours
            self._leave(f"live_days/.2026-06-11.json.gz.{os.getpid()}.tmp"),
            self._leave(f"live_days/.2026-06-12.json.gz.{os.getppid()}.tmp"),
            # Finished files, however old
            self._leave("live_days/2026-06-10.json.gz"),
            self._leave("settled_markets_2026-06-05_binary.jsonl.gz"),
            # Not a name this module writes
            self._leave("notes.tmp"),
            self._leave("live_days/.2026-06-10.json.gz.notanumber.tmp"),
            self._leave(f"live_days/.2026-06-10.json.gz.0{self.ended}.tmp"),
            # Another module's folder
            self._leave(f"live_marks/.KXA-1.json.{self.ended}.tmp"),
        ]
        with caplog.at_level(logging.INFO):
            assert historical.remove_old_temporary_files() == 0
        assert [p for p in kept if not p.exists()] == []
        assert caplog.records == []

    def test_the_candle_folder_can_be_left_out(self):
        candle = self._leave(f"candlesticks_v3/.KXA-1.json.gz.{self.ended}.tmp")
        day = self._leave(f"live_days/.2026-06-10.json.gz.{self.ended}.tmp")
        assert historical.remove_old_temporary_files(candles=False) == 1
        assert candle.exists() and not day.exists()

    def test_no_cache_folder_is_nothing_to_do(self):
        assert historical.remove_old_temporary_files() == 0
        assert not self.cache.exists()

    def test_a_file_that_cannot_be_deleted_stops_nothing(self, monkeypatch):
        stuck = self._leave(f"live_days/.2026-06-10.json.gz.{self.ended}.tmp")
        other = self._leave(f"archive_days/.2026-06-01.json.gz.{self.ended}.tmp")
        real_unlink = os.unlink

        def refusing(path, *args, **kwargs):
            if Path(path) == stuck:
                raise PermissionError("no")
            real_unlink(path, *args, **kwargs)

        monkeypatch.setattr(historical.os, "unlink", refusing)
        assert historical.remove_old_temporary_files() == 1
        assert stuck.exists() and not other.exists()

    def test_a_backtest_s_market_fetch_removes_them(self, tmp_path, monkeypatch):
        archive_markets, live_markets = TestShardedFetch()._fixture_markets()
        _install_sharded_fakes(monkeypatch, tmp_path, _FakeArchive(archive_markets),
                               TestShardedFetch.CUTOFF)
        left = self._leave(f"live_days/.2026-06-10.json.gz.{self.ended}.tmp")
        historical.fetch_all_settled_markets(
            MagicMock(), _FakeLive(live_markets), start_date=date(2026, 6, 5),
            use_cache=False)
        assert not left.exists()


def _write_candle_cache(candles_dir: Path, ticker: str, doc) -> Path:
    """Write one ticker's candle cache file the way fetch_candlesticks does (gzipped JSON)."""
    candles_dir.mkdir(parents=True, exist_ok=True)
    path = candles_dir / f"{ticker}.json.gz"
    with gzip.open(path, "wb") as fh:
        fh.write(json.dumps(doc).encode())
    return path


def _read_candle_cache(candles_dir: Path, ticker: str):
    """Read one ticker's gzipped candle cache file back as JSON."""
    with gzip.open(candles_dir / f"{ticker}.json.gz", "rb") as fh:
        return json.loads(fh.read())


def _patch_candle_fetch(monkeypatch, ts, yes_ask="0.55", yes_bid="0.53",
                        legacy_format=False, volume=None) -> MagicMock:
    """Patch _signed_raw_get to serve one raw candlestick page.

    legacy_format=True emits the pre-drift shape (close_dollars string beside
    an integer-cent close); the default emits the current shape (the dollar
    string IS close). Both must parse to dollars. `volume`, when given, is the
    candle's raw "volume_fp" value.
    """
    if legacy_format:
        ya = {"close": 55, "close_dollars": yes_ask}
        yb = {"close": 53, "close_dollars": yes_bid}
    else:
        ya = {"close": yes_ask}
        yb = {"close": yes_bid}
    candle = {"end_period_ts": ts, "yes_ask": ya, "yes_bid": yb}
    if volume is not None:
        candle["volume_fp"] = volume
    payload = {"candlesticks": [candle]}
    mock = MagicMock(return_value=_raw_resp(payload))
    monkeypatch.setattr(historical, "_signed_raw_get", mock)
    return mock


class TestCandleClose:
    def test_candle_numeric_zero_close_dollars_is_used_not_fallthrough(self):
        # Regression: `ya.get("close_dollars") or ya.get("close")` treated a
        # valid falsy close_dollars (numeric 0) as absent and silently read
        # the legacy field instead.
        assert historical._candle_close({"close_dollars": 0, "close": "55"}) == 0.0

    def test_candle_empty_string_close_dollars_falls_back_to_close(self):
        # An empty string is absence-of-value, not a price — keep the fallback
        assert historical._candle_close({"close_dollars": "", "close": "0.55"}) == 0.55

    def test_candle_missing_both_closes_is_none(self):
        assert historical._candle_close({}) is None
        assert historical._candle_close({"close_dollars": None, "close": None}) is None

    def test_candle_unparseable_close_dollars_is_none_not_fallthrough(self):
        # A present-but-garbage close_dollars means the payload shape is off;
        # don't guess from the legacy field.
        assert historical._candle_close({"close_dollars": "n/a", "close": "0.55"}) is None

    def test_candle_missing_close_skipped_in_fetch(self, tmp_path, monkeypatch):
        # Through-path: a candle whose sides carry no close at all is skipped
        # rather than raising or emitting a bogus price.
        monkeypatch.setattr(historical, "_CANDLES_DIR", tmp_path / "candles")
        mock = MagicMock(return_value={
            "candlesticks": [
                {"end_period_ts": 1, "yes_ask": {}, "yes_bid": {}},
                {"end_period_ts": 2, "yes_ask": {"close": "0.55"}, "yes_bid": {"close": "0.53"}},
            ]
        })
        monkeypatch.setattr(historical, "_historical_get", mock)
        out = historical.fetch_candlesticks(
            MagicMock(), "T1", open_ts=0, close_ts=2, use_cache=False, rate_limit_sleep=0.0,
        )
        assert [c["ts"] for c in out] == [2]


class TestCandleCount:
    def test_reads_the_fixed_point_string(self):
        assert historical._candle_count({"volume_fp": "12.00"}) == 12.0

    def test_reads_a_plain_volume_number_or_string(self):
        assert historical._candle_count({"volume": 7}) == 7.0
        assert historical._candle_count({"volume": "7.50"}) == 7.5

    def test_the_fixed_point_key_wins_over_the_plain_one(self):
        assert historical._candle_count({"volume_fp": "3.00", "volume": 99}) == 3.0

    def test_zero_is_a_count(self):
        assert historical._candle_count({"volume_fp": "0.00"}) == 0.0
        assert historical._candle_count({"volume": 0}) == 0.0

    def test_a_negative_zero_is_a_plain_zero(self):
        for raw in ("-0", "-0.00", -0.0):
            count = historical._candle_count({"volume_fp": raw})
            assert count == 0.0, raw
            # A negative zero would be cached as the text -0.0
            assert json.dumps(count) == "0.0", raw

    def test_neither_key_is_none(self):
        assert historical._candle_count({}) is None
        assert historical._candle_count({"volume_fp": None, "volume": None}) is None
        assert historical._candle_count({"volume_fp": ""}) is None

    def test_an_unreadable_value_is_none(self):
        for raw in ("n/a", [1], {"a": 1}, True, object()):
            assert historical._candle_count({"volume_fp": raw}) is None, raw
            assert historical._candle_count({"volume": raw}) is None, raw

    def test_an_unreadable_fixed_point_value_is_not_replaced_by_the_plain_one(self):
        assert historical._candle_count({"volume_fp": "n/a", "volume": 5}) is None

    def test_a_negative_or_non_finite_value_is_none(self):
        for raw in ("-1.00", -3, "nan", "inf", float("inf"), float("nan"), "1e999", 10**400):
            assert historical._candle_count({"volume_fp": raw}) is None, raw

    def test_a_candle_that_is_not_a_dict_is_none(self):
        for bad in (None, 5, "x", [1]):
            assert historical._candle_count(bad) is None


_KALSHI_PAYLOADS = Path(__file__).parent / "fixtures" / "kalshi_payloads"


def _candle_payload(name: str) -> dict:
    """One of the real hourly-candle payloads saved under tests/fixtures/kalshi_payloads/."""
    return json.loads((_KALSHI_PAYLOADS / name).read_text())


class TestCandleFullRecord:
    """The candle parser keeps the hour's whole record, from either endpoint's spelling.

    candles_archive_6h.json and candles_live_6h.json are the first six hours of one
    real market as /historical/markets/{t}/candlesticks and
    /series/{s}/markets/{t}/candlesticks sent them (2026-10-16): bare keys and
    an all-null price block on one, "*_dollars" keys and an empty price block on
    the other.
    """

    @staticmethod
    def _parse(monkeypatch, payload):
        monkeypatch.setattr(historical, "_historical_get", MagicMock(return_value=payload))
        monkeypatch.setattr(historical.time, "sleep", lambda _s: None)
        candles, raw, dropped = historical._fetch_candle_pages(
            MagicMock(), "/x", [(0, 1)], 0.0, {})
        assert (raw, dropped) == (len(payload["candlesticks"]), 0)
        return candles

    def test_the_archive_and_live_spellings_of_one_hour_give_equal_records(self, monkeypatch):
        archive = self._parse(monkeypatch, _candle_payload("candles_archive_6h.json"))
        live = self._parse(monkeypatch, _candle_payload("candles_live_6h.json"))
        assert len(archive) == 6
        assert archive == live

    def test_a_trading_hour_keeps_every_field(self, monkeypatch):
        candle = self._parse(monkeypatch, _candle_payload("candles_live_6h.json"))[1]
        assert candle == {
            "ts": 1786658400,
            "yes_ask_close": 0.5,
            "no_ask_close": pytest.approx(0.56),
            "volume": 19.32,
            "yes_ask_ohl": (0.5, 0.5, 0.5),
            "yes_bid_ohl": (0.42, 0.44, 0.39),
            "yes_bid_close": 0.44,
            "price": (0.5, 0.5, 0.5, 0.5, 0.5, None),
            "open_interest": 19.32,
        }

    def test_an_hour_with_no_trades_has_no_price_of_its_own(self, monkeypatch):
        first, _, third = self._parse(monkeypatch, _candle_payload("candles_archive_6h.json"))[:3]
        # Nothing traded in hour one: no price block at all
        assert first["price"] is None
        assert first["volume"] == 0.0
        # Hour three only carries the previous trade price
        assert third["price"] == (None, None, None, None, None, 0.5)

    def test_the_four_original_keys_are_computed_as_before(self, monkeypatch):
        for name in ("candles_archive_6h.json", "candles_live_6h.json"):
            first = self._parse(monkeypatch, _candle_payload(name))[0]
            assert first["ts"] == 1786654800
            assert first["yes_ask_close"] == 0.5
            assert first["no_ask_close"] == pytest.approx(0.58)   # 1 - yes bid 0.42
            assert first["volume"] == 0.0

    def test_ohl_reads_either_spelling_and_needs_all_three(self):
        assert historical._candle_ohl({"open": "0.5", "high": "0.6", "low": "0.4"}) == (0.5, 0.6, 0.4)
        assert historical._candle_ohl(
            {"open_dollars": "0.5", "high_dollars": "0.6", "low_dollars": "0.4"}) == (0.5, 0.6, 0.4)
        # The dollars spelling wins, by presence: a falsy 0 is a price
        assert historical._candle_ohl(
            {"open_dollars": 0, "open": "0.9", "high": "0.6", "low": "0.4"}) == (0.0, 0.6, 0.4)
        for bad in ({}, None, "x", [1], {"open": "0.5", "high": "0.6"},
                    {"open": "0.5", "high": "n/a", "low": "0.4"},
                    {"open": "0.5", "high": "nan", "low": "0.4"},
                    {"open": True, "high": "0.6", "low": "0.4"}):
            assert historical._candle_ohl(bad) is None, bad

    def test_price_reads_all_six_and_none_where_missing(self):
        full = {"open": "0.1", "high": "0.3", "low": "0.1", "close": "0.2",
                "mean": "0.15", "previous": "0.1"}
        assert historical._candle_price(full) == (0.1, 0.3, 0.1, 0.2, 0.15, 0.1)
        assert historical._candle_price({"close_dollars": "0.2", "mean": None}) == (
            None, None, None, 0.2, None, None)
        for empty in ({}, None, "x", [], {"close": None, "open": ""}, {"close": "junk"}):
            assert historical._candle_price(empty) is None, empty

    def test_fixed_reads_the_fp_key_first(self):
        assert historical._candle_fixed({"open_interest_fp": "4.5", "open_interest": 9},
                                        "open_interest_fp", "open_interest") == 4.5
        assert historical._candle_fixed({"open_interest": "649.55"},
                                        "open_interest_fp", "open_interest") == 649.55
        assert historical._candle_fixed({"open_interest_fp": "junk", "open_interest": 9},
                                        "open_interest_fp", "open_interest") is None

    def test_a_malformed_optional_field_leaves_the_candle_with_none(self, monkeypatch):
        payload = {"candlesticks": [{
            "end_period_ts": 100,
            "yes_ask": {"close": "0.55", "open": "n/a", "high": "0.6", "low": "0.5"},
            "yes_bid": {"close": "0.53", "open": "0.5", "high": "0.54", "low": "0.5"},
            "price": "not a dict",
            "volume": "3.00",
            "open_interest": "-4",
        }]}
        [candle] = self._parse(monkeypatch, payload)
        assert candle["yes_ask_close"] == 0.55 and candle["volume"] == 3.0
        assert candle["yes_ask_ohl"] is None
        assert candle["yes_bid_ohl"] == (0.5, 0.54, 0.5)
        assert candle["price"] is None
        assert candle["open_interest"] is None

    def test_an_unreadable_ask_or_bid_close_still_drops_the_candle(self, monkeypatch):
        payload = {"candlesticks": [
            {"end_period_ts": 1, "yes_ask": {"open": "0.5", "high": "0.5", "low": "0.5"},
             "yes_bid": {"close": "0.4"}},
            {"end_period_ts": 2, "yes_ask": {"close": "0.5"}, "yes_bid": {"close": "0.4"}},
        ]}
        monkeypatch.setattr(historical, "_historical_get", MagicMock(return_value=payload))
        monkeypatch.setattr(historical.time, "sleep", lambda _s: None)
        candles, raw, dropped = historical._fetch_candle_pages(MagicMock(), "/x", [(0, 1)], 0.0, {})
        assert [c["ts"] for c in candles] == [2] and (raw, dropped) == (2, 1)


class TestCandleCacheV3:
    """The candle cache is one gzipped file per ticker under candlesticks_v3/."""

    def _fetch(self, monkeypatch, tmp_path, use_cache=True):
        monkeypatch.setattr(historical, "_CANDLES_DIR", tmp_path / "candlesticks_v3")
        monkeypatch.setattr(historical.time, "sleep", lambda _s: None)
        return historical.fetch_candlesticks(
            MagicMock(), "T1", open_ts=1786654800 - 3600, close_ts=1786672800,
            use_cache=use_cache, rate_limit_sleep=0.0)

    def test_the_shipped_cache_folder_and_version(self):
        # As the package ships them, before conftest's guards moved both
        # folders into this test's tmp_path
        assert SHIPPED_CACHE_DIR == config.PROJECT_ROOT / "backtest_cache"
        assert SHIPPED_CANDLES_DIR == SHIPPED_CACHE_DIR / "candlesticks_v3"
        assert historical.CANDLESTICK_CACHE_FIELDS_VERSION == 3

    def test_no_test_reads_the_shipped_folders(self, tmp_path):
        # conftest's per-test guard: both folders sit in this test's own
        # tmp_path, the candle folder inside the cache folder as it ships
        assert historical.CACHE_DIR == tmp_path / SHIPPED_CACHE_DIR.name
        assert historical._CANDLES_DIR == historical.CACHE_DIR / SHIPPED_CANDLES_DIR.name

    def test_a_fetch_is_cached_gzipped_and_reread_with_no_request(self, tmp_path, monkeypatch):
        get = MagicMock(return_value=_candle_payload("candles_archive_6h.json"))
        monkeypatch.setattr(historical, "_historical_get", get)
        first = self._fetch(monkeypatch, tmp_path)
        assert get.call_count == 1 and len(first) == 6
        path = tmp_path / "candlesticks_v3" / "T1.json.gz"
        assert path.read_bytes()[:2] == b"\x1f\x8b"          # gzip magic bytes
        assert not (tmp_path / "candlesticks_v3" / "T1.json").exists()
        saved = _read_candle_cache(tmp_path / "candlesticks_v3", "T1")
        assert saved["fields"] == 3 and len(saved["candles"]) == 6
        # Re-read: no request, and equal to what the fetch returned (tuples again)
        again = self._fetch(monkeypatch, tmp_path)
        assert get.call_count == 1
        assert again == first
        assert isinstance(again[1]["yes_ask_ohl"], tuple)

    def test_a_file_in_the_old_candlesticks_folder_is_never_read_or_written(
        self, tmp_path, monkeypatch,
    ):
        old_dir = tmp_path / "candlesticks"
        old_dir.mkdir()
        old = old_dir / "T1.json"
        old.write_text(json.dumps({
            "open_ts": 0, "close_ts": 10**10, "period_interval": 60, "fields": 2,
            "candles": [{"ts": 5, "yes_ask_close": 0.5, "no_ask_close": 0.5, "volume": 1.0}],
        }))
        before = old.read_bytes()
        monkeypatch.setattr(historical, "CACHE_DIR", tmp_path)
        get = MagicMock(return_value=_candle_payload("candles_live_6h.json"))
        monkeypatch.setattr(historical, "_historical_get", get)
        out = self._fetch(monkeypatch, tmp_path)
        assert get.call_count == 1
        assert out[0]["ts"] == 1786654800
        assert old.read_bytes() == before
        assert sorted(f.name for f in old_dir.iterdir()) == ["T1.json"]

    def test_a_truncated_gzip_is_a_miss_with_one_warning(self, tmp_path, monkeypatch, caplog):
        get = MagicMock(return_value=_candle_payload("candles_archive_6h.json"))
        monkeypatch.setattr(historical, "_historical_get", get)
        self._fetch(monkeypatch, tmp_path)
        path = tmp_path / "candlesticks_v3" / "T1.json.gz"
        raw = path.read_bytes()
        path.write_bytes(raw[: len(raw) // 2])
        with caplog.at_level(logging.WARNING):
            out = self._fetch(monkeypatch, tmp_path)
        assert get.call_count == 2 and len(out) == 6
        assert [r.getMessage() for r in caplog.records
                if "Corrupt gzipped JSON cache" in r.getMessage()] == [
            f"Corrupt gzipped JSON cache {path} — treating as cache miss"]
        # Refetched and rewritten whole
        assert len(_read_candle_cache(tmp_path / "candlesticks_v3", "T1")["candles"]) == 6

    def test_a_gz_helper_round_trip_and_miss_cases(self, tmp_path):
        path = tmp_path / "x" / "a.json.gz"
        assert historical._load_gz_json_cache(path) is None
        historical._save_gz_json_cache(path, {"a": [1, 2]})
        assert historical._load_gz_json_cache(path) == {"a": [1, 2]}
        assert not list(path.parent.glob("*.tmp"))
        path.write_bytes(gzip.compress(b"{not json"))
        assert historical._load_gz_json_cache(path) is None


class TestFetchCandlesticks:
    def test_parses_current_dollar_string_close(self, tmp_path, monkeypatch):
        # Current wire format: yes_ask.close is the fixed-point DOLLAR string
        monkeypatch.setattr(historical, "_CANDLES_DIR", tmp_path / "candles")
        _patch_candle_fetch(monkeypatch, 1_700_000_000)
        out = historical.fetch_candlesticks(
            MagicMock(), "T1", open_ts=0, close_ts=2, use_cache=False, rate_limit_sleep=0.0,
        )
        assert out == [{
            "ts": 1_700_000_000,
            "yes_ask_close": pytest.approx(0.55),
            "no_ask_close": pytest.approx(0.47),  # 1 - yes_bid 0.53
            "volume": None,                        # this payload carries no volume
            # The rest of the hourly record: this payload carries only the closes
            "yes_ask_ohl": None,
            "yes_bid_ohl": None,
            "yes_bid_close": pytest.approx(0.53),
            "price": None,
            "open_interest": None,
        }]

    def test_each_candle_keeps_its_hours_volume(self, tmp_path, monkeypatch):
        monkeypatch.setattr(historical, "_CANDLES_DIR", tmp_path / "candles")
        _patch_candle_fetch(monkeypatch, 1_700_000_000, volume="12.00")
        out = historical.fetch_candlesticks(
            MagicMock(), "T1", open_ts=0, close_ts=2, use_cache=False, rate_limit_sleep=0.0,
        )
        assert out[0]["volume"] == 12.0
        # The price keys are the ones they always were
        assert out[0]["ts"] == 1_700_000_000
        assert out[0]["yes_ask_close"] == pytest.approx(0.55)
        assert out[0]["no_ask_close"] == pytest.approx(0.47)

    def test_volume_is_read_from_the_plain_key_and_from_none(self, tmp_path, monkeypatch):
        monkeypatch.setattr(historical, "_CANDLES_DIR", tmp_path / "candles")
        payload = {"candlesticks": [
            {"end_period_ts": 1, "yes_ask": {"close": "0.55"}, "yes_bid": {"close": "0.53"},
             "volume": 4},
            {"end_period_ts": 2, "yes_ask": {"close": "0.55"}, "yes_bid": {"close": "0.53"}},
            {"end_period_ts": 3, "yes_ask": {"close": "0.55"}, "yes_bid": {"close": "0.53"},
             "volume_fp": "-2.00"},
            {"end_period_ts": 4, "yes_ask": {"close": "0.55"}, "yes_bid": {"close": "0.53"},
             "volume_fp": "junk"},
        ]}
        monkeypatch.setattr(historical, "_signed_raw_get",
                            MagicMock(return_value=_raw_resp(payload)))
        out = historical.fetch_candlesticks(
            MagicMock(), "T1", open_ts=0, close_ts=5, use_cache=False, rate_limit_sleep=0.0,
        )
        assert [c["volume"] for c in out] == [4.0, None, None, None]

    def test_a_bad_volume_does_not_drop_the_candle(self, tmp_path, monkeypatch, caplog):
        monkeypatch.setattr(historical, "_CANDLES_DIR", tmp_path / "candles")
        _patch_candle_fetch(monkeypatch, 1_700_000_000, volume="junk")
        with caplog.at_level(logging.WARNING):
            out = historical.fetch_candlesticks(
                MagicMock(), "T1", open_ts=0, close_ts=2, use_cache=False,
                rate_limit_sleep=0.0,
            )
        assert len(out) == 1
        assert not any("dropped" in r.getMessage() for r in caplog.records)

    def test_requests_hourly_period_interval(self, tmp_path, monkeypatch):
        # Regression: daily granularity (period_interval=1440) only emits a
        # candle for markets whose lifespan crosses a UTC midnight boundary,
        # which silently produced zero data for most short-lived Kalshi
        # markets. Must request CANDLESTICK_PERIOD_INTERVAL_MINUTES (60).
        monkeypatch.setattr(historical, "_CANDLES_DIR", tmp_path / "candles")
        mock = _patch_candle_fetch(monkeypatch, 1_700_000_000)
        historical.fetch_candlesticks(
            MagicMock(), "T1", open_ts=0, close_ts=2, use_cache=False, rate_limit_sleep=0.0,
        )
        _, kwargs = mock.call_args
        assert kwargs["period_interval"] == historical.CANDLESTICK_PERIOD_INTERVAL_MINUTES
        assert historical.CANDLESTICK_PERIOD_INTERVAL_MINUTES == 60

    def test_legacy_close_dollars_still_preferred(self, tmp_path, monkeypatch):
        # Pre-drift shape: close_dollars string beside integer-cent close.
        # Regression: reading the cent int fed 1–99 values into the
        # dollar-denominated backtest filters, silently rejecting every candle.
        monkeypatch.setattr(historical, "_CANDLES_DIR", tmp_path / "candles")
        _patch_candle_fetch(monkeypatch, 1_700_000_000, legacy_format=True)
        out = historical.fetch_candlesticks(
            MagicMock(), "T1", open_ts=0, close_ts=2, use_cache=False, rate_limit_sleep=0.0,
        )
        assert out[0]["yes_ask_close"] == pytest.approx(0.55)
        assert out[0]["no_ask_close"] == pytest.approx(0.47)

    def test_malformed_candle_dropped_and_logged(self, tmp_path, monkeypatch, caplog):
        # BS-23: a malformed candle used to be silently swallowed by a bare
        # `except: pass`, so a thinned series was cached as if it were
        # complete with no visible signal. One good candle + one unparseable
        # candle (yes_ask.close is not a number) must keep the good candle,
        # drop the bad one, and log exactly what was dropped.
        monkeypatch.setattr(historical, "_CANDLES_DIR", tmp_path / "candles")
        payload = {"candlesticks": [
            {"end_period_ts": 1_700_000_000,
             "yes_ask": {"close": "0.55"}, "yes_bid": {"close": "0.53"}},
            {"end_period_ts": 1_700_003_600,
             "yes_ask": {"close": "not-a-number"}, "yes_bid": {"close": "0.50"}},
        ]}
        monkeypatch.setattr(historical, "_signed_raw_get",
                            MagicMock(return_value=_raw_resp(payload)))

        with caplog.at_level(logging.WARNING):
            out = historical.fetch_candlesticks(
                MagicMock(), "T1", open_ts=0, close_ts=2, use_cache=False,
                rate_limit_sleep=0.0,
            )

        assert len(out) == 1
        assert out[0]["ts"] == 1_700_000_000
        warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert any("T1" in w and "dropped 1/2 malformed candles" in w for w in warnings)

    def test_clean_candle_series_logs_no_drop_warning(self, tmp_path, monkeypatch, caplog):
        # The flip side of the malformed-candle test: a fully clean series
        # must never emit the drop warning (dropped == 0 is silent).
        monkeypatch.setattr(historical, "_CANDLES_DIR", tmp_path / "candles")
        _patch_candle_fetch(monkeypatch, 1_700_000_000)

        with caplog.at_level(logging.WARNING):
            out = historical.fetch_candlesticks(
                MagicMock(), "T1", open_ts=0, close_ts=2, use_cache=False,
                rate_limit_sleep=0.0,
            )

        assert len(out) == 1
        assert not any("dropped" in r.getMessage() for r in caplog.records)

    def test_cache_hit_skips_api_when_window_covered(self, tmp_path, monkeypatch):
        # A second request for a window already covered by the cached window
        # must not hit the API again.
        monkeypatch.setattr(historical, "_CANDLES_DIR", tmp_path / "candles")
        _patch_candle_fetch(monkeypatch, 1_700_000_000)
        historical.fetch_candlesticks(
            MagicMock(), "T1", open_ts=100, close_ts=200, rate_limit_sleep=0.0,
        )
        fetch2 = _patch_candle_fetch(monkeypatch, 1_700_000_000)
        out = historical.fetch_candlesticks(
            MagicMock(), "T1", open_ts=150, close_ts=180, rate_limit_sleep=0.0,
        )
        assert fetch2.call_count == 0
        assert out[0]["ts"] == 1_700_000_000

    def test_narrower_cached_window_forces_refetch(self, tmp_path, monkeypatch):
        # Regression: a cache built for a LATER backtest start_date (narrower
        # open_ts window) must not be silently reused for an EARLIER
        # start_date — the cached window doesn't cover the newly requested
        # (wider) range, so it's missing candles the caller actually needs.
        monkeypatch.setattr(historical, "_CANDLES_DIR", tmp_path / "candles")
        _patch_candle_fetch(monkeypatch, 1_700_000_000)
        historical.fetch_candlesticks(
            MagicMock(), "T1", open_ts=500, close_ts=1000, rate_limit_sleep=0.0,
        )
        # New request starts EARLIER than the cached window — must refetch
        fetch2 = _patch_candle_fetch(monkeypatch, 1_700_000_000)
        historical.fetch_candlesticks(
            MagicMock(), "T1", open_ts=100, close_ts=1000, rate_limit_sleep=0.0,
        )
        assert fetch2.call_count == 1

    def test_stale_interval_cache_forces_refetch(self, tmp_path, monkeypatch):
        # A saved file of daily candles must not be read as hourly ones. This
        # one covers the time asked for and has the current fields tag, so its
        # period (1440 minutes, a day) is the only thing that rules it out.
        candles_dir = tmp_path / "candles"
        monkeypatch.setattr(historical, "_CANDLES_DIR", candles_dir)
        candles_dir.mkdir(parents=True)
        _write_candle_cache(candles_dir, "T1", {
            "open_ts": 0, "close_ts": 1000, "period_interval": 1440,
            "fields": historical.CANDLESTICK_CACHE_FIELDS_VERSION,
            "candles": [{"ts": 500, "yes_ask_close": 0.5, "no_ask_close": 0.5}],
        })
        fetch = _patch_candle_fetch(monkeypatch, 1_700_000_000)
        out = historical.fetch_candlesticks(
            MagicMock(), "T1", open_ts=100, close_ts=200, rate_limit_sleep=0.0,
        )
        assert fetch.call_count == 1
        assert out[0]["ts"] == 1_700_000_000

    def test_cache_without_the_fields_tag_is_refetched_and_retagged(
        self, tmp_path, monkeypatch,
    ):
        # A file written before candles carried volume covers the window and
        # the period but has no "fields" tag, so it is fetched again once and
        # the rewritten file carries the tag and the volume.
        candles_dir = tmp_path / "candles"
        monkeypatch.setattr(historical, "_CANDLES_DIR", candles_dir)
        candles_dir.mkdir(parents=True)
        _write_candle_cache(candles_dir, "T1", {
            "open_ts": 0, "close_ts": 1000, "period_interval": 60,
            "candles": [{"ts": 500, "yes_ask_close": 0.5, "no_ask_close": 0.5}],
        })
        fetch = _patch_candle_fetch(monkeypatch, 1_700_000_000, volume="9.00")
        out = historical.fetch_candlesticks(
            MagicMock(), "T1", open_ts=100, close_ts=200, rate_limit_sleep=0.0,
        )
        assert fetch.call_count == 1
        assert out[0]["ts"] == 1_700_000_000
        assert out[0]["volume"] == 9.0
        saved = _read_candle_cache(candles_dir, "T1")
        assert saved["fields"] == historical.CANDLESTICK_CACHE_FIELDS_VERSION
        assert saved["candles"][0]["volume"] == 9.0

    def test_cache_under_an_older_fields_version_is_refetched(self, tmp_path, monkeypatch):
        candles_dir = tmp_path / "candles"
        monkeypatch.setattr(historical, "_CANDLES_DIR", candles_dir)
        candles_dir.mkdir(parents=True)
        _write_candle_cache(candles_dir, "T1", {
            "open_ts": 0, "close_ts": 1000, "period_interval": 60,
            "fields": historical.CANDLESTICK_CACHE_FIELDS_VERSION - 1,
            "candles": [{"ts": 500, "yes_ask_close": 0.5, "no_ask_close": 0.5}],
        })
        fetch = _patch_candle_fetch(monkeypatch, 1_700_000_000)
        historical.fetch_candlesticks(
            MagicMock(), "T1", open_ts=100, close_ts=200, rate_limit_sleep=0.0,
        )
        assert fetch.call_count == 1

    def test_a_tagged_cache_is_reused_with_no_request(self, tmp_path, monkeypatch):
        candles_dir = tmp_path / "candles"
        monkeypatch.setattr(historical, "_CANDLES_DIR", candles_dir)
        candles_dir.mkdir(parents=True)
        cached = [{"ts": 500, "yes_ask_close": 0.5, "no_ask_close": 0.5, "volume": 3.0}]
        _write_candle_cache(candles_dir, "T1", {
            "open_ts": 0, "close_ts": 1000, "period_interval": 60,
            "fields": historical.CANDLESTICK_CACHE_FIELDS_VERSION,
            "candles": cached,
        })
        fetch = _patch_candle_fetch(monkeypatch, 1_700_000_000)
        out = historical.fetch_candlesticks(
            MagicMock(), "T1", open_ts=100, close_ts=200, rate_limit_sleep=0.0,
        )
        assert fetch.call_count == 0
        assert out == cached

    def test_a_fetch_writes_the_fields_tag(self, tmp_path, monkeypatch):
        candles_dir = tmp_path / "candles"
        monkeypatch.setattr(historical, "_CANDLES_DIR", candles_dir)
        _patch_candle_fetch(monkeypatch, 1_700_000_000)
        historical.fetch_candlesticks(
            MagicMock(), "T1", open_ts=100, close_ts=200, use_cache=False,
            rate_limit_sleep=0.0,
        )
        saved = _read_candle_cache(candles_dir, "T1")
        assert saved["fields"] == historical.CANDLESTICK_CACHE_FIELDS_VERSION == 3

    def test_legacy_bare_list_cache_is_migrated(self, tmp_path, monkeypatch):
        # Cache files written before the windowed-cache fix are a bare list
        # with no window metadata. They must not be trusted blindly (we can't
        # confirm what range they cover) — the next fetch should refetch and
        # migrate the file to the tagged dict format.
        candles_dir = tmp_path / "candles"
        monkeypatch.setattr(historical, "_CANDLES_DIR", candles_dir)
        candles_dir.mkdir(parents=True)
        _write_candle_cache(candles_dir, "T1",
                            [{"ts": 1, "yes_ask_close": 0.5, "no_ask_close": 0.5}])
        fetch = _patch_candle_fetch(monkeypatch, 1_700_000_000)
        out = historical.fetch_candlesticks(
            MagicMock(), "T1", open_ts=100, close_ts=200, rate_limit_sleep=0.0,
        )
        assert fetch.call_count == 1
        assert out[0]["ts"] == 1_700_000_000

    def test_corrupt_cache_falls_through_to_refetch(self, tmp_path, monkeypatch, caplog):
        # BS-08: the per-ticker cache read used to be a bare json.loads OUTSIDE
        # the fetch try-block, so one truncated file raised straight out of a
        # candlestick worker thread and killed the whole backtest. A damaged
        # file must behave exactly like a cache miss.
        candles_dir = tmp_path / "candles"
        monkeypatch.setattr(historical, "_CANDLES_DIR", candles_dir)
        candles_dir.mkdir(parents=True)
        (candles_dir / "T1.json.gz").write_bytes(b"not a gzip file at all")
        fetch = _patch_candle_fetch(monkeypatch, 1_700_000_000)

        with caplog.at_level(logging.WARNING):
            out = historical.fetch_candlesticks(
                MagicMock(), "T1", open_ts=100, close_ts=200, rate_limit_sleep=0.0,
            )

        assert fetch.call_count == 1
        assert out[0]["ts"] == 1_700_000_000
        assert any("Corrupt gzipped JSON cache" in r.getMessage() for r in caplog.records)
        # The refetch rewrites the file in the current tagged format.
        assert _read_candle_cache(candles_dir, "T1")["candles"] == out

    def test_use_cache_false_still_persists_fetch_to_disk(self, tmp_path, monkeypatch):
        # Regression: use_cache=False (--no-cache) must still refresh the disk
        # cache file, or the whole point of forcing a fresh pull is defeated —
        # the very next default (cached) run would keep loading stale data.
        monkeypatch.setattr(historical, "_CANDLES_DIR", tmp_path / "candles")
        _patch_candle_fetch(monkeypatch, 1_700_000_000)
        historical.fetch_candlesticks(
            MagicMock(), "T1", open_ts=100, close_ts=200, use_cache=False, rate_limit_sleep=0.0,
        )
        fetch2 = _patch_candle_fetch(monkeypatch, 9_999_999_999)
        out = historical.fetch_candlesticks(
            MagicMock(), "T1", open_ts=100, close_ts=200, use_cache=True, rate_limit_sleep=0.0,
        )
        assert fetch2.call_count == 0
        assert out[0]["ts"] == 1_700_000_000

    def test_fetch_failure_logs_one_line_without_header_dump(
        self, tmp_path, monkeypatch, caplog,
    ):
        # TS-02: post-cutoff tickers 404 by design and those failures are
        # deliberately never cached, so this warning is re-paid every run for
        # every such ticker. Logging the SDK exception whole emitted ~900
        # bytes across five lines each time, which rotated the run's own
        # diagnostics out of kalshi_backtest.log.
        monkeypatch.setattr(historical, "_CANDLES_DIR", tmp_path / "candles")
        monkeypatch.setattr(historical, "_signed_raw_get",
                            MagicMock(side_effect=_FakeApiException()))

        with caplog.at_level(logging.WARNING):
            out = historical.fetch_candlesticks(
                MagicMock(), "T1", open_ts=0, close_ts=2, use_cache=False,
                rate_limit_sleep=0.0,
            )

        assert out == []                        # fail-soft contract unchanged
        msgs = [r.getMessage() for r in caplog.records
                if "Candlestick fetch failed" in r.getMessage()]
        assert len(msgs) == 1
        assert "T1" in msgs[0]
        assert "HTTP 404 Not Found" in msgs[0]
        # One physical line, and none of the header dump the SDK's __str__ emits
        assert "\n" not in msgs[0]
        assert "X-Big-Header" not in msgs[0]
        assert "HTTP response headers" not in msgs[0]
        assert len(msgs[0]) < 200
        # Still not cached — a poisoned empty file would silence this ticker
        assert not (tmp_path / "candles" / "T1.json.gz").exists()


_HOUR = 3600
_CAP = historical.CANDLESTICK_MAX_CANDLES_PER_REQUEST
# The longest span one request may cover: one period short of the cap.
_PAGE = (_CAP - 1) * historical.CANDLESTICK_PERIOD_INTERVAL_MINUTES * 60


class _CandleEndpoint:
    """Fake /historical/markets/{ticker}/candlesticks, cap included.

    Holds one candle per hour over [first_ts, last_ts] and, like the real
    endpoint, refuses (HTTP 400) any request that could hold more than
    CANDLESTICK_MAX_CANDLES_PER_REQUEST candles — counted the strict way, with
    both ends inclusive, so a request that passes here passes whichever way the
    real endpoint counts. `start_inclusive` / `end_inclusive` pick which of the
    four undocumented window conventions it serves.
    """

    def __init__(self, first_ts, last_ts, *, start_inclusive=True, end_inclusive=True,
                 fail_on_call=None, fail_status=404):
        self.series = list(range(first_ts, last_ts + 1, _HOUR))
        self.start_inclusive = start_inclusive
        self.end_inclusive = end_inclusive
        self.fail_on_call = fail_on_call or {}
        self.fail_status = fail_status
        self.calls: list[tuple[int, int]] = []

    def served(self, start, end) -> list[int]:
        """The candle timestamps one request for [start, end] returns, cap aside."""
        lo = (lambda t: t >= start) if self.start_inclusive else (lambda t: t > start)
        hi = (lambda t: t <= end) if self.end_inclusive else (lambda t: t < end)
        return [t for t in self.series if lo(t) and hi(t)]

    def __call__(self, _client, _path, **params):
        start, end = params["start_ts"], params["end_ts"]
        self.calls.append((start, end))
        call_no = len(self.calls)
        if self.fail_on_call.get(call_no, 0) > 0:
            self.fail_on_call[call_no] -= 1
            self.calls.pop()  # a refused attempt is retried under the same number
            raise _FakeApiException(self.fail_status, "Injected")
        period = params["period_interval"] * 60
        if (end - start) // period + 1 > _CAP:
            raise _FakeApiException(400, "Bad Request")
        return _raw_resp({"candlesticks": [
            {"end_period_ts": t, "yes_ask": {"close": "0.55"}, "yes_bid": {"close": "0.53"}}
            for t in self.served(start, end)
        ]})


class _TwoCandleEndpoints:
    """Fake archive and live candlestick endpoints, told apart by path.

    `holds` names the endpoints that hold the market ("historical", "live");
    the others answer 404, as the archive does for a market settled after the
    archive cutoff. Each call is recorded as (endpoint name, start_ts, end_ts).
    """

    def __init__(self, first_ts, last_ts, holds, *, fail_status=404):
        self.archive = _CandleEndpoint(first_ts, last_ts)
        self.holds = set(holds)
        self.fail_status = fail_status
        self.calls: list[tuple[str, int, int]] = []

    def __call__(self, client, path, **params):
        if path.startswith(f"{historical._API_PREFIX}/historical/markets/"):
            name = "historical"
        elif path.startswith(f"{historical._API_PREFIX}/series/"):
            name = "live"
            # The live path names the series before the ticker
            assert path.split("/")[-4] == "KXSERIES", path
        else:
            raise AssertionError(f"unexpected path {path}")
        assert path.endswith("/markets/T1/candlesticks"), path
        self.calls.append((name, params["start_ts"], params["end_ts"]))
        if name not in self.holds:
            raise _FakeApiException(self.fail_status, "Not Found"
                                    if self.fail_status == 404 else "Bad Request")
        return self.archive(client, path, **params)


class TestFetchCandlesticksEndpoints:
    """A market that settled after Kalshi's archive cutoff has its candles on
    the live API (/series/{series}/markets/{ticker}/candlesticks), not in the
    archive, which answers 404 for it. fetch_candlesticks asks the endpoint
    live_first names first and the other one on a 404."""

    OPEN = 1_700_000_000 - 1_700_000_000 % _HOUR
    CLOSE = OPEN + 10 * _HOUR

    def _fetch(self, monkeypatch, tmp_path, endpoints, **kw):
        monkeypatch.setattr(historical, "_CANDLES_DIR", tmp_path / "candles")
        monkeypatch.setattr(historical, "_signed_raw_get", endpoints)
        return historical.fetch_candlesticks(
            MagicMock(), "T1", open_ts=kw.pop("open_ts", self.OPEN),
            close_ts=kw.pop("close_ts", self.CLOSE), use_cache=False,
            rate_limit_sleep=0.0, **kw)

    def test_without_a_series_only_the_archive_is_asked(self, monkeypatch, tmp_path):
        endpoints = _TwoCandleEndpoints(self.OPEN, self.CLOSE, holds={"live"})
        out = self._fetch(monkeypatch, tmp_path, endpoints, live_first=True)
        assert out == []
        assert [name for name, *_ in endpoints.calls] == ["historical"]

    def test_live_first_asks_the_live_endpoint_and_stops_there(self, monkeypatch, tmp_path):
        endpoints = _TwoCandleEndpoints(self.OPEN, self.CLOSE, holds={"live"})
        out = self._fetch(monkeypatch, tmp_path, endpoints, series="KXSERIES",
                          live_first=True)
        assert [name for name, *_ in endpoints.calls] == ["live"]
        assert [c["ts"] for c in out] == endpoints.archive.served(self.OPEN, self.CLOSE)
        # Cached like any other fetch: the next run reads it with no request
        cached = _read_candle_cache(tmp_path / "candles", "T1")
        assert cached["candles"] == out

    def test_a_404_from_the_archive_asks_the_live_endpoint(self, monkeypatch, tmp_path):
        # Routed to the archive (the cutoff had not passed it when read), but
        # the archive does not hold it: the live endpoint does
        endpoints = _TwoCandleEndpoints(self.OPEN, self.CLOSE, holds={"live"})
        out = self._fetch(monkeypatch, tmp_path, endpoints, series="KXSERIES",
                          live_first=False)
        assert [name for name, *_ in endpoints.calls] == ["historical", "live"]
        assert len(out) == len(endpoints.archive.served(self.OPEN, self.CLOSE))

    def test_a_404_from_the_live_endpoint_asks_the_archive(self, monkeypatch, tmp_path):
        # The cutoff moved past the market since it was routed: it is archived
        endpoints = _TwoCandleEndpoints(self.OPEN, self.CLOSE, holds={"historical"})
        out = self._fetch(monkeypatch, tmp_path, endpoints, series="KXSERIES",
                          live_first=True)
        assert [name for name, *_ in endpoints.calls] == ["live", "historical"]
        assert len(out) == len(endpoints.archive.served(self.OPEN, self.CLOSE))

    def test_a_404_from_both_is_one_line_naming_both_and_nothing_is_cached(
        self, monkeypatch, tmp_path, caplog,
    ):
        endpoints = _TwoCandleEndpoints(self.OPEN, self.CLOSE, holds=set())
        with caplog.at_level(logging.WARNING):
            out = self._fetch(monkeypatch, tmp_path, endpoints, series="KXSERIES",
                              live_first=True)
        assert out == []
        msgs = [r.getMessage() for r in caplog.records
                if "Candlestick fetch failed" in r.getMessage()]
        assert msgs == ["Candlestick fetch failed for T1: HTTP 404 Not Found "
                        "(live then historical endpoint)"]
        assert not (tmp_path / "candles" / "T1.json.gz").exists()

    def test_any_other_failure_is_final_without_asking_the_other_endpoint(
        self, monkeypatch, tmp_path, caplog,
    ):
        endpoints = _TwoCandleEndpoints(self.OPEN, self.CLOSE, holds=set(),
                                        fail_status=400)
        with caplog.at_level(logging.WARNING):
            out = self._fetch(monkeypatch, tmp_path, endpoints, series="KXSERIES",
                              live_first=True)
        assert out == []
        assert [name for name, *_ in endpoints.calls] == ["live"]
        assert any("HTTP 400 Bad Request (live endpoint)" in r.getMessage()
                   for r in caplog.records)

    def test_a_long_window_is_paged_on_the_live_endpoint_too(self, monkeypatch, tmp_path):
        close = self.OPEN + 400 * 86_400
        endpoints = _TwoCandleEndpoints(self.OPEN, close, holds={"live"})
        out = self._fetch(monkeypatch, tmp_path, endpoints, series="KXSERIES",
                          live_first=True, close_ts=close)
        assert [name for name, *_ in endpoints.calls] == ["live", "live"]
        assert [c["ts"] for c in out] == endpoints.archive.served(self.OPEN, close)

    def test_a_404_on_a_later_page_retries_the_whole_window_on_the_other_endpoint(
        self, monkeypatch, tmp_path,
    ):
        # All-or-nothing per endpoint: the pages the first endpoint did serve
        # are discarded, never stitched to the other endpoint's
        close = self.OPEN + 400 * 86_400
        endpoints = _TwoCandleEndpoints(self.OPEN, close, holds={"historical", "live"})
        endpoints.archive.fail_on_call = {2: 1}  # the archive's second page 404s once
        out = self._fetch(monkeypatch, tmp_path, endpoints, series="KXSERIES",
                          live_first=False, close_ts=close)
        assert [name for name, *_ in endpoints.calls] == [
            "historical", "historical", "live", "live"]
        assert [c["ts"] for c in out] == endpoints.archive.served(self.OPEN, close)


class TestRecentCandles:
    """recent_candles reads a held market's last few days of candles for live
    selling: the live endpoint first and the archive on a 404, parsed exactly
    as fetch_candlesticks parses them, and never read from or written to the
    candle cache, so a live run touches nothing under backtest_cache/. Each
    candle keeps six keys: the end time, the YES and NO asks, the volume, the
    YES bid and the open interest, so a live run holds every candle field the
    pair database reads (the seller reads the end time and the two asks; live
    model scoring reads all six through pair_features.leg_history)."""

    OPEN = 1_700_000_000 - 1_700_000_000 % _HOUR
    CLOSE = OPEN + 72 * _HOUR
    EVENT = "KXSERIES-26OCT08"

    @pytest.fixture(autouse=True)
    def _no_cache(self, monkeypatch, tmp_path):
        """Point every cache path at a fresh folder and make any cache access fail."""
        # Kept so a test can compare with fetch_candlesticks, which caches
        self.real_cache = (historical._load_gz_json_cache, historical._save_gz_json_cache)
        monkeypatch.setattr(historical, "CACHE_DIR", tmp_path / "cache")
        monkeypatch.setattr(historical, "_CANDLES_DIR", tmp_path / "cache" / "candlesticks_v3")

        def refuse(*_args, **_kwargs):
            raise AssertionError("recent_candles touched the candle cache")

        for name in ("_load_json_cache", "_save_json_cache",
                     "_load_gz_json_cache", "_save_gz_json_cache"):
            monkeypatch.setattr(historical, name, refuse)
        yield
        # Nothing was written: not the candle folder, not the cache folder
        assert not (tmp_path / "cache").exists()

    def _recent(self, monkeypatch, endpoints, **kw):
        monkeypatch.setattr(historical, "_signed_raw_get", endpoints)
        return historical.recent_candles(
            MagicMock(), "T1", kw.pop("event_ticker", self.EVENT),
            kw.pop("start_ts", self.OPEN), kw.pop("end_ts", self.CLOSE))

    def test_parses_like_fetch_candlesticks(self, monkeypatch, tmp_path, caplog):
        payload = {"candlesticks": [
            # The live reply's shape: dollar strings under close_dollars, volume_fp
            # and open_interest_fp
            {"end_period_ts": self.OPEN + _HOUR, "volume_fp": "0.00",
             "open_interest_fp": "250.00",
             "yes_ask": {"close_dollars": "0.2000"}, "yes_bid": {"close_dollars": "0.1200"}},
            {"end_period_ts": self.OPEN + 5 * _HOUR, "volume_fp": "3.00",
             "yes_ask": {"close_dollars": "0.4500"}, "yes_bid": {"close_dollars": "0.0050"}},
            # Unparseable: left out and counted, as fetch_candlesticks does
            {"end_period_ts": self.OPEN + 6 * _HOUR,
             "yes_ask": {"close": "x"}, "yes_bid": {"close": "0.10"}},
        ]}
        endpoint = MagicMock(return_value=_raw_resp(payload))
        with caplog.at_level(logging.WARNING):
            recent = self._recent(monkeypatch, endpoint)
        # The second candle names no open interest: it is kept as None, never
        # left out, so every candle carries all six keys
        assert recent == [
            {"ts": self.OPEN + _HOUR, "yes_ask_close": 0.2, "no_ask_close": 0.88,
             "volume": 0.0, "yes_bid_close": 0.12, "open_interest": 250.0},
            {"ts": self.OPEN + 5 * _HOUR, "yes_ask_close": 0.45,
             "no_ask_close": historical.CANDLE_NO_ASK_CEILING, "volume": 3.0,
             "yes_bid_close": 0.005, "open_interest": None},
        ]
        assert "T1: dropped 1/3 malformed candles" in caplog.text
        # Hourly, over the window asked for
        _, params = endpoint.call_args
        assert (params["start_ts"], params["end_ts"]) == (self.OPEN, self.CLOSE)
        assert params["period_interval"] == historical.CANDLESTICK_PERIOD_INTERVAL_MINUTES
        # fetch_candlesticks reads the same reply to the same candles
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(historical, "_load_gz_json_cache", self.real_cache[0])
            mp.setattr(historical, "_save_gz_json_cache", self.real_cache[1])
            mp.setattr(historical, "_CANDLES_DIR", tmp_path / "elsewhere")
            mp.setattr(historical, "_signed_raw_get",
                       MagicMock(return_value=_raw_resp(payload)))
            cached = historical.fetch_candlesticks(
                MagicMock(), "T1", self.OPEN, self.CLOSE, use_cache=False,
                rate_limit_sleep=0.0, series="KXSERIES", live_first=True)
        # recent_candles keeps six keys, every candle field the pair database
        # reads: the end time, both asks, the volume, the YES bid and the open
        # interest (the seller reads the end time and the two asks; live model
        # scoring, model_live, reads all six through leg_history); the rest
        # of the hourly record (the hour's price ranges and traded prices) is
        # fetch_candlesticks' alone
        assert all(set(c) == {"ts", "yes_ask_close", "no_ask_close", "volume",
                              "yes_bid_close", "open_interest"} for c in recent)
        assert recent == [{k: c[k] for k in recent[0]} for c in cached]

    def test_asks_the_live_endpoint_first_and_stops_there(self, monkeypatch):
        endpoints = _TwoCandleEndpoints(self.OPEN, self.CLOSE, holds={"live", "historical"})
        out = self._recent(monkeypatch, endpoints)
        assert [name for name, *_ in endpoints.calls] == ["live"]
        assert [c["ts"] for c in out] == endpoints.archive.served(self.OPEN, self.CLOSE)

    def test_a_404_from_the_live_endpoint_asks_the_archive(self, monkeypatch):
        endpoints = _TwoCandleEndpoints(self.OPEN, self.CLOSE, holds={"historical"})
        out = self._recent(monkeypatch, endpoints)
        assert [name for name, *_ in endpoints.calls] == ["live", "historical"]
        assert [c["ts"] for c in out] == endpoints.archive.served(self.OPEN, self.CLOSE)

    def test_another_failure_gives_none_in_one_line_without_the_archive(
        self, monkeypatch, caplog,
    ):
        endpoints = _TwoCandleEndpoints(self.OPEN, self.CLOSE, holds=set(), fail_status=400)
        with caplog.at_level(logging.WARNING):
            assert self._recent(monkeypatch, endpoints) is None
        assert [name for name, *_ in endpoints.calls] == ["live"]
        msgs = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert msgs == ["Recent candles could not be read for T1: HTTP 400 Bad Request "
                        "(live endpoint)"]

    def test_a_404_from_both_gives_none(self, monkeypatch, caplog):
        endpoints = _TwoCandleEndpoints(self.OPEN, self.CLOSE, holds=set())
        with caplog.at_level(logging.WARNING):
            assert self._recent(monkeypatch, endpoints) is None
        msgs = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert msgs == ["Recent candles could not be read for T1: HTTP 404 Not Found "
                        "(live then historical endpoint)"]

    def test_a_failure_on_a_later_page_names_the_request(self, monkeypatch, caplog):
        close = self.OPEN + 400 * 86_400
        endpoints = _TwoCandleEndpoints(self.OPEN, close, holds={"live"}, fail_status=400)
        # The live endpoint holds the market, but its second page is refused
        endpoints.archive.fail_on_call = {2: 1}
        endpoints.archive.fail_status = 400
        with caplog.at_level(logging.WARNING):
            assert self._recent(monkeypatch, endpoints, end_ts=close) is None
        assert ("Recent candles could not be read for T1: HTTP 400 Injected "
                "(request 2 of 2) (live endpoint)") in caplog.text

    def test_no_candles_in_the_window_is_an_empty_list(self, monkeypatch):
        endpoint = MagicMock(return_value=_raw_resp({"candlesticks": []}))
        assert self._recent(monkeypatch, endpoint) == []

    @pytest.mark.parametrize("end", [None, "1700003600", True, 1_700_003_600.0, [1]])
    def test_a_candle_with_no_integer_end_time_gives_none(self, monkeypatch, caplog, end):
        # The shared parser copies the end time as sent, and bid_before would
        # raise comparing a null with a moment; the reply is not used at all
        payload = {"candlesticks": [
            {"end_period_ts": self.OPEN + _HOUR, "volume_fp": "0.00",
             "yes_ask": {"close_dollars": "0.2000"}, "yes_bid": {"close_dollars": "0.1200"}},
            {"end_period_ts": end, "volume_fp": "0.00",
             "yes_ask": {"close_dollars": "0.3000"}, "yes_bid": {"close_dollars": "0.2200"}},
        ]}
        endpoint = MagicMock(return_value=_raw_resp(payload))
        with caplog.at_level(logging.WARNING):
            assert self._recent(monkeypatch, endpoint) is None
        msgs = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert msgs == ["Recent candles could not be read for T1: 1 of 2 candles have an "
                        "end time that is not an integer number of seconds"]

    def test_a_long_window_is_paged(self, monkeypatch):
        close = self.OPEN + 400 * 86_400
        endpoints = _TwoCandleEndpoints(self.OPEN, close, holds={"live"})
        out = self._recent(monkeypatch, endpoints, end_ts=close)
        assert [name for name, *_ in endpoints.calls] == ["live", "live"]
        assert [c["ts"] for c in out] == endpoints.archive.served(self.OPEN, close)

    def test_without_a_series_only_the_archive_is_asked(self, monkeypatch):
        endpoints = _TwoCandleEndpoints(self.OPEN, self.CLOSE, holds={"historical"})
        out = self._recent(monkeypatch, endpoints, event_ticker=None)
        assert [name for name, *_ in endpoints.calls] == ["historical"]
        assert len(out) == len(endpoints.archive.served(self.OPEN, self.CLOSE))

    def test_each_request_pauses_for_the_configured_time(self, monkeypatch):
        sleeps: list = []
        monkeypatch.setattr(historical.time, "sleep", sleeps.append)
        endpoints = _TwoCandleEndpoints(self.OPEN, self.CLOSE, holds={"historical"})
        self._recent(monkeypatch, endpoints)
        # The failed live request, then the archive's one request
        assert sleeps == [historical.RECENT_CANDLES_RATE_LIMIT_SLEEP_SECONDS] * 2
        assert historical.RECENT_CANDLES_RATE_LIMIT_SLEEP_SECONDS == 0.05


class TestCandleRequestWindows:
    """historical._candle_request_windows: one request unless the window is
    longer than the endpoint serves, then overlapping requests within the cap."""

    def test_a_window_that_fits_is_one_unchanged_request(self):
        assert historical._candle_request_windows(1_000, 1_000 + _PAGE) == [
            (1_000, 1_000 + _PAGE)]
        assert historical._candle_request_windows(0, 2) == [(0, 2)]

    def test_a_degenerate_window_is_passed_through(self):
        assert historical._candle_request_windows(500, 100) == [(500, 100)]

    @pytest.mark.parametrize("span", [_PAGE + 1, 2 * _PAGE, 400 * 86_400, 15_527 * _HOUR])
    def test_a_longer_window_is_covered_by_overlapping_requests_within_the_cap(self, span):
        open_ts = 1_700_000_000
        windows = historical._candle_request_windows(open_ts, open_ts + span)
        assert len(windows) >= 2
        assert windows[0][0] == open_ts
        assert windows[-1][1] == open_ts + span
        for (s1, e1), (s2, _e2) in zip(windows, windows[1:], strict=False):
            # Each request stays within the cap, and the next one starts one
            # candle period before this one ends.
            assert 0 < e1 - s1 <= _PAGE
            assert s2 == e1 - _HOUR
        assert 0 < windows[-1][1] - windows[-1][0] <= _PAGE


class TestFetchCandlesticksPaging:
    """The candlestick endpoint refuses a request spanning more than 5,000
    candles (HTTP 400), and fetch_candlesticks used to send every window as ONE
    request, so any window longer than ~208 days of hourly candles came back
    as "no candles". A longer window is now paged and merged."""

    OPEN = 1_700_000_000 - 1_700_000_000 % _HOUR

    def _fetch(self, monkeypatch, tmp_path, endpoint, open_ts, close_ts, **kw):
        monkeypatch.setattr(historical, "_CANDLES_DIR", tmp_path / "candles")
        monkeypatch.setattr(historical, "_signed_raw_get", endpoint)
        return historical.fetch_candlesticks(
            MagicMock(), "T1", open_ts=open_ts, close_ts=close_ts,
            rate_limit_sleep=0.0, **kw)

    def test_the_fake_endpoint_refuses_one_request_for_the_whole_window(self):
        # The premise of every test below: one GET for this window is a 400.
        close = self.OPEN + 400 * 86_400
        endpoint = _CandleEndpoint(self.OPEN, close)
        with pytest.raises(_FakeApiException):
            endpoint(None, "", start_ts=self.OPEN, end_ts=close, period_interval=60)

    @pytest.mark.parametrize("start_inclusive", [True, False])
    @pytest.mark.parametrize("end_inclusive", [True, False])
    def test_a_long_window_returns_exactly_what_one_uncapped_request_would(
        self, monkeypatch, tmp_path, start_inclusive, end_inclusive,
    ):
        close = self.OPEN + 400 * 86_400  # 9,600 hourly candles, ~2 caps
        endpoint = _CandleEndpoint(self.OPEN, close, start_inclusive=start_inclusive,
                                   end_inclusive=end_inclusive)
        out = self._fetch(monkeypatch, tmp_path, endpoint, self.OPEN, close,
                          use_cache=False)

        assert len(endpoint.calls) == 2
        # Every candle one request would have served, once each, ascending
        assert [c["ts"] for c in out] == endpoint.served(self.OPEN, close)
        assert out[0]["yes_ask_close"] == pytest.approx(0.55)
        # Cached ONCE, under the whole window
        cached = _read_candle_cache(tmp_path / "candles", "T1")
        assert (cached["open_ts"], cached["close_ts"]) == (self.OPEN, close)
        assert cached["candles"] == out

    def test_a_window_that_fits_is_still_one_request_with_the_same_parameters(
        self, monkeypatch, tmp_path,
    ):
        close = self.OPEN + _PAGE
        endpoint = _CandleEndpoint(self.OPEN, close)
        out = self._fetch(monkeypatch, tmp_path, endpoint, self.OPEN, close,
                          use_cache=False)
        assert endpoint.calls == [(self.OPEN, close)]
        assert len(out) == _CAP

    def test_the_longest_measured_market_span_is_fetched_whole(self, monkeypatch, tmp_path):
        # 15,527 hours: the longest open-to-close-plus-a-day span among the
        # DR-73 calibration corpus's 3,704 time-series legs, and one of the
        # 115 that no single request could serve.
        close = self.OPEN + 15_527 * _HOUR
        endpoint = _CandleEndpoint(self.OPEN, close)
        out = self._fetch(monkeypatch, tmp_path, endpoint, self.OPEN, close,
                          use_cache=False)
        assert len(endpoint.calls) == 4
        assert [c["ts"] for c in out] == endpoint.served(self.OPEN, close)

    def test_a_cached_paged_window_is_served_without_any_request(self, monkeypatch, tmp_path):
        close = self.OPEN + 400 * 86_400
        first = self._fetch(monkeypatch, tmp_path, _CandleEndpoint(self.OPEN, close),
                            self.OPEN, close)
        again = _CandleEndpoint(self.OPEN, close)
        assert self._fetch(monkeypatch, tmp_path, again, self.OPEN, close) == first
        assert again.calls == []

    def test_a_failed_later_request_returns_nothing_and_caches_nothing(
        self, monkeypatch, tmp_path, caplog,
    ):
        close = self.OPEN + 400 * 86_400
        endpoint = _CandleEndpoint(self.OPEN, close, fail_on_call={2: 1})
        with caplog.at_level(logging.WARNING):
            out = self._fetch(monkeypatch, tmp_path, endpoint, self.OPEN, close,
                              use_cache=False)

        # All-or-nothing: the first request's candles are NOT returned or
        # cached as if they were the whole window.
        assert out == []
        assert not (tmp_path / "candles" / "T1.json.gz").exists()
        msgs = [r.getMessage() for r in caplog.records
                if "Candlestick fetch failed" in r.getMessage()]
        assert len(msgs) == 1
        assert "T1" in msgs[0] and "HTTP 404" in msgs[0]
        assert msgs[0].endswith("(request 2 of 2)")

    def test_a_single_request_failure_keeps_its_exact_line(self, monkeypatch, tmp_path, caplog):
        close = self.OPEN + 10 * _HOUR
        endpoint = _CandleEndpoint(self.OPEN, close, fail_on_call={1: 1})
        with caplog.at_level(logging.WARNING):
            assert self._fetch(monkeypatch, tmp_path, endpoint, self.OPEN, close,
                               use_cache=False) == []
        msgs = [r.getMessage() for r in caplog.records
                if "Candlestick fetch failed" in r.getMessage()]
        assert msgs == ["Candlestick fetch failed for T1: HTTP 404 Injected"]

    def test_each_request_is_retried_on_a_transient_error(self, monkeypatch, tmp_path):
        # Every request goes through _historical_get's api_call_with_retry, so
        # a 503 on the SECOND request is backed off and retried rather than
        # failing the whole window.
        from kalshi_betting import _http
        sleeps: list[float] = []
        monkeypatch.setattr(_http.time, "sleep", sleeps.append)
        close = self.OPEN + 400 * 86_400
        endpoint = _CandleEndpoint(self.OPEN, close, fail_on_call={2: 1}, fail_status=503)
        out = self._fetch(monkeypatch, tmp_path, endpoint, self.OPEN, close,
                          use_cache=False)
        assert [c["ts"] for c in out] == endpoint.served(self.OPEN, close)
        assert any(s > 0 for s in sleeps)  # the retry backed off

    def test_malformed_candles_are_counted_across_every_request(
        self, monkeypatch, tmp_path, caplog,
    ):
        close = self.OPEN + 400 * 86_400
        endpoint = _CandleEndpoint(self.OPEN, close)
        bad_ts = {self.OPEN, close}  # one in the first request, one in the last

        def _with_bad(client, path, **params):
            resp = endpoint(client, path, **params)
            payload = json.loads(resp.data)
            for c in payload["candlesticks"]:
                if c["end_period_ts"] in bad_ts:
                    c["yes_ask"] = {"close": "not-a-number"}
            return _raw_resp(payload)

        with caplog.at_level(logging.WARNING):
            out = self._fetch(monkeypatch, tmp_path, _with_bad, self.OPEN, close,
                              use_cache=False)
        served = endpoint.served(self.OPEN, close)
        assert [c["ts"] for c in out] == [t for t in served if t not in bad_ts]
        # One line for the whole window; the raw count includes the overlap's
        # repeats, which is what the requests actually returned.
        raw = sum(len(endpoint.served(s, e)) for s, e in endpoint.calls)
        warnings = [r.getMessage() for r in caplog.records if "malformed" in r.getMessage()]
        assert warnings == [f"T1: dropped 2/{raw} malformed candles"]


class TestMergeCandlePages:
    def test_sorts_ascending_and_keeps_the_first_copy_of_a_repeat(self):
        a = {"ts": 2, "src": "first"}
        b = {"ts": 2, "src": "second"}
        merged = historical._merge_candle_pages(
            [{"ts": 1}, a, {"ts": 3}, b, {"ts": 0}])
        assert [c["ts"] for c in merged] == [0, 1, 2, 3]
        assert merged[2] is a


class TestExceptionSummary:
    """_exception_summary: one line, never the SDK's header dump (TS-02)."""

    def test_prefers_the_reason_attribute(self):
        # The SDK exception's own first line is only "(404)" — the useful half
        # is `reason`, which is why it is preferred over str(exc).
        assert historical._exception_summary(_FakeApiException()) == "Not Found"

    def test_falls_back_to_the_message_for_a_plain_exception(self):
        # A non-API failure (a parse error, a KeyError) carries no `reason`;
        # reducing it to its class name alone would throw away the diagnosis.
        assert historical._exception_summary(ValueError("bad payload")) == "bad payload"

    def test_falls_back_to_the_class_name_when_there_is_no_text(self):
        assert historical._exception_summary(ValueError()) == "ValueError"

    def test_keeps_only_the_first_line(self):
        assert historical._exception_summary(
            ValueError("first line\nsecond line\nthird")) == "first line"

    def test_truncates_at_the_limit(self):
        summary = historical._exception_summary(ValueError("y" * 500))
        assert len(summary) == 120
        assert summary == "y" * 120

    def test_limit_is_configurable(self):
        assert historical._exception_summary(ValueError("y" * 500), limit=10) == "y" * 10

    def test_never_raises_even_on_a_pathological_exception(self):
        # Every caller invokes this from INSIDE an `except` block on a
        # per-ticker path, and a _fetch_candles_parallel worker exception kills
        # the whole backtest by that function's deliberate design — so a
        # rendering failure here must degrade to the class name, never escape.
        class ExplodingStr(Exception):
            def __str__(self):
                raise RuntimeError("__str__ is broken")

        class ExplodingReason(Exception):
            @property
            def reason(self):
                raise RuntimeError("reason is broken")

        assert historical._exception_summary(ExplodingStr()) == "ExplodingStr"
        assert historical._exception_summary(ExplodingReason()) == "ExplodingReason"


class TestArchivePhaseSkippedWhenProvablyEmpty:
    """
    TS-25: the archive holds only markets that settled BEFORE the cutoff, so a
    window starting at or after it cannot contain a single archive record. The
    phase still ran the cursor-synthesis probe and a walk below start_date to
    prove that, costing ~18 seconds and ~50,000 parsed records on every
    post-cutoff run.
    """

    @staticmethod
    def _ts(iso: str) -> int:
        from datetime import datetime
        return int(datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp())

    def test_no_request_is_made_when_the_window_starts_at_the_cutoff(
        self, monkeypatch, caplog,
    ):
        def _boom(*a, **k):
            raise AssertionError("no archive request may be made")

        monkeypatch.setattr(historical, "_signed_raw_get", _boom)
        cutoff = self._ts("2026-06-04T00:00:00Z")
        with caplog.at_level(logging.INFO):
            slices = historical._fetch_archive_phase(
                MagicMock(), cutoff, cutoff, {"limit": 1000},
            )
        assert slices == []
        assert "Historical archive phase skipped" in caplog.text

    def test_no_request_is_made_when_the_window_starts_after_the_cutoff(
        self, monkeypatch, caplog,
    ):
        def _boom(*a, **k):
            raise AssertionError("no archive request may be made")

        monkeypatch.setattr(historical, "_signed_raw_get", _boom)
        with caplog.at_level(logging.INFO):
            slices = historical._fetch_archive_phase(
                MagicMock(),
                self._ts("2026-07-01T00:00:00Z"),
                self._ts("2026-06-04T00:00:00Z"),
                {"limit": 1000},
            )
        assert slices == []
        assert "Historical archive phase skipped" in caplog.text

    def test_a_pre_cutoff_window_still_runs_the_phase(self, monkeypatch, caplog):
        # GUARD: the skip must be exact. A window that genuinely overlaps the
        # archive still does the work — proved by the synthesis probe firing.
        probed = []
        monkeypatch.setattr(
            historical, "_archive_cursor_synthesis_ok",
            lambda *a, **k: probed.append(True) or False,
        )
        monkeypatch.setattr(
            historical, "_fetch_archive_sequential", lambda *a, **k: [],
        )
        with caplog.at_level(logging.INFO):
            historical._fetch_archive_phase(
                MagicMock(),
                self._ts("2026-06-01T00:00:00Z"),
                self._ts("2026-06-04T00:00:00Z"),
                {"limit": 1000},
            )
        assert probed == [True]
        assert "Historical archive phase skipped" not in caplog.text


class TestEventTitlesReturnsMergedView:
    """
    TS-11: _load_or_build_event_titles wrote `merged` to disk but returned
    `cached` — this run's resolution alone. Under --no-cache every ticker the
    listings missed and the EVENT_TITLE_FALLBACK_MAX_LOOKUPS cap skipped came
    back as the "" poison pill even though disk held a real title. Measured:
    771,601 unresolved against a 5,000 cap, so ~99% of stragglers. Those
    markets then group by market title alone, with no event title in their
    grouping key — the direction that puts two unrelated events' markets in
    one group.
    """

    def test_accumulator_answers_a_ticker_this_run_could_not_resolve(
        self, isolated_cache, monkeypatch,
    ):
        isolated_cache.write_text(json.dumps({"E1": "Real Title", "E2": "Other"}))
        client = _make_client_with_event_pages(non_mve_pages=[], mve_pages=[])
        _patch_single_event_lookups(monkeypatch, single_failures={"E1"})

        result = historical._load_or_build_event_titles(
            client, {"E1"}, use_cache=False,
        )
        assert result == {"E1": "Real Title"}

    def test_result_is_restricted_to_the_requested_tickers(
        self, isolated_cache, monkeypatch,
    ):
        # GUARD: the accumulator is a cross-run store of every ticker ever
        # resolved. Returning it whole would hand a caller asking about one
        # ticker hundreds of thousands of unrelated entries.
        isolated_cache.write_text(json.dumps({"E1": "Real Title", "E2": "Other"}))
        client = _make_client_with_event_pages(non_mve_pages=[], mve_pages=[])
        _patch_single_event_lookups(monkeypatch, single_failures={"E1"})

        result = historical._load_or_build_event_titles(
            client, {"E1"}, use_cache=False,
        )
        assert set(result) == {"E1"}

    def test_a_ticker_nobody_has_ever_resolved_still_maps_to_the_pill(
        self, isolated_cache, monkeypatch,
    ):
        # GUARD: the merge must not invent titles. An unresolved ticker with no
        # disk entry keeps poison-pill semantics.
        isolated_cache.write_text(json.dumps({"E1": "Real Title"}))
        client = _make_client_with_event_pages(non_mve_pages=[], mve_pages=[])
        _patch_single_event_lookups(monkeypatch, single_failures={"UNKNOWN"})

        result = historical._load_or_build_event_titles(
            client, {"UNKNOWN"}, use_cache=False,
        )
        assert result == {"UNKNOWN": ""}

    def test_the_substitution_is_counted_in_the_log(
        self, isolated_cache, monkeypatch, caplog,
    ):
        isolated_cache.write_text(json.dumps({"E1": "Real Title"}))
        client = _make_client_with_event_pages(non_mve_pages=[], mve_pages=[])
        _patch_single_event_lookups(monkeypatch, single_failures={"E1"})

        with caplog.at_level(logging.INFO):
            historical._load_or_build_event_titles(client, {"E1"}, use_cache=False)
        assert "1 of this run's tickers answered from the accumulator" in caplog.text


class TestEventTitleAccumulatorBound:
    """
    DR-51 / DR-42: the event-title accumulator stores genuine answers only.

    Before DR-51 every ticker the per-ticker fallback's cap skipped was stored
    as "" — tickers nobody ever looked up — so one fresh 7-day run
    (2026-09-24) grew backtest_cache/event_titles.json from 3,996,906 to
    7,986,570 keys, 7,918,449 of them KXMVE combo tickers mapped to "", and
    every later fetch parsed the whole file and held two full copies of it.
    The one sorted cap also spent its 5,000 lookups on whatever sorted first,
    so a non-combo event sorting after "KXMVE" was skipped along with millions
    of combos. And the closing summary counted the whole seeded accumulator as
    "this run" (DR-42). These tests pin what replaced all of it: deferred
    tickers are not stored, a genuine failure still is, the cap goes to
    non-combo tickers first, lookups are paced, the accumulator is merged in
    place and rewritten only when it changed, the summary counts this call, and
    the legacy file is migrated exactly once.
    """

    @staticmethod
    def _combo(n: int) -> str:
        return f"KXMVECROSSCATEGORY-SHARD1-S{n:04d}"

    def test_deferred_tickers_are_not_stored_and_a_later_run_takes_the_next_slice(
        self, isolated_cache, monkeypatch,
    ):
        monkeypatch.setattr(historical, "EVENT_TITLE_FALLBACK_MAX_LOOKUPS", 3)
        client = _make_client_with_event_pages(non_mve_pages=[], mve_pages=[])
        wanted = {f"E{i:02d}" for i in range(7)}
        fallback = _patch_single_event_lookups(
            monkeypatch, single_lookups={t: f"Title {t}" for t in wanted},
        )

        historical._load_or_build_event_titles(client, wanted)
        assert set(json.loads(isolated_cache.read_text())) == {"E00", "E01", "E02"}

        # The deferred four are unknown, not pilled, so the next run looks
        # them up — the sorted cap reaching the next slice.
        second = historical._load_or_build_event_titles(
            _make_client_with_event_pages(non_mve_pages=[], mve_pages=[]), wanted,
        )
        assert fallback.call_count == 6
        assert set(json.loads(isolated_cache.read_text())) == {
            "E00", "E01", "E02", "E03", "E04", "E05",
        }
        assert second["E05"] == "Title E05" and second["E06"] == ""

    def test_a_genuine_failure_is_still_stored_beside_deferred_tickers(
        self, isolated_cache, monkeypatch,
    ):
        # GUARD: only the never-looked-up tickers lose their pill. A lookup
        # that was made and FAILED is a genuine answer and is stored, so it is
        # not re-paid every run.
        monkeypatch.setattr(historical, "EVENT_TITLE_FALLBACK_MAX_LOOKUPS", 2)
        client = _make_client_with_event_pages(non_mve_pages=[], mve_pages=[])
        _patch_single_event_lookups(
            monkeypatch, single_lookups={"E00": "Title E00"},
            single_failures={"E01"},
        )
        historical._load_or_build_event_titles(client, {"E00", "E01", "E02"})
        assert json.loads(isolated_cache.read_text()) == {
            "E00": "Title E00", "E01": "",
        }

    def test_over_the_cap_the_lookups_go_to_non_combo_tickers(
        self, isolated_cache, monkeypatch, caplog,
    ):
        # M5 on the 2026-09-24 run: one sorted list spent the whole cap on the
        # tickers before "KXMVE" plus the head of the combo block, so
        # KXNFLEVERYWEEKCOMPETE-27 (sorting after it) was skipped and its 34
        # markets went untitled. Non-combo tickers now take the cap first, and
        # combos — whose titles have no measured effect on pairing — are
        # deferred whole, under every KXMVE* prefix (scanner.event_series).
        monkeypatch.setattr(historical, "EVENT_TITLE_FALLBACK_MAX_LOOKUPS", 3)
        combos = {self._combo(i) for i in range(4)} | {
            "KXMVESPORTSMULTIGAMEEXTENDED-SHARD1-S0001",
        }
        non_combo = {"AAA-26", "KXNFLEVERYWEEKCOMPETE-27", "KXPRIMARYTURNOUT-26"}
        client = _make_client_with_event_pages(non_mve_pages=[], mve_pages=[])
        looked_up: list[str] = []

        def fake_signed_get(_client, path, **_params):
            tkr = path.rsplit("/", 1)[-1]
            looked_up.append(tkr)
            return _raw_resp({"event": {"title": f"Title {tkr}"}})

        monkeypatch.setattr(historical, "_signed_raw_get",
                            MagicMock(side_effect=fake_signed_get))
        with caplog.at_level(logging.INFO):
            result = historical._load_or_build_event_titles(client, combos | non_combo)

        assert sorted(looked_up) == sorted(non_combo)
        assert all(result[t] == f"Title {t}" for t in non_combo)
        assert all(result[t] == "" for t in combos)
        # Every non-combo fit, so nothing pairing-relevant was lost: INFO, not
        # WARNING — a line that fires on every bulk window must not warn.
        assert "deferring the 5 combo (KXMVE-family) tickers" in caplog.text
        assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
        # And no combo was stored.
        assert set(json.loads(isolated_cache.read_text())) == non_combo

    def test_under_the_cap_every_ticker_is_looked_up_combos_included(
        self, isolated_cache, monkeypatch,
    ):
        # GUARD: the combo deferral applies only when the miss set does not
        # fit. Under the cap nothing changes from before DR-51.
        monkeypatch.setattr(historical, "EVENT_TITLE_FALLBACK_MAX_LOOKUPS", 10)
        wanted = {self._combo(i) for i in range(3)} | {"AAA-26", "ZZZ-26"}
        client = _make_client_with_event_pages(non_mve_pages=[], mve_pages=[])
        fallback = _patch_single_event_lookups(
            monkeypatch, single_lookups={t: f"Title {t}" for t in wanted},
        )
        result = historical._load_or_build_event_titles(client, wanted)
        assert fallback.call_count == 5
        assert result == {t: f"Title {t}" for t in wanted}

    def test_every_lookup_is_paced_success_or_failure(self, isolated_cache, monkeypatch):
        monkeypatch.setattr(historical, "EVENT_TITLE_FALLBACK_RATE_LIMIT_SLEEP_SECONDS",
                            0.125)
        sleeps: list[float] = []
        monkeypatch.setattr(historical.time, "sleep", sleeps.append)
        client = _make_client_with_event_pages(non_mve_pages=[], mve_pages=[])
        _patch_single_event_lookups(
            monkeypatch, single_lookups={"E1": "One", "E2": "Two", "E3": "Three"},
            single_failures={"E4"},
        )
        historical._load_or_build_event_titles(client, {"E1", "E2", "E3", "E4"})
        assert sleeps == [0.125] * 4

    def test_the_summary_counts_this_call_with_the_cache_on(
        self, isolated_cache, monkeypatch, caplog,
    ):
        # DR-42: with use_cache on, the old line reported the whole seeded
        # accumulator as "N this run" (7,986,570 on the 2026-09-24 run, which
        # resolved at most ~7,525) and "0 answered from the accumulator" by
        # construction. The five counts now partition the request.
        monkeypatch.setattr(historical, "EVENT_TITLE_FALLBACK_MAX_LOOKUPS", 2)
        isolated_cache.write_text(json.dumps(
            {"D1": "Disk Title", "D2": "", "OTHER": "Unrelated"}))
        client = _make_client_with_event_pages(
            non_mve_pages=[[("L1", "Listed Title")]], mve_pages=[])
        _patch_single_event_lookups(
            monkeypatch, single_lookups={"N1": "Looked Up"},
            single_failures={"N2"},
        )
        with caplog.at_level(logging.INFO):
            result = historical._load_or_build_event_titles(
                client, {"D1", "D2", "L1", "N1", "N2", "N3"})

        assert result == {"D1": "Disk Title", "D2": "", "L1": "Listed Title",
                          "N1": "Looked Up", "N2": "", "N3": ""}
        assert (
            "Event titles for 6 requested tickers: 2 resolved by this run (1 from "
            "the bulk listings, 1 from per-ticker lookups), 1 of this run's "
            "tickers answered from the accumulator, 3 untitled (2 recorded as "
            "unresolvable, 1 deferred and not stored). Accumulator: 3 -> 6 "
            "entries."
        ) in caplog.text

    def test_the_accumulator_is_merged_in_place_not_copied(
        self, isolated_cache, monkeypatch,
    ):
        # The old code held the parsed file, a full seed copy and a full merge
        # copy at once — the title phase's peak on a fresh fetch. The object
        # loaded must be the object saved.
        isolated_cache.write_text("{}")
        loaded = {"D1": "Disk Title"}
        monkeypatch.setattr(historical, "_read_title_file",
                            lambda _path: (loaded, historical._TITLE_FILE_OK, ""))
        saved: list = []
        monkeypatch.setattr(historical, "_save_json_cache",
                            lambda path, data: saved.append((path, data)))
        client = _make_client_with_event_pages(
            non_mve_pages=[[("L1", "Listed Title")]], mve_pages=[])
        _patch_single_event_lookups(monkeypatch)

        historical._load_or_build_event_titles(client, {"D1", "L1"})

        assert len(saved) == 1
        assert saved[0][0] == isolated_cache
        assert saved[0][1] is loaded
        assert loaded == {"D1": "Disk Title", "L1": "Listed Title"}

    def test_an_unchanged_accumulator_is_not_rewritten(self, isolated_cache, monkeypatch):
        isolated_cache.write_text(json.dumps({"D1": "Disk Title", "D2": ""}))
        saves: list = []
        monkeypatch.setattr(historical, "_save_json_cache",
                            lambda path, data: saves.append(path))
        client = _make_client_with_event_pages(non_mve_pages=[], mve_pages=[])
        result = historical._load_or_build_event_titles(client, {"D1", "D2"})
        assert result == {"D1": "Disk Title", "D2": ""}
        assert saves == []

    def test_an_empty_request_reads_nothing(self, isolated_cache, monkeypatch):
        legacy = isolated_cache.with_name("event_titles.json")
        legacy.write_text(json.dumps({"A": "Title A", "B": ""}))
        client = _make_client_with_event_pages(non_mve_pages=[], mve_pages=[])
        assert historical._load_or_build_event_titles(client, set()) == {}
        assert legacy.exists() and not isolated_cache.exists()

    def test_the_legacy_file_is_migrated_once_keeping_exactly_its_titles(
        self, isolated_cache, monkeypatch, caplog,
    ):
        legacy = isolated_cache.with_name("event_titles.json")
        legacy.write_text(json.dumps({
            "A": "Title A", "B": "", self._combo(1): "", "D": "Title D", "E": 5,
        }))
        client = _make_client_with_event_pages(
            non_mve_pages=[[("B", "Title B")]], mve_pages=[])
        _patch_single_event_lookups(monkeypatch)

        with caplog.at_level(logging.INFO):
            result = historical._load_or_build_event_titles(client, {"A", "B"})

        # A legacy "" is dropped, so B is unknown again and re-resolved.
        assert result == {"A": "Title A", "B": "Title B"}
        assert json.loads(isolated_cache.read_text()) == {
            "A": "Title A", "D": "Title D", "B": "Title B",
        }
        assert not legacy.exists()
        assert "keeping its 2 titled entries and dropping the other 3" in caplog.text

        # Once the v2 file exists the legacy file is never read again, even if
        # an older build writes one back.
        legacy.write_text(json.dumps({"Z": "Legacy Z"}))
        fallback = _patch_single_event_lookups(monkeypatch, single_failures={"Z"})
        again = historical._load_or_build_event_titles(
            _make_client_with_event_pages(non_mve_pages=[], mve_pages=[]), {"Z"})
        assert again == {"Z": ""}
        assert fallback.call_count == 1
        assert legacy.exists()

    def test_a_migration_whose_run_resolves_nothing_still_commits(
        self, isolated_cache, monkeypatch,
    ):
        legacy = isolated_cache.with_name("event_titles.json")
        legacy.write_text(json.dumps({"A": "Title A", "B": ""}))
        client = _make_client_with_event_pages(non_mve_pages=[], mve_pages=[])
        assert historical._load_or_build_event_titles(client, {"A"}) == {"A": "Title A"}
        assert client.get_events_without_preload_content.call_count == 0
        assert json.loads(isolated_cache.read_text()) == {"A": "Title A"}
        assert not legacy.exists()

    def test_a_legacy_file_with_bad_content_is_left_in_place(
        self, isolated_cache, monkeypatch, caplog,
    ):
        # Content that is not a JSON object will not heal, so the migration
        # gives up: the v2 file is written as the marker (or every run would
        # re-read the whole damaged file and store nothing), the legacy file is
        # kept for inspection, and the WARNING names the way back.
        legacy = isolated_cache.with_name("event_titles.json")
        legacy.write_text('{"A": "Half A Titl')
        client = _make_client_with_event_pages(non_mve_pages=[], mve_pages=[])
        _patch_single_event_lookups(monkeypatch, single_failures={"A"})
        with caplog.at_level(logging.WARNING):
            assert historical._load_or_build_event_titles(client, {"A"}) == {"A": ""}
        assert "could not be read as a JSON object" in caplog.text
        assert "delete " + str(isolated_cache) + " and re-run" in caplog.text
        # Nothing of it was destroyed, and the v2 file now exists as the marker.
        assert legacy.read_text() == '{"A": "Half A Titl'
        assert json.loads(isolated_cache.read_text()) == {"A": ""}

    @staticmethod
    def _unreadable(monkeypatch, path):
        """Make reading `path` raise the OSError an offline iCloud file or a
        permission error raises; every other file reads normally."""
        real_read_text = Path.read_text

        def read_text(self, *args, **kwargs):
            if self == path:
                raise PermissionError(13, "Permission denied", str(path))
            return real_read_text(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", read_text)
        return lambda: monkeypatch.setattr(Path, "read_text", real_read_text)

    def test_a_legacy_file_that_cannot_be_read_defers_the_migration(
        self, isolated_cache, monkeypatch, caplog,
    ):
        # P1 review: a READ failure (an OSError) used to be folded into "not a
        # JSON object", so the v2 marker was written with this run's answers
        # alone and the legacy titles were abandoned for good. Now nothing is
        # written, and the next readable run migrates.
        legacy = isolated_cache.with_name("event_titles.json")
        legacy.write_text(json.dumps({"A": "Title A", "B": ""}))
        restore = self._unreadable(monkeypatch, legacy)
        client = _make_client_with_event_pages(
            non_mve_pages=[[("N", "Title N")]], mve_pages=[])
        _patch_single_event_lookups(monkeypatch)
        with caplog.at_level(logging.INFO):
            result = historical._load_or_build_event_titles(client, {"A", "N"})
        assert result == {"A": "", "N": "Title N"}
        assert not isolated_cache.exists()
        assert json.loads(legacy.read_bytes()) == {"A": "Title A", "B": ""}
        assert "the next run retries it" in caplog.text
        assert "PermissionError" in caplog.text
        assert "(NOT written: a file could not be read" in caplog.text

        restore()
        again = historical._load_or_build_event_titles(
            _make_client_with_event_pages(non_mve_pages=[[("N", "Title N")]],
                                          mve_pages=[]), {"A", "N"})
        assert again == {"A": "Title A", "N": "Title N"}
        assert json.loads(isolated_cache.read_text()) == {"A": "Title A", "N": "Title N"}
        assert not legacy.exists()

    def test_a_v2_file_that_cannot_be_read_is_not_overwritten(
        self, isolated_cache, monkeypatch, caplog,
    ):
        # Same rule for the accumulator itself: the old code overwrote it with
        # this run's answers alone, destroying every title it could not see.
        isolated_cache.write_text(json.dumps({"D1": "Disk Title"}))
        before = isolated_cache.read_bytes()
        self._unreadable(monkeypatch, isolated_cache)
        client = _make_client_with_event_pages(
            non_mve_pages=[[("L1", "Listed Title")]], mve_pages=[])
        _patch_single_event_lookups(monkeypatch)
        with caplog.at_level(logging.WARNING):
            result = historical._load_or_build_event_titles(client, {"D1", "L1"})
        assert result == {"D1": "", "L1": "Listed Title"}
        assert isolated_cache.read_bytes() == before
        assert "the next run reads it again" in caplog.text

    def test_a_legacy_file_beside_the_v2_file_is_named_every_call_and_kept(
        self, isolated_cache, monkeypatch, caplog,
    ):
        # P1 review: a legacy file that outlives the migration (a failed or
        # interrupted delete, or an older build writing it back) was ignored
        # in silence forever. It is still never read and never deleted — it
        # may be that older build's live accumulator — but every call names it.
        isolated_cache.write_text(json.dumps({"D1": "Disk Title"}))
        legacy = isolated_cache.with_name("event_titles.json")
        legacy.write_text(json.dumps({"Z": "Legacy Z"}))
        _patch_single_event_lookups(monkeypatch, single_failures={"Z"})
        for _ in range(2):
            caplog.clear()
            with caplog.at_level(logging.WARNING):
                result = historical._load_or_build_event_titles(
                    _make_client_with_event_pages(non_mve_pages=[], mve_pages=[]),
                    {"D1", "Z"})
            assert result == {"D1": "Disk Title", "Z": ""}
            warned = [r.getMessage() for r in caplog.records
                      if "sits beside event_titles_v2.json" in r.getMessage()]
            assert len(warned) == 1 and str(legacy) in warned[0]
            assert json.loads(legacy.read_text()) == {"Z": "Legacy Z"}

        # And no warning at all once it is gone.
        legacy.unlink()
        caplog.clear()
        with caplog.at_level(logging.WARNING):
            historical._load_or_build_event_titles(
                _make_client_with_event_pages(non_mve_pages=[], mve_pages=[]), {"D1"})
        assert "sits beside" not in caplog.text

    def test_repeated_no_cache_runs_advance_through_the_deferred_tail(
        self, isolated_cache, monkeypatch, caplog,
    ):
        # P1 review: under use_cache=False every requested ticker is
        # re-resolved, so a plainly sorted cap looked up the same head on every
        # --no-cache run and never reached the tail. Tickers the accumulator
        # has never answered now take the cap first, then its stored pills
        # (A00 sorts first but was already looked up and failed), then the
        # tickers it already titles.
        monkeypatch.setattr(historical, "EVENT_TITLE_FALLBACK_MAX_LOOKUPS", 3)
        isolated_cache.write_text(json.dumps({"A00": ""}))
        wanted = {f"E{i:02d}" for i in range(7)} | {"A00"}
        looked_up: list[list[str]] = []

        def fake_signed_get(_client, path, **_params):
            looked_up[-1].append(path.rsplit("/", 1)[-1])
            return _raw_resp({"event": {"title": "Title " + path.rsplit("/", 1)[-1]}})

        monkeypatch.setattr(historical, "_signed_raw_get",
                            MagicMock(side_effect=fake_signed_get))
        results = []
        for _ in range(3):
            looked_up.append([])
            caplog.clear()
            with caplog.at_level(logging.WARNING):
                results.append(historical._load_or_build_event_titles(
                    _make_client_with_event_pages(non_mve_pages=[], mve_pages=[]),
                    wanted, use_cache=False))
        assert [sorted(batch) for batch in looked_up] == [
            ["E00", "E01", "E02"], ["E03", "E04", "E05"], ["A00", "E00", "E06"],
        ]
        assert json.loads(isolated_cache.read_text()) == {t: f"Title {t}" for t in wanted}
        # The third run deferred E01..E05, which the accumulator titles, so
        # they keep their titles — the WARNING must not call them untitled.
        assert results[2] == {t: f"Title {t}" for t in wanted}
        assert "is not looked up this run" in caplog.text
        assert "untitled THIS run" not in caplog.text

    def test_the_suite_never_reaches_the_real_accumulator(self, tmp_path):
        # tests/conftest.py's autouse guard: a test that reaches the real
        # function through fetch_all_settled_markets must not read, migrate or
        # delete the operator's real backtest_cache files.
        assert tmp_path in historical._EVENT_TITLES_CACHE.parents
        assert tmp_path in historical._LEGACY_EVENT_TITLES_CACHE.parents


# ─── SS-1 Commit C: the streamed assembly and the streamed assembled cache ────
#
# A 7-day backtest (--start-date 2026-09-17) could not fit on a 16 GB host:
# 7,260,952 of its 18,061,549 fetched past-day records passed the backtester's
# prefilter, at a measured 3,926 B/record (~28 GB), and fetch_all_settled_
# markets assembled them into a dict, a list copy and one whole-list
# json.dumps. The phases now return lazy views, the assembly streams them
# twice through one generator that must reproduce the old merge EXACTLY, and
# the corpus is handed back as a SettledCorpus streaming the new
# settled_markets_*.jsonl.gz cache. These tests pin exactness against the old
# merge, the all-or-nothing cache contract, the no-fallback/no-short-corpus
# rule, and that nothing is materialized.

_SS1C_META = {"kind": "archive_created_day", "cutoff_ts": 100,
              "include_mve": True, "complete": True}


def _write_jsonl(path, meta, records):
    """Publish one jsonl-v1 file through the real writer; return its path."""
    with historical._DayStreamWriter(path, meta) as writer:
        writer.write_records(list(records))
        writer.commit()
    return path


def _day_lo(iso_date):
    d = date.fromisoformat(iso_date)
    return int(datetime(d.year, d.month, d.day, tzinfo=UTC).timestamp())


class _Tracked(dict):
    """A parsed record that supports weak references (a plain dict does not)."""


def _track_disk_records(monkeypatch):
    """Make every dict _slice_loads parses observable; return an alive-counter.

    Only records READ FROM DISK are tracked (day slices, the live frontier's
    spool and the assembled cache, plus the meta line of whichever slice or
    cache file is open).
    """
    refs: list = []
    real = historical._slice_loads

    def tracking(raw):
        value = real(raw)
        if isinstance(value, dict):
            value = _Tracked(value)
            refs.append(weakref.ref(value))
        return value

    monkeypatch.setattr(historical, "_slice_loads", tracking)
    return lambda: sum(ref() is not None for ref in refs)


def _completed_reads(monkeypatch):
    """Record each path whose _day_store_iter walk ran to completion."""
    reads: list[str] = []
    real = historical._day_store_iter

    def counting(path, expect_meta, keep=None):
        yield from real(path, expect_meta, keep)
        reads.append(str(path))

    monkeypatch.setattr(historical, "_day_store_iter", counting)
    return reads


def _old_assembly(day_records, tail_records, live_records, start_ts, cutoff_ts,
                  prefilter, titles_for):
    """fetch_all_settled_markets' assembly BEFORE SS-1, verbatim in substance.

    The ticker-keyed `selected` dict and the three _merge calls, the two log
    counts, the unique-event-ticker set, the list copy and the event_title
    patch gated on `titles` being truthy. Works on deep copies so the caller's
    fixtures are never patched. Returns (markets, archive_count, live_count,
    unique_event_tickers).
    """
    day_records, tail_records, live_records = (
        copy.deepcopy(list(day_records)), copy.deepcopy(list(tail_records)),
        copy.deepcopy(list(live_records)))
    selected: dict = {}

    def _merge(records, max_settle):
        for m in records:
            settle = historical._iso_epoch(m.get("settlement_ts"))
            if settle is None or settle < start_ts:
                continue
            if max_settle is not None and settle >= max_settle:
                continue
            if prefilter is not None and not prefilter(m):
                continue
            ticker = m.get("ticker")
            if ticker and ticker not in selected:
                selected[ticker] = m

    _merge(day_records, cutoff_ts)
    _merge(tail_records, cutoff_ts)
    archive_count = len(selected)
    _merge(live_records, None)
    live_count = len(selected) - archive_count
    unique = {m.get("event_ticker") for m in selected.values() if m.get("event_ticker")}
    titles = titles_for(unique)
    all_markets = list(selected.values())
    if titles:
        for m in all_markets:
            m["event_title"] = titles.get(m.get("event_ticker") or "", "")
    return all_markets, archive_count, live_count, unique


def _assert_counts_cover_the_prefilter(out_full, out_pref):
    """M9's end-to-end invariant, for one fixture assembled twice.

    `out_full` was assembled with no prefilter and `out_pref` with one, from
    the same records. The records settled in the window are the same records
    either way, so the two assemblies must report the same `settled` count —
    whichever path fetched them and wherever the prefilter dropped them: a
    rejection hidden from the count (the old read-back filter) makes it
    smaller, and one counted twice (a discarded frontier beside the fallback
    that refetches its day) makes it larger. Every market the prefilter cost
    is rejected at least once, and each count keeps exactly its corpus.
    """
    full = out_full.provenance.assembly_counts
    pref = out_pref.provenance.assembly_counts
    assert full.settled == pref.settled
    assert (full.rejected, full.kept) == (0, len(out_full))
    assert pref.kept == len(out_pref)
    assert pref.rejected >= len(out_full) - len(out_pref) > 0


def _old_assembly_counts(endpoints, start_ts, prefilter):
    """The old merge's walk, counting instead of keeping (M9's oracle).

    `endpoints` is one [(records, max_settle)] source list per endpoint, in
    merge order; the ticker dedup spans all of them, as the old merge's one
    `selected` dict did. Every record whose settlement lies in
    [start_ts, max_settle) is SETTLED; of those, the ones the prefilter
    refuses are REJECTED, and the ones that pass but whose ticker is blank or
    already kept are DUPLICATES. Returns one historical.AssemblyCounts per
    endpoint.
    """
    seen: set = set()
    out = []
    for sources in endpoints:
        settled = rejected = duplicates = 0
        for records, max_settle in sources:
            for m in records:
                settle = historical._iso_epoch(m.get("settlement_ts"))
                if settle is None or settle < start_ts:
                    continue
                if max_settle is not None and settle >= max_settle:
                    continue
                settled += 1
                if prefilter is not None and not prefilter(m):
                    rejected += 1
                    continue
                ticker = m.get("ticker")
                if ticker and ticker not in seen:
                    seen.add(ticker)
                else:
                    duplicates += 1
        out.append(historical.AssemblyCounts(settled, rejected, duplicates))
    return out


def _mapped_titles(tickers):
    """A title map shaped like the real resolver's: every requested ticker,
    with one left unresolved ("") so the .get(..., "") default path runs."""
    return {t: ("" if t == "EV-B" else f"Title {t}") for t in tickers}


class TestDayStoreIter:
    """_day_store_iter is the one reader of the slice format (day slices and
    the assembled cache); _day_store_load is its all-or-nothing list form and
    keeps its external contract."""

    META = _SS1C_META

    @staticmethod
    def _records(n):
        return [{"ticker": f"T{i}", "result": "yes", "n": i} for i in range(n)]

    def test_load_is_the_iterator_gathered_on_both_formats(self, tmp_path):
        records = self._records(6)
        jsonl = _write_jsonl(tmp_path / "a.json.gz", self.META, records)
        legacy = tmp_path / "b.json.gz"
        historical._day_store_save(legacy, self.META, records)

        def even(m):
            return m["n"] % 2 == 0

        for path in (jsonl, legacy):
            for keep in (None, even):
                expected = [m for m in records if keep is None or keep(m)]
                assert historical._day_store_load(path, self.META, keep) == expected
                assert list(historical._day_store_iter(path, self.META, keep)) == expected

    def test_every_walk_yields_fresh_dicts(self, tmp_path):
        path = _write_jsonl(tmp_path / "a.json.gz", self.META, self._records(3))
        first = list(historical._day_store_iter(path, self.META))
        second = list(historical._day_store_iter(path, self.META))
        assert first == second
        assert all(a is not b for a, b in zip(first, second, strict=True))

    def test_the_meta_is_checked_before_any_record_is_yielded(self, tmp_path):
        path = _write_jsonl(tmp_path / "a.json.gz", self.META, self._records(3))
        walk = historical._day_store_iter(path, {**self.META, "cutoff_ts": 200})
        with pytest.raises(historical._SliceUnreadable, match="cutoff_ts"):
            next(walk)
        with pytest.raises(historical._SliceUnreadable, match="does not exist"):
            next(historical._day_store_iter(tmp_path / "absent.json.gz", self.META))

    def test_damage_raises_at_the_damage_and_the_list_form_is_all_or_nothing(
            self, tmp_path):
        # The iterator cannot take back what it already yielded, so it raises
        # AT the damage; the list form must still return nothing at all.
        path = _write_jsonl(tmp_path / "a.json.gz", self.META, self._records(6))
        with gzip.open(path, "rb") as fh:
            raw = fh.read()
        with gzip.open(path, "wb") as fh:
            fh.write(raw[: raw.index(b'"T4"') + 2])  # cut inside T4's line
        seen = []
        with pytest.raises(historical._SliceUnreadable, match="malformed"):
            for m in historical._day_store_iter(path, self.META):
                seen.append(m["ticker"])
        assert seen == ["T0", "T1", "T2", "T3"]
        assert historical._day_store_load(path, self.META) is None

        # And a stream cut at the gzip level (an interrupted write).
        cut = tmp_path / "cut.json.gz"
        whole = _write_jsonl(tmp_path / "whole.json.gz", self.META, self._records(40))
        cut.write_bytes(whole.read_bytes()[:-12])
        with pytest.raises(historical._SliceUnreadable):
            list(historical._day_store_iter(cut, self.META))
        assert historical._day_store_load(cut, self.META) is None

    def test_a_damaged_deflate_stream_reads_as_unreadable_not_as_a_crash(self, tmp_path):
        # zlib.error is NOT an OSError, and the reader before SS-1 caught only
        # (OSError, EOFError, ValueError): a damaged deflate block escaped the
        # reuse prescan as a crash instead of reading as "refetch this day",
        # contradicting its own all-or-nothing contract.
        payload = (json.dumps({"meta": self.META}) + "\n"
                   + "".join(json.dumps(m) + "\n" for m in self._records(20))).encode()
        blob = bytearray(gzip.compress(payload))
        blob[10] = 0x07  # first deflate block header -> the reserved block type
        path = tmp_path / "a.json.gz"
        path.write_bytes(bytes(blob))
        with pytest.raises(zlib.error):  # the failure being absorbed
            with gzip.open(path, "rb") as fh:
                fh.readline()
        assert historical._day_store_load(path, self.META) is None
        with pytest.raises(historical._SliceUnreadable):
            list(historical._day_store_iter(path, self.META))

    @pytest.mark.parametrize("fmt", ["jsonl", "legacy"])
    def test_an_exception_from_keep_propagates_on_both_formats(self, tmp_path, fmt):
        # A predicate failure is not a damaged file. Before SS-1 a ValueError
        # from `keep` on the JSONL path read as "slice unreadable" (so the day
        # was silently refetched) while on the legacy path it propagated; the
        # reader now keeps the two apart on both formats.
        path = tmp_path / "a.json.gz"
        if fmt == "jsonl":
            _write_jsonl(path, self.META, self._records(4))
        else:
            historical._day_store_save(path, self.META, self._records(4))

        def keep(m):
            if m["n"] == 2:
                raise ValueError("predicate bug")
            return True

        with pytest.raises(ValueError, match="predicate bug"):
            historical._day_store_load(path, self.META, keep)

    @pytest.mark.parametrize("content", [
        '{"meta": META}\n5\n',                            # a record that is not an object
        '{"meta": [1, 2]}\n{"ticker": "T"}\n',            # a meta block that is not an object
        '{"meta": META, "markets": {"a": 1}}',            # legacy "markets" not a list
        '{"meta": META, "markets": [5]}',                 # legacy record not an object
    ])
    def test_a_shape_the_writers_never_produce_is_unreadable(self, tmp_path, content):
        path = tmp_path / "a.json.gz"
        with gzip.open(path, "wt", encoding="utf-8") as fh:
            fh.write(content.replace("META", json.dumps(self.META)))
        assert historical._day_store_load(path, self.META) is None


class TestDaySliceStream:
    """A phase's day slices are handed back as a lazy _DaySliceStream: nothing
    is read until the assembly walks it, every walk re-reads the files newest
    day first, and a slice that goes bad mid-walk is a loud, named error —
    never a sequential-walk fallback and never a silently short corpus."""

    META = _SS1C_META
    DAYS = ("2026-06-07", "2026-06-08", "2026-06-09")

    def _publish(self, tmp_path, monkeypatch):
        monkeypatch.setattr(historical, "CACHE_DIR", tmp_path)
        by_day = {}
        for d in self.DAYS:
            recs = [{"ticker": f"{d}-{i}", "n": i} for i in range(4)]
            _write_jsonl(historical._day_store_path("archive_days", _day_lo(d)),
                         self.META, recs)
            by_day[_day_lo(d)] = recs
        return by_day

    def test_construction_reads_nothing_and_every_walk_rereads_the_files(
            self, tmp_path, monkeypatch):
        by_day = self._publish(tmp_path, monkeypatch)
        opened: list[str] = []
        real = historical._day_store_iter

        def spy(path, expect_meta, keep=None):
            opened.append(path.name)
            return real(path, expect_meta, keep)

        monkeypatch.setattr(historical, "_day_store_iter", spy)
        stream = historical._assemble_day_slices("archive_days", list(by_day), self.META)
        assert isinstance(stream, historical._DaySliceStream)
        assert opened == []  # lazy: nothing is read until it is walked
        first, second = list(stream), list(stream)
        assert first == second
        assert all(a is not b for a, b in zip(first, second, strict=True))
        newest_first = [f"{d}.json.gz" for d in reversed(self.DAYS)]
        assert opened == newest_first * 2

    def test_it_equals_the_old_eager_assembly_in_order_and_membership(
            self, tmp_path, monkeypatch):
        by_day = self._publish(tmp_path, monkeypatch)

        def keep(m):
            return m["n"] != 1

        # The old _assemble_day_slices, literally: load each day newest-first
        # and extend one list.
        expected: list[dict] = []
        for lo in sorted(by_day, reverse=True):
            expected.extend(historical._day_store_load(
                historical._day_store_path("archive_days", lo), self.META, keep))
        # Day identities arrive in pool-COMPLETION order, not sorted.
        los = [_day_lo("2026-06-08"), _day_lo("2026-06-07"), _day_lo("2026-06-09")]
        stream = historical._assemble_day_slices("archive_days", los, self.META, keep)
        assert list(stream) == expected
        assert [m["ticker"][:10] for m in expected[:3]] == ["2026-06-09"] * 3
        assert all(m["n"] != 1 for m in expected)

    @pytest.mark.parametrize("damage", ["deleted", "truncated", "rewritten"])
    def test_a_slice_that_goes_bad_mid_walk_raises_naming_the_day(
            self, tmp_path, monkeypatch, damage):
        by_day = self._publish(tmp_path, monkeypatch)
        stream = historical._assemble_day_slices("archive_days", list(by_day), self.META)
        middle = historical._day_store_path("archive_days", _day_lo("2026-06-08"))
        if damage == "deleted":
            middle.unlink()
        elif damage == "truncated":
            middle.write_bytes(middle.read_bytes()[:-12])
        else:  # rewritten under different fetch conditions (an advanced cutoff)
            _write_jsonl(middle, {**self.META, "cutoff_ts": 999}, [{"ticker": "X"}])
        got: list[str] = []
        with pytest.raises(historical.SettledCorpusError) as info:
            for m in stream:
                got.append(m["ticker"])
        # The newest day was delivered, then the walk stopped LOUDLY at the
        # damaged day — it never skipped ahead to deliver the oldest day.
        assert got[:4] == [f"2026-06-09-{i}" for i in range(4)]
        assert not any(t.startswith("2026-06-07") for t in got)
        assert "2026-06-08" in str(info.value)
        assert "Re-run" in str(info.value)
        assert isinstance(info.value, RuntimeError)


class TestPhasesReturnLazyViews:
    """The phases hand back re-iterable views, never a materialized list of
    their day slices; the live phase chains its frontier spool in front of
    its past-day stream in the old `frontier + [...]` order."""

    def test_the_archive_phase_returns_an_unread_slice_stream(self, tmp_path, monkeypatch):
        archive_markets, _ = TestShardedFetch()._fixture_markets()
        _install_sharded_fakes(monkeypatch, tmp_path, _FakeArchive(archive_markets),
                               TestShardedFetch.CUTOFF)
        reads = _completed_reads(monkeypatch)
        day = historical._fetch_archive_phase(
            MagicMock(), _day_lo("2026-06-05"),
            TestShardedFetch._ts(TestShardedFetch.CUTOFF), {"limit": 1000}, None)
        assert isinstance(day, historical._DaySliceStream)
        # Cold run: the prescan found nothing and nothing was read back.
        assert reads == []
        records = list(day)
        slices = sorted((tmp_path / "cache" / "archive_days").glob("*.json.gz"))
        assert records and sorted(reads) == sorted(str(p) for p in slices)

    def test_the_live_phase_chains_its_frontier_before_a_lazy_stream(
            self, tmp_path, monkeypatch):
        monkeypatch.setattr(historical, "CACHE_DIR", tmp_path)
        frontier = [_mk_raw_market(f"F{i}", "2026-09-23T00:00:00Z",
                                   f"2026-09-24T0{i + 1}:00:00Z") for i in range(3)]
        past = [_mk_raw_market(f"P{d}{i}", "2026-09-21T00:00:00Z",
                               f"2026-09-2{d}T0{i + 1}:00:00Z")
                for d in (2, 3) for i in range(3)]
        reads = _completed_reads(monkeypatch)
        out = historical._fetch_live_phase(
            _FakeLive(frontier + past, page_size=2), _day_lo("2026-09-22"),
            _day_lo("2026-09-24") + 12 * 3600, None)
        assert isinstance(out, historical._RecordChain)
        # The frontier is a sealed spool, not a list (SS-1 review).
        assert isinstance(out._parts[0], historical._FrontierSpool)
        assert reads == []  # the past days are on disk, unread
        tickers = [m["ticker"] for m in out]
        assert tickers == ["F2", "F1", "F0", "P32", "P31", "P30", "P22", "P21", "P20"]
        assert [m["ticker"] for m in out] == tickers  # re-iterable, same order
        assert len(reads) == 4  # two past days, two walks
        out.close()


class TestFrontierSpool:
    """SS-1 review: the live frontier used to be returned as a list of its
    keep-passing records, and on the day after a Monday that is most of the
    day (7,190,452 of 9,176,306 records on Tuesday 2026-09-22). It is spooled
    to an anonymous temporary file instead and read back per walk, like a day
    slice: exactly the old records in the old order, none of them resident."""

    NOW = TestFrontierStreamsThroughKeep.NOW
    TODAY = TestFrontierStreamsThroughKeep.TODAY
    _ts = staticmethod(TestFrontierStreamsThroughKeep._ts)
    _keep = staticmethod(TestFrontierStreamsThroughKeep._keep)
    _frontier_markets = staticmethod(TestFrontierStreamsThroughKeep._frontier_markets)

    @staticmethod
    def _sealed(directory, records):
        spool = historical._FrontierSpool(directory)
        spool.extend(records)
        spool.seal()
        return spool

    def test_no_kept_frontier_record_is_resident(self, tmp_path, monkeypatch):
        # The KEPT half of test_rejected_frontier_record_is_never_retained:
        # a list sink kept every one of these alive until the phase's result
        # was dropped, so this count would climb page by page and end at the
        # kept total.
        monkeypatch.setattr(historical, "CACHE_DIR", tmp_path)
        monkeypatch.setattr(historical, "SETTLED_FETCH_CHUNK_RECORDS", 1)

        class _Tracked(dict):
            """A compact record that supports weak references."""

        kept_refs: list = []
        real_to_dict = historical._market_to_dict

        def tracking_to_dict(m, *args, **kwargs):
            rec = _Tracked(real_to_dict(m, *args, **kwargs))
            if self._keep(rec):
                kept_refs.append(weakref.ref(rec))
            return rec

        monkeypatch.setattr(historical, "_market_to_dict", tracking_to_dict)
        alive_at_request: list[int] = []

        class _ObservedLive(_FakeLive):
            def get_markets_without_preload_content(self, *args, **kwargs):
                alive_at_request.append(sum(ref() is not None for ref in kept_refs))
                return super().get_markets_without_preload_content(*args, **kwargs)

        markets = self._frontier_markets()
        out = historical._fetch_live_phase(
            _ObservedLive(markets, page_size=2), self._ts(self.TODAY) + 60,
            self._ts(self.NOW), self._keep,
        )
        assert kept_refs and len(alive_at_request) >= 3
        assert alive_at_request == [0] * len(alive_at_request)
        assert all(ref() is None for ref in kept_refs)
        # ...and still exactly the old post-hoc filter, on every walk.
        expected = TestFrontierStreamsThroughKeep()._oracle(markets, self._keep)
        first, second = list(out), list(out)
        assert first == second == expected
        assert all(a is not b for a, b in zip(first, second, strict=True))
        assert len(out._parts[0]) == len(expected)
        out.close()

    def test_the_spool_is_anonymous(self, tmp_path, monkeypatch):
        # No name, so no later run can find it, reuse it as a complete day,
        # or be left a stale one by a crash.
        monkeypatch.setattr(historical, "CACHE_DIR", tmp_path)
        out = historical._fetch_live_phase(
            _FakeLive(self._frontier_markets(), page_size=2),
            self._ts(self.TODAY) + 60, self._ts(self.NOW), None,
        )
        assert len(list(out)) == 11
        assert [p for p in tmp_path.rglob("*") if p.is_file()] == []
        out.close()

    def test_a_fetch_closes_the_spool_on_success_and_on_failure(self, tmp_path,
                                                                monkeypatch):
        spools: list = []
        real_init = historical._FrontierSpool.__init__

        def recording_init(self, directory):
            real_init(self, directory)
            spools.append(self)

        monkeypatch.setattr(historical._FrontierSpool, "__init__", recording_init)
        archive_markets, live_markets = TestShardedFetch()._fixture_markets()
        _install_sharded_fakes(monkeypatch, tmp_path, _FakeArchive(archive_markets),
                               TestShardedFetch.CUTOFF)
        out = historical.fetch_all_settled_markets(
            MagicMock(), _FakeLive(live_markets), start_date=date(2026, 6, 5),
            use_cache=False)
        assert len(out) > 0 and len(spools) == 1 and spools[0]._closed
        with pytest.raises(historical.SettledCorpusError):
            list(spools[0])

        def titles(live_client, tickers, use_cache=True):
            historical._day_store_path("live_days", _day_lo("2026-06-10")).unlink()
            return {}

        monkeypatch.setattr(historical, "_load_or_build_event_titles", titles)
        with pytest.raises(historical.SettledCorpusError, match="2026-06-10"):
            historical.fetch_all_settled_markets(
                MagicMock(), _FakeLive(live_markets), start_date=date(2026, 6, 5),
                use_cache=False)
        assert len(spools) == 2 and spools[1]._closed

    def test_a_failing_phase_closes_the_spool(self, tmp_path, monkeypatch):
        spools: list = []
        real_init = historical._FrontierSpool.__init__

        def recording_init(self, directory):
            real_init(self, directory)
            spools.append(self)

        monkeypatch.setattr(historical._FrontierSpool, "__init__", recording_init)
        monkeypatch.setattr(historical, "CACHE_DIR", tmp_path)

        def keep(m):
            raise ValueError("keep failed")

        with pytest.raises(ValueError, match="keep failed"):
            historical._fetch_live_phase(
                _FakeLive(self._frontier_markets(), page_size=2),
                self._ts(self.TODAY) + 60, self._ts(self.NOW), keep,
            )
        assert len(spools) == 1 and spools[0]._closed

    def test_lifecycle_misuse_is_loud(self, tmp_path):
        spool = historical._FrontierSpool(tmp_path)
        spool.extend([{"ticker": "A"}])
        with pytest.raises(historical.SettledCorpusError, match="before it was sealed"):
            list(spool)
        spool.seal()
        with pytest.raises(RuntimeError, match="after it was sealed"):
            spool.extend([{"ticker": "B"}])
        assert list(spool) == [{"ticker": "A"}]
        spool.close()
        spool.close()  # idempotent
        with pytest.raises(historical.SettledCorpusError, match="after it was closed"):
            list(spool)

    def test_a_suspended_walk_cannot_resume_after_a_newer_one(self, tmp_path):
        # Both walks share the one file position, so the older must stop
        # rather than read from wherever the newer one left it.
        spool = self._sealed(tmp_path, [{"ticker": t} for t in ("A", "B", "C")])
        older = iter(spool)
        assert next(older) == {"ticker": "A"}
        assert list(spool) == [{"ticker": "A"}, {"ticker": "B"}, {"ticker": "C"}]
        with pytest.raises(historical.SettledCorpusError, match="walks must not interleave"):
            next(older)
        spool.close()

    def test_a_short_spool_is_never_returned_quietly(self, tmp_path):
        spool = self._sealed(tmp_path, [{"ticker": "A"}, {"ticker": "B"}])
        spool._count += 1  # what a lost write would look like
        with pytest.raises(historical.SettledCorpusError, match="yielded 2 records but 3"):
            list(spool)
        spool.close()

    def test_an_empty_spool_walks_empty(self, tmp_path):
        spool = self._sealed(tmp_path, [])
        assert list(spool) == [] and len(spool) == 0
        spool.close()


class TestVanishedSliceDuringAssembly:
    """A slice that disappears after its phase verified or wrote it raises
    SettledCorpusError out of fetch_all_settled_markets: the old eager
    assembly turned this into the sequential fallback, which now would hold
    the whole range in memory and could not take back records already
    yielded. Nothing may be published."""

    @staticmethod
    def _forbid_fallbacks(monkeypatch):
        calls: list[str] = []
        monkeypatch.setattr(historical, "_fetch_archive_sequential",
                            lambda *a, **k: calls.append("archive") or [])
        monkeypatch.setattr(historical, "_fetch_live_sequential",
                            lambda *a, **k: calls.append("live") or [])
        return calls

    @staticmethod
    def _assert_nothing_published(tmp_path):
        cache = tmp_path / "cache"
        assert not list(cache.glob("settled_markets_*"))
        assert not list(cache.rglob("*.tmp"))

    def test_a_live_slice_vanishing_between_the_walks(self, tmp_path, monkeypatch):
        archive_markets, live_markets = TestShardedFetch()._fixture_markets()
        _install_sharded_fakes(monkeypatch, tmp_path, _FakeArchive(archive_markets),
                               TestShardedFetch.CUTOFF)
        fallbacks = self._forbid_fallbacks(monkeypatch)

        def titles(live_client, tickers, use_cache=True):
            # Runs between walk A and walk B.
            historical._day_store_path("live_days", _day_lo("2026-06-10")).unlink()
            return {}

        monkeypatch.setattr(historical, "_load_or_build_event_titles", titles)
        with pytest.raises(historical.SettledCorpusError, match="2026-06-10"):
            historical.fetch_all_settled_markets(
                MagicMock(), _FakeLive(live_markets), start_date=date(2026, 6, 5),
                use_cache=False)
        assert fallbacks == []
        self._assert_nothing_published(tmp_path)

    def test_an_archive_slice_vanishing_before_the_first_walk(self, tmp_path, monkeypatch):
        archive_markets, live_markets = TestShardedFetch()._fixture_markets()
        _install_sharded_fakes(monkeypatch, tmp_path, _FakeArchive(archive_markets),
                               TestShardedFetch.CUTOFF)
        fallbacks = self._forbid_fallbacks(monkeypatch)
        real_phase = historical._fetch_archive_phase

        def phase_then_damage(*a, **k):
            result = real_phase(*a, **k)
            historical._day_store_path("archive_days", _day_lo("2026-06-08")).unlink()
            return result

        monkeypatch.setattr(historical, "_fetch_archive_phase", phase_then_damage)
        live = _FakeLive(live_markets)
        with pytest.raises(historical.SettledCorpusError, match="2026-06-08"):
            historical.fetch_all_settled_markets(
                MagicMock(), live, start_date=date(2026, 6, 5), use_cache=False)
        assert fallbacks == []
        # Raised by walk A's archive half, before the live phase even ran.
        assert live.calls == 0
        self._assert_nothing_published(tmp_path)


class _DriftingRecords:
    """A record source yielding `first` on its first walk and `second` after."""

    def __init__(self, first, second):
        self._first, self._second = first, second
        self.walks = 0

    def __iter__(self):
        walk = self._first if self.walks == 0 else self._second
        self.walks += 1
        return iter(copy.deepcopy(walk))


class TestStreamedAssemblyParity:
    """The streamed assembly must reproduce the old in-memory merge EXACTLY —
    the same records, in the same order, with the same event_title patch and
    the same logged numbers — on every source shape and on the real phases."""

    START = date(2026, 6, 5)
    CUTOFF = "2026-06-10T00:00:00Z"

    @staticmethod
    def _rec(ticker, settle, event_ticker="EV", **extra):
        m = {"ticker": ticker, "event_ticker": event_ticker, "event_title": "",
             "title": f"Q {ticker}", "subtitle": None, "result": "yes",
             "open_time": "2026-06-01T00:00:00Z", "close_time": settle,
             "settlement_ts": settle}
        m.update(extra)
        return m

    def _sources(self):
        r = self._rec
        newer_day = [
            r("A1", "2026-06-09T10:00:00Z", "EV-A"),
            r("DUP", "2026-06-09T09:00:00Z", "EV-D", tag="archive-newer"),
            # Rejected by the prefilter: with it, the pre-start day's SHADOW
            # must win
            # (prefilter before dedup); without it, this one wins.
            r("SHADOW", "2026-06-09T08:00:00Z", "EV-S", keep=False, tag="rejected"),
            r("PRE", "2026-06-04T23:59:59Z", "EV-P"),       # settled before the window
            r("ATCUT", "2026-06-10T00:00:00Z", "EV-C", tag="archive"),  # at the ceiling
            r("NOSETTLE", None, "EV-N"),
            r("", "2026-06-09T07:00:00Z", "EV-E"),          # falsy tickers never kept
            r(None, "2026-06-09T07:00:00Z", "EV-E"),
            r("NOEV", "2026-06-09T06:00:00Z", "", event_title="kept-own"),
        ]
        older_day = [
            r("DUP", "2026-06-08T09:00:00Z", "EV-D2", tag="archive-older"),
            r("B1", "2026-06-08T08:00:00Z", "EV-B", event_title="stale"),
            r("B2", "2026-06-05T00:00:00Z", "EV-B"),         # exactly at start: kept
        ]
        # A created-day before start_date: its markets that settle inside
        # the window are read from its slice, after the window's own days.
        pre_start_day = [
            r("SHADOW", "2026-06-06T10:00:00Z", "EV-S", tag="pre-start"),
            r("DUP", "2026-06-07T10:00:00Z", "EV-D", tag="pre-start"),
            r("T1", "2026-06-06T10:00:00Z", "EV-T"),
            # Day slices are never keep-filtered by the phase, so this rejected
            # copy reaches the merge on EVERY source shape: with the prefilter
            # the LIVE copy must win (prefilter before dedup), without it this.
            r("TWIN", "2026-06-07T09:00:00Z", "EV-W", keep=False,
              tag="pre-start-rejected"),
        ]
        frontier = [
            r("F1", "2026-09-24T01:00:00Z", "EV-F"),
            r("A1", "2026-09-24T00:30:00Z", "EV-A", tag="live-dup"),
        ]
        live_newer = [
            r("L1", "2026-06-11T10:00:00Z", "EV-L"),
            r("ATCUT", "2026-06-10T00:00:00Z", "EV-C", tag="live"),  # live: kept
        ]
        live_older = [
            r("L1", "2026-06-10T10:00:00Z", "EV-L", tag="older-dup"),
            r("L2", "2026-06-10T09:00:00Z", "EV-L2"),
            r("REJ", "2026-06-10T08:00:00Z", "EV-R", keep=False),
            r("TWIN", "2026-06-10T07:00:00Z", "EV-W", tag="live"),
        ]
        return newer_day, older_day, pre_start_day, frontier, live_newer, live_older

    @staticmethod
    def _keep(m):
        return m.get("keep", True)

    def _run(self, tmp_path, monkeypatch, caplog, *, mode, prefilter, titles_for):
        (newer_day, older_day, pre_start_day, frontier, live_newer,
         live_older) = self._sources()
        monkeypatch.setattr(historical, "CACHE_DIR", tmp_path / "cache")
        if mode == "lists":
            day_src = newer_day + older_day + pre_start_day
            live_src = frontier + live_newer + live_older
        else:
            # The real lazy views over real files, as the phases build them.
            meta_a = {"kind": "archive_created_day", "cutoff_ts": 1, "include_mve": True,
                      "complete": True}
            meta_l = {"kind": "live_settled_day", "include_mve": True, "complete": True}
            # Live days must lie after the cutoff, or the real
            # _prune_stale_live_days (which the assembly runs) deletes them.
            archive_los = (_day_lo("2026-06-09"), _day_lo("2026-06-08"),
                           _day_lo("2026-06-04"))
            live_los = (_day_lo("2026-06-11"), _day_lo("2026-06-10"))
            for store, meta, los, days in (
                    ("archive_days", meta_a, archive_los,
                     (newer_day, older_day, pre_start_day)),
                    ("live_days", meta_l, live_los, (live_newer, live_older))):
                for lo, recs in zip(los, days, strict=True):
                    _write_jsonl(historical._day_store_path(store, lo), meta, recs)
            # Handed over oldest first, as pool completion order may; the
            # stream sorts newest first itself. UNFILTERED, as the phases hand
            # their day slices over since M9; only the frontier is filtered
            # where it is fetched (this fixture's frontier has nothing the
            # prefilter rejects, so no fetch-time count is lost by stubbing
            # the phase here).
            day_src = historical._assemble_day_slices(
                "archive_days", sorted(archive_los), meta_a)
            live_src = historical._RecordChain(
                [m for m in frontier if prefilter is None or prefilter(m)],
                historical._assemble_day_slices("live_days", sorted(live_los), meta_l))
        monkeypatch.setattr(historical, "_fetch_archive_phase", lambda *a, **k: day_src)
        monkeypatch.setattr(historical, "_fetch_live_phase", lambda *a, **k: live_src)
        monkeypatch.setattr(historical, "_historical_get",
                            lambda *a, **k: {"market_settled_ts": self.CUTOFF})
        asked: list[set] = []

        def titles(live_client, tickers, use_cache=True):
            asked.append(set(tickers))
            return titles_for(tickers)

        monkeypatch.setattr(historical, "_load_or_build_event_titles", titles)
        kwargs = ({"prefilter": prefilter, "prefilter_tag": "t"}
                  if prefilter is not None else {})
        with caplog.at_level(logging.INFO):
            out = historical.fetch_all_settled_markets(
                MagicMock(), MagicMock(), start_date=self.START, use_cache=False,
                **kwargs)
        return out, asked

    @pytest.mark.parametrize("mode", ["lists", "streams"])
    @pytest.mark.parametrize("use_prefilter", [False, True])
    @pytest.mark.parametrize("titles_kind", ["empty", "mapped"])
    def test_the_streamed_assembly_equals_the_old_merge(
            self, tmp_path, monkeypatch, caplog, mode, use_prefilter, titles_kind):
        prefilter = self._keep if use_prefilter else None
        titles_for = _mapped_titles if titles_kind == "mapped" else (lambda _t: {})
        out, asked = self._run(tmp_path, monkeypatch, caplog, mode=mode,
                               prefilter=prefilter, titles_for=titles_for)

        (newer_day, older_day, pre_start_day, frontier, live_newer,
         live_older) = self._sources()
        start_ts = _day_lo("2026-06-05")
        cutoff_ts = TestShardedFetch._ts(self.CUTOFF)
        archive = newer_day + older_day + pre_start_day
        expected, archive_count, live_count, unique = _old_assembly(
            archive, [], frontier + live_newer + live_older,
            start_ts, cutoff_ts, prefilter, titles_for)

        assert isinstance(out, historical.SettledCorpus)
        assert list(out) == expected           # records, order and event_title
        assert len(out) == len(expected)
        assert asked == [unique]               # titles resolved for the same set

        # M9: every count line reports the settled records beside the kept
        # ones, split into what the prefilter and the dedup removed.
        archive_counts, live_counts = _old_assembly_counts(
            [[(archive, cutoff_ts)],
             [(frontier + live_newer + live_older, None)]], start_ts, prefilter)
        total = historical._total_counts(archive_counts, live_counts)
        # Not vacuous: the fixture's numbers, worked by hand. The settled
        # counts do not depend on the prefilter; the kept ones match the
        # old merge's.
        if use_prefilter:
            assert (archive_counts, live_counts) == (
                historical.AssemblyCounts(13, 2, 4), historical.AssemblyCounts(8, 1, 2))
        else:
            assert (archive_counts, live_counts) == (
                historical.AssemblyCounts(13, 0, 5), historical.AssemblyCounts(8, 0, 3))
        assert (archive_counts.kept, live_counts.kept, total.kept) == (
            archive_count, live_count, len(expected))

        def said(counts):
            dup = f"{counts.duplicates} duplicate or blank tickers"
            return (f"{counts.rejected} rejected by the prefilter t, {dup}"
                    if use_prefilter else dup)

        noun = "eligible markets" if use_prefilter else "settled markets"
        messages = [r.getMessage() for r in caplog.records]
        lines = [f"Historical endpoint: {archive_count} {noun} of "
                 f"{archive_counts.settled} records settled in the window before "
                 f"the archive cutoff ({said(archive_counts)})",
                 "Fetching recently settled markets (after API cutoff)...",
                 f"Live endpoint: {live_count} {noun} of {live_counts.settled} "
                 f"recently settled records in the window ({said(live_counts)})",
                 f"Resolving event titles for {len(unique)} unique event_tickers",
                 f"Assembled {len(expected)} {noun} of {total.settled} records "
                 f"settled since 2026-06-05 ({said(total)})"]
        positions = [messages.index(line) for line in lines]
        assert positions == sorted(positions)
        # ...and the total rides the corpus out, and into the cache's meta.
        assert out.provenance.assembly_counts == total
        with gzip.open(out.path, "rt", encoding="utf-8") as fh:
            assert json.loads(fh.readline())["meta"]["assembly_counts"] == {
                "settled": total.settled, "rejected": total.rejected,
                "duplicates": total.duplicates}

        # Not vacuous: every rule in the fixture actually decided something.
        by_ticker = {m["ticker"]: m for m in expected}
        assert by_ticker["DUP"]["tag"] == "archive-newer"
        assert by_ticker["ATCUT"]["tag"] == "live"
        assert by_ticker["A1"].get("tag") is None
        assert by_ticker["SHADOW"]["tag"] == ("pre-start" if use_prefilter else "rejected")
        assert by_ticker["TWIN"]["tag"] == ("live" if use_prefilter
                                              else "pre-start-rejected")
        assert "L1" in by_ticker and by_ticker["L1"].get("tag") is None
        assert not {"PRE", "NOSETTLE", "", None} & set(by_ticker)
        assert ("REJ" in by_ticker) is (not use_prefilter)
        if titles_kind == "empty":
            assert by_ticker["NOEV"]["event_title"] == "kept-own"
            assert by_ticker["B1"]["event_title"] == "stale"
        else:
            assert by_ticker["NOEV"]["event_title"] == ""
            assert by_ticker["B1"]["event_title"] == ""
            assert by_ticker["L2"]["event_title"] == "Title EV-L2"

    @pytest.mark.parametrize("opaque, ignore_max", [
        (False, False), (True, False), (False, True),
    ])
    def test_the_real_phases_assemble_exactly_as_the_old_merge(
            self, tmp_path, monkeypatch, opaque, ignore_max):
        archive_markets, live_markets = TestShardedFetch()._fixture_markets()
        _install_sharded_fakes(
            monkeypatch, tmp_path, _FakeArchive(archive_markets, opaque_cursors=opaque),
            TestShardedFetch.CUTOFF)
        monkeypatch.setattr(historical, "_load_or_build_event_titles",
                            lambda live_client, tickers, use_cache=True: _mapped_titles(tickers))
        captured: dict = {}
        real_archive, real_live = historical._fetch_archive_phase, historical._fetch_live_phase

        def spy_archive(*a, **k):
            captured["archive"] = real_archive(*a, **k)
            return captured["archive"]

        def spy_live(*a, **k):
            result = real_live(*a, **k)
            # Copied NOW, by one extra complete walk: the fetch closes the live
            # phase's frontier spool once its own two walks are done, so the
            # result cannot be walked again after it returns.
            captured["live"] = list(result)
            return result

        monkeypatch.setattr(historical, "_fetch_archive_phase", spy_archive)
        monkeypatch.setattr(historical, "_fetch_live_phase", spy_live)

        def pred(m):
            return not m["ticker"].endswith("2")

        out = historical.fetch_all_settled_markets(
            MagicMock(), _FakeLive(live_markets, ignore_max=ignore_max),
            start_date=self.START, use_cache=False, prefilter=pred, prefilter_tag="t")
        expected, _, _, _ = _old_assembly(
            captured["archive"], [], captured["live"], _day_lo("2026-06-05"),
            TestShardedFetch._ts(TestShardedFetch.CUTOFF), pred, _mapped_titles)
        assert list(out) == expected
        assert {"A1", "LONGLIVED", "L1", "L3"} <= {m["ticker"] for m in expected}
        assert all(m["event_title"] == f"Title {m['event_ticker']}" for m in expected)

    @pytest.mark.parametrize("drift", ["fewer", "reordered", "event_ticker"])
    def test_a_second_walk_that_disagrees_publishes_nothing(
            self, tmp_path, monkeypatch, drift):
        r = self._rec
        first = [r("L1", "2026-06-11T10:00:00Z", "EV-1"),
                 r("L2", "2026-06-11T09:00:00Z", "EV-2"),
                 r("L3", "2026-06-11T08:00:00Z", "EV-3")]
        if drift == "fewer":
            second = first[:2]
        elif drift == "reordered":
            second = [first[1], first[0], first[2]]
        else:  # same tickers, same order; one record's event_ticker changed
            second = [first[0], r("L2", "2026-06-11T09:00:00Z", "EV-OTHER"), first[2]]
        monkeypatch.setattr(historical, "CACHE_DIR", tmp_path / "cache")
        monkeypatch.setattr(historical, "_fetch_archive_phase", lambda *a, **k: [])
        source = _DriftingRecords(first, second)
        monkeypatch.setattr(historical, "_fetch_live_phase", lambda *a, **k: source)
        monkeypatch.setattr(historical, "_historical_get",
                            lambda *a, **k: {"market_settled_ts": self.CUTOFF})
        monkeypatch.setattr(historical, "_load_or_build_event_titles",
                            lambda *a, **k: {})
        with pytest.raises(historical.SettledCorpusError, match="did not reproduce"):
            historical.fetch_all_settled_markets(
                MagicMock(), MagicMock(), start_date=self.START, use_cache=False)
        assert source.walks == 2
        TestVanishedSliceDuringAssembly._assert_nothing_published(tmp_path)


class TestStreamedAssembledCache:
    """The assembled cache is settled_markets_<...>.jsonl.gz, written through
    the atomic streaming writer and served back as a SettledCorpus after a
    full validation walk (all or nothing). A legacy settled_markets_<...>.json
    is still served, whole, as a list — but only when no valid streamed cache
    exists, and nothing writes that format any more."""

    START = date(2026, 6, 5)

    def _fetch(self, tmp_path, monkeypatch, use_cache=False):
        archive_markets, live_markets = TestShardedFetch()._fixture_markets()
        archive = _FakeArchive(archive_markets)
        _install_sharded_fakes(monkeypatch, tmp_path, archive, TestShardedFetch.CUTOFF)
        out = historical.fetch_all_settled_markets(
            MagicMock(), _FakeLive(live_markets), start_date=self.START,
            use_cache=use_cache)
        return out, archive, live_markets

    def _again(self, live_markets, use_cache=True):
        live = _FakeLive(live_markets)
        out = historical.fetch_all_settled_markets(
            MagicMock(), live, start_date=self.START, use_cache=use_cache)
        return out, live

    def test_a_fetch_streams_into_the_cache_and_a_hit_streams_it_back(
            self, tmp_path, monkeypatch, caplog):
        out, archive, live_markets = self._fetch(tmp_path, monkeypatch)
        path = tmp_path / "cache" / "settled_markets_2026-06-05_nomve.jsonl.gz"
        assert isinstance(out, historical.SettledCorpus)
        assert out.path == path
        first, second = list(out), list(out)
        assert first == second and len(out) == len(first) > 0
        assert all(a is not b for a, b in zip(first, second, strict=True))
        # The file IS the corpus, in jsonl-v1 framing, and its meta repeats
        # the identity the filename encodes.
        assert _read_slice_file(path) == first
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            meta = json.loads(fh.readline())["meta"]
        expected_meta = historical._assembled_cache_meta(self.START, None)
        assert {k: meta[k] for k in expected_meta} == expected_meta
        assert not list((tmp_path / "cache").glob("settled_markets_*.json"))

        archive.calls = 0
        with caplog.at_level(logging.INFO):
            hit, live = self._again(live_markets)
        assert isinstance(hit, historical.SettledCorpus)
        assert list(hit) == first and len(hit) == len(first)
        assert archive.calls == 0 and live.calls == 0
        assert f"Loaded {len(first)} settled markets from cache" in caplog.text

    @pytest.mark.parametrize("damage", ["truncated", "mid_record", "other_kind"])
    def test_a_damaged_cache_is_a_miss_with_a_warning_and_is_rebuilt(
            self, tmp_path, monkeypatch, caplog, damage):
        out, archive, live_markets = self._fetch(tmp_path, monkeypatch)
        good, path = list(out), out.path
        if damage == "truncated":
            data = path.read_bytes()
            path.write_bytes(data[: len(data) // 2])
        elif damage == "mid_record":
            with gzip.open(path, "rb") as fh:
                raw = fh.read()
            with gzip.open(path, "wb") as fh:
                fh.write(raw[: raw.rindex(b"\n", 0, len(raw) - 1) + 10])
        else:  # a valid jsonl-v1 file of another kind copied onto the name
            _write_jsonl(path, {"kind": "live_settled_day", "include_mve": True,
                                "complete": True}, good)
        archive.calls = 0
        with caplog.at_level(logging.WARNING):
            rebuilt, _ = self._again(live_markets)
        assert "Corrupt or mismatched settled-market cache" in caplog.text
        assert archive.calls > 0  # rebuilt from the API + day slices, not served
        assert list(rebuilt) == good
        assert historical.SettledCorpus.open_validated(
            path, historical._assembled_cache_meta(self.START, None)) is not None

    def test_a_legacy_json_cache_is_rebuilt_and_retired(
            self, tmp_path, monkeypatch, caplog):
        # A legacy .json records neither its archive cutoff nor its frontier
        # day, so it cannot be brought up to date: it is not even read, the
        # window is re-assembled in full, and the committed rebuild deletes it.
        archive_markets, live_markets = TestShardedFetch()._fixture_markets()
        archive = _FakeArchive(archive_markets)
        _install_sharded_fakes(monkeypatch, tmp_path, archive, TestShardedFetch.CUTOFF)
        (tmp_path / "cache").mkdir(parents=True)
        legacy_path = tmp_path / "cache" / "settled_markets_2026-06-05_nomve.json"
        legacy_path.write_text(json.dumps([{"ticker": "OLD1"}, {"ticker": "OLD2"}]))
        with caplog.at_level(logging.INFO):
            out, live = self._again(live_markets)
        assert isinstance(out, historical.SettledCorpus)
        assert "OLD1" not in {m["ticker"] for m in out}
        assert archive.calls > 0 and live.calls > 0
        assert ("Legacy assembled cache settled_markets_2026-06-05_nomve.json cannot be "
                "brought up to date") in caplog.text
        assert "Loaded" not in caplog.text
        assert not legacy_path.exists()
        assert ("Removed the superseded legacy settled-market cache "
                "settled_markets_2026-06-05_nomve.json") in caplog.text

    def test_the_streamed_cache_wins_over_a_legacy_one_and_a_rebuild_retires_it(
            self, tmp_path, monkeypatch, caplog):
        out, archive, live_markets = self._fetch(tmp_path, monkeypatch)
        fresh = list(out)
        legacy_path = tmp_path / "cache" / "settled_markets_2026-06-05_nomve.json"
        legacy_path.write_text(json.dumps([{"ticker": "STALE"}]))

        hit, _ = self._again(live_markets)
        assert isinstance(hit, historical.SettledCorpus) and list(hit) == fresh
        # A hit changes nothing on disk.
        assert legacy_path.read_text() == '[{"ticker": "STALE"}]'

        archive.calls = 0
        with caplog.at_level(logging.INFO):
            refreshed, _ = self._again(live_markets, use_cache=False)
        assert archive.calls > 0
        assert isinstance(refreshed, historical.SettledCorpus)
        assert list(refreshed) == fresh
        # The committed rebuild supersedes the legacy file of the same
        # identity, as the old code's rebuild overwrote it in place — and says
        # so, since it can be a GB-scale file.
        assert not legacy_path.exists()
        assert ("Removed the superseded legacy settled-market cache "
                "settled_markets_2026-06-05_nomve.json") in caplog.text

    @pytest.mark.parametrize("loss", ["damaged", "vanished", "rename_reverted"])
    def test_a_superseded_legacy_cache_is_never_served_again(
            self, tmp_path, monkeypatch, caplog, loss):
        # SS-1 review: a legacy .json of the same identity used to outlive the
        # rebuild that superseded it and come back whenever the .jsonl.gz was
        # damaged (after a WARNING claiming a cache miss) or missing (silently)
        # — including the way iCloud reverted a committed rename while this repo
        # lived in iCloud-synced ~/Documents (until 2026-09-24). The stale
        # corpus must never be served.
        stale = [{"ticker": "STALE1"}, {"ticker": "STALE2"}]
        (tmp_path / "cache").mkdir(parents=True)
        legacy_path = tmp_path / "cache" / "settled_markets_2026-06-05_nomve.json"
        legacy_path.write_text(json.dumps(stale))
        # The operator's rebuild (the BS-02 / subtitle-drift remedy).
        out, archive, live_markets = self._fetch(tmp_path, monkeypatch)
        fresh = list(out)
        assert fresh and not legacy_path.exists()
        if loss == "damaged":
            data = out.path.read_bytes()
            out.path.write_bytes(data[: len(data) // 2])
        elif loss == "vanished":
            out.path.unlink()
        else:
            out.path.rename(out.path.with_name(out.path.name + ".tmp"))

        archive.calls = 0
        with caplog.at_level(logging.INFO):
            again, _ = self._again(live_markets)
        assert archive.calls > 0  # rebuilt, not served from any cache
        assert list(again) == fresh
        assert "STALE" not in caplog.text
        assert "Loaded" not in caplog.text

    def test_a_damaged_streamed_cache_rebuilds_rather_than_serving_a_legacy_file(
            self, tmp_path, monkeypatch, caplog):
        # The other half: even if a legacy file of the same identity is
        # present beside a DAMAGED streamed cache (its retirement failed, or
        # it was restored by hand), the brief's rule holds — an invalid
        # streamed cache is a WARNING and a REBUILD, never a fall-through to
        # the older assembly the streamed one superseded.
        out, archive, live_markets = self._fetch(tmp_path, monkeypatch)
        fresh = list(out)
        legacy_path = tmp_path / "cache" / "settled_markets_2026-06-05_nomve.json"
        legacy_path.write_text(json.dumps([{"ticker": "STALE"}]))
        data = out.path.read_bytes()
        out.path.write_bytes(data[: len(data) // 2])

        archive.calls = 0
        with caplog.at_level(logging.INFO):
            rebuilt, _ = self._again(live_markets)
        assert "Corrupt or mismatched settled-market cache" in caplog.text
        assert archive.calls > 0
        assert isinstance(rebuilt, historical.SettledCorpus)
        assert list(rebuilt) == fresh
        assert not legacy_path.exists()

    def test_a_rebuild_that_publishes_nothing_retires_nothing(self, tmp_path, monkeypatch):
        # The legacy file is deleted only AFTER the replacement is committed:
        # a rebuild that fails leaves the operator's existing cache in place,
        # exactly as the old atomic overwrite did.
        (tmp_path / "cache").mkdir(parents=True)
        legacy_path = tmp_path / "cache" / "settled_markets_2026-06-05_nomve.json"
        legacy_path.write_text(json.dumps([{"ticker": "KEEP"}]))
        archive_markets, live_markets = TestShardedFetch()._fixture_markets()
        _install_sharded_fakes(monkeypatch, tmp_path, _FakeArchive(archive_markets),
                               TestShardedFetch.CUTOFF)

        def titles(live_client, tickers, use_cache=True):
            # Between walk A and walk B: walk B cannot reproduce walk A.
            historical._day_store_path("live_days", _day_lo("2026-06-10")).unlink()
            return {}

        monkeypatch.setattr(historical, "_load_or_build_event_titles", titles)
        with pytest.raises(historical.SettledCorpusError):
            historical.fetch_all_settled_markets(
                MagicMock(), _FakeLive(live_markets), start_date=self.START,
                use_cache=False)
        assert legacy_path.read_text() == '[{"ticker": "KEEP"}]'
        assert not (tmp_path / "cache" / "settled_markets_2026-06-05_nomve.jsonl.gz").exists()

    def test_retiring_the_legacy_cache(self, tmp_path, caplog):
        streamed = tmp_path / "settled_markets_2026-06-05.jsonl.gz"
        # Absent: the common case, silently nothing.
        with caplog.at_level(logging.INFO):
            historical._retire_legacy_cache(tmp_path / "absent.json", streamed)
        assert caplog.text == ""
        # Cannot be removed (a directory stands in for a locked file): a
        # WARNING telling the operator to delete it, and the run goes on.
        blocked = tmp_path / "settled_markets_2026-06-05.json"
        blocked.mkdir()
        with caplog.at_level(logging.WARNING):
            historical._retire_legacy_cache(blocked, streamed)
        assert "Could not remove the superseded legacy settled-market cache" in caplog.text
        assert "Delete it by hand" in caplog.text
        assert blocked.exists()

    def test_a_corpus_walk_raises_when_its_file_is_replaced_or_vanishes(
            self, tmp_path, monkeypatch):
        out, _, _ = self._fetch(tmp_path, monkeypatch)
        records, n = list(out), len(out)
        assert n > 1
        # Replaced (atomically, by the same writer) with one record fewer: a
        # COMPLETE walk must not end as if nothing happened.
        _write_jsonl(out.path, historical._assembled_cache_meta(self.START, None),
                     records[:-1])
        with pytest.raises(historical.SettledCorpusError, match=f"held {n}"):
            list(out)
        # An abandoned walk claims nothing and is not checked.
        assert next(iter(out))["ticker"] == records[0]["ticker"]
        out.path.unlink()
        with pytest.raises(historical.SettledCorpusError, match="Re-run"):
            list(out)


class _NoNetwork:
    """A client that fails the test on ANY attribute access — a stronger zero-
    network pin than counting the calls one fake happens to serve."""

    def __getattr__(self, name):
        raise AssertionError(f"a cache hit touched the network client ({name})")


def _forbid_network(monkeypatch):
    """Make every network path of fetch_all_settled_markets fail the test:
    the signed raw GET (the cutoff read and the archive walk) and event-title
    resolution. Clients passed in should be _NoNetwork()."""
    def signed(*_a, **_k):
        raise AssertionError("a cache hit issued a signed GET")

    def titles(*_a, **_k):
        raise AssertionError("a cache hit resolved event titles")

    monkeypatch.setattr(historical, "_signed_raw_get", signed)
    monkeypatch.setattr(historical, "_load_or_build_event_titles", titles)


def _freeze_clock(monkeypatch, when):
    """Put the whole settled-market fetch on `when`: historical._utc_now is the
    one clock it reads (the same-day test, the live phase's frontier and every
    meta stamp). Returns a mutable holder, so a test can move the clock on."""
    clock = {"now": when}
    monkeypatch.setattr(historical, "_utc_now", lambda: clock["now"])
    return clock


class _TimedLive(_FakeLive):
    """A live endpoint that serves only what has settled by the frozen clock —
    the real endpoint cannot list a market before it settles, which is what
    leaves an assembly's frontier day partial."""

    def __init__(self, markets, clock, **kw):
        super().__init__(markets, **kw)
        self._all = list(self.markets)
        self._clock = clock

    def get_markets_without_preload_content(self, **kw):
        now = self._clock["now"].timestamp()
        self.markets = [m for m in self._all
                        if historical._iso_epoch(m["settlement_ts"]) <= now]
        return super().get_markets_without_preload_content(**kw)


class _ListedLive(_FakeLive):
    """Kalshi's list of settled markets as it stands at the frozen clock.

    A market can appear on the real list some minutes after the time it
    settled at, so each one here has a time it is listed at (its settlement,
    unless `listed` names a later one). `exclusive` makes the start of a
    request leave out a market settled exactly then, which the real endpoint
    may or may not do. `asked` records the start of every request's window.
    """

    def __init__(self, markets, clock, *, listed=None, exclusive=False, page_size=3):
        super().__init__(markets, page_size=page_size)
        self._all = list(self.markets)
        self._clock = clock
        self._listed = {t: historical._iso_epoch(at) for t, at in (listed or {}).items()}
        self._exclusive = exclusive
        self.asked: list[tuple[int, int | None]] = []

    def get_markets_without_preload_content(self, min_settled_ts=None,
                                            max_settled_ts=None, cursor=None, **kw):
        if cursor is None:
            self.asked.append((min_settled_ts, max_settled_ts))
        now = self._clock["now"].timestamp()
        settled = {id(m): historical._iso_epoch(m["settlement_ts"]) for m in self._all}
        self.markets = [
            m for m in self._all
            if max(settled[id(m)], self._listed.get(m["ticker"], 0)) <= now
            and not (self._exclusive and settled[id(m)] == min_settled_ts)]
        return super().get_markets_without_preload_content(
            min_settled_ts=min_settled_ts, max_settled_ts=max_settled_ts, cursor=cursor, **kw)


class _CutShort:
    """A Kalshi whose every reply ends after `markets` markets and says there are no more."""

    def __init__(self, live, markets):
        self._live, self._markets = live, markets

    def get_markets_without_preload_content(self, **kw):
        reply = json.loads(self._live.get_markets_without_preload_content(**kw).data)
        return _raw_resp({"markets": reply["markets"][:self._markets], "cursor": None})


class TestOpenDayFile:
    """Today's settled markets so far are kept in one file that each data pull
    tops up: it asks Kalshi only for what settled in the last hour or since,
    and keeps the file's older markets. The file must always hold exactly
    what a download of the whole day at that moment would, in the same
    order."""

    DAY = "2026-06-10"
    OVERLAP = config.DATA_PULL_OVERLAP_SECONDS
    MARGIN = config.DATA_PULL_SEARCH_MARGIN_SECONDS

    @pytest.fixture(autouse=True)
    def _folder(self, tmp_path, monkeypatch):
        monkeypatch.setattr(historical, "CACHE_DIR", tmp_path)
        # Small batches, so a download arrives in several pieces
        monkeypatch.setattr(historical, "SETTLED_FETCH_CHUNK_RECORDS", 2)
        self.day_lo = _day_lo(self.DAY)
        self.path = tmp_path / "open_day" / f"{self.DAY}.json.gz"
        self.clock = _freeze_clock(monkeypatch, self._at("12:00:00"))

    def _at(self, clock_time, day=None):
        return datetime.fromisoformat(f"{day or self.DAY}T{clock_time}+00:00")

    def _market(self, ticker, clock_time, day=None):
        day = day or self.DAY
        return _mk_raw_market(ticker, "2026-06-01T00:00:00Z", f"{day}T{clock_time}Z")

    def _markets(self):
        """One market every 20 minutes of the day, the last one just before midnight."""
        return [self._market(f"M{hour:02d}{minute:02d}", f"{hour:02d}:{minute:02d}:07")
                for hour in range(24) for minute in (1, 21, 41)] + [
            self._market("LAST", "23:59:58.5"),
            # Yesterday's, which a request from before midnight would also return
            self._market("YESTERDAY", "23:58:00", day="2026-06-09")]

    def _save(self, live, when):
        self.clock["now"] = when
        return historical.save_open_day(live, int(when.timestamp()))

    def _whole_day(self, live):
        """What a download of the whole day gives now."""
        return historical._fetch_live_window(
            live, self.day_lo, None, historical._FetchProgress("whole day"))

    def _header(self):
        with gzip.open(self.path, "rt", encoding="utf-8") as fh:
            return json.loads(fh.readline())["meta"]

    # ── the first save ────────────────────────────────────────────────────

    def test_the_first_save_holds_the_day_from_midnight(self):
        live = _ListedLive(self._markets(), self.clock)
        saved = self._save(live, self._at("09:30:00"))
        assert live.asked == [(self.day_lo, None)]
        assert _read_slice_file(self.path) == self._whole_day(live)
        assert _read_slice_file(self.path)[0]["ticker"] == "M0921"
        assert saved.markets == 9 * 3 + 2 and saved.kept == 0
        assert saved.newest_settled_ts == self._at("09:21:07").timestamp()

    def test_the_header_says_what_the_file_is(self):
        self._save(_ListedLive(self._markets(), self.clock), self._at("09:30:00"))
        header = self._header()
        assert {key: header[key] for key in (
            "kind", "include_mve", "complete", "day", "through_ts")} == {
            "kind": "live_open_day", "include_mve": config.INCLUDE_MVE_MARKETS,
            "complete": False, "day": self.DAY,
            "through_ts": int(self._at("09:30:00").timestamp())}
        # So it can never be read as a finished day, whatever folder it is in
        assert historical._day_store_load(self.path, historical._live_day_meta()) is None

    def test_a_day_with_no_market_yet_leaves_no_file(self):
        # Normal just after midnight. An empty file would be trusted later, and
        # a reply that is empty by mistake looks the same
        saved = self._save(_ListedLive([], self.clock), self._at("00:00:01"))
        assert not self.path.exists()
        assert saved == historical.OpenDaySave(markets=0, kept=0, newest_settled_ts=None)

    def test_the_through_time_is_when_the_download_began(self):
        # A market settled while it ran can be missing from the file, so the
        # next pull must look back from its start, not from its end
        live, clock = _ListedLive(self._markets(), self.clock), self.clock

        class Slow:
            """The same list, each reply of it taking two minutes."""

            def get_markets_without_preload_content(self, **kw):
                reply = live.get_markets_without_preload_content(**kw)
                clock["now"] += timedelta(minutes=2)
                return reply

        self._save(Slow(), self._at("09:30:00"))
        assert self.clock["now"] > self._at("09:40:00")
        assert self._header()["through_ts"] == int(self._at("09:30:00").timestamp())

    # ── a top-up equals a download of the whole day ───────────────────────

    @pytest.mark.parametrize("exclusive", [False, True])
    def test_a_top_up_asks_for_the_last_hour_and_equals_the_whole_day(self, exclusive):
        # C settles at the very second of the cut, D and E a moment either side
        cut = self._at("09:30:00") - timedelta(seconds=self.OVERLAP)
        near = [self._market(ticker, f"{at:%H:%M:%S.%f}") for ticker, at in (
            ("D", cut - timedelta(milliseconds=250)), ("C", cut),
            ("E", cut + timedelta(milliseconds=250)))]
        # Settled 09:10, listed 09:35: after the first save, inside the overlap
        late = self._market("LATE", "09:10:00")
        live = _ListedLive([*self._markets(), *near, late], self.clock,
                           listed={"LATE": f"{self.DAY}T09:35:00Z"}, exclusive=exclusive)
        self._save(live, self._at("09:30:00"))
        assert "LATE" not in {m["ticker"] for m in _read_slice_file(self.path)}
        live.asked.clear()
        saved = self._save(live, self._at("10:30:00"))
        assert live.asked == [(int(cut.timestamp()) - self.MARGIN, None)]
        got = _read_slice_file(self.path)
        assert got == self._whole_day(live)
        tickers = [m["ticker"] for m in got]
        assert len(set(tickers)) == len(tickers) and {"C", "D", "E", "LATE"} <= set(tickers)
        assert saved.markets == len(got)
        # The older ones came from the file, not from Kalshi
        assert saved.kept == tickers[::-1].index("D") + 1

    @pytest.mark.parametrize("exclusive", [False, True])
    def test_every_pull_of_a_day_equals_the_whole_day(self, exclusive):
        # Hourly pulls from the first second of the day, one in the first
        # minutes after midnight, and two missed hours in the middle. LATE is
        # listed 50 minutes after it settled, which every top-up still finds.
        live = _ListedLive([*self._markets(), self._market("LATE", "06:55:00")], self.clock,
                           listed={"LATE": f"{self.DAY}T07:45:00Z"}, exclusive=exclusive)
        times = ["00:00:00", "00:04:00", "01:00:00", "01:05:00", "02:05:00"] + [
            f"{hour:02d}:05:00" for hour in range(3, 24) if hour not in (11, 12)]
        for clock_time in times:
            self._save(live, self._at(clock_time))
            # Nothing has settled in the first second, so there is no file yet
            got = [] if clock_time == "00:00:00" else _read_slice_file(self.path)
            assert got == self._whole_day(live), clock_time
            live.asked.clear()
        assert "LATE" in {m["ticker"] for m in got}
        assert "YESTERDAY" not in {m["ticker"] for m in got}

    @pytest.mark.parametrize("first, whole", [
        ("00:59:59", True), ("01:00:00", True), ("01:00:01", False)])
    def test_the_first_hour_is_downloaded_from_midnight(self, first, whole):
        # A cut at or before midnight leaves nothing to keep from the file
        live = _ListedLive(self._markets(), self.clock)
        self._save(live, self._at(first))
        live.asked.clear()
        self._save(live, self._at("02:00:00"))
        assert (live.asked == [(self.day_lo, None)]) is whole
        assert _read_slice_file(self.path) == self._whole_day(live)

    def test_a_market_listed_after_the_overlap_is_missed(self):
        # The known limit: it settled more than an hour before it was listed,
        # so only the download of the finished day brings it in.
        live = _ListedLive([*self._markets(), self._market("LATE", "07:00:00")], self.clock,
                           listed={"LATE": f"{self.DAY}T08:30:00Z"})
        self._save(live, self._at("08:20:00"))
        self._save(live, self._at("09:20:00"))
        got = {m["ticker"] for m in _read_slice_file(self.path)}
        assert {m["ticker"] for m in self._whole_day(live)} - got == {"LATE"}

    def test_a_new_day_starts_a_new_file(self):
        live = _ListedLive([*self._markets(), self._market("NEXT", "00:10:00", "2026-06-11")],
                           self.clock)
        self._save(live, self._at("23:55:00"))
        live.asked.clear()
        self._save(live, self._at("00:55:00", "2026-06-11"))
        assert live.asked == [(_day_lo("2026-06-11"), None)]
        assert [m["ticker"] for m in _read_slice_file(
            self.path.with_name("2026-06-11.json.gz"))] == ["NEXT"]

    # ── a file that cannot be trusted ─────────────────────────────────────

    def _spoil_header(self, **changes):
        header, records = self._header(), _read_slice_file(self.path)
        for key, value in changes.items():
            if value is None:
                del header[key]
            else:
                header[key] = value
        _write_jsonl(self.path, header, records)

    @pytest.mark.parametrize("changes", [
        {"include_mve": not config.INCLUDE_MVE_MARKETS},
        {"kind": "live_settled_day"},
        {"complete": True},
        {"day": "2026-06-09"},
        {"through_ts": None},
        {"through_ts": True},
        {"through_ts": "1781085600"},
        {"through_ts": 1781085600.5},
        # Before the day, after it, and after now
        {"through_ts": 1781049599},
        {"through_ts": 1781136000},
        {"through_ts": 1781091001},
    ], ids=str)
    def test_a_header_that_does_not_fit_means_a_full_download(self, changes, caplog):
        live = _ListedLive(self._markets(), self.clock)
        self._save(live, self._at("10:00:00"))
        self._spoil_header(**changes)
        live.asked.clear()
        with caplog.at_level(logging.WARNING):
            self._save(live, self._at("11:30:00"))
        assert live.asked == [(self.day_lo, None)]
        assert _read_slice_file(self.path) == self._whole_day(live)
        assert "downloading the whole day" in caplog.text

    def test_the_header_values_above_mean_what_they_say(self):
        assert self.day_lo == 1781049600
        assert int(self._at("10:00:00").timestamp()) == 1781085600
        assert int(self._at("11:30:00").timestamp()) == 1781091000

    @pytest.mark.parametrize("damage", ["cut short", "not a market", "no settlement time",
                                        "oldest first"])
    def test_a_damaged_file_means_a_full_download(self, damage, caplog):
        live = _ListedLive(self._markets(), self.clock)
        self._save(live, self._at("10:00:00"))
        header, records = self._header(), _read_slice_file(self.path)
        if damage == "cut short":
            self.path.write_bytes(self.path.read_bytes()[:-40])
        elif damage == "not a market":
            _write_jsonl(self.path, header, [*records, ["a list"]])
        elif damage == "no settlement time":
            _write_jsonl(self.path, header, [*records[:-1], {"ticker": "M0001"}])
        else:
            _write_jsonl(self.path, header, records[::-1])
        live.asked.clear()
        with caplog.at_level(logging.WARNING):
            self._save(live, self._at("11:30:00"))
        assert live.asked == [(self.day_lo, None)]
        assert _read_slice_file(self.path) == self._whole_day(live)
        assert "downloading the whole day" in caplog.text

    # ── a reply that does not fit the file ────────────────────────────────

    def _reply_differs(self, change, caplog):
        """Save at 10:00, change what Kalshi lists, and top up at 11:00."""
        live = _ListedLive(self._markets(), self.clock)
        self._save(live, self._at("10:00:00"))
        change(live)
        live.asked.clear()
        with caplog.at_level(logging.WARNING):
            self._save(live, self._at("11:00:00"))
        assert [asked[0] for asked in live.asked] == [
            int(self._at("09:00:00").timestamp()) - self.MARGIN, self.day_lo]
        assert _read_slice_file(self.path) == self._whole_day(live)
        assert "downloading the whole day" in caplog.text

    def test_a_saved_market_missing_from_the_reply_means_a_full_download(self, caplog):
        def withdraw(live):
            live._all = [m for m in live._all if m["ticker"] != "M0921"]

        self._reply_differs(withdraw, caplog)
        assert "M0921" not in {m["ticker"] for m in _read_slice_file(self.path)}

    def test_a_market_settled_again_later_means_a_full_download(self, caplog):
        def settle_again(live):
            live._all = sorted(
                (dict(m, settlement_ts=f"{self.DAY}T10:30:00Z", result="no")
                 if m["ticker"] == "M0301" else m for m in live._all),
                key=lambda m: historical._iso_epoch(m["settlement_ts"]), reverse=True)

        self._reply_differs(settle_again, caplog)
        [again] = [m for m in _read_slice_file(self.path) if m["ticker"] == "M0301"]
        assert again["result"] == "no"

    @pytest.mark.parametrize("ticker, settled", [("M0301", "10:30:00"), ("M0921", "09:21:07")],
                             ids=["from before the cut", "from after the cut"])
    @pytest.mark.parametrize("result", ["", "scalar"])
    def test_a_saved_market_left_without_a_yes_or_no_means_a_full_download(
            self, caplog, ticker, settled, result):
        # Kalshi can void a settled market. A download leaves such a market
        # out, so the file must not bring it back
        def void(live):
            live._all = sorted(
                (dict(m, settlement_ts=f"{self.DAY}T{settled}Z", result=result)
                 if m["ticker"] == ticker else m for m in live._all),
                key=lambda m: historical._iso_epoch(m["settlement_ts"]), reverse=True)

        self._reply_differs(void, caplog)
        assert ticker not in {m["ticker"] for m in _read_slice_file(self.path)}

    def test_a_saved_market_left_without_a_settlement_time_means_a_full_download(self, caplog):
        def lose_the_time(live):
            [market] = [m for m in live._all if m["ticker"] == "M0301"]
            live._all.remove(market)
            real = live.get_markets_without_preload_content

            def reply(**kw):
                page = json.loads(real(**kw).data)
                return _raw_resp({**page, "markets": [dict(market, settlement_ts=None),
                                                      *page["markets"]]})

            live.get_markets_without_preload_content = reply

        self._reply_differs(lose_the_time, caplog)
        assert "M0301 no longer has" in caplog.text

    def test_a_market_that_never_had_a_yes_or_no_changes_nothing(self):
        # Most replies hold some of these: only one the file holds is a mismatch
        voided = _mk_raw_market("VOID", "2026-06-01T00:00:00Z", f"{self.DAY}T09:30:00Z", result="")
        live = _ListedLive([*self._markets(), voided], self.clock)
        self._save(live, self._at("10:00:00"))
        live.asked.clear()
        self._save(live, self._at("11:00:00"))
        assert [asked[0] for asked in live.asked] == [
            int(self._at("09:00:00").timestamp()) - self.MARGIN]
        assert _read_slice_file(self.path) == self._whole_day(live)

    def test_a_result_corrected_at_the_same_settlement_time_is_missed(self):
        # The other known limit: nothing Kalshi sends since the cut shows it,
        # so only the download of the finished day brings it in.
        live = _ListedLive(self._markets(), self.clock)
        self._save(live, self._at("10:00:00"))
        live._all = [dict(m, result="no") if m["ticker"] == "M0301" else m for m in live._all]
        self._save(live, self._at("11:00:00"))
        saved, whole = _read_slice_file(self.path), self._whole_day(live)
        assert [(a["ticker"], a["result"], b["result"]) for a, b in zip(saved, whole, strict=True)
                if a != b] == [("M0301", "yes", "no")]

    def test_a_reply_that_is_not_newest_first_means_a_full_download(self, caplog):
        def shuffle(live):
            late = [m for m in live._all if m["ticker"] in ("M0941", "M1001")]
            live._all = [m for m in live._all if m not in late] + late[::-1]

        self._reply_differs(shuffle, caplog)

    # ── a reply that holds too little ─────────────────────────────────────

    @pytest.mark.parametrize("markets", [0, 3], ids=["empty", "cut short"])
    @pytest.mark.parametrize("first, second, held", [
        # Kept from the cut on, but the reply does not fit; and downloaded from
        # midnight anyway, because the cut is before it
        ("10:00:00", "11:00:00", 31), ("00:59:00", "01:59:00", 4)])
    def test_a_bad_reply_never_replaces_a_fuller_file(self, markets, first, second, held):
        live = _ListedLive([*self._markets(), self._market("EARLY", "00:02:00")], self.clock,
                           page_size=100)
        self._save(live, self._at(first))
        before = self.path.read_bytes()
        assert len(_read_slice_file(self.path)) == held
        with pytest.raises(RuntimeError, match=rf"\b{markets}\b.*\b{held}\b"):
            self._save(_CutShort(live, markets), self._at(second))
        assert self.path.read_bytes() == before
        assert [p.name for p in self.path.parent.iterdir()] == [self.path.name]
        # The next pull, with a good reply, carries on from the file that stayed
        self._save(live, self._at(second))
        assert _read_slice_file(self.path) == self._whole_day(live)

    @pytest.mark.parametrize("gone, saved", [(6, True), (7, False)])
    def test_a_day_may_lose_a_few_markets_but_not_many(self, gone, saved):
        # 30 markets in the file, and 33 less the ones gone in the reply: 27 is
        # nine tenths of the file (config.DATA_PULL_MIN_KEPT_SHARE), 26 is less
        live = _ListedLive(self._markets(), self.clock)
        self._save(live, self._at("10:00:00"))
        before = self.path.read_bytes()
        names = [m["ticker"] for m in _read_slice_file(self.path)][:gone]
        live._all = [m for m in live._all if m["ticker"] not in names]
        if saved:
            self._save(live, self._at("11:00:00"))
            assert _read_slice_file(self.path) == self._whole_day(live)
            assert len(self._whole_day(live)) == 27
        else:
            with pytest.raises(RuntimeError, match=r"\b26\b.*\b30\b"):
                self._save(live, self._at("11:00:00"))
            assert self.path.read_bytes() == before

    def test_a_file_that_cannot_be_used_is_no_measure_of_a_reply(self):
        live = _ListedLive(self._markets(), self.clock, page_size=100)
        self._save(live, self._at("10:00:00"))
        self._spoil_header(day="2026-06-09")
        assert self._save(_CutShort(live, 3), self._at("11:00:00")).markets == 3

    def test_a_finished_day_s_file_that_cannot_be_deleted_is_one_warning(
            self, monkeypatch, caplog):
        folder = self.path.parent
        folder.mkdir()
        stuck, other = folder / "2026-06-07.json.gz", folder / "2026-06-08.json.gz"
        for path in (stuck, other):
            path.write_bytes(b"x")
        real_unlink = Path.unlink

        def refusing(path, *args, **kwargs):
            if path == stuck:
                raise PermissionError("no")
            real_unlink(path, *args, **kwargs)

        monkeypatch.setattr(Path, "unlink", refusing)
        assert historical.remove_finished_open_days(self.day_lo) == 1
        assert stuck.exists() and not other.exists()
        [warning] = [r for r in caplog.records if r.levelno >= logging.WARNING]
        assert "Could not delete" in warning.getMessage() and stuck.name in warning.getMessage()

    # ── a save that does not finish ───────────────────────────────────────

    def test_a_save_stopped_partway_leaves_the_old_file(self, monkeypatch):
        live = _ListedLive(self._markets(), self.clock)
        self._save(live, self._at("10:00:00"))
        before = self.path.read_bytes()
        real_write = historical._DayStreamWriter.write_record
        written = []

        def stopped(writer, record):
            if len(written) == 5:
                raise KeyboardInterrupt
            written.append(record)
            real_write(writer, record)

        monkeypatch.setattr(historical._DayStreamWriter, "write_record", stopped)
        with pytest.raises(KeyboardInterrupt):
            self._save(live, self._at("11:00:00"))
        assert self.path.read_bytes() == before
        assert [p.name for p in self.path.parent.iterdir()] == [self.path.name]

    def test_a_failed_download_leaves_the_old_file(self):
        live = _ListedLive(self._markets(), self.clock)
        self._save(live, self._at("10:00:00"))
        before = self.path.read_bytes()
        broken = MagicMock()
        broken.get_markets_without_preload_content.side_effect = RuntimeError("no answer")
        with pytest.raises(RuntimeError, match="no answer"):
            self._save(broken, self._at("11:00:00"))
        assert self.path.read_bytes() == before

    @pytest.mark.parametrize("outcome", ["saved", "full download", "failed"])
    def test_no_private_copy_is_left_open(self, monkeypatch, outcome):
        spools = []
        real_init = historical._FrontierSpool.__init__

        def recording(spool, directory):
            real_init(spool, directory)
            spools.append(spool)

        monkeypatch.setattr(historical._FrontierSpool, "__init__", recording)
        live = _ListedLive(self._markets(), self.clock)
        self._save(live, self._at("10:00:00"))
        if outcome == "full download":
            live._all = [m for m in live._all if m["ticker"] != "M0921"]
        elif outcome == "failed":
            live = MagicMock()
            live.get_markets_without_preload_content.side_effect = RuntimeError("no answer")
        try:
            self._save(live, self._at("11:00:00"))
        except RuntimeError:
            assert outcome == "failed"
        assert len(spools) > 1 and all(spool._closed for spool in spools)

    # ── clearing up ───────────────────────────────────────────────────────

    @pytest.mark.parametrize("hours_after_midnight, removed", [
        # Yesterday's stays until a pull saves that day whole, six hours after
        # it ended (config.DATA_PULL_DAY_SETTLE_SECONDS): it is held against it
        (0, 1), (5.99, 1), (6, 2)])
    def test_only_files_of_finished_days_are_removed(self, hours_after_midnight, removed):
        folder = self.path.parent
        folder.mkdir()
        # The odd names come first in the folder's order: they stop nothing
        for name in ("0-notes.json.gz", "2026-06-08.json.gz", "2026-06-09.json.gz",
                     "2026-06-10.json.gz", "2026-06-11.json.gz", "2026-06-09.txt"):
            (folder / name).write_bytes(b"x")
        now_ts = self.day_lo + int(hours_after_midnight * 3600)
        assert historical.remove_finished_open_days(now_ts) == removed
        assert sorted(p.name for p in folder.iterdir()) == [
            "0-notes.json.gz", *(["2026-06-09.json.gz"] if removed == 1 else []),
            "2026-06-09.txt", "2026-06-10.json.gz", "2026-06-11.json.gz"]

    def test_no_folder_is_nothing_to_remove(self):
        assert historical.remove_finished_open_days(self.day_lo) == 0

    def test_old_temporary_files_go_from_its_folder_too(self):
        self.path.parent.mkdir()
        left = self.path.with_name(f".{self.path.name}.{_ended_process()}.tmp")
        left.write_bytes(b"half a file")
        os.utime(left, (0, 0))
        assert historical.remove_old_temporary_files() == 1 and not left.exists()


class TestCorpusProvenance:
    """DR-13 and M3 of the 2026-09-24 7-day-run review. A cache hit used to
    log one "Loaded N" line and return: nothing said the corpus stops at its
    assembly while the window runs to today. Now the archive cutoff and the
    frontier day are stamped into the streamed cache (informational, never
    part of its identity), and a hit on a cache assembled TODAY (UTC)
    announces what it covers with ZERO network calls; one from an earlier
    day is extended (TestCacheExtension). The post-cutoff "structurally
    0-trade" WARNING is gone: a post-cutoff market is priced from the live
    candlestick endpoint."""

    PRE = date(2026, 6, 5)     # before TestShardedFetch.CUTOFF (2026-06-10)
    POST = date(2026, 6, 10)   # exactly on it: at-or-after is post-cutoff
    CUTOFF_DT = datetime(2026, 6, 10, tzinfo=UTC)

    def _fetch(self, tmp_path, monkeypatch, start):
        archive_markets, live_markets = TestShardedFetch()._fixture_markets()
        archive = _FakeArchive(archive_markets)
        _install_sharded_fakes(monkeypatch, tmp_path, archive, TestShardedFetch.CUTOFF)
        out = historical.fetch_all_settled_markets(
            MagicMock(), _FakeLive(live_markets), start_date=start, use_cache=False)
        return out, archive, live_markets

    @staticmethod
    def _hit(start):
        return historical.fetch_all_settled_markets(
            _NoNetwork(), _NoNetwork(), start_date=start, use_cache=True)

    @staticmethod
    def _meta_of(path):
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            return json.loads(fh.readline())["meta"]

    # ── the stamp and the fresh provenance ────────────────────────────────

    def test_a_fresh_assembly_stamps_the_cutoff_and_carries_its_provenance(
            self, tmp_path, monkeypatch):
        before = datetime.now(UTC)
        out, _, _ = self._fetch(tmp_path, monkeypatch, self.PRE)
        after = datetime.now(UTC)
        meta = self._meta_of(out.path)
        assert meta["archive_cutoff_ts"] == int(self.CUTOFF_DT.timestamp())
        assert before <= datetime.fromisoformat(meta["assembled_at"]) <= after
        # The partial day the live phase captured: today's UTC midnight
        assert meta["live_frontier_ts"] == _day_lo(before.date().isoformat())
        prov = out.provenance
        # M9: the assembly's counts ride along too — with no prefilter nothing
        # is rejected, and the counts keep exactly the corpus's records
        counts = prov.assembly_counts
        assert counts is not None and counts.rejected == 0
        assert counts.kept == len(out) and counts.settled >= len(out)
        assert meta["assembly_counts"] == {
            "settled": counts.settled, "rejected": 0, "duplicates": counts.duplicates}
        assert prov == historical.CorpusProvenance(
            from_cache=False, assembled_at=datetime.fromisoformat(meta["assembled_at"]),
            archive_cutoff=self.CUTOFF_DT, assembly_counts=counts)

    def test_the_stamp_is_informational_not_identity(self, tmp_path, monkeypatch):
        # A file whose informational keys differ from anything this run would
        # write is still served — they describe WHEN, not WHICH request.
        out, _, _ = self._fetch(tmp_path, monkeypatch, self.PRE)
        records = list(out)
        meta = {**historical._assembled_cache_meta(self.PRE, None),
                "assembled_at": "2026-06-20T08:00:00+00:00",
                "archive_cutoff_ts": int(datetime(2026, 5, 1, tzinfo=UTC).timestamp()),
                "live_frontier_ts": _day_lo("2026-06-20")}
        _write_jsonl(out.path, meta, records)
        _forbid_network(monkeypatch)
        # Later the same UTC day: served as it is
        _freeze_clock(monkeypatch, datetime(2026, 6, 20, 22, tzinfo=UTC))
        hit = self._hit(self.PRE)
        assert list(hit) == records
        assert hit.provenance.archive_cutoff == datetime(2026, 5, 1, tzinfo=UTC)
        assert hit.provenance.assembled_at == datetime(2026, 6, 20, 8, tzinfo=UTC)

    # ── the hit announcement ──────────────────────────────────────────────

    def test_a_hit_announces_what_it_covers_with_zero_network_calls(
            self, tmp_path, monkeypatch, caplog):
        out, _, _ = self._fetch(tmp_path, monkeypatch, self.PRE)
        fresh = out.provenance
        _forbid_network(monkeypatch)
        caplog.clear()
        with caplog.at_level(logging.INFO):
            hit = self._hit(self.PRE)
        assert list(hit) == list(out)
        # The same meta block, read back: identical facts, flagged as cached.
        assert hit.provenance == historical.CorpusProvenance(
            from_cache=True, assembled_at=fresh.assembled_at,
            archive_cutoff=fresh.archive_cutoff,
            assembly_counts=fresh.assembly_counts)
        text = caplog.text
        assert f"Loaded {len(out)} settled markets from cache" in text
        # ...with the assembly's counts, as of assembly (M9)
        counts = fresh.assembly_counts
        assert (f"Loaded {len(out)} settled markets from cache — as assembled, of "
                f"{counts.settled} records settled since {self.PRE} "
                f"({counts.duplicates} duplicate or blank tickers)") in text
        assert (f"Assembled cache {out.path.name} was assembled at "
                f"{fresh.assembled_at:%Y-%m-%d %H:%M UTC}") in text
        assert ("earlier today (UTC), so it is served as it is and holds no market "
                "settled after that moment") in text
        assert "archive cutoff at assembly: 2026-06-10" in text
        # What brings it up to date: the next UTC day's first run, or now
        assert "The first run on a later UTC day extends it through that day" in text
        assert "--no-cache re-assembles it in full now" in text
        # A hit warns about nothing.
        assert not [r for r in caplog.records if r.levelname == "WARNING"]

    def test_a_post_cutoff_window_draws_no_warning_fresh_or_cached(
            self, tmp_path, monkeypatch, caplog):
        # A window starting on the cutoff used to draw a "structurally
        # 0-trade" WARNING on a miss and again, as of assembly, on a hit. Its
        # markets are priced from the live candlestick endpoint now, so
        # neither path warns; the cutoff is still reported as information.
        with caplog.at_level(logging.WARNING):
            out, _, _ = self._fetch(tmp_path, monkeypatch, self.POST)
        assert not [r for r in caplog.records if r.levelname == "WARNING"
                    and "archive cutoff" in r.getMessage()]
        assert out.provenance.archive_cutoff == self.CUTOFF_DT

        caplog.clear()
        _forbid_network(monkeypatch)
        with caplog.at_level(logging.INFO):
            hit = self._hit(self.POST)
        assert hit.provenance.from_cache is True
        assert "archive cutoff at assembly: 2026-06-10" in caplog.text
        assert not [r for r in caplog.records if r.levelname == "WARNING"]
        assert "structurally" not in caplog.text

    def test_a_cache_written_before_the_stamps_is_served_the_day_it_was_assembled(
            self, tmp_path, monkeypatch, caplog):
        # A streamed cache written before archive_cutoff_ts and
        # live_frontier_ts existed carries assembled_at alone: the day it was
        # assembled it is served as it is, and says the cutoff is unknown.
        out, _, _ = self._fetch(tmp_path, monkeypatch, self.POST)
        records = list(out)
        _write_jsonl(out.path, {**historical._assembled_cache_meta(self.POST, None),
                                "assembled_at": "2026-06-11T09:30:00+00:00"}, records)
        _forbid_network(monkeypatch)
        _freeze_clock(monkeypatch, datetime(2026, 6, 11, 23, 59, tzinfo=UTC))
        caplog.clear()
        with caplog.at_level(logging.INFO):
            hit = self._hit(self.POST)
        assert list(hit) == records
        assert hit.provenance == historical.CorpusProvenance(
            from_cache=True, assembled_at=datetime(2026, 6, 11, 9, 30, tzinfo=UTC),
            archive_cutoff=None)
        assert "the archive cutoff was not recorded" in caplog.text
        assert not [r for r in caplog.records if r.levelname == "WARNING"]

    def test_a_cache_without_a_cutoff_is_rebuilt_on_a_later_day(
            self, tmp_path, monkeypatch, caplog):
        # ...and on any later day it cannot be extended (nothing says where its
        # archive part ends), so the window is re-assembled in full.
        out, archive, live_markets = self._fetch(tmp_path, monkeypatch, self.PRE)
        fresh = list(out)
        _write_jsonl(out.path, {**historical._assembled_cache_meta(self.PRE, None),
                                "assembled_at": "2026-06-11T09:30:00+00:00"}, fresh[:1])
        archive.calls = 0
        with caplog.at_level(logging.INFO):
            again = historical.fetch_all_settled_markets(
                MagicMock(), _FakeLive(live_markets), start_date=self.PRE, use_cache=True)
        assert archive.calls > 0 and list(again) == fresh
        assert ("records no archive cutoff, so it cannot be brought up to date — "
                "re-assembling the window in full") in caplog.text

    def test_an_empty_cache_without_a_cutoff_rebuilds_and_never_falls_through_to_legacy(
            self, tmp_path, monkeypatch, caplog):
        # An EMPTY cache used to be served at any age (DR-13); an earlier day's
        # is now extended or rebuilt like any other. This one records no cutoff,
        # so it is rebuilt — and a legacy file of the same stem beside it is an
        # older assembly: never served, and retired by the rebuild's commit.
        out, archive, live_markets = self._fetch(tmp_path, monkeypatch, self.PRE)
        fresh = list(out)
        meta = {**historical._assembled_cache_meta(self.PRE, None),
                "assembled_at": (datetime.now(UTC) - timedelta(days=30)).isoformat()}
        _write_jsonl(out.path, meta, [])
        legacy = tmp_path / "cache" / "settled_markets_2026-06-05_nomve.json"
        legacy.write_text(json.dumps([{"ticker": "LEG"}]))
        archive.calls = 0
        with caplog.at_level(logging.INFO):
            again = historical.fetch_all_settled_markets(
                MagicMock(), _FakeLive(live_markets), start_date=self.PRE,
                use_cache=True)
        assert isinstance(again, historical.SettledCorpus)
        assert archive.calls > 0 and list(again) == fresh
        assert "LEG" not in {m["ticker"] for m in again}
        assert not legacy.exists()
        assert "records no archive cutoff" in caplog.text
        assert "Removed the superseded legacy settled-market cache" in caplog.text

    # ── the derivation itself ─────────────────────────────────────────────

    @pytest.mark.parametrize("meta, expected", [
        ({"start_date": "2026-06-10", "archive_cutoff_ts": 1_781_049_600},
         datetime(2026, 6, 10, tzinfo=UTC)),
        ({"start_date": "2026-06-10", "archive_cutoff_ts": 1_781_049_601},
         datetime(2026, 6, 10, 0, 0, 1, tzinfo=UTC)),
        # Read by TYPE: a bool is an int subclass and is no epoch
        ({"start_date": "2026-06-10", "archive_cutoff_ts": True}, None),
        ({"start_date": "2026-06-10", "archive_cutoff_ts": "1781049600"}, None),
        ({"start_date": "2026-06-10"}, None),
        # Outside the range a datetime holds: unreadable, never an exception
        ({"start_date": "2026-06-10", "archive_cutoff_ts": 10**20}, None),
        # The start date no longer matters to the cutoff it reports
        ({"start_date": "garbage", "archive_cutoff_ts": 1_781_049_600},
         datetime(2026, 6, 10, tzinfo=UTC)),
    ])
    def test_the_cutoff_derivation(self, meta, expected):
        prov = historical._corpus_provenance(meta, from_cache=True)
        assert prov.archive_cutoff == expected

    @pytest.mark.parametrize("raw, expected", [
        ("2026-09-24T12:37:49.789667+00:00",
         datetime(2026, 9, 24, 12, 37, 49, 789667, tzinfo=UTC)),
        ("2026-09-24T05:37:49-07:00", datetime(2026, 9, 24, 12, 37, 49, tzinfo=UTC)),
        ("2026-09-24T12:37:49", datetime(2026, 9, 24, 12, 37, 49, tzinfo=UTC)),
        ("yesterday", None),
        (1_790_000_000, None),
        (None, None),
    ])
    def test_the_assembly_stamp_is_read_as_a_utc_instant(self, raw, expected):
        assert historical._parse_assembled_at(raw) == expected


class TestCacheExtension:
    """Every backtest runs through the most recent available day. An assembled
    cache from an earlier UTC day used to be served unchanged at any age, so a
    run on a later day silently stopped at the cache's day; it is now EXTENDED
    (_extend_assembled_cache): one /historical/cutoff read, then the live
    endpoint's settled days from the cache's frontier day onward are spliced
    in after its archive part and before its older live days. With the cutoff
    unchanged the result equals a fresh assembly record for record; a cutoff
    that moved past the frontier day, a cache that records no cutoff, or a
    legacy cache is re-assembled in full; and a failure while extending is a
    WARNING and the cache is served as it was."""

    START = date(2026, 6, 5)
    CUTOFF = "2026-06-10T00:00:00Z"
    T1 = datetime(2026, 6, 11, 12, tzinfo=UTC)   # the first assembly: 06-11 is partial
    T2 = datetime(2026, 6, 13, 10, tzinfo=UTC)   # two days later
    COMBO = "KXMVECROSSCATEGORY-S1"

    @classmethod
    def _markets(cls):
        archive, live = TestShardedFetch()._fixture_markets()
        live = live + [
            # A combo settled on 06-10, before the first assembly
            _mk_raw_market("CMB", "2026-06-10T07:00:00Z", "2026-06-10T08:00:00Z",
                           event_ticker=cls.COMBO),
            # Settled on 06-11 AFTER the first assembly (its partial frontier day)
            _mk_raw_market("L4", "2026-06-11T10:00:00Z", "2026-06-11T15:00:00Z"),
            # Whole days after it, and the second run's own partial day
            _mk_raw_market("L5", "2026-06-12T01:00:00Z", "2026-06-12T05:00:00Z"),
            _mk_raw_market("L6", "2026-06-13T01:00:00Z", "2026-06-13T03:00:00Z"),
            # Not settled yet at T2
            _mk_raw_market("L7", "2026-06-13T04:00:00Z", "2026-06-13T20:00:00Z"),
        ]
        return archive, live

    def _install(self, monkeypatch, tmp_path, *, cache="cache", blank=(),
                 cutoff=None):
        """Fakes behind the fetch: the archive, a movable cutoff (cutoff["iso"],
        None to make the read fail), titles for every requested event except
        those in `blank`, and a clock frozen at T1. Returns the call record."""
        archive_markets, live_markets = self._markets()
        archive = _FakeArchive(archive_markets)
        monkeypatch.setattr(historical, "CACHE_DIR", tmp_path / cache)
        cutoff = cutoff if cutoff is not None else {"iso": self.CUTOFF}
        calls = {"cutoff": 0, "titles": [], "archive": archive, "cutoff_iso": cutoff}

        def fake_signed_get(client, path, **params):
            if path.endswith("/historical/cutoff"):
                calls["cutoff"] += 1
                if cutoff["iso"] is None:
                    raise RuntimeError("cutoff read failed")
                return _raw_resp({"market_settled_ts": cutoff["iso"]})
            assert path.endswith("/historical/markets")
            return _raw_resp(archive.page(**params))

        def fake_titles(live_client, tickers, use_cache=True):
            calls["titles"].append(set(tickers))
            return {t: ("" if t in blank else f"Title {t}") for t in tickers}

        monkeypatch.setattr(historical, "_signed_raw_get", fake_signed_get)
        monkeypatch.setattr(historical, "_load_or_build_event_titles", fake_titles)
        calls["clock"] = _freeze_clock(monkeypatch, self.T1)
        calls["live"] = _TimedLive(live_markets, calls["clock"])
        return calls

    def _fetch(self, calls, *, use_cache, **kw):
        return historical.fetch_all_settled_markets(
            MagicMock(), calls["live"], start_date=self.START, use_cache=use_cache, **kw)

    def _fresh_at(self, monkeypatch, tmp_path, when, **kw):
        """A fresh, full assembly at `when` in a cache directory of its own."""
        calls = self._install(monkeypatch, tmp_path, cache="fresh")
        calls["clock"]["now"] = when
        return list(self._fetch(calls, use_cache=False, **kw))

    @staticmethod
    def _meta_of(path):
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            return json.loads(fh.readline())["meta"]

    # ── the extension equals a fresh assembly ─────────────────────────────

    def test_a_next_day_hit_extends_the_cache_to_equal_a_fresh_assembly(
            self, tmp_path, monkeypatch, caplog):
        calls = self._install(monkeypatch, tmp_path)
        first = self._fetch(calls, use_cache=False)
        first_records = list(first)
        tickers = {m["ticker"] for m in first_records}
        # The first assembly's partial day: L3 settled before T1, L4 after
        assert "L3" in tickers and "L4" not in tickers and "L5" not in tickers
        assert self._meta_of(first.path)["live_frontier_ts"] == _day_lo("2026-06-11")

        calls["clock"]["now"] = self.T2
        calls["archive"].calls = 0
        with caplog.at_level(logging.INFO):
            extended = self._fetch(calls, use_cache=True)
        got = list(extended)
        # The archive is never re-read: one cutoff read and the live days
        assert calls["archive"].calls == 0 and calls["cutoff"] == 2
        fresh = self._fresh_at(monkeypatch, tmp_path, self.T2)
        assert got == fresh, "the extension must equal a fresh assembly, in order"
        assert {"L4", "L5", "L6"} <= {m["ticker"] for m in got}
        assert "L7" not in {m["ticker"] for m in got}
        # What the extended cache says about itself
        meta = self._meta_of(extended.path)
        assert meta["live_frontier_ts"] == _day_lo("2026-06-13")
        assert datetime.fromisoformat(meta["full_assembly_at"]) == self.T1
        assert "assembly_counts" not in meta
        assert extended.provenance == historical.CorpusProvenance(
            from_cache=False, assembled_at=self.T2,
            archive_cutoff=datetime(2026, 6, 10, tzinfo=UTC), full_assembly_at=self.T1)
        text = caplog.text
        assert "Extending assembled cache settled_markets_2026-06-05_nomve.jsonl.gz" in text
        # Kept everything but the partial day's one record (L3), added L3-L6
        assert (f"kept {len(first_records) - 1} of its {len(first_records)} settled "
                f"markets (dropped 1 settled on or after 2026-06-11") in text
        assert "added 4 settled markets of" in text
        assert "Extended assembled cache settled_markets_2026-06-05_nomve.jsonl.gz" in text
        assert "Loaded" not in text
        assert not [r for r in caplog.records if r.levelname == "WARNING"]

    def test_later_the_same_day_it_is_served_with_zero_network_calls(
            self, tmp_path, monkeypatch, caplog):
        calls = self._install(monkeypatch, tmp_path)
        self._fetch(calls, use_cache=False)
        calls["clock"]["now"] = self.T2
        extended = list(self._fetch(calls, use_cache=True))
        # Five hours on, the same UTC day: no read of any kind
        calls["clock"]["now"] = self.T2 + timedelta(hours=5)
        _forbid_network(monkeypatch)
        caplog.clear()
        with caplog.at_level(logging.INFO):
            hit = historical.fetch_all_settled_markets(
                _NoNetwork(), _NoNetwork(), start_date=self.START, use_cache=True)
        assert list(hit) == extended
        assert hit.provenance.from_cache is True
        # Today's own cache, not an earlier day's served after a failure
        assert hit.provenance.stale is False
        assert hit.provenance.full_assembly_at == self.T1
        assert ("by extending a full assembly of 2026-06-11 12:00 UTC, earlier today "
                "(UTC), so it is served as it is") in caplog.text

    def test_a_second_extension_keeps_the_full_assembly_time(
            self, tmp_path, monkeypatch):
        calls = self._install(monkeypatch, tmp_path)
        self._fetch(calls, use_cache=False)
        calls["clock"]["now"] = self.T2
        self._fetch(calls, use_cache=True)
        calls["clock"]["now"] = datetime(2026, 6, 14, 9, tzinfo=UTC)
        again = self._fetch(calls, use_cache=True)
        assert again.provenance.full_assembly_at == self.T1
        assert again.provenance.assembled_at == datetime(2026, 6, 14, 9, tzinfo=UTC)
        assert "L7" in {m["ticker"] for m in again}
        assert list(again) == self._fresh_at(
            monkeypatch, tmp_path, datetime(2026, 6, 14, 9, tzinfo=UTC))

    def test_with_a_prefilter_it_still_equals_a_fresh_assembly(
            self, tmp_path, monkeypatch, caplog):
        def pred(m):
            return m["ticker"] != "L5"

        kw = {"prefilter": pred, "prefilter_tag": "t"}
        calls = self._install(monkeypatch, tmp_path)
        self._fetch(calls, use_cache=False, **kw)
        calls["clock"]["now"] = self.T2
        with caplog.at_level(logging.INFO):
            extended = list(self._fetch(calls, use_cache=True, **kw))
        assert extended == self._fresh_at(monkeypatch, tmp_path, self.T2, **kw)
        assert "L5" not in {m["ticker"] for m in extended}
        assert "added 3 eligible markets of" in caplog.text
        assert "1 rejected by the prefilter t" in caplog.text

    def test_a_cache_without_a_frontier_stamp_is_extended_from_the_day_before(
            self, tmp_path, monkeypatch):
        # A cache written before live_frontier_ts existed: its assembly could
        # have run across a UTC midnight, so it is extended from the day
        # BEFORE the one it was assembled on (a stored slice costs a read).
        calls = self._install(monkeypatch, tmp_path)
        first = self._fetch(calls, use_cache=False)
        records = list(first)
        meta = self._meta_of(first.path)
        del meta["live_frontier_ts"]
        _write_jsonl(first.path, meta, records)
        seen = []
        real_phase = historical._fetch_live_phase

        def spy(client, lo, now_ts, keep=None, **k):
            seen.append(lo)
            return real_phase(client, lo, now_ts, keep, **k)

        monkeypatch.setattr(historical, "_fetch_live_phase", spy)
        calls["clock"]["now"] = self.T2
        got = list(self._fetch(calls, use_cache=True))
        assert seen == [_day_lo("2026-06-10")]
        monkeypatch.setattr(historical, "_fetch_live_phase", real_phase)
        assert got == self._fresh_at(monkeypatch, tmp_path, self.T2)

    def test_a_stamp_less_cache_whose_assembly_took_two_days_loses_nothing(
            self, tmp_path, monkeypatch):
        # Its live fetch ran on 06-11 (a partial day), but it was stamped two
        # UTC midnights later. Extending from the day before the stamp (06-12)
        # would drop the rest of 06-11 for good — L4, settled 06-11 15:00 —
        # so it is extended from the day its newest live record settled on.
        calls = self._install(monkeypatch, tmp_path)
        first = self._fetch(calls, use_cache=False)
        records = list(first)
        assert "L4" not in {m["ticker"] for m in records}
        meta = self._meta_of(first.path)
        del meta["live_frontier_ts"]
        meta["assembled_at"] = datetime(2026, 6, 13, 1, tzinfo=UTC).isoformat()
        _write_jsonl(first.path, meta, records)
        seen = []
        real_phase = historical._fetch_live_phase

        def spy(client, lo, now_ts, keep=None, **k):
            seen.append(lo)
            return real_phase(client, lo, now_ts, keep, **k)

        monkeypatch.setattr(historical, "_fetch_live_phase", spy)
        when = datetime(2026, 6, 14, 9, tzinfo=UTC)
        calls["clock"]["now"] = when
        got = list(self._fetch(calls, use_cache=True))
        assert seen and seen[0] <= _day_lo("2026-06-11")
        assert "L4" in {m["ticker"] for m in got}
        monkeypatch.setattr(historical, "_fetch_live_phase", real_phase)
        assert got == self._fresh_at(monkeypatch, tmp_path, when)

    def test_a_record_settled_at_the_frontier_midnight_survives_an_exclusive_min(
            self, tmp_path, monkeypatch):
        # Under an endpoint that reads min_settled_ts as exclusive (and
        # max_settled_ts as inclusive), a record settled exactly at 06-11
        # 00:00 reaches a fresh assembly only through the 06-10 day slice. The
        # extension from 06-11 asks from that very second, so the old cache's
        # copy must be kept.
        mid = _mk_raw_market("MID", "2026-06-10T20:00:00Z", "2026-06-11T00:00:00Z")

        class _ExclusiveMin(_TimedLive):
            def get_markets_without_preload_content(self, min_settled_ts=None, **kw):
                now = self._clock["now"].timestamp()
                self.markets = [m for m in self._all
                                if historical._iso_epoch(m["settlement_ts"]) <= now
                                and (min_settled_ts is None or
                                     historical._iso_epoch(m["settlement_ts"]) > min_settled_ts)]
                return _FakeLive.get_markets_without_preload_content(
                    self, min_settled_ts=min_settled_ts, **kw)

        def install(cache):
            calls = self._install(monkeypatch, tmp_path, cache=cache)
            _archive, live = self._markets()
            calls["live"] = _ExclusiveMin(live + [mid], calls["clock"])
            return calls

        calls = install("cache")
        assert "MID" in {m["ticker"] for m in self._fetch(calls, use_cache=False)}
        calls["clock"]["now"] = self.T2
        got = list(self._fetch(calls, use_cache=True))
        assert "MID" in {m["ticker"] for m in got}
        fresh = install("fresh")
        fresh["clock"]["now"] = self.T2
        assert got == list(self._fetch(fresh, use_cache=False))

    @pytest.mark.parametrize("key, value, extends", [
        ("live_frontier_ts", -10**12, True),     # read as unrecorded: the day-before rule
        ("archive_cutoff_ts", 10**15, False),    # read as unrecorded: re-assembled in full
    ])
    def test_a_meta_value_no_datetime_holds_never_raises(
            self, tmp_path, monkeypatch, caplog, key, value, extends):
        calls = self._install(monkeypatch, tmp_path)
        first = self._fetch(calls, use_cache=False)
        records = list(first)
        meta = self._meta_of(first.path)
        meta[key] = value
        _write_jsonl(first.path, meta, records)
        calls["clock"]["now"] = self.T2
        with caplog.at_level(logging.INFO):
            got = list(self._fetch(calls, use_cache=True))
        assert got == self._fresh_at(monkeypatch, tmp_path, self.T2)
        assert ("Extended assembled cache" in caplog.text) is extends
        assert ("records no archive cutoff" in caplog.text) is (not extends)

    def test_an_assembly_stamp_with_no_utc_instant_reads_as_unrecorded(self):
        assert historical._parse_assembled_at("0001-01-01T00:30:00+01:00") is None
        assert historical._meta_epoch(True) is None
        assert historical._meta_epoch(10**15) is None
        assert historical._meta_epoch(1_781_000_000) == 1_781_000_000

    def test_an_empty_cache_is_extended_like_any_other(self, tmp_path, monkeypatch, caplog):
        # An EMPTY cache used to be served at any age (DR-13); an earlier
        # day's is extended now. It said nothing settled in its window before
        # its frontier day, so only what settled since is added.
        calls = self._install(monkeypatch, tmp_path)
        first = self._fetch(calls, use_cache=False)
        meta = self._meta_of(first.path)
        del meta["assembly_counts"]          # they described the full corpus
        _write_jsonl(first.path, meta, [])
        calls["clock"]["now"] = self.T2
        with caplog.at_level(logging.INFO):
            got = self._fetch(calls, use_cache=True)
        assert {m["ticker"] for m in got} == {"L3", "L4", "L5", "L6"}
        assert not [r for r in caplog.records if r.levelname == "WARNING"]

    # ── titles ────────────────────────────────────────────────────────────

    def test_titles_are_resolved_for_new_records_and_old_blank_non_combos(
            self, tmp_path, monkeypatch):
        # The first assembly could not title EV-L2 or the combo; the
        # extension asks again for EV-L2 (a non-combo's title shapes the
        # pairs) but not for the combo, and keeps every title it already had.
        calls = self._install(monkeypatch, tmp_path, blank={"EV-L2", self.COMBO})
        self._fetch(calls, use_cache=False)
        monkeypatch.setattr(historical, "_load_or_build_event_titles",
                            lambda live_client, tickers, use_cache=True:
                            (calls["titles"].append(set(tickers))
                             or {t: f"Title {t}" for t in tickers}))
        calls["titles"].clear()
        calls["clock"]["now"] = self.T2
        got = {m["ticker"]: m for m in self._fetch(calls, use_cache=True)}
        (asked,) = calls["titles"]
        assert asked == {"EV-L2", "EV-L3", "EV-L4", "EV-L5", "EV-L6"}
        assert got["L2"]["event_title"] == "Title EV-L2"
        assert got["CMB"]["event_title"] == ""
        assert got["L1"]["event_title"] == "Title EV-L1"

    # ── the archive cutoff decides whether it can be extended ─────────────

    def test_a_cutoff_that_moved_but_not_past_the_frontier_day_still_extends(
            self, tmp_path, monkeypatch, caplog):
        calls = self._install(monkeypatch, tmp_path)
        first = list(self._fetch(calls, use_cache=False))
        calls["cutoff_iso"]["iso"] = "2026-06-11T00:00:00Z"
        calls["clock"]["now"] = self.T2
        calls["archive"].calls = 0
        with caplog.at_level(logging.INFO):
            got = self._fetch(calls, use_cache=True)
        assert calls["archive"].calls == 0
        # The same markets: what migrated into the archive is kept from the
        # old live part
        unchanged = {m["ticker"] for m in first} | {"L4", "L5", "L6"}
        assert {m["ticker"] for m in got} == unchanged
        assert got.provenance.archive_cutoff == datetime(2026, 6, 11, tzinfo=UTC)
        assert "archive cutoff then 2026-06-10, now 2026-06-11" in caplog.text

    @pytest.mark.parametrize("cutoff_iso, reason", [
        ("2026-06-12T00:00:00Z", "has moved past 2026-06-11, the day assembled cache"),
        ("2026-06-09T00:00:00Z", "is earlier than the one assembled cache"),
    ])
    def test_a_cutoff_it_cannot_extend_under_rebuilds(
            self, tmp_path, monkeypatch, caplog, cutoff_iso, reason):
        calls = self._install(monkeypatch, tmp_path)
        self._fetch(calls, use_cache=False)
        calls["cutoff_iso"]["iso"] = cutoff_iso
        calls["clock"]["now"] = self.T2
        calls["archive"].calls = 0
        with caplog.at_level(logging.INFO):
            got = self._fetch(calls, use_cache=True)
        assert calls["archive"].calls > 0           # re-assembled in full
        assert reason in caplog.text and "re-assembling the window in full" in caplog.text
        assert got.provenance.full_assembly_at is None
        assert got.provenance.archive_cutoff == datetime.fromisoformat(cutoff_iso)

    def test_a_frontier_day_after_today_rebuilds(self, tmp_path, monkeypatch, caplog):
        calls = self._install(monkeypatch, tmp_path)
        first = self._fetch(calls, use_cache=False)
        meta = {**self._meta_of(first.path), "live_frontier_ts": _day_lo("2026-06-20")}
        _write_jsonl(first.path, meta, list(first))
        calls["archive"].calls = 0
        with caplog.at_level(logging.INFO):
            self._fetch(calls, use_cache=True)
        assert calls["archive"].calls > 0
        assert "says its frontier day is after today" in caplog.text

    # ── failures serve the cache as it was ────────────────────────────────

    def test_a_failed_cutoff_read_serves_the_cache_as_assembled(
            self, tmp_path, monkeypatch, caplog):
        calls = self._install(monkeypatch, tmp_path)
        first = self._fetch(calls, use_cache=False)
        records = list(first)
        calls["cutoff_iso"]["iso"] = None
        calls["clock"]["now"] = self.T2
        calls["live"].calls = 0
        calls["titles"].clear()
        with caplog.at_level(logging.INFO):
            got = self._fetch(calls, use_cache=True)
        assert list(got) == records
        assert calls["live"].calls == 0 and calls["titles"] == []
        # Served as an earlier day's cache, and marked so: the reports must not
        # call it today's (it holds nothing settled after its assembly)
        assert got.provenance.from_cache is True and got.provenance.stale is True
        assert got.provenance.assembled_at == self.T1
        warned = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
        assert len(warned) == 1
        assert warned[0].startswith("Could not read the archive cutoff to extend "
                                    "assembled cache settled_markets_2026-06-05_nomve.jsonl.gz")
        assert "serving it as assembled at 2026-06-11 12:00 UTC" in warned[0]
        assert f"Loaded {len(records)} settled markets from cache" in caplog.text

    @pytest.mark.parametrize("failure", ["live", "walks_disagree"])
    def test_a_failed_extension_serves_the_cache_as_it_was(
            self, tmp_path, monkeypatch, caplog, failure):
        calls = self._install(monkeypatch, tmp_path)
        first = self._fetch(calls, use_cache=False)
        records = list(first)
        before = first.path.read_bytes()
        if failure == "live":
            def boom(*_a, **_k):
                raise RuntimeError("live endpoint down")
            monkeypatch.setattr(historical, "_fetch_live_phase", boom)
        else:
            def titles(live_client, tickers, use_cache=True):
                # Between the two walks a day slice vanishes, so the second
                # walk cannot reproduce the first
                historical._day_store_path("live_days", _day_lo("2026-06-12")).unlink()
                return {}
            monkeypatch.setattr(historical, "_load_or_build_event_titles", titles)
        calls["clock"]["now"] = self.T2
        with caplog.at_level(logging.INFO):
            got = self._fetch(calls, use_cache=True)
        assert list(got) == records
        assert got.provenance.from_cache is True and got.provenance.stale is True
        assert first.path.read_bytes() == before      # nothing was published
        assert not list((tmp_path / "cache").glob("*.tmp"))
        assert any(r.levelname == "WARNING" and r.getMessage().startswith(
            "Could not extend assembled cache settled_markets_2026-06-05_nomve.jsonl.gz")
            for r in caplog.records)


class TestBacktestReadsTheOpenDay:
    """A backtest takes today's settled markets from the open-day file a data
    pull keeps, and downloads only those settled since. The corpus must be
    exactly the one it would have downloaded without the file: the same
    markets, in the same order, with the same counts."""

    BASE = TestCacheExtension()
    START, T1 = BASE.START, BASE.T1
    DAY = "2026-06-13"
    PULLED = datetime(2026, 6, 13, 9, tzinfo=UTC)
    NOW = datetime(2026, 6, 13, 10, tzinfo=UTC)
    CUT = datetime(2026, 6, 13, 8, tzinfo=UTC)

    def _install(self, monkeypatch, tmp_path, *, cache="cache", exclusive=False, page_size=3):
        """TestCacheExtension's fakes over a Kalshi that lists late, with a
        market every half hour of today, one settled exactly at the cut and
        one listed 15 minutes after the pull and 20 after it settled."""
        calls = self.BASE._install(monkeypatch, tmp_path, cache=cache)
        monkeypatch.setattr(historical, "SETTLED_FETCH_CHUNK_RECORDS", 2)
        _archive, live = self.BASE._markets()
        live = live + [
            _mk_raw_market(f"T{hour:02d}{minute:02d}", f"{self.DAY}T00:00:00Z",
                           f"{self.DAY}T{hour:02d}:{minute:02d}:05Z")
            for hour in range(24) for minute in (10, 40)] + [
            _mk_raw_market("CUT", f"{self.DAY}T00:00:00Z", f"{self.DAY}T08:00:00Z"),
            _mk_raw_market("LATE", f"{self.DAY}T00:00:00Z", f"{self.DAY}T08:55:00Z")]
        calls["live"] = _ListedLive(live, calls["clock"], exclusive=exclusive,
                                    page_size=page_size,
                                    listed={"LATE": f"{self.DAY}T09:15:00Z"})
        return calls

    def _pull(self, calls, when=None):
        calls["clock"]["now"] = when or self.PULLED
        return historical.save_open_day(calls["live"], int((when or self.PULLED).timestamp()))

    def _fetch(self, calls, when=None, *, use_cache=True, **kw):
        calls["clock"]["now"] = when or self.NOW
        calls["live"].asked.clear()
        return self.BASE._fetch(calls, use_cache=use_cache, **kw)

    def _without_the_file(self, monkeypatch, tmp_path, when=None, *, exclusive=False, **kw):
        """The corpus a full assembly downloads, in a folder of its own."""
        calls = self._install(monkeypatch, tmp_path, cache="without", exclusive=exclusive)
        corpus = self._fetch(calls, when, use_cache=False, **kw)
        assert (_day_lo(self.DAY), None) in calls["live"].asked
        return corpus

    def _asked_today(self, calls):
        return [asked for asked in calls["live"].asked if asked[1] is None]

    SINCE_CUT = (int(CUT.timestamp()) - config.DATA_PULL_SEARCH_MARGIN_SECONDS, None)

    @staticmethod
    def _filter(m):
        """Drops saved markets (T0110, CUT's neighbour T0740) and downloaded ones."""
        return m["ticker"] not in ("T0110", "T0740", "CUT", "T0840", "T0910", "L5")

    # ── the same corpus with and without the file ─────────────────────────

    @pytest.mark.parametrize("exclusive", [False, True])
    @pytest.mark.parametrize("filtered", [False, True])
    def test_a_full_assembly_is_the_same_with_the_file(
            self, tmp_path, monkeypatch, exclusive, filtered):
        kw = {"prefilter": self._filter, "prefilter_tag": "t"} if filtered else {}
        calls = self._install(monkeypatch, tmp_path, exclusive=exclusive)
        self._pull(calls)
        got = self._fetch(calls, **kw)
        records, counts = list(got), got.provenance.assembly_counts
        assert self._asked_today(calls) == [self.SINCE_CUT]
        want = self._without_the_file(monkeypatch, tmp_path, exclusive=exclusive, **kw)
        assert records == list(want)
        assert counts == want.provenance.assembly_counts and counts is not None
        tickers = {m["ticker"] for m in records}
        assert {"LATE", "T0940", "T0010"} <= tickers and "T1010" not in tickers
        assert ("CUT" in tickers) is not filtered

    @pytest.mark.parametrize("exclusive", [False, True])
    def test_an_extension_is_the_same_with_the_file(self, tmp_path, monkeypatch, exclusive):
        kw = {"prefilter": self._filter, "prefilter_tag": "t"}
        calls = self._install(monkeypatch, tmp_path, exclusive=exclusive)
        self._fetch(calls, self.T1, **kw)
        self._pull(calls)
        got = self._fetch(calls, **kw)
        records = list(got)
        assert got.provenance.full_assembly_at == self.T1
        assert self._asked_today(calls) == [self.SINCE_CUT]
        assert records == list(self._without_the_file(
            monkeypatch, tmp_path, exclusive=exclusive, **kw))

    def test_the_counts_logged_are_the_same_with_the_file(self, tmp_path, monkeypatch, caplog):
        kw = {"prefilter": self._filter, "prefilter_tag": "t"}

        def live_line():
            [line] = [m for m in caplog.messages if m.startswith("Live endpoint:")]
            caplog.clear()
            return line

        with caplog.at_level(logging.INFO):
            calls = self._install(monkeypatch, tmp_path)
            self._pull(calls)
            self._fetch(calls, **kw)
            with_file = live_line()
            self._without_the_file(monkeypatch, tmp_path, **kw)
            assert with_file == live_line()

    def test_no_market_is_counted_twice_across_a_day_of_pulls(self, tmp_path, monkeypatch):
        calls = self._install(monkeypatch, tmp_path)
        for hour, minute in ((0, 0), (0, 5), (1, 5), (2, 5), (3, 5), (6, 5), (7, 5), (9, 30)):
            self._pull(calls, datetime(2026, 6, 13, hour, minute, tzinfo=UTC))
        records = list(self._fetch(calls))
        assert len({m["ticker"] for m in records}) == len(records)
        assert records == list(self._without_the_file(monkeypatch, tmp_path))

    # ── a file that cannot be used ────────────────────────────────────────

    @pytest.mark.parametrize("damage", ["cut short", "combo setting", "yesterday's"])
    def test_a_file_that_cannot_be_used_means_today_is_downloaded(
            self, tmp_path, monkeypatch, damage):
        calls = self._install(monkeypatch, tmp_path)
        self._pull(calls)
        path = historical._day_store_path("open_day", _day_lo(self.DAY))
        header, records = TestCacheExtension._meta_of(path), _read_slice_file(path)
        if damage == "cut short":
            path.write_bytes(path.read_bytes()[:-30])
        elif damage == "combo setting":
            _write_jsonl(path, {**header, "include_mve": not header["include_mve"]}, records)
        else:
            _write_jsonl(path, {**header, "day": "2026-06-12"}, records)
        got = self._fetch(calls)
        records, counts = list(got), got.provenance.assembly_counts
        assert self._asked_today(calls) == [(_day_lo(self.DAY), None)]
        want = self._without_the_file(monkeypatch, tmp_path)
        assert records == list(want) and counts == want.provenance.assembly_counts

    @pytest.mark.parametrize("change", ["withdrawn", "voided"])
    def test_a_reply_that_does_not_fit_the_file_means_today_is_downloaded(
            self, tmp_path, monkeypatch, change):
        def changed(calls):
            live = calls["live"]
            if change == "withdrawn":
                live._all = [m for m in live._all if m["ticker"] != "T0810"]
            else:
                # From before the cut, and settled again since without a yes or no
                live._all = sorted(
                    (dict(m, settlement_ts=f"{self.DAY}T09:20:00Z", result="")
                     if m["ticker"] == "T0310" else m for m in live._all),
                    key=lambda m: historical._iso_epoch(m["settlement_ts"]), reverse=True)
            return calls

        calls = self._install(monkeypatch, tmp_path)
        self._pull(calls)
        got = self._fetch(changed(calls))
        records, counts = list(got), got.provenance.assembly_counts
        assert self._asked_today(calls) == [self.SINCE_CUT, (_day_lo(self.DAY), None)]
        calls = changed(self._install(monkeypatch, tmp_path, cache="without"))
        want = self._fetch(calls)
        assert records == list(want) and counts == want.provenance.assembly_counts

    def test_the_one_by_one_fallback_ignores_the_file(self, tmp_path, monkeypatch):
        # Kalshi stops honouring the end of a window, which a past day's shows
        calls = self._install(monkeypatch, tmp_path)
        self._pull(calls)
        calls["live"].ignore_max = True
        got = self._fetch(calls)
        records, counts = list(got), got.provenance.assembly_counts
        calls = self._install(monkeypatch, tmp_path, cache="without")
        calls["live"].ignore_max = True
        want = self._fetch(calls, use_cache=False)
        assert records == list(want) and counts == want.provenance.assembly_counts
        assert {"T0010", "LATE", "T0940"} <= {m["ticker"] for m in records}

    def test_no_cache_never_reads_the_file(self, tmp_path, monkeypatch):
        calls = self._install(monkeypatch, tmp_path)
        self._pull(calls)

        def never(*args, **kwargs):
            raise AssertionError("--no-cache read the open-day file")

        monkeypatch.setattr(historical, "_read_open_day", never)
        got = list(self._fetch(calls, use_cache=False))
        assert self._asked_today(calls) == [(_day_lo(self.DAY), None)]
        assert got == list(self._without_the_file(monkeypatch, tmp_path))

    # ── a pull at the same moment ─────────────────────────────────────────

    @pytest.mark.parametrize("moment", ["while the file is read", "while Kalshi is asked"])
    def test_a_pull_replacing_the_file_meanwhile_changes_nothing(
            self, tmp_path, monkeypatch, moment):
        calls = self._install(monkeypatch, tmp_path)
        self._pull(calls)
        path = historical._day_store_path("open_day", _day_lo(self.DAY))
        swapped = []

        def swap():
            if not swapped:
                swapped.append(path.name)
                other = path.with_name("other")
                other.write_bytes(b"another pull's file")
                os.replace(other, path)

        if moment == "while the file is read":
            real_extend = historical._extend_kept
            seen = []

            def extend(*args):
                seen.append(1)
                if len(seen) == 3:
                    swap()
                return real_extend(*args)

            monkeypatch.setattr(historical, "_extend_kept", extend)
        else:
            real_since = historical._fetch_since_cut

            def since(*args):
                swap()
                return real_since(*args)

            monkeypatch.setattr(historical, "_fetch_since_cut", since)
        records = list(self._fetch(calls))
        assert swapped and self._asked_today(calls) == [self.SINCE_CUT]
        assert records == list(self._without_the_file(monkeypatch, tmp_path))

    def test_a_pull_newer_than_the_runs_own_clock_reading_is_used(self, tmp_path, monkeypatch):
        # A backtest reads the clock once, then can spend an hour on older
        # days before it reaches today: a pull made meanwhile is still good.
        calls = self._install(monkeypatch, tmp_path)
        self._pull(calls)
        calls["clock"]["now"] = self.NOW
        early = int(datetime(2026, 6, 13, 8, 30, tzinfo=UTC).timestamp())
        calls["live"].asked.clear()
        out = historical._fetch_live_phase(calls["live"], _day_lo(self.DAY), early,
                                           use_open_day=True)
        assert calls["live"].asked == [self.SINCE_CUT]
        assert "LATE" in {m["ticker"] for m in out}
        historical._close_records(out)

    @pytest.mark.parametrize("outcome", ["done", "a past day fails", "today fails", "fallback"])
    def test_no_private_copy_is_left_open(self, tmp_path, monkeypatch, outcome):
        calls = self._install(monkeypatch, tmp_path)
        self._pull(calls)
        spools = []
        real_init = historical._FrontierSpool.__init__

        def recording(spool, directory):
            real_init(spool, directory)
            spools.append(spool)

        def broken(*args, **kwargs):
            raise RuntimeError("no answer")

        monkeypatch.setattr(historical._FrontierSpool, "__init__", recording)
        if outcome == "a past day fails":
            monkeypatch.setattr(historical, "_fetch_and_store_live_window", broken)
        elif outcome == "today fails":
            monkeypatch.setattr(historical, "_fetch_since_cut", broken)
        elif outcome == "fallback":
            calls["live"].ignore_max = True
        try:
            self._fetch(calls)
        except RuntimeError as exc:
            assert "fails" in outcome and "no answer" in str(exc)
        assert spools and all(spool._closed for spool in spools)

    # ── bringing today's corpus up to the minute ──────────────────────────

    def test_a_second_run_the_same_day_keeps_the_first_version(self, tmp_path, monkeypatch):
        calls = self._install(monkeypatch, tmp_path)
        first = list(self._fetch(calls))
        later = datetime(2026, 6, 13, 15, tzinfo=UTC)
        self._pull(calls, later)
        calls["clock"]["now"] = later + timedelta(minutes=5)
        _forbid_network(monkeypatch)
        again = historical.fetch_all_settled_markets(
            _NoNetwork(), _NoNetwork(), start_date=self.START, use_cache=True)
        assert list(again) == first

    @pytest.mark.parametrize("stamped", [True, False], ids=["frontier stamp", "older cache"])
    @pytest.mark.parametrize("pulled", [True, False], ids=["with the file", "without it"])
    def test_latest_brings_todays_corpus_up_to_the_minute(
            self, tmp_path, monkeypatch, caplog, stamped, pulled):
        calls = self._install(monkeypatch, tmp_path)
        first = self._fetch(calls)
        path, before = first.path, list(first)
        if not stamped:
            meta = {k: v for k, v in TestCacheExtension._meta_of(path).items()
                    if k != "live_frontier_ts"}
            _write_jsonl(path, meta, before)
        later = datetime(2026, 6, 13, 15, 30, tzinfo=UTC)
        if pulled:
            self._pull(calls, later - timedelta(minutes=30))
        with caplog.at_level(logging.INFO):
            got = self._fetch(calls, later, latest=True)
        records = list(got)
        assert "T1510" in {m["ticker"] for m in records} - {m["ticker"] for m in before}
        assert got.provenance.assembled_at == later and got.provenance.stale is False
        assert len(self._asked_today(calls)) == 1
        assert "which the complete day replaces" not in caplog.text
        assert records == list(self._without_the_file(monkeypatch, tmp_path, later))

    @pytest.mark.parametrize("failure", ["cutoff", "download"])
    def test_latest_that_fails_serves_the_version_on_hand(
            self, tmp_path, monkeypatch, caplog, failure):
        calls = self._install(monkeypatch, tmp_path)
        first = list(self._fetch(calls))
        if failure == "cutoff":
            calls["cutoff_iso"]["iso"] = None
        else:
            calls["live"].get_markets_without_preload_content = MagicMock(
                side_effect=RuntimeError("no answer"))
        with caplog.at_level(logging.INFO):
            got = self._fetch(calls, datetime(2026, 6, 13, 15, tzinfo=UTC), latest=True)
        assert list(got) == first and got.provenance.stale is True
        [warning] = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
        assert "serving it as assembled at 2026-06-13 10:00 UTC" in warning

    def test_latest_with_no_cache_is_refused(self, tmp_path, monkeypatch):
        calls = self._install(monkeypatch, tmp_path)
        with pytest.raises(ValueError, match="latest"):
            self._fetch(calls, use_cache=False, latest=True)


class TestAssemblyCounts:
    """M9 of the 2026-09-24 7-day-run review: the fetch's count lines counted
    only prefilter SURVIVORS while calling them settled markets, and nothing
    reported what the prefilter dropped. The assembly's first walk now counts
    every record settled in the window and what the prefilter and the dedup
    removed; the total is stamped into the assembled cache (informational,
    never identity), read back on a hit, and quoted on the hit's count line —
    which names its records "eligible markets" when a prefilter ran."""

    START = date(2026, 6, 5)

    @staticmethod
    def _pred(m):
        return not m["ticker"].endswith("1")

    def _fetch(self, tmp_path, monkeypatch):
        archive_markets, live_markets = TestShardedFetch()._fixture_markets()
        _install_sharded_fakes(monkeypatch, tmp_path, _FakeArchive(archive_markets),
                               TestShardedFetch.CUTOFF)
        return historical.fetch_all_settled_markets(
            MagicMock(), _FakeLive(live_markets), start_date=self.START,
            use_cache=False, prefilter=self._pred, prefilter_tag="t")

    def _hit(self):
        return historical.fetch_all_settled_markets(
            _NoNetwork(), _NoNetwork(), start_date=self.START, use_cache=True,
            prefilter=self._pred, prefilter_tag="t")

    @staticmethod
    def _rewrite_meta(path, **changes):
        records = list(historical._day_store_iter(
            path, historical._assembled_cache_meta(TestAssemblyCounts.START, "t")))
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            meta = json.loads(fh.readline())["meta"]
        meta.update(changes)
        meta = {k: v for k, v in meta.items() if v is not None}
        _write_jsonl(path, meta, records)
        return records

    def test_a_prefiltered_fresh_fetch_logs_settled_beside_eligible(
            self, tmp_path, monkeypatch, caplog):
        with caplog.at_level(logging.INFO):
            out = self._fetch(tmp_path, monkeypatch)
        counts = out.provenance.assembly_counts
        assert counts.kept == len(out) and counts.rejected > 0
        messages = [r.getMessage() for r in caplog.records]
        total = [m for m in messages if m.startswith("Assembled ")]
        assert total == [
            f"Assembled {len(out)} eligible markets of {counts.settled} records "
            f"settled since {self.START} ({counts.rejected} rejected by the "
            f"prefilter t, {counts.duplicates} duplicate or blank tickers)"]
        # The endpoint lines name eligible markets too, and sum to the total.
        hist = [m for m in messages if m.startswith("Historical endpoint: ")]
        live = [m for m in messages if m.startswith("Live endpoint: ")]
        assert len(hist) == len(live) == 1
        assert " eligible markets of " in hist[0] and " eligible markets of " in live[0]
        assert "rejected by the prefilter t" in hist[0] + live[0]
        # The misstatements M9 names are gone: no line counts the survivors
        # as "settled markets" any more.
        assert not [m for m in messages if m.startswith("Total settled markets")
                    or (m.startswith("Live endpoint: ")
                        and "recently settled markets" in m)]

    def test_a_prefiltered_hit_names_eligible_markets_and_quotes_the_counts(
            self, tmp_path, monkeypatch, caplog):
        out = self._fetch(tmp_path, monkeypatch)
        fresh = out.provenance.assembly_counts
        _forbid_network(monkeypatch)
        caplog.clear()
        with caplog.at_level(logging.INFO):
            hit = self._hit()
        assert list(hit) == list(out)
        assert hit.provenance.assembly_counts == fresh
        assert (f"Loaded {len(out)} eligible markets from cache — as assembled, of "
                f"{fresh.settled} records settled since {self.START} "
                f"({fresh.rejected} rejected by the prefilter t, "
                f"{fresh.duplicates} duplicate or blank tickers)") in caplog.text
        assert "settled markets from cache" not in caplog.text

    def test_a_cache_written_before_the_counts_says_it_records_none(
            self, tmp_path, monkeypatch, caplog):
        # The real 2026-09-17 cache on disk has no assembly_counts: served,
        # with the line saying the counts are missing rather than implying
        # that nothing was rejected.
        out = self._fetch(tmp_path, monkeypatch)
        records = self._rewrite_meta(out.path, assembly_counts=None)
        _forbid_network(monkeypatch)
        caplog.clear()
        with caplog.at_level(logging.INFO):
            hit = self._hit()
        assert list(hit) == records
        assert hit.provenance.assembly_counts is None
        assert (f"Loaded {len(records)} eligible markets from cache — the "
                "prefilter t ran during its assembly, but this cache records no "
                "count of the records it rejected") in caplog.text
        assert not [r for r in caplog.records if r.levelname == "WARNING"]

    def test_counts_that_do_not_keep_the_corpus_are_dropped_loudly(
            self, tmp_path, monkeypatch, caplog):
        # A block whose counts keep a different number of records than the
        # file holds describes some other assembly: served, counts dropped.
        out = self._fetch(tmp_path, monkeypatch)
        records = self._rewrite_meta(
            out.path, assembly_counts={"settled": len(out) + 50, "rejected": 10,
                                       "duplicates": 0})
        _forbid_network(monkeypatch)
        caplog.clear()
        with caplog.at_level(logging.INFO):
            hit = self._hit()
        assert list(hit) == records
        assert hit.provenance.assembly_counts is None
        warned = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
        assert warned == [
            f"Settled-market cache {out.path.name} records assembly counts that "
            f"keep {len(out) + 40} records, but it holds {len(records)} — "
            f"ignoring those counts"]
        assert "records no count of the records it rejected" in caplog.text

    def test_a_hit_on_a_cache_without_counts_says_it_records_none(
            self, tmp_path, monkeypatch, caplog):
        # A streamed cache written before the counts existed (or an extended
        # one, which drops them) records none; a same-day hit says so rather
        # than let the silence read as "nothing was rejected".
        monkeypatch.setattr(historical, "CACHE_DIR", tmp_path / "cache")
        now = datetime(2026, 6, 20, 12, tzinfo=UTC)
        _freeze_clock(monkeypatch, now)
        meta = {**historical._assembled_cache_meta(self.START, "t"),
                "assembled_at": now.isoformat(),
                "archive_cutoff_ts": _day_lo("2026-06-10"),
                "live_frontier_ts": _day_lo("2026-06-20")}
        _write_jsonl(tmp_path / "cache" / f"settled_markets_{self.START}_t_nomve.jsonl.gz",
                     meta, [{"ticker": "OLD1", "settlement_ts": "2026-06-06T00:00:00Z"}])
        _forbid_network(monkeypatch)
        with caplog.at_level(logging.INFO):
            out = self._hit()
        assert [m["ticker"] for m in out] == ["OLD1"]
        assert out.provenance.assembly_counts is None
        assert ("Loaded 1 eligible markets from cache — the prefilter t ran "
                "during its assembly, but this cache records no count of the "
                "records it rejected") in caplog.text

    @pytest.mark.parametrize("raw", [
        None, "12", [13, 2, 4], {"settled": 13, "rejected": 2},
        {"settled": 13, "rejected": 2, "duplicates": True},
        {"settled": 13, "rejected": -1, "duplicates": 4},
        {"settled": 13, "rejected": 2.0, "duplicates": 4},
        {"settled": 13, "rejected": "2", "duplicates": 4},
        {"settled": 5, "rejected": 2, "duplicates": 4},
    ])
    def test_unreadable_counts_read_as_none(self, raw):
        assert historical._parse_assembly_counts(raw) is None

    def test_readable_counts_parse(self):
        counts = historical._parse_assembly_counts(
            {"settled": 13, "rejected": 2, "duplicates": 4, "extra": "ignored"})
        assert counts == historical.AssemblyCounts(13, 2, 4)
        assert counts.kept == 7
        assert historical._parse_assembly_counts(
            {"settled": 0, "rejected": 0, "duplicates": 0}).kept == 0


class TestNothingIsMaterialized:
    """The point of SS-1 Commit C. Every record parsed off disk is made weakly
    referenceable and counted while alive: between the two assembly walks (the
    old code held every selected record in a dict right there), at every
    record written into the assembled cache, and at every step of a walk over
    the returned corpus. At most the record in hand plus the open file's meta
    line may be alive — a bound independent of how many records there are."""

    def test_no_record_read_off_disk_outlives_its_turn(self, tmp_path, monkeypatch):
        alive = _track_disk_records(monkeypatch)
        archive_markets = [
            _mk_raw_market(f"A{d}{i:02d}", f"2026-06-0{d}T{i:02d}:10:00Z",
                           f"2026-06-0{d}T{i:02d}:40:00Z")
            for d in (6, 7, 8) for i in range(12)
        ]
        live_markets = [
            _mk_raw_market(f"L{d}{i:02d}", f"2026-06-{d}T00:00:00Z",
                           f"2026-06-{d}T{i:02d}:30:00Z")
            for d in (10, 11) for i in range(12)
        ]
        _install_sharded_fakes(monkeypatch, tmp_path,
                               _FakeArchive(archive_markets, page_size=5),
                               TestShardedFetch.CUTOFF)
        at_titles: list[int] = []

        def titles(live_client, tickers, use_cache=True):
            at_titles.append(alive())
            return {}

        monkeypatch.setattr(historical, "_load_or_build_event_titles", titles)
        at_write: list[int] = []
        real_write = historical._DayStreamWriter.write_record

        def spy_write(self, record):
            at_write.append(alive())
            return real_write(self, record)

        monkeypatch.setattr(historical._DayStreamWriter, "write_record", spy_write)
        out = historical.fetch_all_settled_markets(
            MagicMock(), _FakeLive(live_markets, page_size=5),
            start_date=date(2026, 6, 5), use_cache=False)

        n = len(out)
        assert n == len(archive_markets) + len(live_markets) == 60
        assert at_titles == [0]
        assert len(at_write) == n and max(at_write) <= 2
        assert alive() == 0
        during = [alive() for _record in out]
        assert len(during) == n and max(during) <= 2
        assert alive() == 0


# ─── load_series_categories: Kalshi's official category + tags per series ──────

class TestLoadSeriesCategories:
    """One cached, read-only GET of /series; never raises, never ends a run."""

    LISTING = {"series": [
        {"ticker": "KXNCAAMBGAME", "category": "Sports", "tags": ["Basketball"]},
        {"ticker": "KXFISAEXTEND", "category": "Politics", "tags": ["Congress"]},
        {"ticker": "KXSCOTUSLAST", "category": "Politics", "tags": None},
        {"ticker": "KXODD", "category": None, "tags": ["Tag", 7]},
        {"category": "Sports"},                      # no ticker: skipped
        "not an object",                              # skipped
    ]}

    @pytest.fixture
    def cache(self, monkeypatch, tmp_path):
        path = tmp_path / "series_categories.json"
        monkeypatch.setattr(historical, "_SERIES_CATEGORIES_CACHE", path)
        return path

    def _stub(self, monkeypatch, response):
        calls = []

        def fake_get(client, path, **params):
            calls.append((path, params))
            if isinstance(response, Exception):
                raise response
            return response

        monkeypatch.setattr(historical, "_historical_get", fake_get)
        return calls

    def test_a_fetch_maps_every_series_and_is_cached(self, cache, monkeypatch):
        calls = self._stub(monkeypatch, self.LISTING)
        got = historical.load_series_categories(MagicMock())
        assert got == {
            "KXNCAAMBGAME": ("Sports", ("Basketball",)),
            "KXFISAEXTEND": ("Politics", ("Congress",)),
            "KXSCOTUSLAST": ("Politics", ()),
            "KXODD": ("", ("Tag",)),
        }
        assert calls == [("/trade-api/v2/series", {})]
        on_disk = json.loads(cache.read_text())
        assert on_disk["series"]["KXNCAAMBGAME"] == ["Sports", ["Basketball"]]
        assert datetime.fromisoformat(on_disk["fetched_at"]).tzinfo is not None

    def test_a_copy_saved_moments_ago_is_fetched_again(self, cache, monkeypatch):
        # No saved copy is reused, so a series Kalshi added since the copy was
        # saved is in the listing a run files its pairs by
        cache.write_text(json.dumps({"fetched_at": datetime.now(UTC).isoformat(),
                                     "series": {"KXA": ["Sports", ["Soccer"]]}}))
        calls = self._stub(monkeypatch, self.LISTING)
        got = historical.load_series_categories(MagicMock())
        assert "KXNCAAMBGAME" in got and "KXA" not in got
        assert len(calls) == 1
        # ... and the fetch replaced the copy, which the run's fee multipliers
        # are read from next
        assert set(json.loads(cache.read_text())["series"]) == set(got)

    def test_a_failed_fetch_keeps_a_copy_saved_moments_ago(self, cache, monkeypatch,
                                                           caplog):
        cache.write_text(json.dumps({"fetched_at": datetime.now(UTC).isoformat(),
                                     "series": {"KXA": ["Sports", ["Soccer"]]}}))
        self._stub(monkeypatch, RuntimeError("offline"))
        with caplog.at_level(logging.WARNING):
            assert historical.load_series_categories(MagicMock()) == {
                "KXA": ("Sports", ("Soccer",))}
        assert "using the cached copy of 1 series" in caplog.text

    def test_a_failed_fetch_falls_back_to_the_stale_copy(self, cache, monkeypatch, caplog):
        old = datetime(2020, 1, 1, tzinfo=UTC)
        cache.write_text(json.dumps({"fetched_at": old.isoformat(),
                                     "series": {"KXA": ["Sports", ["Soccer"]]}}))
        self._stub(monkeypatch, RuntimeError("offline"))
        with caplog.at_level(logging.WARNING):
            assert historical.load_series_categories(MagicMock()) == {
                "KXA": ("Sports", ("Soccer",))}
        assert "using the cached copy of 1 series" in caplog.text

    @pytest.mark.parametrize("response", [RuntimeError("offline"), ["a list"], {"series": []}])
    def test_no_cache_and_no_listing_is_empty_not_an_error(self, cache, monkeypatch,
                                                          caplog, response):
        self._stub(monkeypatch, response)
        with caplog.at_level(logging.WARNING):
            assert historical.load_series_categories(MagicMock()) == {}
        assert "falls back to ticker-prefix categories" in caplog.text
        assert "a run's result records no category" in caplog.text
        assert not cache.exists()

    @pytest.mark.parametrize("error", [RecursionError("nested too deeply"),
                                       PermissionError("folder cannot be searched")])
    def test_a_cached_copy_that_cannot_be_read_is_treated_as_missing(
            self, cache, monkeypatch, caplog, error):
        # Every run the defaults server starts reads the listing, so a cache
        # read that raises must never stop the run: no copy, then the fetch
        def unreadable(path):
            raise error

        monkeypatch.setattr(historical, "_load_json_cache", unreadable)
        calls = self._stub(monkeypatch, self.LISTING)
        with caplog.at_level(logging.WARNING):
            assert historical.load_series_categories(None) == {}
            assert "KXNCAAMBGAME" in historical.load_series_categories(MagicMock())
        assert len(calls) == 1
        assert "could not read the cached /series listing" in caplog.text

    @pytest.mark.parametrize("fetched_at", [
        datetime(2020, 1, 1, tzinfo=UTC),               # stale
        datetime.now(UTC) + timedelta(days=30),         # in the future
        None,                                           # unreadable stamp
    ])
    def test_no_client_reads_the_cached_copy_only_however_old(self, cache, monkeypatch,
                                                               caplog, fetched_at):
        # main.py's dev mode: the sandbox key must never sign a production
        # request, so a None client makes no request at all
        cache.write_text(json.dumps({
            "fetched_at": None if fetched_at is None else fetched_at.isoformat(),
            "series": {"KXA": ["Sports", ["Soccer"]]}}))
        calls = self._stub(monkeypatch, AssertionError("a request with no client"))
        with caplog.at_level(logging.WARNING):
            assert historical.load_series_categories(None) == {"KXA": ("Sports", ("Soccer",))}
        assert calls == [] and caplog.text == ""

    def test_no_client_and_no_cache_is_empty_with_no_request(self, cache, monkeypatch, caplog):
        calls = self._stub(monkeypatch, AssertionError("a request with no client"))
        with caplog.at_level(logging.WARNING):
            assert historical.load_series_categories(None) == {}
        assert calls == [] and caplog.text == "" and not cache.exists()

    @pytest.mark.parametrize("cached", [None, {"KXA": ["Sports", ["Soccer"]]}])
    def test_a_fetched_listing_is_returned_when_its_cache_cannot_be_written(
        self, cache, monkeypatch, caplog, cached,
    ):
        # A full disk, or two processes refreshing a stale copy at once and
        # colliding on _save_json_cache's tmp file: the write fails, and the
        # listing in hand is still returned, never the older copy or {}
        if cached is not None:
            cache.write_text(json.dumps({
                "fetched_at": datetime(2020, 1, 1, tzinfo=UTC).isoformat(), "series": cached}))
        before = cache.read_text() if cache.exists() else None
        self._stub(monkeypatch, self.LISTING)

        def disk_full(path, data):
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(historical, "_save_json_cache", disk_full)
        with caplog.at_level(logging.WARNING):
            got = historical.load_series_categories(MagicMock())
        assert got == {
            "KXNCAAMBGAME": ("Sports", ("Basketball",)),
            "KXFISAEXTEND": ("Politics", ("Congress",)),
            "KXSCOTUSLAST": ("Politics", ()),
            "KXODD": ("", ("Tag",)),
        }
        assert "could not cache Kalshi's /series listing" in caplog.text
        assert "still files by the 4 series it fetched" in caplog.text
        assert "Series category listing unavailable" not in caplog.text
        assert (cache.read_text() if cache.exists() else None) == before

    def test_the_failure_warning_says_a_live_filter_trades_nothing(self, cache, monkeypatch,
                                                                   caplog):
        self._stub(monkeypatch, RuntimeError("offline"))
        with caplog.at_level(logging.WARNING):
            historical.load_series_categories(MagicMock())
        assert "a live category/tag filter, if set, trades nothing" in caplog.text

    def test_a_paginated_listing_is_followed_and_a_repeated_cursor_stops(self, cache,
                                                                        monkeypatch):
        pages = iter([
            {"series": [{"ticker": "KXA", "category": "Sports", "tags": []}], "cursor": "c1"},
            {"series": [{"ticker": "KXB", "category": "World", "tags": []}], "cursor": "c1"},
        ])
        calls = []

        def fake_get(client, path, **params):
            calls.append(params)
            return next(pages)

        monkeypatch.setattr(historical, "_historical_get", fake_get)
        assert set(historical.load_series_categories(MagicMock())) == {"KXA", "KXB"}
        assert calls == [{}, {"cursor": "c1"}]


class TestListedCategory:
    """listed_category: the category per-category k files a pair by, read from Kalshi's
    /series listing alone, never guessed from the ticker prefix."""

    LISTING = {"KXRAIN": ("Climate and Weather", ("Rain",)),
               "KXNOCAT": ("", ()),
               "KXBLANK": ("  ", ("Tag",))}

    def test_a_listed_series_reads_its_category(self):
        assert historical.listed_category("KXRAIN-26OCT01", self.LISTING) == (
            "Climate and Weather")
        # ... the category series_labels files it under
        assert historical.series_labels("KXRAIN-26OCT01", "Other", self.LISTING)[0] == (
            "Climate and Weather")

    def test_no_category_and_a_blank_one_both_read_uncategorised(self):
        # A k table holds no row for "" or a blank name, so a pair is never
        # filed under one: it reads the "Uncategorised" row, as the page files it
        for event in ("KXNOCAT-26OCT01", "KXBLANK-26OCT01"):
            assert historical.listed_category(event, self.LISTING) == "Uncategorised", event
        assert historical.series_labels("KXNOCAT-26OCT01", "Other", self.LISTING)[0] == (
            "Uncategorised")

    def test_a_series_the_listing_lacks_has_no_category_and_no_guess(self):
        # series_labels falls back on the ticker-prefix guess; this never does
        assert historical.series_labels("KXNBAGAME-26OCT01", "Sports", self.LISTING)[0] == (
            "Sports")
        assert historical.listed_category("KXNBAGAME-26OCT01", self.LISTING) is None

    @pytest.mark.parametrize("event", ["", "   ", None, 7, "-26OCT01"])
    def test_a_ticker_that_is_blank_or_not_text_has_no_category(self, event):
        listing = {**self.LISTING, "": ("Sports", ())}
        assert historical.listed_category(event, listing) is None

    @pytest.mark.parametrize("listing", [None, {}])
    def test_no_listing_files_nothing(self, listing):
        assert historical.listed_category("KXRAIN-26OCT01", listing) is None


class TestLoadSeriesFeeMultipliers:
    """The fee settings the /series listing carries (fee_type and fee_multiplier):
    kept in a "fees" block of the same cache file as the categories, read by
    load_series_fee_multipliers, fetched together with the categories (one
    request per run), and nothing else about load_series_categories moves.
    The fee reader never fetches a missing file itself (the categories
    reader does, just before it); it only upgrades, when asked, a file that
    has no "fees" block."""

    LISTING = {"series": [
        {"ticker": "KXMLBGAME", "category": "Sports", "tags": ["Baseball"],
         "fee_type": "quadratic_with_maker_fees", "fee_multiplier": 0.5},
        {"ticker": "KXBTCY", "category": "Crypto", "tags": ["BTC"],
         "fee_type": "quadratic", "fee_multiplier": 0},
        {"ticker": "KXFULL", "category": "Politics", "tags": [],
         "fee_type": "quadratic", "fee_multiplier": 1},
        {"ticker": "KXNOFEE", "category": "Politics", "tags": []},
    ]}

    @pytest.fixture
    def cache(self, monkeypatch, tmp_path):
        path = tmp_path / "series_categories.json"
        monkeypatch.setattr(historical, "_SERIES_CATEGORIES_CACHE", path)
        return path

    @staticmethod
    def _stub(monkeypatch, response):
        calls = []

        def fake_get(client, path, **params):
            calls.append((path, params))
            if isinstance(response, Exception):
                raise response
            return response

        monkeypatch.setattr(historical, "_historical_get", fake_get)
        return calls

    @staticmethod
    def _write(cache, **blocks):
        cache.write_text(json.dumps({"fetched_at": datetime.now(UTC).isoformat(), **blocks}))

    def test_the_fee_block_round_trips(self, cache, monkeypatch):
        calls = self._stub(monkeypatch, self.LISTING)
        client = MagicMock()
        historical.load_series_categories(client)
        got = historical.load_series_fee_multipliers(client)
        # A series with no multiplier is unknown, so it is left out
        assert got == {"KXMLBGAME": 0.5, "KXBTCY": 0.0, "KXFULL": 1.0}
        assert all(isinstance(m, float) for m in got.values())
        assert calls == [("/trade-api/v2/series", {})]
        on_disk = json.loads(cache.read_text())
        assert on_disk["fees"] == {
            "KXMLBGAME": ["quadratic_with_maker_fees", 0.5], "KXBTCY": ["quadratic", 0],
            "KXFULL": ["quadratic", 1], "KXNOFEE": ["", None]}
        assert on_disk["series"]["KXMLBGAME"] == ["Sports", ["Baseball"]]
        # Read back from the file with no client: the same map, no request
        assert historical.load_series_fee_multipliers(None) == got
        assert len(calls) == 1

    @pytest.mark.parametrize("bad", [True, False, "0.5", float("nan"), float("inf"), -1, -0.01,
                                     2, 1.01, None, [1], {"a": 1}])
    def test_a_bad_multiplier_reads_as_unknown(self, cache, monkeypatch, bad):
        self._stub(monkeypatch, {"series": [
            {"ticker": "KXBAD", "category": "Sports", "tags": [], "fee_multiplier": bad},
            {"ticker": "KXGOOD", "category": "Sports", "tags": [], "fee_multiplier": 0.5}]})
        client = MagicMock()
        historical.load_series_categories(client)
        assert historical.load_series_fee_multipliers(client) == {"KXGOOD": 0.5}
        assert json.loads(cache.read_text())["fees"]["KXBAD"][1] is None

    def test_a_bad_value_in_a_cached_fee_block_reads_as_unknown(self, cache):
        self._write(cache, series={"KXA": ["Sports", []]},
                    fees={"KXA": ["quadratic", True], "KXB": ["quadratic", 7],
                          "KXC": ["quadratic", 0.5], "KXD": "not a list", "KXF": [5, 1],
                          "KXE": ["quadratic", None]})
        assert historical.load_series_fee_multipliers(None) == {"KXC": 0.5}

    def test_an_old_cache_without_fees_still_reads_for_categories(self, cache, monkeypatch):
        self._write(cache, series={"KXA": ["Sports", ["Soccer"]]})
        calls = self._stub(monkeypatch, self.LISTING)
        # Read with no client (a dev run): the file as it stands, no request
        assert historical.load_series_categories(None) == {"KXA": ("Sports", ("Soccer",))}
        assert calls == []

    def test_a_cache_without_fees_is_upgraded_by_one_request(self, cache, monkeypatch):
        self._write(cache, series={"KXA": ["Sports", ["Soccer"]]})
        calls = self._stub(monkeypatch, self.LISTING)
        # No client: nothing to fetch with, so nothing is known
        assert historical.load_series_fee_multipliers(None) == {}
        assert calls == []
        # With a client but no opt-in (a live run): the file only, no request
        assert historical.load_series_fee_multipliers(MagicMock()) == {}
        assert calls == []
        # Opted in (the backtest): one request, which also refreshes the categories
        assert historical.load_series_fee_multipliers(MagicMock(), upgrade=True) == {
            "KXMLBGAME": 0.5, "KXBTCY": 0.0, "KXFULL": 1.0}
        assert len(calls) == 1
        # The categories reader fetches again; the file then has fees, so the
        # next opted-in read makes no request
        assert "KXMLBGAME" in historical.load_series_categories(MagicMock())
        assert historical.load_series_fee_multipliers(MagicMock(), upgrade=True)["KXBTCY"] == 0.0
        assert len(calls) == 2

    def test_an_old_file_is_upgraded_whatever_its_age(self, cache, monkeypatch):
        old = datetime(2020, 1, 1, tzinfo=UTC)
        # With a fee block: read as it stands, no request
        cache.write_text(json.dumps({"fetched_at": old.isoformat(),
                                     "series": {"KXA": ["Sports", []]},
                                     "fees": {"KXA": ["quadratic", 0.5]}}))
        calls = self._stub(monkeypatch, self.LISTING)
        assert historical.load_series_fee_multipliers(MagicMock(), upgrade=True) == {"KXA": 0.5}
        assert calls == []
        # Without one: one upgrade fetch, however old the file
        cache.write_text(json.dumps({"fetched_at": old.isoformat(),
                                     "series": {"KXA": ["Sports", []]}}))
        historical.load_series_fee_multipliers(MagicMock(), upgrade=True)
        assert len(calls) == 1
        calls.clear()
        # ... and the categories reader's fetch refreshes both blocks
        historical.load_series_categories(MagicMock())
        assert len(calls) == 1
        assert historical.load_series_fee_multipliers(MagicMock())["KXMLBGAME"] == 0.5
        assert len(calls) == 1

    def test_no_cache_at_all_makes_no_request_here(self, cache, monkeypatch):
        calls = self._stub(monkeypatch, self.LISTING)
        assert historical.load_series_fee_multipliers(MagicMock(), upgrade=True) == {}
        assert calls == []
        assert not cache.exists()

    def test_a_cache_with_fees_makes_no_request(self, cache, monkeypatch):
        self._write(cache, series={"KXA": ["Sports", []]}, fees={"KXA": ["quadratic", 0.5]})
        calls = self._stub(monkeypatch, self.LISTING)
        assert historical.load_series_fee_multipliers(MagicMock()) == {"KXA": 0.5}
        assert calls == []

    def test_both_readers_make_one_request_between_them(self, cache, monkeypatch):
        calls = self._stub(monkeypatch, self.LISTING)
        client = MagicMock()
        cats = historical.load_series_categories(client)
        fees = historical.load_series_fee_multipliers(client)
        assert len(calls) == 1
        assert set(cats) == {"KXMLBGAME", "KXBTCY", "KXFULL", "KXNOFEE"}
        assert fees == {"KXMLBGAME": 0.5, "KXBTCY": 0.0, "KXFULL": 1.0}

    def test_the_categories_are_what_they_were_with_or_without_fee_fields(
        self, cache, monkeypatch,
    ):
        stripped = {"series": [{k: v for k, v in s.items() if not k.startswith("fee_")}
                               for s in self.LISTING["series"]]}
        self._stub(monkeypatch, self.LISTING)
        with_fees = historical.load_series_categories(MagicMock())
        cache.unlink()
        self._stub(monkeypatch, stripped)
        assert historical.load_series_categories(MagicMock()) == with_fees == {
            "KXMLBGAME": ("Sports", ("Baseball",)), "KXBTCY": ("Crypto", ("BTC",)),
            "KXFULL": ("Politics", ()), "KXNOFEE": ("Politics", ())}

    def test_a_failed_categories_fetch_leaves_the_fee_reader_quiet(
        self, cache, monkeypatch, caplog,
    ):
        # The fee reader adds no request and no WARNING to the categories
        # reader's own failure, with a stale copy or none
        old = datetime(2020, 1, 1, tzinfo=UTC)
        cache.write_text(json.dumps({"fetched_at": old.isoformat(),
                                     "series": {"KXA": ["Sports", []]},
                                     "fees": {"KXA": ["quadratic", 0.5]}}))
        calls = self._stub(monkeypatch, RuntimeError("offline"))
        client = MagicMock()
        with caplog.at_level(logging.INFO):
            historical.load_series_categories(client)
            caplog.clear()
            assert historical.load_series_fee_multipliers(client) == {"KXA": 0.5}
        assert len(calls) == 1
        assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []
        cache.unlink()
        assert historical.load_series_fee_multipliers(client) == {}
        assert len(calls) == 1

    def test_a_failed_upgrade_fetch_falls_back_to_no_multipliers(
        self, cache, monkeypatch, caplog,
    ):
        self._write(cache, series={"KXA": ["Sports", []]})
        calls = self._stub(monkeypatch, RuntimeError("offline"))
        with caplog.at_level(logging.INFO):
            assert historical.load_series_fee_multipliers(MagicMock(), upgrade=True) == {}
        assert len(calls) == 1
        assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []
        assert "every series is charged the full fee" in caplog.text

    def test_an_unreadable_cache_is_missing_not_an_error(self, cache, monkeypatch):
        cache.write_text("{not json")
        calls = self._stub(monkeypatch, self.LISTING)
        assert historical.load_series_fee_multipliers(None) == {}
        assert historical.load_series_fee_multipliers(MagicMock(), upgrade=True) == {}
        assert calls == []

    def test_an_upgrade_is_used_when_its_cache_cannot_be_written(
        self, cache, monkeypatch, caplog,
    ):
        self._write(cache, series={"KXA": ["Sports", []]})
        self._stub(monkeypatch, self.LISTING)

        def broken(path, data):
            raise OSError("disk full")

        monkeypatch.setattr(historical, "_save_json_cache", broken)
        with caplog.at_level(logging.INFO):
            assert historical.load_series_fee_multipliers(
                MagicMock(), upgrade=True)["KXMLBGAME"] == 0.5
        assert "could not cache" in caplog.text
        assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []

    def test_a_corrupt_cache_file_is_warned_about_once(self, cache, monkeypatch, caplog):
        # The categories reader reports the corrupt file; the fee reader parses it
        # on its own and says nothing at WARNING
        cache.write_text("{not json")
        self._stub(monkeypatch, RuntimeError("offline"))
        with caplog.at_level(logging.INFO):
            historical.load_series_categories(None)
            warnings_after_categories = [r for r in caplog.records
                                         if r.levelno >= logging.WARNING]
            assert historical.load_series_fee_multipliers(None) == {}
            assert historical.load_series_fee_multipliers(MagicMock(), upgrade=True) == {}
        assert [r for r in caplog.records if r.levelno >= logging.WARNING] == (
            warnings_after_categories)
        assert len(warnings_after_categories) == 1

    def test_a_live_style_read_never_upgrades(self, cache, monkeypatch):
        # The default (a live run): a current file without fees gives {} and no request
        self._write(cache, series={"KXA": ["Sports", []]})
        calls = self._stub(monkeypatch, self.LISTING)
        assert historical.load_series_fee_multipliers(MagicMock()) == {}
        assert historical.load_series_fee_multipliers(MagicMock(), upgrade=False) == {}
        assert calls == []
        assert "fees" not in json.loads(cache.read_text())

    def test_the_upgrade_is_keyword_only_and_off_by_default(self):
        import inspect
        param = inspect.signature(historical.load_series_fee_multipliers).parameters["upgrade"]
        assert param.kind is inspect.Parameter.KEYWORD_ONLY and param.default is False

    @pytest.mark.parametrize("series", [{}, None, [], "x", {"KXA": "not a pair"}])
    def test_a_file_whose_series_block_is_empty_is_not_upgraded(
        self, cache, monkeypatch, series,
    ):
        # The categories reader would not serve this file as current, so its
        # failed fetch must not be followed by a second request here
        blocks = {} if series is None else {"series": series}
        self._write(cache, **blocks)
        calls = self._stub(monkeypatch, RuntimeError("offline"))
        client = MagicMock()
        assert historical.load_series_categories(client) == {}
        assert len(calls) == 1
        assert historical.load_series_fee_multipliers(client, upgrade=True) == {}
        assert len(calls) == 1

    @pytest.mark.parametrize("huge", [10 ** 400, -(10 ** 400)])
    def test_a_huge_integer_multiplier_is_unknown_not_an_error(self, cache, monkeypatch, huge):
        # float() of a 400-digit integer raises OverflowError; it must not cost the listing
        assert historical._parse_fee_multiplier(huge) is None
        self._stub(monkeypatch, {"series": [
            {"ticker": "KXHUGE", "category": "Sports", "tags": [], "fee_multiplier": huge},
            {"ticker": "KXGOOD", "category": "Sports", "tags": [], "fee_multiplier": 0.5}]})
        client = MagicMock()
        assert set(historical.load_series_categories(client)) == {"KXHUGE", "KXGOOD"}
        assert historical.load_series_fee_multipliers(client) == {"KXGOOD": 0.5}

    def test_one_info_line_counts_the_listed_series(self, cache, monkeypatch, caplog):
        self._stub(monkeypatch, {"series": [
            {"ticker": "A", "fee_multiplier": 1}, {"ticker": "B", "fee_multiplier": 0.5},
            {"ticker": "C", "fee_multiplier": 0.5}, {"ticker": "D", "fee_multiplier": 0},
            {"ticker": "E", "fee_multiplier": 0.25}, {"ticker": "F"}]})
        client = MagicMock()
        historical.load_series_categories(client)
        with caplog.at_level(logging.INFO):
            historical.load_series_fee_multipliers(client)
        lines = [m for m in caplog.messages if m.startswith("Series fee multipliers:")]
        assert lines == ["Series fee multipliers: 5 series listed, 4 below 1 "
                         "(2 at 0.5, 1 at 0, 1 other)"]


# ─── What a sale would fetch, read from candles ───────────────────────────────

def _bid_candle(ts: int, yes_ask, no_ask) -> dict:
    """One candle as fetch_candlesticks returns it (no volume needed here)."""
    return {"ts": ts, "yes_ask_close": yes_ask, "no_ask_close": no_ask}


class TestUsableCandleAsk:
    """usable_candle_ask: a candle close is an ask that can value or sell a
    leg when it is strictly between 0 and 1 (a NO ask also below the 0.99 an
    empty YES-bid book is clamped to), each bound held PRICE_EPSILON inside."""

    @pytest.mark.parametrize("raw, side, usable", [
        (0.5, "yes", True), (0.0001, "yes", True), (0.9999, "yes", True), ("0.42", "yes", True),
        (1.0, "yes", False), (1.0 - 1e-9, "yes", False), (0.0, "yes", False),
        (1e-9, "yes", False), (-0.1, "yes", False), (1.5, "yes", False),
        (float("nan"), "yes", False), ("x", "yes", False), (None, "yes", False),
        ([0.5], "yes", False),
        (0.98, "no", True), (0.01, "no", True), (0.99, "no", False),
        (0.99 - 1e-9, "no", False), (1.0, "no", False), (0.0, "no", False)])
    def test_which_asks_are_usable(self, raw, side, usable):
        value = historical.usable_candle_ask(raw, side)
        assert (value == value) is usable
        if usable:
            assert value == float(raw)

    def test_the_no_ask_ceiling(self):

        assert historical.CANDLE_NO_ASK_CEILING == 0.99
        # One definition, config's
        assert historical.CANDLE_NO_ASK_CEILING is config.CANDLE_NO_ASK_CEILING

    def test_an_empty_yes_bid_book_is_no_quote(self, tmp_path, monkeypatch):
        # fetch_candlesticks clamps a candle's NO ask (1 - its YES bid) to the
        # ceiling, so a YES bid of 0 reads as exactly CANDLE_NO_ASK_CEILING —
        # the value usable_candle_ask refuses — and a YES bid of a cent
        # reads the same way
        monkeypatch.setattr(historical, "_CANDLES_DIR", tmp_path / "candles")
        for yes_bid in ("0.00", "0.01"):
            _patch_candle_fetch(monkeypatch, 1_700_000_000, yes_bid=yes_bid)
            out = historical.fetch_candlesticks(
                MagicMock(), "T1", open_ts=0, close_ts=2, use_cache=False,
                rate_limit_sleep=0.0)
            assert out[0]["no_ask_close"] == historical.CANDLE_NO_ASK_CEILING
            assert math.isnan(historical.usable_candle_ask(out[0]["no_ask_close"], "no"))
        # The clamp follows the ceiling: it reads the same binding
        monkeypatch.setattr(historical, "CANDLE_NO_ASK_CEILING", 0.98)
        _patch_candle_fetch(monkeypatch, 1_700_000_000, yes_bid="0.00")
        out = historical.fetch_candlesticks(
            MagicMock(), "T1", open_ts=0, close_ts=2, use_cache=False, rate_limit_sleep=0.0)
        assert out[0]["no_ask_close"] == 0.98
        assert math.isnan(historical.usable_candle_ask(out[0]["no_ask_close"], "no"))


class TestAYesBidThatIsNotAPrice:
    """A candle's NO ask is stored as 1 minus its YES bid. A YES bid that is
    not a price of at least 0 and below $1 (not finite, too large, or a
    whole-cent close such as 47 read as dollars) must be stored at the
    ceiling, which usable_candle_ask reads as no quote, never at the 0.01
    floor, which reads as a real 1c ask: a 1c price then would let the
    minimum price movement gate of live add-ons and trims, and the backtest's
    valuation, read a price nobody quoted. The candle itself is kept, with
    its YES ask and volume, and is not counted as dropped."""

    @pytest.mark.parametrize("yes_bid", ["1.5", "inf", "45", 47, "1.00", "1e999", "nan",
                                         "-0.20"])
    def test_it_is_stored_as_no_quote(self, tmp_path, monkeypatch, caplog, yes_bid):
        monkeypatch.setattr(historical, "_CANDLES_DIR", tmp_path / "candles")
        _patch_candle_fetch(monkeypatch, 1_700_000_000, yes_bid=yes_bid, volume="3.00")
        with caplog.at_level(logging.WARNING):
            out = historical.fetch_candlesticks(
                MagicMock(), "T1", open_ts=0, close_ts=2, use_cache=False,
                rate_limit_sleep=0.0)
        # One candle, kept with its YES ask and volume (the rest of the hour's
        # record, the raw bid close among it, is stored as read)
        assert len(out) == 1
        assert {key: out[0][key] for key in ("ts", "yes_ask_close", "no_ask_close", "volume")} == {
            "ts": 1_700_000_000, "yes_ask_close": 0.55,
            "no_ask_close": historical.CANDLE_NO_ASK_CEILING, "volume": 3.0}
        assert "malformed" not in caplog.text
        assert math.isnan(historical.usable_candle_ask(out[0]["no_ask_close"], "no"))
        # Neither the price then of a held NO, nor a YES bid to sell at, is read
        assert math.isnan(historical.ask_before(out, 1_700_000_000, "no", window=86_400))
        assert math.isnan(historical.candle_sale_bids(out[0])[0])
        # The YES side is still read
        assert historical.ask_before(out, 1_700_000_000, "yes", window=86_400) == 0.55

    @pytest.mark.parametrize("yes_bid, no_ask", [("0.9999", 0.01), ("0.99", 0.01),
                                                 ("0.53", 0.47), ("0", 0.99)])
    def test_a_real_bid_is_read_as_before(self, tmp_path, monkeypatch, yes_bid, no_ask):
        # A bid from 0 up to $0.9999 still gives 1 minus it, held to 0.01..0.99
        monkeypatch.setattr(historical, "_CANDLES_DIR", tmp_path / "candles")
        _patch_candle_fetch(monkeypatch, 1_700_000_000, yes_bid=yes_bid)
        out = historical.fetch_candlesticks(
            MagicMock(), "T1", open_ts=0, close_ts=2, use_cache=False, rate_limit_sleep=0.0)
        assert out[0]["no_ask_close"] == pytest.approx(no_ask)

    def test_a_live_runs_candles_read_it_the_same_way(self, monkeypatch):
        # recent_candles, which live add-ons, trims and sales read, parses the
        # page with the same code
        payload = {"candlesticks": [
            {"end_period_ts": 1_700_000_000, "yes_ask": {"close": 48},
             "yes_bid": {"close": 47}},
            {"end_period_ts": 1_700_003_600, "yes_ask": {"close": "0.48"},
             "yes_bid": {"close": "1.5"}},
        ]}
        monkeypatch.setattr(historical, "_signed_raw_get",
                            MagicMock(return_value=_raw_resp(payload)))
        candles = historical.recent_candles(MagicMock(), "T1", "KXSERIES-26OCT08",
                                            1_699_999_200, 1_700_007_200)
        assert [c["no_ask_close"] for c in candles] == [historical.CANDLE_NO_ASK_CEILING] * 2
        assert math.isnan(historical.ask_before(candles, 1_700_003_600, "no",
                                                window=86_400))


class TestCandleSaleBids:
    """candle_sale_bids: a candle's YES bid is 1 - its usable NO ask and its
    NO bid 1 - its usable YES ask, to six decimals; an unusable ask leaves no
    bid (NaN) on the other side."""

    def test_one_less_the_other_sides_ask_to_six_decimals(self):
        # 1 - 0.57 is not 0.43 in floats, nor 1 - 0.43 0.57: rounding fixes both
        assert 1.0 - 0.43 != 0.57
        assert historical.candle_sale_bids(_bid_candle(1, 0.43, 0.57)) == (0.43, 0.57)
        assert historical.candle_sale_bids(_bid_candle(1, 0.30, 0.72)) == (0.28, 0.70)
        assert historical.candle_sale_bids(_bid_candle(1, "0.40", "0.61")) == (0.39, 0.6)

    @pytest.mark.parametrize("yes_ask, no_ask, yes_bid, no_bid", [
        (1.00, 0.40, 0.60, None),   # no one offers YES: no NO bid
        (0.30, 0.99, None, 0.70),   # the NO ask at its clamp: no YES bid
        ("x", None, None, None),
        (float("nan"), float("nan"), None, None),
        (0.0001, 0.98, 0.02, 0.9999),
    ])
    def test_an_unusable_ask_leaves_no_bid_on_the_other_side(self, yes_ask, no_ask,
                                                              yes_bid, no_bid):
        got = historical.candle_sale_bids(_bid_candle(1, yes_ask, no_ask))
        for value, expected in zip(got, (yes_bid, no_bid), strict=True):
            assert math.isnan(value) if expected is None else value == expected

    def test_a_candle_missing_an_ask(self):
        yes_bid, no_bid = historical.candle_sale_bids({"ts": 1, "yes_ask_close": 0.30})
        assert math.isnan(yes_bid) and no_bid == 0.70


class TestBidBefore:
    """bid_before: one side's bid from the last candle that ended at or
    before a moment, only when it ended less than `window` seconds before it
    (a candle exactly that old is not read), never carried forward. The
    candle is found as the backtest finds one: stepping through the candles
    in their own order up to the first that ends after the moment."""

    _DAY = 86_400
    _T = 1_768_000_000

    def test_the_latest_candle_at_or_before_the_moment(self):
        t = self._T
        candles = [_bid_candle(t - 7200, 0.30, 0.72), _bid_candle(t - 3600, 0.40, 0.61),
                   _bid_candle(t + 1, 0.50, 0.51)]
        assert historical.bid_before(candles, t, "yes", window=self._DAY) == 0.39
        assert historical.bid_before(candles, t, "no", window=self._DAY) == 0.6
        # A candle ending exactly at the moment is read
        assert historical.bid_before(candles, t + 1, "yes", window=self._DAY) == 0.49

    def test_the_window_boundary(self):
        t, day = self._T, self._DAY
        # Exactly a window old: not read (it belongs to the check before)
        assert math.isnan(historical.bid_before([_bid_candle(t - day, 0.40, 0.61)], t, "yes",
                                                window=day))
        # One second younger: read
        assert historical.bid_before([_bid_candle(t - day + 1, 0.40, 0.61)], t, "yes",
                                     window=day) == 0.39
        # A newer candle after the moment does not stand in for an old one
        stale = [_bid_candle(t - day, 0.40, 0.61), _bid_candle(t + 60, 0.45, 0.56)]
        assert math.isnan(historical.bid_before(stale, t, "no", window=day))

    def test_no_candle_or_none_yet(self):
        t = self._T
        assert math.isnan(historical.bid_before([], t, "yes", window=self._DAY))
        assert math.isnan(historical.bid_before([_bid_candle(t + 1, 0.4, 0.6)], t, "yes",
                                                window=self._DAY))

    def test_an_unusable_ask_gives_no_bid(self):
        t = self._T
        candles = [_bid_candle(t - 7200, 0.30, 0.72), _bid_candle(t - 60, 1.00, 0.99)]
        # The latest candle has no usable ask on either side, and the older
        # one is not carried forward
        assert math.isnan(historical.bid_before(candles, t, "yes", window=self._DAY))
        assert math.isnan(historical.bid_before(candles, t, "no", window=self._DAY))

    def test_candles_out_of_order_are_read_in_their_own_order(self):
        t = self._T
        # The walk stops at the first candle that ends after the moment, so
        # the out-of-order candle behind it is never reached
        candles = [_bid_candle(t - 7200, 0.30, 0.72), _bid_candle(t + 3600, 0.50, 0.51),
                   _bid_candle(t - 60, 0.40, 0.61)]
        assert historical.bid_before(candles, t, "yes", window=self._DAY) == 0.28
        # In time order, the same candles give the latest one
        ordered = sorted(candles, key=lambda c: c["ts"])
        assert historical.bid_before(ordered, t, "yes", window=self._DAY) == 0.39

    def test_it_matches_a_brute_force_reading_of_sorted_candles(self):
        rng = random.Random(5150)
        asks = [0.30, 0.43, 0.57, 0.99, 1.00, 0.0001, "x", None, float("nan"), 0.72]
        for _ in range(300):
            stamps = sorted(rng.sample(range(self._T - 4 * self._DAY, self._T + self._DAY, 900),
                                       rng.randint(0, 12)))
            candles = [_bid_candle(ts, rng.choice(asks), rng.choice(asks)) for ts in stamps]
            moment = rng.choice(stamps + [self._T]) - rng.choice([0, 1, 899, self._DAY])
            for side, index in (("yes", 0), ("no", 1)):
                got = historical.bid_before(candles, moment, side, window=self._DAY)
                before = [c for c in candles if c["ts"] <= moment]
                if not before or moment - before[-1]["ts"] >= self._DAY:
                    assert math.isnan(got)
                    continue
                expected = historical.candle_sale_bids(before[-1])[index]
                assert (math.isnan(got) and math.isnan(expected)) or got == expected

    @pytest.mark.parametrize("side", ["YES", "", None, "both"])
    def test_an_unknown_side_is_refused(self, side):
        with pytest.raises(ValueError, match="side"):
            historical.bid_before([], self._T, side, window=self._DAY)


class TestAskBefore:
    """ask_before: a held market's price at a past moment, the latest usable ask
    on a candle that ended at or before it and less than `window` seconds
    before it. A later candle is never read, or a price rise would be measured
    from the wrong starting price."""

    _DAY = 86_400
    _WEEK = 7 * 86_400
    _T = 1_768_000_000

    def test_the_latest_usable_ask_at_or_before_the_moment(self):
        t = self._T
        candles = [_bid_candle(t - 7200, 0.30, 0.72), _bid_candle(t - 3600, 0.40, 0.61),
                   _bid_candle(t + 1, 0.50, 0.51)]
        assert historical.ask_before(candles, t, "yes", window=self._WEEK) == 0.40
        assert historical.ask_before(candles, t, "no", window=self._WEEK) == 0.61
        # A candle ending exactly at the moment is read
        assert historical.ask_before(candles, t + 1, "yes", window=self._WEEK) == 0.50
        # A dollar string reads as its number
        assert historical.ask_before([_bid_candle(t, "0.42", "0.59")], t, "yes",
                                     window=self._WEEK) == 0.42

    @pytest.mark.parametrize("unusable_yes, unusable_no", [
        (1.00, 0.99),            # an empty book on each side
        ("x", None),             # closes that cannot be read
        (float("nan"), 1.5),
        (0.0, 0.0),
    ])
    def test_an_unusable_candle_is_passed_over_for_the_one_before_it(self, unusable_yes,
                                                                     unusable_no):
        t = self._T
        candles = [_bid_candle(t - 7200, 0.30, 0.72),
                   _bid_candle(t - 3600, unusable_yes, unusable_no),
                   _bid_candle(t - 60, unusable_yes, unusable_no)]
        assert historical.ask_before(candles, t, "yes", window=self._WEEK) == 0.30
        assert historical.ask_before(candles, t, "no", window=self._WEEK) == 0.72

    def test_each_side_keeps_its_own_latest_usable_ask(self):
        t = self._T
        # The newest candle has a usable YES ask and no usable NO ask
        candles = [_bid_candle(t - 7200, 0.30, 0.72), _bid_candle(t - 60, 0.35, 0.99)]
        assert historical.ask_before(candles, t, "yes", window=self._WEEK) == 0.35
        assert historical.ask_before(candles, t, "no", window=self._WEEK) == 0.72

    def test_a_candle_missing_an_ask_is_no_quote(self):
        t = self._T
        candles = [_bid_candle(t - 7200, 0.30, 0.72), {"ts": t - 60, "yes_ask_close": 0.35}]
        assert historical.ask_before(candles, t, "yes", window=self._WEEK) == 0.35
        assert historical.ask_before(candles, t, "no", window=self._WEEK) == 0.72

    def test_a_candle_ending_after_the_moment_is_never_read(self):
        t = self._T
        # The only usable asks ended after the moment: nothing to read
        after = [_bid_candle(t - 60, 1.00, 0.99), _bid_candle(t + 1, 0.50, 0.51),
                 _bid_candle(t + 3600, 0.55, 0.46)]
        assert math.isnan(historical.ask_before(after, t, "yes", window=self._WEEK))
        assert math.isnan(historical.ask_before(after, t, "no", window=self._WEEK))
        assert math.isnan(historical.ask_before([_bid_candle(t + 1, 0.5, 0.51)], t, "yes",
                                                window=self._WEEK))
        # A later price does not replace the earlier one either
        both = [_bid_candle(t - 60, 0.30, 0.72), _bid_candle(t + 1, 0.50, 0.51)]
        assert historical.ask_before(both, t, "yes", window=self._WEEK) == 0.30

    def test_candles_out_of_order_never_yield_one_from_after_the_moment(self):
        t = self._T
        # Reading stops at the first candle that ended after the moment (as in
        # bid_before), so the out-of-order candle behind it is never reached
        candles = [_bid_candle(t - 7200, 0.30, 0.72), _bid_candle(t + 3600, 0.50, 0.51),
                   _bid_candle(t - 60, 0.40, 0.61)]
        assert historical.ask_before(candles, t, "yes", window=self._WEEK) == 0.30
        # In time order, the same candles give the latest one before the moment
        ordered = sorted(candles, key=lambda c: c["ts"])
        assert historical.ask_before(ordered, t, "yes", window=self._WEEK) == 0.40

    def test_the_window_boundary(self):
        t, day = self._T, self._DAY
        # Exactly a window old: not read
        assert math.isnan(historical.ask_before([_bid_candle(t - day, 0.40, 0.61)], t, "yes",
                                                window=day))
        # One second younger: read
        assert historical.ask_before([_bid_candle(t - day + 1, 0.40, 0.61)], t, "yes",
                                     window=day) == 0.40

    def test_nothing_usable_inside_the_window_is_no_price(self):
        t, day = self._T, self._DAY
        # A usable ask from before the window is not carried into it, whether
        # the window holds no candle at all or only unusable ones
        old = _bid_candle(t - 8 * day, 0.30, 0.72)
        assert math.isnan(historical.ask_before([old], t, "yes", window=7 * day))
        quiet = [old, _bid_candle(t - 3600, 1.00, 0.99), _bid_candle(t - 60, None, "x")]
        assert math.isnan(historical.ask_before(quiet, t, "yes", window=7 * day))
        assert math.isnan(historical.ask_before(quiet, t, "no", window=7 * day))
        # Control: a wider window reaches it
        assert historical.ask_before(quiet, t, "yes", window=9 * day) == 0.30
        assert math.isnan(historical.ask_before([], t, "yes", window=7 * day))

    def test_the_shipped_window_is_seven_days(self):

        # config gives the age limit in whole days; callers pass it in seconds
        assert config.PRICE_THEN_MAX_AGE_DAYS == 7
        assert type(config.PRICE_THEN_MAX_AGE_DAYS) is int
        t, window = self._T, config.PRICE_THEN_MAX_AGE_DAYS * self._DAY
        assert window == self._WEEK
        assert historical.ask_before([_bid_candle(t - window + 1, 0.40, 0.61)], t, "no",
                                     window=window) == 0.61
        assert math.isnan(historical.ask_before([_bid_candle(t - window, 0.40, 0.61)], t, "no",
                                                window=window))

    def test_a_no_ask_at_the_ceiling_is_no_quote(self):
        t = self._T
        # A NO ask of 0.99 is what an empty YES-bid book reads as, so it is no
        # price; a YES ask of 0.99 is one
        assert math.isnan(historical.ask_before([_bid_candle(t, 0.50, 0.99)], t, "no",
                                                window=self._WEEK))
        assert historical.ask_before([_bid_candle(t, 0.99, 0.98)], t, "yes",
                                     window=self._WEEK) == 0.99
        assert historical.ask_before([_bid_candle(t, 0.99, 0.98)], t, "no",
                                     window=self._WEEK) == 0.98

    @pytest.mark.parametrize("side", ["YES", "", None, "both"])
    def test_an_unknown_side_is_refused(self, side):
        with pytest.raises(ValueError, match="side"):
            historical.ask_before([], self._T, side, window=self._WEEK)

    def test_it_matches_a_brute_force_reading_of_sorted_candles(self):
        rng = random.Random(8086)
        asks = [0.30, 0.43, 0.57, 0.99, 1.00, 0.0001, "x", None, float("nan"), 0.72, 0.98]
        read_something = 0
        for _ in range(400):
            stamps = sorted(rng.sample(range(self._T - 10 * self._DAY, self._T + self._DAY, 900),
                                       rng.randint(0, 14)))
            candles = [_bid_candle(ts, rng.choice(asks), rng.choice(asks)) for ts in stamps]
            moment = rng.choice(stamps + [self._T]) - rng.choice([0, 1, 899, self._DAY])
            window = rng.choice([3600, self._DAY, self._WEEK])
            for side, key in (("yes", "yes_ask_close"), ("no", "no_ask_close")):
                got = historical.ask_before(candles, moment, side, window=window)
                usable = [ask for c in candles
                          if c["ts"] <= moment and moment - c["ts"] < window
                          and not math.isnan(ask := historical.usable_candle_ask(c[key], side))]
                if usable:
                    assert got == usable[-1]
                    read_something += 1
                else:
                    assert math.isnan(got)
        assert read_something > 100

    def test_it_reads_what_the_backtest_reads_at_a_checkpoint(self):
        # With a window longer than the candles span, ask_before reads the price
        # the backtest values a held leg at on each weekly checkpoint
        # (backtester._leg_quotes)
        from kalshi_betting import backtester

        rng = random.Random(1917)
        asks = [0.30, 0.43, 0.57, 0.99, 1.00, 0.0001, "x", None, float("nan"), 0.72, 0.98]
        start = date(2026, 1, 1)
        first = int(datetime(2026, 1, 2, tzinfo=UTC).timestamp())
        compared = differing = 0
        for _ in range(25):
            # Hourly candles over six weeks, with gaps and unusable closes
            stamps = sorted(rng.sample(range(first, first + 42 * self._DAY, 3600), 150))
            candles = [_bid_candle(ts, rng.choice(asks), rng.choice(asks)) for ts in stamps]
            # No settlement, so every checkpoint sample is a candle's ask
            market = {"ticker": "Q", "settlement_ts": None, "result": None}
            quotes, _stale = backtester._leg_quotes(market, candles, start)
            assert len(quotes.yes_checkpoints) >= 5
            for index in range(len(quotes.yes_checkpoints)):
                day = quotes.first_checkpoint + timedelta(weeks=index)
                moment = int(backtester._checkpoint_datetime(day).timestamp())
                for side, marks in (("yes", quotes.yes_checkpoints),
                                    ("no", quotes.no_checkpoints)):
                    got = historical.ask_before(candles, moment, side, window=10 ** 9)
                    mark = float(marks[index])
                    assert (math.isnan(got) and math.isnan(mark)) or got == mark
                    compared += 1
                    # The age limit is the one difference: a candle older than
                    # the window gives no price here
                    recent = historical.ask_before(candles, moment, side, window=3 * 3600)
                    differing += math.isnan(recent) and not math.isnan(mark)
        assert compared >= 250 and differing > 0


class TestCandleReadsBid:
    """candle_reads_bid: whether a candle could show a best bid. A candle holds
    only asks, so a bid shows as 1 minus the other side's usable ask; a YES bid
    of 1c or less never shows, since its NO ask would sit at the 0.99 cap."""

    @pytest.mark.parametrize("bid, side, shows", [
        (0.01, "yes", False), (0.0101, "yes", True), (0.02, "yes", True),
        (0.0, "yes", False), (0.005, "yes", False), (0.50, "yes", True),
        (0.99, "yes", True), (0.9999, "yes", True), (1.0, "yes", False),
        # A NO bid sits behind a YES ask, which has no such ceiling
        (0.01, "no", True), (0.0001, "no", True), (0.0, "no", False), (0.50, "no", True),
        (0.99, "no", True), (0.9999, "no", True), (1.0, "no", False),
        (-0.10, "no", False), (1.5, "yes", False),
    ])
    def test_which_bids_a_candle_shows(self, bid, side, shows):
        assert historical.candle_reads_bid(bid, side) is shows

    @pytest.mark.parametrize("bid", [None, "abc", "", float("nan"), [0.5], {"bid": 0.5},
                                     10 ** 400])
    @pytest.mark.parametrize("side", ["yes", "no"])
    def test_a_bid_that_is_not_a_price_shows_on_no_candle(self, bid, side):
        assert historical.candle_reads_bid(bid, side) is False

    @pytest.mark.parametrize("side", ["YES", "", None, "both"])
    def test_an_unknown_side_is_refused(self, side):
        with pytest.raises(ValueError, match="side"):
            historical.candle_reads_bid(0.5, side)

    def test_it_agrees_with_the_candle_a_book_would_be_stored_as(self):
        # Each bid stored as fetch_candlesticks would store it (YES ask = 1 minus
        # a NO bid; NO ask = 1 minus a YES bid, held to 0.01..ceiling): a bid
        # shows exactly when candle_sale_bids reads a bid of that side from the
        # candle (a YES bid above 99c reads as 99c, at the clamp). Bids run to
        # $0.9999, the finest grid's top level
        ceiling = historical.CANDLE_NO_ASK_CEILING
        ticks = [n / 10_000 for n in range(0, 10_000)]
        shown = {"yes": 0, "no": 0}
        for bid in ticks[::7] + [0.0, 0.0099, 0.01, 0.0101, 0.99, 0.9999]:
            stored = {"ts": 1, "yes_ask_close": 1.0 - bid,
                      "no_ask_close": max(0.01, min(ceiling, 1.0 - bid))}
            yes_bid, no_bid = historical.candle_sale_bids(stored)
            # The YES bid shows through the stored NO ask, the NO bid through
            # the stored YES ask
            assert historical.candle_reads_bid(bid, "yes") is (not math.isnan(yes_bid))
            assert historical.candle_reads_bid(bid, "no") is (not math.isnan(no_bid))
            shown["yes"] += not math.isnan(yes_bid)
            shown["no"] += not math.isnan(no_bid)
        assert shown["yes"] > 1000 and shown["no"] > shown["yes"]

    def test_it_reads_the_one_candle_rule(self):
        # The ceiling it holds a YES bid to is usable_candle_ask's own
        calls = []
        real = historical.usable_candle_ask

        def spy(raw, side):
            calls.append((raw, side))
            return real(raw, side)

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(historical, "usable_candle_ask", spy)
            assert historical.candle_reads_bid(0.25, "yes") is True
            assert historical.candle_reads_bid(0.25, "no") is True
        # Each bid is asked about as the other side's ask
        assert calls == [(0.75, "no"), (0.75, "yes")]


class TestLoadEventFeeOverrides:
    """Each pair market's event's fee override, cached; an event not read is
    left out (unknown, so the full fee) and asked again next run."""

    def test_reads_caches_and_leaves_unknown_out(self, monkeypatch):
        answers = {"E-HALF": 0.5, "E-NONE": None, "E-ODD": historical.EVENT_FEE_OVERRIDE_UNKNOWN}
        reads: list = []

        def fetch(client, ticker):
            reads.append(ticker)
            if ticker == "E-FAIL":
                raise RuntimeError("boom")
            return answers[ticker]

        monkeypatch.setattr(historical, "_fetch_event_fee_override", fetch)
        got = historical.load_event_fee_overrides(
            MagicMock(), ["E-HALF", "E-NONE", "E-ODD", "E-FAIL", "", None])
        assert got == {"E-HALF": 0.5, "E-NONE": None}
        # Only answers Kalshi gave are cached; the others are asked again
        reads.clear()
        got = historical.load_event_fee_overrides(MagicMock(), ["E-HALF", "E-NONE", "E-ODD"])
        assert got == {"E-HALF": 0.5, "E-NONE": None}
        assert reads == ["E-ODD"]

    def test_no_client_reads_the_cache_only(self, monkeypatch):
        monkeypatch.setattr(historical, "_fetch_event_fee_override",
                            lambda c, t: pytest.fail("no read without a client"))
        assert historical.load_event_fee_overrides(None, ["E1"]) == {}

    def test_the_cap_reads_the_events_named_first_first(self, monkeypatch):
        reads: list = []
        monkeypatch.setattr(historical, "EVENT_COMPETITION_MAX_LOOKUPS", 1)
        monkeypatch.setattr(historical, "_fetch_event_fee_override",
                            lambda c, t: reads.append(t) or None)
        got = historical.load_event_fee_overrides(MagicMock(), ["A-1", "Z-1"], first={"Z-1"})
        assert reads == ["Z-1"] and got == {"Z-1": None}


# The real reader, taken before conftest's session stub replaces it
_REAL_FETCH_EVENT_FACTS = historical._fetch_event_facts


class TestLoadEventFacts:
    """Each pair market's event's settlement sources and mutually_exclusive
    flag, for the backtest's report only: cached, and an event not read is
    left out and asked again next run."""

    _FACTS = {"settlement_sources": ("NHL",), "mutually_exclusive": False}

    def test_reads_caches_and_leaves_unknown_out(self, monkeypatch):
        answers = {"E-ONE": self._FACTS,
                   "E-OPTIONS": {"settlement_sources": (), "mutually_exclusive": True},
                   "E-ODD": None}
        reads: list = []

        def fetch(client, ticker):
            reads.append(ticker)
            if ticker == "E-FAIL":
                raise RuntimeError("boom")
            return answers[ticker]

        monkeypatch.setattr(historical, "_fetch_event_facts", fetch)
        got = historical.load_event_facts(
            MagicMock(), ["E-ONE", "E-OPTIONS", "E-ODD", "E-FAIL", "", None])
        assert got == {"E-ONE": self._FACTS, "E-OPTIONS": answers["E-OPTIONS"]}
        # Only answers Kalshi gave are cached, read back as the same facts;
        # the others are asked again
        reads.clear()
        got = historical.load_event_facts(MagicMock(), ["E-ONE", "E-OPTIONS", "E-ODD"])
        assert got == {"E-ONE": self._FACTS, "E-OPTIONS": answers["E-OPTIONS"]}
        assert reads == ["E-ODD"]
        saved = json.loads(historical._EVENT_FACTS_CACHE.read_text())
        assert saved == {"facts": {
            "E-ONE": {"settlement_sources": ["NHL"], "mutually_exclusive": False},
            "E-OPTIONS": {"settlement_sources": [], "mutually_exclusive": True}}}

    def test_no_client_reads_the_cache_only(self, monkeypatch):
        monkeypatch.setattr(historical, "_fetch_event_facts",
                            lambda c, t: pytest.fail("no read without a client"))
        assert historical.load_event_facts(None, ["E1"]) == {}
        assert historical.load_event_facts(MagicMock(), []) == {}

    def test_the_cap_reads_in_ticker_order(self, monkeypatch):
        reads: list = []
        monkeypatch.setattr(historical, "EVENT_COMPETITION_MAX_LOOKUPS", 1)
        monkeypatch.setattr(historical, "_fetch_event_facts",
                            lambda c, t: reads.append(t) or self._FACTS)
        got = historical.load_event_facts(MagicMock(), ["Z-1", "A-1"])
        assert reads == ["A-1"] and got == {"A-1": self._FACTS}

    def test_an_unreadable_cache_is_left_as_it_is(self, monkeypatch, caplog):
        historical._EVENT_FACTS_CACHE.parent.mkdir(parents=True, exist_ok=True)
        historical._EVENT_FACTS_CACHE.write_text("not json")
        monkeypatch.setattr(historical, "_load_json_cache",
                            lambda path: (_ for _ in ()).throw(RecursionError("deep")))
        monkeypatch.setattr(historical, "_fetch_event_facts", lambda c, t: self._FACTS)
        with caplog.at_level(logging.WARNING):
            got = historical.load_event_facts(MagicMock(), ["E1"])
        assert got == {"E1": self._FACTS}
        assert historical._EVENT_FACTS_CACHE.read_text() == "not json"
        assert any("could not read the cached facts" in m for m in caplog.messages)

    def test_the_one_count_line(self, monkeypatch, caplog):
        monkeypatch.setattr(historical, "_fetch_event_facts", lambda c, t: self._FACTS)
        with caplog.at_level(logging.INFO):
            historical.load_event_facts(MagicMock(), ["E1", "E2"])
        assert ("Event facts: 2 events, 0 from the cache, 2 read from Kalshi, 0 unknown"
                in caplog.messages)

    def test_the_facts_of_an_event_object(self):
        facts = historical._event_facts
        assert facts({"settlement_sources": [{"name": "NHL", "url": "https://nhl.com"},
                                             {"url": "https://b.example"}, {"name": ""},
                                             "ESPN", 7],
                      "mutually_exclusive": True}) == {
            "settlement_sources": ("ESPN", "NHL", "https://b.example"),
            "mutually_exclusive": True}
        # No sources listed is an empty tuple; a flag that is not a bool is None
        assert facts({"mutually_exclusive": "yes"}) == {
            "settlement_sources": (), "mutually_exclusive": None}
        # Sources that are there but are not a list cannot be read
        assert facts({"settlement_sources": "NHL"}) is None
        assert facts(["not", "an", "event"]) is None

    def test_the_reader_reads_a_real_event_payload(self, monkeypatch):
        payload = json.loads((_KALSHI_PAYLOADS / "event_with_competition.json").read_text())
        paths: list = []
        monkeypatch.setattr(historical, "EVENT_TITLE_FALLBACK_RATE_LIMIT_SLEEP_SECONDS", 0)
        monkeypatch.setattr(historical, "_historical_get",
                            lambda client, path, **kw: paths.append(path) or payload)
        got = _REAL_FETCH_EVENT_FACTS(MagicMock(), "KXNHLAST-26OCT17NYITOR")
        assert got == {"settlement_sources": ("NHL",), "mutually_exclusive": False}
        assert paths == [f"{historical._API_PREFIX}/events/KXNHLAST-26OCT17NYITOR"]
        # A reply with no event object is an error, which the loader reports
        monkeypatch.setattr(historical, "_historical_get", lambda client, path, **kw: {})
        with pytest.raises(ValueError):
            _REAL_FETCH_EVENT_FACTS(MagicMock(), "E1")
