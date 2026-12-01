"""
File: test_memory_use.py
Author: Zachary Hoffman
Last edited by: Zachary Hoffman

Purpose:
    Tests for memory_use.py, the one definition of the "Peak RSS" memory
    lines that live runs and the backtest log: the peak is converted to MiB
    the same way on macOS (which reports bytes) and Linux (which reports
    kilobytes); a missing resource module (Windows) or a failed read gives
    None and one "not available" line per process, never an error; the line
    is a WARNING at or above the warning level and INFO otherwise; every
    line is plain ASCII; and the module imports only the standard library.

Dependencies:
    Imports kalshi_betting.memory_use. Offline: the operating system's
    reading is replaced where a test needs a fixed value.

Notes:
    Each test resets the module's "not available already logged" flag, so
    the once-per-process rule is checked from a clean start.
"""
import ast
import logging
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from kalshi_betting import memory_use
from kalshi_betting.memory_use import log_peak_rss, peak_rss_mib

# The one line logged, once per process, when the peak cannot be read
_UNAVAILABLE = ("Memory use is not logged: this system does not report a peak "
                "resident set size")


@pytest.fixture(autouse=True)
def _fresh_unavailable_flag(monkeypatch):
    """
    Start every test with the "not available" line not yet logged.

    Args:
        monkeypatch (pytest.MonkeyPatch): Restores the flag after the test.

    Returns:
        None
    """
    monkeypatch.setattr(memory_use, "_UNAVAILABLE_LOGGED", False)


def _fake_resource(ru_maxrss):
    """
    Build a stand-in for the resource module that reports one fixed peak.

    Args:
        ru_maxrss (object): What getrusage(...).ru_maxrss should be.

    Returns:
        SimpleNamespace: An object with RUSAGE_SELF and getrusage.
    """
    return SimpleNamespace(RUSAGE_SELF=0,
                           getrusage=lambda _who: SimpleNamespace(ru_maxrss=ru_maxrss))


def _rss_records(caplog) -> list:
    """
    Return the captured log records that are memory lines.

    Args:
        caplog (pytest.LogCaptureFixture): The captured log.

    Returns:
        list[logging.LogRecord]: The records whose text starts with "Peak RSS".
    """
    return [r for r in caplog.records if r.getMessage().startswith("Peak RSS")]


class TestPeakRssMib:
    def test_reports_a_positive_mib_value(self, caplog):
        with caplog.at_level("INFO"):
            log_peak_rss("before grouping")
        records = _rss_records(caplog)
        assert len(records) == 1
        label, mib, suffix = records[0].args
        assert label == "before grouping"
        assert mib > 0
        assert suffix == ""
        assert records[0].getMessage().startswith("Peak RSS before grouping: ")

    @pytest.mark.parametrize(
        ("platform", "ru_maxrss", "expected_mib"),
        [
            # macOS reports ru_maxrss in BYTES ...
            ("darwin", 6 * 1024 * 1024 * 1024, 6144.0),
            # ... and Linux (AWS Lambda too) in KILOBYTES. Same peak, same figure.
            ("linux", 6 * 1024 * 1024, 6144.0),
        ],
    )
    def test_units_are_normalized_per_platform(
        self, monkeypatch, caplog, platform, ru_maxrss, expected_mib,
    ):
        monkeypatch.setattr(memory_use, "sys", SimpleNamespace(platform=platform))
        monkeypatch.setattr(memory_use, "resource", _fake_resource(ru_maxrss))
        assert peak_rss_mib() == pytest.approx(expected_mib)
        with caplog.at_level("INFO"):
            assert log_peak_rss("after pair extraction") == pytest.approx(expected_mib)
        assert _rss_records(caplog)[0].args[1] == pytest.approx(expected_mib)

    @pytest.mark.parametrize("value", [0, -5, None, "12", True])
    def test_a_value_that_is_not_a_positive_number_reads_as_none(self, monkeypatch, value):
        monkeypatch.setattr(memory_use, "resource", _fake_resource(value))
        assert peak_rss_mib() is None


class TestFailSoft:
    def test_no_resource_module_logs_one_line_per_process_and_never_raises(
        self, monkeypatch, caplog,
    ):
        # Windows has no resource module
        monkeypatch.setattr(memory_use, "resource", None)
        with caplog.at_level("INFO"):
            assert log_peak_rss("after the market fetch", "10 markets kept") is None
            assert log_peak_rss("at the end of the run", "exit 0", warn_mib=1) is None
        messages = [r.getMessage() for r in caplog.records]
        assert messages == [_UNAVAILABLE]

    def test_a_failed_read_gives_none_and_never_raises(self, monkeypatch, caplog):
        def broken(_who):
            """
            Fail the way a broken system call would.

            Args:
                _who (int): Which process to read (ignored).

            Raises:
                OSError: Always.
            """
            raise OSError("getrusage failed")

        monkeypatch.setattr(memory_use, "resource",
                            SimpleNamespace(RUSAGE_SELF=0, getrusage=broken))
        assert peak_rss_mib() is None
        with caplog.at_level("INFO"):
            assert log_peak_rss("after pair finding") is None
        # Only the one "not available" line, which never starts with "Peak RSS",
        # so code that picks memory lines by that start never mistakes it for one
        assert [r.getMessage() for r in caplog.records] == [_UNAVAILABLE]
        assert not _rss_records(caplog)

    def test_a_failing_log_call_never_raises(self, monkeypatch):
        monkeypatch.setattr(memory_use, "resource", _fake_resource(2048))
        monkeypatch.setattr(memory_use.logging, "info",
                            lambda *a, **k: (_ for _ in ()).throw(RuntimeError("log broke")))
        assert log_peak_rss("after pair finding") is None


class TestWarningLevel:
    @pytest.fixture(autouse=True)
    def _two_gib_on_linux(self, monkeypatch):
        """
        Report a 2048 MiB peak, in Linux's kilobytes.

        Args:
            monkeypatch (pytest.MonkeyPatch): Swaps the platform and resource module.

        Returns:
            None
        """
        monkeypatch.setattr(memory_use, "sys", SimpleNamespace(platform="linux"))
        monkeypatch.setattr(memory_use, "resource", _fake_resource(2048 * 1024))

    @pytest.mark.parametrize("warn_mib", [1024, 2048])
    def test_at_or_above_the_level_is_a_warning_naming_it(self, caplog, warn_mib):
        with caplog.at_level("INFO"):
            log_peak_rss("at the end of the run", "exit 0", warn_mib=warn_mib)
        (record,) = _rss_records(caplog)
        assert record.levelno == logging.WARNING
        assert record.getMessage() == (
            f"Peak RSS at the end of the run: 2048 MiB (exit 0), at or above the "
            f"{warn_mib} MiB warning level: a machine with little memory may stop a run")

    @pytest.mark.parametrize("warn_mib", [None, 4096])
    def test_below_the_level_or_with_none_is_info(self, caplog, warn_mib):
        with caplog.at_level("INFO"):
            log_peak_rss("at the end of the run", "exit 0", warn_mib=warn_mib)
        (record,) = _rss_records(caplog)
        assert record.levelno == logging.INFO
        assert record.getMessage() == "Peak RSS at the end of the run: 2048 MiB (exit 0)"


class TestAscii:
    def test_every_line_is_ascii(self, monkeypatch, caplog):
        # The scheduler decodes the run's output strictly, so the lines stay ASCII
        with caplog.at_level("INFO"):
            log_peak_rss("after the market fetch", "12 markets kept", warn_mib=0)
            monkeypatch.setattr(memory_use, "resource", None)
            log_peak_rss("at the end of the run")
        messages = [r.getMessage() for r in caplog.records]
        assert len(messages) == 2
        assert all(m.isascii() for m in messages)


class TestIsolation:
    def test_it_imports_only_the_standard_library(self):
        # Live modules import it, so it must never pull in the backtest
        tree = ast.parse(Path(memory_use.__file__).read_text(encoding="utf-8"))
        stdlib = set(sys.stdlib_module_names)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name.split(".")[0] for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                assert node.level == 0, "relative import"
                names = [(node.module or "").split(".")[0]]
            else:
                continue
            assert all(name in stdlib for name in names), names
