"""
File: new_models.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Brings the last full backtest up to date after only the forecasting models
    changed. A full backtest takes most of a day, and nearly all of it has
    nothing to do with the models. This module keeps that work. It checks
    that the saved backtest, its page, the pair database and the models'
    forecasts belong together and still give the same figures with today's
    code. It then works out again only what a changed model could change.

    When it is not sure, it refuses, says why, and changes nothing: a wrong
    figure beside right ones would be worse than another full backtest.

Dependencies:
    Imports backtest.py (the saved run's reader and the check of the
    simulator's code), backtester.py (the functions that replay and score the
    models), dashboard.py (how the page packs its data), model_page.py (what
    the Models page says it could not draw), resume.py (the name of a stopped
    build's folder), step_log.py (timed steps in the log), model_lab.py (the
    training, and the forecasts file it leaves), pair_db.py (the pair
    database), treasury.py (the T-bill rates' form) and config.py. It is
    imported by backtest.py alone, only when --new-models-only is given.
    It uses functions those modules keep to themselves (names that start with
    "_") on purpose: the results have to come from the very code a full
    backtest runs, never from a copy of it.

Notes:
    It places no order, reads no account and sends no request to Kalshi. It
    never reads the live settings saved now (live_defaults.json): the models
    are compared under the settings the saved run read, which the run keeps.
"""
import ast
import base64
import contextlib
import dataclasses
import gzip
import itertools
import json
import logging
import os
import platform
import re
import shutil
import sqlite3
import time
import zlib
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from . import backtest, backtester, config, dashboard, model_lab, model_page, pair_db
from .resume import kept_prefix
from .step_log import log_step
from .treasury import SOURCE_CACHE, SOURCE_UNAVAILABLE, RiskFreeRates

# What a refusal tells the reader to do next (Refused.fix)
FIX_FULL_RUN = "full run"
FIX_REBUILD = "rebuild"
FIX_WAIT = "wait"
FIX_AGAIN = "again"
FIX_CAUSE = "cause"
FIX_NOTHING = "nothing"

# The page's data block, and its own chunk (its run's trades), the one chunk
# the page itself holds
_BLOCK_ID, _OWN_CHUNK_ID = "dash-data", "dash-chunk-0"

# A file beside the page (dashboard._chunk_file), with its number
_CHUNK_NAME = re.compile(r"chunk-([0-9]+)\.js")
# The line that names the models newer than the rest of the page (dashboard.models_note_html)
_NOTE_LINE = re.compile(r'<p id="models-note"[^\n]*</p>\n')

# The statements of config.py that list the kinds of model by name, and those
# that list the changes to training by name. Adding a name to one of them
# changes nothing a saved run traded or scored
_KIND_LISTS = frozenset({"MODEL_KINDS", "MODEL_NAMES", "MODEL_CONTRACT_KINDS",
                         "MODEL_CONTRACT_BASE"})
_CHANGE_LISTS = frozenset({"MODEL_CHANGES", "MODEL_TRAINING_CHANGE_NAMES"})


class Refused(Exception):
    """
    The saved backtest cannot be brought up to date safely; nothing was changed.

    Attributes:
        fix (str): What to do about it: FIX_FULL_RUN (run a full backtest),
            FIX_REBUILD (rebuild the page from the saved run), FIX_WAIT
            (something else is running: try again later), FIX_AGAIN (it may
            not happen twice: try once more, then run a full backtest),
            FIX_CAUSE (a full backtest would stop at the same thing: put
            right what the message names, then try again) or FIX_NOTHING
            (the message itself says what to do).
        pair_data (bool): Whether a number in the pair database may be
            wrong, so a full backtest must not start from it.
    """

    def __init__(self, reason: str, fix: str = FIX_FULL_RUN, *, pair_data: bool = False) -> None:
        """
        Say why, in one or two plain sentences.

        Args:
            reason (str): Why, for the person who ran the command.
            fix (str): One of the FIX_ values above.
            pair_data (bool): Keyword-only. As above.
        """
        super().__init__(reason)
        self.fix, self.pair_data = fix, pair_data


# ── The saved run ──────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class CodeSince:
    """
    What was added to the lists of models and of training changes since the saved run.

    Attributes:
        kinds (tuple[str, ...]): The kinds of model added.
        changes (tuple[str, ...]): The names of changes to training added.
    """
    kinds: tuple[str, ...] = ()
    changes: tuple[str, ...] = ()


@dataclass(frozen=True)
class SavedRun:
    """
    The last full backtest, as its saved file holds it.

    Attributes:
        header (dict): The file's first line: its format, the check of the
            simulator's code and when the run was saved.
        inputs (dict): What the run handed the page (backtest.py's
            _DASHBOARD_INPUT_KEYS).
        since (CodeSince): What was added to the lists since.
    """
    header: dict
    inputs: dict
    since: CodeSince

    @property
    def sweep(self) -> backtester.BacktestSweep:
        """The run's results."""
        return self.inputs["sweep"]

    @property
    def models(self) -> backtester.ModelResults:
        """The run's results for the models."""
        return self.inputs["sweep"].models

    @property
    def kinds(self) -> tuple[str, ...]:
        """The kinds of model with results in the run, in the order they were trained."""
        return tuple(kind for kind, *_ in self.models.final_models)


def _without_names(tree: ast.Module, kinds: Iterable[str], changes: Iterable[str]) -> ast.Module:
    """
    Take some kinds of model, and some changes to training, out of config.py's lists of names.

    Only the parsed code in memory is changed, never the file.

    Args:
        tree (ast.Module): config.py, freshly parsed; changed in place.
        kinds (Iterable[str]): The kinds to take out.
        changes (Iterable[str]): The changes to training to take out.

    Returns:
        ast.Module: The same tree.
    """
    drop = {**dict.fromkeys(_KIND_LISTS, frozenset(kinds)),
            **dict.fromkeys(_CHANGE_LISTS, frozenset(changes))}

    def dropped(node: ast.expr | None, names: frozenset[str]) -> bool:
        """Whether an entry of a list is one of the names, written as plain text."""
        return isinstance(node, ast.Constant) and node.value in names

    for statement in tree.body:
        # config.py gives each of these lists a type, which makes it this kind of statement
        if not (isinstance(statement, ast.AnnAssign) and isinstance(statement.target, ast.Name)):
            continue
        names, value = drop.get(statement.target.id), statement.value
        if not names:
            continue
        if isinstance(value, ast.Tuple):
            value.elts = [entry for entry in value.elts if not dropped(entry, names)]
        elif isinstance(value, ast.Dict):
            kept = [(key, entry) for key, entry in zip(value.keys, value.values, strict=True)
                    if not dropped(key, names)]
            value.keys = [key for key, _ in kept]
            value.values = [entry for _, entry in kept]
    return tree


def names_added(source: str, read: set[str], saved_check: str, kinds: Iterable[str],
                changes: Iterable[str]) -> CodeSince | None:
    """
    Find which added names account for config.py's check no longer being the saved run's.

    The added names are taken out of the parsed code and the check is worked
    out again. Only an exact match with the saved check counts: it proves that
    every other statement the simulator reads is the same.

    Args:
        source (str): config.py's text.
        read (set[str]): The names the simulator reads from it.
        saved_check (str): The saved run's check of config.py.
        kinds (Iterable[str]): The kinds of model added. All of them are taken
            out, since the saved run is known to have none.
        changes (Iterable[str]): The changes to training that may have been
            added. Each combination of them is tried, the fewest names first:
            there are few, and each takes a tenth of a second.

    Returns:
        CodeSince | None: The added names; None when no combination matches.
    """
    kinds, candidates = tuple(kinds), tuple(changes)
    for count in range(len(candidates) + 1):
        for added in itertools.combinations(candidates, count):
            # backtest.py's own check, of the code without those names
            if backtest._config_fingerprint(_without_names(ast.parse(source), kinds, added),
                                            read) == saved_check:
                return CodeSince(kinds=kinds, changes=added)
    return None


def code_added_since(saved_parts: Mapping[str, str], kinds_then: Iterable[str],
                     changes_then: Iterable[str]) -> CodeSince:
    """
    Make sure the simulator's code is the saved run's, but for names added to two lists.

    The check of the simulator's code covers config.py's lists of model kinds
    and of changes to training, though a name added to either cannot change a
    trade or a score of the saved run. So when only config.py differs, the
    names added since are looked for (names_added).

    Args:
        saved_parts (Mapping[str, str]): The saved run's check, file by file.
        kinds_then (Iterable[str]): Every kind of model the saved run knew,
            trained or not.
        changes_then (Iterable[str]): The changes to training that were on
            in the saved run. They are never taken out.

    Returns:
        CodeSince: The names added since; empty when nothing was.

    Raises:
        Refused: If anything else in the simulator's code differs.
    """
    changed = backtest._changed_modules(saved_parts, dict(backtest._loaded_simulator_fingerprint()))
    if not changed:
        return CodeSince()
    if changed == ["config.py"]:
        here = Path(backtest.__file__).parent
        read = set().union(*(
            backtest._config_names_read(ast.parse((here / f"{name}.py").read_text("utf-8")))
            for name in backtest._SIMULATOR_MODULES))
        then, on = set(kinds_then), set(changes_then)
        found = names_added((here / "config.py").read_text("utf-8"), read, saved_parts["config"],
                            [kind for kind in (*config.MODEL_KINDS, *config.MODEL_CONTRACT_KINDS)
                             if kind not in then],
                            [name for name in config.MODEL_CHANGES if name not in on])
        if found is not None:
            return found
    raise Refused(
        "The code that finds, sizes or scores trades has changed since the saved backtest: "
        f"{', '.join(changed)}. (A newer version of Python can also cause this.)")


def check_training_settings() -> None:
    """
    Make sure config.py's training settings can be used, before anything reads them.

    Raises:
        Refused: Naming the setting that cannot.
    """
    try:
        # The training reads them with this same function
        model_lab._constants_now()
    except (ValueError, TypeError) as exc:
        raise Refused(f"A training setting in config.py cannot be used: {str(exc).rstrip('.')}. "
                      "Correct it, then run this again.", FIX_NOTHING) from exc


def _check_whole(path: Path) -> None:
    """
    Read a saved run's file to its very end, where gzip checks it against its own checksum.

    Loading the run stops before that check, so a damaged byte could pass for
    another number.

    Args:
        path (Path): The file.

    Raises:
        backtest.SavedSweepError: If the file is damaged.
    """
    try:
        with gzip.open(path, "rb") as handle:
            while handle.read(1 << 24):
                pass
    except (OSError, EOFError, zlib.error) as exc:
        raise backtest.SavedSweepError(f"it is damaged ({exc})") from exc


def load_saved_run(path: Path) -> SavedRun:
    """
    Load the last full backtest, once its code and its models are known to be usable.

    Args:
        path (Path): The saved file (config.BACKTEST_SWEEP_FILENAME in the
            repository's folder).

    Returns:
        SavedRun: The run.

    Raises:
        Refused: If there is no saved run, it cannot be read, it holds no
            models' results, its code differs, a kind it holds is no longer
            asked for or cannot be trained with today's settings, or a
            training setting is mistyped.
    """
    check_training_settings()
    if not path.is_file():
        raise Refused(f"There is no saved backtest ({path.name}).")
    try:
        header = backtest._read_saved_header(path)
        if not isinstance(header["fingerprint_parts"].get("config"), str):
            raise backtest.SavedSweepError("its header line has no check of config.py")
        _check_whole(path)
        inputs = backtest._load_saved_inputs(path)
    except backtest.SavedSweepError as exc:
        raise Refused(f"The saved backtest cannot be used: {exc}.") from exc
    models = inputs["sweep"].models
    if models is None or not models.final_models or not models.cap_replays:
        raise Refused("The saved backtest holds no results for the models.")
    trained = {kind for kind, *_ in models.final_models}
    asked = model_lab.kinds_asked_for()
    gone = [kind for kind in config.MODEL_FILE_KINDS if kind in trained and kind not in asked]
    gone += sorted(trained - set(config.MODEL_FILE_KINDS))
    if gone:
        names = ", ".join(config.MODEL_NAMES.get(kind, kind) for kind in gone)
        raise Refused(f"The saved backtest has results for a model that is switched off or "
                      f"removed now: {names}.")
    singles = [config.MODEL_NAMES[kind] for kind in config.MODEL_FILE_KINDS
               if kind in trained and config.is_contract_kind(kind)]
    # The settings as the training reads them, and its own test of them (model_lab._walk_forward).
    # Without this the update would stop only once everything had been trained
    if singles and model_lab._constants_now().row_weights != model_lab._EVERY_ROW_ALIKE:
        raise Refused("The saved backtest has results for models that learn from single contracts "
                      f"({', '.join(singles)}). They are trained only while MODEL_ROW_WEIGHTS is "
                      '"hour" and MODEL_SIZED_TO_EVENTS is off, and one of the two was changed.')
    since = code_added_since(header["fingerprint_parts"], trained | set(models.not_trained),
                             models.changes)
    return SavedRun(header=header, inputs=inputs, since=since)


def saved_live_settings(sweep: backtester.BacktestSweep) -> config.LiveSettings | None:
    """
    Put the live settings a saved run read back together.

    The run keeps each one in a field of its own. The settings saved now may
    be others, and are never read.

    Args:
        sweep (backtester.BacktestSweep): The saved run's results.

    Returns:
        config.LiveSettings | None: Those settings; None when none were saved
            when the run started.

    Raises:
        Refused: If today's code does not allow them together.
    """
    if sweep.live_origin is None:
        return None
    try:
        # Each setting's value, as the Models page's list of them reads it
        return config.LiveSettings(**backtest.live_values(sweep), origin=sweep.live_origin)
    except ValueError as exc:
        raise Refused(f"The live settings the saved backtest read are not allowed together by "
                      f"today's code: {exc}.") from exc


# ── The page ───────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Page:
    """
    The published backtest page, opened up.

    Attributes:
        text (str): Its whole text.
        block (dict): Its data block: the menus' choices and which file holds
            each choice's results.
        folder (Path): The folder of files beside it, one per scenario.
        risk_free (RiskFreeRates | None): The T-bill rates it was built with.
    """
    text: str
    block: dict
    folder: Path
    risk_free: RiskFreeRates | None


def unpack(packed: str) -> dict:
    """
    Open one packed block of the page, or of a file beside it.

    Args:
        packed (str): The block as the page holds it (dashboard._pack_text).

    Returns:
        dict: What was packed.

    Raises:
        ValueError: If it is not a packed block, or is damaged.
    """
    try:
        return json.loads(gzip.decompress(base64.b64decode(packed, validate=True)))
    except (OSError, EOFError, zlib.error) as exc:
        # Each is how damaged compressed data can show, depending on where the damage is
        raise ValueError(f"damaged data: {exc}") from exc


def packed_in(text: str, name: str) -> str | None:
    """
    Cut a packed block out of a page.

    Args:
        text (str): The page, or the one element that holds the block.
        name (str): The element's id.

    Returns:
        str | None: The block, still packed; None when the element is not
            there exactly once, or never ends.
    """
    # What the page's code writes around the packed text
    head, tail = dashboard._packed_element(name, "|").split("|")
    if text.count(head) != 1:
        return None
    start = text.index(head) + len(head)
    end = text.find(tail, start)
    return None if end < 0 else text[start:end]


def _block_in(page_text: str, name: str) -> dict:
    """
    Read one of the two packed blocks the page itself holds.

    Args:
        page_text (str): The page.
        name (str): The block's id.

    Returns:
        dict: What it holds.

    Raises:
        Refused: If it is missing or damaged; the page's filter bar needs both.
    """
    packed = packed_in(page_text, name)
    try:
        block = None if packed is None else unpack(packed)
    except ValueError:
        block = None
    if not isinstance(block, dict):
        raise Refused("The backtest page has no working filter bar.", FIX_REBUILD)
    return block


def _page_rates(block: Mapping[str, Any]) -> RiskFreeRates | None:
    """
    Read back the T-bill rates a page was built with, so nothing has to be downloaded.

    Args:
        block (Mapping[str, Any]): The page's data block.

    Returns:
        RiskFreeRates | None: Rates that give every day of the page the rate
            it had; rates marked unavailable when the page's only one is 0;
            None when the page was built without any.
    """
    changes = block["mix"]["rf"]
    if changes is None:
        return None
    if [rate for _, rate in changes] == [0.0]:
        return RiskFreeRates((), SOURCE_UNAVAILABLE, None)
    days = pd.to_datetime(block["dates"])
    return RiskFreeRates(tuple((days[row].date(), rate) for row, rate in changes),
                         SOURCE_CACHE, None)


def open_page(path: Path) -> Page:
    """
    Open the published page, and make sure results can be added to it.

    Args:
        path (Path): The page (config.DASHBOARD_FILENAME in the repository's
            folder).

    Returns:
        Page: The page.

    Raises:
        Refused: If it is missing or cannot be read, keeps every result
            inside itself, or has lost its folder.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise Refused(f"The backtest page ({path.name}) cannot be read.", FIX_REBUILD) from exc
    block = _block_in(text, _BLOCK_ID)
    if not block.get("sidecar_dir"):
        raise Refused("The backtest page keeps every result inside itself, so none can be "
                      "added beside it.", FIX_REBUILD)
    folder = path.parent / block["sidecar_dir"]
    if not folder.is_dir():
        raise Refused("The backtest page's folder of files is missing.", FIX_REBUILD)
    return Page(text=text, block=block, folder=folder, risk_free=_page_rates(block))


@contextlib.contextmanager
def _reading_the_page() -> Iterator[None]:
    """
    Take a page whose data is not laid out as today's code reads it for one built by other code.

    Yields:
        None: While the page is read.

    Raises:
        Refused: In place of the error a missing or unexpected part gives.
    """
    try:
        yield
    except (LookupError, TypeError, ValueError, AttributeError) as exc:
        # The error's name and first line, as the training writes them in its log
        raise Refused("The backtest page was built by other code: its data is laid out "
                      f"differently now ({model_lab._one_line(exc)}).", FIX_REBUILD) from exc


def check_page_offers_the_models(saved: SavedRun, page: Page) -> None:
    """
    Make sure the page has the models' menus, where the new results are to appear.

    When it has none, a page rebuilt from the saved run has them, unless the
    run itself lacks something they need. The page's own rule is asked which
    (dashboard._model_why), about a page that shows all the saved run holds.

    Args:
        saved (SavedRun): The saved run, which holds the models' results.
        page (Page): The page.

    Raises:
        Refused: If the page has no menus for the models.
    """
    if page.block.get("model_offer") is True:
        return
    primary, sweep = saved.sweep.primary, saved.sweep
    source = dashboard._grid_source(sweep, primary.trades, primary.equity_df,
                                    saved.inputs["interval_discount"])
    # Which results there are for each model at each size cap; their files' numbers do not matter
    held = {kind: [{choice: 0 for one, at, choice in saved.models.cap_replays
                    if (one, at) == (kind, cap)} or None for cap in source.caps]
            for kind in saved.kinds}
    bands = list(source.bands)
    any_band = dashboard._MODEL_FIXED["spread_band"]
    lacking = dashboard._model_why(
        source, held, bands.index(any_band) if any_band in bands else None,
        off_view=source.tier_binds is not None, close_off=[[]] * len(source.close_days),
        own_close=sweep.buy_min_days_to_close, rebalance_view=source.rebalance_cell is not None,
        maturity_view=source.maturity_cell is not None,
        move_place=dashboard._model_move_place(source, move_view=source.move_cell is not None),
        wait_place=dashboard._model_wait_place(source, wait_view=source.wait_cell is not None))
    if lacking is not None:
        raise Refused("The saved backtest left out results the page needs to offer its models' "
                      f"menus: {dashboard._MODEL_WHY[lacking]}. One of the --no-...-sweep flags "
                      "does that, so run it without them.")
    why = dashboard._MODEL_WHY.get(page.block.get("model_why"), "it was built without them")
    raise Refused(f"The backtest page does not offer its models' menus: {why}.", FIX_REBUILD)


def page_packer(saved: SavedRun, page: Page) -> dashboard._ChunkVisitor:
    """
    Make what packs a model's results for the page, set up as the page's own build was.

    It files each trade under the page's own lists of categories and tags, by
    their places in them, and offers the page's own size caps.

    Args:
        saved (SavedRun): The saved run.
        page (Page): The page.

    Returns:
        dashboard._ChunkVisitor: The packer, with no file packed yet.
    """
    primary, inputs = saved.sweep.primary, saved.inputs
    source = dashboard._grid_source(saved.sweep, primary.trades, primary.equity_df,
                                    inputs["interval_discount"])
    packer = dashboard._ChunkVisitor(
        source, primary.trades, primary.equity_df, inputs["interval_discount"],
        inputs["start_date"], inputs["initial_balance"], inputs["series_categories"],
        risk_free=page.risk_free)
    block = page.block
    # A page whose size caps could not all be simulated offers fewer than the run
    packer.source = replace(source, caps=tuple(cap["value"] for cap in block["caps"]))
    packer.categories = list(block["categories"])
    packer.subcats = [(packer.categories[place], tag) for place, tag in block["subcats"]]
    packer.cat_index = {name: place for place, name in enumerate(packer.categories)}
    packer.sub_index = {pair: place for place, pair in enumerate(packer.subcats)}
    return packer


# ── Check 1: everything belongs to one run ─────────────────────────────────────

def check_page_is_the_runs(saved: SavedRun, page: Page) -> None:
    """
    Make sure the page shows the saved run and no other.

    The page names no run, so this compares what the two hold in common: the
    days, the size caps, the values of k, the scenario the page opens on, the
    starting balance and the models' files.

    Args:
        saved (SavedRun): The saved run.
        page (Page): The page.

    Raises:
        Refused: Naming what does not match.
    """
    primary, block = saved.sweep.primary, page.block
    source = dashboard._grid_source(saved.sweep, primary.trades, primary.equity_df,
                                    saved.inputs["interval_discount"])
    band, k, cap = source.primary
    shown = [block[name][place]["value"] for name, place in
             zip(("bands", "ks", "caps"), block["primary"], strict=True)]
    dates = [day.date().isoformat() for day in pd.to_datetime(list(primary.equity_df["date"]))]
    caps = [entry["value"] for entry in block["caps"]]
    compared = {
        "days": block["dates"] == dates,
        # A page may offer fewer size caps than the run, never others
        "size caps": set(caps) <= set(source.caps) and caps == sorted(caps),
        "values of k": [entry["value"] for entry in block["ks"]] == list(source.ks),
        "main scenario": shown == [list(source.bands[band]), source.ks[k], source.caps[cap]],
        "starting balance": block["mix"]["start"] == saved.inputs["initial_balance"],
        "models": block["model_digest"] == dashboard._model_files(saved.models)["model_digest"],
    }
    wrong = [name for name, same in compared.items() if not same]
    if wrong:
        raise Refused("The backtest page belongs to another run than the saved backtest: its "
                      f"{', '.join(wrong)} differ.", FIX_REBUILD)


def _final_files(results: backtester.ModelResults | model_lab.TrainingRun
                 ) -> dict[str, tuple[str, str]]:
    """
    Name the final model file of each kind that has one.

    Args:
        results (backtester.ModelResults | model_lab.TrainingRun): A run's
            results for the models, or a training.

    Returns:
        dict[str, tuple[str, str]]: The kind -> its file's name and SHA-256,
            as a forecasts file names them (model_lab.forecasts_belong_to).
    """
    return {kind: (file, digest) for kind, file, digest, *_ in results.final_models}


def _with_files_beside(path: Path) -> list[str]:
    """
    Name a SQLite file and every file SQLite left beside it, for a message that says to delete them.

    Args:
        path (Path): The file; it need not exist.

    Returns:
        list[str]: Such as "models/predictions.sqlite" and "predictions.sqlite-journal".
    """
    return [os.path.relpath(path, backtest.PROJECT_ROOT),
            *(side.name for side in pair_db.files_beside(path))]


def refuse_unfinished_changes(forecasts: Iterable[Path]) -> None:
    """
    Refuse while another program's unfinished change sits beside a forecasts file.

    Args:
        forecasts (Iterable[Path]): The files to look at.

    Raises:
        Refused: Naming the file; _with_advice adds what to do.
    """
    for path in forecasts:
        if model_lab.unfinished_change(path):
            raise Refused(f"Another program is changing {os.path.relpath(path, backtest.PROJECT_ROOT)}"
                          ", or was stopped in the middle of it.", FIX_WAIT)


def _unreadable(what: str, exc: Exception) -> Refused:
    """
    Refuse for a SQLite file that cannot be read.

    Args:
        what (str): What the file holds, to start the sentence.
        exc (Exception): The error, or the one it was raised from.

    Returns:
        Refused: The refusal. A file another program has locked is not
            damaged, so waiting is enough.
    """
    locked = getattr(exc.__cause__ or exc, "sqlite_errorcode", None) == sqlite3.SQLITE_BUSY
    return Refused(f"{what} cannot be read: {exc}.", FIX_WAIT if locked else FIX_FULL_RUN)


def forecasts_of(saved: SavedRun, files: Sequence[Path], pair_data: Path,
                 damaged: Collection[Path] = ()) -> tuple[Path, str]:
    """
    Find the forecasts file that holds the saved run's models, and check the pair database with it.

    Training replaces the forecasts file, so an earlier try that stopped after
    training leaves the saved run's forecasts under a second name alone.

    Args:
        saved (SavedRun): The saved run.
        files (Sequence[Path]): Where to look, in order: the second name,
            then the file training leaves, which says why when neither is
            the saved run's.
        pair_data (Path): The pair database.
        damaged (Collection[Path]): Those of the files known to be damaged
            somewhere (model_lab.damaged). None of their forecasts can be trusted.

    Returns:
        tuple[Path, str]: The file, and when the pair database it was made
            from was built.

    Raises:
        Refused: If none is the saved run's and whole, one cannot be read or
            is being changed, or the pair database was built again since.
    """
    refuse_unfinished_changes(files)
    wanted = _final_files(saved.models)
    for path in files:
        if not path.exists():
            refusal = Refused("There is no file of the models' forecasts in the models folder.")
            continue
        try:
            # Which final models, and which pair database, the file was written with
            holds, built_at = model_lab.forecasts_belong_to(path)
        except (model_lab.ModelLabError, sqlite3.Error, UnicodeDecodeError) as exc:
            refusal = _unreadable("The models' forecasts", exc)
            if refusal.fix == FIX_WAIT:
                # It may be the saved run's, whatever the other file holds
                raise refusal from exc
            continue
        if holds != wanted:
            refusal = Refused("The saved backtest's forecasts are gone: the models on this "
                              "computer were trained again after it.")
        elif path in damaged:
            refusal = Refused("The saved backtest's forecasts cannot be trusted: their file is "
                              "damaged.")
        elif pair_data_built_at(pair_data) != built_at:
            refusal = Refused("The pair database was built again since the saved backtest.")
        else:
            return path, built_at
    raise refusal


def pair_data_built_at(path: Path) -> str:
    """
    Read when the pair database was built.

    Args:
        path (Path): The database.

    Returns:
        str: The moment, as the database writes it; "" when it does not say.

    Raises:
        Refused: If it is missing or cannot be read.
    """
    try:
        # pair_db's own reader: it refuses any other file, and never changes this one
        conn = pair_db.open_read_only(path)
        try:
            row = conn.execute("SELECT value FROM meta WHERE key = 'built_at'").fetchone()
        finally:
            conn.close()
    except (pair_db.PairDataError, sqlite3.Error, OSError) as exc:
        raise _unreadable("The pair database", exc) from exc
    return "" if row is None else str(row[0])


# ── The pairs the models chose from ────────────────────────────────────────────

@dataclass(frozen=True)
class Pairs:
    """
    The pairs the saved run's models, and its saved live settings, could have bought.

    Attributes:
        live (config.LiveSettings | None): The live settings the run read.
        rule (Any): Those settings as the Models page reads them
            (backtester._SavedRule).
        models (list[dict]): Every pair a model may buy.
        saved (list[dict] | None): The pairs the saved settings' own rules
            allow; None when they have no column of their own.
        rules (list[dict] | None): The pairs "My rules" allows a model; None
            when there are no such rules.
        family (Any): The saved results the pairs were read from, for the
            dates and the balance they were simulated with.
    """
    live: config.LiveSettings | None
    rule: Any
    models: list[dict]
    saved: list[dict] | None
    rules: list[dict] | None
    family: Any

    @property
    def of_the_live_model(self) -> list[dict]:
        """The pairs the saved settings buy from when they trade a model, all of them or "My rules"."""
        return self.rules if self.rule.trades_own_rules else self.models


def find_pairs(saved: SavedRun) -> Pairs:
    """
    Read back, from the saved run, the pairs its models were tested on.

    A full backtest finds them by going through every price it fetched. Here
    they come from the results it saved for the page's menus, picked in the
    order a full backtest picks them (backtester._sweep_from_candidates).

    Args:
        saved (SavedRun): The saved run.

    Returns:
        Pairs: The pairs.

    Raises:
        Refused: If the run was told to leave those results out, or the saved
            settings' spread band is not one of the page's.
    """
    sweep = saved.sweep
    live = saved_live_settings(sweep)
    # How the Models page reads the saved settings: one column of their own, or a model's
    rule = backtester._saved_rule(live, saved.models.saved_read_on, sweep.primary.size_cap)
    close = sweep.close_sweep
    # The run's own pairs, by spread band: every one of these results holds the same.
    # The other weightings (weight_sweep) are not read: they size those same pairs
    # another way, so they hold no pair that the results here lack
    own = sweep.rebalance_sweep or sweep.sell_sweep
    family = close or own
    if family is None:
        raise Refused("The saved backtest left out the pairs the models chose from (it was run "
                      "with --no-close-sweep, --no-rebalance-sweep and --no-sell-sweep, or "
                      "with --no-band-sweep).")
    by_band = own.entries_by_band if own is not None else {}
    tier_off = own.off_entries_by_band if own is not None else {}
    close_on = close.entries_by_days if close is not None else {}
    close_off = close.off_entries_by_days if close is not None else {}
    # The run's own "Skip if closing within": the sweep records "off" as False
    own_close = sweep.buy_min_days_to_close or None
    no_band = config.time_series_spread_band((0.0, 1.0))
    if no_band in close_off.get(0, {}):
        models = close_off[0][no_band]
    elif own_close is None and no_band in tier_off:
        models = tier_off[no_band]
    else:
        raise Refused("The saved backtest left out the pairs the models chose from (one of the "
                      "--no-...-sweep flags does that).")

    def allowed_by(settings: config.LiveSettings) -> list[dict]:
        """The pairs some settings' own rules allow, or a refusal saying why there are none."""
        found = backtester._saved_entries_found(
            settings, model_entries=models, no_band=no_band, entries_by_band=by_band,
            tier_off_entries=tier_off, close_entries=close_on, close_off_entries=close_off,
            own_close=own_close)
        if found is None:
            band = config.time_series_spread_band(settings.spread_band)
            # Every band the page offers is in each group of results the run kept
            if any(band in kept for kept in (by_band, *close_on.values())):
                raise Refused("The saved backtest left out the pairs the live settings it read "
                              "allow (one of the --no-...-sweep flags does that).")
            raise Refused("The saved backtest holds no pairs for the live settings it read: the "
                          f"spread band {band[0] * 100:g}% to {band[1] * 100:g}% is not one the "
                          "page offers.")
        return found

    own_pairs = None if rule.settings is None else allowed_by(rule.settings)
    rules_pairs = None
    if rule.own_rules is not None:
        # Settings without tier floors already found exactly these
        rules_pairs = (own_pairs if own_pairs is not None and not rule.settings.tier_floors
                       else allowed_by(rule.own_rules))
    return Pairs(live=live, rule=rule, models=models, saved=own_pairs, rules=rules_pairs,
                 family=family)


# ── The models' results, worked out again ──────────────────────────────────────

def results_for(saved: SavedRun, pairs: Pairs, run: model_lab.TrainingRun
                ) -> backtester.ModelResults | None:
    """
    Replay and score some trained models exactly as the saved run's backtest did.

    Args:
        saved (SavedRun): The saved run: its dates, balance, k and size caps.
        pairs (Pairs): Its pairs.
        run (model_lab.TrainingRun): The trained models.

    Returns:
        backtester.ModelResults | None: Their results; None when they could
            not be worked out (the log says why).
    """
    primary = saved.sweep.primary
    # The one function that builds the models' results, for a full backtest too
    return backtester._model_results(
        run, saved=pairs.rule, entries=pairs.models, saved_entries=pairs.saved,
        rules_entries=pairs.rules, start_date=pairs.family.start_date,
        initial_balance=pairs.family.initial_balance, run_k=primary.k,
        series_categories=saved.inputs["series_categories"],
        caps=tuple(sorted({cap for _, cap, _ in saved.models.cap_replays})),
        end_date=backtester._curve_end_date(primary),
        rank_by=saved.sweep.rank_by, live=pairs.live)


# ── Comparing results ──────────────────────────────────────────────────────────

def first_difference(old: Any, new: Any, where: str = "", _seen: set | None = None) -> str | None:
    """
    Find the first place where two sets of results differ, comparing everything they hold.

    Plain == is not enough here: a trade leaves some of its fields out of it
    (its prices while open, for one), a table cannot be compared with it, and
    a missing number is never equal to itself.

    Args:
        old (Any): One value: a result, a table, a list, a number.
        new (Any): The other.
        where (str): What the two are, for the answer.
        _seen (set | None): The pairs of objects already compared, so a result
            several views share is read once.

    Returns:
        str | None: Where they first differ, such as "all.replays.Logit.trades[3].count";
            None when they are the same.
    """
    seen = set() if _seen is None else _seen
    if old is new:
        return None
    if type(old) is not type(new):
        return where or "the kind of value"
    if dataclasses.is_dataclass(old) and not isinstance(old, type):
        if (id(old), id(new)) in seen:
            return None
        for field in dataclasses.fields(old):
            found = first_difference(getattr(old, field.name), getattr(new, field.name),
                                     f"{where}.{field.name}", seen)
            if found:
                return found
        seen.add((id(old), id(new)))
        return None
    if isinstance(old, Mapping):
        # The order counts too: the page lists a table's rows in it
        if list(old) != list(new):
            return f"{where} (its entries)"
        return next(filter(None, (first_difference(old[key], new[key], f"{where}.{key}", seen)
                                  for key in old)), None)
    if isinstance(old, list | tuple):
        if len(old) != len(new):
            return f"{where} (how many: {len(old)} and {len(new)})"
        return next(filter(None, (first_difference(one, two, f"{where}[{place}]", seen)
                                  for place, (one, two) in enumerate(zip(old, new, strict=True)))),
                    None)
    if isinstance(old, pd.DataFrame):
        if (list(old.columns) != list(new.columns) or list(old.dtypes) != list(new.dtypes)
                or not old.index.equals(new.index)):
            return f"{where} (its columns or rows)"
        return next((f"{where}.{name}" for name in old.columns
                     if not old[name].equals(new[name])), None)
    return None if old == new or (old != old and new != new) else where


def _part_of(results: backtester.ModelResults, kinds: Iterable[str]) -> dict[str, Any]:
    """
    Take out of some results what belongs to certain kinds of model and to the saved settings.

    Args:
        results (backtester.ModelResults): The results.
        kinds (Iterable[str]): The kinds.

    Returns:
        dict[str, Any]: Everything they hold about those kinds and about the
            saved settings, but the time of the training, the comparison
            with Kalshi's price (_yardstick_difference compares that) and
            what each input column does to a forecast (input_effects, shap
            and conditional_shap), which training measures again when only
            the way of measuring changed and which no other result depends on.
            The single-contract models' own table (contract_views) is in it
            only when one of those kinds is such a model.
    """
    kinds = set(kinds)
    kinds = [kind for kind in config.MODEL_FILE_KINDS if kind in kinds]
    names = [config.MODEL_NAMES[kind] for kind in kinds]
    # A model's column, or the saved settings' own
    columns = names + ([] if results.saved_name is None else [results.saved_name])

    def caps(scores: Any, *figures: str) -> dict[str, dict]:
        """What a view, a month or a band says of the hours a chance is the most it may be."""
        return {name: {column: getattr(scores, name).get(column) for column in columns}
                for name in figures}

    part: dict[str, Any] = {name: getattr(results, name) for name in (
        "saved_name", "saved_model_kind", "saved_model_rules", "saved_read_on", "kept_settings",
        "settle_dropped", "first_month", "data_through", "held_rebalance", "rank_by")}
    for name in ("entry_check", "calibration", "importance", "history", "month_checks", "picked"):
        table = getattr(results, name)
        part[name] = {kind: table.get(kind) for kind in kinds}
    part["final_models"] = [final for final in results.final_models if final[0] in kinds]
    part["views"] = {
        f"{start} {row_set}": {
            **{name: getattr(view, name) for name in (
                "start", "end", "row_set", "rows", "events", "set_aside_pairs",
                "saved_trades_set_aside")},
            "metrics": {metric: {column: cells.get(column) for column in columns}
                        for metric, cells in view.metrics.items()},
            "replays": {column: view.replays.get(column) for column in columns},
            "trades_excluded": {column: view.trades_excluded.get(column) for column in columns},
            "not_measured": [column for column in view.not_measured if column in columns],
            **caps(view, "at_cap", "cap_size", "cap_stake")}
        for (start, row_set), view in results.views.items()}
    # Each month, and each band of mid spread, is also scored for Kalshi's own
    # price, which no model changes
    price = config.MODEL_YARDSTICK_NAMES["price"]
    for name in ("month_scores", "band_scores"):
        part[name] = {
            str(key): {"rows": scores.rows, "events": scores.events,
                       "metrics": {metric: {column: cells.get(column)
                                            for column in (*columns, price)}
                                   for metric, cells in scores.metrics.items()},
                       **caps(scores, "at_cap", "cap_size")}
            for key, scores in getattr(results, name).items()}
    singles = [config.MODEL_NAMES[kind] for kind in kinds if config.is_contract_kind(kind)]
    if singles:
        # How many hours comes first: _SHARED_SETTINGS names the setting that decides it
        part["contract_views"] = {
            f"{start} {row_set}": {
                **{name: getattr(table, name) for name in (
                    "rows", "start", "end", "row_set", "contracts", "events", "share_yes")},
                "metrics": {metric: {column: cells.get(column) for column in (*singles, price)}
                            for metric, cells in table.metrics.items()}}
            for (start, row_set), table in results.contract_views.items()}
    part["cap_replays"] = {" ".join(map(str, key)): point
                           for key, point in (results.cap_replays or {}).items()
                           if key[0] in kinds}
    mine = results.rules_replays
    part["rules_replays"] = mine if mine is None or isinstance(mine, str) else {
        **{name: getattr(mine, name) for name in (
            "spread_band", "buy_min_days_to_close", "tier_floors_dropped")},
        "replays": {str(start): {name: row.get(name) for name in names}
                    for start, row in mine.replays.items()},
        "trades_excluded": {str(start): {name: row.get(name) for name in names}
                            for start, row in mine.trades_excluded.items()}}
    return part


def _yardstick_difference(old: backtester.ModelYardstick | None,
                          new: backtester.ModelYardstick | None,
                          kinds: Iterable[str]) -> str | None:
    """
    Compare some kinds' scores beside Kalshi's own price.

    Every forecast is scored on the same hours, those for which every model
    has one. So an hour one changed model lacks moves every model's scores a
    little, and the scores are compared only where the same number of hours
    was left out. How many hours there were, scored and left out together,
    depends on no model and must always agree.

    Args:
        old (backtester.ModelYardstick | None): One comparison.
        new (backtester.ModelYardstick | None): The other.
        kinds (Iterable[str]): The kinds whose scores must agree.

    Returns:
        str | None: Where they first differ; None when they agree, or there is
            no old one.
    """
    if old is None or new is None:
        # A saved run that could not work it out has none to hold the new one to
        return None if old is None else "the comparison with Kalshi's price"
    found = first_difference(
        *({name: getattr(one, name) for name in (
            "months", "rules", "why_no_purchases", "first_hour_purchases")}
          for one in (old, new)), "yardstick")
    if found:
        return found
    # The simple forecasts (Kalshi's price, the monthly k, the saved k) and these kinds'
    kinds = set(kinds)
    wanted = [name for name in old.forecasts
              if name in config.MODEL_YARDSTICK_NAMES or name in kinds]
    for name in ("hours", "purchases", "without_first"):
        one, two = getattr(old, name), getattr(new, name)
        if one is None or two is None:
            if one is not two:
                return f"yardstick.{name}"
            continue
        if one.rows + one.left_out != two.rows + two.left_out:
            return f"yardstick.{name}: how many there were"
        if one.left_out != two.left_out:
            continue
        found = first_difference(
            [one.events, one.share_paid, {key: one.scores.get(key) for key in wanted}],
            [two.events, two.share_paid, {key: two.scores.get(key) for key in wanted}],
            f"yardstick.{name}")
        if found:
            return found
    return None


def results_difference(old: backtester.ModelResults, new: backtester.ModelResults,
                       kinds: Iterable[str]) -> str | None:
    """
    Compare everything two sets of results hold about some kinds and about the saved settings.

    Args:
        old (backtester.ModelResults): The saved run's results.
        new (backtester.ModelResults): Results worked out again.
        kinds (Iterable[str]): The kinds that must agree exactly.

    Returns:
        str | None: Where they first differ; None when they agree. The time
            of the training is not compared.
    """
    kinds = tuple(kinds)
    return (first_difference(_part_of(old, kinds), _part_of(new, kinds), "results")
            or _yardstick_difference(old.yardstick, new.yardstick, kinds))


# ── Check 2: the same results ──────────────────────────────────────────────────

# The settings that can change the results of a model that learned nothing new
# (model_lab.settings_changed_since): what depends on each, and where the results then first
# differ (results_difference)
_SHARED_SETTINGS = {
    "MODEL_WEIGHT_MIN_LIFE_HOURS": ("The monthly k that every model is compared with",
                                    re.compile(r"yardstick\.months")),
    "MODEL_TEST_SAMPLE_ROWS": ("How many test hours the scores count",
                               re.compile(r"results\.views\.[^.]+\.rows")),
    "MODEL_TEST_SAMPLE_CONTRACT_ROWS": ("How many contract hours the single-contract scores count",
                                        re.compile(r"results\.contract_views\.[^.]+\.rows"))}


def check_shared_settings(forecasts: Path) -> None:
    """
    Make sure no setting changed that can change the results of models that learned nothing new.

    The checks of the results cannot see one before the training: they read
    what it gave the saved run from the forecasts file.

    Args:
        forecasts (Path): The saved run's forecasts file (forecasts_of).

    Raises:
        Refused: If one did, or the file cannot be read.
    """
    try:
        # The values the file was written with, beside those config.py has now
        changed = model_lab.settings_changed_since(forecasts)
    except (model_lab.ModelLabError, sqlite3.Error) as exc:
        raise _unreadable("The models' forecasts", exc) from exc
    if changed:
        raise Refused(" ".join(
            f"{name} was {then} when the saved models' forecasts were written, and is {now} now. "
            f"{_SHARED_SETTINGS[name][0]} depends on it, so updating the models alone is not "
            "enough." for name, (then, now) in changed.items()))


def _not_the_saved_results(where: str, otherwise: str) -> Refused:
    """
    Refuse for results that came out differently than the full run saved them.

    A wrong number in a file does that too, and nothing here can tell which
    it was: SQLite's own check looks at no number.

    Args:
        where (str): Where they first differ (results_difference).
        otherwise (str): What to say of them, in a whole sentence, unless they
            differ in what depends on one of _SHARED_SETTINGS.

    Returns:
        Refused: The refusal.
    """
    wrong = "when a number in the saved forecasts or in the pair database is wrong"
    for setting, (what, place) in _SHARED_SETTINGS.items():
        if place.match(where):
            return Refused(f"{what} came out differently than in the saved backtest. That happens "
                           f"when {setting} was changed, when the code behind it was, and {wrong}.",
                           pair_data=True)
    return Refused(f"{otherwise} That happens when a setting or the code behind them was changed, "
                   f"and {wrong}.", pair_data=True)


def kind_to_check(saved: SavedRun) -> str:
    """
    Choose the one saved model whose results are worked out again before anything is trained.

    Args:
        saved (SavedRun): The saved run.

    Returns:
        str: The kind the live settings trade when it has results, else the
            first kind with results. Never the average, whose results need
            all four pair models' beside them.

    Raises:
        Refused: If only the average has results.
    """
    kinds = [kind for kind in saved.kinds if kind != config.MODEL_AVERAGE_KIND]
    if not kinds:
        raise Refused("The saved backtest holds no results for any single model.")
    return saved.models.saved_model_kind if saved.models.saved_model_kind in kinds else kinds[0]


def check_same_results(saved: SavedRun, pairs: Pairs, forecasts: Path, kind: str) -> None:
    """
    Work one saved model's results out again, and make sure they come out exactly the same.

    This catches what the check of the simulator's code cannot: a change to
    how forecasts are read or scored, or another version of a library. It
    compares every figure, the saved settings' own column included, because
    when every model is about to be trained again there is no unchanged one
    left to compare afterwards.

    Args:
        saved (SavedRun): The saved run.
        pairs (Pairs): Its pairs.
        forecasts (Path): Its forecasts file (forecasts_of).
        kind (str): The kind to work out (kind_to_check).

    Raises:
        Refused: If they cannot be worked out, or anything differs.
    """
    try:
        # The saved training run, for this kind alone, read from the file it left
        run = model_lab.run_from_file(forecasts, (kind,), changes=saved.models.changes,
                                      settle_dropped=saved.models.settle_dropped)
    except (model_lab.ModelLabError, sqlite3.Error, ValueError) as exc:
        raise _unreadable(f"The {config.MODEL_NAMES[kind]} model's saved forecasts", exc) from exc
    again = results_for(saved, pairs, run)
    if again is None or (again.yardstick is None and saved.models.yardstick is not None):
        # A file locked for a moment does this too, so nothing is known about the code yet
        raise Refused(f"The {config.MODEL_NAMES[kind]} model's saved results could not be worked "
                      "out; the log says why.", FIX_AGAIN)
    where = results_difference(saved.models, again, (kind,))
    if where:
        raise _not_the_saved_results(
            where, f"The {config.MODEL_NAMES[kind]} model's results came out differently than in "
                   f"the saved backtest ({where}).")


# ── Check 3: the same page code ────────────────────────────────────────────────

def _page_chunk(page: Page, number: int) -> dict:
    """
    Read one of the files beside the page.

    Args:
        page (Page): The page.
        number (int): The file's number.

    Returns:
        dict: What it holds: a trade list's figures, and the texts they use.

    Raises:
        Refused: If it is missing or damaged.
    """
    path = dashboard._chunk_file(page.folder, number)
    try:
        return unpack(dashboard._chunk_file_packed(path.read_text(encoding="utf-8")))
    except (OSError, ValueError) as exc:
        raise Refused(f"A file the backtest page uses ({path.name}) is missing or damaged.",
                      FIX_REBUILD) from exc


def _numbers_in(value: Any) -> Iterator[int]:
    """
    Go through the numbers of files that a part of the page's data holds.

    Args:
        value (Any): The part: lists and dicts, one inside another, of
            numbers and gaps.

    Yields:
        int: Each number. A Sell block has -1 where it needs no file.
    """
    if isinstance(value, int):
        yield value
    elif isinstance(value, list | dict):
        for one in value.values() if isinstance(value, dict) else value:
            yield from _numbers_in(one)


def check_model_files_are_there(page: Page) -> None:
    """
    Make sure no file the models' menus read is missing, whichever model it is of.

    An update adds to the page's menus, so one that shows nothing for a
    choice would stay that way, even when no model changed.

    Args:
        page (Page): The page.

    Raises:
        Refused: Naming the first that is missing.
    """
    for path in (dashboard._chunk_file(page.folder, number)
                 for number in sorted(set(_numbers_in(page.block["grid_model"])))):
        if not path.is_file():
            raise Refused(f"A file the backtest page uses ({path.name}) is missing or damaged.",
                          FIX_REBUILD)


def check_same_page_code(saved: SavedRun, page: Page, kind: str) -> None:
    """
    Make sure today's code draws the page as it was drawn, before anything is added to it.

    The check of the simulator's code does not cover the page's code. So one
    saved model's results are packed again and compared with the files the
    page already uses, and the filter bar is drawn again from the page's own
    data and looked for in the page, with the script that reads both.

    Args:
        saved (SavedRun): The saved run.
        page (Page): The page.
        kind (str): The model to pack (kind_to_check).

    Raises:
        Refused: If anything differs.
    """
    packer = page_packer(saved, page)
    # As if one file were packed already: only the page's own chunk is packed another way
    packer.chunks = [None]
    replays = {key: point for key, point in saved.models.cap_replays.items() if key[0] == kind}
    ids = packer.pack_models(replace(saved.models, cap_replays=replays),
                             packer.axis[-1] if len(packer.axis) else None)
    there = page.block["grid_model"].get(kind)
    if ids is None or there is None or len(there) != len(ids[kind]):
        raise Refused("The backtest page was built by other code: its models' menus do not fit "
                      "the saved backtest.", FIX_REBUILD)
    compared: set[tuple[int, int]] = set()
    for mine, theirs in zip(ids[kind], there, strict=True):
        if mine is None or theirs is None or list(mine) != list(theirs):
            raise Refused("The backtest page was built by other code: its models' menus do not "
                          "fit the saved backtest.", FIX_REBUILD)
        compared.update((mine[choice], theirs[choice]) for choice in mine)
    for one, two in sorted(compared):
        if unpack(packed_in(packer.chunks[one], f"dash-chunk-{one}")) != _page_chunk(page, two):
            raise Refused("The backtest page was built by other code: the same trades are "
                          "written differently now.", FIX_REBUILD)
    # The bar, drawn again from the page's own data, and the script that reads it
    if filter_bar(saved, page, page.block) not in page.text or dashboard._FILTER_JS not in page.text:
        raise Refused("The backtest page was built by other code: its filter bar is drawn "
                      "differently now.", FIX_REBUILD)
    # The comparison of the two rankings is drawn again only after the live model is retrained
    ranking = "" if saved.sweep.live_model is None else dashboard._section_ranking_replays(
        saved.sweep, risk_free=page.risk_free)
    if ranking not in page.text:
        raise Refused("The backtest page was built by other code: its comparison of the two "
                      "rankings is drawn differently now.", FIX_REBUILD)


def filter_bar(saved: SavedRun, page: Page, block: dict) -> str:
    """
    Draw the page's filter bar from a data block.

    Args:
        saved (SavedRun): The saved run.
        page (Page): The page, whose own chunk gives the counts beside the
            bar's categories and tags.
        block (dict): The data block the bar is for.

    Returns:
        str: The bar's HTML.

    Raises:
        Refused: If the page does not hold its own chunk.
    """
    own = _block_in(page.text, _OWN_CHUNK_ID)
    counts = {name: {"n": view["n"]} for name, view in own["list"]["views"].items()}
    return dashboard._filter_bar_html(
        block, counts, own_close=saved.sweep.buy_min_days_to_close,
        model_saved=saved.models.saved_model_kind)


# ── All of them, in order ──────────────────────────────────────────────────────

@dataclass(frozen=True)
class Checked:
    """
    A saved backtest that passed every check, ready to be brought up to date.

    Attributes:
        saved (SavedRun): The run.
        page (Page): Its page.
        pairs (Pairs): Its pairs.
        forecasts (Path): Its forecasts file.
        built_at (str): When the pair database it was trained on was built.
    """
    saved: SavedRun
    page: Page
    pairs: Pairs
    forecasts: Path
    built_at: str


def starting_checks(saved: SavedRun, page_file: Path, pair_data: Path,
                    forecasts: Sequence[Path]) -> Checked:
    """
    Make every check that comes before any training. Nothing is changed.

    Args:
        saved (SavedRun): The saved backtest (load_saved_run, the first check).
        page_file (Path): The backtest page.
        pair_data (Path): The pair database.
        forecasts (Sequence[Path]): Where the saved run's forecasts file may
            be, in order.

    Returns:
        Checked: Everything the next steps need.

    Raises:
        Refused: At the first check that fails.
    """
    with _reading_the_page():
        page = open_page(page_file)
        check_page_offers_the_models(saved, page)
        check_page_is_the_runs(saved, page)
        check_model_files_are_there(page)
    found, built_at = forecasts_of(saved, forecasts, pair_data)
    pairs = find_pairs(saved)
    kind = kind_to_check(saved)
    logging.info("Checking that the %s model's saved results come out the same today",
                 config.MODEL_NAMES[kind])
    try:
        check_same_results(saved, pairs, found, kind)
    except Refused:
        # Another command may have trained the models during the check, which is then the reason
        forecasts_of(saved, forecasts, pair_data)
        raise
    with _reading_the_page():
        check_same_page_code(saved, page, kind)
    return Checked(saved=saved, page=page, pairs=pairs, forecasts=found, built_at=built_at)


# ── Training, and the new results ──────────────────────────────────────────────

@dataclass(frozen=True)
class Update:
    """
    The saved run brought up to date.

    Attributes:
        changed (tuple[str, ...]): The kinds of model whose results are new:
            trained again since the saved run, or added to it.
        sweep (backtester.BacktestSweep): The run's results with the new ones
            in place.
    """
    changed: tuple[str, ...]
    sweep: backtester.BacktestSweep


def _not_trained(why: str) -> Refused:
    """
    Refuse for models that did not train.

    The pair database was whole when the command began (run), but it may have
    been damaged since, or in use by another program then.

    Args:
        why (str): What failed, in whole sentences.

    Returns:
        Refused: The refusal. A full backtest makes a new pair database, and
            puts right no other failure.
    """
    path, fix = config.PAIR_DATA_FILE, FIX_CAUSE
    try:
        # The training's own first steps, which refuse a database it cannot learn from
        with contextlib.closing(pair_db.open_read_only(path)) as conn:
            model_lab._read_database(conn, path)
    except model_lab.ModelLabError:
        return Refused(f"{why} The pair database does not hold what today's code trains on.")
    except pair_db.PairDataError as exc:
        # The training stopped there too, so why says it already
        return Refused(why, _unreadable("The pair database", exc).fix)
    except sqlite3.Error as exc:
        fix = _unreadable("The pair database", exc).fix
    if model_lab.damaged(path):
        return Refused(f"{why} The pair database is damaged.", pair_data=True)
    return Refused(why, fix)


def train_again(checked: Checked) -> model_lab.TrainingRun:
    """
    Train the models whose settings or code changed, and make sure the rest of the run still fits.

    Training reuses every monthly and final model whose settings, code and
    data are unchanged, so only the changed ones take time. When the forecasts
    file does not match its checksum, it also makes every forecast and every
    final model again.

    Args:
        checked (Checked): The saved run (starting_checks).

    Returns:
        model_lab.TrainingRun: Every model asked for now, trained or reused.

    Raises:
        Refused: If the training fails, a model that has results (or was
            added) does not train, another program is changing the forecasts,
            or the data or the months tested are not the saved run's.
    """
    models = checked.saved.models
    # In a process of its own, as in a full backtest, so its memory is given back
    run = model_lab.train_in_process(config.PAIR_DATA_FILE, config.MODELS_DIR,
                                     log_file=config.MODEL_LAB_LOG_FILE)
    if isinstance(run, str):
        # A training refuses such a change itself. Said the way every other step here says it
        refuse_unfinished_changes([config.MODELS_DIR / config.MODEL_PREDICTIONS_FILENAME])
        raise _not_trained(f"The models could not be trained: {run.rstrip('.')}.")
    trained = {kind for kind, *_ in run.final_models}
    # A kind that did not train in the saved run either may stay that way
    failed = [kind for kind in model_lab.kinds_asked_for()
              if kind not in trained and kind not in models.not_trained]
    if failed:
        # Each reason is a whole sentence of its own
        why = " ".join(run.not_trained.get(kind, f"{config.MODEL_NAMES[kind]} was not trained.")
                       for kind in failed)
        raise _not_trained(f"No results were changed, because a model did not train. {why}")
    # Before the new forecasts are read, which would read what is beside them too
    refuse_unfinished_changes([run.predictions_file])
    # The database may have been built again while the models trained
    if not (checked.built_at == model_lab.forecasts_belong_to(run.predictions_file)[1]
            == pair_data_built_at(config.PAIR_DATA_FILE)):
        raise Refused("The pair database was built again while the models were training.")
    months = tuple(sorted({start for start, _ in models.views}))
    if (run.data_through, run.first_month, tuple(run.tested_months)) != (
            models.data_through, models.first_month, months):
        raise Refused("The models are tested on other months now than in the saved backtest.",
                      pair_data=True)
    return run


def check_same_numbers(before: Path, after: Path) -> None:
    """
    Make sure the training read the same numbers from the pair database as the saved run's did.

    The moment the database was built stays the same when a byte of the file
    goes bad, and SQLite's own check can miss it too. A model that learned
    from the wrong number would then pass for a changed one. So the hours in
    both forecasts files are compared, by what each says the database held.

    Args:
        before (Path): The saved run's forecasts file.
        after (Path): The one the training left.

    Raises:
        Refused: If an hour in both has two different fingerprints, or a file
            cannot be read.
    """
    try:
        differ = model_lab.same_hours_differ(before, after)
    except (model_lab.ModelLabError, sqlite3.Error) as exc:
        raise _unreadable("The models' forecasts", exc) from exc
    if differ:
        raise Refused("The pair database holds other numbers than the saved forecasts say it held, "
                      "though it was not built again. So a number in one of the two is wrong.",
                      pair_data=True)


def check_last_training(forecasts: Path, trained: Mapping[str, tuple[str, str]]) -> None:
    """
    Make sure no other command has trained the models since, which replaces their forecasts.

    Args:
        forecasts (Path): The file every training leaves.
        trained (Mapping[str, tuple[str, str]]): The models it must hold (_final_files).

    Raises:
        Refused: If it holds others, or another program is changing it.
    """
    refuse_unfinished_changes([forecasts])
    if model_lab.forecasts_belong_to(forecasts)[0] != trained:
        raise Refused("The models were trained again by another command while this ran, so the "
                      "new results may not be theirs.", FIX_WAIT)


def bring_up_to_date(checked: Checked, run: model_lab.TrainingRun) -> Update | None:
    """
    Work out the new results, and make sure nothing else changed.

    A model counts as changed when its final file is not the one the saved
    run names, whatever this training call itself trained: an earlier try may
    have trained it and stopped before it published anything. Every model's
    results are worked out again, and each unchanged one must come out exactly
    as it was saved. When no model changed, one model's are.

    Args:
        checked (Checked): The saved run (starting_checks).
        run (model_lab.TrainingRun): The trained models (train_again).

    Returns:
        Update | None: The updated run; None when no model changed.

    Raises:
        Refused: If the results cannot be worked out, an unchanged model's
            differ, the pair database changed, or another training replaced
            the forecasts meanwhile.
    """
    saved, pairs, before = checked.saved, checked.pairs, checked.saved.models
    files, trained = _final_files(before), _final_files(run)
    changed = tuple(kind for kind in trained if files.get(kind) != trained[kind])
    # Also when no model changed: the next update compares with the file this training left
    check_same_numbers(checked.forecasts, run.predictions_file)
    if not changed:
        # The next update starts from the file this training left, so it must give the saved
        # results too. It may not: the training works more out anew than its models' forecasts
        try:
            check_same_results(saved, pairs, run.predictions_file, kind_to_check(saved))
        except Refused:
            # Another training that replaced the file is then the true reason. A file that
            # cannot be read says nothing about that, so the first reason stands
            with contextlib.suppress(model_lab.ModelLabError, sqlite3.Error):
                check_last_training(run.predictions_file, trained)
            raise
        check_last_training(run.predictions_file, trained)
        return None
    logging.info("Replaying the models over the saved backtest's pairs (new: %s)",
                 backtest.join_names([config.MODEL_NAMES[kind] for kind in changed]))
    after = results_for(saved, pairs, run)
    missing = ("The new results" if after is None else "The comparison with Kalshi's price"
               if after.yardstick is None and before.yardstick is not None else None)
    sweep = saved.sweep
    ranking = sweep.ranking_replays
    if not missing and ranking is not None and before.saved_model_kind in changed:
        # The saved settings trade on this model, so the comparison of the two
        # rankings did too: worked out again on the same pairs
        ranking = backtester._ranking_replays(
            pairs.live, saved=pairs.rule, entries=pairs.of_the_live_model, model_run=run,
            start_date=pairs.family.start_date, initial_balance=pairs.family.initial_balance,
            end_date=backtester._curve_end_date(sweep.primary), run_k=sweep.primary.k,
            series_categories=saved.inputs["series_categories"])
        # In its place a sentence says why there is none, as the saved run may have too
        if isinstance(ranking, str) and not isinstance(sweep.ranking_replays, str):
            missing = "The comparison of the two rankings"
    # Everything above read the forecasts file, which every training replaces. That
    # comes before what is missing, since it can be the reason
    check_last_training(run.predictions_file, trained)
    if missing:
        # A full backtest goes on without a comparison it cannot work out. A model whose
        # results cannot be worked out would have none there either
        raise Refused(f"{missing} could not be worked out; the log says why.",
                      FIX_CAUSE if after is None else FIX_AGAIN)
    same = [kind for kind in saved.kinds if kind not in changed]
    where = results_difference(before, after, same)
    if where:
        raise _not_the_saved_results(
            where, "The results of a model that did not change came out differently than in the "
                   f"saved backtest ({where}).")
    # Everything else is the saved run's own, K by days' four results among it
    return Update(changed=changed, sweep=replace(sweep, models=after, ranking_replays=ranking))


# ── The page, with the new results in it ───────────────────────────────────────

def _highest_number(page: Page) -> int:
    """
    Find the highest number of the files beside the page, those it names but has lost included.

    A new file with the number of a lost one would be shown in its place.

    Args:
        page (Page): The page.

    Returns:
        int: The number.
    """
    there = map(_CHUNK_NAME.fullmatch, os.listdir(page.folder))
    numbers = {int(name[1]) for name in there if name}
    # What each menu of the page reads; Sell's numbers are in blocks of their own
    numbers.update(_numbers_in([menu for name, menu in page.block.items()
                                if name.startswith("grid")]))
    for block in set(_numbers_in(page.block["sell_blocks"])):
        # The page cannot open a missing or damaged one either, so it reads no file through it
        with contextlib.suppress(TypeError, ValueError):
            numbers.update(_numbers_in(unpack(packed_in(page.text, f"dash-sell-{block}"))))
    return max(numbers)


def add_model_files(saved: SavedRun, page: Page, changed: Iterable[str]
                    ) -> tuple[dict[str, list], list[Path]]:
    """
    Write the changed models' results as new files beside the page.

    Each file is numbered above every file the page already uses
    (_highest_number), so nothing shows them until the page names them, and
    none the page reads is touched.

    Args:
        saved (SavedRun): The run with its new results in place.
        page (Page): The page.
        changed (Iterable[str]): The kinds of model whose results are new.

    Returns:
        tuple[dict[str, list], list[Path]]: For each kind, the numbers of its
            files by size cap and Rebalance choice, as the page's data block
            lists them (its "grid_model"); and the files.

    Raises:
        Refused: If the page has no place for a result.
        OSError: If a file cannot be written; none of them is left then.
    """
    changed = frozenset(changed)
    first = _highest_number(page) + 1
    packer = page_packer(saved, page)
    # As if every file there were packed already, so each new one gets the next number
    packer.chunks = [None] * first
    replays = {key: point for key, point in saved.models.cap_replays.items() if key[0] in changed}
    rows = packer.pack_models(replace(saved.models, cap_replays=replays),
                              packer.axis[-1] if len(packer.axis) else None)
    old = page.block["grid_model"]
    choices = [[None if cell is None else list(cell) for cell in one] for one in old.values()][0]
    if rows is None or any([None if cell is None else list(cell) for cell in one] != choices
                           for one in rows.values()):
        raise Refused("The new results do not fit the page's menus, for example because a model "
                      "now buys in a category the page does not list; the log says more.")
    files = [dashboard._chunk_file(page.folder, number)
             for number in range(first, len(packer.chunks))]
    try:
        for number in range(first, len(packer.chunks)):
            dashboard._write_chunk_file(page.folder, number, packer.chunks[number])
    except BaseException:
        _delete(files)
        raise
    return rows, files


def _delete(files: Iterable[Path]) -> None:
    """
    Delete some files, those already gone included.

    Args:
        files (Iterable[Path]): The files.
    """
    for path in files:
        path.unlink(missing_ok=True)


def new_block(page: Page, models: backtester.ModelResults, rows: Mapping[str, list]) -> dict:
    """
    Bring the page's data block up to date: which files hold which model's results.

    Args:
        page (Page): The page.
        models (backtester.ModelResults): The new results.
        rows (Mapping[str, list]): The changed kinds' files (add_model_files).

    Returns:
        dict: The new block. Everything that is not about the models is the
            page's own.
    """
    block = page.block
    grid = {**block["grid_model"], **rows}
    # The final file of each model, and which kind each known file is of: the bar
    # tells a saved model's kind from this list, so files of earlier runs stay on it
    files = dashboard._model_files(models)
    return {
        **block,
        "grid_model": {kind: grid[kind] for kind in config.MODEL_FILE_KINDS if kind in grid},
        "model_kinds": [kind for kind in config.MODEL_FILE_KINDS if kind in grid],
        "model_digest": files["model_digest"],
        "model_known": dict(sorted({**block["model_known"], **files["model_known"]}.items())),
        # A kind added since has a name the page does not know yet
        "text": {**block["text"], "sync_model_names": dict(config.MODEL_NAMES)}}


def _replaced(text: str, old: str, new: str, what: str) -> str:
    """
    Replace the one place a page holds a piece of text.

    Args:
        text (str): The page.
        old (str): The piece.
        new (str): What goes there.
        what (str): What the piece is, for the refusal.

    Returns:
        str: The new page.

    Raises:
        Refused: If the piece is not there exactly once.
    """
    if text.count(old) != 1:
        raise Refused(f"The backtest page was built by other code: {what} is written "
                      "differently now.", FIX_REBUILD)
    return text.replace(old, new)


def new_page(before: SavedRun, after: SavedRun, page: Page, rows: Mapping[str, list]) -> str:
    """
    Write the page again with the new results in it, and nothing else changed.

    Args:
        before (SavedRun): The run as it was.
        after (SavedRun): The run with its new results, and with the header
            that names them.
        page (Page): The page.
        rows (Mapping[str, list]): The changed kinds' files (add_model_files).

    Returns:
        str: The new page's text.

    Raises:
        Refused: If a part to replace is not where today's code puts it.
    """
    block = new_block(page, after.models, rows)
    text = page.text
    # The line an earlier update left goes; this one names every newer model
    text = _NOTE_LINE.sub("", text, count=1)
    note = dashboard.models_note_html(backtest._models_note(after.header))
    text = _replaced(text, filter_bar(before, page, page.block),
                     note + filter_bar(after, page, block), "its filter bar")
    if after.sweep.ranking_replays is not before.sweep.ranking_replays:
        # The comparison of the two rankings, made with the live model that was retrained
        old, new = (dashboard._section_ranking_replays(run.sweep, risk_free=page.risk_free)
                    for run in (before, after))
        text = _replaced(text, old, new, "its comparison of the two rankings")
    # The element whole, as the page's code writes it around the packed text
    return _replaced(text, dashboard._packed_element(_BLOCK_ID, packed_in(text, _BLOCK_ID)),
                     dashboard._packed_json_script(_BLOCK_ID, block), "its data")


# ── Swapping the new files in ──────────────────────────────────────────────────

# The three files an update replaces, in the order it replaces them: the saved
# run first, since the page can always be rebuilt from it
_SWAPPED = (config.BACKTEST_SWEEP_FILENAME, config.DASHBOARD_FILENAME,
            config.MODEL_PAGE_FILENAME)
# What the work folder holds beside them: the record of a swap under way, and a
# second name of the saved run's forecasts, which training replaces
_RECORD_NAME = "swap.json"
_FORECASTS_NAME = config.MODEL_PREDICTIONS_FILENAME


def _hash_of(path: Path) -> str | None:
    """
    The SHA-256 of a file.

    Args:
        path (Path): The file.

    Returns:
        str | None: 64 hex digits; None when there is no such file.
    """
    try:
        return model_lab._sha256_of(path)
    except FileNotFoundError:
        return None


def _clear(work: Path, *, forecasts: bool = False) -> None:
    """
    Delete what an update leaves in its work folder.

    Args:
        work (Path): The folder; it need not exist.
        forecasts (bool): Keyword-only. Whether the second name of the saved
            run's forecasts goes too, with what SQLite left beside it. False
            (default) keeps them: after a try that stopped, those forecasts
            may be nowhere else.
    """
    _delete(path for path in (work.iterdir() if work.is_dir() else ())
            if forecasts or not path.name.startswith(_FORECASTS_NAME))


def record_swap(root: Path, work: Path, page_folder: Path, files: Iterable[Path],
                before: Mapping[str, str | None]) -> dict:
    """
    Write down what each of the three files was and becomes, right before they are replaced.

    From then on the update is only ever finished, never undone: if the
    computer stops between two renames, finish_swap completes them at the
    next start. So everything new is on the disk before the record is.

    Args:
        root (Path): The repository's folder, where the three files are.
        work (Path): The folder that holds the new ones, under the same names.
        page_folder (Path): The page's folder of files.
        files (Iterable[Path]): The new files in it, which the new page names.
        before (Mapping[str, str | None]): What each of the three was when
            this update began (_hash_of).

    Returns:
        dict: The record, for _finish.

    Raises:
        Refused: If one of the three changed since; no record is written then.
        OSError: If the record cannot be written.
    """
    changed = [name for name in _SWAPPED if _hash_of(root / name) != before[name]]
    if changed:
        raise Refused(f"{' and '.join(changed)} changed while this ran, so the new results were "
                      "not added.", FIX_WAIT)
    record = {"folder": page_folder.name,
              "files": {name: [before[name], _hash_of(work / name)] for name in _SWAPPED}}
    draft = work / f"{_RECORD_NAME}.tmp"
    draft.write_text(json.dumps(record), encoding="utf-8")
    for path in (*files, *(work / name for name in _SWAPPED), draft):
        # As the training does for each model file: a power cut then leaves no empty one
        model_lab._fsync(path)
    os.replace(draft, work / _RECORD_NAME)
    return record


def _finish(root: Path, work: Path, record: dict) -> None:
    """
    Make the renames a record still asks for, then clear the work folder.

    Args:
        root (Path): The repository's folder.
        work (Path): The work folder.
        record (dict): The record (record_swap).

    Raises:
        OSError: If a file cannot be renamed, or the record deleted; the
            record is then still there, so the next start finishes this.
    """
    for name, (_, after) in record["files"].items():
        if _hash_of(root / name) != after:
            os.replace(work / name, root / name)
    # Without the record the update is done, so what cannot be deleted now is
    # no failure of it: a later start clears it
    (work / _RECORD_NAME).unlink()
    with contextlib.suppress(OSError):
        _clear(work, forecasts=True)


def finish_swap(root: Path, work: Path, builds: Path) -> bool:
    """
    Finish a swap an earlier update was stopped in, if it can be done safely, or forget it.

    It is finished only when each of the three files is still what the record
    says it was or becomes, every file not yet replaced has its whole new one
    waiting, and the page's folder is still there. A newer full backtest
    fails the first test, so it is never replaced.

    Args:
        root (Path): The repository's folder.
        work (Path): The work folder.
        builds (Path): The folder of every page build's files.

    Returns:
        bool: Whether a swap was finished.
    """
    try:
        record = json.loads((work / _RECORD_NAME).read_text(encoding="utf-8"))
        sums = {name: tuple(record["files"][name]) for name in _SWAPPED}
        whole = (builds / record["folder"]).is_dir()
    except FileNotFoundError:
        # An update that stopped before its swap: its files are only drafts
        _clear(work)
        return False
    except (ValueError, KeyError, TypeError):
        sums, whole = {}, False
    for name, (was, becomes) in sums.items():
        now = _hash_of(root / name)
        whole = whole and (now == becomes
                           or (now == was and _hash_of(work / name) == becomes))
    if not whole:
        logging.warning("An earlier update was stopped while it replaced its files, and they "
                        "have changed since, so what it left is deleted")
        _clear(work)
        return False
    _finish(root, work, record)
    logging.info("Finished the update that was stopped while it replaced its files")
    return True


# ── The whole update ───────────────────────────────────────────────────────────

def refuse_unfinished_builds(saved_file: Path, page: Path, builds: Path) -> None:
    """
    Refuse while the page may be being built, or a build of it from the saved run was stopped.

    Args:
        saved_file (Path): The saved run.
        page (Path): The backtest page; it need not exist.
        builds (Path): The folder of every page build's files.

    Raises:
        Refused: Saying which.
    """
    # How resume.py names the finished work of a stopped build. A page built since then
    # took its place, though a build that takes up no such work leaves the folder there
    kept, built = kept_prefix(saved_file), page.stat().st_mtime if page.exists() else 0
    now = time.time()
    for folder in sorted(builds.iterdir()) if builds.is_dir() else ():
        if folder.name.startswith(kept) and folder.stat().st_mtime > built:
            raise Refused("A build of the backtest page from the saved run was stopped before it "
                          "finished.", FIX_REBUILD)
        name = folder.name.removeprefix(dashboard._PARKING_PREFIX)
        if name == folder.name and not (folder / dashboard._BUILD_WRITING).exists():
            continue
        # The page's own test of whether the process a folder is named after still
        # runs, which reads the name a parking folder has
        if not dashboard._parking_abandoned(
                folder.with_name(dashboard._PARKING_PREFIX + name), now):
            # Or that number is another program's by now, which nothing here can tell. Without
            # its mark a folder stops nothing, and it may be the one the page reads: its build
            # may have been killed right after it published the page
            left = folder if name != folder.name else folder / dashboard._BUILD_WRITING
            raise Refused(
                f"A page build may still be writing in {folder.relative_to(builds.parent)}. If a "
                "backtest command is running, wait for it to finish; if none is, delete "
                f"{left.relative_to(builds.parent)}. Then run this again.", FIX_NOTHING)


def new_header(saved: SavedRun, changed: Iterable[str], today: date) -> dict:
    """
    Write the saved run's first line again: today's check of the code, and which models are newer.

    The full run's own date stays. The check has to be today's: names added
    to config.py's lists since would otherwise stop --dashboard-only.

    Args:
        saved (SavedRun): The run as it was.
        changed (Iterable[str]): The kinds whose results are new.
        today (date): The day they were added.

    Returns:
        dict: The new line.
    """
    parts = dict(backtest._loaded_simulator_fingerprint())
    newer = {kind: [today.isoformat(),
                    backtest._RETRAINED if kind in saved.kinds else backtest._ADDED]
             for kind in changed}
    return {**saved.header, "fingerprint": backtest._fingerprint_of(parts),
            "fingerprint_parts": parts, "python": platform.python_version(),
            backtest._MODELS_UPDATED: {**saved.header.get(backtest._MODELS_UPDATED, {}), **newer}}


def publish(checked: Checked, update: Update, root: Path, work: Path,
            before: Mapping[str, str | None], today: date) -> dict:
    """
    Add the new results to the page, the Models page and the saved run.

    Args:
        checked (Checked): The saved run (starting_checks).
        update (Update): Its new results (bring_up_to_date).
        root (Path): The repository's folder.
        work (Path): The work folder.
        before (Mapping[str, str | None]): As for record_swap.
        today (date): The day the pages name.

    Returns:
        dict: The saved run's new first line.

    Raises:
        Refused, OSError: If anything stops it; the three files are then as
            they were, unless it was stopped between their renames.
    """
    page, saved = checked.page, checked.saved
    header = new_header(saved, update.changed, today)
    after = SavedRun(header=header, inputs={**saved.inputs, "sweep": update.sweep},
                     since=CodeSince())
    rows, files = add_model_files(after, page, update.changed)
    try:
        with log_step("Writing the updated pages and saved run"):
            (work / config.DASHBOARD_FILENAME).write_text(new_page(saved, after, page, rows),
                                                          encoding="utf-8")
            # The Models page, as a full backtest draws it, from the page's own T-bill rates
            models_page = backtest._build_models_page(
                after.inputs, risk_free=page.risk_free, header=header,
                out_path=work / config.MODEL_PAGE_FILENAME)
            missing = ("it could not be written" if models_page is None else
                       model_page.what_failed(models_page.read_text(encoding="utf-8")))
            if missing:
                raise Refused(f"The Models page could not be drawn again: {missing}", FIX_CAUSE)
            backtest._write_saved_run(work / config.BACKTEST_SWEEP_FILENAME, header, after.inputs)
        # Once more: writing the pages takes a while, and a page whose models' forecasts
        # are gone could never be added to again
        check_last_training(config.MODELS_DIR / config.MODEL_PREDICTIONS_FILENAME,
                            _final_files(update.sweep.models))
        record = record_swap(root, work, page.folder, files, before)
    except BaseException:
        # Once the record is there, the next start publishes the page that names them
        if not (work / _RECORD_NAME).exists():
            _delete(files)
            _clear(work)
        raise
    # Outside the try: whatever stops this, the new files beside the page have to stay
    _finish(root, work, record)
    return header


def _unlisted_models(saved: SavedRun) -> list[str]:
    """
    Name the models whose newest file, trained since the saved run, has its results on no page.

    Args:
        saved (SavedRun): The saved run.

    Returns:
        list[str]: Their names. The Trading tab lists their files already.
    """
    shown = {digest for _, _, digest, *_ in saved.models.final_models}
    ran = datetime.fromisoformat(saved.header["saved_at"])
    # The newest file of each kind: the list has the newest first
    newest = {entry.kind: entry for entry in reversed(config.read_model_manifest())}
    return [config.MODEL_NAMES[kind] for kind in config.MODEL_FILE_KINDS if kind in newest
            and newest[kind].digest not in shown and newest[kind].trained_at > ran]


def _close_or_delete(names: Sequence[str], then: str) -> str:
    """
    Say what to do about the files another program left beside a SQLite file.

    They go by themselves once a program that is still changing the file is
    done. One that was killed leaves them for good, with a file that may
    hold half of its change.

    Args:
        names (Sequence[str]): The file, then what is beside it: one name or
            more (_with_files_beside).
        then (str): What to do when they are still there.

    Returns:
        str: The sentences.
    """
    file, *left = names
    return (f"If another program has {file} open, close it, then run this again. If you still "
            f"find {backtest.join_names(left)} beside it, {then}")


def _with_advice(refused: Refused, saved: SavedRun | None, trained: bool,
                 done: Sequence[str]) -> Refused:
    """
    Add to a refusal what to do next, and what it leaves behind.

    Args:
        refused (Refused): The refusal.
        saved (SavedRun | None): The saved run; None when it was refused itself.
        trained (bool): Whether the models were trained before it.
        done (Sequence[str]): What this start did all the same: it may have
            finished an earlier update. Empty for nothing.

    Returns:
        Refused: The whole message.
    """
    command = full = "python3 -m kalshi_betting.backtest"
    with (contextlib.suppress(OSError, EOFError, zlib.error, ValueError, LookupError, TypeError),
          gzip.open(backtest.PROJECT_ROOT / config.BACKTEST_SWEEP_FILENAME, "rb") as handle):
        # The run's first line, whose date can be read even when the run itself cannot be used
        header = json.loads(handle.readline(config.BACKTEST_SWEEP_HEADER_MAX_BYTES))
        full += f" --start-date {date.fromisoformat(header['start_date'])}"
    parts = [str(refused), " ".join([*done, "Nothing else was changed."]) if done
             else "No saved results or pages were changed."]
    work = backtest.PROJECT_ROOT / config.NEW_MODELS_DIRNAME
    live = config.MODELS_DIR / config.MODEL_PREDICTIONS_FILENAME
    # Listed once each: what is beside a file can be gone a moment later. FIX_NOTHING says itself
    # what to delete
    unfinished = [names for path in (work / _FORECASTS_NAME, live)
                  if refused.fix != FIX_NOTHING and model_lab.unfinished_change(path)
                  and len(names := _with_files_beside(path)) > 1]
    pair_data = _with_files_beside(config.PAIR_DATA_FILE)
    # A full backtest that cannot build the pair database again trains on the old one, and would
    # not notice a wrong number in it. Its training checks the forecasts file itself
    why = ("a full backtest cannot replace the pair database while another file is beside it"
           if len(pair_data) > 1 else
           "a full backtest that cannot build the pair database again would use it as it is")
    delete = (f"delete {backtest.join_names(pair_data)}, since {why}."
              if refused.pair_data or len(pair_data) > 1 else "")
    # What to do when running this again does not help
    last = (f"first {delete} Then run a full backtest: {full}" if delete
            else f"a full backtest is needed: {full}")
    if unfinished:
        # First, whatever else is wrong: every training refuses while these files are there, a full
        # backtest's too, since SQLite would read them into the new forecasts. The forecasts file
        # itself stays, since the training checks it. The next start says what is left to do
        file, *left = unfinished[0]
        parts.append(_close_or_delete(unfinished[0], f"delete {backtest.join_names(left)} but keep "
                                                     f"{file}, then run this again."))
    elif refused.fix in (FIX_FULL_RUN, FIX_AGAIN) and len(pair_data) > 1:
        # A full backtest can neither replace the database then nor train from it
        parts.append(_close_or_delete(pair_data, f"the file may be half changed: {last}"))
    elif refused.fix == FIX_FULL_RUN:
        parts += [f"First {delete}"] if delete else []
        parts.append(f"A full backtest is needed: {full}")
    elif refused.fix == FIX_AGAIN:
        parts.append(f"Run this again. If it stops the same way, {last}")
    elif refused.fix == FIX_REBUILD:
        # A name added to a list since is the one difference that is safe to accept
        added = saved is not None and saved.since != CodeSince()
        parts.append(f"Rebuild the page first, then run this again: {command} --dashboard-only"
                     + (" --accept-changed-simulator" if added else ""))
    elif refused.fix == FIX_WAIT:
        parts.append("Wait for it to finish, then run this again.")
    elif refused.fix == FIX_CAUSE:
        parts.append("Once that is put right, run this again.")
    names = _unlisted_models(saved) if trained and saved is not None else []
    if names:
        # Running this again would only be refused again when a full backtest is needed
        first = ("wait for that full backtest" if refused.fix == FIX_FULL_RUN and not unfinished
                 else "run this again")
        parts.append(f"The Trading tab now lists a new model file ({backtest.join_names(names)}) "
                     f"whose results no page shows: {first} before you choose it.")
    return Refused("\n".join(parts), refused.fix)


def run(today: date | None = None) -> str:
    """
    Bring the last full backtest up to date with the models that changed since.

    The caller (backtest._update_models) holds the backtest commands' lock.
    The page builds' own lock is held here too, to the end.

    Args:
        today (date | None): The day the pages name; None (default) is today.

    Returns:
        str: What was done, for the person who ran it.

    Raises:
        Refused: With the reason and what to do. The saved run and its pages
            are as they were, unless this start first finished an earlier
            update or a rename failed after the first of the three; the
            message then says so.
    """
    root = backtest.PROJECT_ROOT
    work, builds = root / config.NEW_MODELS_DIRNAME, root / config.DASHBOARD_FILES_DIRNAME
    saved_file, saved, trained = root / config.BACKTEST_SWEEP_FILENAME, None, False
    kept, live = work / _FORECASTS_NAME, config.MODELS_DIR / config.MODEL_PREDICTIONS_FILENAME
    done, damaged = [], set()
    try:
        with dashboard._builds_lock(builds) if builds.is_dir() else contextlib.nullcontext():
            if finish_swap(root, work, builds):
                done.append("The update that was stopped before is now finished: both tabs show "
                            "its results.")
            before = {name: _hash_of(root / name) for name in _SWAPPED}
            # Whole, once: the checks below read little of them, and a damaged one must not pass
            # for the saved run's. A damaged live file is no reason to stop when the second name
            # holds those: the training makes it again
            damaged = {path for path in (kept, live) if model_lab.damaged(path)}
            with log_step("Reading the saved backtest"):
                saved = load_saved_run(saved_file)
            # First, since without them a rebuild of the page would be for nothing. The second
            # name comes before the live file: no training replaces it
            found, _ = forecasts_of(saved, (kept, live), config.PAIR_DATA_FILE, damaged)
            check_shared_settings(found)
            # Only now that its own reader took it: opening a file in SQLite's write-ahead form
            # leaves files beside it, and a rebuild of the database refuses those
            if model_lab.damaged(config.PAIR_DATA_FILE):
                raise Refused("The pair database is damaged.", pair_data=True)
            refuse_unfinished_builds(saved_file, root / config.DASHBOARD_FILENAME, builds)
            # The training writes the new forecasts file while the old one is still there
            needed = found.stat().st_size / 1e9 + config.NEW_MODELS_SPARE_GB
            free = shutil.disk_usage(root).free / 1e9
            if free < needed:
                raise Refused(f"This needs {needed:.1f} GB of free disk space, and {free:.1f} GB "
                              "is free. Free some, then run it again.", FIX_NOTHING)
            with log_step("Checking that today's code gives the saved results"):
                checked = starting_checks(saved, root / config.DASHBOARD_FILENAME,
                                          config.PAIR_DATA_FILE, [found])
            # The checks took a while, and the training reads the live one
            refuse_unfinished_changes([live])
            work.mkdir(exist_ok=True)
            if checked.forecasts != kept:
                # Training puts a new file in the live one's place; this name keeps the old
                _clear(work, forecasts=True)
                os.link(live, kept)
                # Another training may have replaced it since the checks read it
                forecasts_of(saved, [kept], config.PAIR_DATA_FILE)
                checked = replace(checked, forecasts=kept)
            trained = True
            with log_step("Training the models that changed"):
                training = train_again(checked)
            with log_step("Working out the new results"):
                update = bring_up_to_date(checked, training)
            if update is None:
                _clear(work, forecasts=True)
                return "\n".join([*done, "No model changed since the saved backtest, so there "
                                  "was nothing to update."])
            header = publish(checked, update, root, work, before, today or date.today())
    except Refused as refused:
        raise _with_advice(refused, saved, trained, done) from refused
    except Exception as exc:
        if (work / _RECORD_NAME).exists():
            # Stopped between two renames, so the pages may already be of both kinds
            raise Refused("The new results are ready, but putting them in place was not finished "
                          f"({exc}). Once that is put right, run this again to finish.",
                          FIX_NOTHING) from exc
        if isinstance(exc, OSError):
            # The disk filled up, say
            stopped = Refused(f"A file could not be read or written ({exc}).", FIX_CAUSE)
        else:
            logging.exception("The update stopped on an error none of its checks looks for")
            # The error's name and first line, as the training writes them in its log
            stopped = Refused(f"An unexpected error stopped it ({model_lab._one_line(exc)}); the "
                              "log has the details.", FIX_AGAIN)
        raise _with_advice(stopped, saved, trained, done) from exc
    done.append(f"{backtest._models_note(header)} The Backtest and Models tabs show the new "
                "results.")
    if backtest._live_model_is_older(header, update.sweep):
        name = config.MODEL_NAMES[update.sweep.live_model[0]]
        done.append(f"The live settings that backtest read trade an older {name} file. This "
                    "changed no live setting: choose a model on the Trading tab to change it.")
    return "\n".join(done)
