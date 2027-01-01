"""
File: test_training_versions.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Makes sure that a change to the code that trains the models is followed by
    training them again. A trained model is kept and used again for as long as
    its key is the same, and the key covers its rows, its settings and the
    libraries' versions, but not the code. So each kind of model has a number
    (config.MODEL_TRAINING_VERSIONS) and each switched change to training has
    a version word (model_lab), both part of the key. The tests here fail when
    the code changes and none of them was raised. They also check that the
    settings of the training are in the key.

Dependencies:
    kalshi_betting's config, model_lab, model_live and model_wrappers, whose
    source code is read from disk, the two lists of columns kept as stored in
    its pair_features, and the made-up pair database of
    tests/model_lab_fixture.py with the small settings of
    tests/test_model_lab.py. tests/training_code.json holds the code and the
    versions as they were last recorded.

Notes:
    After raising a version, record the code again, from the repo root:

        python3 -m tests.test_training_versions

    It refuses while a version still has to be raised, or when one was
    lowered. For a change that cannot alter any model, such as a new name for
    a variable, add --same-models. Add it too once the word of the only models
    a change alters is raised, when the check asks for others' as well.

    Comments, docstrings and layout do not count as code here.
"""
import argparse
import ast
import copy
import hashlib
import json
import shutil
import sys
from collections.abc import Iterable
from dataclasses import fields, replace
from pathlib import Path

import numpy as np
import pytest

import tests.model_lab_fixture as fixture
from kalshi_betting import backtest, config, model_lab, pair_db, pair_features

from .test_model_lab import _SMALL

_RECORD = Path(__file__).with_name("training_code.json")
_PACKAGE = Path(model_lab.__file__).parent
# The version word of each change to training that can be switched on, by its name in
# model_lab, and whether config.py has it on (read here, before the tests' small settings)
_IN_USE = {"_PRICE_START_VERSION": config.MODEL_PRICE_START,
           "_ALL_EVENTS_VERSION": config.MODEL_CALIBRATION == "all_events",
           "_SIZED_VERSION": config.MODEL_SIZED_TO_EVENTS,
           "_RESHAPED_VERSION": config.MODEL_RESHAPED_INPUTS,
           "_AVERAGE_VERSION": config.MODEL_EQUAL_AVERAGE,
           # The parts of a single-contract model
           "_OWN_PRICE_START_VERSION": bool(config.MODEL_CONTRACT_KINDS)
                                       and config.MODEL_PRICE_START,
           "_CONTRACT_RESHAPED_VERSION": bool(config.MODEL_CONTRACT_KINDS)
                                         and config.MODEL_RESHAPED_INPUTS,
           "_PAIR_FROM_CONTRACTS_VERSION": bool(config.MODEL_CONTRACT_KINDS)}
_WORDS = tuple(_IN_USE)
# The two sorts of trained model, and each version that only one sort has in its key. Both have
# the others: a kind's number is in its single-contract model's key too. The average trains
# nothing, and its word is in its own key alone
_PAIRS, _SINGLES, _AVERAGE = "the pair models", "the single-contract models", "the average"
_ONE_SORT = {"_PRICE_START_VERSION": _PAIRS, "_RESHAPED_VERSION": _PAIRS,
             "_OWN_PRICE_START_VERSION": _SINGLES, "_CONTRACT_RESHAPED_VERSION": _SINGLES,
             "_PAIR_FROM_CONTRACTS_VERSION": _SINGLES, "_AVERAGE_VERSION": _AVERAGE}
_ANY = (*(f"MODEL_TRAINING_VERSIONS[{kind}]" for kind in config.MODEL_KINDS),
        *(word for word in _WORDS if word != "_AVERAGE_VERSION"))
# The code outside model_wrappers.py that a model, or a score kept with it, comes from, and
# the versions to choose from when it changes: one that every sort of model running the code
# has in its key, or one of each sort's own (_ONE_SORT). _ANY marks the code every model uses:
# raise the number of each kind the change alters, or the words of switches that are on
_TRAINING_CODE = {
    **{f"model_lab.{name}": _ANY for name in (
        "_fit", "_fit_kind", "_fit_picked", "_estimator", "_untrained", "_own_kind", "_learn",
        "_forecast", "_month_rows", "_shares", "_importance", "_base_model", "_last_part",
        "_ranking", "_learned_scores", "_scores_beside_price", "_price_chance", "_point_scores",
        "_auc", "YARDSTICK_SCORES", "_GAP_COLUMN")},
    "model_live.forecast": _ANY,
    # What picks a model's settings: no switch turns it on, so its word stands on its own
    **dict.fromkeys(("model_lab._tune", "model_lab._candidates", "model_lab._with_settings",
                     "model_lab._held_back_losses"), ("_TUNING_VERSION",)),
    "model_lab._own_model": ("_PRICE_START_VERSION", "_ALL_EVENTS_VERSION",
                             "_OWN_PRICE_START_VERSION"),
    "model_lab._own_prices": ("_OWN_PRICE_START_VERSION",),
    "model_lab._PRICE_KEYWORDS": ("_PRICE_START_VERSION", "_OWN_PRICE_START_VERSION"),
    "model_lab._fit_on_every_event": ("_ALL_EVENTS_VERSION",),
    "model_lab._LIMITS_COUNT_WEIGHT": ("_SIZED_VERSION",),
    "model_lab._reshaped_names": ("_RESHAPED_VERSION", "_CONTRACT_RESHAPED_VERSION"),
    # What only a single-contract model, and the forecasts and scores kept with it, come from
    **dict.fromkeys(("model_lab._contract_model", "model_lab._file_columns",
                     "model_lab._single_contract_model", "model_lab._contract_hours",
                     "model_lab._taught_pairs"), ("_PAIR_FROM_CONTRACTS_VERSION",)),
    # The names themselves, in order (_trees): what a reshaped model reads beside the columns made
    "pair_features.KEPT_AS_STORED_COLUMNS": ("_RESHAPED_VERSION",),
    "pair_features.CONTRACT_KEPT_AS_STORED_COLUMNS": ("_CONTRACT_RESHAPED_VERSION",),
    "model_lab._final_average": ("_AVERAGE_VERSION",)}
# What that code uses of its own module and is left out of the record, with why a change to it
# needs no version
_NOT_RECORDED = {
    **dict.fromkeys(("model_lab._Constants", "model_lab._ContractHours", "model_lab._Contracts",
                     "model_lab._Database", "model_lab._Fitted", "model_lab._MonthRows",
                     "model_lab._Pick", "model_lab._TrainingSet", "model_lab.MonthlyK"),
                    "only holds values; what is done with them is recorded"),
    **dict.fromkeys(("model_lab.logger", "model_lab._one_line"), "only writes the log"),
    **dict.fromkeys(("model_lab._inputs", "model_lab._pair_rows", "model_lab._quoted",
                     "model_lab._snapshot_select", "model_lab._BUYABLE_COLUMN"),
                    "reads the training rows too, and their values are in the key"),
    **dict.fromkeys(("model_lab._checkpoints", "model_lab._next_month", "model_lab._utc_ts",
                     "model_lab.row_draw", "model_lab._ASK_COLUMNS",
                     "model_lab._BREAK_EVEN_COLUMN"),
                    "chooses the hours tested and what is kept of them, which every run does again"),
    "model_lab._row_digests": "another fingerprint of the hours makes every forecast again",
    **dict.fromkeys(("model_lab._f_score", "model_lab.F_SCORE_BETAS"),
                    "worked out from the forecasts each time, never kept with a model"),
    "model_lab._reshape_numbers": "its numbers are in the key",
    "model_lab._CONTRACT_UNIT": "names what a row is about, which is in the key",
    "model_lab._FROZEN_WEIGHTS_WARNING": "only hides a warning"}
# What of model_wrappers.py each switch uses, by its word, and the neural network whatever the
# switches say. Whatever these use in turn counts too, and a change there must raise every
# version named beside each one that reaches it
_WRAPPERS = {"PriceStart": ("_PRICE_START_VERSION",),
             # The logit of a pair and of a single contract alike
             "OffsetLogit": ("_PRICE_START_VERSION", "_OWN_PRICE_START_VERSION"),
             "EveryEvent": ("_ALL_EVENTS_VERSION",),
             "EventStopNetwork": ("MODEL_TRAINING_VERSIONS[neural_network]", "_SIZED_VERSION"),
             "ReshapedInputs": ("_RESHAPED_VERSION",), "EqualAverage": ("_AVERAGE_VERSION",),
             "plain_average": ("_AVERAGE_VERSION",),
             "OwnPriceStart": ("_OWN_PRICE_START_VERSION",),
             "ContractInputs": ("_CONTRACT_RESHAPED_VERSION",),
             "PairFromContracts": ("_PAIR_FROM_CONTRACTS_VERSION",)}


# ── Reading the code ──────────────────────────────────────────────────────────

def _trees() -> dict[str, ast.Module]:
    """The parsed code of the three modules, docstrings left out, and the lists of columns kept as stored."""
    trees = {name: backtest._without_docstrings(ast.parse(
        (_PACKAGE / f"{name}.py").read_text(encoding="utf-8")))
        for name in ("model_lab", "model_live", "model_wrappers")}
    # pair_features.py puts these lists together from others, so each is taken with every name written out
    names = "\n".join(f"{name} = {getattr(pair_features, name)!r}" for name in (
        "KEPT_AS_STORED_COLUMNS", "CONTRACT_KEPT_AS_STORED_COLUMNS"))
    return {**trees, "pair_features": ast.parse(names)}


def _plain(node: object) -> object:
    """Parsed code as plain lists, without what is empty, so every version of Python gives the same."""
    if isinstance(node, ast.AST):
        return [type(node).__name__, *([name, _plain(value)] for name, value
                                       in ast.iter_fields(node) if value is not None and value != [])]
    return [_plain(item) for item in node] if isinstance(node, list) else repr(node)


def _statements(tree: ast.Module) -> dict[str, ast.stmt]:
    """Each function, class and setting at a module's top level, by name."""
    found = {}
    for node in tree.body:
        if isinstance(node, ast.FunctionDef | ast.ClassDef):
            found[node.name] = node
        elif isinstance(node, ast.Assign | ast.AnnAssign):
            # One name, several at once, or one written with its type
            for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                found |= {name.id: node for name in ast.walk(target) if isinstance(name, ast.Name)}
    return found


def _helpers(trees: dict[str, ast.Module]) -> set[str]:
    """What the recorded code of model_lab.py and model_live.py uses of its own module, unrecorded."""
    found = set()
    for piece in _TRAINING_CODE:
        module, name = piece.split(".")
        parts = _statements(trees[module])
        found |= {f"{module}.{inner.id}" for inner in ast.walk(parts[name])
                  if isinstance(inner, ast.Name) and inner.id in parts}
    return found - set(_TRAINING_CODE)


def _wrapper_versions(tree: ast.Module) -> dict[str, tuple[str, ...]]:
    """Each part of model_wrappers.py -> every version to raise when it changes."""
    parts = _statements(tree)
    uses = {name: {inner.id for inner in ast.walk(node) if isinstance(inner, ast.Name)} & set(parts)
            for name, node in parts.items()}
    words: dict[str, set[str]] = {name: set() for name in parts}
    for start, asked in _WRAPPERS.items():
        reached, waiting = set(), {start}
        while waiting:
            name = waiting.pop()
            reached.add(name)
            waiting |= uses[name] - reached
        for name in reached:
            words[name].update(asked)
    return {f"model_wrappers.{name}": tuple(sorted(found)) for name, found in words.items()}


def _code(trees: dict[str, ast.Module]) -> dict[str, str]:
    """Each piece of training code -> the first 16 digits of its SHA-256."""
    found = {}
    for piece in (*_TRAINING_CODE, *_wrapper_versions(trees["model_wrappers"])):
        module, name = piece.split(".")
        told = json.dumps(_plain(_statements(trees[module])[name]))
        found[piece] = hashlib.sha256(told.encode()).hexdigest()[:16]
    return found


def _versions() -> dict[str, int | str]:
    """Every version a model's key can hold, by the name it is raised under."""
    return {**{f"MODEL_TRAINING_VERSIONS[{kind}]": config.MODEL_TRAINING_VERSIONS[kind]
               for kind in config.MODEL_KINDS},
            **{word: getattr(model_lab, word) for word in _WORDS},
            # In the key of a kind with settings to pick only, so it can stand for no other code
            "_TUNING_VERSION": model_lab._TUNING_VERSION}


def _number(version: int | str) -> int:
    """A version's number: a kind's own, or the one a switch's word ends in."""
    return version if isinstance(version, int) else int(version.rsplit("-", 1)[1])


def _reached(versions: Iterable[str]) -> set[str]:
    """The sorts of model that raising these versions gives another key."""
    return {sort for name in versions
            for sort in ([_ONE_SORT[name]] if name in _ONE_SORT else [_PAIRS, _SINGLES])}


def _settled_by(piece: str) -> tuple[str, ...]:
    """The versions to choose from when a piece outside model_wrappers.py changes."""
    asked = _TRAINING_CODE[piece]
    # Code every model uses: the word of a switch that is off is in no key of theirs
    return tuple(name for name in asked if _IN_USE.get(name, True)) if asked == _ANY else asked


def _to_raise(record: dict, trees: dict[str, ast.Module], versions: dict) -> list[str]:
    """What changed since the record with no version raised for it, each as one sentence."""
    wrappers = _wrapper_versions(trees["model_wrappers"])
    before = record["versions"]
    problems = [f"{name} was lowered: models trained by older code would be used again"
                for name, now in versions.items()
                if name in before and _number(now) < _number(before[name])]
    # A new number, or a new word whose number is no lower
    raised = {name for name, now in versions.items()
              if before.get(name) != now and _number(now) >= _number(before.get(name, 0))}
    for piece, digest in _code(trees).items():
        if record["code"].get(piece) == digest:
            continue
        asked = wrappers[piece] if piece in wrappers else _settled_by(piece)
        same = [name for name in asked if name not in raised]
        if piece in wrappers and same:
            problems.append(f"{piece} changed: raise {' and '.join(same)}")
        elif piece not in wrappers and _reached(asked) - _reached(raised.intersection(asked)):
            # What one sort alone has in its key leaves the other sort trained by the old code
            own = {sort: ", ".join(name for name in asked if _ONE_SORT.get(name) == sort)
                   for sort in (_PAIRS, _SINGLES)}
            both = "" if not all(own.values()) else (
                f"Only {_PAIRS} have {own[_PAIRS]} in their key, and only {_SINGLES} "
                f"{own[_SINGLES]}: raise one of these with one of those. ")
            problems.append(f"{piece} changed: raise the one it alters of {', '.join(asked)}. "
                            f"{both}For code that only one sort of model runs, or that only runs "
                            "with a switch that is off, change its own word, then record with "
                            "--same-models")
    return problems


def _record_now() -> dict:
    """The code and the versions as they are now, as tests/training_code.json holds them."""
    return {"versions": _versions(), "code": _code(_trees())}


# ── The code and the record ───────────────────────────────────────────────────

def test_training_code_never_changes_without_a_version_raised():
    """The check itself: raise a version, then record the code again (the commands are at the top)."""
    record = json.loads(_RECORD.read_text(encoding="utf-8"))
    assert _to_raise(record, _trees(), _versions()) == [], (
        "models trained by the old code would be used again: raise the versions named "
        "(config.py and the top of model_lab.py), then run python3 -m tests.test_training_versions")
    assert record == _record_now(), "run python3 -m tests.test_training_versions"


def test_only_a_higher_version_that_the_models_use_settles_a_change(monkeypatch):
    """A lowered number, or the word of a switch that is off, leaves the models as they are."""
    trees, versions = _edited("model_lab._estimator"), _versions()
    logit, off = "MODEL_TRAINING_VERSIONS[logit]", "_SIZED_VERSION"
    monkeypatch.setitem(_IN_USE, off, False)
    record = _record_now()
    record["versions"][logit] = 2
    assert len(_to_raise(record, trees, versions)) == 2
    (problem,) = _to_raise(record, trees, {**versions, logit: 2, off: "changed-9"})
    assert problem.startswith("model_lab._estimator changed: raise ") and off not in problem
    assert _to_raise(record, trees, {**versions, logit: 3}) == []
    monkeypatch.setitem(_IN_USE, off, True)
    assert _to_raise(record, trees, {**versions, logit: 2, off: "changed-9"}) == []
    # Lowered with no change to the code: models trained by older code would be used again
    (problem,) = _to_raise(record, _trees(), versions)
    assert problem.startswith(f"{logit} was lowered")


def test_every_part_of_the_wrappers_belongs_to_a_switch():
    """A part no switch uses would change unnoticed, so a new one must be given its word above."""
    assert [name for name, words in _wrapper_versions(_trees()["model_wrappers"]).items()
            if not words] == []


def _edited(piece: str) -> dict[str, ast.Module]:
    """The code with one piece changed: a statement added, or its value replaced."""
    trees = copy.deepcopy(_trees())
    module, name = piece.split(".")
    node = _statements(trees[module])[name]
    if isinstance(node, ast.Assign | ast.AnnAssign):
        node.value = ast.Constant(value="changed")
    else:
        node.body.append(ast.parse("changed = 1").body[0])
    return trees


# Functions, classes, settings and the list of columns, from all four files, used by every
# model, by one switch or by several. Beside each piece outside model_wrappers.py, versions
# that are enough together: one that both sorts of model have in their key, or one of each
# sort's. A part of model_wrappers.py needs every version it asks for
@pytest.mark.parametrize("piece, enough", [
    ("model_lab._fit", ["MODEL_TRAINING_VERSIONS[logit]"]),
    ("model_lab._learn", ["_RESHAPED_VERSION", "_PAIR_FROM_CONTRACTS_VERSION"]),
    ("model_lab.YARDSTICK_SCORES", ["_ALL_EVENTS_VERSION"]),
    ("model_live.forecast", ["_PRICE_START_VERSION", "_CONTRACT_RESHAPED_VERSION"]),
    ("model_lab._own_model", ["_ALL_EVENTS_VERSION"]),
    ("model_lab._own_model", ["_PRICE_START_VERSION", "_OWN_PRICE_START_VERSION"]),
    ("model_lab._PRICE_KEYWORDS", ["_PRICE_START_VERSION", "_OWN_PRICE_START_VERSION"]),
    ("model_lab._reshaped_names", ["_RESHAPED_VERSION", "_CONTRACT_RESHAPED_VERSION"]),
    ("model_lab._tune", ["_TUNING_VERSION"]),
    ("model_lab._final_average", ["_AVERAGE_VERSION"]),
    ("pair_features.KEPT_AS_STORED_COLUMNS", ["_RESHAPED_VERSION"]),
    *((f"model_wrappers.{name}", None) for name in ("EventStopNetwork", "_Versioned",
                                                    "GAP_COLUMN", "log_odds"))])
def test_a_change_to_any_piece_asks_for_its_own_version(monkeypatch, piece, enough):
    """A piece changed alone is named; only its own versions settle it, and no part of them does."""
    # The words a case raises are those of switches that are on, whichever way config.py has them:
    # the word of a switch that is off settles nothing, which the test above this one checks
    for word in {*(enough or ())} & set(_IN_USE):
        monkeypatch.setitem(_IN_USE, word, True)
    record, versions, trees = _record_now(), _versions(), _edited(piece)
    wrappers = _wrapper_versions(trees["model_wrappers"])
    asked = wrappers.get(piece) or _settled_by(piece)
    enough = enough or asked
    (problem,) = _to_raise(record, trees, versions)
    assert problem.startswith(f"{piece} changed: raise ")
    # With the space before it: _PRICE_START_VERSION also ends _OWN_PRICE_START_VERSION
    assert all(f" {name}" in problem for name in asked)
    raised = {name: now + 1 if isinstance(now, int) else f"{now[:-1]}9"
              for name, now in versions.items()}
    others = {name: raised[name] for name in versions if name not in asked}
    assert _to_raise(record, trees, versions | others) == [problem]
    for left_out in enough:
        some = {name: raised[name] for name in enough if name != left_out}
        assert len(_to_raise(record, trees, versions | some)) == 1, left_out
    assert _to_raise(record, trees, versions | {name: raised[name] for name in enough}) == []


def test_every_helper_of_the_training_code_is_recorded_or_excused():
    """A change to a helper trains the models differently too, so none may go unnoticed."""
    assert _helpers(_trees()) == set(_NOT_RECORDED), (
        "add each new helper to _TRAINING_CODE, or to _NOT_RECORDED with the reason a change to "
        "it needs no version")
    # Every version word the table names is one a model's key can hold
    assert {w for words in _TRAINING_CODE.values() for w in words} <= set(_versions())


@pytest.mark.parametrize("moved", ["def _moved():\n    return 0.0", "_moved = 0.0",
                                   "_moved: float = 0.0", "_moved, _other = 0.0, 1.0"],
                         ids=["a function", "a setting", "a setting with its type", "two at once"])
def test_a_helper_moved_out_of_the_training_code_is_noticed(moved):
    trees = copy.deepcopy(_trees())
    trees["model_lab"].body.append(ast.parse(moved).body[0])
    _statements(trees["model_lab"])["_auc"].body.append(ast.parse("shift = _moved").body[0])
    assert _helpers(trees) - _helpers(_trees()) == {"model_lab._moved"}


@pytest.mark.parametrize("name, word", [
    ("KEPT_AS_STORED_COLUMNS", "_RESHAPED_VERSION"),
    ("CONTRACT_KEPT_AS_STORED_COLUMNS", "_CONTRACT_RESHAPED_VERSION")])
def test_another_list_of_columns_kept_as_stored_asks_for_its_reshaped_word(monkeypatch, name, word):
    """A reshaped model reads its columns in another order then, and its key is the same."""
    record = _record_now()
    monkeypatch.setattr(pair_features, name, getattr(pair_features, name)[::-1])
    (problem,) = _to_raise(record, _trees(), _versions())
    assert problem.startswith(f"pair_features.{name} changed: raise the one it alters of {word}.")


def test_comments_docstrings_and_layout_do_not_count():
    """Rewording what the code says about itself trains nothing again."""
    text = (_PACKAGE / "model_lab.py").read_text(encoding="utf-8")
    old = 'raise ValueError(f"not a model kind: {kind!r}")'
    assert text.count(old) == 1 and text.count("Fit one kind's model on every row,") == 1
    edited = text.replace(old, 'raise ValueError(  # never happens\n        '
                               'f"not a model kind: {kind!r}")').replace(
        "Fit one kind's model on every row,", "Train one kind's model on every row,")
    trees = _trees()
    assert _code({**trees, "model_lab": backtest._without_docstrings(ast.parse(edited))}
                 ) == _code(trees)


def test_the_versions_leave_every_saved_backtest_usable():
    """A saved backtest is refused when a setting the simulator reads changed, and these are not among them."""
    sources = {name: (_PACKAGE / f"{name}.py").read_text(encoding="utf-8")
               for name in (*backtest._SIMULATOR_MODULES, "config")}
    tree = ast.parse(sources["config"])
    (written,) = [node for node in tree.body if isinstance(node, ast.AnnAssign)
                  and node.target.id == "MODEL_TRAINING_VERSIONS"]
    tree.body.remove(written)
    without = backtest._simulator_fingerprint_parts({**sources, "config": ast.unparse(tree)})
    assert len(without) == 6
    assert backtest._simulator_fingerprint_parts(sources) == without
    raised = {**sources, "config": sources["config"].replace('"logit": 1,', '"logit": 2,')}
    assert raised != sources and backtest._simulator_fingerprint_parts(raised) == without


# ── The versions and a model's key ────────────────────────────────────────────

@pytest.fixture(scope="module", autouse=True)
def _small_constants():
    """Patch the training constants small for every test of the module."""
    with pytest.MonkeyPatch.context() as patcher:
        for name, value in _SMALL.items():
            patcher.setattr(config, name, value)
        yield


@pytest.fixture(scope="module")
def base_db(tmp_path_factory) -> Path:
    """The made-up pair database, written once for the module."""
    return fixture.write_model_lab_fixture(tmp_path_factory.mktemp("versions_db") / "pairs.sqlite")


@pytest.fixture(scope="module")
def base_run(base_db, tmp_path_factory) -> tuple[Path, model_lab.TrainingRun]:
    """A finished training run and its folder."""
    out = tmp_path_factory.mktemp("versions_run") / "models"
    return out, model_lab.train(base_db, out, log_file=out.parent / "train.log")


def _rows(path: Path, constants: model_lab._Constants) -> model_lab._TrainingSet:
    """The training rows of the last day of data's final models."""
    conn = pair_db.open_read_only(path)
    try:
        facts = model_lab._read_database(conn, path)
        return model_lab._training_set(
            conn, facts, model_lab._plan(facts, facts.data_through, constants), constants)
    finally:
        conn.close()


def _key(kind: str, training: model_lab._TrainingSet, constants: model_lab._Constants) -> str:
    """One kind's key for these rows."""
    return model_lab._model_key(kind, "2026-08", training, constants, {"python": "3"})


def _keys_now(path: Path) -> list[str]:
    """Every kind's key under the settings as they are now."""
    constants = model_lab._constants_now()
    rows = _rows(path, constants)
    return [_key(kind, rows, constants) for kind in config.MODEL_KINDS]


@pytest.mark.parametrize("name, value", [
    ("MODEL_PRICE_START", True), ("MODEL_CALIBRATION", "all_events"),
    ("MODEL_SIZED_TO_EVENTS", True), ("MODEL_RESHAPED_INPUTS", True),
    ("MODEL_ROW_WEIGHTS", "pair_planned"), ("MODEL_TRAIN_MAX_ROWS", 500)])
def test_a_change_to_training_gives_every_kind_another_key(base_db, monkeypatch, name, value):
    """So the next training trains every kind again."""
    before = _keys_now(base_db)
    monkeypatch.setattr(config, name, value)
    assert not set(before) & set(_keys_now(base_db))


# What only one change to training reads: the change, on; then the setting, with another value.
# The neural network's key always reads MODEL_WEIGHT_MIN_LIFE_HOURS, through its rows' votes: the
# case below leaves it alone only because no made-up pair is planned for under 48 hours
_READ_BY_ONE_CHANGE = [
    ("MODEL_PRICE_START", True, "MODEL_LAST_STEP_PULL", 9.0),
    ("MODEL_CALIBRATION", "all_events", "MODEL_CALIBRATION_FOLDS", 4),
    ("MODEL_ROW_WEIGHTS", "pair_planned", "MODEL_WEIGHT_MIN_LIFE_HOURS", 48),
    ("MODEL_RESHAPED_INPUTS", True, "MODEL_RESHAPE_LEAST_HOURS", 6),
    ("MODEL_RESHAPED_INPUTS", True, "MODEL_RESHAPED_LIMITS", {"price_odds": 1}),
    ("MODEL_RESHAPED_INPUTS", True, "MODEL_RESHAPED_COLUMNS",
     dict(list(config.MODEL_RESHAPED_COLUMNS.items())[:-1])),
    # The same columns in another order: a model reads them by their places
    ("MODEL_RESHAPED_INPUTS", True, "MODEL_RESHAPED_COLUMNS",
     dict(reversed(config.MODEL_RESHAPED_COLUMNS.items())))]


@pytest.mark.parametrize("switch, on, name, value", _READ_BY_ONE_CHANGE,
                         ids=[case[2] for case in _READ_BY_ONE_CHANGE])
def test_what_only_a_switch_reads_counts_only_while_it_is_on(base_db, monkeypatch, switch, on,
                                                            name, value):
    """Every kind is trained again for it then, and none while the switch is off."""
    off = _keys_now(base_db)
    with monkeypatch.context() as patcher:
        patcher.setattr(config, name, value)
        assert _keys_now(base_db) == off
    monkeypatch.setattr(config, switch, on)
    before = _keys_now(base_db)
    monkeypatch.setattr(config, name, value)
    assert not set(before) & set(_keys_now(base_db))


def test_a_starting_version_leaves_every_key_as_it_was(base_db):
    """A number of 1 is left out of the key, so adding these numbers trained nothing again. The
    neural network's is 2, and its key also holds what decides where it stops."""
    constants = model_lab._constants_now()
    numbers = {**dict.fromkeys(config.MODEL_KINDS, 1), "neural_network": 2}
    assert constants.training_versions == numbers
    training = _rows(base_db, constants)
    # Each row's event, by the order the rows meet the events in
    _, first, place = np.unique(training.events, return_index=True, return_inverse=True)
    order = np.argsort(np.argsort(first))[place].astype(np.int64)
    for kind, number in numbers.items():
        plain = hashlib.sha256()
        for part in (kind, "2026-08", json.dumps(constants.params[kind], sort_keys=True),
                     str(constants.seed), training.digest, json.dumps({"python": "3"}),
                     config.MODEL_FILE_FORMAT):
            plain.update(part.encode() + b"\x00")
        if number > 1:
            plain.update(json.dumps({"training_version": number}).encode() + b"\x00")
        if kind == "neural_network":
            plain.update(b"{}\x00" + training.votes.tobytes() + order.tobytes())
        assert _key(kind, training, constants) == plain.hexdigest()


def test_a_raised_version_changes_its_own_kinds_key_alone(base_db):
    """Each number is part of its kind's key only, and each raise gives another key."""
    constants = model_lab._constants_now()
    training = _rows(base_db, constants)
    before = {kind: _key(kind, training, constants) for kind in config.MODEL_KINDS}
    for raised in config.MODEL_KINDS:
        seen = {before[raised]}
        for more in (1, 2):
            told = replace(constants, training_versions={
                **constants.training_versions, raised: constants.training_versions[raised] + more})
            after = {kind: _key(kind, training, told) for kind in config.MODEL_KINDS}
            assert [kind for kind in after if after[kind] != before[kind]] == [raised]
            seen.add(after[raised])
        assert len(seen) == 3


def test_each_version_is_in_the_keys_of_the_sorts_of_model_named_above(base_db, monkeypatch):
    """With every switch on, another value of it gives those models another key, and no others."""
    constants = replace(
        model_lab._constants_now(), price_start=True, calibration="all_events",
        sized_to_events=True, reshaped_inputs=True,
        # Something to pick for every kind: only then is the word of picking in its key
        tuning_grids={kind: {"any": (1, 2)} for kind in config.MODEL_KINDS})
    pairs = _rows(base_db, constants)
    training = {**dict.fromkeys(config.MODEL_KINDS, pairs), **dict.fromkeys(
        config.MODEL_CONTRACT_BASE, replace(pairs, unit=model_lab._CONTRACT_UNIT))}

    def keys(constants: model_lab._Constants) -> dict[str, str]:
        """The key of every kind that is trained."""
        return {kind: _key(kind, rows, constants) for kind, rows in training.items()}

    before = keys(constants)
    numbers = {f"MODEL_TRAINING_VERSIONS[{kind}]": {**constants.training_versions, kind: 9}
               for kind in config.MODEL_KINDS}
    for name in _versions():
        with monkeypatch.context() as patcher:
            if name not in numbers:
                patcher.setattr(model_lab, name, "changed-9")
            after = keys(replace(constants, training_versions=numbers.get(
                name, constants.training_versions)))
        changed = {_SINGLES if config.is_contract_kind(kind) else _PAIRS
                   for kind in training if after[kind] != before[kind]}
        assert changed == _reached([name]) - {_AVERAGE}, name


def test_raising_one_number_trains_that_kind_again_and_no_other(base_db, base_run, tmp_path,
                                                                monkeypatch):
    """The next run trains every month and the final model of that kind, and reuses the rest."""
    folder, first = base_run
    out = tmp_path / "models"
    shutil.copytree(folder, out)
    monkeypatch.setitem(config.MODEL_TRAINING_VERSIONS, "xgboost", 2)
    again = model_lab.train(base_db, out, log_file=tmp_path / "train.log")
    assert again.finals_trained == ("xgboost",)
    for kind in config.MODEL_KINDS:
        months = again.months_trained if kind == "xgboost" else again.months_reused
        assert months[kind] == first.tested_months
    old, new = ({kind: (file, digest) for kind, file, digest, *_ in run.final_models}
                for run in (first, again))
    assert [kind for kind in new if new[kind] != old[kind]] == ["xgboost"]


@pytest.mark.parametrize("versions", [
    {"logit": 1}, {**dict.fromkeys(config.MODEL_KINDS, 1), "other": 1}, None,
    *({**dict.fromkeys(config.MODEL_KINDS, 1), "logit": bad} for bad in (0, True, 1.0, "2"))])
def test_versions_that_are_not_one_whole_number_a_kind_are_refused(monkeypatch, versions):
    """A missing or extra kind, or a value that is not a whole number of at least 1, stops training."""
    monkeypatch.setattr(config, "MODEL_TRAINING_VERSIONS", versions)
    with pytest.raises(ValueError, match="MODEL_TRAINING_VERSIONS"):
        model_lab._constants_now()


# ── What the key already covers ───────────────────────────────────────────────

def _read_of_the_rows() -> set[str]:
    """Every field of the training rows that the code recorded above reads."""
    statements = _statements(_trees()["model_lab"])
    return {node.attr for piece in _TRAINING_CODE if piece.startswith("model_lab.")
            for node in ast.walk(statements[piece.split(".")[1]])
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
            and node.value.id == "training"}


def test_the_key_covers_everything_the_code_reads_of_its_rows(base_db):
    """So the functions that only choose rows, inputs and weights need no version: another choice is another key."""
    shipped = model_lab._constants_now()
    k = model_lab.MonthlyK(0.8, 0.2, 0.16, 40, 900)
    plain, voted = _rows(base_db, shipped), _rows(base_db, replace(shipped, row_weights="pair_leaf"))
    on = replace(shipped, price_start=True)
    every = replace(shipped, calibration="all_events")
    # Both, with settings for the logit to pick from: only then is an event held back for that,
    # and only a kind with settings to pick from reads which
    tuned = replace(on, calibration="all_events", validation_share=0.1, min_validation_events=6,
                    tuning_folds=3, tuning_grids={**shipped.tuning_grids, "logit": {"C": [0.1, 1.0]}})
    priced, parted, picked = _rows(base_db, on), _rows(base_db, every), _rows(base_db, tuned)
    columns = tuple(reversed(plain.plan.columns))
    outcomes = plain.paid.copy()
    outcomes[0] = 1 - outcomes[0]
    inputs = plain.inputs.copy()
    inputs[0, 0] += 1

    def another(array: np.ndarray) -> np.ndarray:
        """The same values with the first one doubled, plus 1."""
        moved = array.copy()
        moved[0] = moved[0] * 2 + 1
        return moved

    def digest_of(names, values, paid, held) -> str:
        """training.digest, as _plan_rows works it out."""
        found = hashlib.sha256(json.dumps(list(names)).encode())
        for part in (values, paid, held):
            found.update(part.tobytes())
        return found.hexdigest()

    told = (plain.plan.columns, plain.inputs, plain.paid, plain.held)
    assert digest_of(*told) == plain.digest
    # Fields the digest holds: any other value is another digest, which every key covers
    in_digest = {"plan": (columns, *told[1:]), "inputs": (told[0], inputs, *told[2:]),
                 "paid": (*told[:2], outcomes, told[3]), "held": (*told[:3], ~plain.held)}
    for changed in in_digest.values():
        assert digest_of(*changed) != plain.digest
    assert _key("logit", replace(plain, digest="other"), shipped) != _key("logit", plain, shipped)
    # Fields the key takes beside it, each where the code reads it
    beside = {
        "weights": (voted, replace(shipped, row_weights="pair_leaf"), another(voted.weights)),
        "leaf_size": (voted, replace(shipped, row_weights="pair_leaf"), voted.leaf_size + 1),
        "votes": (priced, on, another(priced.votes)),
        "events": (priced, on, np.zeros_like(priced.events)),
        "month_k": (priced, on, k), "folds": (parted, every, (parted.folds + 1) % 5),
        "fold_k": (parted, every, (k,) * 5), "validation": (picked, tuned, ~picked.validation),
        "validation_k": (picked, tuned, k), "unit": (plain, shipped, "contract")}
    for name, (rows, constants, value) in beside.items():
        assert _key("logit", replace(rows, **{name: value}), constants) != _key(
            "logit", rows, constants), name
    # The neural network stops on whole events by their votes, so its key takes both with every
    # change off too, when no other kind reads either
    for name, value in {"votes": another(plain.votes),
                        "events": np.zeros_like(plain.events)}.items():
        moved = replace(plain, **{name: value})
        assert [kind for kind in config.MODEL_KINDS
                if _key(kind, moved, shipped) != _key(kind, plain, shipped)] == [
                    "neural_network"], name
    # Whether a model is calibrated follows from the rows kept back, or the parts
    for rows in (plain, voted, priced, parted, picked):
        assert rows.calibrated == (bool(rows.held.any()) or rows.folds is not None)
        # Why no row is held back to pick settings on only says so in words
        assert (rows.why_untuned is None) == (rows.validation is not None) == (rows is picked)
    # The pairs name each row's event for the scores kept with a model: the inputs hold their prices
    follows = {"calibrated", "pair", "why_untuned"}
    assert _read_of_the_rows() <= {*in_digest, *beside, *follows}
    assert _read_of_the_rows() <= {field.name for field in fields(model_lab._TrainingSet)}


def _main(argv: list[str]) -> int:
    """
    Record the training code and its versions in tests/training_code.json.

    Args:
        argv (list[str]): The command's arguments.

    Returns:
        int: 0 when the record was written; 1 when a version must be raised first.
    """
    parser = argparse.ArgumentParser(description="Record the models' training code after a "
                                                 "version was raised.")
    parser.add_argument("--same-models", action="store_true",
                        help="record code that cannot alter any model in use, with no version raised for it")
    args = parser.parse_args(argv)
    if _RECORD.exists() and not args.same_models:
        problems = _to_raise(json.loads(_RECORD.read_text(encoding="utf-8")), _trees(),
                             _versions())
        if problems:
            print("\n".join(problems), file=sys.stderr)
            return 1
    _RECORD.write_text(json.dumps(_record_now(), indent=1) + "\n", encoding="utf-8")
    print(f"Recorded in {_RECORD}")
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
