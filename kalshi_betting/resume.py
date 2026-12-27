"""
File: resume.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Keeps what a results page's worker processes have finished, so that a
    build that stops halfway (a crash, a Ctrl-C, a restart of the Mac) can be
    taken up again by `backtest.py --dashboard-only` instead of from the
    start. A page can take most of a day to simulate.

Dependencies:
    Imports config.py (the folder's place) and parallel.py (the code a run
    started with). Imported by backtest.py, which opens the folder, by
    dashboard.py, which fills and reads it, and by new_models.py, which
    refuses to start while a stopped build of the saved run has one.

Notes:
    The folder is named for the saved run and the code, so results of
    another run or of other code are never mixed in: with either changed, a
    build starts a folder of its own.
"""
import fcntl
import hashlib
import importlib.metadata
import json
import logging
import pickle
import platform
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .config import DASHBOARD_FILES_DIRNAME
from .parallel import code_hashes, save_whole

# How a folder of kept work is named, under DASHBOARD_FILES_DIRNAME beside the page
KEPT_PREFIX = ".kept-"
# The file inside it that the build using it holds a lock on
_LOCK_NAME = ".lock"
# The file inside it that holds the T-bill rates its results were worked out with
_RATES_NAME = "rates.pkl"
# The libraries whose version can change a result's figures or its bytes
_LIBRARIES = ("numpy", "pandas", "plotly")


def _digest(value: object) -> str:
    """
    A short name for a value that json can write.

    Args:
        value: Made of dicts with string keys, lists, strings and numbers.

    Returns:
        str: 16 hex digits, the same for equal values.
    """
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:16]


class KeptWork:
    """
    One run's folder of finished cells, held by the build that is using it.

    Attributes:
        folder (Path): The folder.
    """

    def __init__(self, folder: Path, lock: Any) -> None:
        """
        Use a folder this process has locked (open_kept makes one).

        Args:
            folder (Path): The folder.
            lock: Its open lock file; closing it releases the lock.
        """
        self.folder, self._lock = folder, lock

    def rates(self, load: Callable[[], Any]) -> Any:
        """
        The T-bill rates this folder's results were worked out with.

        Every result subtracts them, and a later read could answer with
        newer ones, so the first read is kept and used again.

        Args:
            load (Callable): Reads the rates, when none are kept yet.

        Returns:
            The kept rates, or what load returned when there are none.

        Raises:
            OSError: If they cannot be saved: without them no result may be kept.
        """
        path = self.folder / _RATES_NAME
        try:
            with path.open("rb") as handle:
                return pickle.load(handle)
        except FileNotFoundError:
            pass
        except Exception:
            logging.warning("The T-bill rates kept in %s could not be read, so the work "
                            "finished with them is done again", self.folder, exc_info=True)
        # Results worked out with rates that are lost cannot be used
        self._empty()
        rates = load()
        save_whole(path, rates)
        return rates

    def job(self, name: str, inputs: object) -> Path:
        """
        The folder of one set of cells, made if it is new.

        Args:
            name (str): The set, as part of a file name.
            inputs: Everything besides the run and the code that shapes its
                results, made of what json can write: another value is another
                folder.

        Returns:
            Path: The folder. What a stopped worker left half-written is gone.

        Raises:
            OSError: If it cannot be made.
        """
        folder = self.folder / f"{name}-{_digest(inputs)}"
        folder.mkdir(exist_ok=True)
        for partial in folder.glob(".*.tmp"):
            partial.unlink(missing_ok=True)
        return folder

    def _empty(self) -> None:
        """Delete everything in the folder but its lock."""
        for child in self.folder.iterdir():
            if child.name == _LOCK_NAME:
                continue
            if child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink()

    def close(self) -> None:
        """Let another build use the folder; harmless when called again."""
        self._lock.close()

    def published(self) -> None:
        """Delete this folder, and any other no build is using: the page is in place; never raises."""
        self.close()
        _remove(self.folder.parent, lambda _name: True)


def _remove(root: Path, unwanted: Callable[[str], bool]) -> None:
    """
    Delete folders of kept work that no build is using; never raises.

    Args:
        root (Path): Where they are.
        unwanted (Callable): Called with a folder's name; whether to delete it.
    """
    try:
        found = [child for child in root.iterdir()
                 if child.name.startswith(KEPT_PREFIX) and unwanted(child.name)]
    except OSError:
        return
    for folder in found:
        try:
            with (folder / _LOCK_NAME).open("a", encoding="utf-8") as lock:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                shutil.rmtree(folder)
        except BlockingIOError:
            # Another build is using it
            continue
        except OSError:
            logging.warning("Could not delete the finished work kept in %s; the next page "
                            "built tries again", folder, exc_info=True)


def kept_prefix(saved_run: Path) -> str:
    """
    How the name of every folder of finished cells of one saved run starts.

    Args:
        saved_run (Path): The run's saved file (config.BACKTEST_SWEEP_FILENAME).

    Returns:
        str: KEPT_PREFIX, 16 hex digits of the file's SHA-256 and "-". What
            follows in a folder's name says which code its cells are from.

    Raises:
        OSError: If the file cannot be read.
    """
    with saved_run.open("rb") as handle:
        return f"{KEPT_PREFIX}{hashlib.file_digest(handle, 'sha256').hexdigest()[:16]}-"


def open_kept(page_folder: Path, saved_run: Path) -> KeptWork | None:
    """
    Open the folder of finished cells for a saved run and the code as it is now.

    Folders of other runs are deleted first: the saved run they belong to is
    gone, so nothing can use them, and each can hold many gigabytes.

    Args:
        page_folder (Path): The folder the page is written in.
        saved_run (Path): The run's saved file (config.BACKTEST_SWEEP_FILENAME).

    Returns:
        KeptWork | None: The folder, held until close() or published().
            Returns None, with a WARNING, when it cannot be made or read or
            another build is using it: the page is then built without it.
    """
    root = page_folder / DASHBOARD_FILES_DIRNAME
    try:
        prefix = kept_prefix(saved_run)
        code = _digest({"code": code_hashes(), "python": platform.python_version(),
                        "libraries": {name: importlib.metadata.version(name)
                                      for name in _LIBRARIES}})
        _remove(root, lambda name: not name.startswith(prefix))
        folder = root / f"{prefix}{code}"
        folder.mkdir(parents=True, exist_ok=True)
        lock = (folder / _LOCK_NAME).open("a", encoding="utf-8")
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            lock.close()
            raise
    except BlockingIOError:
        logging.warning("Another build is using the finished work of this run; this page is "
                        "built without it, and could not be continued if it stopped")
        return None
    except (OSError, importlib.metadata.PackageNotFoundError):
        logging.warning("Finished work cannot be kept for this page, so it could not be "
                        "continued if it stopped", exc_info=True)
        return None
    return KeptWork(folder, lock)
