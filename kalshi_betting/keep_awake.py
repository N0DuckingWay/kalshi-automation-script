"""
File: keep_awake.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Keeps the Mac awake while a backtest, a rebuild of its results page, or an
    hourly data pull runs. The first two can take many hours and a pull a few
    minutes, and a Mac that goes to sleep pauses them until it wakes.

Dependencies:
    Imports config.py (the command to start). Imported by backtest.py and
    data_pull.py, which call it before anything is fetched. The live bot has
    its own start of the same macOS command (main._keep_mac_awake), with fewer
    requests, and does not use this module.

Notes:
    The command is macOS's caffeinate, given this process's id: it ends by
    itself once the process does, however that happens, so nothing here
    waits for it or stops it. It cannot stop the sleep a closed lid causes,
    nor one chosen in the Apple menu or forced by a low battery, and its
    "-s" request counts only while the Mac is plugged in: keep the lid open
    and the charger connected.
"""
import logging
import os
from subprocess import DEVNULL, Popen

from .config import BACKTEST_KEEP_AWAKE_COMMAND


def keep_mac_awake() -> Popen | None:
    """
    Start the command that keeps the Mac awake until this process ends.

    Never stops a run: where the command is missing (any system but macOS)
    or cannot start, one WARNING says sleep can pause the run, and the run
    goes on.

    Returns:
        Popen | None: The started command. Returns None if it could not start.
    """
    command = [*BACKTEST_KEEP_AWAKE_COMMAND, "-w", str(os.getpid())]
    try:
        # A session of its own, so a Ctrl-C in the terminal reaches the
        # program and not this command, which then ends with the program
        process = Popen(command, stdin=DEVNULL, stdout=DEVNULL, stderr=DEVNULL,
                        close_fds=True, start_new_session=True)
    except OSError as exc:
        logging.warning("Could not keep the Mac awake during this run (%s: %s): if it goes to "
                        "sleep, the run pauses until it wakes", type(exc).__name__, exc)
        return None
    logging.info("Keeping the Mac awake while this run lasts (%s, pid %d); closing the lid "
                 "still puts it to sleep, so keep it open and plugged in",
                 " ".join(BACKTEST_KEEP_AWAKE_COMMAND), process.pid)
    return process
