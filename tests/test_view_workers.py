"""
File: test_view_workers.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Tests that the results page is the same, byte for byte, whether its
    Rebalance, "Skip if closing within" and Sell menus, and its results at
    the other weightings, are simulated in the main process or in worker
    processes, and that a simulation or a worker that fails costs the same
    views either way. Also that a build that
    stopped is taken up again and ends in the same page.

Dependencies:
    dashboard.py, parallel.py, resume.py and backtester.py; the trades that settle,
    are added to and are trimmed come from tests/test_backtester.py.

Notes:
    A worker process imports the program afresh, so a test cannot patch what
    runs in it. The failing runs are therefore part of the data: the _Bad*
    classes below are the backtester's own families with one method that
    fails, which a worker loads from its file like any other.
"""
import contextlib
import dataclasses
import logging
import multiprocessing
import os
from pathlib import Path

import pytest

from kalshi_betting import backtester, config, dashboard, parallel, resume
from kalshi_betting.backtester import BacktestSweep

from . import dashboard_chunks_golden as golden
from . import test_backtester as _tb

_FIXTURE = _tb.TestMaturityGrid
_START, _END = _FIXTURE._START, _FIXTURE._END
_BANDS = ((0.0, 0.9), _FIXTURE._BAND)
_KS = (0.5, 0.75)
_CAPS = (0.05, 0.10, 0.20, 1.0)
_MOVES = (0.05, 0.15)
_WAITS = (1, 3)
_WEIGHTINGS = (config.WEIGHTING_EQUAL_RISK, config.WEIGHTING_MAX_SHARPE)
# What the log calls the one job that simulates the closing choices and the weightings
_CHOICES_JOB = '"Skip if closing within" and weighting'
_WAY = "WORKER_TEST_WAY"


def _fail(way: str) -> None:
    """
    Fail as a test asks: raise, end the process, or run out of disk.

    Args:
        way (str): "raise", "crash", "disk", or "once:<file>" to end the
            process only while that file does not exist.
    """
    if way == "raise":
        raise RuntimeError("this simulation fails")
    if way == "disk":
        raise dashboard._ChunkParkError(OSError(28, "No space left on device"))
    if way.startswith("once:"):
        met = Path(way.removeprefix("once:"))
        if met.exists():
            return
        met.touch()
    os._exit(3)


@dataclasses.dataclass(frozen=True)
class _BadRebalance(backtester.RebalanceSweep):
    """The Rebalance family with one view that fails at the second band, or at every band."""
    bad: str = ""
    way: str = "raise"
    everywhere: bool = False

    def _maybe(self, step: str, band) -> None:
        """Fail when it is this step's turn."""
        if step == self.bad and (self.everywhere or band == _BANDS[1]):
            _fail(self.way)

    def sweep(self, **kw):
        """The family's sweep, whose cells fail for the "rebalance" step."""
        real = super().sweep(**kw)
        if self.bad != "rebalance":
            return real
        return _BadCells(real, self)

    def move_grid(self, band, k, **kw):
        """Every minimum price movement of one cell, or the failure."""
        self._maybe("move", band)
        return super().move_grid(band, k, **kw)

    def maturity_grid(self, band, k, **kw):
        """Every "Rebalance until" choice of one cell, or the failure."""
        self._maybe("maturity", band)
        return super().maturity_grid(band, k, **kw)

    def wait_grid(self, band, k, **kw):
        """Every other wait of one cell, or the failure, once some were read."""
        for number, step in enumerate(super().wait_grid(band, k, **kw)):
            if number == 1:
                self._maybe("wait", band)
            yield step


class _BadCells:
    """A size-cap sweep whose cells fail as its family says."""

    def __init__(self, real, family) -> None:
        """Keep the real sweep and the family that says when to fail."""
        self.real, self.family = real, family

    def cell(self, band, k):
        """The real cell, or the failure."""
        self.family._maybe("rebalance", band)
        return self.real.cell(band, k)


@dataclasses.dataclass(frozen=True)
class _BadClose(backtester.CloseSweep):
    """The "Skip if closing within" family with one choice that fails."""
    bad: int = -1
    way: str = "raise"

    def sweep(self, days, **kw):
        """The choice's sweep, whose cells fail for the bad choice."""
        real = super().sweep(days, **kw)
        return _BadChoice(real, self.way) if days == self.bad else real


class _BadChoice:
    """A size-cap sweep whose every cell fails."""

    def __init__(self, real, way: str) -> None:
        """Keep the real sweep, for its events, and how to fail."""
        self.real, self.way = real, way

    def entry_events(self):
        """The real sweep's events."""
        return self.real.entry_events()

    def cell(self, band, k):
        """The failure."""
        _fail(self.way)
        return self.real.cell(band, k)


@dataclasses.dataclass(frozen=True)
class _BadWeight(backtester.WeightSweep):
    """The other weightings' family with one weighting that fails."""
    bad: str = ""
    way: str = "raise"

    def sweep(self, weighting, **kw):
        """The weighting's sweep, whose cells fail for the bad weighting."""
        real = super().sweep(weighting, **kw)
        return _BadChoice(real, self.way) if weighting == self.bad else real


@dataclasses.dataclass(frozen=True)
class _BadSell(backtester.SellSweep):
    """The Sell family with one k of one band that fails."""
    way: str = "raise"

    def sold_grid(self, band, k, **kw):
        """Every sell level of one cell, or the failure."""
        if (band, k) == (_BANDS[1], _KS[1]):
            _fail(self.way)
        return super().sold_grid(band, k, **kw)


class _EndsItsReader:
    """A value that ends the process that loads it from a file."""

    def __reduce__(self):
        """What loading it runs."""
        return os._exit, (3,)


def _sweep(rebalance: dict | None = None, close: dict | None = None,
           sell: dict | None = None, weight: dict | None = None, *,
           contest: str | None = None) -> BacktestSweep:
    """
    A run with every family over two bands, two ks and both Tier floors settings.

    Args:
        rebalance (dict | None): Makes the Rebalance family a _BadRebalance
            with these fields.
        close (dict | None): The same for _BadClose.
        sell (dict | None): The same for _BadSell.
        weight (dict | None): The same for _BadWeight.
        contest (str | None): Keyword-only. Adds to every band two pairs of
            one ladder that the rankings order differently
            (test_backtester._rank_contest), and ranks every simulation by
            this one of config.RANK_BY_CHOICES. None (default) adds none and
            names no ranking.

    Returns:
        BacktestSweep: The run.
    """
    # Trades that "Rebalance until" changes in one band, and trades a shorter
    # wait after a trade changes in the other, under each Tier floors setting
    waits = _tb.TestWaitGrid
    entries = {_BANDS[0]: waits._rise(), _BANDS[1]: _FIXTURE._trim_entries()}
    off_entries = {_BANDS[0]: waits._dip(), _BANDS[1]: _FIXTURE._add_on_entries()}
    named = {} if contest is None else {"rank_by": contest}
    if contest is not None:
        monday = next(iter(entries[_BANDS[0]]))["entry"]["entry_date"]
        for by_band in (entries, off_entries):
            for band in _BANDS:
                by_band[band] = [*by_band[band], *_tb._rank_contest(monday)]
    days = {(band, k, "all"): _END for band in _BANDS for k in _KS}

    def points(by_band: dict, tier_floors: bool) -> dict:
        """The run's own point at every band and k."""
        return {(band, k): backtester._simulate_at_discount(
                    by_band[band], _START, 10_000.0, k=k, spread_band=band, size_cap=0.20,
                    quiet=True, end_date=_END, tier_floors=tier_floors, **named)
                for band in _BANDS for k in _KS}

    plain, tier_off = points(entries, True), points(off_entries, False)
    primary = plain[_BANDS[1], 0.75]
    axes = {"caps": _CAPS, "primary_cap": 0.20, "bands": _BANDS, "ks": _KS,
            "primary_k": 0.75, "start_date": _START, "initial_balance": 10_000.0}
    axes |= named
    lazy = {**axes, "split_date": None, "checks": False}
    both = {**axes, "off_bands": _BANDS, "end_dates": days, "off_end_dates": days}
    by_band = {"entries_by_band": entries, "off_entries_by_band": off_entries}
    # Each choice lets in fewer of the band's entries than the one before
    kept = {0: {band: list(rows) for band, rows in entries.items()},
            7: {band: list(rows)[:1] for band, rows in entries.items()}}
    off_kept = {0: {band: list(rows) for band, rows in off_entries.items()},
                7: {band: list(rows)[:1] for band, rows in off_entries.items()}}
    calibrations = dict.fromkeys(_BANDS)
    return BacktestSweep(
        primary=primary, points=[primary], calibration=None, scenarios=list(plain.values()),
        calibrations_by_band=calibrations, same_event_ladders=True,
        tier_off_scenarios=list(tier_off.values()),
        tier_off_calibrations_by_band=calibrations,
        cap_sweep=backtester.CapSweep(
            **lazy, entries_by_band=entries,
            eager={(band, k, "all"): point for (band, k), point in plain.items()}),
        tier_off_cap_sweep=backtester.CapSweep(
            **lazy, entries_by_band=off_entries, tier_floors=False,
            eager={(band, k, "all"): point for (band, k), point in tier_off.items()}),
        rebalance_sweep=(backtester.RebalanceSweep if rebalance is None else _BadRebalance)(
            **both, **by_band, min_moves=_MOVES, maturity_days=(1, 7), wait_days=_WAITS,
            **(rebalance or {})),
        close_sweep=(backtester.CloseSweep if close is None else _BadClose)(
            **both, days=(0, 7), own_days=3, entries_by_days=kept,
            off_entries_by_days=off_kept, **(close or {})),
        weight_sweep=(backtester.WeightSweep if weight is None else _BadWeight)(
            **both, **by_band, weightings=_WEIGHTINGS,
            own_weighting=config.WEIGHTING_KELLY, **(weight or {})),
        sell_sweep=(backtester.SellSweep if sell is None else _BadSell)(
            **both, **by_band, levels=(0.05, 0.5), min_days=(1, 14), **(sell or {})))


def _page(folder: Path, sweep: BacktestSweep, workers: int) -> dict:
    """
    Build a whole page and say what it wrote, byte for byte.

    Args:
        folder (Path): Where to build it; made here.
        sweep (BacktestSweep): The run.
        workers (int): generate_dashboard's workers.

    Returns:
        dict: dashboard_chunks_golden.digest's answer.
    """
    return golden.digest(_build(folder, sweep, workers))


def _build(folder: Path, sweep: BacktestSweep, workers: int, kept=None) -> Path:
    """
    Build a whole page offline, under names that do not depend on the time.

    Args:
        folder (Path): As _page.
        sweep (BacktestSweep): As _page.
        workers (int): As _page.
        kept (KeptWork | None): generate_dashboard's kept.

    Returns:
        Path: The page.
    """
    folder.mkdir(exist_ok=True)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(backtester, "datetime", golden._CapturedClock)
        mp.setattr(dashboard, "PROJECT_ROOT", folder)
        mp.setattr(dashboard.yf, "download", golden._offline)
        made = dashboard._new_build_folder
        mp.setattr(dashboard, "_new_build_folder",
                   lambda page: (new := made(page)).rename(new.with_name(golden.BUILD_NAME)))
        return dashboard.generate_dashboard(
            sweep.primary.trades, sweep.primary.equity_df, _START, 10_000.0, sweep=sweep,
            workers=workers, period_end=golden.PERIOD_END, kept=kept)


@pytest.fixture(autouse=True)
def _quick(monkeypatch):
    """Look at the workers often, so no test waits on a full second."""
    monkeypatch.setattr(config, "WORKER_POLL_SECONDS", 0.05)


@pytest.fixture(scope="module")
def plain(tmp_path_factory) -> dict:
    """What the page of a run where nothing fails is, built in the main process alone."""
    return _page(tmp_path_factory.mktemp("plain") / "page", _sweep(), 1)


def _choice_grids(folder: Path, sweep: BacktestSweep, workers: int, kept=None) -> tuple:
    """
    Build a whole page and say what its grids of the walk's last choices hold.

    Args:
        folder (Path): As _build.
        sweep (BacktestSweep): As _build.
        workers (int): As _build.
        kept (KeptWork | None): As _build.

    Returns:
        tuple: The chunk ids of the other "Skip if closing within" choices,
            then of the other weightings, each with the tier floors on, then
            off; and the page's digest (dashboard_chunks_golden.digest).
    """
    found = []
    real = dashboard._build_filter_grid

    def kept_grids(*args, **kwargs):
        """_build_filter_grid, noting the grids it made."""
        walked, chunks, kd = real(*args, **kwargs)
        found.append((chunks.close_grids(), chunks.close_off_grids(),
                      chunks.weight_grids(), chunks.weight_off_grids()))
        return walked, chunks, kd
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(dashboard, "_build_filter_grid", kept_grids)
        page = _build(folder, sweep, workers, kept)
    (grids,) = found
    return (*grids, golden.digest(page))


def _warnings(caplog) -> list[str]:
    """The WARNINGs that say what a page lost, in order."""
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING
            and "S&P" not in r.getMessage() and "worker process" not in r.getMessage()]


class TestSamePage:
    """The page and its files do not depend on how many workers built them."""

    def test_the_data_makes_every_view_simulate_something_new(self):
        # Without this the comparisons below could pass on empty views
        sweep = _sweep()
        source = dashboard._grid_source(sweep, sweep.primary.trades, sweep.primary.equity_df,
                                        0.75)
        _walked, chunks, _kd = dashboard._build_filter_grid(
            source, sweep.primary.trades, sweep.primary.equity_df, 0.75, _START, 10_000.0, None)
        marks = [chunks._rebalance_mark[0], chunks._move_mark[0], chunks._maturity_mark[0],
                 chunks._wait_mark[0], chunks._close_marks[0][0],
                 *(chunks._close_marks[name][0] for name in _WEIGHTINGS), len(chunks.chunks)]
        assert all(later > earlier for earlier, later in zip(marks, marks[1:], strict=False)), marks
        assert all(point.trades for point in (*sweep.scenarios, *sweep.tier_off_scenarios))

    def test_worker_processes_build_the_same_bytes(self, tmp_path, plain, caplog):
        with caplog.at_level(logging.INFO):
            built = _page(tmp_path / "page", _sweep(), 4)
        assert built == plain and len(built["files"]) > 20
        # In the workers, not in the main process after they failed
        assert "for 4 worker process(es)" in caplog.text
        assert "cannot be used" not in caplog.text
        assert _warnings(caplog) == []
        # One line per finished cell: 2 bands x 2 ks x 2 Tier floors settings
        assert "Dashboard: Rebalance: 8/8 cells done" in caplog.text
        # ... and the same for each of two closing choices and two weightings
        assert f"Dashboard: {_CHOICES_JOB}: 32/32 cells done" in caplog.text
        assert "Dashboard: Sell select: 8/8 cells done" in caplog.text
        assert multiprocessing.active_children() == []

    def test_worker_processes_fill_the_same_grids(self, tmp_path):
        # The page names no weighting's lists, so its bytes alone cannot show
        # one filed at another scenario's place
        one = _choice_grids(tmp_path / "one", _sweep(), 1)
        assert _choice_grids(tmp_path / "two", _sweep(), 2) == one
        _close, _close_off, on, off, _page_digest = one
        assert len(on) == len(off) == 2 and None not in (*on, *off)
        assert on[0] != on[1] and off[0] != off[1] and on != off

    @pytest.mark.parametrize("gone, job, cells", [
        ("close_sweep", "weighting", 16), ("weight_sweep", '"Skip if closing within"', 16)])
    def test_a_run_with_one_of_the_two_kinds_of_choice(self, tmp_path, caplog, gone, job, cells):
        # Each family's cells reach the workers without the other family
        sweep = dataclasses.replace(_sweep(), **{gone: None})
        one = _choice_grids(tmp_path / "one", sweep, 1)
        with caplog.at_level(logging.INFO):
            assert _choice_grids(tmp_path / "two", sweep, 2) == one
        assert f"Dashboard: {job}: {cells}/{cells} cells done" in caplog.text
        assert _warnings(caplog) == []
        close, _close_off, weight, _weight_off, _page_digest = one
        assert (close == []) is (gone == "close_sweep")
        assert (weight == []) is (gone == "weight_sweep")

    @pytest.mark.parametrize("workers", [1, 2])
    def test_a_run_without_the_family_builds_the_same_page(self, tmp_path, monkeypatch, plain,
                                                           workers):
        # The page of a run saved without the other weightings is the page of
        # a program that never looks for them, byte for byte. (Its Weighting
        # menu is shut with a note, as on the page of a run that carries some
        # the page cannot read, where only the note's words differ.)
        bare = dataclasses.replace(_sweep(), weight_sweep=None)
        built = _page(tmp_path / "bare", bare, workers)
        monkeypatch.setattr(dashboard, "_with_weight", lambda source, _sweep, **_kwargs: source)
        assert _page(tmp_path / "never", bare, 1) == built
        # Not vacuous: with them, more lists are written beside the page
        assert len(plain["files"]) > len(built["files"])

    def test_the_settings_of_the_main_process_reach_the_workers(self, tmp_path, monkeypatch):
        # Read afresh by a worker, each of these would be config's own value
        monkeypatch.setattr(backtester, "REBALANCE_MIN_DAYS_SINCE_TRADE", 0)
        monkeypatch.setattr(backtester, "TAKE_PROFIT_HOLD_DAYS", 1)
        monkeypatch.setattr(config, "CONFIRMED_FEE_MULTIPLIERS", frozenset({1.0}))
        monkeypatch.setattr(config, "EQUAL_RISK_PER_PAIR", 0.10)
        one = _page(tmp_path / "one", _sweep(), 1)
        assert _page(tmp_path / "two", _sweep(), 2) == one

    def test_the_run_s_ranking_reaches_the_workers(self, tmp_path):
        # Two pairs only one of which can be bought, which the rankings order
        # differently: a worker that fell back on the default would draw
        # another page than the main process does
        pages = {}
        for choice in config.RANK_BY_CHOICES:
            pages[choice] = _page(tmp_path / f"{choice}-1", _sweep(contest=choice), 1)
            assert _page(tmp_path / f"{choice}-2", _sweep(contest=choice), 2) == pages[choice]
        first, second = pages.values()
        assert first != second

    def test_workers_that_cannot_be_used_leave_the_same_page(self, tmp_path, monkeypatch,
                                                             plain, caplog):
        changed = {**parallel.code_hashes(), "backtester.py": "another"}
        monkeypatch.setattr(parallel, "code_hashes", lambda: changed)
        assert _page(tmp_path / "page", _sweep(), 2) == plain
        assert "the code changed on disk since this run started" in caplog.text

    def test_a_run_that_cannot_be_handed_over_is_simulated_here(self, tmp_path, plain, caplog,
                                                                monkeypatch):
        def refuse(path, value):
            raise TypeError("cannot pickle")
        monkeypatch.setattr(dashboard, "save_whole", refuse)
        sweep = dataclasses.replace(_sweep(), sell_sweep=None)
        one = _page(tmp_path / "one", sweep, 1)
        assert _page(tmp_path / "two", sweep, 2) == one
        assert "could not be handed to worker processes" in caplog.text


class TestFailures:
    """A failure costs the same views whether it happens here or in a worker."""

    @pytest.mark.parametrize("step", ["rebalance", "move", "maturity", "wait"])
    @pytest.mark.parametrize("way", ["raise", "crash"])
    def test_a_rebalance_step_that_fails(self, tmp_path, caplog, step, way):
        here = _page(tmp_path / "one", _sweep(rebalance={"bad": step}), 1)
        lost = _warnings(caplog)
        assert len(lost) == 1
        caplog.clear()
        there = _page(tmp_path / "two", _sweep(rebalance={"bad": step, "way": way}), 2)
        assert there == here and _warnings(caplog) == lost
        assert multiprocessing.active_children() == []

    @pytest.mark.parametrize("step", ["move", "maturity"])
    def test_a_step_that_ends_every_worker_never_reaches_the_main_process(
            self, tmp_path, caplog, step):
        here = _page(tmp_path / "one", _sweep(rebalance={"bad": step, "everywhere": True}), 1)
        lost = _warnings(caplog)
        caplog.clear()
        # Every cell ends its worker at that step, so the workers are given
        # up, and the main process runs each cell only up to it
        there = _page(tmp_path / "two", _sweep(
            rebalance={"bad": step, "way": "crash", "everywhere": True}), 2)
        assert there == here and _warnings(caplog) == lost
        assert "worker processes cannot be used" in caplog.text

    @pytest.mark.parametrize("way", ["raise", "crash"])
    def test_a_closing_choice_that_fails(self, tmp_path, caplog, way):
        here = _page(tmp_path / "one", _sweep(close={"bad": 0}), 1)
        lost = _warnings(caplog)
        assert len(lost) == 1
        caplog.clear()
        assert _page(tmp_path / "two", _sweep(close={"bad": 0, "way": way}), 2) == here
        assert _warnings(caplog) == lost

    @pytest.mark.parametrize("way", ["raise", "crash"])
    @pytest.mark.parametrize("bad", _WEIGHTINGS)
    def test_a_weighting_that_fails(self, tmp_path, caplog, bad, way):
        here = _choice_grids(tmp_path / "one", _sweep(weight={"bad": bad}), 1)
        lost = _warnings(caplog)
        assert lost == [f"A simulation for the {config.WEIGHTING_LABELS[bad]} weighting failed; "
                        "the page has no results for that choice"]
        caplog.clear()
        assert _choice_grids(tmp_path / "two", _sweep(weight={"bad": bad, "way": way}), 2) == here
        assert _warnings(caplog) == lost
        # It alone is lost: the other weighting and both closing choices are there
        close, _close_off, on, off, _page_digest = here
        assert None not in close
        assert [grid is None for grid in on] == [name == bad for name in _WEIGHTINGS]
        assert [grid is None for grid in off] == [name == bad for name in _WEIGHTINGS]

    @pytest.mark.parametrize("way", ["raise", "crash"])
    def test_one_k_of_a_sell_band_that_fails_costs_the_band(self, tmp_path, caplog, way):
        here = _page(tmp_path / "one", _sweep(sell={}), 1)
        lost = _warnings(caplog)
        assert len(lost) == 2 and all("selling is not shown at that band" in w for w in lost)
        caplog.clear()
        assert _page(tmp_path / "two", _sweep(sell={"way": way}), 2) == here
        assert _warnings(caplog) == lost

    def test_a_worker_that_dies_once_costs_nothing(self, tmp_path, plain, caplog):
        way = f"once:{tmp_path / 'met'}"
        built = _page(tmp_path / "page", _sweep(rebalance={"bad": "maturity", "way": way}), 2)
        assert built == plain and _warnings(caplog) == []
        assert "it runs again at the end" in caplog.text

    def test_a_band_that_cannot_be_loaded(self, tmp_path, caplog):
        sweep = _sweep()
        family = sweep.close_sweep
        bad = dataclasses.replace(family, end_dates={
            **family.end_dates, (_BANDS[0], _KS[0], "all"): _EndsItsReader()})
        built = _build(tmp_path / "page", dataclasses.replace(sweep, close_sweep=bad), 2)
        assert built.exists()
        # Both choices read that band, so both are lost, and nothing else
        assert len(_warnings(caplog)) == 2
        assert all("the page has no results for that choice" in w for w in _warnings(caplog))

    @pytest.mark.parametrize("family", ["rebalance", "close"])
    def test_a_full_disk_stops_the_build_and_leaves_nothing(self, tmp_path, family):
        bad = ({"rebalance": {"bad": "move", "way": "disk"}} if family == "rebalance"
               else {"close": {"bad": 7, "way": "disk"}})
        with pytest.raises(OSError, match="No space left on device"):
            _build(tmp_path / "page", _sweep(**bad), 2)
        assert list((tmp_path / "page").iterdir()) == []
        assert multiprocessing.active_children() == []

    @pytest.mark.parametrize("name", ["read", "read_close"])
    def test_a_ctrl_c_stops_the_workers_and_leaves_nothing(self, tmp_path, monkeypatch, name):
        def interrupted(self, *_args):
            raise KeyboardInterrupt
        monkeypatch.setattr(dashboard._ViewWorkers, name, interrupted)
        with pytest.raises(KeyboardInterrupt):
            _build(tmp_path / "page", _sweep(), 2)
        assert list((tmp_path / "page").iterdir()) == []
        assert multiprocessing.active_children() == []

    def test_a_ctrl_c_during_the_sell_runs_stops_the_workers(self, tmp_path, monkeypatch):
        real = parallel.WorkerSlots.finish

        def interrupted(self, job):
            if job.name == "Sell select":
                raise KeyboardInterrupt
            return real(self, job)
        monkeypatch.setattr(parallel.WorkerSlots, "finish", interrupted)
        with pytest.raises(KeyboardInterrupt):
            _build(tmp_path / "page", _sweep(), 2)
        assert multiprocessing.active_children() == []
        with contextlib.suppress(FileNotFoundError):
            assert not list((tmp_path / "page").rglob("work"))

    def test_a_chunk_that_cannot_be_built_drops_the_bar_either_way(self, tmp_path, monkeypatch):
        # Only the worker's own report of it, which the main process acts on
        def unbuilt(self, step):
            self.chunker._fail(parallel.WorkerError("a chunk could not be built"))
            return None
        monkeypatch.setattr(dashboard._ViewWorkers, "read", unbuilt)
        built = _build(tmp_path / "page", _sweep(), 2)
        assert 'id="dash-data"' not in built.read_text(encoding="utf-8")


class TestTakenUpAgain:
    """A build that stopped is taken up where it was, and ends in the same page."""

    _ALL_FAIL = {"rebalance": {"bad": "rebalance"}, "close": {"bad": 0}, "sell": {},
                 "weight": {"bad": config.WEIGHTING_EQUAL_RISK}}

    @staticmethod
    def _open(folder: Path):
        """The folder of kept work of a run saved in `folder`."""
        folder.mkdir(exist_ok=True)
        saved = folder / "saved"
        saved.write_text("a run", encoding="utf-8")
        kept = resume.open_kept(folder, saved)
        saved.unlink()
        return kept

    def _stopped(self, folder: Path, monkeypatch, cells: int | None) -> None:
        """
        Build a page and press Ctrl-C.

        Args:
            folder (Path): Where.
            monkeypatch: The test's.
            cells (int | None): After how many finished cells, or None for
                just before the page is published.
        """
        ended = []
        with monkeypatch.context() as mp:
            if cells is None:
                def publish(*_args):
                    raise KeyboardInterrupt
                mp.setattr(dashboard, "_publish_page", publish)
            else:
                real = dashboard._CellProgress.__call__

                def count(self, task, outcome):
                    real(self, task, outcome)
                    ended.append(task)
                    if len(ended) == cells:
                        raise KeyboardInterrupt
                mp.setattr(dashboard._CellProgress, "__call__", count)
            kept = self._open(folder)
            with pytest.raises(KeyboardInterrupt):
                _build(folder, _sweep(), 2, kept)
            kept.close()
        assert multiprocessing.active_children() == []
        # The kept work is all that is left
        root = folder / config.DASHBOARD_FILES_DIRNAME
        assert [path.name for path in root.iterdir() if path.is_dir()] == [kept.folder.name]

    # Rebalance has 8 cells, "Skip if closing within" 16, the weightings 16 and Sell 8
    @pytest.mark.parametrize("cells", [3, 13, 29, 43])
    def test_a_build_stopped_halfway_ends_in_the_same_page(self, tmp_path, monkeypatch,
                                                           plain, caplog, cells):
        folder = tmp_path / "page"
        self._stopped(folder, monkeypatch, cells)
        with caplog.at_level(logging.INFO):
            built = _build(folder, _sweep(), 2, self._open(folder))
        assert golden.digest(built) == plain
        assert "were finished by an earlier build that stopped" in caplog.text
        assert _warnings(caplog) == []

    def test_nothing_finished_is_simulated_again(self, tmp_path, monkeypatch, plain, caplog):
        folder = tmp_path / "page"
        self._stopped(folder, monkeypatch, None)
        # Every family now fails wherever it is simulated
        built = _build(folder, _sweep(**self._ALL_FAIL), 2, self._open(folder))
        assert golden.digest(built) == plain and _warnings(caplog) == []
        # The page holds it all, so nothing is kept any more
        root = folder / config.DASHBOARD_FILES_DIRNAME
        assert not [path for path in root.iterdir() if path.name.startswith(resume.KEPT_PREFIX)]

    def test_what_a_power_cut_damaged_is_simulated_again(self, tmp_path, monkeypatch, plain,
                                                         caplog):
        folder = tmp_path / "page"
        self._stopped(folder, monkeypatch, None)
        kept = self._open(folder)
        for job in kept.folder.iterdir():
            if job.is_dir():
                lists = sorted(job.glob("*.js"))
                lists[0].write_bytes(b"")
                lists[1].write_bytes(lists[1].read_bytes()[:-3])
                sorted(job.glob("*cell-*.pkl") if "sell" not in job.name
                       else job.glob("task-*.pkl"))[-1].write_bytes(b"")
        assert golden.digest(_build(folder, _sweep(), 2, kept)) == plain
        assert _warnings(caplog) == []

    def test_a_page_with_other_menus_starts_its_own(self, tmp_path, monkeypatch, caplog):
        folder = tmp_path / "page"
        self._stopped(folder, monkeypatch, None)
        sweep = _sweep()
        fewer = dataclasses.replace(sweep, rebalance_sweep=dataclasses.replace(
            sweep.rebalance_sweep, wait_days=()))
        one = _page(tmp_path / "one", fewer, 1)
        assert golden.digest(_build(folder, fewer, 2, self._open(folder))) == one
        assert _warnings(caplog) == []

    def test_a_build_of_the_other_ranking_starts_its_own(self, tmp_path):
        # What one ranking's build finished is never read by the other's
        first, second = config.RANK_BY_CHOICES
        folder = tmp_path / "page"
        kept = self._open(folder)
        sweep = _sweep(contest=first)
        with pytest.MonkeyPatch.context() as mp:
            def publish(*_args):
                raise KeyboardInterrupt
            mp.setattr(dashboard, "_publish_page", publish)
            with pytest.raises(KeyboardInterrupt):
                _build(folder, sweep, 2, kept)
        kept.close()
        jobs = {path.name for path in kept.folder.iterdir() if path.is_dir()}
        assert len(jobs) == 3
        alone = _page(tmp_path / "one", _sweep(contest=second), 1)
        assert golden.digest(_build(folder, _sweep(contest=second), 2, self._open(folder))) == alone

    def test_a_build_at_another_equal_risk_setting_starts_its_own(self, tmp_path, monkeypatch,
                                                                  plain, caplog):
        # Stopped at one swing per pair (8% of the account) and taken up at
        # another (10%): every weighting cell is simulated again
        folder = tmp_path / "page"
        self._stopped(folder, monkeypatch, None)
        monkeypatch.setattr(config, "EQUAL_RISK_PER_PAIR", 0.10)
        alone = _choice_grids(tmp_path / "one", _sweep(), 1)
        assert alone[-1] != plain
        with caplog.at_level(logging.INFO):
            assert _choice_grids(folder, _sweep(), 2, self._open(folder)) == alone
        assert f"Dashboard: {_CHOICES_JOB}: 32/32 cells done" in caplog.text
        assert "were finished by an earlier build that stopped" not in caplog.text
        assert _warnings(caplog) == []

    def test_one_worker_keeps_nothing(self, tmp_path, plain):
        folder = tmp_path / "page"
        kept = self._open(folder)
        built = _build(folder, _sweep(), 1, kept)
        assert not [path for path in kept.folder.iterdir() if path.is_dir()]
        kept.published()
        assert golden.digest(built)["files"].keys() - {".lock"} == plain["files"].keys() - {".lock"}


class TestOneTask:
    """A cell's own files, read as the main process reads them."""

    def test_a_chunk_that_cannot_be_built_is_reported_in_words(self, tmp_path, monkeypatch):
        sweep = _sweep()
        setup, family = tmp_path / "setup.pkl", tmp_path / "band.pkl"
        curve = sweep.primary.equity_df
        parallel.save_whole(setup, dashboard._ViewSetup(
            axis=dashboard.pd.DatetimeIndex(curve["date"]), start_date=_START,
            initial_balance=10_000.0, series_categories=None, cat_index={}, sub_index={},
            risk_free=None, caps=_CAPS, primary_cap=1, known=frozenset(),
            scheduled_run=backtester.SCHEDULED_RUN,
            hold_days=backtester.TAKE_PROFIT_HOLD_DAYS,
            rebalance_wait=backtester.REBALANCE_MIN_DAYS_SINCE_TRADE,
            confirmed_fee_multipliers=config.CONFIRMED_FEE_MULTIPLIERS,
            equal_risk_per_pair=config.EQUAL_RISK_PER_PAIR))
        parallel.save_whole(family, dashboard._rebalance_band(
            sweep.rebalance_sweep, _BANDS[1], tier_floors=True))
        task = dashboard._ViewTask(
            name="cell", days=None, off=False, band_index=1, k_index=1, band=_BANDS[1],
            k=0.75, family=dashboard._OnDisk(family, "band"),
            setup=dashboard._OnDisk(setup, "setup"), folder=tmp_path)

        def broken(*_args, **_kwargs):
            raise ValueError("no such view")
        monkeypatch.setattr(dashboard, "_list_payload", broken)
        result = dashboard._run_view_task(task)
        dashboard._LOADED.clear()
        assert result.failed == "rebalance" and "no such view" in result.packing
        assert not dashboard._step_file(task, "rebalance").exists()
