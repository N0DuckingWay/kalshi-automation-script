"""
File: run_lock.py
Author: Zachary Hoffman
Last edited by: Zachary Hoffman

Purpose:
    Lets only one live trading run place orders at a time on this machine.
    main.py takes the lock for a production run that sends orders (not a dry
    run or a dev run, which send none) and releases it when the run ends. A
    second such run finds it taken and stops before it builds a client, with
    config.EXIT_RUN_IN_PROGRESS. Scheduled runs, runs started by hand and runs
    started from the defaults server all go through main.py, from any
    checkout or worktree, so they all share this one lock: they trade one
    Kalshi account, and two at once would size on the same balance and could
    pick the same pairs. The V2 probe (the order check the user runs by hand)
    takes the same lock for each step, so it never sends while a live run
    trades; while it holds it, a scheduled run stops with
    config.EXIT_RUN_IN_PROGRESS and skips its hour. The probe's record names
    it and its step, so the messages that name the run holding the lock
    (holder().describe()) name the probe.

    It also holds a second lock of the same kind for the scheduler daemon
    (config.SCHEDULER_LOCK_FILE, acquire_scheduler / scheduler_held /
    scheduler_holder), so only one scheduler runs on this machine, and a third
    for the hourly data pull (config.DATA_PULL_LOCK_FILE, acquire_data_pull),
    so only one pull at a time saves files into this checkout's cache, and a
    fourth for the backtest commands (config.BACKTEST_LOCK_FILE,
    acquire_backtest / backtest_holder), so only one at a time writes this
    checkout's backtest results.

Dependencies:
    Imports config (the lock files' paths, the waits, and PROJECT_ROOT, which
    the holder record names). main.py and the V2 probe import it to take the lock;
    scheduler.py reads its holder record for its exit-50 message and takes the
    scheduler lock while it runs; and defaults_server.py checks the live-run
    lock with held() before it offers a real-money run, naming the run in the
    way with holder(), and the scheduler lock with scheduler_held() before it
    offers to start a scheduler. data_pull.py takes its own lock, and asks
    held() before each request, to stop when a live run is going. backtest.py
    takes the backtest commands' lock, which no live run reads.

Notes:
    The lock is an flock on config.LIVE_RUN_LOCK_FILE, read at call time so
    tests point it elsewhere. The operating system releases it when the
    holding process ends in any way, a crash or a kill included, so it can
    never be left stuck; only a run that is still alive but hung, or a V2
    probe waiting at one of its prompts, can hold it for a long time. The file also records the holder's process id, checkout
    and start time, and what it is when the caller names it (the V2 probe
    does), for messages only: whether a run may trade is decided by
    the flock, never by the record. held() is for a caller that only wants
    to know whether a run is trading (the defaults server, and the data pull
    before each request): it takes a shared lock and drops it at once.
    acquire() keeps retrying for config.LIVE_RUN_LOCK_WAIT_SECONDS before it
    gives up, so such a momentary check can never make a starting run stop. An flock belongs to one open
    file, so two opens of the lock file in one process also exclude each
    other, which is what lets the tests hold the lock in-process.
"""
import fcntl
import json
import os
import time
from dataclasses import dataclass
from datetime import UTC, datetime

from . import config

# How the holder records when it took the lock (UTC)
_TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


@dataclass(frozen=True)
class LockHolder:
    """
    Who holds the run lock, as its file records it.

    Attributes:
        pid (int | None): The holder's process id; None when the file does not say.
        checkout (str | None): The checkout the holder runs from; None when not recorded.
        started_at (str | None): When it took the lock, as UTC text in
            _TIME_FORMAT; None when not recorded.
        what (str | None): What holds it, when the holder named itself (the
            V2 probe writes e.g. "the V2 probe --step yes-close"); None for a
            live run of main.py, which names nothing, or when not recorded.
    """
    pid: int | None
    checkout: str | None
    started_at: str | None
    what: str | None = None

    def describe(self) -> str:
        """
        Say who holds the lock in one phrase, for a log line or a page.

        Returns:
            str: e.g. "process 4242 in /Users/me/Kalshi Betting App, since
                2026-09-29T16:00:04Z", led by what holds it when recorded
                ("the V2 probe --step yes-close, process 4242 in …");
                "another process" stands in for an unrecorded pid, and an
                unrecorded checkout or start time is left out.
        """
        text = f"process {self.pid}" if self.pid is not None else "another process"
        if self.what:
            text = f"{self.what}, {text}"
        if self.checkout:
            text += f" in {self.checkout}"
        return text + (f", since {self.started_at}" if self.started_at else "")

    def waiting_note(self) -> str | None:
        """
        Say how to free the lock when the holder named itself, for a log line or a page.

        Only the V2 probe names itself in the record (what), and it holds the
        lock while it waits for an answer at its prompts. The advice for a
        hung run (check the account, then stop the process) does not fit it:
        stopped at its close or sale prompt, it leaves its 0.01 contracts
        open. The scheduler and the defaults server add this note to their
        messages about the lock in the way.

        Returns:
            str | None: The advice, as one clause with no final full stop;
                None when the holder did not name itself.
        """
        if not self.what:
            return None
        return (f"{self.what} waits for an answer in the terminal it was started from: "
                "finish it there, answering yes at its close or sale prompt, since "
                "stopping it at such a prompt leaves 0.01 contracts open")

    def age_seconds(self, now: datetime | None = None) -> float | None:
        """
        How long ago the holder took the lock.

        Args:
            now (datetime | None): The time to measure to, timezone-aware;
                None (default) is now, in UTC.

        Returns:
            float | None: Seconds since started_at; None when it is missing or unreadable.
        """
        try:
            started = datetime.strptime(self.started_at or "", _TIME_FORMAT).replace(tzinfo=UTC)
        except ValueError:
            return None
        return ((now or datetime.now(UTC)) - started).total_seconds()


def acquire(what: str | None = None) -> int | None:
    """
    Take the live-run lock (config.LIVE_RUN_LOCK_FILE); see _acquire.

    Args:
        what (str | None): What is taking it, written into the record so
            messages about the lock in the way name it (the V2 probe passes
            "the V2 probe --step <step>"); None (default, a live run of
            main.py) records nothing.

    Returns:
        int | None: The open file descriptor holding the lock, or None when
            another process still holds it.

    Raises:
        OSError: When the lock file cannot be made, opened, locked or written.
    """
    return _acquire(config.LIVE_RUN_LOCK_FILE, what)


def acquire_scheduler() -> int | None:
    """
    Take the scheduler daemon's lock (config.SCHEDULER_LOCK_FILE); see _acquire.

    scheduler.main() holds it for as long as the daemon lives, so a second
    daemon on this machine finds it taken and stops.

    Returns:
        int | None: The open file descriptor holding the lock, or None when
            another scheduler holds it.

    Raises:
        OSError: When the lock file cannot be made, opened, locked or written.
    """
    return _acquire(config.SCHEDULER_LOCK_FILE)


def acquire_data_pull() -> int | None:
    """
    Take the hourly data pull's own lock (config.DATA_PULL_LOCK_FILE); see _acquire.

    data_pull.main() holds it while a pull works, so a second pull in the
    same checkout finds it taken and does nothing. It has no bearing on
    whether a live run may start.

    Returns:
        int | None: The open file descriptor holding the lock, or None when
            another pull holds it.

    Raises:
        OSError: When the lock file cannot be made, opened, locked or written.
    """
    return _acquire(config.DATA_PULL_LOCK_FILE)


def acquire_backtest(what: str) -> int | None:
    """
    Take the backtest commands' lock (config.BACKTEST_LOCK_FILE), without waiting; see _acquire.

    backtest.main() holds it for as long as a command runs, so a second one
    in the same checkout finds it taken and stops. It has no bearing on
    whether a live run may start. Nothing checks it for a moment only, as
    held() does the live-run lock, so there is nothing to wait out.

    Args:
        what (str): The command, which the other one's message names.

    Returns:
        int | None: The open file descriptor holding the lock, or None when
            another backtest command holds it.

    Raises:
        OSError: When the lock file cannot be made, opened, locked or written.
    """
    return _acquire(config.BACKTEST_LOCK_FILE, what, wait_seconds=0.0)


def backtest_holder() -> LockHolder:
    """
    Read the backtest commands' lock file's record of its holder; see _holder.

    Returns:
        LockHolder: The recorded holder.
    """
    return _holder(config.BACKTEST_LOCK_FILE)


def _acquire(path, what: str | None = None, wait_seconds: float | None = None) -> int | None:
    """
    Take a lock, retrying for a moment if another process holds it.

    Creates the lock file's folder when needed, then tries an exclusive flock
    every config.LIVE_RUN_LOCK_POLL_SECONDS until config.LIVE_RUN_LOCK_WAIT_SECONDS
    have passed. Once it holds the lock, it rewrites the file with this
    process's id, checkout (config.PROJECT_ROOT) and start time, and what
    holds it when named. Any error
    making or opening the file propagates: the run then stops with an error
    (exit 1), never with EXIT_RUN_IN_PROGRESS, which the scheduler counts as
    a done slot.

    Args:
        path (pathlib.Path): The lock file.
        what (str | None): What is taking the lock, recorded when given;
            None (default) records nothing.
        wait_seconds (float | None): How long to keep trying; None (default)
            is config.LIVE_RUN_LOCK_WAIT_SECONDS.

    Returns:
        int | None: The open file descriptor holding the lock (close it to
            release the lock), or None when another process still holds it
            after that long.

    Raises:
        OSError: When the lock file's folder or the file cannot be made or
            opened, or the lock or the record cannot be written.
    """
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    deadline = time.monotonic() + (config.LIVE_RUN_LOCK_WAIT_SECONDS if wait_seconds is None
                                   else wait_seconds)
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    os.close(fd)
                    return None
                time.sleep(config.LIVE_RUN_LOCK_POLL_SECONDS)
        # Who holds it, for another run's refusal and the scheduler's message
        os.ftruncate(fd, 0)
        record = {
            "pid": os.getpid(), "checkout": str(config.PROJECT_ROOT),
            "started_at": datetime.now(UTC).strftime(_TIME_FORMAT),
        }
        if what:
            record["what"] = what
        os.write(fd, json.dumps(record).encode("utf-8"))
        return fd
    except BaseException:
        os.close(fd)
        raise


def held() -> bool:
    """
    Tell whether a live trading run holds the live-run lock now; see _held.

    Returns:
        bool: True when held, or when it cannot be checked.
    """
    return _held(config.LIVE_RUN_LOCK_FILE)


def scheduler_held() -> bool:
    """
    Tell whether a scheduler daemon holds its lock now; see _held.

    Returns:
        bool: True when held, or when it cannot be checked.
    """
    return _held(config.SCHEDULER_LOCK_FILE)


def _held(path) -> bool:
    """
    Tell whether some process holds a lock now, without keeping it.

    Takes a shared lock and drops it at once, so a run starting at the same
    moment finds the lock taken for an instant only, which acquire()'s retry
    rides out.

    Args:
        path (pathlib.Path): The lock file.

    Returns:
        bool: True when the lock is held through any other open of the file
            (in practice another run's process; two opens in one process
            exclude each other too), or when the lock cannot be checked (a
            permission error, say), so a caller refuses rather than guesses;
            False when no lock file exists or it is free.
    """
    try:
        fd = os.open(path, os.O_RDONLY)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        return False
    except OSError:
        return True
    finally:
        os.close(fd)  # closed once on every path, which also drops the shared lock


def holder() -> LockHolder:
    """
    Read the live-run lock file's record of its holder; see _holder.

    Returns:
        LockHolder: The recorded holder.
    """
    return _holder(config.LIVE_RUN_LOCK_FILE)


def scheduler_holder() -> LockHolder:
    """
    Read the scheduler lock file's record of its holder; see _holder.

    Returns:
        LockHolder: The recorded holder.
    """
    return _holder(config.SCHEDULER_LOCK_FILE)


def _holder(path) -> LockHolder:
    """
    Read a lock file's record of the current holder.

    The record is the last one a run wrote, so it names the current holder
    only while the lock is held; it is for messages, never for deciding
    whether a run may trade.

    Args:
        path (pathlib.Path): The lock file.

    Returns:
        LockHolder: The recorded pid, checkout, start time and what holds
            it; each None when the file is missing, unreadable or does not say.
    """
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        pid, checkout, started, what = (record.get("pid"), record.get("checkout"),
                                        record.get("started_at"), record.get("what"))
    except (OSError, ValueError, AttributeError):
        return LockHolder(None, None, None)
    return LockHolder(pid if type(pid) is int else None,
                      checkout if isinstance(checkout, str) else None,
                      started if isinstance(started, str) else None,
                      what if isinstance(what, str) else None)
