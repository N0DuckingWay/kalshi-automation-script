"""
File: memory_use.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Reads how much memory this process has used at most so far (its peak
    resident set size, the memory it has held in RAM) and logs it in MiB.
    Live runs log it after the market fetch, beside the number of markets
    kept, after pair finding and once at the end of the run, so a growing
    market count shows up in the log long before a small machine runs out
    of memory and kills a run. The backtest logs it around its grouping
    and pairing step, the pair database's list of potential pairs
    (backtester.potential_pairs) around its own, and the pair database's
    writer once it has written the database. Every path uses this one
    definition, so a line means the same thing everywhere.

Dependencies:
    Imports the standard library only. Imported by main.py (the live run's
    lines), backtester.py (the backtest's lines and the two of the pair
    database's list of potential pairs), pair_db.py (the pair database
    writer's line), data_pull.py (the hourly data pull's line), model_lab.py
    (a training run's peak memory, in its log and its results), and step_log.py
    and parallel.py (the peak memory of a backtest's steps and of its worker
    processes); it imports nothing from the project, so a live module can use
    it without pulling in the backtest.

Notes:
    resource.getrusage reports ru_maxrss in BYTES on macOS and in KILOBYTES
    on Linux (AWS Lambda included), so the value is converted to MiB by
    platform; without that, the same line would mean two different things
    on a Mac and on a Linux server. The value is a high-water mark for the
    whole process: it never goes down, so the last line a process logs
    holds its peak. The resource module does not exist on Windows; there,
    and whenever the read fails, nothing is logged but one line saying so.
    Nothing here ever raises: a memory line must never change how a run
    trades or what exit code it ends with. Every log line is plain ASCII,
    since the scheduler decodes the run's output strictly.
"""
import logging
import sys

try:
    import resource
except ImportError:
    # Windows has no resource module; peak_rss_mib then reports None
    resource = None

# Set once the "not available" line has been logged, so it is logged once per process
_UNAVAILABLE_LOGGED = False


def peak_rss_mib() -> float | None:
    """
    Return this process's peak resident set size so far, in MiB.

    The resident set size is the memory the process holds in RAM. The
    operating system reports its highest value since the process started,
    in bytes on macOS and in kilobytes elsewhere (Linux); this converts
    either to MiB (1 MiB = 1,048,576 bytes).

    Returns:
        float | None: The peak in MiB. Returns None if the resource module
            is missing (Windows), if the read fails, or if the value read is
            not a positive number.
    """
    try:
        if resource is None:
            return None
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        if isinstance(peak, bool) or not isinstance(peak, int | float) or peak <= 0:
            return None
        # Bytes on macOS, kilobytes on Linux
        return peak / (1024 * 1024) if sys.platform == "darwin" else peak / 1024
    except Exception:
        return None


def log_peak_rss(label: str, detail: str = "", *,
                 warn_mib: float | None = None) -> float | None:
    """
    Log this process's peak memory so far as one line, and return it.

    The line reads "Peak RSS <label>: <n> MiB", followed by " (<detail>)"
    when a detail is given, for example "Peak RSS after the market fetch:
    412 MiB (158391 markets read, 84493 kept)". It is logged at INFO, or at WARNING,
    naming the limit, when warn_mib is given and the peak is at or above
    it. When the peak cannot be read, one INFO line per process says so
    and later calls log nothing. Never raises.

    Args:
        label (str): Where in the run the line is logged, e.g. "after the
            market fetch". Plain ASCII.
        detail (str): Optional extra fact shown in brackets after the
            figure, e.g. "158391 markets read, 84493 kept". Plain ASCII; empty for none.
        warn_mib (float | None): The peak, in MiB, at or above which the
            line is a WARNING. None (the default) never warns.

    Returns:
        float | None: The peak in MiB, or None when it could not be read.
    """
    global _UNAVAILABLE_LOGGED
    try:
        mib = peak_rss_mib()
        if mib is None:
            if not _UNAVAILABLE_LOGGED:
                _UNAVAILABLE_LOGGED = True
                logging.info("Memory use is not logged: this system does not "
                             "report a peak resident set size")
            return None
        suffix = f" ({detail})" if detail else ""
        if warn_mib is not None and mib >= warn_mib:
            logging.warning("Peak RSS %s: %.0f MiB%s, at or above the %.0f MiB warning "
                            "level: a machine with little memory may stop a run",
                            label, mib, suffix, warn_mib)
        else:
            logging.info("Peak RSS %s: %.0f MiB%s", label, mib, suffix)
        return mib
    except Exception:
        return None
