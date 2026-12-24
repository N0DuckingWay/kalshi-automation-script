"""
File: scheduler.py
Author: Zachary Hoffman
Last edited by: Zachary Hoffman

Purpose:
    A long-running daemon that runs the production bot every day at
    config.SCHEDULER_RUN_TIMES' times (every hour, 01:00 to 23:00 Pacific) on the host's clock.
    It polls `schedule` every 60 seconds, logs to its own
    kalshi_scheduler.log, and records each run's slot in scheduler_state.json
    so a restart can catch up on a slot missed while it was down.

Dependencies:
    Imports PROJECT_ROOT, SCHEDULER_RUN_TIMES, SCHEDULER_JOB_TIMEOUT_SECONDS,
    SCHEDULER_BLIND_RETRY_SECONDS / SCHEDULER_BLIND_MAX_RETRIES,
    SCHEDULER_STATE_FILENAME (the slot record's file name), and the
    EXIT_OK / EXIT_SKIPPED_LOW_BALANCE / EXIT_TRADES_NEED_ATTENTION /
    EXIT_NO_TRADEABLE_SHARDS / EXIT_TIME_SERIES_SKIPPED / EXIT_RUN_IN_PROGRESS
    exit-code constants from config.py — the EXIT_* imports are what let run_job() map the
    subprocess's exit code to a distinct log level/message rather than
    treating every nonzero code identically — and read_saved_live_defaults,
    which _check_live_defaults reads once at daemon start, with
    check_model_pin and MODEL_NAMES for saved defaults in model mode. Also
    reads the hourly data pull's settings and file names from config when it
    uses them. Imports run_lock,
    whose holder record names the run that stopped a scheduled run with
    EXIT_RUN_IN_PROGRESS. Spawns kalshi_betting.main as a
    subprocess (via sys.executable, in a session of its own) rather than
    importing it directly, to isolate run-time errors and capture
    stdout/stderr separately. Entry point for
    `python3 -m kalshi_betting.scheduler`. It starts kalshi_betting.data_pull
    the same way after a successful run, when config.HOURLY_DATA_PULL_ENABLED
    is on (_start_data_pull), and never imports it.

    Each run it starts is recorded in PROJECT_ROOT / SCHEDULED_RUNS_DIRNAME and
    writes its result beside the record (main.py --result-file); the
    dashboard's run table, and the defaults server's attention banner, read
    these records. The daemon holds the machine's scheduler
    lock (run_lock.acquire_scheduler) while it lives, so only one runs. It
    takes one flag, --log-file-only (how the defaults server starts it),
    which drops the console log. Any other argument (--dry-run, --mode dev,
    a stray word) stops it with the usage message and exit status 2, and
    --help prints the usage and exits 0, both before it takes the lock, so
    a mistyped command never starts a run (_parse_args). It has no dry-run
    or dev mode: every run it starts trades real money.

Notes:
    The scheduler runs the bot in production mode (--mode prod) with no live
    toggle flag, so a scheduled run trades exactly the saved live defaults
    (live_defaults.json). For the bot to trade, valid prod credentials must be
    present in secrets.json and the PEM key file, and live defaults must be
    saved: with none saved, or a saved file that is refused, every run exits 2
    (logged as "Job failed (exit 2)", and the slot is spent), and main() logs
    an ERROR saying so as soon as the daemon starts (_check_live_defaults).
    Saved defaults in model mode are traded too: every scheduled run sizes,
    adds to and trims each pair at the pinned model's chance of paying. The
    daemon names the model on an INFO line at start, or logs an ERROR when
    the pinned file cannot be used (config.check_model_pin), since every
    run then exits 2 before any request. To
    change the run times, edit config.SCHEDULER_RUN_TIMES. The backtest does
    not follow them: it enters trades once a week, at config.SCHEDULED_RUN.

    Host clock: `schedule` fires on the computer's local clock and must stay
    that way, never `.at(time, tz)` (see _daily_jobs). At startup
    _host_clock_realises_run() checks that clock against SCHEDULER_RUN_TIMES'
    zone for the next two years and logs CRITICAL on a mismatch. On every
    poll between runs (about once a minute; no poll runs while a run is in
    progress), and at the start of every run,
    _host_clock_keeps_runs() checks the runs of that day and the next: while
    the host's clock places one of them at another moment than the schedule
    names (the host's time zone was changed, say), every run is skipped,
    each with a CRITICAL line, starting and recording nothing. Once the zone
    is set back, runs go ahead from the next run time the host's clock did
    not pass while it was off; a run time it passed came due then, was
    skipped, and waits until the next day. A wall time the schedule's zone
    itself skips at a clock change (02:00 on the spring day) is not the
    host's fault and stops no run.

    Log file: kalshi_scheduler.log, never kalshi_arb.log, which the spawned
    bot rotates (see _SCHEDULER_LOG_PATH). The crontab lines main() logs
    send a cron run's output to a third file, kalshi_cron.log in the project
    folder (_CRON_LOG_FILENAME).

    Every job is registered through _guarded_job(): `schedule` reschedules a
    job only after it returns, so a job that raised would re-run on every
    poll tick. A one-shot retry that raises is cancelled instead.

    Slots: run_job() records its slot in scheduler_state.json before spawning
    the bot, so a crashed or hung run still counts as attempted, and
    finalizes it after a success, a nonzero exit, a timeout or an OSError.
    _save_state() raises on purpose: a failed claim must stop the spawn. At
    startup, once the run jobs are registered, _maybe_catch_up() (via
    _startup_catch_up, which never stops the daemon) re-runs a slot with no
    recorded attempt; with no state file yet, the first start runs the bot.
    The jobs are registered first because `schedule` sets each job's first
    fire when it is registered: a run time that passes while the catch-up
    run is going then fires as soon as that run ends. An ordinary fire whose
    slot is already recorded spawns nothing (_slot_already_run), so a host
    that slept through several run times trades once on waking, not once for
    each run time it slept through. A
    last_slot that carries a time zone (only a hand edit writes one) is read
    on the host's clock with an ERROR and counts as a recorded run, so it
    starts no catch-up run for a missed slot (a blind run is still retried;
    _load_state).

    Lock refusals: exit code EXIT_RUN_IN_PROGRESS (50) means another live
    trading run on this machine, or the V2 probe, held the live-run lock
    (run_lock), so the scheduled run stopped before making any request.
    run_job() counts the slot as done and never retries it, leaving this
    hour's sales and buys to the next scheduled run; it logs a WARNING naming
    that run (with how to finish the V2 probe when that is the holder), or an ERROR when that run has
    held the lock for over SCHEDULER_JOB_TIMEOUT_SECONDS, or its start is not
    recorded, and so may be hung.

    Blind runs: exit code EXIT_NO_TRADEABLE_SHARDS (30) means nothing was
    scanned (kalshi_arb.log says why). run_job() then schedules a one-shot
    retry SCHEDULER_BLIND_RETRY_SECONDS later, which can schedule the next,
    at most SCHEDULER_BLIND_MAX_RETRIES per slot (counted in `retries` and
    the state file's "retries" key); _maybe_catch_up() re-runs a blind slot
    too.

    Stopping: each run starts in its own session (start_new_session), so a
    Ctrl-C in the scheduler's terminal, or closing that terminal, reaches the
    scheduler only, never a run that may be between its two order legs.
    SIGTERM (`kill <pid>`) and SIGHUP (the terminal closing) stop the
    scheduler the way Ctrl-C does (_install_stop_signals), unless it was
    started with that signal ignored: nohup ignores SIGHUP, so a scheduler
    started with nohup keeps running when its terminal closes. Between runs a
    stop ends the daemon at once. While run_job() works on a run, from its
    start to the end of the run's bookkeeping, a stop is held, never raised
    (_HeldStops). One already held when run_job() checks, just before it
    claims the slot, starts nothing; one that comes after that check lets the
    run start. A run that has started is waited for, and _wait_for_run logs a
    WARNING naming its process id within _STOP_CHECK_SECONDS of each stop,
    unless the run has ended by then; the run is recorded as usual, and then
    the held stop ends the daemon. The run's time limit,
    SCHEDULER_JOB_TIMEOUT_SECONDS of the computer's awake time from its start,
    still applies. Either way main() logs that the scheduler stopped and
    returns, so the process exits with status 0. SIGQUIT (Ctrl and backslash)
    and SIGKILL (`kill -9`) are not handled: they end the scheduler at once,
    and a run in progress, in its own session, carries on to its end unwatched
    and unrecorded. Its record and its slot in scheduler_state.json keep no
    finish time; the slot stays claimed, so a restarted scheduler counts it as
    attempted and does not run it again (see Slots). The run's own log lines
    still reach kalshi_arb.log.

    Time limit: the scheduler waits for a run it started until the run ends or
    SCHEDULER_JOB_TIMEOUT_SECONDS (4 hours) of the computer's awake time have
    passed, and kills it then (_wait_for_run). The count uses time.monotonic,
    which stops while the Mac sleeps, so the wall clock can show more than
    four hours for a run that was not killed. While the scheduler waits, no
    other run starts. The hourly runs that came due meanwhile fire back to
    back at the next poll (about a minute after the run ends): the first
    claims the latest run time (_most_recent_slot) and starts a run, and the
    others start nothing while that run time is still the latest
    (_slot_already_run). A run stopped by the live-run lock (exit 50) on
    several runs in a row means the run holding the lock was started by
    something else (the dashboard's Run tab, or by hand), not by this
    scheduler.

    Data pulls: with config.HOURLY_DATA_PULL_ENABLED on (read when the daemon
    starts, so a change needs a restart), a run that ended with exit code 0 is
    followed by one hourly data pull, a separate program that saves settled
    markets for the backtest and places no trades. It starts once the run is
    recorded, and not at all when a stop is held. The scheduler does not wait
    for it: it looks at how the last one ended only when it is about to start
    the next, and stops one that is still running then. Nothing about a pull
    can stop the daemon or change a run's record (_start_data_pull).

    Subprocess quirks: TimeoutExpired's .stdout/.stderr are bytes even with
    text=True, so _decode() normalizes both before logging; an OSError from
    starting the run (subprocess.Popen: a missing interpreter, a fork
    failure, a bad cwd) is logged as "Failed to spawn" instead of escaping
    run_job().
"""
import argparse
import json
import logging
import logging.handlers
import os
import pathlib
import secrets
import shlex
import signal
import subprocess
import sys
import time
import zoneinfo
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import schedule

from . import config, run_lock
from .config import (
    EXIT_NO_TRADEABLE_SHARDS,
    EXIT_OK,
    EXIT_RUN_IN_PROGRESS,
    EXIT_SKIPPED_LOW_BALANCE,
    EXIT_TIME_SERIES_SKIPPED,
    EXIT_TRADES_NEED_ATTENTION,
    MODEL_NAMES,
    PROJECT_ROOT,
    SCHEDULED_RUNS_DIRNAME,
    SCHEDULER_BLIND_MAX_RETRIES,
    SCHEDULER_BLIND_RETRY_SECONDS,
    SCHEDULER_JOB_TIMEOUT_SECONDS,
    SCHEDULER_RUN_TIMES,
    SCHEDULER_STATE_FILENAME,
    LiveDefaultsOutdated,
    check_model_pin,
    read_saved_live_defaults,
)

# Schema version for scheduler_state.json — bump if the record shape changes
# so a future reader can distinguish old files instead of guessing.
_STATE_SCHEMA_VERSION = 1

# The daemon's own log file, deliberately NOT kalshi_arb.log: that file is
# rotated by the main.py subprocess this daemon spawns, and a second process
# holding an open FileHandler on it keeps writing into the renamed backup
# (kalshi_arb.log.1) after each rotation — its lines silently disappear from
# the live log. A module-level constant is fine here (unlike
# _state_file_path()) because main() resolves it once at daemon startup and
# nothing in the tests needs it redirected.
_SCHEDULER_LOG_PATH = PROJECT_ROOT / "kalshi_scheduler.log"

# Where a cron run's output goes, in the crontab lines main() logs
# (_cron_lines): a file in the project folder that nothing else writes. Not
# kalshi_arb.log: the bot's own logging writes and rotates that file, so
# cron's `>>` would copy each of its lines into it a second time and, after a
# rotation, keep writing into the renamed backup. Nothing rotates this file:
# each cron run's console output and errors are added to its end, so it grows
# until someone empties it. `*.log` in .gitignore keeps it out of git.
_CRON_LOG_FILENAME = "kalshi_cron.log"

# The longest one wait for a bot run lasts, in seconds, before the scheduler
# looks for stop requests that came while it waited (_wait_for_run). A stop
# never cuts a wait short (it is held, see _HeldStops), so this sets how soon
# the WARNING about a stop is logged; the run itself is never stopped by it.
_STOP_CHECK_SECONDS = 1.0

# How many days of runs _host_clock_realises_run() checks at daemon start: two
# years, so the check spans at least three clock changes, in both directions
# (a host on other daylight-saving rules may disagree only after one).
_HOST_CLOCK_CHECK_DAYS = 730

# How many days of runs _host_clock_keeps_runs() checks on every poll and at
# the start of every run: that day and the next. A change to the host's time
# zone shifts every run at once, so the first day shows it; the second day
# catches a zone on other daylight-saving rules the day before its clock and
# the schedule's part.
_HOST_CLOCK_POLL_DAYS = 2

# _host_clock_keeps_runs()' last answer (None before its first call), so it
# logs only when the answer changes, not on every poll.
_host_clock_kept: bool | None = None

# The hourly data pull started last (_start_data_pull), or None before the
# first one and after one that could not be started.
_data_pull: subprocess.Popen | None = None

# How much of what a failed data pull printed goes into this daemon's log, in
# characters from the end.
_PRINTED_ERRORS_LOGGED = 2000


def _state_file_path() -> Path:
    """
    Return the path to the persisted scheduler state file.

    A function rather than a module-level constant so tests can monkeypatch
    `scheduler.PROJECT_ROOT` to a tmp_path and have state reads/writes follow
    it — a constant computed once at import time would freeze the path
    before any test patch could take effect.

    Returns:
        Path: PROJECT_ROOT / config.SCHEDULER_STATE_FILENAME
            ("scheduler_state.json").
    """
    return PROJECT_ROOT / SCHEDULER_STATE_FILENAME


def _new_run_record() -> tuple[Path, dict]:
    """
    Name the record of a run about to start, in PROJECT_ROOT / SCHEDULED_RUNS_DIRNAME.

    The record is "<UTC start>-<8 hex digits>.json"; the run writes its result
    beside it as "<same name>.result.json" (main.py --result-file). The
    dashboard's run table, and the defaults server's attention banner, read
    both.

    Returns:
        tuple[Path, dict]: The record's path and its first contents
            (started_at in UTC; finished_at, exit_code and error all None).
    """
    started = datetime.now(UTC)
    name = f"{started:%Y%m%dT%H%M%SZ}-{secrets.token_hex(4)}.json"
    record = {"started_at": f"{started:%Y-%m-%dT%H:%M:%SZ}", "finished_at": None,
              "exit_code": None, "error": None}
    return PROJECT_ROOT / SCHEDULED_RUNS_DIRNAME / name, record


def _write_run_record(path: Path, record: dict, **ending: Any) -> None:
    """
    Write a run's record whole (a staging file renamed over it); never raises.

    The record only feeds the dashboard's run table and the defaults
    server's attention banner, so a write that fails is logged and the run
    goes on: it must never stop a trading run.

    Args:
        path (Path): The record's path.
        record (dict): The record, updated in place with `ending`.
        **ending (Any): When the run has ended: exit_code and error. Giving any
            also stamps finished_at.
    """
    if ending:
        record.update(ending, finished_at=f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        staging = path.with_name(f".{path.name}.tmp")
        staging.write_text(json.dumps(record), encoding="utf-8")
        staging.replace(path)
    except OSError as exc:
        logging.warning("Could not write the run record %s: %s", path, exc)


def _decode(stream) -> str:
    """
    Normalize a subprocess.TimeoutExpired stdout/stderr stream to str.

    The stream is the output a run killed at the time limit had written so
    far, as communicate() had read it. See the CPython quirk documented in
    this module's Notes: even with text=True, TimeoutExpired's captured
    streams arrive as bytes, not str.

    Args:
        stream (bytes | str | None): The raw stdout/stderr attribute from a
            caught subprocess.TimeoutExpired.

    Returns:
        str: Decoded text (invalid bytes replaced, never raises), or "" if
            stream is None.
    """
    if stream is None:
        return ""
    if isinstance(stream, bytes):
        return stream.decode(errors="replace")
    return stream


@dataclass
class _RunEnd:
    """
    How a bot run the scheduler started ended: what _wait_for_run() returns.

    Attributes:
        exit_code (int | None): The run's exit code, or None when the
            scheduler killed the run at its time limit.
        stdout (str): What the run wrote to its standard output (for a run
            killed at the time limit, what had been read by then).
        stderr (str): The same for its standard error.
    """
    exit_code: int | None
    stdout: str
    stderr: str


def _stop_name(stop: KeyboardInterrupt) -> str:
    """
    Name the signal behind a stop request, for the scheduler's log.

    _stop_on_signal() and _HeldStops raise KeyboardInterrupt with the
    signal's name; Python's own Ctrl-C handler raises it with no message,
    and that signal is SIGINT.

    Args:
        stop (KeyboardInterrupt): The stop request.

    Returns:
        str: The signal's name, e.g. "SIGTERM" or "SIGINT".
    """
    return str(stop) or "SIGINT"


def _stop_on_signal(signum: int, frame: Any) -> None:
    """
    Stop the scheduler on SIGTERM or SIGHUP the way Ctrl-C stops it.

    _install_stop_signals() sets this as the handler. Raising
    KeyboardInterrupt, as Python's own Ctrl-C handler does, makes all three
    signals take one path: between runs main() logs that the scheduler
    stopped and returns. While run_job() works on a run, _HeldStops puts a
    handler of its own in place of this one, so a stop is held until that
    run has ended and been recorded, and only then raised.

    Args:
        signum (int): The signal's number.
        frame (Any): The stack frame the signal interrupted (unused).

    Raises:
        KeyboardInterrupt: Always, with the signal's name (e.g. "SIGTERM")
            as its message.
    """
    raise KeyboardInterrupt(signal.Signals(signum).name)


def _install_stop_signals() -> None:
    """
    Make SIGTERM and SIGHUP stop the scheduler the way Ctrl-C does.

    Each is handled by _stop_on_signal() only while it still has the
    operating system's default action (end the process at once, whatever it
    is doing). A signal the scheduler was started with ignored stays
    ignored: nohup ignores SIGHUP, so a scheduler started with nohup keeps
    running when its terminal closes. SIGINT (Ctrl-C) is left alone: Python
    already turns it into KeyboardInterrupt, unless the scheduler was
    started with it ignored (as a shell script's `&` starts a program), and
    then it stays ignored. main() calls this once, after logging is set up
    and before the scheduler lock is taken. While run_job() works on a run,
    _HeldStops holds these stops instead of raising them.

    Returns:
        None
    """
    for signum in (signal.SIGTERM, signal.SIGHUP):
        if signal.getsignal(signum) == signal.SIG_DFL:
            signal.signal(signum, _stop_on_signal)


class _HeldStops:
    """
    Hold stop requests (Ctrl-C, SIGTERM, SIGHUP) while run_job() works on a run.

    run_job() enters this at its start and leaves it once the run it started
    has ended and been recorded. On entry, each of SIGINT, SIGTERM and SIGHUP
    whose handler would stop the scheduler (Python's own Ctrl-C handler, or
    _stop_on_signal) gets _hold instead, which only notes the signal and
    returns. A stop then never breaks into the run's start, the wait for it
    or its bookkeeping: a wait or a file write the signal lands in carries on
    by itself, since Python restarts it after a handler that returns (PEP
    475). A signal that is ignored (nohup's SIGHUP, or the Ctrl-C of a
    program a shell script starts with `&`) or has any other handler is left
    alone. The three signals are blocked for the moment their handlers are
    swapped, on entry and on leaving, so a stop that comes just then waits
    and lands on a consistent set of handlers.

    On leaving, on every path, it puts back each handler it replaced. Then,
    when a stop was held, it raises KeyboardInterrupt with the first held
    signal's name, so the daemon stops (main() catches it). If run_job()
    raised an error while a stop was held, the error is logged with its
    traceback and the stop is raised in its place, so a failed write never
    lets the daemon go on to start another run; with no stop held, the error
    goes on unchanged, for _guarded_job() to log (DR-59).

    signal.signal() works only in a process's main thread. The daemon runs
    every job there (schedule.run_pending() calls each job in the thread
    that calls it, main()'s); anywhere else, entering raises ValueError
    before run_job() has claimed or started anything.

    Attributes:
        signals (list[int]): The number of each stop request held, in the
            order they came.
    """

    _SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)

    def __init__(self) -> None:
        """
        Start with no stop held and no handler replaced.
        """
        self.signals: list[int] = []
        self._replaced: dict[int, Any] = {}

    def _hold(self, signum: int, frame: Any) -> None:
        """
        Note a stop request, and return so whatever it landed in carries on.

        The handler this puts in place while a run is worked on. It does
        nothing else, not even log: a log line written from here, landing in
        the middle of another, would make the log stream raise RuntimeError
        ("reentrant call").

        Args:
            signum (int): The signal's number.
            frame (Any): The stack frame the signal landed in (unused).

        Returns:
            None
        """
        self.signals.append(signum)

    def first(self) -> str | None:
        """
        Name the first stop request held.

        Returns:
            str | None: The signal's name (e.g. "SIGTERM"), or None when no
                stop has been held.
        """
        return signal.Signals(self.signals[0]).name if self.signals else None

    def _put_back(self) -> None:
        """
        Put back every handler this replaced.

        Returns:
            None
        """
        while self._replaced:
            signum, handler = self._replaced.popitem()
            signal.signal(signum, handler)

    def __enter__(self) -> "_HeldStops":
        """
        Replace each stopping handler with _hold.

        A stop already on its way when this starts reaches the handler it
        has then, and raises KeyboardInterrupt before anything is replaced;
        one that comes while the handlers are swapped waits, blocked, and
        reaches _hold.

        Returns:
            _HeldStops: This object, whose `signals` fill as stops come.

        Raises:
            ValueError: When called outside the main thread (signal.signal);
                nothing is left replaced.
        """
        # The signal mask as it is (a stop already on its way is handled
        # here, by the handler it has now, before anything is replaced)
        before = signal.pthread_sigmask(signal.SIG_BLOCK, [])
        try:
            # Block the three stop signals while their handlers are swapped:
            # a stop that comes meanwhile waits, and is delivered once every
            # handler is _hold. Kept short, since a run started while they are
            # blocked would start with them blocked
            signal.pthread_sigmask(signal.SIG_BLOCK, self._SIGNALS)
            for signum in self._SIGNALS:
                handler = signal.getsignal(signum)
                if handler is signal.default_int_handler or handler is _stop_on_signal:
                    signal.signal(signum, self._hold)
                    self._replaced[signum] = handler
        except BaseException:
            # Entering failed (outside the main thread, say), before anything
            # is claimed or started: leave nothing replaced
            self._put_back()
            raise
        finally:
            # A stop that came while they were blocked reaches _hold here
            signal.pthread_sigmask(signal.SIG_SETMASK, before)
        return self

    def __exit__(self, exc_type: Any, exc: BaseException | None, tb: Any) -> bool:
        """
        Put the handlers back, then raise a held stop as KeyboardInterrupt.

        A stop that comes while the handlers are put back waits, blocked, and
        then reaches the handler put back, which raises it as
        KeyboardInterrupt. Either way, an Exception the block raised is
        logged first, since the daemon then stops on the stop, not on it.

        Args:
            exc_type (Any): The type of the error leaving the block, or None.
            exc (BaseException | None): That error, or None.
            tb (Any): Its traceback, or None.

        Returns:
            bool: False, so an error leaving the block goes on unchanged when
                no stop was held (or when it is not an Exception, such as
                SystemExit, which stops the daemon anyway).

        Raises:
            KeyboardInterrupt: When a stop was held, or came while the
                handlers were put back, and the block ended normally or with
                an Exception (which is logged first).
        """
        # The signal mask as it is (a stop already on its way reaches _hold
        # here)
        before = signal.pthread_sigmask(signal.SIG_BLOCK, [])
        try:
            # Block the three stop signals, then put the handlers back: a stop
            # that comes from here on waits, blocked, for the handler put back
            replaced = set(self._replaced)
            signal.pthread_sigmask(signal.SIG_BLOCK, self._SIGNALS)
            self._put_back()
            waiting = sorted(s for s in signal.sigpending() if s in replaced)
            if (self.signals or waiting) and isinstance(exc, Exception):
                # The daemon is about to stop on a held or waiting stop, and
                # not on this error: log it, while no stop can break into the
                # log write
                logging.error(
                    "The scheduled job failed while a stop request (%s) was held; the "
                    "scheduler stops anyway, as requested.",
                    self.first() or signal.Signals(waiting[0]).name,
                    exc_info=(exc_type, exc, tb),
                )
        finally:
            # A stop that came while they were blocked reaches the handler put
            # back here, which raises it as KeyboardInterrupt
            signal.pthread_sigmask(signal.SIG_SETMASK, before)
        if self.signals and (exc is None or isinstance(exc, Exception)):
            raise KeyboardInterrupt(self.first())
        return False


def _wait_for_run(proc: subprocess.Popen, held: _HeldStops) -> _RunEnd:
    """
    Wait for a bot run to end, killing it only at its time limit.

    run_job() calls this right after it starts the run, with stop requests
    held (_HeldStops), so the time limit, SCHEDULER_JOB_TIMEOUT_SECONDS,
    counts from the start and no stop cuts the wait short. The limit counts
    the computer's awake time (the deadline is read from time.monotonic,
    which stops while the Mac sleeps), so on the wall clock a run can last
    longer. While this waits, the scheduler starts no other run. It waits in
    slices of at most _STOP_CHECK_SECONDS, never past the time limit;
    communicate() keeps the output it has read, so each slice carries on
    from the last. After each slice that ends with the run still going, it
    logs a WARNING for each stop held since the last slice, naming the run's
    process id: the run goes on, since it may be placing orders, and a run
    stopped between its two legs can leave one leg unhedged. A run still
    going at the time limit is killed as subprocess.run() kills one: kill(),
    then wait() for it to end.

    Args:
        proc (subprocess.Popen): The run, started with its standard output
            and standard error on pipes and text=True.
        held (_HeldStops): The stop requests held while run_job() works on
            this run.

    Returns:
        _RunEnd: The run's exit code (None when it was killed at the time
            limit) and its output.

    Raises:
        UnicodeDecodeError: When the run's output is not text in the
            locale's encoding (communicate() decodes it strictly, once the
            run has ended).
        OSError: When reading the run's output fails (not expected).
    """
    deadline = time.monotonic() + SCHEDULER_JOB_TIMEOUT_SECONDS
    warned = 0  # how many of the held stops have had their WARNING
    while True:
        try:
            # One slice: at most _STOP_CHECK_SECONDS, and never past the
            # time limit (at it, 0)
            stdout, stderr = proc.communicate(
                timeout=min(_STOP_CHECK_SECONDS, max(0.0, deadline - time.monotonic())))
            return _RunEnd(proc.returncode, stdout, stderr)
        except subprocess.TimeoutExpired as exc:
            if time.monotonic() >= deadline:
                # The time limit: kill the run, then wait for it to end, so it
                # leaves no zombie process. The exception holds the output
                # read so far
                proc.kill()
                proc.wait()
                return _RunEnd(None, _decode(exc.stdout), _decode(exc.stderr))
        # The run is still going: one WARNING for each stop held since the
        # last slice, including one that lands while these lines are written
        while warned < len(held.signals):
            name = signal.Signals(held.signals[warned]).name
            warned += 1
            logging.warning(
                "Stop requested (%s) while the bot run (process %d) is in progress. The "
                "scheduler waits for that run to end (at the latest once it has run for "
                "%d seconds of the computer's awake time), records it, and then stops. "
                "Do not stop that process by hand: a run stopped between its two legs "
                "can leave one leg unhedged.",
                name, proc.pid, SCHEDULER_JOB_TIMEOUT_SECONDS,
            )


def _host_clock_label() -> str:
    """
    Describe when the daemon fires, for log lines and the --help text.

    It names the daily run times on the host's clock.

    Returns:
        str: Every run time, e.g. "every day at 07:00 and 21:00 on the
            host's clock" for a schedule with those two times.
    """
    return f"every day at {SCHEDULER_RUN_TIMES.times_label()} on the host's clock"


def _daily_jobs() -> list[schedule.Job]:
    """
    Build one daily `schedule` job per SCHEDULER_RUN_TIMES time.

    main() registers each with `.do(_guarded_job, run_job)`. They fire by the
    host's clock and must stay that way, never `.at(time, tz)`: that option
    goes through pytz, whose America/Los_Angeles table has no daylight-saving
    time after 2037. The host's clock is checked instead: at startup
    (_host_clock_realises_run) and before every run (_host_clock_keeps_runs).

    Returns:
        list[schedule.Job]: `schedule.every().day.at("HH:MM")` for each time,
            earliest first, not yet registered.
    """
    return [schedule.every().day.at(at_time) for at_time in SCHEDULER_RUN_TIMES.at_times()]


def _cron_lines(project_path: str, python_path: str) -> list[str]:
    """
    Build the crontab lines main() logs, running the bot at the daemon's daily times.

    cron also fires by the host's clock. Times that share a minute share a
    line ("0 7,21 * * *"); each other minute gets a line of its own. cron
    hands each line's command to a shell, so every path in it is quoted for
    that shell (shlex.quote): a path holding a space or a quote, like a
    project folder named "Kalshi Betting App", stays one word. The run's
    output and errors go to _CRON_LOG_FILENAME in the project folder, a
    file nothing else writes. A % in either path is written \\%, since cron
    reads a bare % as the end of the command's line.

    A path holding a line break (a newline or a carriage return) or a
    backslash gets no lines: a line break would end the crontab entry inside
    the path and turn the rest into entries of their own, and a backslash
    right before a % would undo the \\% that keeps cron from cutting the
    command there. For such a path this logs one WARNING saying crontab
    lines cannot be written for it, and returns no lines, so main() logs
    none.

    Args:
        project_path (str): The repo root to cd into.
        python_path (str): The interpreter that runs kalshi_betting.main.

    Returns:
        list[str]: e.g. ["0 7,21 * * * cd /repo && /usr/bin/python3 -m
            kalshi_betting.main --mode prod >> /repo/kalshi_cron.log 2>&1"],
            ordered by minute (a path with no character the shell treats
            specially is left as it is); an empty list when either path
            holds a line break or a backslash.
    """
    unsafe = [path for path in (project_path, python_path)
              if any(char in path for char in ("\n", "\r", "\\"))]
    if unsafe:
        logging.warning(
            "Crontab lines cannot be written for the path %s: a line break in a path would "
            "end the crontab entry inside it and make the rest entries of their own, and a "
            "backslash would undo the \\%% escape cron needs for a %%. No crontab lines are "
            "logged; to run from cron, move the project or the Python environment to a "
            "path without them.",
            " or ".join(repr(path) for path in unsafe),
        )
        return []
    log_path = str(Path(project_path) / _CRON_LOG_FILENAME)
    command = (f"cd {shlex.quote(project_path)} && {shlex.quote(python_path)} -m "
               f"kalshi_betting.main --mode prod >> {shlex.quote(log_path)} 2>&1")
    # cron turns a bare % in a command into a new line, even inside quotes,
    # and reads \% as a %
    command = command.replace("%", "\\%")
    hours_by_minute: dict[int, list[int]] = {}
    for hour, minute in SCHEDULER_RUN_TIMES.times:
        hours_by_minute.setdefault(minute, []).append(hour)
    return [
        f"{minute} {','.join(str(hour) for hour in hours)} * * * {command}"
        for minute, hours in sorted(hours_by_minute.items())
    ]


def _utc_offset_text(moment: datetime) -> str:
    """
    Write a moment's offset from UTC the way the log lines name it.

    Args:
        moment (datetime): A moment with a time zone.

    Returns:
        str: e.g. "UTC-08:00" for Pacific standard time, "UTC+05:30" for
            India.
    """
    # strftime's %z gives the offset as "-0800"
    stamp = moment.strftime("%z")
    return f"UTC{stamp[:3]}:{stamp[3:5]}"


def _zone_sources() -> str:
    """
    Say which zone the host's clock is on now, and where Python reads the schedule's zone rules.

    The host-clock checks compare two copies of the rules: the operating
    system's, which the host's clock uses, and the ones Python's zoneinfo
    reads for SCHEDULER_RUN_TIMES' zone (in a conda environment, that
    environment's own zone files). A mismatch has one of two causes: the
    host is on another zone, or it is on the schedule's zone but its copy
    of the rules differs from Python's (the two are updated separately).
    The CRITICAL lines that report a mismatch end with this text, so the
    reader can tell which: the one logged at startup
    (_host_clock_realises_run) and the one _host_clock_keeps_runs() logs
    when its answer turns False.

    The host's zone is the one the process's clock is on at this moment
    (datetime.now().astimezone(), read as its abbreviation and UTC offset),
    so an empty TZ setting, which the C library reads as UTC, or a zone
    changed since the daemon started, is named as the clock really runs.
    Beside it comes where that zone is set: the TZ setting, quoted exactly
    (an empty one shows as ''), whenever TZ is set at all, even empty;
    otherwise the zone /etc/localtime points to.

    Returns:
        str: Two sentences. The first names the zone the host's clock is
            on now, where it is set, and the folders Python reads the
            schedule's zone from. The second compares the host's UTC offset
            now with that of SCHEDULER_RUN_TIMES' zone now: when they are
            equal (the host looks set to that zone), it says that if the
            host is set to it, the two hold different versions of the
            time-zone rules, and to update the older one; when they differ,
            it says the host is on another zone. One sentence saying they
            could not be read if that fails. Never raises.
    """
    try:
        runs = SCHEDULER_RUN_TIMES
        moment = datetime.now(UTC)
        # The zone the process's clock is on now, as the C library reads it,
        # and the schedule's zone at the same moment, by Python's rules
        host_now = moment.astimezone()
        schedule_now = moment.astimezone(runs.zone())
        if "TZ" in os.environ:
            source = f"set by TZ={os.environ['TZ']!r}"
        else:
            try:
                target = os.readlink("/etc/localtime")
                source = (f"set by /etc/localtime, which points to "
                          f"{target.split('zoneinfo/', 1)[-1]}")
            except OSError as exc:
                source = (f"with no TZ setting, and /etc/localtime names no zone "
                          f"({exc.strerror or exc})")
        folders = ", ".join(str(folder) for folder in zoneinfo.TZPATH) or "the tzdata package"
        first = (f"The host's clock is on {host_now.tzname()} ({_utc_offset_text(host_now)}) "
                 f"right now, {source}, and Python reads {runs.timezone}'s rules from "
                 f"{folders}.")
        if host_now.utcoffset() == schedule_now.utcoffset():
            second = (f"{runs.timezone} is at that offset right now too, so if the host is "
                      f"set to {runs.timezone}, the two hold different versions of the "
                      f"time-zone rules: update the older one (the Python environment's "
                      f"tzdata, or the operating system).")
        else:
            second = (f"{runs.timezone} is at {_utc_offset_text(schedule_now)} right now, "
                      f"so the host is on another zone.")
        return f"{first} {second}"
    except Exception as exc:
        # Broad on purpose: this only adds detail to a CRITICAL line
        return f"Where the two read their zone rules could not be read ({exc!r})."


def _host_clock_mismatch(
    start: date, days: int,
) -> tuple[tuple[date, str, datetime, datetime] | None, list[str]]:
    """
    Find the first run the host's clock fires at another UTC moment than SCHEDULER_RUN_TIMES names.

    The daemon fires a run when the host's clock reads its time. That is the
    moment the schedule names (DailyRuns.on(d), then ScheduledRun.instant(d))
    only if the host keeps the schedule's zone. This walks every run on
    `days` dates from `start`, earliest first, and compares the two moments,
    stopping at the first that differ. A wall time the schedule's zone
    itself skips at a clock change (ScheduledRun.clock_change) is set aside,
    not compared: no host's clock fires it at its moment, so it is a problem
    with the schedule, not the host. _host_clock_realises_run() (at
    startup, two years ahead) and _host_clock_keeps_runs() (every poll and
    every run, two days) both use it.

    Args:
        start (date): The first date checked.
        days (int): How many dates to check, from `start` on (at least 1).

    Returns:
        tuple: (mismatch, skipped). mismatch is None when every compared run
            matches; otherwise (the date, the run time as "HH:MM", the moment
            the host's clock fires it, the moment the schedule names), both
            moments in UTC. skipped lists each wall time the zone skips met
            before the walk stopped, as "YYYY-MM-DD HH:MM".

    Raises:
        Exception: Whatever the zone lookup or a date's conversion raises
            (ZoneInfoNotFoundError, ValueError or OSError for a zone that
            cannot be resolved, OverflowError for a date past datetime's
            range, OSError from the host's clock); each caller catches it.
    """
    skipped: list[str] = []
    for offset in range(days):
        d = start + timedelta(days=offset)
        for run in SCHEDULER_RUN_TIMES.on(d):
            if run.clock_change(d) == "skipped":
                # The zone skips this wall time, so a clock in that zone
                # never reads it on d: a problem with the schedule, not the
                # host.
                skipped.append(f"{d.isoformat()} {run.at_time()}")
                continue
            # A naive datetime converts to UTC by the host's own rules: the
            # moment the daemon fires.
            fired = datetime(d.year, d.month, d.day, run.hour, run.minute).astimezone(UTC)
            scheduled = run.instant(d)
            if fired != scheduled:
                return (d, run.at_time(), fired, scheduled), skipped
    return None, skipped


def _host_clock_realises_run(today: date | None = None) -> bool:
    """
    Check at startup that the host's clock fires each run at the UTC moment SCHEDULER_RUN_TIMES names.

    The daemon fires when the host's clock reads one of SCHEDULER_RUN_TIMES'
    times, which is the moment the schedule names only if the host keeps
    the schedule's zone; otherwise the bot would trade at other hours than
    the ones set. Checks every run in the next _HOST_CLOCK_CHECK_DAYS days
    (_host_clock_mismatch): logs CRITICAL on the first mismatch, on run
    times a clock change skips, or if the zone or a date cannot be checked;
    INFO when all match. It only logs: whether a run goes ahead is decided
    when it comes due, by _host_clock_keeps_runs(), which checks that run's
    day and the next. Never raises, so main()'s job registration and
    catch-up always run.

    Args:
        today (date | None): First date to check. Defaults to date.today().

    Returns:
        bool: True when every checked run lands on its scheduled UTC moment.
    """
    runs = SCHEDULER_RUN_TIMES
    try:
        runs.zone()
    except Exception as exc:
        # Broad on purpose: this check must never stop the daemon.
        logging.critical(
            "config.SCHEDULER_RUN_TIMES' zone %r cannot be resolved (%s: %s), so the "
            "host's clock cannot be checked against it, and every run is skipped (each "
            "with a CRITICAL line) until it can.",
            runs.timezone, type(exc).__name__, exc,
        )
        return False
    start = today if today is not None else date.today()
    try:
        # Every run of the next two years, the host's clock against the schedule
        mismatch, skipped = _host_clock_mismatch(start, _HOST_CLOCK_CHECK_DAYS)
    except Exception as exc:
        # Broad on purpose (an out-of-range date raises OverflowError, the
        # host's clock may raise OSError): never stop the daemon.
        logging.critical(
            "The host's clock could not be checked against config.SCHEDULER_RUN_TIMES "
            "(%s) from %s (%s: %s). A run goes ahead only when the host's clock can be "
            "checked for its day and the next and places their runs at their scheduled "
            "moments; any other run is skipped, with a CRITICAL line.",
            runs.label(), start.isoformat(), type(exc).__name__, exc,
        )
        return False
    if skipped:
        logging.critical(
            "config.SCHEDULER_RUN_TIMES (%s) names a wall time its zone skips at a "
            "clock change (%s), so no host's clock fires those runs at their "
            "scheduled instant. Move config.SCHEDULER_RUN_TIMES off the clock "
            "change. The daemon still fires %s.",
            runs.label(), ", ".join(skipped), _host_clock_label(),
        )
    if mismatch is not None:
        d, at_time, fired, scheduled = mismatch
        logging.critical(
            "The host's clock does not keep config.SCHEDULER_RUN_TIMES (%s): on "
            "%s the %s run fires at %s UTC, not %s UTC, so the bot would trade at "
            "other hours than the ones set. From the day before such a run, every "
            "run is skipped, each with a CRITICAL line, for as long as the host's "
            "clock does not keep the zone (the daemon checks each day's runs and the "
            "next day's on every poll between runs, about once a minute, and at the "
            "start of every run); set the host's time zone to %s, or change "
            "config.SCHEDULER_RUN_TIMES. %s",
            runs.label(), d.isoformat(), at_time, f"{fired:%Y-%m-%d %H:%M}",
            f"{scheduled:%Y-%m-%d %H:%M}", runs.timezone, _zone_sources(),
        )
    if skipped or mismatch is not None:
        return False
    logging.info(
        "The host's clock keeps config.SCHEDULER_RUN_TIMES (%s) for the next %d days.",
        runs.label(), _HOST_CLOCK_CHECK_DAYS,
    )
    return True


def _host_clock_keeps_runs(today: date | None = None) -> bool:
    """
    Say whether the host's clock fires the runs of today and tomorrow at their scheduled moments.

    `schedule` fires each run when the host's clock reads its time, so once
    the host's time zone is changed (the computer set to another zone while
    the daemon runs, say), runs fire at other moments than
    SCHEDULER_RUN_TIMES names, and the bot would trade at hours nobody set.
    main() calls this on every poll between runs (about once a minute; no
    poll runs while a run is in progress, which can last up to
    SCHEDULER_JOB_TIMEOUT_SECONDS of the computer's awake time), so such a
    change is logged at the next poll, and run_job() calls it at the start
    of every run, which it skips, starting and recording nothing, while
    this is False. It checks the runs of `today` and the following days,
    _HOST_CLOCK_POLL_DAYS in all (_host_clock_mismatch), for the host's
    mismatches only: a wall time the schedule's zone itself skips at a clock
    change (02:00 on the spring day, for the shipped schedule) is ignored,
    since no host can fire it at its moment and the startup check
    (_host_clock_realises_run) already names it. It fails closed: when the
    zone cannot be resolved, or a date or the host's clock cannot be read,
    the answer is False, so no real-money run starts on a clock that cannot
    be checked.

    It logs one CRITICAL when the answer turns False (on the first call
    too): on a mismatch it names the first mismatched run, its two UTC
    moments and where the two read their zone rules (_zone_sources); when
    the clock cannot be checked, it names the error instead. It logs one
    INFO when the answer turns True again, saying any run time already due
    starts now and naming the earliest run time still to come (the
    soonest next_run among `schedule`'s jobs that is later than now); the
    same answer twice in a row logs nothing, so the polls between runs do
    not fill the log. The last answer is kept in _host_clock_kept.

    Args:
        today (date | None): The first date checked. Defaults to
            date.today() on the host's clock.

    Returns:
        bool: True when every run checked lands at its scheduled moment.
            Never raises.
    """
    global _host_clock_kept
    runs = SCHEDULER_RUN_TIMES
    problem = ""  # the CRITICAL line's text, when the answer is False
    try:
        start = today if today is not None else date.today()
        # The runs of this day and the next, the host's clock against the schedule
        mismatch, _skipped = _host_clock_mismatch(start, _HOST_CLOCK_POLL_DAYS)
    except Exception as exc:
        # Broad on purpose: a clock that cannot be checked counts as one that
        # does not keep the schedule (no real-money run on it), and this check
        # must never stop the daemon
        kept = False
        problem = (f"The host's clock could not be checked against "
                   f"config.SCHEDULER_RUN_TIMES ({runs.label()}): {type(exc).__name__}: "
                   f"{exc}. Every run is skipped, starting nothing, until it can be")
    else:
        kept = mismatch is None
        if mismatch is not None:
            d, at_time, fired, scheduled = mismatch
            problem = (f"The host's clock does not keep config.SCHEDULER_RUN_TIMES "
                       f"({runs.label()}): on {d.isoformat()} the {at_time} run fires at "
                       f"{fired:%Y-%m-%d %H:%M} UTC, not {scheduled:%Y-%m-%d %H:%M} UTC. "
                       f"Every run is skipped, starting nothing, until the host's time zone "
                       f"keeps {runs.timezone} again; set it to {runs.timezone}. "
                       f"{_zone_sources()}")
    if not kept and _host_clock_kept is not False:
        logging.critical("%s", problem if problem.endswith(".") else f"{problem}.")
    elif kept and _host_clock_kept is False:
        # A run time the host's clock passed while it was off came due, was
        # skipped, and was moved to the next day by `schedule`. A job already
        # due (one that came due since the last poll) fires at this poll, so
        # the next run time named is the earliest one still to come
        now = datetime.now()
        upcoming = [job.next_run for job in schedule.get_jobs()
                    if job.next_run is not None and job.next_run > now]
        next_run = min(upcoming, default=None)
        logging.info(
            "The host's clock keeps config.SCHEDULER_RUN_TIMES (%s) again, so runs go "
            "ahead: any run time already due starts now, and the next one comes at %s on "
            "the host's clock. A run time the host's clock passed while it was off was "
            "skipped then and comes due again the next day.",
            runs.label(),
            f"{next_run:%Y-%m-%d %H:%M}" if next_run is not None else "none registered",
        )
    _host_clock_kept = kept
    return kept


def _most_recent_slot(now: datetime) -> datetime:
    """
    Compute the latest run time ("slot") at or before `now`, on the host's clock.

    run_job() records it in scheduler_state.json, and _maybe_catch_up() uses
    it to find the slot that should already have a recorded run.

    Args:
        now (datetime): Naive local datetime to evaluate against.

    Returns:
        datetime: The most recent slot that should already have fired (naive,
            local, seconds/microseconds zeroed): today's latest run time at or
            before `now`, or yesterday's last run time when `now` is before
            today's first.
    """
    today = [now.replace(hour=hour, minute=minute, second=0, microsecond=0)
             for hour, minute in SCHEDULER_RUN_TIMES.times]
    passed = [slot for slot in today if slot <= now]
    if passed:
        # The times are earliest first, so the last one passed is the latest
        return passed[-1]
    # Before today's first run time: yesterday's last slot
    return today[-1] - timedelta(days=1)


def _load_state() -> dict | None:
    """
    Load the persisted scheduler state, tolerating absence or corruption.

    Returns None whenever the file can't be trusted to represent a real
    prior run — missing, unreadable, not valid JSON, or missing/unparseable
    `last_slot`. This is deliberately the same outcome as "no prior run is
    known": a corrupt state file must not silently suppress the BS-17
    catch-up check.

    The scheduler writes `last_slot` on the host's clock with no time zone
    (_save_state). One that carries a zone ("+00:00", "Z") was edited by
    hand, and comparing it with a slot, which has no zone, would raise
    TypeError in every run and in the startup catch-up. Such a value is
    read on the host's clock instead (converted to the host's zone, then
    the zone dropped; a moment too near the ends of the calendar to convert
    keeps its own wall time, with the zone dropped), stored back in the
    returned dict's `last_slot`, and marked with `last_slot_had_zone` =
    True, with one ERROR on each read naming the file and the value, and
    saying so when the value could not be converted, or when it is later
    than now (every slot up to it then counts as already run, so no
    ordinary run starts before it). _maybe_catch_up() counts a marked
    record as a recorded run, so it starts no catch-up run for a missed
    slot (a blind run is still retried); the first run for a slot later
    than the recorded one rewrites the file with no zone. Only this
    function sets the mark: a `last_slot_had_zone` key in the file itself
    is dropped.

    The two optional numeric keys, `retries` and `exit_code`, get a WARNING
    of their own (DR-24), but degrade IN PLACE rather than discarding the
    whole state the way an unparseable `last_slot` does: a non-int `retries`
    (a hand-edited string, `null`) is read as 0, and a present-but-non-int
    `exit_code` is read as None. `_maybe_catch_up` compares `retries` with
    `<`, which would raise TypeError on a string or null. A corrupt
    `exit_code` would only ever compare unequal to `EXIT_NO_TRADEABLE_SHARDS`
    via `==`, so it is typed here so the dict always carries a typed value.
    A `retries` key that is simply ABSENT is untouched by this and is read
    as 0 by every caller's own `.get("retries", 0)`.

    Returns:
        dict | None: The parsed state dict (guaranteed to have a `last_slot`
            that parses to a datetime with no time zone, on the host's
            clock, `last_slot_had_zone` True when the file's value carried a
            zone and absent otherwise, and int-or-absent `retries` /
            int-or-None `exit_code`), or None.
    """
    path = _state_file_path()
    if not path.exists():
        return None
    try:
        state = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        logging.warning(
            "Corrupt scheduler state file %s (%s) — treating as no prior run",
            path, exc,
        )
        return None
    if not isinstance(state, dict) or "last_slot" not in state:
        logging.warning(
            "Scheduler state file %s is missing expected fields — "
            "treating as no prior run",
            path,
        )
        return None
    # The mark is this function's alone: one typed into the file would make a
    # record with no zone count as recorded whatever its time
    state.pop("last_slot_had_zone", None)
    try:
        recorded = datetime.fromisoformat(state["last_slot"])
    except (TypeError, ValueError, OverflowError) as exc:
        logging.warning(
            "Scheduler state file %s has an unparseable last_slot (%s) — "
            "treating as no prior run",
            path, exc,
        )
        return None
    if recorded.tzinfo is not None:
        try:
            # On the host's clock, with no zone, as the scheduler writes it
            on_host_clock = recorded.astimezone().replace(tzinfo=None)
            reading = f"It is read on the host's clock, as {on_host_clock.isoformat()}"
        except (OverflowError, OSError, ValueError) as exc:
            # Too near the ends of the calendar to convert: its wall time is
            # kept, so it still counts as a recorded run rather than as no
            # record, which would start a catch-up run
            on_host_clock = recorded.replace(tzinfo=None)
            reading = (f"It could not be converted to the host's clock "
                       f"({type(exc).__name__}: {exc}), so its wall time is kept with no "
                       f"zone, as {on_host_clock.isoformat()}")
        now = datetime.now()
        later = ""
        if on_host_clock > now:
            # _slot_already_run() skips every ordinary fire up to this time
            later = (f" It is later than now ({now:%Y-%m-%d %H:%M} on the host's clock), so "
                     f"every slot up to it counts as already run: no ordinary run starts "
                     f"before it.")
        logging.error(
            "Scheduler state file %s records last_slot %r with a time zone. The scheduler "
            "writes it on the host's clock with no zone, so this value was edited by hand. "
            "%s, and it counts as a recorded run, so it starts no catch-up run for a missed "
            "slot (a blind run is still retried); the first run for a slot later than the "
            "recorded one rewrites it with no zone.%s",
            path, state["last_slot"], reading, later,
        )
        state["last_slot"] = on_host_clock.isoformat()
        state["last_slot_had_zone"] = True
    # DR-24: `retries` is compared with `<` in _maybe_catch_up, where a
    # hand-edited string or null would raise TypeError. A bad value degrades
    # to "unknown" instead — bool is a subclass of int, so True/False are
    # accepted as-is. `exit_code` is compared with `==`,
    # which never raises on a type mismatch — its guard below is typing
    # hygiene, not a crash fix, kept so the dict always carries a typed
    # value.
    if "retries" in state and not isinstance(state["retries"], int):
        logging.warning(
            "Scheduler state file %s has a non-integer retries (%r) — reading as 0",
            path, state["retries"],
        )
        state["retries"] = 0
    if state.get("exit_code") is not None and not isinstance(state["exit_code"], int):
        logging.warning(
            "Scheduler state file %s has a non-integer exit_code (%r) — reading as unknown",
            path, state["exit_code"],
        )
        state["exit_code"] = None
    return state


def _save_state(
    *,
    last_slot: datetime,
    started_at: datetime,
    finished_at: datetime | None,
    exit_code: int | None,
    retries: int = 0,
) -> None:
    """
    Persist scheduler run state atomically (tmp file + rename).

    Called twice per run_job() invocation: once to CLAIM the slot before the
    subprocess is spawned (finished_at=None, exit_code=None), and once to
    finalize it afterwards on every exit path. Same tmp+replace idiom as
    historical.py's `_save_json_cache` / `_day_store_save` — the write goes
    to a sibling temp file that is renamed over the destination, so a crash
    mid-write can never leave a truncated state file that a later run (or
    the catch-up check) would read back and trust.

    Args:
        last_slot (datetime): The run slot (a SCHEDULER_RUN_TIMES time on
            the host's clock) this run is satisfying.
        started_at (datetime): When this run began (claim time).
        finished_at (datetime | None): When this run ended, or None if the
            run has only been claimed (still in progress).
        exit_code (int | None): The subprocess exit code, or None if the run
            has only been claimed, or ended via timeout/OSError before a
            subprocess exit code existed.
        retries (int): How many blind-run retries (TS-01) preceded this
            attempt at this slot. Defaults to 0 — the ordinary first run —
            so existing callers are unaffected.
    """
    state = {
        "schema": _STATE_SCHEMA_VERSION,
        "last_slot": last_slot.isoformat(),
        "started_at": started_at.isoformat(),
        "finished_at": finished_at.isoformat() if finished_at is not None else None,
        "exit_code": exit_code,
        # Blind-run retry count for this slot (TS-01); absent in pre-existing
        # state files, which _load_state still accepts unchanged and every
        # reader treats as 0 via `.get("retries", 0)` — _load_state now also
        # degrades a PRESENT but non-int retries/exit_code to unknown
        # (0 / None) with a WARNING (DR-24), but that validation never fires
        # on this well-typed write.
        "retries": retries,
    }
    path = _state_file_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(state))
    tmp.replace(path)


def _guarded_job(
    job: Callable[..., Any],
    *args: Any,
    on_error: Any = None,
    **kwargs: Any,
) -> Any:
    """
    Invoke a scheduled job so that no exception can escape into `schedule`.

    This is the wrapper EVERY job in this module is registered through, and it
    sits at the registration boundary rather than inside any one helper on
    purpose (DR-59). `schedule.Job.run()` assigns `last_run` and calls
    `_schedule_next_run()` only AFTER `job_func()` RETURNS, so an exception
    that escapes the job leaves `next_run` in the past. main()'s poll loop
    catches it ("Scheduler tick raised — daemon continues") and keeps the
    daemon alive, but the job is still overdue — so it is re-entered on the
    very next 60 s poll tick, turning a production trading run that should
    come once at its run time into a once-a-minute one for as long as the
    fault persists. The same mechanism defeats the blind-retry one-shot
    contract: _blind_retry signals "run me once" by RETURNING
    schedule.CancelJob, and a retry that raises never returns, so it is never
    deregistered AND the SCHEDULER_BLIND_MAX_RETRIES cap — carried solely on
    the `retries` argument each attempt hands its successor — never advances.

    Catching here covers every escape path a job has (a state-file OSError
    from the slot claim or finalize, an undecodable child stream out of
    communicate()'s text=True decoding, anything added later), which is
    exactly why the guard is not buried in one of them. The individual
    helpers keep their current semantics: in particular _save_state() still
    raises, so a failed slot CLAIM still prevents the subprocess spawn.

    KeyboardInterrupt and SystemExit are NOT subclasses of Exception and are
    deliberately not caught: a stop request (Ctrl-C, SIGTERM or SIGHUP) must
    still stop the daemon. run_job() holds a stop while it works on a run
    and raises it as KeyboardInterrupt once that run has ended and been
    recorded, even when the job raised an error meanwhile (_HeldStops logs
    that error).

    Args:
        job (Callable[..., Any]): The job to invoke. `schedule`'s
            `.do(_guarded_job, job, *args, **kwargs)` forwards everything
            after the first argument straight through to this call.
        *args (Any): Positional arguments forwarded to `job`.
        on_error (Any): The value to return when `job` raises. Defaults to
            None. A one-shot job passes `schedule.CancelJob` here so that a
            RAISING attempt still deregisters itself — `schedule` decides
            that on the value returned from this wrapper, not on the identity
            of the registered function. Keyword-only, so it can never collide
            positionally with a job's own arguments; it does, however, RESERVE
            that name — a future job function with its own `on_error` keyword
            would have it consumed here instead of forwarded. Neither
            `run_job` nor `_blind_retry` has one.
        **kwargs (Any): Keyword arguments forwarded to `job`.

    Returns:
        Any: Whatever `job` returned, or `on_error` if it raised. The raising
            case is logged once, with traceback, at ERROR level.
    """
    try:
        return job(*args, **kwargs)
    except Exception:
        # Deliberately says only what is true of BOTH registrations: the
        # recurring daily job is rescheduled for its next day, while a
        # raising blind retry is deregistered by on_error=CancelJob and
        # its retry chain for this slot ends. Claiming "the next scheduled
        # fire is unaffected" would read, after a failing retry, as though
        # another retry were still queued.
        logging.exception(
            "Scheduled job %s raised — this attempt is abandoned; "
            "the daemon keeps polling.",
            getattr(job, "__name__", job),
        )
        return on_error


def _slot_already_run(slot: datetime) -> bool:
    """
    Say whether scheduler_state.json already records a run for `slot` (or a later one).

    `schedule` fires every overdue job in one poll tick, and two jobs that
    fire together would take the same slot (_most_recent_slot reads the wall
    clock). That happens when the host sleeps (or the daemon is paused)
    through two run times, and on the spring clock-change day, when the clock
    jumps past a run time (02:00 Pacific) and that run's job comes due
    together with the next one (_skipped_run_due_at). run_job() calls this
    for an ordinary fire (retries == 0) so the second one does not trade
    again: one scheduled run per slot. The skip's log line names which of the
    two causes it was. A blind-run retry never asks, since it re-runs a slot
    on purpose. An unreadable state file reads as "not run". A last_slot a
    hand edit gave a time zone is compared on the host's clock, as
    _load_state() converts it, so it never raises TypeError here.

    Args:
        slot (datetime): The slot the run would claim (naive, host clock).

    Returns:
        bool: True when the recorded last_slot is at or after `slot`; the
            skip is logged at INFO.
    """
    state = _load_state()
    if state is None:
        return False
    recorded = datetime.fromisoformat(state["last_slot"])
    if recorded < slot:
        return False
    skipped_time = _skipped_run_due_at(slot)
    if skipped_time is not None:
        logging.info(
            "Scheduler: the %s slot already has a recorded run (last slot %s), so this "
            "fire is skipped — one scheduled run per slot (the clock change skipped "
            "the %s run time today, so that run's job came due together with this "
            "one and ran first, for this slot).",
            slot.isoformat(), recorded.isoformat(), skipped_time,
        )
    else:
        logging.info(
            "Scheduler: the %s slot already has a recorded run (last slot %s), so this "
            "fire is skipped — one scheduled run per slot (two run times passed while "
            "the host slept or the daemon was paused).",
            slot.isoformat(), recorded.isoformat(),
        )
    return True


def _skipped_run_due_at(slot: datetime) -> str | None:
    """
    Name the run time a clock change skipped on `slot`'s date whose job comes due at `slot`.

    On the spring clock-change day the host's clock never reads a run time
    inside the skipped hour, so that run's job is overdue at the next run
    time and fires in the same poll tick as the next run's job. This finds
    that skipped run time: on `slot`'s date, earlier than `slot`, skipped by
    the change (ScheduledRun.clock_change), with no run time between it and
    `slot` that the clock did read. _slot_already_run() uses it only to word
    its log line, so it never raises.

    Args:
        slot (datetime): The slot being claimed (naive, host clock).

    Returns:
        str | None: The skipped run time as "HH:MM", or None when no skipped
            run time comes due at `slot` (or the zone cannot be read).
    """
    try:
        found = None
        for run in SCHEDULER_RUN_TIMES.on(slot.date()):
            if (run.hour, run.minute) >= (slot.hour, slot.minute):
                break
            # A run time the clock read resets the search: its own job fired
            # on time, so only skipped times after it come due at `slot`
            if run.clock_change(slot.date()) == "skipped":
                found = found or run.at_time()
            else:
                found = None
        return found
    except Exception:
        # Broad on purpose: this only words a log line, and must never stop
        # run_job() from deciding the slot
        return None


def _check_last_data_pull(pull: subprocess.Popen) -> None:
    """
    Log a WARNING if the last data pull failed, and stop it if it still runs.

    A pull ends itself after config.DATA_PULL_TIME_LIMIT_SECONDS, long before
    the next one is due, so one still running is stuck. It only reads from
    Kalshi and puts whole files in place, so killing it loses nothing but
    its unfinished download. The wait for it to end is
    config.DATA_PULL_KILL_WAIT_SECONDS at most.

    Args:
        pull (subprocess.Popen): The pull, as _start_data_pull started it.
    """
    ended = pull.poll()
    if ended is None:
        pull.kill()
        try:
            pull.wait(timeout=config.DATA_PULL_KILL_WAIT_SECONDS)
            stopped = "it was stopped"
        except subprocess.TimeoutExpired:
            stopped = "it has been told to stop but has not yet"
        logging.warning("The last data pull (process %d) was still running: %s", pull.pid, stopped)
    elif ended != 0:
        try:
            printed = config.DATA_PULL_ERRORS_FILE.read_text(errors="replace")
        except OSError:
            printed = ""
        logging.warning(
            "The last data pull failed (exit %d); %s says why. Live runs are not affected.%s",
            ended, config.DATA_PULL_LOG_FILE.name,
            f" It printed:\n{printed[-_PRINTED_ERRORS_LOGGED:]}" if printed else "")


def _start_data_pull() -> None:
    """
    Start one hourly data pull (data_pull.py), if config.HOURLY_DATA_PULL_ENABLED is on.

    run_job() calls this last, after a run that ended with exit code 0 has
    been recorded. The pull is a program of its own, in a session of its own:
    the scheduler does not wait for it, reads nothing from it, and goes back
    to its schedule. Whatever goes wrong here is one WARNING, never an error
    in the scheduler.
    """
    global _data_pull
    if not config.HOURLY_DATA_PULL_ENABLED:
        return
    try:
        last, _data_pull = _data_pull, None
        if last is not None:
            _check_last_data_pull(last)
        # What the pull prints as it crashes; its own log is a separate file.
        # The file starts empty, and the pull keeps it open after this block
        with open(config.DATA_PULL_ERRORS_FILE, "wb") as errors:
            _data_pull = subprocess.Popen(
                [sys.executable, "-m", "kalshi_betting.data_pull"],
                cwd=str(PROJECT_ROOT), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=errors, start_new_session=True)
        logging.info("Started a data pull (process %d); its log is %s",
                     _data_pull.pid, config.DATA_PULL_LOG_FILE.name)
    except Exception as exc:
        logging.warning("Could not start a data pull (%s: %s). Live runs are not affected",
                        type(exc).__name__, exc)


def run_job(retries: int = 0) -> None:
    """
    Execute a single production arbitrage bot run as an isolated subprocess.

    Spawns `python -m kalshi_betting.main --mode prod` using the same Python
    interpreter that is running this scheduler. Running in a subprocess isolates
    any unhandled exceptions in the bot from the scheduler process — a crash in
    one run does not prevent future runs from being triggered. A hung run
    blocks the daemon, which starts no other run while it waits, until the
    run ends or SCHEDULER_JOB_TIMEOUT_SECONDS of the computer's awake time
    have passed; it is killed then. With hourly runs, the runs that came due
    meanwhile fire back to back at the next poll, and only the first starts
    a run (_slot_already_run).

    The run starts in its own session, so a Ctrl-C in the scheduler's
    terminal, or closing that terminal, never reaches it. A stop request
    (Ctrl-C, SIGTERM or SIGHUP) does not stop it either: from this
    function's start until the run has ended and been recorded, stops are
    held, never raised (_HeldStops). A stop already held when this function
    checks, just before it claims the slot, starts nothing. One that comes
    after that check, even while the slot is claimed or the run record is
    written (two small file writes), lets the run start and finish:
    _wait_for_run() logs a WARNING about the stop while the run goes on,
    this function records the run as it records any run, and leaving the
    held block then raises KeyboardInterrupt, so the daemon stops (main()
    catches it). Only the time limit ever kills a run.

    First of all it checks the host's clock (_host_clock_keeps_runs): while
    that clock places the runs of today or tomorrow at other moments than
    SCHEDULER_RUN_TIMES names (the host's time zone was changed, say), or
    cannot be checked, the run is skipped with a CRITICAL line naming its
    slot, before anything is claimed, recorded or started. That one check
    covers an ordinary fire, a blind-run retry and the startup catch-up
    alike.

    Claims its slot (_most_recent_slot) in scheduler_state.json before spawning the
    subprocess, and finalizes that record on every exit path — success,
    nonzero exit, timeout, or OSError (BS-17). See this module's Notes for
    why claiming happens up front. An ordinary fire (retries == 0) whose slot
    already has a recorded run returns at once, spawning nothing
    (_slot_already_run): the jobs of all the run times a sleep spanned fire
    on waking, and only the first may trade.

    Logs the subprocess's stdout unconditionally (whether the run succeeded or
    failed). Its stderr is logged only on the catch-all failure branch (an
    exit code that is none of the EXIT_* codes) and on TimeoutExpired; every
    EXIT_* branch logs its message without stderr. All of that re-logged
    output lands in THIS daemon's log (kalshi_scheduler.log), while the bot's
    own log lines go to kalshi_arb.log through the subprocess's own handler.
    The exit code is mapped to a distinct log level/message per the EXIT_*
    contract in config.py (BS-14), so a low-balance skip, and a run with
    trades, sales or collateral transfers needing manual review, each read
    differently from a clean run in this log, which is the only log this
    scheduler process writes. EXIT_TIME_SERIES_SKIPPED (the run
    could not tell which ladders the account holds, so it bought no pair) is
    an ERROR that still counts the slot as done. EXIT_RUN_IN_PROGRESS (another
    live trading run, or the V2 probe, held the live-run lock) counts the slot
    as done too and
    is never retried: a WARNING naming that run (run_lock.holder), or an
    ERROR when it has held the lock for over SCHEDULER_JOB_TIMEOUT_SECONDS or
    its start is not recorded, since it may then be hung and every scheduled
    run stops the same way until it ends.

    A subprocess.TimeoutExpired's stdout/stderr are decoded before logging
    (BS-16 — see _decode()), and both streams are logged (stderr holds the
    hung run's traceback). A bare OSError from starting the run
    (subprocess.Popen itself; BS-31 — e.g. the interpreter can't be spawned)
    is logged with a specific message and does not escape this function.

    EXIT_NO_TRADEABLE_SHARDS (TS-01, VI-02) is the one code that does NOT
    satisfy the slot: it means nothing was scanned at all — an
    exchange-wide halt, or an ingest that came back empty for a cause
    /exchange/status could not name — and the bot trades only at its
    scheduled runs, so letting it stand would cost that run. Which of the two fired is
    named in kalshi_arb.log by the subprocess, not here: this daemon sees only
    the exit code, so its own messages must not claim one cause over the
    other. That branch registers a one-shot retry on the `schedule` library's
    global scheduler, SCHEDULER_BLIND_RETRY_SECONDS out, and the retry
    re-enters this function with `retries` incremented. The cap lives HERE,
    not in the caller: a retried run that exits 30 again schedules its own
    successor, so SCHEDULER_BLIND_MAX_RETRIES can only be enforced by the
    argument each attempt carries. That retry is registered through
    _guarded_job with on_error=schedule.CancelJob, so an attempt that RAISES
    still deregisters itself instead of becoming a recurring job that never
    advances the count (DR-59).

    Last, once a run that ended with exit code 0 is recorded, and unless a
    stop is held, it starts one hourly data pull when that setting is on
    (_start_data_pull, which never raises and does not wait for the pull).

    This function may raise: the slot CLAIM's _save_state() comes before the
    run starts, the finalizing _save_state() after it ends, and
    communicate() decodes a text=True run's output strictly. That is
    deliberate — a failed claim must prevent the spawn — and it is why
    every registration of this function goes through _guarded_job(), which
    keeps an escaping exception from freezing the job's next_run (DR-59).

    Args:
        retries (int): How many blind-run retries have already been spent on
            this slot. 0 for the ordinary scheduled fire and for a
            catch-up of a never-attempted slot; greater than 0 only when
            _blind_retry or _maybe_catch_up is re-running a slot that a blind
            run left unsatisfied. Persisted into scheduler_state.json so the
            count survives a daemon restart.

    Returns:
        None

    Raises:
        KeyboardInterrupt: When a stop request was held: once the run has
            ended and been recorded, or, starting nothing, when it came
            before the slot was claimed. An error raised while a stop was
            held is logged with its traceback, and this is raised in its
            place.
        OSError: When the slot's claim or its finalizing write fails, or
            when reading the run's output fails (not expected; the with
            block then waits for the run to end before this is raised).
        UnicodeDecodeError: When the run's output is not text in the
            locale's encoding.
    """
    # Hold every stop request from here until the run has ended and been
    # recorded, so none breaks into the run's start, the wait for it or its
    # bookkeeping. Leaving the block puts the handlers back, then raises a
    # held stop as KeyboardInterrupt (_HeldStops)
    with _HeldStops() as held:
        started_at = datetime.now()
        slot = _most_recent_slot(started_at)
        # Start no run while the host's clock places a run of today or
        # tomorrow at another moment than the schedule names, or cannot be
        # checked. Checked before anything is claimed or recorded, so a
        # skipped slot stays unclaimed
        if not _host_clock_keeps_runs():
            logging.critical(
                "Scheduler: the run for the %s slot is skipped: the host's clock places a "
                "run of today or tomorrow at another moment than config.SCHEDULER_RUN_TIMES "
                "names, or cannot be checked against it (the CRITICAL logged when this "
                "began says which, and what to fix). Nothing was started and the slot is "
                "not recorded.",
                slot.isoformat(),
            )
            return
        if retries == 0 and _slot_already_run(slot):
            return
        if held.signals:
            # A stop came before the slot is claimed: claim nothing and start
            # nothing (leaving the block raises the stop)
            return
        logging.info("Scheduler: starting scheduled arbitrage scan.")
        # Claim the slot before spawning, so a crash/timeout/OSError mid-run
        # still leaves a recorded attempt for this slot — otherwise the startup
        # catch-up check would see no record at all and re-run it on every
        # restart until one attempt happens to finish cleanly.
        _save_state(last_slot=slot, started_at=started_at, finished_at=None,
                    exit_code=None, retries=retries)
        # What the dashboard's run table and the defaults server's attention
        # banner read: this record, and the result the run writes beside it
        record_path, record = _new_run_record()
        _write_run_record(record_path, record)
        result_path = record_path.with_suffix(".result.json")

        try:
            # sys.executable: the run uses the same Python environment (venv,
            # conda) as the scheduler, from the project root so main.py's
            # relative paths resolve. In its own session (start_new_session),
            # so a Ctrl-C in the scheduler's terminal, or closing that
            # terminal, reaches the scheduler only, never the run, so neither
            # can stop a run between its two legs. It reads no input; its
            # output comes back on two pipes
            proc = subprocess.Popen(
                [sys.executable, "-m", "kalshi_betting.main", "--mode", "prod",
                 "--result-file", str(result_path)],
                cwd=str(PROJECT_ROOT),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
        except OSError as exc:
            logging.error("Failed to spawn bot subprocess: %s", exc)
            _write_run_record(record_path, record, exit_code=None,
                              error=f"could not be started: {exc}")
            _save_state(
                last_slot=slot, started_at=started_at,
                finished_at=datetime.now(), exit_code=None, retries=retries,
            )
            return

        # The with block closes the run's two pipes once it has ended, on
        # every path: the daemon runs for months and must not leak them
        with proc:
            # Wait for the run to end, logging any stop held meanwhile,
            # killing the run only at the time limit
            end = _wait_for_run(proc, held)

        if end.exit_code is None:
            # Killed at the time limit, so the run has no exit code of its own
            logging.error(
                "Job killed after %ds timeout.\nPartial stdout:\n%s\nPartial stderr:\n%s",
                SCHEDULER_JOB_TIMEOUT_SECONDS, end.stdout, end.stderr,
            )
            _write_run_record(record_path, record, exit_code=None,
                              error="stopped at the scheduler's time limit")
        else:
            _write_run_record(record_path, record, exit_code=end.exit_code, error=None)

            if end.stdout:
                logging.info("stdout:\n%s", end.stdout)

            if end.exit_code == EXIT_OK:
                logging.info("Job completed successfully.")
            elif end.exit_code == EXIT_SKIPPED_LOW_BALANCE:
                logging.warning("Job skipped: balance below minimum — no trades attempted.")
            elif end.exit_code == EXIT_TRADES_NEED_ATTENTION:
                logging.error(
                    "Job completed but one or more trades, sales or collateral transfers "
                    "need MANUAL REVIEW — check kalshi_arb.log and trade_log.xlsx.",
                )
            elif end.exit_code == EXIT_TIME_SERIES_SKIPPED:
                # Slot done: the run scanned the markets, and a retry would most
                # likely meet the same problem
                logging.error(
                    "Job bought NO pair (exit %d): the run could not tell which ladders "
                    "the account already holds (a held market could not be identified, "
                    "or the list of the account's positions was cut short or could not "
                    "back Kalshi's value of the open positions). The slot counts as done "
                    "— see the ERROR in kalshi_arb.log that says which.",
                    end.exit_code,
                )
            elif end.exit_code == EXIT_RUN_IN_PROGRESS:
                # Slot done, never retried: another real-money run, or the V2
                # probe, held the live-run lock. The lock file's record names it
                holder = run_lock.holder()
                age = holder.age_seconds()
                # How to finish the V2 probe, when it is the holder (it names
                # itself in the record); empty for a live run of main.py
                note = holder.waiting_note()
                probe = f" {note[0].upper()}{note[1:]}." if note else ""
                if age is not None and age <= SCHEDULER_JOB_TIMEOUT_SECONDS:
                    logging.warning(
                        "Job did not trade (exit %d): another live trading run on this "
                        "machine was in progress (%s). The slot counts as done and is not "
                        "retried, so this hour's sales and buys are left to the next "
                        "scheduled run.%s",
                        end.exit_code, holder.describe(), probe,
                    )
                else:
                    logging.error(
                        "Job did not trade (exit %d): the run holding the live-run lock (%s) "
                        "has been running for over %d s, or its start is not recorded — it "
                        "may be hung or stopped. No trade was made for this slot, and every "
                        "scheduled run will stop the same way until that run ends. Before "
                        "stopping it, check the account in the Kalshi UI: a run stopped "
                        "mid-trade can leave a leg unhedged.%s",
                        end.exit_code, holder.describe(), SCHEDULER_JOB_TIMEOUT_SECONDS, probe,
                    )
            elif end.exit_code == EXIT_NO_TRADEABLE_SHARDS:
                # Not a satisfied slot: nothing was scanned (TS-01, VI-02). The exit
                # code does not say WHICH cause fired, so neither does this message —
                # the subprocess logs that sentence into kalshi_arb.log.
                if retries < SCHEDULER_BLIND_MAX_RETRIES:
                    logging.warning(
                        "Job scanned nothing (exit %d): every advertised exchange shard was "
                        "trading-inactive, or the market ingest came back empty — "
                        "kalshi_arb.log names which. The slot is NOT satisfied — "
                        "retrying in %d s (attempt %d of %d).",
                        end.exit_code, SCHEDULER_BLIND_RETRY_SECONDS,
                        retries + 1, SCHEDULER_BLIND_MAX_RETRIES,
                    )
                    # One-shot job on the schedule library's global scheduler; it
                    # cancels itself when it fires (see _blind_retry), and the next
                    # attempt decides for itself whether to schedule another.
                    # Registered through _guarded_job with on_error=CancelJob so a
                    # RAISING retry still deregisters itself (DR-59): `schedule`
                    # cancels on the value RETURNED to it, and a retry that raises
                    # returns nothing — it would stay registered, re-fire every poll
                    # tick, and never advance the SCHEDULER_BLIND_MAX_RETRIES count,
                    # which rides solely on the `retries` argument below.
                    schedule.every(SCHEDULER_BLIND_RETRY_SECONDS).seconds.do(
                        _guarded_job, _blind_retry, retries + 1,
                        on_error=schedule.CancelJob,
                    )
                else:
                    logging.error(
                        "Job scanned nothing on %d attempts: every advertised exchange "
                        "shard stayed trading-inactive, or the market ingest kept coming "
                        "back empty — giving up on this slot; check the exchange status "
                        "and kalshi_arb.log, which names the cause.",
                        retries + 1,
                    )
            else:
                logging.error("Job failed (exit %d):\n%s", end.exit_code, end.stderr)

        # Finalize the slot: its exit code, or None for a run killed at the time limit
        _save_state(
            last_slot=slot, started_at=started_at,
            finished_at=datetime.now(), exit_code=end.exit_code, retries=retries,
        )
        if end.exit_code == EXIT_OK and not held.signals:
            _start_data_pull()


def _blind_retry(retries: int) -> type[schedule.CancelJob]:
    """
    One-shot retry of a blind run (TS-01).

    Returning schedule.CancelJob removes this job after it fires, so the retry
    never recurs on its own; run_job decides whether to schedule another and
    enforces SCHEDULER_BLIND_MAX_RETRIES.

    Args:
        retries (int): The attempt number this retry represents — passed
            straight through to run_job, which persists it and uses it to
            enforce the cap.

    Returns:
        schedule.CancelJob: The library's sentinel meaning "deregister me".
    """
    run_job(retries=retries)
    return schedule.CancelJob


def _maybe_catch_up(now: datetime | None = None) -> None:
    """
    Run a catch-up job now if the latest run slot has no recorded run, or
    its last run was blind and the blind-retry cap is not yet used up.

    `schedule` fires only while this process polls, so a slot that passes
    while the daemon is down would otherwise be skipped. main() calls this
    once at startup, through _startup_catch_up(), after it has registered
    the run jobs. A blind run (one that exited EXIT_NO_TRADEABLE_SHARDS) is
    re-run with `retries + 1`, sharing run_job's SCHEDULER_BLIND_MAX_RETRIES
    cap; a run that failed any other way counts as done and is not re-run.
    A last_slot a hand edit gave a time zone (_load_state marks it
    `last_slot_had_zone`) counts as a recorded run whatever its time, so it
    never starts a catch-up run on a record that cannot be trusted; the
    blind-run rule still applies to it. The run itself goes through
    run_job(), which starts nothing while the host's clock does not keep the
    schedule's zone.

    Args:
        now (datetime | None): Override for the current local time, for
            testing. Defaults to datetime.now().

    Returns:
        None
    """
    now = now if now is not None else datetime.now()
    slot = _most_recent_slot(now)
    state = _load_state()
    # A record a hand edit gave a time zone is never stale: _load_state has
    # read it on the host's clock, but when it was edited is unknown
    stale = state is None or (
        not state.get("last_slot_had_zone")
        and datetime.fromisoformat(state["last_slot"]) < slot
    )
    # A slot finalized by a blind run is not satisfied (TS-01): re-run it on
    # daemon start, under the same bounded retry count run_job applies. A
    # pre-existing state file has no "retries" key, which reads as 0; a
    # PRESENT but corrupt retries/exit_code has already been degraded to a
    # typed value (0 / None) by _load_state (DR-24), so the `<` and `==`
    # below never see anything but an int or None.
    blind = (
        state is not None
        and state.get("exit_code") == EXIT_NO_TRADEABLE_SHARDS
        and state.get("retries", 0) < SCHEDULER_BLIND_MAX_RETRIES
    )
    if stale or blind:
        logging.warning(
            "Most recent run slot (%s on the host's clock; runs are at %s) has no %s "
            "run — starting a catch-up run now (the host-clock check may still skip it)",
            slot.isoformat(), SCHEDULER_RUN_TIMES.times_label(),
            "recorded" if stale else "successful (blind-run)",
        )
        run_job(retries=0 if stale else state.get("retries", 0) + 1)


def _startup_catch_up() -> None:
    """
    Run _maybe_catch_up() and never let it take the daemon down.

    main() calls this once at startup, after registering the run jobs, so a
    run time that passes while the catch-up run is going fires as soon as
    that run ends. It must still never raise: an exception escaping here
    would end main() before its poll loop, and the registered jobs would
    never fire. _load_state() degrades a corrupt state file before it gets
    here: an unreadable file reads as no prior run, a non-integer `retries`
    or `exit_code` as 0 or None (DR-24), and a `last_slot` with a time zone
    is read on the host's clock. This guard is the backstop for
    whatever else _maybe_catch_up() might raise: it logs the error with its
    traceback and returns. A stop request (KeyboardInterrupt) is not an
    Exception, so it goes on to main(), which stops. It is its own function
    so the guard can be tested without entering main()'s poll loop.

    Returns:
        None
    """
    try:
        _maybe_catch_up()
    except Exception:
        logging.exception("Startup catch-up check raised — daemon continues")


def _check_live_defaults() -> None:
    """
    Log an ERROR at daemon start when the scheduled runs would refuse to start.

    A live run exits 2 when no live defaults are saved or the saved file is
    refused. The daemon says so as soon as it starts, naming the fix, rather
    than only after the next scheduled run has spent its slot: for a missing
    file, the checkout (PROJECT_ROOT) the defaults must be saved in, since the
    runs it spawns read the file there; for one an older version saved
    (LiveDefaultsOutdated), that it must be saved again through the defaults
    server, whose pages offer its settings in their new form; for any other
    refused one, that it must be fixed, or deleted before new defaults are
    saved (the defaults server will not save over it).

    Saved defaults in model mode (a pinned model file in place of k) are
    traded by every scheduled run, with real money: when the pinned file
    cannot be used (config.check_model_pin: missing, changed, not in the
    models folder's list, or trained under other library versions), every
    run exits 2 before any request, and an ERROR names the problem and its
    fix (train the models again and save the defaults again with the new
    file on the Trading tab, or turn model-based trading off there);
    otherwise an INFO line names the model the runs will trade with.
    Nothing is logged when usable defaults out of model mode are saved.

    Returns:
        None

    Raises:
        Nothing: any exception from the read is logged as an ERROR instead,
            so the daemon still registers its run jobs.
    """
    try:
        # The one read the daemon makes of the saved defaults; main.py reads
        # them again, itself, on every run it spawns
        saved = read_saved_live_defaults()
    except LiveDefaultsOutdated as exc:
        # Saved by an older version: one save through the defaults server
        # replaces it, so it is neither to be fixed by hand nor deleted
        logging.error("The saved live defaults are out of date (%s): every scheduled run "
                      "will exit 2 until they are saved again through the defaults server "
                      "(./start_dashboard.sh, run in %s); do not delete the file", exc,
                      PROJECT_ROOT)
        return
    except Exception as exc:     # a refused file, or anything unexpected
        # The defaults server will not save over a refused file, so it must be
        # fixed, or deleted before new defaults are saved
        logging.error("The saved live defaults are refused (%s): every scheduled run "
                      "will exit 2 until the file is fixed, or deleted and saved again", exc)
        return
    if saved is None:
        # Name the checkout: the runs this daemon spawns read the file there, so
        # defaults saved from any other checkout (a worktree, say) do not count
        logging.error("No live defaults are saved in %s (the checkout this daemon runs): "
                      "every scheduled run will exit 2 until they are — save them from "
                      "that directory with ./start_dashboard.sh --seed (or python3 -m "
                      "kalshi_betting.defaults_server --seed), or in the dashboard's "
                      "Trading tab (./start_dashboard.sh)", PROJECT_ROOT)
        return
    if saved.model is not None:
        # The pinned model file first: a run in model mode loads it and exits
        # 2 when it cannot be used, so its fix is named on its own
        try:
            # config's one check of a pinned model file: None when it can be used
            problem = check_model_pin(saved.model)
        except Exception as exc:     # anything unexpected while reading the models folder
            # The daemon must still register its run jobs, so the check's own
            # failure is the problem named
            problem = f"it could not be checked: {type(exc).__name__}: {exc}"
        if problem is not None:
            logging.error("The saved live defaults pin the model file %s, which cannot be "
                          "used (%s): every run in model mode will exit 2 until the models "
                          "are trained again (python3 -m kalshi_betting.model_lab, run in %s) "
                          "and the live defaults are saved again with the new file on the "
                          "dashboard's Trading tab, or model-based trading is turned off "
                          "there", saved.model.file, problem, PROJECT_ROOT)
            return
        # Every scheduled run trades real money at this model's chances
        logging.info("The saved live defaults turn model-based trading on: every scheduled "
                     "run trades real money at the chances %s (%s) gives each pair",
                     MODEL_NAMES[saved.model.kind], saved.model.file)


def _setup_logging(log_path: pathlib.Path, *, console: bool = True) -> None:
    """
    Configure root logging with both a console handler and a rotating file
    handler.

    Same SHAPE as kalshi_betting.main._setup_logging (console + rotating file,
    delay=True) but pointed at a DIFFERENT file (_SCHEDULER_LOG_PATH): the
    daemon must never share a handle on a file its own subprocess rotates —
    after main.py's RotatingFileHandler renames kalshi_arb.log, this
    long-lived process would keep writing into the renamed backup. It is still
    not imported from main.py, for the process-isolation reason stated there:
    scheduler.py spawns main as an isolated subprocess so a crash in one run
    can't take down the daemon, and importing main directly would defeat that
    isolation and create a needless coupling.

    The file handler ROTATES for the same reason main.py's does: this daemon
    runs forever, and a plain FileHandler would grow the log without bound.
    5MB across 3 backups is logging infrastructure sized for this daemon's own
    verbosity, not a strategy constant, so it stays inline here rather than
    moving to config.py — exactly as main.py's does.

    Args:
        log_path (pathlib.Path): Path to the log file to append to.
        console (bool): Keyword-only. Whether to log to the console too
            (default); False when the defaults server starts the daemon, whose
            console output nothing reads.

    Returns:
        None
    """
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-8s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=[
            *((logging.StreamHandler(),) if console else ()),
            logging.handlers.RotatingFileHandler(
                log_path, maxBytes=5 * 1024 * 1024, backupCount=3, delay=True,
            ),
        ],
    )


def _parse_args(argv: list[str]) -> argparse.Namespace:
    """
    Read the daemon's command line, which takes one flag: --log-file-only.

    main() calls it before anything else, before logging is set up and before
    the machine's scheduler lock is taken. Any other argument (--dry-run or
    --mode dev, which the daemon does not have, a stray word, or a shortened
    --log) makes argparse print the usage and stop with exit status 2, and
    --help prints the usage and stops with status 0, so a mistyped command
    never takes the lock or starts a run. The daemon has no dry-run or dev
    mode: every run it starts is a production run that trades real money.

    Args:
        argv (list[str]): The arguments after the program name.

    Returns:
        argparse.Namespace: Its log_file_only field is True when
            --log-file-only was given, False otherwise.

    Raises:
        SystemExit: Status 2 for any argument but --log-file-only; status 0
            after --help prints the help, wherever --help stands among the
            arguments.
    """
    parser = argparse.ArgumentParser(
        prog="python3 -m kalshi_betting.scheduler",
        description=(
            "Run the Kalshi bot in production mode, trading real money with the saved "
            f"live defaults (live_defaults.json), {_host_clock_label()} (keep that "
            f"clock set to {SCHEDULER_RUN_TIMES.timezone}), until this process is "
            "stopped. When it starts, it runs the bot at once if the latest run time "
            "has no recorded run. It has no dry-run or dev mode: for a run that sends "
            "no orders, use python3 -m kalshi_betting.main --mode prod --dry-run."
        ),
        # Only the whole flag counts: a shortened one (--log) is refused like
        # any other mistyped argument
        allow_abbrev=False,
    )
    parser.add_argument(
        "--log-file-only", action="store_true",
        help=f"Log to {_SCHEDULER_LOG_PATH.name} only, with nothing on the console "
             "(how the dashboard's Scheduler tab starts it)",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    """
    Entry point for the scheduler daemon.

    Reads the command line first (_parse_args), so a mistyped command stops
    before anything runs. Then sets up logging, makes SIGTERM and SIGHUP stop
    the daemon the way Ctrl-C does (_install_stop_signals), takes the
    machine's scheduler lock, checks the host's clock two years ahead
    (_host_clock_realises_run), logs an ERROR when no usable live defaults
    are saved (_check_live_defaults: every run would exit 2 until they are),
    registers run_job() at each of SCHEDULER_RUN_TIMES' times through
    _guarded_job(), runs the startup catch-up (_startup_catch_up), then
    polls every 60 seconds. The jobs are registered before the catch-up
    because `schedule` sets each job's first fire when it is registered: a
    run time that passes while the catch-up run is going then fires at the
    first poll after it, for the new slot. The clock check and the
    live-defaults check never raise, so the run jobs are always registered,
    and the catch-up never raises, so the daemon always reaches its poll
    loop. With no scheduler_state.json yet, or none recorded for the latest
    slot, the catch-up runs the bot at once.

    Each poll first checks that the host's clock still keeps the
    schedule's zone for that day's and the next day's runs
    (_host_clock_keeps_runs). Polls come about once a minute between runs,
    and none comes while a run is in progress, so a change to the host's
    time zone is logged CRITICAL at the first poll after it; while the
    clock does not keep the zone, run_job() skips every run that comes due,
    the catch-up's included.

    A stop request (Ctrl-C, SIGTERM or SIGHUP) once logging is set up ends
    the daemon: at once between runs (usually in the 60-second sleep) and
    while it waits for the scheduler lock (config.LIVE_RUN_LOCK_WAIT_SECONDS
    at most), and during a run only after that run has ended and been
    recorded (run_job() holds the stop until then, and raises it as
    KeyboardInterrupt). Either way this logs that the scheduler stopped and
    returns, so the process exits with status 0. A stop that comes earlier,
    while the command line is read or logging is set up, ends the process at
    once (Ctrl-C with Python's usual traceback; SIGTERM and SIGHUP by the
    operating system's default action), before anything has run.

    Args:
        argv (list[str] | None): The arguments after the program name; None
            (default) reads sys.argv[1:].

    Returns:
        None: When a stop request ends the daemon; until then it polls.

    Raises:
        SystemExit: Status 2 for any argument but --log-file-only, and status
            0 after --help prints the help, both before logging is set up or
            the scheduler lock is taken, so nothing runs; status 1 when
            another scheduler on this machine holds the lock.
        OSError: When the scheduler lock file or its folder cannot be made,
            opened, locked or written (run_lock.acquire_scheduler); the
            process then ends with a traceback and exit status 1, before
            anything runs.
        KeyboardInterrupt: Only for a Ctrl-C before logging is set up, or a
            second stop while the line saying the scheduler stopped is
            written; nothing is running either time.
    """
    # Read the command line before anything else: a mistyped command
    # (--dry-run or --mode dev, which the daemon does not have) must stop here,
    # before the lock is taken and before the catch-up can start a real-money run
    args = _parse_args(sys.argv[1:] if argv is None else argv)

    # The daemon logs to its OWN file — see _SCHEDULER_LOG_PATH for why it
    # must not share kalshi_arb.log with the subprocess that rotates it.
    # --log-file-only (how the defaults server starts it, from the dashboard's
    # Scheduler tab) leaves the console out
    _setup_logging(_SCHEDULER_LOG_PATH, console=not args.log_file_only)

    # A stop request from here on (Ctrl-C, SIGTERM or SIGHUP) ends in the
    # except clause below, which logs it, so the process exits with status 0
    try:
        # SIGTERM (`kill <pid>`, the command the dashboard's Scheduler tab
        # shows) and SIGHUP (its terminal closing) stop the daemon the way
        # Ctrl-C does, a run in progress finishing first, unless the daemon
        # was started with that signal ignored (nohup)
        _install_stop_signals()

        # One scheduler on this machine: the lock is never closed, so it is
        # held until the process ends, however it ends. A held lock stops this
        # daemon with status 1 (SystemExit passes the except clause below)
        if run_lock.acquire_scheduler() is None:
            logging.error("A scheduler is already running on this machine (%s), so this "
                          "one stops.", run_lock.scheduler_holder().describe())
            sys.exit(1)

        # Check the host's clock before any catch-up run, and only after
        # _setup_logging: an earlier log call would install Python's default
        # handler and make _setup_logging's basicConfig a no-op, so the log file
        # would never be written. It never raises, so what follows always runs.
        _host_clock_realises_run()

        # Say now, not after the next scheduled run, when every run would exit 2
        # for want of saved live defaults (never raises, so the run jobs are still
        # registered below)
        _check_live_defaults()

        # Register the run jobs before the catch-up: `schedule` sets each job's
        # first fire when it is registered, so a job registered after a catch-up
        # run that went past a run time would wait for the next day. Registered
        # first, that run time fires at the first poll after the catch-up, for
        # the new slot (run_job reads the slot from the clock, and
        # _slot_already_run stops a second run of a slot already recorded).
        # Through _guarded_job: `schedule` reschedules a job only after it
        # returns, so a raise escaping run_job() would leave it overdue and re-run
        # it on every poll tick.
        for job in _daily_jobs():
            job.do(_guarded_job, run_job)

        # Catch up on a run missed while the daemon was down. _startup_catch_up
        # logs any raise (e.g. from a corrupt scheduler_state.json), so the poll
        # loop below always starts and the jobs above fire.
        _startup_catch_up()

        python_path  = sys.executable
        project_path = str(PROJECT_ROOT)

        logging.info(
            "Scheduler started. Runs %s (config.SCHEDULER_RUN_TIMES: %s).",
            _host_clock_label(), SCHEDULER_RUN_TIMES.label(),
        )
        # The crontab lines for an operator who prefers cron: each path quoted
        # for the shell cron runs them in, and each run's output sent to
        # kalshi_cron.log in the project folder, a file nothing else writes.
        # None for a path a crontab line cannot carry (a line break or a
        # backslash), which _cron_lines logs a WARNING about instead
        cron_lines = _cron_lines(project_path, python_path)
        if cron_lines:
            logging.info(
                "To run from cron instead, add these lines with `crontab -e` (cron also "
                "fires on the host's clock). They start the bot's production run at the "
                "same times, without any of this daemon's checks: no host-clock check, no "
                "slot record, no catch-up run:\n%s",
                "\n".join(cron_lines),
            )
        logging.info("Waiting for the next run (%s)...", _host_clock_label())

        # Poll for pending scheduled jobs every 60 seconds.
        # The schedule library tracks the next fire time internally.
        while True:
            # Check on every poll that the host's clock still keeps the
            # schedule's zone, so a change to the host's time zone is logged
            # at the first poll after it (about a minute later between runs,
            # a minute after a run in progress ends) rather than at the next
            # run (which run_job() skips while it does not). Never raises
            _host_clock_keeps_runs()
            try:
                schedule.run_pending()
            except Exception:
                # Since DR-59 every job body is caught by _guarded_job, so what
                # reaches here is a failure in the scheduling machinery itself
                # (run_pending's own bookkeeping, a reschedule). That must not
                # kill the daemon — log it and keep waiting. Note this handler
                # keeps the daemon alive but does NOT reschedule anything; that
                # is exactly why the guard exists at the registration sites.
                logging.exception("Scheduler tick raised — daemon continues")
            time.sleep(60)
    except KeyboardInterrupt as stop:
        # A stop request: between runs (or while the lock is awaited) it
        # lands here at once; during a run, run_job() holds it and raises it
        # here once the run has ended and been recorded. No later job in the
        # same poll tick starts a run, since this ends the loop
        logging.info("Scheduler stopped (%s).", _stop_name(stop))


if __name__ == "__main__":
    main()
