"""
File: test_step_log.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Tests two small helpers of a backtest run: keep_awake.py, which keeps
    the Mac awake while it runs, and step_log.py, which logs what each step
    cost.

Dependencies:
    Imports config, keep_awake and step_log from kalshi_betting, with pytest.

Notes:
    No test starts a process: conftest.py replaces keep_awake's Popen for
    every test, and the ones here put a mock there.
"""
import logging
import os
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from kalshi_betting import config, keep_awake, step_log


class TestKeepMacAwake:
    """The command a backtest starts so the Mac does not sleep while it runs."""

    def test_it_starts_caffeinate_for_this_process(self, monkeypatch, caplog):
        popen = MagicMock(return_value=SimpleNamespace(pid=4321))
        monkeypatch.setattr(keep_awake, "Popen", popen)
        with caplog.at_level(logging.INFO):
            assert keep_awake.keep_mac_awake() is popen.return_value
        (command,), options = popen.call_args
        assert command == ["/usr/bin/caffeinate", "-ims", "-w", str(os.getpid())]
        # Out of the terminal's reach, so a Ctrl-C ends the backtest first
        assert options["start_new_session"] is True
        assert [r.levelno for r in caplog.records] == [logging.INFO]

    def test_a_command_that_cannot_start_is_one_warning(self, monkeypatch, caplog):
        monkeypatch.setattr(keep_awake, "Popen", MagicMock(side_effect=FileNotFoundError("no")))
        with caplog.at_level(logging.INFO):
            assert keep_awake.keep_mac_awake() is None
        assert [r.levelno for r in caplog.records] == [logging.WARNING]


class TestLogStep:
    """One line per step: its time, the peak memory and the free disk space."""

    @staticmethod
    def _figures(monkeypatch, *, seconds, peak, free):
        """
        Fix the three figures a step's line reports.

        Args:
            monkeypatch (pytest.MonkeyPatch): Restores the real readers.
            seconds (float): How long the step takes.
            peak (float | None): The peak memory in MiB, or None (unreadable).
            free (float | None): The free disk in GB, or None (unreadable).
        """
        ticks = iter([100.0, 100.0 + seconds])
        monkeypatch.setattr(step_log, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
        monkeypatch.setattr(step_log, "peak_rss_mib", lambda: peak)
        monkeypatch.setattr(step_log, "free_disk_gb", lambda: free)

    def test_a_step_that_ends(self, monkeypatch, caplog):
        self._figures(monkeypatch, seconds=3900, peak=3000.4, free=240.2)
        with caplog.at_level(logging.INFO), step_log.log_step("the size caps"):
            pass
        assert caplog.messages == ["Step: the size caps took 1 h 5 min; peak memory so far "
                                   "3000 MiB; 240 GB of disk free"]

    def test_a_step_that_raises_is_logged_and_its_error_goes_on(self, monkeypatch, caplog):
        self._figures(monkeypatch, seconds=2, peak=None, free=None)
        with caplog.at_level(logging.INFO), pytest.raises(KeyError), step_log.log_step("Sell"):
            raise KeyError("x")
        # A figure that could not be read is left out
        assert caplog.messages == ["Step: Sell stopped after 2.0 s"]

    @pytest.mark.parametrize(("seconds", "text"), [
        (0, "0.0 s"), (59.94, "59.9 s"), (60, "1 min 0 s"), (3599.9, "59 min 59 s"),
        (3600, "1 h 0 min"), (205200, "57 h 0 min")])
    def test_the_time_reads_in_its_two_largest_units(self, seconds, text):
        assert step_log.duration_text(seconds) == text

    def test_a_disk_that_cannot_be_read_gives_none(self, monkeypatch, tmp_path):
        monkeypatch.setattr(config, "PROJECT_ROOT", tmp_path / "missing")
        assert step_log.free_disk_gb() is None

    @pytest.mark.parametrize(("free", "level"), [
        (None, logging.INFO), (config.BACKTEST_MIN_FREE_DISK_GB - 1, logging.WARNING),
        (config.BACKTEST_MIN_FREE_DISK_GB, logging.INFO)])
    def test_too_little_disk_is_a_warning(self, monkeypatch, caplog, free, level):
        monkeypatch.setattr(step_log, "free_disk_gb", lambda: free)
        with caplog.at_level(logging.INFO):
            step_log.log_free_disk()
        assert [r.levelno for r in caplog.records] == [level]
