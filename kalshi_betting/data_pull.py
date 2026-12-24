"""
File: data_pull.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    The hourly data pull: a small program that saves the Kalshi markets
    settled since it last ran, so a later backtest has less to download. The
    scheduler starts one after each successful live run when
    config.HOURLY_DATA_PULL_ENABLED is on (scheduler._start_data_pull). It
    only reads from Kalshi and never places, changes or cancels an order.

    Each pull saves the last finished days (config.DATA_PULL_MAX_CATCH_UP_DAYS
    of them) that are not on disk yet, brings the file of today's settled
    markets up to date, and deletes files that are no longer needed. All of
    them are in backtest_cache/, in the form a backtest reads.

Dependencies:
    Imports config.py (its settings), historical.py (the client, the
    downloads and the files), run_lock.py (its own lock, and whether a live
    run is going), keep_awake.py and memory_use.py. Imports no module that
    trades, sizes or backtests. Nothing imports it: the scheduler starts it
    as a process of its own.

Notes:
    It must never get in a live run's way, so every request goes through one
    gate (_gate). The gate lets only GET requests through, waits between
    them, and stops the pull before its next request once a live run holds
    the live-run lock or the time is up. A request already waiting for its
    reply is not cut short by a live run: the connection library below the
    gate can even send it once more, which can take about 20 seconds. An
    alarm ends a request that hangs at the time limit, and if neither works,
    a last-resort timer ends the process half a minute later. Everything runs
    in the main thread, the only one an alarm can interrupt.

    A pull that is stopped at any point leaves whole files only: each file is
    written under a temporary name and put in place once complete.

    Exit codes: 0 when it is done, or had a normal reason to do nothing or
    stop early (turned off, combo markets on, another pull running, a live
    run going, out of time), which the log names; 1 for an error. Its log is
    kalshi_data_pull.log.

    By hand: python3 -m kalshi_betting.data_pull --ignore-setting
"""
import argparse
import contextlib
import faulthandler
import logging
import logging.handlers
import os
import signal
import sys
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

from . import config, historical, run_lock
from .keep_awake import keep_mac_awake
from .memory_use import log_peak_rss

_DAY_SECONDS = 24 * 60 * 60

# How long after the time limit the last-resort timer ends the process, in seconds
_LAST_RESORT_SECONDS = 30


class _StopPull(BaseException):
    """
    Ends the pull early for a normal reason, which the message gives.

    Not an Exception, so nothing on the way up (a request's retries, a
    fallback) takes it for a failure and carries on.
    """


def _now_ts() -> int:
    """
    Returns:
        int: The current time, in whole epoch seconds.
    """
    return int(datetime.now(UTC).timestamp())


def _monotonic() -> float:
    """
    Returns:
        float: Seconds on a clock that is never set back, for the time limit.
    """
    return time.monotonic()


def _utc_text(epoch_seconds: float) -> str:
    """
    Write a moment for the log.

    Args:
        epoch_seconds (float): The moment, epoch seconds.

    Returns:
        str: e.g. "2026-06-10 09:30:00 UTC".
    """
    return f"{datetime.fromtimestamp(epoch_seconds, tz=UTC):%Y-%m-%d %H:%M:%S} UTC"


def _check_may_go_on(deadline: float) -> None:
    """
    Stop the pull if a live run is going or the time is up.

    Args:
        deadline (float): When the time is up, on _monotonic's clock.

    Raises:
        _StopPull: If either is so.
    """
    # Whether a real-money run holds the lock all live runs share
    if run_lock.held():
        raise _StopPull("a live run is going")
    if _monotonic() >= deadline:
        raise _StopPull("it reached its time limit")


def _gate(client: Any, deadline: float) -> None:
    """
    Send every request of this client through the pull's checks.

    Replaces the client's own transport (its rest_client's request), which
    every call of the client ends in, the retries of _http.py included. Before
    each request it waits config.DATA_PULL_REQUEST_PAUSE_SECONDS since the
    last one ended, then checks that the pull may go on. It does not see the
    one time the connection library sends a request again by itself after no
    reply came (config.KALSHI_GET_RESENDS).

    Args:
        client (Any): A client from historical.build_prod_live_client.
        deadline (float): When the time is up, on _monotonic's clock.
    """
    rest = client.rest_client
    send = rest.request
    last_ended: float | None = None

    def gated(method, url, headers=None, body=None, post_params=None, _request_timeout=None):
        """
        The client's own request, a GET only, with this program's timeouts.

        Raises:
            RuntimeError: For any method but GET; nothing is sent.
            _StopPull: If a live run is going or the time is up; nothing is sent.
        """
        nonlocal last_ended
        if method != "GET":
            raise RuntimeError(f"the data pull only reads from Kalshi: {method} refused")
        if last_ended is not None:
            wait = last_ended + config.DATA_PULL_REQUEST_PAUSE_SECONDS - time.monotonic()
            if wait > 0:
                time.sleep(wait)
        _check_may_go_on(deadline)
        try:
            return send(method, url, headers=headers, body=body, post_params=post_params,
                        _request_timeout=config.DATA_PULL_REQUEST_TIMEOUT_SECONDS)
        finally:
            last_ended = time.monotonic()

    rest.request = gated


@contextlib.contextmanager
def _time_limit(seconds: float) -> Iterator[None]:
    """
    End the block after this many seconds, whatever it is waiting for.

    Args:
        seconds (float): The time limit. Not above 0 sets no alarm (the gate
            still stops the pull at its next request).

    Yields:
        None: The block runs meanwhile.

    Raises:
        _StopPull: Inside the block, when the time is up.
    """
    def ring(signum, frame):
        """Raise the stop wherever the main thread is."""
        raise _StopPull("it reached its time limit")

    before = signal.signal(signal.SIGALRM, ring)
    # If the alarm does not end the pull, this prints where it is and exits
    # with code 1, which the scheduler reports
    faulthandler.dump_traceback_later(seconds + _LAST_RESORT_SECONDS, exit=True)
    try:
        signal.setitimer(signal.ITIMER_REAL, max(seconds, 0))
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        faulthandler.cancel_dump_traceback_later()
        signal.signal(signal.SIGALRM, before)


def _finished_days(now_ts: int) -> list[int]:
    """
    The finished days a pull looks after, newest first.

    Args:
        now_ts (int): The current time, epoch seconds.

    Returns:
        list[int]: The first second of each of the last
            config.DATA_PULL_MAX_CATCH_UP_DAYS UTC days that ended at least
            config.DATA_PULL_DAY_SETTLE_SECONDS ago.
    """
    settled = now_ts - config.DATA_PULL_DAY_SETTLE_SECONDS
    last_end = settled - settled % _DAY_SECONDS
    return [last_end - back * _DAY_SECONDS
            for back in range(1, config.DATA_PULL_MAX_CATCH_UP_DAYS + 1)]


def _save_what_is_missing(client: Any) -> None:
    """
    Save the finished days not on disk yet, then today so far, then clear up.

    Args:
        client (Any): The gated client.

    Raises:
        _StopPull: From the gate or the alarm.
        Exception: Whatever a download raises once its retries are spent, or
            a file that cannot be written.
    """
    started = _now_ts()
    for day_lo in _finished_days(started):
        name = f"{datetime.fromtimestamp(day_lo, tz=UTC):%Y-%m-%d}"
        # The same download, and the same file, as a backtest's own
        count = historical.save_finished_day(client, day_lo)
        if count is not None:
            logging.info("Saved %s: %d settled markets", name, count)
    # Read again: the days above can take minutes, and midnight can pass
    began = _now_ts()
    # Today's file, topped up with what settled since the last pull
    today = historical.save_open_day(client, began)
    logging.info(
        "Today so far: %d settled markets, %d of them from the last pull's file; %s; the "
        "download began at %s", today.markets, today.kept,
        "none settled yet" if today.newest_settled_ts is None
        else f"the newest settled at {_utc_text(today.newest_settled_ts)}", _utc_text(began))
    # The open-day files of the days saved above, from the same clock reading as
    # those, so none goes before its day is saved
    removed = historical.remove_finished_open_days(started)
    if removed:
        logging.info("Deleted %d file(s) of days that are over", removed)


def _run() -> int:
    """
    Do one pull, holding the pull's lock, within its time limit.

    Returns:
        int: The process's exit code: 0 when done or stopped early for a
            normal reason, 1 after an error.
    """
    began = _monotonic()
    limit = config.DATA_PULL_TIME_LIMIT_SECONDS
    try:
        with _time_limit(limit):
            _check_may_go_on(began + limit)
            try:
                # The computer runs a live run, or anything else, before this
                os.nice(config.DATA_PULL_NICENESS)
            except OSError as exc:
                logging.warning("Could not lower this pull's priority: %s", exc)
            # Sleep would leave the pull half done until the Mac wakes
            keep_mac_awake()
            # What a pull or a backtest killed while saving left behind
            historical.remove_old_temporary_files(candles=False)
            # The client signs requests with the production key; the gate then
            # lets it do nothing but read
            client = historical.build_prod_live_client()
            _gate(client, began + limit)
            _save_what_is_missing(client)
    except _StopPull as stop:
        logging.info("The data pull stopped early: %s. The files it finished stay, and the "
                     "next pull carries on from them", stop)
        return 0
    except Exception:
        logging.exception("The data pull failed. The files it finished stay")
        return 1
    # How much memory this pull took at most
    log_peak_rss("the data pull")
    logging.info("The data pull is done, in %.0f s", _monotonic() - began)
    return 0


def _configure_logging() -> None:
    """
    Send the log to config.DATA_PULL_LOG_FILE, and nothing to the screen.
    """
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-8s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=[
            # A pull writes about ten lines an hour, so two small files hold months
            logging.handlers.RotatingFileHandler(
                config.DATA_PULL_LOG_FILE, maxBytes=5 * 1024 * 1024, backupCount=1,
                delay=True),
        ],
    )


def _build_parser() -> argparse.ArgumentParser:
    """
    Returns:
        argparse.ArgumentParser: The program's one option.
    """
    parser = argparse.ArgumentParser(
        prog="python3 -m kalshi_betting.data_pull",
        description="Save the Kalshi markets settled since the last pull, for later "
                    "backtests. Reads only; places no trades. Progress goes to "
                    f"{config.DATA_PULL_LOG_FILE.name}.")
    parser.add_argument(
        "--ignore-setting", action="store_true",
        help="Run even while config.HOURLY_DATA_PULL_ENABLED is off")
    return parser


def main(argv: list[str] | None = None) -> int:
    """
    Run one data pull, unless there is a normal reason not to.

    Args:
        argv (list[str] | None): The command line's arguments; None reads the
            process's own.

    Returns:
        int: The process's exit code (see this module's Notes).
    """
    args = _build_parser().parse_args(argv)
    _configure_logging()
    if not config.HOURLY_DATA_PULL_ENABLED and not args.ignore_setting:
        logging.info("Data pulls are turned off (config.HOURLY_DATA_PULL_ENABLED): nothing "
                     "done. --ignore-setting runs one anyway")
        return 0
    # With combo markets a day is many times larger than a pull has time for
    if historical.INCLUDE_MVE_MARKETS:
        logging.info("No data pull: combo markets are on (config.INCLUDE_MVE_MARKETS), and a "
                     "day of them is too much for one")
        return 0
    try:
        # So two pulls never save the same files at once
        lock = run_lock.acquire_data_pull()
    except OSError:
        logging.exception("The data pull failed: its lock could not be taken")
        return 1
    if lock is None:
        logging.info("Another data pull is running: nothing done")
        return 0
    try:
        return _run()
    finally:
        os.close(lock)


if __name__ == "__main__":
    sys.exit(main())
