"""
File: step_log.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Logs what each step of a backtest cost: how long it took, the most
    memory the process has held so far and how much disk space is free. A
    full run can take days, and these lines show which step the time went
    to, and whether memory or disk is running short, without working it out
    from the times of other lines.

Dependencies:
    Imports config.py (the folder whose disk is measured and the free space
    a page needs) and memory_use.py (the process's peak memory). Imported by
    backtest.py (a run's own steps), dashboard.py (the steps of building
    the results page) and new_models.py (the steps of updating only the
    models).

Notes:
    Only the log changes: nothing here raises, and a figure that cannot be
    read is left out of its line. The memory figure is the main process's
    highest so far, so it never goes down from one line to the next, and it
    leaves out worker processes.
"""
import logging
import shutil
import time
from collections.abc import Iterator
from contextlib import contextmanager

from . import config
from .memory_use import peak_rss_mib


def duration_text(seconds: float) -> str:
    """
    Say how long something took, in the two largest units that matter.

    Args:
        seconds (float): The time taken, 0 or more.

    Returns:
        str: For example "4.2 s", "12 min 5 s" or "9 h 53 min".
    """
    if seconds < 60:
        return f"{seconds:.1f} s"
    whole = int(seconds)
    if whole < 3600:
        return f"{whole // 60} min {whole % 60} s"
    return f"{whole // 3600} h {whole % 3600 // 60} min"


def free_disk_gb() -> float | None:
    """
    Read the free space on the disk that holds the project folder.

    Returns:
        float | None: Free space in GB (billions of bytes). Returns None if
            it cannot be read.
    """
    try:
        # config.PROJECT_ROOT read at call time, so a test can point it elsewhere
        return shutil.disk_usage(config.PROJECT_ROOT).free / 1e9
    except OSError:
        return None


@contextmanager
def log_step(name: str) -> Iterator[None]:
    """
    Log how long the block inside it took, with the memory and disk figures.

    A block that raises is logged too, as stopped, and its error goes on
    unchanged.

    Args:
        name (str): The step, as the log names it, e.g. "the size caps".

    Yields:
        None: Nothing; the block runs once.
    """
    started, outcome = time.monotonic(), "stopped after"
    try:
        yield
        outcome = "took"
    finally:
        # The highest memory use of this process so far, not of this step alone
        peak, free = peak_rss_mib(), free_disk_gb()
        logging.info("Step: %s %s %s%s%s", name, outcome,
                     duration_text(time.monotonic() - started),
                     "" if peak is None else f"; peak memory so far {peak:.0f} MiB",
                     "" if free is None else f"; {free:.0f} GB of disk free")


def log_free_disk() -> None:
    """
    Log the free disk space as a run starts, as a WARNING when it may be too little.

    A new results page is written in full before the old one is removed, so
    both are on the disk for a while (config.BACKTEST_MIN_FREE_DISK_GB).
    """
    free = free_disk_gb()
    if free is None:
        logging.info("Free disk space could not be read")
    elif free < config.BACKTEST_MIN_FREE_DISK_GB:
        logging.warning("%.0f GB of disk free: a results page with every menu can need about "
                        "%d GB while the old page is still there, so the build may stop for "
                        "want of space", free, config.BACKTEST_MIN_FREE_DISK_GB)
    else:
        logging.info("%.0f GB of disk free", free)
