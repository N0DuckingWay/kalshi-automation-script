"""
File: test_data_pull.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Tests of the hourly data pull (kalshi_betting/data_pull.py): what it
    saves, what makes it stop early, and that it can neither trade nor get in
    a live run's way.

Dependencies:
    Imports the pull, historical, run_lock and config, and test_historical's
    stand-in for Kalshi's list of settled markets. No test sends a request:
    the client every test hands the pull is one of those stand-ins.

Notes:
    The autouse fixtures in conftest.py point the pull's lock, log and cache
    folder at each test's own folder and keep its setting off, so a test that
    wants a pull asks for one with --ignore-setting.
"""
import json
import logging
import os
import signal
import subprocess
import sys
import textwrap
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from kalshi_betting import _http, config, data_pull, historical, run_lock

from .test_historical import (
    _day_lo,
    _ended_process,
    _freeze_clock,
    _ListedLive,
    _mk_raw_market,
    _raw_resp,
    _read_slice_file,
    _write_jsonl,
)

NOW = datetime(2026, 6, 10, 9, 30, tzinfo=UTC)


class _Kalshi(_ListedLive):
    """The settled-market list behind a client with a transport, as the real
    client has one: every page asked for goes through rest_client.request, so
    the pull's gate sees it. `sent` records each request that got through.
    With `cut_to` set, a reply ends after that many markets, as if there were
    no more."""

    cut_to = None

    def __init__(self, markets, clock, **kw):
        super().__init__(markets, clock, **kw)
        self.sent: list[tuple[str, object]] = []
        self.rest_client = SimpleNamespace(request=self._transport)

    def _transport(self, method, url, headers=None, body=None, post_params=None,
                   _request_timeout=None):
        self.sent.append((method, _request_timeout))

    def get_markets_without_preload_content(self, **kw):
        self.rest_client.request("GET", "https://kalshi.invalid/markets")
        reply = super().get_markets_without_preload_content(**kw)
        if self.cut_to is None:
            return reply
        markets = json.loads(reply.data)["markets"][:self.cut_to]
        return _raw_resp({"markets": markets, "cursor": None})


def _markets():
    """One market every two hours over 6 June to 10 June 2026."""
    return [_mk_raw_market(f"D{day:02d}H{hour:02d}", "2026-06-01T00:00:00Z",
                           f"2026-06-{day:02d}T{hour:02d}:15:00Z")
            for day in range(6, 11) for hour in range(0, 24, 2)]


@pytest.fixture
def kalshi(monkeypatch):
    """A pull against the stand-in at NOW, with no pause between requests."""
    clock = _freeze_clock(monkeypatch, NOW)
    monkeypatch.setattr(data_pull, "_now_ts", lambda: int(clock["now"].timestamp()))
    monkeypatch.setattr(config, "DATA_PULL_REQUEST_PAUSE_SECONDS", 0)
    # A real one would slow the whole test process down, for good
    monkeypatch.setattr(os, "nice", lambda more: 0)
    client = _Kalshi(_markets(), clock)
    client.clock = clock
    monkeypatch.setattr(historical, "build_prod_live_client", lambda: client)
    return client


def _pull(*flags):
    return data_pull.main(["--ignore-setting", *flags])


def _day_file(day):
    return historical._day_store_path("live_days", _day_lo(day))


def _open_file(day):
    return historical._day_store_path("open_day", _day_lo(day))


class TestWhatAPullSaves:
    """Finished days are saved once, whole; today's file is topped up; the
    files of days that are over, and old temporary files, are removed."""

    def test_it_saves_three_finished_days_and_today_so_far(self, kalshi, caplog):
        with caplog.at_level(logging.INFO):
            assert _pull() == 0
        for day in ("2026-06-07", "2026-06-08", "2026-06-09"):
            assert [m["ticker"] for m in _read_slice_file(_day_file(day))] == [
                f"D{day[-2:]}H{hour:02d}" for hour in range(22, -1, -2)]
        assert not _day_file("2026-06-06").exists()
        assert [m["ticker"] for m in _read_slice_file(_open_file("2026-06-10"))] == [
            "D10H08", "D10H06", "D10H04", "D10H02", "D10H00"]
        assert "newest settled at 2026-06-10 08:15:00 UTC" in caplog.text
        assert "the download began at 2026-06-10 09:30:00 UTC" in caplog.text

    @pytest.mark.parametrize("now, newest", [
        ("2026-06-10T05:59:59", "2026-06-08"), ("2026-06-10T06:00:00", "2026-06-09"),
        ("2026-06-10T00:00:00", "2026-06-08"), ("2026-06-10T23:59:59", "2026-06-09")])
    def test_a_day_is_saved_once_it_ended_six_hours_ago(self, now, newest):
        now_ts = int(datetime.fromisoformat(now + "+00:00").timestamp())
        first = _day_lo(newest)
        assert data_pull._finished_days(now_ts) == [
            first, first - 86400, first - 2 * 86400]

    def test_a_saved_day_is_not_downloaded_or_written_again(self, kalshi):
        _pull()
        before = {day: _day_file(day).stat() for day in (
            "2026-06-07", "2026-06-08", "2026-06-09")}
        kalshi.asked.clear()
        kalshi.clock["now"] = NOW + timedelta(hours=1)
        assert _pull() == 0
        assert [asked[1] for asked in kalshi.asked] == [None]
        assert {day: _day_file(day).stat() for day in before} == before

    def test_a_damaged_saved_day_is_downloaded_again(self, kalshi):
        _pull()
        good = _read_slice_file(_day_file("2026-06-08"))
        _day_file("2026-06-08").write_bytes(b"half a file")
        _pull()
        assert _read_slice_file(_day_file("2026-06-08")) == good

    def test_a_market_listed_after_midnight_is_in_the_day_it_settled(self, kalshi):
        kalshi._all += [_mk_raw_market("LATE", "2026-06-01T00:00:00Z", "2026-06-09T23:58:00Z"),
                        _mk_raw_market("LATER", "2026-06-01T00:00:00Z", "2026-06-10T07:00:00Z")]
        kalshi._listed = {
            "LATE": historical._iso_epoch("2026-06-10T00:06:00Z"),
            # 90 minutes late: missing from today's file until its day is saved
            "LATER": historical._iso_epoch("2026-06-10T08:30:00Z")}
        for when in (datetime(2026, 6, 9, 23, 59, tzinfo=UTC),
                     datetime(2026, 6, 10, 1, 5, tzinfo=UTC),
                     datetime(2026, 6, 10, 8, 20, tzinfo=UTC), NOW):
            kalshi.clock["now"] = when
            assert _pull() == 0
        assert "LATE" in {m["ticker"] for m in _read_slice_file(_day_file("2026-06-09"))}
        today = {m["ticker"] for m in _read_slice_file(_open_file("2026-06-10"))}
        assert "LATER" not in today and "LATE" not in today
        kalshi.clock["now"] = datetime(2026, 6, 11, 6, 5, tzinfo=UTC)
        _pull()
        assert "LATER" in {m["ticker"] for m in _read_slice_file(_day_file("2026-06-10"))}

    def test_a_backtest_uses_what_a_pull_saved_without_downloading_it(self, kalshi):
        _pull()
        kalshi.asked.clear()
        records = historical._fetch_live_phase(
            kalshi, _day_lo("2026-06-07"), int(NOW.timestamp()), use_open_day=True)
        assert [m["ticker"] for m in records] == [
            f"D{day:02d}H{hour:02d}" for day in (10, 9, 8, 7) for hour in range(22, -1, -2)
            if (day, hour) <= (10, 8)]
        historical._close_records(records)
        # Only what settled since the cut was asked for
        assert kalshi.asked == [(int(NOW.timestamp()) - config.DATA_PULL_OVERLAP_SECONDS
                                 - config.DATA_PULL_SEARCH_MARGIN_SECONDS, None)]

    def test_old_files_are_cleared_up(self, kalshi):
        old_day = _open_file("2026-06-09")
        _write_jsonl(old_day, {"kind": "live_open_day"}, [])
        # Named as a pull that was killed while it saved would have named it
        left = old_day.with_name(f".2026-06-09.json.gz.{_ended_process()}.tmp")
        left.write_bytes(b"half a file")
        os.utime(left, (0, 0))
        _pull()
        assert not old_day.exists() and not left.exists()
        assert _open_file("2026-06-10").exists()

    def test_the_candle_folder_is_left_alone(self, kalshi, tmp_path, monkeypatch):
        # It holds over 100,000 files, and a pull writes none there
        monkeypatch.setattr(historical, "_CANDLES_DIR", tmp_path / "candles")
        left = tmp_path / "candles" / f".KXA-1.json.gz.{_ended_process()}.tmp"
        left.parent.mkdir()
        left.write_bytes(b"half a file")
        os.utime(left, (0, 0))
        assert _pull() == 0
        assert left.exists()

    def test_the_day_and_the_through_time_come_from_one_clock_reading(
            self, kalshi, monkeypatch):
        # Midnight passes while the finished days are saved: today's file is
        # for the new day, from a reading taken just before it is downloaded
        kalshi.clock["now"] = datetime(2026, 6, 9, 23, 59, 50, tzinfo=UTC)
        kalshi._all.append(_mk_raw_market("FIRST", "2026-06-01T00:00:00Z",
                                          "2026-06-10T00:00:05Z"))
        real = historical.save_finished_day

        def slow(client, day_lo):
            kalshi.clock["now"] = datetime(2026, 6, 10, 0, 0, 20, tzinfo=UTC)
            return real(client, day_lo)

        monkeypatch.setattr(historical, "save_finished_day", slow)
        assert _pull() == 0
        assert _open_file("2026-06-10").exists() and not _open_file("2026-06-09").exists()


class TestAReplyThatHoldsTooLittle:
    """An empty or short reply from Kalshi is taken for a bad one, not for
    news: the pull fails, what was saved stays, and the next pull asks again."""

    @pytest.fixture
    def evening(self, kalshi):
        """The last pull of 9 June: that day's 12 markets are in its open-day file."""
        kalshi.clock["now"] = datetime(2026, 6, 9, 23, 30, tzinfo=UTC)
        assert _pull() == 0
        assert len(_read_slice_file(_open_file("2026-06-09"))) == 12
        kalshi.clock["now"] = datetime(2026, 6, 10, 6, 5, tzinfo=UTC)
        return kalshi

    def test_todays_file_stays(self, kalshi, caplog):
        kalshi.clock["now"] = datetime(2026, 6, 10, 8, 30, tzinfo=UTC)
        _pull()
        before = _open_file("2026-06-10").read_bytes()
        kalshi.clock["now"], kalshi.cut_to = NOW, 0
        assert _pull() == 1
        assert _open_file("2026-06-10").read_bytes() == before
        assert "holds 0 markets" in caplog.text and "held 5" in caplog.text
        kalshi.cut_to = None
        assert _pull() == 0
        assert len(_read_slice_file(_open_file("2026-06-10"))) == 5

    def test_a_finished_day_is_never_saved_empty(self, kalshi, caplog):
        kalshi.cut_to = 0
        assert _pull() == 1
        assert not list(historical.CACHE_DIR.rglob("*.gz")) and "no market" in caplog.text
        kalshi.cut_to = None
        assert _pull() == 0
        assert len(_read_slice_file(_day_file("2026-06-09"))) == 12

    @pytest.mark.parametrize("gone, saved", [(1, True), (2, False)])
    def test_a_finished_day_is_held_against_its_open_day_file(
            self, evening, caplog, gone, saved):
        # 11 of 12 is over nine tenths (config.DATA_PULL_MIN_KEPT_SHARE), 10 is under
        whole = list(evening._all)
        evening._all = [m for m in whole if m["ticker"] not in ("D09H04", "D09H06")[:gone]]
        assert _pull() == (0 if saved else 1)
        assert _day_file("2026-06-09").exists() is saved
        # The open-day file has done its work once the day is saved
        assert _open_file("2026-06-09").exists() is not saved
        if not saved:
            assert "holds 10 markets" in caplog.text and "held 12" in caplog.text
            evening._all = whole
            assert _pull() == 0
            assert len(_read_slice_file(_day_file("2026-06-09"))) == 12
            assert not _open_file("2026-06-09").exists()

    def test_the_open_day_file_outlasts_a_pull_that_did_not_save_its_day(
            self, evening, monkeypatch):
        # The day comes due while the pull is already saving earlier ones
        evening.clock["now"] = datetime(2026, 6, 10, 5, 59, 50, tzinfo=UTC)
        real = historical.save_finished_day

        def slow(client, day_lo):
            evening.clock["now"] = datetime(2026, 6, 10, 6, 0, 20, tzinfo=UTC)
            return real(client, day_lo)

        monkeypatch.setattr(historical, "save_finished_day", slow)
        assert _pull() == 0
        assert not _day_file("2026-06-09").exists() and _open_file("2026-06-09").exists()
        assert _pull() == 0
        assert _day_file("2026-06-09").exists() and not _open_file("2026-06-09").exists()

    def test_an_open_day_file_that_cannot_be_used_is_no_measure(self, evening):
        _open_file("2026-06-09").write_bytes(b"half a file")
        evening._all = [m for m in evening._all if m["ticker"] not in ("D09H04", "D09H06")]
        assert _pull() == 0
        assert len(_read_slice_file(_day_file("2026-06-09"))) == 10

    def test_markets_of_the_next_day_in_the_file_do_not_count(self, evening, monkeypatch):
        # The Mac sleeps past midnight after a pull read the clock, so the
        # download it started for 9 June also brings markets of the 10th
        evening.clock["now"] = datetime(2026, 6, 9, 23, 45, tzinfo=UTC)
        real = historical.save_open_day

        def asleep(client, now_ts):
            evening.clock["now"] = datetime(2026, 6, 10, 5, 0, tzinfo=UTC)
            return real(client, now_ts)

        with monkeypatch.context() as m:
            m.setattr(historical, "save_open_day", asleep)
            assert _pull() == 0
        assert len(_read_slice_file(_open_file("2026-06-09"))) == 15
        evening.clock["now"] = datetime(2026, 6, 10, 6, 5, tzinfo=UTC)
        assert _pull() == 0
        assert len(_read_slice_file(_day_file("2026-06-09"))) == 12

    def test_a_backtest_uses_a_short_download_of_today_as_it_came(self, kalshi):
        kalshi.clock["now"] = datetime(2026, 6, 10, 8, 30, tzinfo=UTC)
        assert _pull() == 0
        assert len(_read_slice_file(_open_file("2026-06-10"))) == 5
        kalshi.clock["now"], kalshi.cut_to = NOW, 0
        records = historical._fetch_live_phase(
            kalshi, _day_lo("2026-06-10"), int(NOW.timestamp()), use_open_day=True)
        assert list(records) == []
        historical._close_records(records)

    def test_what_a_backtest_saves_for_itself_is_not_held_against_anything(self, evening):
        evening.cut_to = 0
        records = historical._fetch_live_phase(
            evening, _day_lo("2026-06-09"), int(evening.clock["now"].timestamp()),
            use_open_day=True)
        historical._close_records(records)
        assert _read_slice_file(_day_file("2026-06-09")) == []


class TestWhenAPullDoesNothing:
    """Every one of these is a normal ending: exit code 0 and no request."""

    def _nothing_happened(self, kalshi):
        return not kalshi.sent and not historical.CACHE_DIR.joinpath("open_day").exists()

    def test_the_setting_is_off(self, kalshi, monkeypatch, caplog):
        with caplog.at_level(logging.INFO):
            assert data_pull.main([]) == 0
        assert self._nothing_happened(kalshi) and "turned off" in caplog.text
        monkeypatch.setattr(config, "HOURLY_DATA_PULL_ENABLED", True)
        assert data_pull.main([]) == 0
        assert kalshi.sent

    def test_combo_markets_are_on(self, kalshi, monkeypatch, caplog):
        monkeypatch.setattr(historical, "INCLUDE_MVE_MARKETS", True)
        with caplog.at_level(logging.INFO):
            assert _pull() == 0
        assert self._nothing_happened(kalshi) and "combo markets" in caplog.text

    def test_another_pull_is_running(self, kalshi, caplog):
        held = run_lock.acquire_data_pull()
        try:
            with caplog.at_level(logging.INFO):
                assert _pull() == 0
        finally:
            os.close(held)
        assert self._nothing_happened(kalshi) and "Another data pull" in caplog.text
        # ... and the lock is free again after each pull
        assert _pull() == 0 and _pull() == 0
        assert kalshi.sent

    def test_a_live_run_is_going(self, kalshi, caplog):
        held = run_lock.acquire()
        try:
            with caplog.at_level(logging.INFO):
                assert _pull() == 0
        finally:
            os.close(held)
        assert self._nothing_happened(kalshi) and "a live run is going" in caplog.text


class TestStoppingPartway:
    """A pull stops for a live run, at its time limit, or on an error, and
    whatever it had not finished leaves the file from before."""

    def _today(self):
        return _open_file("2026-06-10").read_bytes()

    def test_a_live_run_that_starts_meanwhile_stops_it(self, kalshi, caplog):
        _pull()
        before = self._today()
        kalshi.clock["now"] = NOW + timedelta(hours=1)
        # The top-up takes four requests, one market each
        kalshi._all += [_mk_raw_market(f"N{minute}", "2026-06-01T00:00:00Z",
                                       f"2026-06-10T09:{minute}:00Z") for minute in (35, 45, 55)]
        kalshi.page_size, kalshi.sent = 1, []
        held = []
        real = kalshi._transport

        def transport(*args, **kwargs):
            real(*args, **kwargs)
            if len(kalshi.sent) == 2:
                held.append(run_lock.acquire())

        # The gate wraps whatever the client's transport is when a pull starts
        kalshi.rest_client.request = transport
        try:
            with caplog.at_level(logging.INFO):
                assert _pull() == 0
        finally:
            os.close(held[0])
        assert len(kalshi.sent) == 2 and self._today() == before
        assert "a live run is going" in caplog.text

    def test_the_time_limit_interrupts_a_request_that_hangs(self, kalshi, monkeypatch, caplog):
        _pull()
        before = self._today()
        kalshi.clock["now"] = NOW + timedelta(hours=1)
        monkeypatch.setattr(config, "DATA_PULL_TIME_LIMIT_SECONDS", 0.2)
        kalshi.rest_client.request = lambda *a, **k: time.sleep(20)
        started = time.monotonic()
        with caplog.at_level(logging.INFO):
            assert _pull() == 0
        assert time.monotonic() - started < 10
        assert self._today() == before and "time limit" in caplog.text
        # Nothing is left ticking: no alarm to land on whatever runs next
        assert signal.getitimer(signal.ITIMER_REAL)[0] == 0

    def test_the_gate_stops_it_at_the_limit_even_with_no_alarm(
            self, kalshi, monkeypatch, caplog):
        monkeypatch.setattr(signal, "setitimer", lambda *a: (0, 0))
        now = [1000.0]
        monkeypatch.setattr(data_pull, "_monotonic", lambda: now[0])
        real = kalshi._transport

        def transport(*args, **kwargs):
            real(*args, **kwargs)
            now[0] += config.DATA_PULL_TIME_LIMIT_SECONDS

        kalshi.rest_client.request = transport
        with caplog.at_level(logging.INFO):
            assert _pull() == 0
        assert len(kalshi.sent) == 1 and "time limit" in caplog.text

    @pytest.mark.parametrize("why", ["live run", "limit"])
    def test_a_pull_that_may_not_go_on_at_its_start_does_nothing_at_all(
            self, kalshi, monkeypatch, caplog, why):
        # The first check comes before the pull changes or opens anything
        for owner, name in ((os, "nice"), (data_pull, "keep_mac_awake"),
                            (historical, "remove_old_temporary_files"),
                            (historical, "build_prod_live_client")):
            monkeypatch.setattr(owner, name, lambda *a, name=name, **k: pytest.fail(name))
        held = None
        if why == "limit":
            monkeypatch.setattr(signal, "setitimer", lambda *a: (0, 0))
            monkeypatch.setattr(config, "DATA_PULL_TIME_LIMIT_SECONDS", -1)
        else:
            held = run_lock.acquire()
        try:
            with caplog.at_level(logging.INFO):
                assert _pull() == 0
        finally:
            if held is not None:
                os.close(held)
        assert "stopped early" in caplog.text

    def test_a_finished_pull_leaves_no_alarm_behind(self, kalshi):
        def mine(signum, frame):
            """The handler that was there before the pull."""

        before = signal.signal(signal.SIGALRM, mine)
        try:
            assert _pull() == 0
            assert signal.getitimer(signal.ITIMER_REAL)[0] == 0
            assert signal.getsignal(signal.SIGALRM) is mine
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, before)

    def test_an_error_is_logged_and_exits_1(self, kalshi, monkeypatch, caplog):
        def broken(*args, **kwargs):
            raise RuntimeError("no answer")

        kalshi.rest_client.request = broken
        with caplog.at_level(logging.INFO):
            assert _pull() == 1
        assert "The data pull failed" in caplog.text and "no answer" in caplog.text
        assert not _open_file("2026-06-10").exists()

    def test_a_window_kalshi_does_not_honour_is_an_error(self, kalshi):
        # Its replies could not be told apart from another day's markets
        kalshi.ignore_max = True
        assert _pull() == 1
        assert not _day_file("2026-06-09").exists() and not _open_file("2026-06-10").exists()

    def test_a_pull_killed_while_it_saves_leaves_the_old_file(self, kalshi, tmp_path):
        _pull()
        before = self._today()
        script = textwrap.dedent("""
            import os, signal, sys
            from pathlib import Path
            from kalshi_betting import historical
            historical.CACHE_DIR = Path(sys.argv[1])
            path = historical._day_store_path("open_day", int(sys.argv[2]))
            with historical._DayStreamWriter(path, {"kind": "live_open_day"}) as writer:
                writer.write_record({"ticker": "HALF"})
                os.kill(os.getpid(), signal.SIGKILL)
        """)
        done = subprocess.run([sys.executable, "-c", script, str(historical.CACHE_DIR),
                               str(_day_lo("2026-06-10"))], timeout=60)
        assert done.returncode == -signal.SIGKILL
        assert self._today() == before
        [left] = [p for p in _open_file("2026-06-10").parent.iterdir()
                  if p.name.startswith(".")]
        # The half-written file goes once it is a day old
        os.utime(left, (0, 0))
        _pull()
        assert not left.exists()


class TestTheGate:
    """Every request goes through one function that can only read, waits
    between requests, and stops the pull for a live run or at its limit."""

    @staticmethod
    def _gated(deadline_in=60.0, answer=None):
        sent = []

        def request(method, url, **kwargs):
            sent.append((time.monotonic(), method, url, kwargs))
            return answer() if answer else "a reply"

        client = SimpleNamespace(rest_client=SimpleNamespace(request=request))
        data_pull._gate(client, time.monotonic() + deadline_in)
        return client.rest_client.request, sent

    @pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH", "HEAD", "get"])
    def test_anything_but_a_get_is_refused_unsent(self, method):
        request, sent = self._gated()
        with pytest.raises(RuntimeError, match="only reads"):
            request(method, "https://kalshi.invalid/portfolio/orders", body={"count": 1})
        assert sent == []

    def test_a_get_goes_through_with_the_pulls_own_timeout(self):
        request, sent = self._gated()
        assert request("GET", "u", headers={"a": "b"}, _request_timeout=(300, 300)) == "a reply"
        [(_when, method, url, kwargs)] = sent
        assert (method, url, kwargs["headers"]) == ("GET", "u", {"a": "b"})
        assert kwargs["_request_timeout"] == config.DATA_PULL_REQUEST_TIMEOUT_SECONDS

    def test_requests_are_spaced(self, monkeypatch):
        monkeypatch.setattr(config, "DATA_PULL_REQUEST_PAUSE_SECONDS", 0.05)
        request, sent = self._gated()
        for _ in range(4):
            request("GET", "u")
        times = [when for when, *_ in sent]
        assert all(b - a >= 0.05 for a, b in zip(times, times[1:]))

    def test_it_pauses_after_a_request_that_failed_too(self, monkeypatch):
        def fails():
            raise ConnectionError("reset")

        monkeypatch.setattr(config, "DATA_PULL_REQUEST_PAUSE_SECONDS", 30)
        pauses = []
        monkeypatch.setattr(data_pull.time, "sleep", pauses.append)
        request, sent = self._gated(answer=fails)
        for _ in range(3):
            with pytest.raises(ConnectionError):
                request("GET", "u")
        assert len(sent) == 3
        assert len(pauses) == 2 and all(29 < pause <= 30 for pause in pauses)

    def test_a_live_run_that_starts_during_the_pause_stops_the_next_request(self, monkeypatch):
        monkeypatch.setattr(config, "DATA_PULL_REQUEST_PAUSE_SECONDS", 30)
        held = []
        monkeypatch.setattr(data_pull.time, "sleep", lambda s: held.append(run_lock.acquire()))
        request, sent = self._gated()
        try:
            request("GET", "u")
            with pytest.raises(data_pull._StopPull, match="a live run is going"):
                request("GET", "u")
        finally:
            for fd in held:
                os.close(fd)
        assert len(sent) == 1 and len(held) == 1

    @pytest.mark.parametrize("why", ["live run", "limit"])
    def test_it_stops_between_retries(self, monkeypatch, why):
        # A failed request is tried again up to five times: each try asks first
        monkeypatch.setattr(_http.time, "sleep", lambda s: None)
        monkeypatch.setattr(config, "DATA_PULL_REQUEST_PAUSE_SECONDS", 0)
        now = [time.monotonic()]
        monkeypatch.setattr(data_pull, "_monotonic", lambda: now[0])
        held = []

        def fails():
            if why == "limit":
                now[0] += 1000
            else:
                held.append(run_lock.acquire())
            raise ConnectionError("reset")

        request, sent = self._gated(answer=fails)
        try:
            with pytest.raises(data_pull._StopPull):
                _http.api_call_with_retry(lambda: request("GET", "u"))
        finally:
            for fd in held:
                os.close(fd)
        assert len(sent) == 1

    def test_the_stop_is_not_an_exception_a_retry_or_a_fallback_catches(self):
        assert issubclass(data_pull._StopPull, BaseException)
        assert not issubclass(data_pull._StopPull, Exception)


class TestItCannotTradeOrGetInTheWay:
    """What the program loads, and how it runs."""

    def test_no_trading_code_is_loaded_and_importing_does_nothing(self, tmp_path):
        script = textwrap.dedent("""
            import logging, signal, sys
            from kalshi_betting import data_pull
            print(sorted(m.split(".")[1] for m in sys.modules if m.startswith("kalshi_betting.")))
            assert not logging.getLogger().handlers
            assert signal.getitimer(signal.ITIMER_REAL)[0] == 0
        """)
        done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True,
                              cwd=config.PROJECT_ROOT, timeout=120)
        assert done.returncode == 0, done.stderr
        loaded = set(eval(done.stdout))
        assert "historical" in loaded
        assert not loaded & {"trader", "seller", "strategy", "main", "backtester", "backtest",
                             "scheduler", "defaults_server", "live_dashboard", "v2_probe"}

    def test_it_lowers_its_priority_keeps_the_mac_awake_and_says_what_it_used(
            self, kalshi, monkeypatch, caplog):
        niced, awake = [], []
        monkeypatch.setattr(os, "nice", niced.append)
        monkeypatch.setattr(data_pull, "keep_mac_awake", lambda: awake.append(1))
        with caplog.at_level(logging.INFO):
            assert _pull() == 0
        assert niced == [config.DATA_PULL_NICENESS] and awake == [1]
        assert "Peak RSS the data pull" in caplog.text

    def test_run_as_a_program_it_writes_only_to_its_log(self, tmp_path):
        script = textwrap.dedent("""
            import sys
            from pathlib import Path
            from kalshi_betting import config, data_pull
            config.DATA_PULL_LOG_FILE = Path(sys.argv[1])
            config.HOURLY_DATA_PULL_ENABLED = False
            sys.exit(data_pull.main([]))
        """)
        log = tmp_path / "pull.log"
        done = subprocess.run([sys.executable, "-c", script, str(log)], capture_output=True,
                              text=True, cwd=config.PROJECT_ROOT, timeout=120)
        assert (done.returncode, done.stdout, done.stderr) == (0, "", "")
        assert "INFO     Data pulls are turned off" in log.read_text()

    def test_run_as_the_scheduler_runs_it_a_lock_that_cannot_be_made_is_exit_1(self, tmp_path):
        # The scheduler sees only the program's exit code. The lock's folder
        # cannot be made, on any system and for any user: a file has its name
        script = textwrap.dedent("""
            import runpy, sys
            from pathlib import Path
            from kalshi_betting import config, historical
            here = Path(sys.argv.pop(1))
            config.HOURLY_DATA_PULL_ENABLED = True
            config.DATA_PULL_LOG_FILE = here / "pull.log"
            config.DATA_PULL_LOCK_FILE = here / "a file" / ".data_pull.lock"
            config.LIVE_RUN_LOCK_FILE = here / "live_run.lock"
            historical.CACHE_DIR = here / "cache"
            def no_client():
                raise AssertionError("asked for a client")
            historical.build_prod_live_client = no_client
            runpy.run_module("kalshi_betting.data_pull", run_name="__main__")
        """)
        (tmp_path / "a file").write_text("")
        done = subprocess.run([sys.executable, "-c", script, str(tmp_path)],
                              capture_output=True, text=True, cwd=config.PROJECT_ROOT, timeout=120)
        assert (done.returncode, done.stdout, done.stderr) == (1, "", "")
        assert "its lock could not be taken" in (tmp_path / "pull.log").read_text()
        assert sorted(p.name for p in tmp_path.iterdir()) == ["a file", "pull.log"]

    def test_a_priority_that_cannot_be_lowered_does_not_stop_it(
            self, kalshi, monkeypatch, caplog):
        def refused(more):
            raise PermissionError("not permitted")

        monkeypatch.setattr(os, "nice", refused)
        assert _pull() == 0
        assert kalshi.sent and "priority" in caplog.text

    def test_a_pull_that_does_nothing_starts_nothing(self, kalshi, monkeypatch):
        monkeypatch.setattr(os, "nice", lambda n: pytest.fail("changed its priority"))
        monkeypatch.setattr(data_pull, "keep_mac_awake", lambda: pytest.fail("caffeinate"))
        assert data_pull.main([]) == 0

    def test_a_last_resort_ends_it_if_nothing_else_does(self, kalshi, monkeypatch):
        calls = []
        monkeypatch.setattr(data_pull.faulthandler, "dump_traceback_later",
                            lambda seconds, **kw: calls.append((seconds, kw)))
        monkeypatch.setattr(data_pull.faulthandler, "cancel_dump_traceback_later",
                            lambda: calls.append("cancelled"))
        assert _pull() == 0
        assert calls == [(config.DATA_PULL_TIME_LIMIT_SECONDS + 30, {"exit": True}), "cancelled"]

    def test_its_lock_is_inside_the_project_folder(self):
        # Each checkout has its own cache, so its own lock (the live run's and
        # the scheduler's are shared by all of them)
        source = (config.PROJECT_ROOT / "kalshi_betting" / "config.py").read_text()
        assert 'DATA_PULL_LOCK_FILE = PROJECT_ROOT / "backtest_cache" / ".data_pull.lock"' in source
