"""
File: test_new_models.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Tests for kalshi_betting/new_models.py, which brings the last full
    backtest up to date after only the forecasting models changed.

Dependencies:
    Imports kalshi_betting.new_models and the modules it uses,
    tests/new_models_fixture.py (one small full backtest, with all its files)
    and tests/test_contract_models.py (the single contracts added to its pair
    database for the tests of the single-contract models).

Notes:
    The small full backtest is run once for the module, and once more with the
    single-contract models for their own class; each test works on a copy of
    its folder. No test makes a request.
"""
import ast
import base64
import copy
import gzip
import json
import pickle
import re
import shutil
import sqlite3
from dataclasses import replace
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from kalshi_betting import backtest, backtester, config, dashboard, model_lab
from kalshi_betting import new_models as nm
from kalshi_betting.treasury import SOURCE_UNAVAILABLE
from tests import new_models_fixture as fixture
from tests.conftest import apply_pre_toggle_defaults
from tests.test_contract_models import _write_single_contracts

_HERE = Path(backtest.__file__).parent
_files, _give, _whole_run = fixture.files_of, fixture.give, fixture.whole_run
_saved_settings, _same = fixture.saved_settings, fixture.same


@pytest.fixture(scope="module", autouse=True)
def _small():
    """Small models, short menus and the settings the made-up run was made with, for every test."""
    with pytest.MonkeyPatch.context() as patcher:
        apply_pre_toggle_defaults(patcher)
        fixture.small_constants(patcher)
        yield


@pytest.fixture(scope="module")
def full_run(tmp_path_factory, _small):
    """One small full backtest, with one k saved as the live settings, and all its files."""
    return fixture.full_run(tmp_path_factory.mktemp("full_run"))


@pytest.fixture
def folder(full_run, tmp_path, monkeypatch) -> Path:
    """A copy of the full backtest's folder, with every path pointed at it."""
    target = tmp_path / "run"
    shutil.copytree(full_run.folder, target)
    fixture.point_at(monkeypatch, target)
    return target


def _checks(folder: Path) -> nm.Checked:
    """Run the starting checks on a folder."""
    return nm.starting_checks(
        nm.load_saved_run(folder / config.BACKTEST_SWEEP_FILENAME), folder / config.DASHBOARD_FILENAME,
        folder / config.PAIR_DATA_FILENAME,
        [folder / config.MODELS_DIRNAME / config.MODEL_PREDICTIONS_FILENAME])


def _refusal(folder: Path) -> nm.Refused:
    """Run the starting checks, which must refuse, and return the refusal."""
    before = _files(folder)
    with pytest.raises(nm.Refused) as refused:
        _checks(folder)
    assert _same(_files(folder), before)
    return refused.value


def _save(folder: Path, inputs: dict, parts: dict | None = None) -> None:
    """Write a saved run again, as a full run saves it, with other inputs or another check."""
    assert backtest._save_dashboard_inputs(
        folder / config.BACKTEST_SWEEP_FILENAME, inputs,
        parts or dict(backtest._loaded_simulator_fingerprint()))


def _change_block(folder: Path, **changes) -> None:
    """Change values of the page's data block."""
    path = folder / config.DASHBOARD_FILENAME
    text = path.read_text("utf-8")
    packed = nm.packed_in(text, nm._BLOCK_ID)
    block = {**nm.unpack(packed), **changes}
    path.write_text(text.replace(packed, dashboard._pack_text(json.dumps(block))), "utf-8")


def _damaged(packed: str) -> str:
    """A packed block with one byte changed: still packed text, but no longer readable."""
    raw = bytearray(base64.b64decode(packed))
    # The byte after gzip's own ten, which says how the data that follows is packed
    raw[10] = 0xFF
    return base64.b64encode(bytes(raw)).decode()


# ── The checks pass on a run nothing changed since ────────────────────────────

def test_a_run_nothing_changed_since_passes_every_check(full_run, folder):
    before = _files(folder)
    checked = _checks(folder)
    assert checked.saved.since == nm.CodeSince()
    assert checked.saved.kinds == config.MODEL_KINDS
    assert [rate for _, rate in checked.page.risk_free.auctions] == [0.04, 0.035]
    # Reading and working the results out again changed no file
    assert _same(_files(folder), before)


# ── The simulator's code ──────────────────────────────────────────────────────

def _with_switches(source: str, *names: str) -> str:
    """config.py's text with made-up changes to training added to both lists."""
    for name in names:
        for old, new in (
                ('MODEL_CHANGES: dict[str, str] = {\n',
                 f'MODEL_CHANGES: dict[str, str] = {{\n    "{name}": "What {name} does.",\n'),
                ('MODEL_TRAINING_CHANGE_NAMES: tuple[str, ...] = (\n',
                 f'MODEL_TRAINING_CHANGE_NAMES: tuple[str, ...] = (\n    "{name}",\n')):
            assert source.count(old) == 1
            source = source.replace(old, new)
    return source


def _with_kind(source: str, kind: str) -> str:
    """config.py's text with a made-up kind added: of single contracts when named as they are."""
    lists = [('MODEL_KINDS: tuple[str, ...] = (', f'"{kind}", ')]
    if kind.startswith("contract_"):
        lists = [('MODEL_CONTRACT_KINDS: tuple[str, ...] = (', f'"{kind}", '),
                 ('MODEL_CONTRACT_BASE: dict[str, str] = {', f'"{kind}": "logit", ')]
    for start, added in [*lists, ('MODEL_NAMES: dict[str, str] = {', f'"{kind}": "Made up", ')]:
        assert source.count(start) == 1
        source = source.replace(start, start + added)
    return source


@pytest.mark.parametrize("kinds, switches", [
    ((), ("made_up",)), ((), ("made_up", "another")), (("made_up_kind",), ()),
    (("made_up_kind",), ("made_up",)), (("contract_made_up",), ())],
    ids=["a switch", "two switches", "a kind", "a kind and a switch", "a single-contract kind"])
def test_added_names_are_recognised(kinds, switches):
    """Without the names added since, the check is the one from before, so the saved run stands."""
    before = fixture.config_source()
    after = _with_switches(before, *switches)
    for kind in kinds:
        after = _with_kind(after, kind)
    saved = fixture.config_check(before)
    assert fixture.config_check(after) != saved
    found = nm.names_added(after, fixture.names_read(), saved, kinds,
                           (*reversed(switches), "reshaped_inputs"))
    assert found is not None and (found.kinds, set(found.changes)) == (kinds, set(switches))


@pytest.mark.parametrize("change", [
    # The wording of a change the saved run may have had on
    ('"price_start": "Each forecast', '"price_start": "Every forecast'),
    # A name removed from the list the backtester checks
    ('    "price_start", "all_events", "sized_to_events"', '    "price_start", "sized_to_events"'),
    # A setting the simulator uses
    ("MODEL_SEED = ", "MODEL_SEED = 1 + "),
    ("MODEL_LABEL_SETTLE_DAYS = ", "MODEL_LABEL_SETTLE_DAYS = 1 + "),
    ("MODEL_PAIR_ROW_CAP = ", "MODEL_PAIR_ROW_CAP = 1 + "),
    ("MODEL_CALIBRATION_BINS = ", "MODEL_CALIBRATION_BINS = 1 + "),
    ("MODEL_IMPORTANCE_TOP = ", "MODEL_IMPORTANCE_TOP = 1 + "),
    ("MODEL_PROBABILITY_BOUNDS: tuple[float, float] = (",
     "MODEL_PROBABILITY_BOUNDS: tuple[float, float] = (0.0001 + "),
    ("PRICE_EPSILON                 = ", "PRICE_EPSILON                 = 2 * "),
    # A new way to count the training rows, and new words for one there is
    ("MODEL_ROW_WEIGHT_CHOICES: tuple[str, ...] = (",
     'MODEL_ROW_WEIGHT_CHOICES: tuple[str, ...] = ("made_up_way", '),
    ('"hour": "Every row counts equally"', '"hour": "Each row counts equally"')],
    ids=["wording", "a removed name", "seed", "settle days", "row cap", "bins", "importance",
         "bounds", "price tolerance", "a row weight choice", "a reworded row weight"])
def test_any_other_change_to_the_settings_is_not_taken_for_an_added_name(change):
    before = fixture.config_source()
    old, new = change
    assert before.count("\n" + old) + before.count("    " + old) >= 1, old
    after = _with_switches(before.replace(old, new, 1), "made_up")
    ast.parse(after)
    assert nm.names_added(after, fixture.names_read(), fixture.config_check(before), (),
                          ("made_up", "reshaped_inputs")) is None


def test_a_changed_simulator_file_is_refused(folder, full_run):
    parts = dict(backtest._loaded_simulator_fingerprint())
    _save(folder, full_run.inputs, {**parts, "strategy": "0" * 64, "config": "0" * 64})
    refused = _refusal(folder)
    assert "strategy.py, config.py" in str(refused) and "Python" in str(refused)
    assert refused.fix == nm.FIX_FULL_RUN


def test_an_added_switch_never_excuses_a_changed_simulator_file():
    """config.py's difference is explained by the added switch, strategy.py's by nothing."""
    last = list(config.MODEL_CHANGES)[-1]
    then = fixture.check_before(changes=(last,))
    assert nm.code_added_since(then, config.MODEL_KINDS, ()) == nm.CodeSince(changes=(last,))
    with pytest.raises(nm.Refused, match=r"strategy\.py, config\.py"):
        nm.code_added_since({**then, "strategy": "0" * 64}, config.MODEL_KINDS, ())


def test_a_changed_config_that_no_added_name_explains_is_refused(folder, full_run):
    parts = dict(backtest._loaded_simulator_fingerprint())
    _save(folder, full_run.inputs, {**parts, "config": "0" * 64})
    refused = _refusal(folder)
    assert "config.py" in str(refused) and refused.fix == nm.FIX_FULL_RUN


def test_a_switch_added_since_the_saved_run_still_passes(folder, full_run):
    """The real case: the saved run's code did not have the last change to training yet."""
    last = list(config.MODEL_CHANGES)[-1]
    then = fixture.check_before(changes=(last,))
    assert then != dict(backtest._loaded_simulator_fingerprint())
    _save(folder, full_run.inputs, then)
    assert _checks(folder).saved.since == nm.CodeSince(changes=(last,))


def test_a_switch_that_was_on_in_the_saved_run_is_never_taken_out(monkeypatch):
    tried = []
    monkeypatch.setattr(nm, "names_added", lambda *given: tried.append(given[4]))
    parts = {**dict(backtest._loaded_simulator_fingerprint()), "config": "0" * 64}
    with pytest.raises(nm.Refused):
        nm.code_added_since(parts, config.MODEL_KINDS, ("price_start",))
    assert tried == [[name for name in config.MODEL_CHANGES if name != "price_start"]]


# ── The training settings ─────────────────────────────────────────────────────

@pytest.mark.parametrize("name, value, says", [
    ("MODEL_ROW_WEIGHTS", "hourly", "MODEL_ROW_WEIGHTS"),
    ("MODEL_CALIBRATION_FOLDS", "five", "'str'")])
def test_a_mistyped_training_setting_is_named(folder, monkeypatch, name, value, says):
    """The saved files are fine, so a full backtest would not help."""
    monkeypatch.setattr(config, name, value)
    refused = _refusal(folder)
    assert "in config.py cannot be used" in str(refused) and says in str(refused)
    assert refused.fix == nm.FIX_NOTHING


# ── The saved run ─────────────────────────────────────────────────────────────

def test_a_damaged_saved_run_is_refused(folder):
    path = folder / config.BACKTEST_SWEEP_FILENAME
    path.write_bytes(path.read_bytes()[:-2_000])
    assert "cannot be used" in str(_refusal(folder))


def test_a_saved_run_with_one_changed_byte_is_refused(folder):
    """It may still load, with another number in it: only gzip's checksum at the end can tell."""
    path = folder / config.BACKTEST_SWEEP_FILENAME
    data = bytearray(path.read_bytes())
    # A gzip file ends with the checksum of its content, then the content's length
    data[-5] ^= 1
    path.write_bytes(data)
    refused = _refusal(folder)
    assert "it is damaged" in str(refused) and refused.fix == nm.FIX_FULL_RUN


def test_a_saved_run_without_a_check_of_the_settings_is_refused(folder, full_run):
    parts = dict(backtest._loaded_simulator_fingerprint())
    del parts["config"]
    _save(folder, full_run.inputs, parts)
    refused = _refusal(folder)
    assert "no check of config.py" in str(refused) and refused.fix == nm.FIX_FULL_RUN


def test_a_kind_the_saved_run_could_not_train_is_not_an_added_one(folder, full_run, monkeypatch):
    sweep = full_run.inputs["sweep"]
    *trained, last = sweep.models.final_models
    models = replace(sweep.models, final_models=tuple(trained), not_trained={last[0]: "no library"})
    _save(folder, {**full_run.inputs, "sweep": replace(sweep, models=models)})
    known = []
    monkeypatch.setattr(nm, "code_added_since", lambda parts, kinds, changes: known.append(kinds))
    nm.load_saved_run(folder / config.BACKTEST_SWEEP_FILENAME)
    assert known == [set(config.MODEL_KINDS)]


@pytest.mark.parametrize("without", ["models", "trades", "final models"])
def test_a_saved_run_without_model_results_is_refused(folder, full_run, without):
    sweep = full_run.inputs["sweep"]
    models = {"models": None, "trades": replace(sweep.models, cap_replays=None),
              "final models": replace(sweep.models, final_models=())}[without]
    _save(folder, {**full_run.inputs, "sweep": replace(sweep, models=models)})
    refused = _refusal(folder)
    assert "no results for the models" in str(refused) and refused.fix == nm.FIX_FULL_RUN


@pytest.mark.parametrize("kind, says", [
    (config.MODEL_AVERAGE_KIND, "Equal average"), ("a_deleted_kind", "a_deleted_kind")],
    ids=["the average switched off", "a kind deleted from the code"])
def test_a_kind_no_longer_there_is_refused_by_name(folder, full_run, kind, says):
    sweep = full_run.inputs["sweep"]
    first = sweep.models.final_models[0]
    _save(folder, {**full_run.inputs, "sweep": replace(sweep, models=replace(
        sweep.models, final_models=(*sweep.models.final_models, (kind, *first[1:]))))})
    refused = _refusal(folder)
    assert says in str(refused) and refused.fix == nm.FIX_FULL_RUN


def test_saved_settings_today_s_code_does_not_allow_are_refused(full_run):
    sweep = replace(full_run.inputs["sweep"], live_buy_min_days_to_close=5)
    with pytest.raises(nm.Refused, match="not allowed together") as refused:
        nm.saved_live_settings(sweep)
    assert refused.value.fix == nm.FIX_FULL_RUN


# ── The page ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("damage, says, fix", [
    (lambda page: page.unlink(), "cannot be read", nm.FIX_REBUILD),
    (lambda page: page.write_text("<html></html>"), "no working filter bar", nm.FIX_REBUILD),
    (lambda page: page.write_text(re.sub(f'(id="{nm._BLOCK_ID}"[^>]*>)', r"\1!",
                                         page.read_text("utf-8")), "utf-8"),
     "no working filter bar", nm.FIX_REBUILD),
    (lambda page: shutil.rmtree(page.with_name(config.DASHBOARD_FILES_DIRNAME)),
     "folder of files is missing", nm.FIX_REBUILD)],
    ids=["missing", "another page", "damaged", "folder gone"])
def test_a_page_nothing_can_be_added_to_is_refused(folder, damage, says, fix):
    damage(folder / config.DASHBOARD_FILENAME)
    refused = _refusal(folder)
    assert says in str(refused) and refused.fix == fix


@pytest.mark.parametrize("block", [nm._BLOCK_ID, nm._OWN_CHUNK_ID], ids=["data", "own trades"])
def test_a_page_with_a_damaged_byte_is_refused(folder, block):
    path = folder / config.DASHBOARD_FILENAME
    text = path.read_text("utf-8")
    packed = nm.packed_in(text, block)
    path.write_text(text.replace(packed, _damaged(packed)), "utf-8")
    refused = _refusal(folder)
    assert "no working filter bar" in str(refused) and refused.fix == nm.FIX_REBUILD


@pytest.mark.parametrize("part", ["mix", "model_digest", "grid_model", "categories"])
def test_a_page_whose_data_lacks_a_part_is_refused(folder, part):
    """As a page built by code that names its data differently would."""
    path = folder / config.DASHBOARD_FILENAME
    text = path.read_text("utf-8")
    packed = nm.packed_in(text, nm._BLOCK_ID)
    block = nm.unpack(packed)
    del block[part]
    path.write_text(text.replace(packed, dashboard._pack_text(json.dumps(block))), "utf-8")
    refused = _refusal(folder)
    assert "other code" in str(refused) and refused.fix == nm.FIX_REBUILD


def test_a_page_that_keeps_every_result_inside_itself_is_refused(folder):
    _change_block(folder, sidecar_dir=None)
    refused = _refusal(folder)
    assert "inside itself" in str(refused) and refused.fix == nm.FIX_REBUILD


def test_a_page_without_model_menus_needs_only_a_rebuild(folder):
    """The saved run holds everything the menus need, so a page built from it offers them."""
    _change_block(folder, model_offer=False, model_why="not_run")
    refused = _refusal(folder)
    assert dashboard._MODEL_WHY["not_run"] in str(refused) and refused.fix == nm.FIX_REBUILD


_KEPT = dict.fromkeys(("cap_sweep", "sell_sweep", "rebalance_sweep", "move_sweep",
                       "maturity_sweep", "close_sweep", "category_k_sweep", "wait_sweep"), True)


def test_model_menus_the_saved_run_cannot_fill_need_a_full_run(folder, full_run):
    """A rebuild of a run made with --no-maturity-sweep would leave the menus out again."""
    fewer = backtest._without_families(full_run.inputs["sweep"],
                                       **{**_KEPT, "maturity_sweep": False})[0]
    inputs = {**full_run.inputs, "sweep": fewer}
    backtest._build_dashboard(inputs, risk_free=fixture.RATES, workers=1)
    # Only the page was built without them
    refused = _refusal(folder)
    assert "models' menus" in str(refused) and refused.fix == nm.FIX_REBUILD
    # So was the saved run
    _save(folder, inputs)
    refused = _refusal(folder)
    assert "--no-" in str(refused) and refused.fix == nm.FIX_FULL_RUN


@pytest.mark.parametrize("name, change", [
    ("days", lambda block: {"dates": block["dates"][:-1]}),
    ("size caps", lambda block: {"caps": [{**block["caps"][0], "value": 0.15},
                                          *block["caps"][1:]]}),
    ("values of k", lambda block: {"ks": [{**block["ks"][0], "value": 0.5}, *block["ks"][1:]]}),
    ("main scenario", lambda block: {"primary": [1, *block["primary"][1:]]}),
    ("starting balance", lambda block: {"mix": {**block["mix"], "start": 9_999.0}}),
    ("models", lambda block: {"model_digest": {**block["model_digest"], "logit": "0" * 64}})])
def test_a_page_of_another_run_is_refused_by_name(folder, name, change):
    block = nm.open_page(folder / config.DASHBOARD_FILENAME).block
    _change_block(folder, **change(block))
    refused = _refusal(folder)
    assert "another run" in str(refused) and name in str(refused)
    assert refused.fix == nm.FIX_REBUILD


def test_the_t_bill_rates_come_from_the_page(full_run):
    block = nm.open_page(full_run.folder / config.DASHBOARD_FILENAME).block
    rates = nm._page_rates(block)
    days = [date.fromisoformat(day) for day in block["dates"]]
    change = days.index(fixture.RATES.auctions[1][0])
    assert rates.auctions == ((days[0], 0.04), (days[change], 0.035))
    unknown = nm._page_rates({**block, "mix": {**block["mix"], "rf": [[0, 0.0]]}})
    assert (unknown.auctions, unknown.source) == ((), SOURCE_UNAVAILABLE)
    assert nm._page_rates({**block, "mix": {**block["mix"], "rf": None}}) is None


# ── The forecasts and the pair database ───────────────────────────────────────

def _edit(path: Path, statement: str) -> None:
    """Change a SQLite file."""
    conn = sqlite3.connect(path)
    with conn:
        assert conn.execute(statement).rowcount > 0
    conn.close()


def test_forecasts_another_training_replaced_are_said_to_be_gone(folder, monkeypatch):
    """Never that today's code gives other results: nothing is known about that."""
    ours = folder / config.MODELS_DIRNAME / config.MODEL_PREDICTIONS_FILENAME
    real = model_lab.run_from_file

    def train():
        """Leave another training's models and forecasts in the file."""
        _edit(ours, "UPDATE finals SET digest = substr(digest, 1, 8) || hex(zeroblob(28)) "
                    "WHERE kind = 'logit'")
        _edit(ours, "UPDATE forecasts SET p = p / 2")

    def read(*args, **kwargs):
        """Read the file right after another command replaced it."""
        train()
        return real(*args, **kwargs)

    monkeypatch.setattr(model_lab, "run_from_file", read)
    with pytest.raises(nm.Refused) as caught:
        _checks(folder)
    refused = caught.value
    assert "forecasts are gone" in str(refused) and "trained again" in str(refused)
    assert refused.fix == nm.FIX_FULL_RUN


def test_a_file_another_program_has_locked_is_waited_for(folder, monkeypatch):
    """It is not damaged, so a full backtest would be hours for nothing."""
    real = sqlite3.connect
    # Not the 5 seconds a real run waits for the lock
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: real(*a, **{**k, "timeout": 0}))
    other = real(folder / config.PAIR_DATA_FILENAME)
    other.execute("BEGIN EXCLUSIVE")
    try:
        with pytest.raises(nm.Refused, match="locked") as refused:
            _checks(folder)
    finally:
        other.close()
    assert refused.value.fix == nm.FIX_WAIT


def test_a_locked_file_is_waited_for_whatever_the_other_one_holds(folder, monkeypatch):
    """The locked one may be the saved run's, so another run's second copy settles nothing."""
    saved = nm.load_saved_run(folder / config.BACKTEST_SWEEP_FILENAME)
    ours = folder / config.MODELS_DIRNAME / config.MODEL_PREDICTIONS_FILENAME
    stale = folder / "stale.sqlite"
    shutil.copyfile(ours, stale)
    _edit(stale, "UPDATE finals SET digest = 'other' WHERE kind = 'logit'")
    real = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: real(*a, **{**k, "timeout": 0}))
    other = real(ours)
    other.execute("BEGIN EXCLUSIVE")
    try:
        with pytest.raises(nm.Refused, match="locked") as refused:
            nm.forecasts_of(saved, [ours, stale], config.PAIR_DATA_FILE)
    finally:
        other.close()
    assert refused.value.fix == nm.FIX_WAIT


@pytest.mark.parametrize("change", [
    "UPDATE finals SET digest = 'newer' WHERE kind = 'logit'",
    "UPDATE meta SET value = '2026-12-01T00:00:00Z' "
    f"WHERE key = '{model_lab._PREDICTIONS_META_BUILT_AT}'"],
    ids=["other models", "the same models, from another pair database"])
def test_the_saved_run_s_forecasts_are_found_under_either_name(folder, change):
    """One file holds the saved run's; the other, looked at first, holds another run's."""
    ours = folder / config.MODELS_DIRNAME / config.MODEL_PREDICTIONS_FILENAME
    second = ours.with_name("second")
    shutil.copyfile(ours, second)
    _edit(ours, change)
    saved = nm.load_saved_run(folder / config.BACKTEST_SWEEP_FILENAME)
    assert nm.forecasts_of(saved, [ours, second], config.PAIR_DATA_FILE)[0] == second


@pytest.mark.parametrize("change, says", [
    (lambda path: _edit(path, "UPDATE meta SET value = '2026-12-01T00:00:00Z' "
                              "WHERE key = 'built_at'"), "built again"),
    (lambda path: path.unlink(), "cannot be read"),
    (lambda path: path.write_bytes(b"not a database"), "cannot be read")],
    ids=["built again", "missing", "damaged"])
def test_another_pair_database_is_refused(folder, change, says):
    change(folder / config.PAIR_DATA_FILENAME)
    refused = _refusal(folder)
    assert says in str(refused) and refused.fix == nm.FIX_FULL_RUN


# Why each module the simulator imports is left out of the check of its code
_NOT_CHECKED = {
    "_http": "sends the requests a full run reads its markets with, and an update sends none",
    "auth": "signs those requests",
    "market_details": "reads more of a market's details from Kalshi, for a full run only",
    "memory_use": "writes how much memory was used in the log",
    "model_lab": "trains and scores the models; one saved model is worked out again instead",
    "pair_db": "opens the pair database; the same saved model shows what it gives",
    "pair_features": "works a model's inputs out; the same saved model shows what it gives",
}


def test_every_module_the_simulator_imports_is_checked_or_excused():
    """A new import must be added to the check of the simulator's code, or to the list above."""
    imported = set()
    for module in backtest._SIMULATOR_MODULES:
        for node in ast.walk(ast.parse((_HERE / f"{module}.py").read_text("utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.level:
                imported |= ({node.module.split(".")[0]} if node.module
                             else {name.name for name in node.names})
    # config.py is checked by the statements they read, not as a whole
    assert imported - {*backtest._SIMULATOR_MODULES, "config"} == set(_NOT_CHECKED)


# ── The pairs and the settings ────────────────────────────────────────────────

@pytest.mark.parametrize("options, refused_for", [
    ({}, set()), ({"close_sweep": False}, {"one k, closing rule"}),
    ({"rebalance_sweep": False, "move_sweep": False, "maturity_sweep": False,
      "wait_sweep": False}, set()),
    ({"category_k_sweep": False, "cap_sweep": False}, set()),
    ({"buy_min_days_to_close": 3}, set())],
    ids=["every family", "no closing sweep", "no rebalance sweep", "no per-category k or cap sweep",
         "a closing rule of its own"])
def test_the_pairs_and_settings_are_the_ones_the_full_run_used(full_run, monkeypatch, options,
                                                               refused_for):
    """For settings of every kind, everything handed to the models' own function is what the full run handed it."""
    handed_again: dict = {}
    refused = {}
    fixture.point_at(monkeypatch, full_run.folder)
    for name, live in _saved_settings().items():
        inputs, handed = fixture.simulate(live, full_run.trained, monkeypatch, **options,
                                          compare_rankings=False, measure_k_by_days=False)
        # The run as its saved file gives it back
        saved = nm.SavedRun(header={}, inputs=pickle.loads(pickle.dumps(inputs)),
                            since=nm.CodeSince())
        with monkeypatch.context() as patcher:
            patcher.setattr(backtester, "_model_results",
                            lambda run, **given: handed_again.update(given))
            try:
                nm.results_for(saved, nm.find_pairs(saved), full_run.trained)
            except nm.Refused as exc:
                refused[name] = str(exc)
                continue
        for given in (handed, handed_again):
            # A choice left at its own default, or named: the same thing
            given.setdefault("rank_by", config.RANK_BY_DEFAULT)
        assert set(handed_again) == set(handed), name
        for key, value in handed.items():
            assert nm.first_difference(value, handed_again[key], key) is None, name
    # Only the settings whose pairs the flag left out are refused, and for that reason
    assert refused.keys() == refused_for
    assert all("--no-...-sweep flags" in said for said in refused.values()), refused


def test_a_ranking_a_flag_chose_is_used_again(full_run, monkeypatch):
    """The ranking comes from the saved run, never from today's default."""
    other = next(name for name in config.RANK_BY_CHOICES if name != config.RANK_BY_DEFAULT)
    inputs, handed = fixture.simulate(None, full_run.trained, monkeypatch, rank_by=other)
    given = {}
    monkeypatch.setattr(backtester, "_model_results", lambda run, **kw: given.update(kw))
    saved = nm.SavedRun(header={}, inputs=inputs, since=nm.CodeSince())
    nm.results_for(saved, nm.find_pairs(saved), full_run.trained)
    assert given["rank_by"] == handed["rank_by"] == other


@pytest.mark.parametrize("without", [
    ("close_sweep", "rebalance_sweep", "sell_sweep")], ids=["none of them"])
def test_a_run_that_left_the_pairs_out_is_refused(folder, full_run, without):
    sweep = replace(full_run.inputs["sweep"], **dict.fromkeys(without))
    _save(folder, {**full_run.inputs, "sweep": sweep})
    refused = _refusal(folder)
    assert "left out the pairs" in str(refused) and "--no-close-sweep" in str(refused)
    assert refused.fix == nm.FIX_FULL_RUN


@pytest.mark.parametrize("changes, says", [
    ({"live_spread_band": (0.25, 0.9)}, "25% to 90%"),
    ({"live_buy_min_days_to_close": 3, "close_sweep": None},
     "the live settings it read allow (one of the --no-...-sweep flags"),
    # The run's own rule is 3 days, so its own pairs leave some out that a model may buy
    ({"buy_min_days_to_close": 3, "close_sweep": None},
     "the models chose from (one of the --no-...-sweep flags")],
    ids=["a band of its own", "the saved settings' pairs", "the models' pairs"])
def test_the_reason_there_are_no_pairs_is_the_real_one(full_run, changes, says):
    sweep = replace(full_run.inputs["sweep"], **changes)
    with pytest.raises(nm.Refused, match=re.escape(says)) as refused:
        nm.find_pairs(nm.SavedRun({}, {**full_run.inputs, "sweep": sweep}, nm.CodeSince()))
    assert refused.value.fix == nm.FIX_FULL_RUN
    assert ("spread band" in str(refused.value)) == ("live_spread_band" in changes)


def test_the_settings_saved_now_are_never_read(folder, monkeypatch):
    """The saved run's own settings are used, whatever is saved today."""
    def refuse(*_args, **_kwargs):
        raise AssertionError("the live settings saved now were read")

    for module, name in ((config, "live_defaults"), (config, "read_saved_live_defaults"),
                         (backtester, "_live_settings_for_report")):
        monkeypatch.setattr(module, name, refuse)
    checked = _checks(folder)
    assert checked.pairs.live.origin == "saved for the test"


# ── The same results ──────────────────────────────────────────────────────────

def _models(full_run) -> backtester.ModelResults:
    """A copy of the full run's results for the models, to change."""
    return copy.deepcopy(full_run.inputs["sweep"].models)


def _view(models: backtester.ModelResults) -> backtester.ModelView:
    """One of its views."""
    return models.views[fixture.START, "all"]


def _set(target, name, value):
    """Change a field of a result, frozen or not."""
    object.__setattr__(target, name, value)


def _first_quote(models):
    """The first trade's prices while it was open, which == between two trades leaves out."""
    trade = _view(models).replays["Logit"].trades[0]
    assert trade.marks
    return trade


@pytest.mark.parametrize("change", [
    lambda m: _set(_view(m).replays["Logit"].trades[0], "profit",
                   _view(m).replays["Logit"].trades[0].profit + 0.01),
    lambda m: _set(_first_quote(m), "marks", None),
    lambda m: _set(_view(m).replays["Logit"], "equity_df", _view(m).replays["Logit"].equity_df
                   .assign(portfolio_value=lambda days: days["portfolio_value"] + 1e-9)),
    lambda m: _view(m).metrics["brier_score"].__setitem__("Logit", 0.123),
    lambda m: _set(_view(m), "rows", _view(m).rows + 1),
    lambda m: _set(m.views[fixture.START, "my_rules"], "events", 1),
    lambda m: _view(m).metrics["brier_score"].__setitem__(m.saved_name, 0.5),
    lambda m: m.cap_replays["logit", 0.1, "7"].trades.pop(),
    lambda m: m.month_checks.__setitem__("logit", ()),
    lambda m: m.month_scores[fixture.START].metrics["log_loss"].__setitem__("Logit", 0.5),
    lambda m: m.month_scores[fixture.START].metrics["log_loss"].__setitem__(
        "Kalshi's price", 0.5),
    lambda m: m.band_scores[1].metrics["log_loss"].__setitem__("Logit", 0.5),
    lambda m: m.calibration.__setitem__("logit", ()),
    lambda m: m.rules_replays.replays[fixture.START]["Logit"].trades.pop(),
    lambda m: _set(m, "settle_dropped", -1),
    lambda m: m.yardstick.hours.scores["logit"].__setitem__(
        next(iter(m.yardstick.hours.scores["logit"])), 0.5),
    lambda m: m.yardstick.purchases.scores["price"].__setitem__(
        next(iter(m.yardstick.purchases.scores["price"])), 0.5),
    lambda m: m.yardstick.without_first.scores["price"].__setitem__(
        next(iter(m.yardstick.without_first.scores["price"])), 0.5),
    lambda m: _set(m, "final_models", tuple((*final[:4], date(2020, 1, 1))
                                            for final in m.final_models)),
    lambda m: _set(_view(m), "not_measured", ("Logit",)),
    lambda m: _set(m.yardstick.hours, "rows", m.yardstick.hours.rows - 1),
    lambda m: _set(m.yardstick.purchases, "left_out", m.yardstick.purchases.left_out + 1),
    lambda m: _set(m.yardstick, "first_hour_purchases", m.yardstick.first_hour_purchases + 1),
    lambda m: m.importance.__setitem__("logit", ()),
    lambda m: m.history.__setitem__("logit", ()),
    lambda m: m.entry_check.__setitem__("logit", ()),
    lambda m: _view(m).trades_excluded.__setitem__("Logit", 99),
    lambda m: m.rules_replays.trades_excluded[fixture.START].__setitem__("Logit", 99)],
    ids=["a profit", "a trade's prices while open", "a balance", "a score", "hours scored",
         "events under My rules", "the saved settings' score", "a trade at another cap",
         "a month's check", "a month's own score", "the price's score in a month",
         "a score in a band of mid spread", "a calibration", "a trade under My rules", "pairs left out",
         "a score beside the price", "the price's own score",
         "the price's score without the first hour", "a final model's last day of data",
         "a column not measured", "hours looked at", "purchases looked at",
         "purchases of the first hour", "input weights", "the training's history",
         "the check of the hours bought at", "trades left out", "trades left out under My rules"])
def test_one_difference_anywhere_is_found(full_run, change):
    changed = _models(full_run)
    assert nm.results_difference(full_run.inputs["sweep"].models, changed, ("logit",)) is None
    change(changed)
    assert nm.results_difference(full_run.inputs["sweep"].models, changed, ("logit",))


def test_what_each_input_column_does_is_not_compared(full_run):
    # Training measures it again when only the way of measuring changed, and no
    # other result depends on it, so a difference there must not refuse an update
    changed = _models(full_run)
    assert changed.input_effects["logit"] and changed.shap["logit"]
    assert changed.conditional_shap["logit"]
    changed.input_effects["logit"] = changed.shap["logit"] = ()
    changed.conditional_shap["logit"] = ()
    assert nm.results_difference(full_run.inputs["sweep"].models, changed, ("logit",)) is None


@pytest.mark.parametrize("part, names", [
    (lambda models: models, "saved_name saved_model_kind saved_model_rules saved_read_on "
                            "kept_settings settle_dropped first_month data_through "
                            "held_rebalance rank_by"),
    (_view, "start end row_set rows events set_aside_pairs saved_trades_set_aside"),
    (lambda models: models.month_scores[fixture.START], "rows events"),
    (lambda models: models.band_scores[1], "rows events"),
    (lambda models: models.rules_replays,
     "spread_band buy_min_days_to_close tier_floors_dropped"),
    (lambda models: models.yardstick, "months rules why_no_purchases first_hour_purchases"),
    (lambda models: models.yardstick.hours, "events share_paid"),
    (lambda models: models.yardstick.purchases, "events share_paid")],
    ids=["the run", "one view", "one month alone", "one band of mid spread", "My rules", "beside the price", "its hours", "its purchases"])
def test_every_fact_that_depends_on_no_model_is_compared(full_run, part, names):
    changed = _models(full_run)
    for name in names.split():
        was = getattr(part(changed), name)
        _set(part(changed), name, "another")
        assert nm.results_difference(full_run.inputs["sweep"].models, changed, ("logit",)), name
        _set(part(changed), name, was)
    # And each was put back
    assert nm.results_difference(full_run.inputs["sweep"].models, changed, ("logit",)) is None


def test_scores_on_other_hours_are_not_compared(full_run):
    """An hour the changed model has no forecast for is left out for every model."""
    changed = _models(full_run)
    hours = changed.yardstick.hours
    _set(hours, "rows", hours.rows - 1)
    _set(hours, "left_out", hours.left_out + 1)
    hours.scores["logit"][next(iter(hours.scores["logit"]))] = 0.5
    assert nm.results_difference(full_run.inputs["sweep"].models, changed, ("logit",)) is None


def test_kinds_handed_over_one_at_a_time_are_all_read(full_run):
    """A generator gives its values once, so it must be read once."""
    models = full_run.inputs["sweep"].models
    kinds = config.MODEL_KINDS
    assert nm._part_of(models, (kind for kind in kinds)).keys() == nm._part_of(models, kinds).keys()
    assert list(nm._part_of(models, (kind for kind in kinds))["history"]) == list(kinds)
    forecasts = full_run.folder / config.MODELS_DIRNAME / config.MODEL_PREDICTIONS_FILENAME
    run = model_lab.run_from_file(forecasts, (kind for kind in kinds), changes=models.changes,
                                  settle_dropped=models.settle_dropped)
    assert tuple(kind for kind, *_ in run.final_models) == kinds


def test_another_model_s_change_is_not_counted_against_this_one(full_run):
    changed = _models(full_run)
    _view(changed).replays["XGBoost"].trades.pop()
    changed.cap_replays["xgboost", 0.1, "7"].trades.pop()
    _set(changed, "trained_at", None)
    assert nm.results_difference(full_run.inputs["sweep"].models, changed, ("logit",)) is None
    assert nm.results_difference(full_run.inputs["sweep"].models, changed, ("logit", "xgboost"))


def test_each_setting_the_forecasts_keep_has_its_words():
    """A change to one without them would stop the command on an error, with no reason given."""
    assert set(nm._SHARED_SETTINGS) == set(model_lab._PREDICTIONS_META_SETTINGS)


def test_two_values_are_the_same_only_when_everything_in_them_is():
    # Two of them: one compared with itself would be the same whatever the rule for them is
    nan, another = float("nan"), float("nan")
    same = [(1, 1), (nan, another), ("a", "a"), ([1, nan], [1, another]), ({"a": 1}, {"a": 1}),
            (pd.DataFrame({"a": [1.0, nan]}), pd.DataFrame({"a": [1.0, nan]}))]
    for one, two in same:
        assert nm.first_difference(one, two, "it") is None
    for one, two in [(1, 2), (1, 1.0), (nan, 1.0), (True, 1), ([1], (1,)), ([1], [1, 2]),
                     ({"a": 1, "b": 2}, {"b": 2, "a": 1}), ({"a": 1}, {"a": 2}),
                     (pd.DataFrame({"a": [1.0]}), pd.DataFrame({"a": [2.0]})),
                     (pd.DataFrame({"a": [1.0]}), pd.DataFrame({"b": [1.0]})),
                     (pd.DataFrame({"a": [1.0]}), pd.DataFrame({"a": [1.0]}, index=[1])),
                     (pd.DataFrame({"a": [1.0]}), pd.DataFrame({"a": [1]})),
                     (None, 0)]:
        assert nm.first_difference(one, two, "it"), (one, two)


def test_results_that_cannot_be_reproduced_are_refused(folder, monkeypatch):
    """A change to how a model's trades are priced, which the check of the code cannot see."""
    real = config.model_interval_discount
    monkeypatch.setattr(config, "model_interval_discount",
                        lambda p, mid: real(max(p - 0.05, 0.01), mid))
    monkeypatch.setattr(backtester, "model_interval_discount", config.model_interval_discount,
                        raising=False)
    refused = _refusal(folder)
    assert str(refused).startswith("The Logit model's results came out differently than in the "
                                   "saved backtest (")
    assert "That happens when a setting or the code behind them was changed" in str(refused)
    assert refused.fix == nm.FIX_FULL_RUN


@pytest.mark.parametrize("step", ["_forecast_lookups", "_model_yardstick"],
                         ids=["every result", "the comparison with Kalshi's price"])
@pytest.mark.parametrize("when", ["before the training", "after it"])
def test_results_that_fail_just_then_are_not_blamed_on_the_code(folder, monkeypatch, step, when):
    """A file locked for a moment, say: the same command again may be all it takes."""
    checked = _checks(folder)
    if when == "after it":
        _give(monkeypatch, "logit")
        run = nm.train_again(checked)

    def locked(*_args, **_kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(backtester, step, locked)
    with pytest.raises(nm.Refused, match="could not be worked out; the log says why") as refused:
        if when == "after it":
            nm.bring_up_to_date(checked, run)
        else:
            nm.check_same_results(checked.saved, checked.pairs, checked.forecasts, "logit")
    # A new model whose results never come out is not put right by a full backtest either
    assert refused.value.fix == (
        nm.FIX_CAUSE if (step, when) == ("_forecast_lookups", "after it") else nm.FIX_AGAIN)


def test_a_saved_run_without_the_comparison_with_the_price_is_not_refused_for_it(
        folder, full_run, monkeypatch):
    """The full run could not work it out; the update adds it."""
    sweep = full_run.inputs["sweep"]
    _save(folder, {**full_run.inputs, "sweep": replace(sweep, models=replace(
        sweep.models, yardstick=None))})
    checked = _checks(folder)
    _give(monkeypatch, "logit")
    update = nm.bring_up_to_date(checked, nm.train_again(checked))
    assert update.changed == ("logit",)
    assert update.sweep.models.yardstick.forecasts == sweep.models.yardstick.forecasts


def test_the_live_model_s_kind_is_the_one_worked_out_again(full_run):
    models = full_run.inputs["sweep"].models
    def kind(saved_kind, kinds=None):
        finals = tuple(entry for entry in models.final_models
                       if kinds is None or entry[0] in kinds)
        sweep = replace(full_run.inputs["sweep"], models=replace(
            models, saved_model_kind=saved_kind, final_models=finals))
        return nm.kind_to_check(nm.SavedRun({}, {"sweep": sweep}, nm.CodeSince()))
    assert kind("xgboost") == "xgboost"
    # The average needs all four others, and none may be saved
    assert kind(config.MODEL_AVERAGE_KIND) == kind(None) == "logit"
    assert kind(None, ("xgboost",)) == "xgboost"
    with pytest.raises(nm.Refused):
        kind(None, ())


# ── The same page code ────────────────────────────────────────────────────────

@pytest.mark.parametrize("place", [0, -1], ids=["its first", "its last"])
def test_a_changed_file_beside_the_page_is_refused(folder, place):
    page = nm.open_page(folder / config.DASHBOARD_FILENAME)
    number = list(page.block["grid_model"]["logit"][place].values())[place]
    path = dashboard._chunk_file(page.folder, number)
    text = path.read_text("utf-8")
    packed = dashboard._chunk_file_packed(text)
    chunk = nm.unpack(packed)
    chunk["strings"][0] += "x"
    path.write_text(text.replace(packed, dashboard._pack_text(json.dumps(chunk))), "utf-8")
    refused = _refusal(folder)
    assert "other code" in str(refused) and refused.fix == nm.FIX_REBUILD
    path.write_text(text.replace(packed, _damaged(packed)), "utf-8")
    refused = _refusal(folder)
    assert "missing or damaged" in str(refused) and refused.fix == nm.FIX_REBUILD
    path.unlink()
    assert "missing or damaged" in str(_refusal(folder))


def test_a_missing_file_of_any_model_is_refused(folder):
    """Even with nothing to update: the page would show nothing for that choice."""
    page = nm.open_page(folder / config.DASHBOARD_FILENAME)
    path = dashboard._chunk_file(page.folder, page.block["grid_model"]["xgboost"][0]["no"])
    assert path.is_file()
    path.unlink()
    refused = _refusal(folder)
    assert f"({path.name}) is missing" in str(refused) and refused.fix == nm.FIX_REBUILD


@pytest.mark.parametrize("part", ["bar", "script"])
def test_a_page_whose_bar_or_script_changed_since_is_refused(folder, monkeypatch, part):
    if part == "bar":
        real = dashboard._filter_bar_html
        monkeypatch.setattr(dashboard, "_filter_bar_html",
                            lambda *a, **k: real(*a, **k).replace("<div", "<div data-new", 1))
    else:
        monkeypatch.setattr(dashboard, "_FILTER_JS", dashboard._FILTER_JS + "// new")
    refused = _refusal(folder)
    assert "other code" in str(refused) and refused.fix == nm.FIX_REBUILD


def test_a_page_whose_menus_do_not_fit_is_refused(folder):
    block = nm.open_page(folder / config.DASHBOARD_FILENAME).block
    grid = copy.deepcopy(block["grid_model"])
    del grid["logit"][0]["7"]
    _change_block(folder, grid_model=grid)
    assert "do not fit" in str(_refusal(folder))


def test_unpack_reads_what_the_page_packs():
    packed = dashboard._pack_text(json.dumps({"a": [1, None]}))
    assert nm.unpack(packed) == {"a": [1, None]}
    assert gzip.decompress(base64.b64decode(packed)) == b'{"a": [1, null]}'
    for damaged in ("not packed!", _damaged(packed), packed[:-8]):
        with pytest.raises(ValueError):
            nm.unpack(damaged)


# ── Training again, and the new results ───────────────────────────────────────

@pytest.fixture(autouse=True)
def _train_here(monkeypatch):
    """Train in this process, which is quicker; one test below starts the real training process."""
    monkeypatch.setattr(model_lab, "train_in_process", model_lab.train)


def _brought_up_to_date(folder: Path) -> tuple[nm.Checked, nm.Update | None]:
    """Check a folder's saved run, train, and work the new results out."""
    checked = _checks(folder)
    return checked, nm.bring_up_to_date(checked, nm.train_again(checked))


def _bought(models: backtester.ModelResults, kind: str) -> list[tuple]:
    """What a model bought at the page's own size cap, with no rebalancing."""
    return [(trade.ticker_a, trade.ticker_b, trade.n)
            for trade in models.cap_replays[kind, 0.2, "no"].trades]


def _same_but_for_files(old: backtester.ModelResults, new: backtester.ModelResults) -> None:
    """Two sets of results agree on everything but their model files' names and times."""
    def plain(models):
        return replace(models, final_models=tuple(
            (kind, through) for kind, _file, _digest, _at, through in models.final_models),
            trained_at=None)
    assert nm.first_difference(plain(old), plain(new), "models") is None


@pytest.mark.parametrize("kind", ["logit", "random_forest"])
def test_a_retrained_kind_gives_what_a_full_run_gives(full_run, folder, tmp_path, monkeypatch,
                                                      kind):
    _give(monkeypatch, kind)
    checked, update = _brought_up_to_date(folder)
    before = checked.saved.models
    assert update.changed == (kind,)
    # Not vacuous: the new settings buy other pairs
    assert _bought(update.sweep.models, kind) != _bought(before, kind)
    whole = _whole_run(tmp_path / "whole", full_run.live, monkeypatch)
    _same_but_for_files(whole["sweep"].models, update.sweep.models)
    assert backtester.model_results_problems(update.sweep.models) == []
    # Everything outside the models is the saved run's own object
    for field in backtester.BacktestSweep.__dataclass_fields__:
        if field != "models":
            assert getattr(update.sweep, field) is getattr(checked.saved.sweep, field), field


@pytest.fixture(scope="module")
def runs_by_settings(full_run, tmp_path_factory):
    """The small backtest under saved settings of each kind, on one training, each run once when asked for."""
    kept: dict = {}

    def run(name: str) -> dict:
        """The run's inputs."""
        if name not in kept:
            with pytest.MonkeyPatch.context() as patcher:
                fixture.point_at(patcher, full_run.folder)
                kept[name] = fixture.simulate(_saved_settings()[name], full_run.trained, patcher)[0]
        return kept[name]

    return run


@pytest.fixture(scope="module")
def trained_with(tmp_path_factory, _small):
    """Full runs from the start with one kind's other settings, one training for each kind."""
    kept: dict = {}

    def run(kind: str, live) -> dict:
        """The run's inputs, under some saved settings."""
        with pytest.MonkeyPatch.context() as patcher:
            if kind not in kept:
                kept[kind] = tmp_path_factory.mktemp("trained"), None
            folder, trained = kept[kind]
            fixture.point_at(patcher, folder)
            _give(patcher, kind)
            if trained is None:
                kept[kind] = folder, fixture.train(folder)
            return fixture.simulate(live, kept[kind][1], patcher)[0]

    return run


def _checked_run(folder: Path, inputs: dict, parts: dict | None = None) -> nm.Checked:
    """What the starting checks hand over for a run whose page was not built, saved as _save does."""
    _save(folder, inputs, parts)
    saved = nm.load_saved_run(folder / config.BACKTEST_SWEEP_FILENAME)
    forecasts = folder / config.MODELS_DIRNAME / config.MODEL_PREDICTIONS_FILENAME
    return nm.Checked(saved=saved, page=None, pairs=nm.find_pairs(saved), forecasts=forecasts,
                      built_at=model_lab.forecasts_belong_to(forecasts)[1])


@pytest.mark.parametrize("name", [
    "none saved", "one k", "one k, a band", "one k, closing rule", "per-category k", "K by days",
    "a model, all pairs", "a model, my rules"])
def test_saved_settings_of_every_kind_give_what_a_full_run_gives(
        folder, monkeypatch, runs_by_settings, trained_with, name):
    """The saved settings' own column, "My rules" and the two rankings come out as in a full run."""
    checked = _checked_run(folder, runs_by_settings(name))
    # The kind the saved settings trade on, when they trade on one
    kind = checked.saved.models.saved_model_kind or "xgboost"
    nm.check_same_results(checked.saved, checked.pairs, checked.forecasts, kind)
    _give(monkeypatch, kind)
    update = nm.bring_up_to_date(checked, nm.train_again(checked))
    assert update.changed == (kind,)
    whole = trained_with(kind, _saved_settings()[name])["sweep"]
    _same_but_for_files(whole.models, update.sweep.models)
    # The results under "My rules" are there, whenever the saved settings have such rules
    mine = update.sweep.models.rules_replays
    assert isinstance(mine, backtester.ModelRulesReplays) is (
        name not in ("none saved", "a model, all pairs"))
    assert nm.first_difference(whole.ranking_replays, update.sweep.ranking_replays, "it") is None
    assert nm.first_difference(whole.k_by_days, update.sweep.k_by_days, "it") is None
    # Measured, wherever there are pairs enough: a sentence saying why not is always the same
    assert isinstance(update.sweep.k_by_days, backtester.KByDaysResults) is (
        name not in ("none saved", "one k, closing rule"))
    before = checked.saved.sweep.ranking_replays
    if checked.saved.models.saved_model_kind is None:
        # No model in it, so it is the saved run's own
        assert update.sweep.ranking_replays is before
    else:
        assert nm.first_difference(before, update.sweep.ranking_replays, "it") is not None


def test_a_kind_added_since_gives_what_a_full_run_gives(full_run, folder, tmp_path, monkeypatch):
    """The saved run was made before the last kind of model existed."""
    added = config.MODEL_KINDS[-1]
    before = tmp_path / "before"
    before.mkdir()
    with monkeypatch.context() as patcher:
        fixture.without_kind(patcher, added)
        fixture.point_at(patcher, before)
        inputs = fixture.simulate(full_run.live, fixture.train(before), patcher)[0]
    assert added not in {kind for kind, *_ in inputs["sweep"].models.final_models}
    _save(before, inputs, fixture.check_before(kinds=(added,)))
    fixture.point_at(monkeypatch, before)
    saved = nm.load_saved_run(before / config.BACKTEST_SWEEP_FILENAME)
    assert saved.since == nm.CodeSince(kinds=(added,))
    forecasts = config.MODELS_DIR / config.MODEL_PREDICTIONS_FILENAME
    checked = nm.Checked(saved=saved, page=None, pairs=nm.find_pairs(saved), forecasts=forecasts,
                         built_at=model_lab.forecasts_belong_to(forecasts)[1])
    # One that does not train is named with the reason
    with monkeypatch.context() as patcher:
        patcher.setattr(model_lab, "_fit_picked", lambda *_, **__: (_ for _ in ()).throw(
            RuntimeError("no such library")))
        with pytest.raises(nm.Refused, match=f"{config.MODEL_NAMES[added]}.*no such library"):
            nm.train_again(checked)
    update = nm.bring_up_to_date(checked, nm.train_again(checked))
    assert update.changed == (added,)
    # The full run of this module has all four kinds
    _same_but_for_files(full_run.inputs["sweep"].models, update.sweep.models)
    # With the average on, both are new
    monkeypatch.setattr(config, "MODEL_EQUAL_AVERAGE", True)
    update = nm.bring_up_to_date(checked, nm.train_again(checked))
    assert update.changed == (added, config.MODEL_AVERAGE_KIND)
    assert _bought(update.sweep.models, config.MODEL_AVERAGE_KIND)


def test_the_average_as_the_live_model_is_new_whenever_one_of_the_four_is(tmp_path, monkeypatch):
    """Its rankings are worked out again too, though the retrained kind is not the one it names."""
    monkeypatch.setattr(config, "MODEL_EQUAL_AVERAGE", True)
    live = _saved_settings()["the average"]
    before = _whole_run(tmp_path / "before", live, monkeypatch)
    fixture.point_at(monkeypatch, tmp_path / "before")
    checked = _checked_run(tmp_path / "before", before)
    assert checked.saved.models.saved_model_kind == config.MODEL_AVERAGE_KIND
    _give(monkeypatch, "logit")
    update = nm.bring_up_to_date(checked, nm.train_again(checked))
    assert update.changed == ("logit", config.MODEL_AVERAGE_KIND)
    whole = _whole_run(tmp_path / "whole", live, monkeypatch)["sweep"]
    _same_but_for_files(whole.models, update.sweep.models)
    assert nm.first_difference(whole.ranking_replays, update.sweep.ranking_replays, "it") is None
    assert nm.first_difference(checked.saved.sweep.ranking_replays,
                               update.sweep.ranking_replays, "it") is not None


def test_the_rankings_are_left_alone_when_another_kind_is_retrained(
        folder, monkeypatch, runs_by_settings):
    checked = _checked_run(folder, runs_by_settings("a model, all pairs"))
    assert checked.saved.models.saved_model_kind == "xgboost"
    _give(monkeypatch, "logit")
    update = nm.bring_up_to_date(checked, nm.train_again(checked))
    assert update.changed == ("logit",)
    assert update.sweep.ranking_replays is checked.saved.sweep.ranking_replays


def test_an_unchanged_model_that_comes_out_differently_stops_it(folder, monkeypatch):
    """Checked on every unchanged model, not only the one worked out before the training."""
    _give(monkeypatch, "logit")
    checked = _checks(folder)
    run = nm.train_again(checked)
    real = backtester._model_results

    def off_by_one(*args, **kwargs):
        """The results, with one contract too many in one trade of an unchanged model."""
        results = real(*args, **kwargs)
        trade = results.cap_replays["neural_network", 0.1, "7"].trades[-1]
        object.__setattr__(trade, "n", trade.n + 1)
        return results

    monkeypatch.setattr(backtester, "_model_results", off_by_one)
    with pytest.raises(nm.Refused, match="did not change came out differently"):
        nm.bring_up_to_date(checked, run)


@pytest.mark.parametrize("other, untrained", [
    ({"logit": {"C": 50.0, "max_iter": 300}}, None),
    ({"neural_network": fixture.OTHER_PARAMS["neural_network"]}, None),
    # The replay fails then, for want of its forecasts, and that must not be given as the reason
    ({"neural_network": fixture.OTHER_PARAMS["neural_network"]}, "neural_network")],
    ids=["the same model", "an unchanged model", "a model it could not train"])
def test_another_training_during_the_replay_stops_it(folder, monkeypatch, other, untrained):
    """Its forecasts must never be published under the names of the models trained here."""
    real = model_lab._fit_picked

    def fit(kind, *args, **kwargs):
        """Train a model, unless it is the one the other training cannot."""
        if kind == untrained:
            raise RuntimeError("no library")
        return real(kind, *args, **kwargs)

    _give(monkeypatch, "logit")
    checked = _checks(folder)
    run = nm.train_again(checked)
    with monkeypatch.context() as patcher:
        # python3 -m kalshi_betting.model_lab, after its settings were changed once more
        patcher.setattr(config, "MODEL_PARAMS", {**config.MODEL_PARAMS, **other})
        patcher.setattr(model_lab, "_fit_picked", fit)
        model_lab.train(config.PAIR_DATA_FILE, config.MODELS_DIR,
                        log_file=config.MODEL_LAB_LOG_FILE)
    with pytest.raises(nm.Refused, match="trained again") as refused:
        nm.bring_up_to_date(checked, run)
    assert refused.value.fix == nm.FIX_WAIT


def test_the_real_training_process_is_the_one_used(folder, monkeypatch):
    monkeypatch.undo()
    with pytest.MonkeyPatch.context() as patcher:
        fixture.point_at(patcher, folder)
        _give(patcher, "logit")
        _checked, update = _brought_up_to_date(folder)
    assert update.changed == ("logit",)


# ── What stops it after training ──────────────────────────────────────────────

def _refused_after_training(folder: Path) -> nm.Refused:
    """Check a folder and train, which must refuse."""
    checked = _checks(folder)
    with pytest.raises(nm.Refused) as refused:
        nm.train_again(checked)
    return refused.value


def test_a_training_that_fails_is_told_with_its_reason(folder, monkeypatch):
    monkeypatch.setattr(model_lab, "train_in_process", lambda *a, **k: "the training failed: disk.")
    assert str(_refused_after_training(folder)).endswith("the training failed: disk.")


@pytest.mark.parametrize("damaged", [True, False], ids=["a damaged database", "a whole one"])
@pytest.mark.parametrize("every", [True, False], ids=["the whole training", "one model"])
def test_a_pair_database_only_the_training_finds_damaged_asks_for_a_full_run(
        folder, full_run, monkeypatch, damaged, every):
    """It makes a new database; no other way of failing to train is put right by it."""
    checked = _checked_run(folder, full_run.inputs)
    if damaged:
        path = config.PAIR_DATA_FILE
        whole = bytearray(path.read_bytes())
        # One page in the middle; the first pages, which say what the file holds, stay as they are
        page = len(whole) // 4096 // 2 * 4096
        whole[page:page + 4096] = bytes(4096)
        path.write_bytes(bytes(whole))
    why = "it failed (DatabaseError: database disk image is malformed)"
    run = why if every else replace(full_run.trained, not_trained={"neural_network": f"{why}."},
                                    final_models=full_run.trained.final_models[:-1])
    monkeypatch.setattr(model_lab, "train_in_process", lambda *a, **k: run)
    with pytest.raises(nm.Refused) as refused:
        nm.train_again(checked)
    assert why in str(refused.value)
    assert ("The pair database is damaged." in str(refused.value)) == damaged
    assert refused.value.fix == (nm.FIX_FULL_RUN if damaged else nm.FIX_CAUSE)


def test_a_model_that_no_longer_trains_is_named_with_its_reason(folder, monkeypatch):
    real = model_lab._fit_picked

    def fit(kind, *args, **kwargs):
        """Fail for one kind."""
        if kind == "xgboost":
            raise RuntimeError("no such setting")
        return real(kind, *args, **kwargs)

    _give(monkeypatch, "xgboost")
    monkeypatch.setattr(model_lab, "_fit_picked", fit)
    refused = _refused_after_training(folder)
    assert "XGBoost" in str(refused) and "no such setting" in str(refused)
    assert ".." not in str(refused)


def test_a_model_the_saved_run_did_not_train_either_may_stay_untrained(folder, full_run,
                                                                      monkeypatch):
    checked = _checks(folder)
    run = model_lab.train(config.PAIR_DATA_FILE, config.MODELS_DIR,
                          log_file=config.MODEL_LAB_LOG_FILE)
    fewer = replace(run, final_models=run.final_models[:-1],
                    not_trained={"neural_network": "Neural network was not trained: no library"})
    monkeypatch.setattr(model_lab, "train_in_process", lambda *a, **k: fewer)
    with pytest.raises(nm.Refused, match="no library"):
        nm.train_again(checked)
    models = replace(checked.saved.models, not_trained={"neural_network": "no library"})
    inputs = {**checked.saved.inputs, "sweep": replace(checked.saved.sweep, models=models)}
    without = replace(checked, saved=replace(checked.saved, inputs=inputs))
    assert nm.train_again(without) is fewer


def test_a_database_built_again_while_training_is_refused(folder, monkeypatch):
    real = model_lab.train

    def train(*args, **kwargs):
        """Train, and find the database built again at the end."""
        run = real(*args, **kwargs)
        _edit(config.PAIR_DATA_FILE, "UPDATE meta SET value = '2026-12-01T00:00:00Z' "
                                     "WHERE key = 'built_at'")
        return run

    monkeypatch.setattr(model_lab, "train_in_process", train)
    refused = _refused_after_training(folder)
    assert "built again" in str(refused) and refused.fix == nm.FIX_FULL_RUN


@pytest.mark.parametrize("part, other", [
    ("data_through", lambda day: date(2026, 11, 21)),
    ("first_month", lambda day: day.replace(month=day.month + 1)),
    ("tested_months", lambda months: months[:-1])])
def test_a_training_on_other_days_is_refused(folder, full_run, monkeypatch, part, other):
    """Each alone is enough: a new day of data, another first month, or one month fewer."""
    checked, run = _checked_run(folder, full_run.inputs), full_run.trained
    here = replace(run, predictions_file=checked.forecasts)
    monkeypatch.setattr(model_lab, "train_in_process", lambda *a, **k: here)
    assert nm.train_again(checked) is here
    changed = replace(here, **{part: other(getattr(run, part))})
    assert getattr(changed, part) != getattr(run, part)
    monkeypatch.setattr(model_lab, "train_in_process", lambda *a, **k: changed)
    with pytest.raises(nm.Refused, match="other months"):
        nm.train_again(checked)


@pytest.mark.parametrize("changes, trained", [
    ({"MODEL_SIZED_PARAMS": {**config.MODEL_SIZED_PARAMS, "logit": {"C": 9.0, "max_iter": 9}},
      "MODEL_CALIBRATION_FOLDS": 7, "MODEL_LAST_STEP_PULL": 9.0,
      "MODEL_RESHAPE_LEAST_HOURS": 9.0}, None),
    ({"installed_model_libraries": lambda: {"python": "3", "scikit-learn": "99"}},
     "Logit, Random forest, XGBoost and Neural network")],
    ids=["numbers of switches that are off", "an upgraded library"])
def test_what_counts_as_a_change(folder, full_run, monkeypatch, caplog, changes, trained):
    checked = _checked_run(folder, full_run.inputs)
    for name, value in changes.items():
        monkeypatch.setattr(config, name, value)
    caplog.set_level("INFO")
    run = nm.train_again(checked)
    if trained is None:
        assert nm.bring_up_to_date(checked, run) is None
    else:
        # Which models are new is known before any is replayed, and the log names them
        monkeypatch.setattr(nm, "results_for", lambda *_: None)
        with pytest.raises(nm.Refused, match="could not be worked out"):
            nm.bring_up_to_date(checked, run)
        assert f"(new: {trained})" in caplog.text


def test_a_kind_s_settings_for_a_switch_count_while_it_is_on(folder, full_run, monkeypatch,
                                                             caplog):
    """While a change to training is on, a new setting of one kind's for it trains that kind again."""
    small = {kind: {**params, "n_estimators": 8} if "n_estimators" in params else params
             for kind, params in config.MODEL_SIZED_PARAMS.items()}
    monkeypatch.setattr(config, "MODEL_SIZED_PARAMS", small)
    monkeypatch.setattr(config, "MODEL_SIZED_TO_EVENTS", True)
    first = model_lab.train(config.PAIR_DATA_FILE, config.MODELS_DIR,
                            log_file=config.MODEL_LAB_LOG_FILE)
    sweep = full_run.inputs["sweep"]
    checked = _checked_run(folder, {**full_run.inputs, "sweep": replace(sweep, models=replace(
        sweep.models, final_models=first.final_models))})
    monkeypatch.setattr(config, "MODEL_SIZED_PARAMS", {**small, "logit": {"C": 9.0, "max_iter": 9}})
    monkeypatch.setattr(nm, "results_for", lambda *_: None)
    caplog.set_level("INFO")
    with pytest.raises(nm.Refused, match="could not be worked out"):
        nm.bring_up_to_date(checked, nm.train_again(checked))
    assert "(new: Logit)" in caplog.text


def test_results_that_cannot_be_worked_out_are_refused(folder, full_run, monkeypatch):
    """The one model looked at first, the new results, and the comparison of the two rankings."""
    checked = _checked_run(folder, full_run.inputs)
    models = replace(checked.saved.models, saved_model_kind="logit")
    inputs = {**checked.saved.inputs, "sweep": replace(checked.saved.sweep, models=models)}
    checked = replace(checked, saved=replace(checked.saved, inputs=inputs))
    (kind, _file, *rest), *others = full_run.trained.final_models
    assert kind == "logit" and checked.saved.sweep.ranking_replays is not None
    # As a training that made one new model leaves its forecasts file
    forecasts = folder / "newer.sqlite"
    shutil.copyfile(checked.forecasts, forecasts)
    _edit(forecasts, "UPDATE finals SET file = 'another file' WHERE kind = 'logit'")
    run = replace(full_run.trained, final_models=((kind, "another file", *rest), *others),
                  predictions_file=forecasts)
    monkeypatch.setattr(nm, "results_for", lambda *_: None)
    with pytest.raises(nm.Refused, match="could not be worked out"):
        nm.check_same_results(checked.saved, checked.pairs, checked.forecasts, "logit")
    with pytest.raises(nm.Refused, match="new results could not be worked out"):
        nm.bring_up_to_date(checked, run)
    monkeypatch.setattr(nm, "results_for", lambda *_: models)
    monkeypatch.setattr(nm.Pairs, "of_the_live_model", [])
    # It never raises: it says in a sentence why there is none, for the page to show
    why = "the logit model's forecasts could not be read (database is locked)"
    monkeypatch.setattr(backtester, "_ranking_replays", lambda *_, **__: why)
    with pytest.raises(nm.Refused, match="comparison of the two rankings"):
        nm.bring_up_to_date(checked, run)
    # A saved run that had none either has nothing to lose
    without = {**inputs, "sweep": replace(inputs["sweep"], ranking_replays="there was none")}
    checked = replace(checked, saved=replace(checked.saved, inputs=without))
    assert nm.bring_up_to_date(checked, run).sweep.ranking_replays == why


def test_kinds_are_named_in_a_sentence():
    assert backtest.join_names(["Logit"]) == "Logit"
    assert backtest.join_names(["Logit", "XGBoost"]) == "Logit and XGBoost"
    assert backtest.join_names(["Logit", "XGBoost", "Neural network"]) == (
        "Logit, XGBoost and Neural network")


# ── A run that trained the single-contract models too ─────────────────────────

_SINGLES = tuple(config.MODEL_CONTRACT_BASE)
# All eight kinds of model, with settings to pick from for the two logits. The fewest
# contracts to learn from is one the first tested month has
_ALL_EIGHT = {
    "MODEL_CONTRACT_KINDS": _SINGLES, "MODEL_PRICE_START": True,
    "MODEL_CALIBRATION": "all_events", "MODEL_MIN_TRAIN_CONTRACTS": 60,
    "MODEL_MIN_VALIDATION_EVENTS": 3, "MODEL_TUNING_FOLDS": 2,
    "MODEL_TEST_SAMPLE_CONTRACT_ROWS": 400,
    "MODEL_TUNING_GRIDS": {**fixture.SMALL["MODEL_TUNING_GRIDS"], "logit": {"C": (0.01, 1.0)}}}


def _with(models: backtester.ModelResults, table: str, key, **changes) -> backtester.ModelResults:
    """Results with some fields of one entry of one of their tables changed."""
    entries = getattr(models, table)
    return replace(models, **{table: {**entries, key: replace(entries[key], **changes)}})


def _figure(table: str, key, name: str, column: str = "Logit (single)"):
    """A change to one of an entry's figures: a single-contract model's own, or the entry's count."""
    def change(models: backtester.ModelResults) -> backtester.ModelResults:
        """The results with it changed."""
        was = getattr(getattr(models, table)[key], name)
        # Neither a share nor a count of anything here is 2
        return _with(models, table, key, **{name: {**was, column: 2.0} if isinstance(was, dict)
                                            else 2})
    return change


def _contract_score(column: str):
    """A change to one of a column's scores in a view's table of single contracts."""
    def change(models: backtester.ModelResults) -> backtester.ModelResults:
        """The results with it changed."""
        key = (fixture.START, "all")
        metrics = models.contract_views[key].metrics
        return _with(models, "contract_views", key, metrics={
            **metrics, "log_loss": {**metrics["log_loss"], column: (2.0, 2.0, 2.0)}})
    return change


def _no_picks(kind: str):
    """A change that loses what was picked for a kind's models."""
    return lambda models: replace(models, picked={**models.picked, kind: ()})


class TestSingleContractKinds:
    """The same steps for a run that also trained the four models of single contracts: the first
    check passes whichever sort of model it works out again, what the saved run holds of them is
    compared when that is one of them, and they can be added to a run that has none."""

    @pytest.fixture(scope="class", autouse=True)
    def _all_eight(self, _small):
        """The settings above, for every test of the class."""
        with pytest.MonkeyPatch.context() as patcher:
            for name, value in _ALL_EIGHT.items():
                patcher.setattr(config, name, value)
            yield

    @pytest.fixture(scope="class")
    def full_run(self, tmp_path_factory, _all_eight):
        """One small full backtest with all eight kinds, and all its files, for folder to copy."""
        return fixture.made_run(tmp_path_factory.mktemp("all_eight"), _write_single_contracts)

    def test_the_saved_file_gives_every_result_back(self, full_run, folder):
        models = full_run.inputs["sweep"].models
        assert [kind for kind, *_ in models.final_models] == [*config.MODEL_KINDS, *_SINGLES]
        assert backtester.model_results_problems(models) == []
        assert models.contract_views.keys() == models.views.keys()
        read = nm.load_saved_run(folder / config.BACKTEST_SWEEP_FILENAME).models
        assert read is not models and nm.first_difference(models, read, "models") is None

    @pytest.mark.parametrize("kind", ["logit", "contract_logit"])
    def test_the_first_check_passes_for_either_sort_of_model(self, full_run, folder, monkeypatch,
                                                             kind):
        picked = full_run.inputs["sweep"].models.picked
        # Else what was picked would be compared only where nothing was
        assert all(any(pick.settings for pick in picked[one])
                   for one in ("logit", "contract_logit"))
        real, read = model_lab.run_from_file, []

        def reading(forecasts, kinds, **given):
            """Read the saved training run back, and keep which kinds of it were asked for."""
            read.append(kinds)
            return real(forecasts, kinds, **given)

        monkeypatch.setattr(model_lab, "run_from_file", reading)
        monkeypatch.setattr(nm, "kind_to_check", lambda _saved: kind)
        assert _checks(folder).saved.since == nm.CodeSince()
        assert read == [(kind,)]

    @pytest.mark.parametrize("change, found_for", [
        *((_figure("views", (fixture.START, "all"), name), ("contract_logit",))
          for name in ("at_cap", "cap_size", "cap_stake")),
        *((_figure(table, key, name), ("contract_logit",))
          for table, key in (("month_scores", fixture.START), ("band_scores", 1))
          for name in ("at_cap", "cap_size")),
        *((_figure("contract_views", (fixture.START, "all"), name), _SINGLES)
          for name in ("rows", "contracts", "events", "share_yes")),
        (_contract_score("Logit (single)"), ("contract_logit",)),
        (_contract_score("Kalshi's price"), _SINGLES),
        (_no_picks("logit"), ("logit",)), (_no_picks("contract_logit"), ("contract_logit",))],
        ids=["a view's hours at the most", "the stake there", "its share of all stakes",
             "a month's hours at the most", "the stake there in a month",
             "a band's hours at the most", "the stake there in a band", "contract hours",
             "contracts", "their events", "the share that settled YES", "a score of a contract",
             "the price's score of a contract", "a pair model's picks",
             "a single-contract model's picks"])
    def test_one_changed_figure_is_found_for_the_models_it_is_about(self, full_run, change,
                                                                    found_for):
        models = full_run.inputs["sweep"].models
        changed = change(models)
        assert tuple(kind for kind, *_ in models.final_models
                     if nm.results_difference(models, changed, (kind,))) == found_for

    def test_another_number_of_contract_hours_is_put_down_to_its_setting(self, full_run):
        models = full_run.inputs["sweep"].models
        changed = _figure("contract_views", (fixture.START, "all"), "rows")(models)
        where = nm.results_difference(models, changed, ("contract_logit",))
        assert str(nm._not_the_saved_results(where, "They differ.")).startswith(
            "How many contract hours the single-contract scores count came out differently than in "
            "the saved backtest. That happens when MODEL_TEST_SAMPLE_CONTRACT_ROWS was changed")

    @pytest.mark.parametrize("name, value", [
        ("MODEL_ROW_WEIGHTS", "pair_planned"), ("MODEL_SIZED_TO_EVENTS", True)])
    def test_a_setting_they_do_not_train_under_is_refused_before_any_training(
            self, folder, monkeypatch, name, value):
        monkeypatch.setattr(config, name, value)
        # These are the checks that come before any training
        refused = _refusal(folder)
        assert name in str(refused) and "Logit (single)" in str(refused)
        assert refused.fix == nm.FIX_FULL_RUN

    def test_the_four_added_since_give_what_a_full_run_gives(self, full_run, folder, monkeypatch):
        """The saved run was made before any of them existed."""
        with monkeypatch.context() as patcher:
            for kind in _SINGLES:
                fixture.without_kind(patcher, kind)
            # The pair models are the ones trained already
            trained = model_lab.train(config.PAIR_DATA_FILE, config.MODELS_DIR,
                                      log_file=config.MODEL_LAB_LOG_FILE)
            inputs = fixture.simulate(full_run.live, trained, patcher)[0]
        before = inputs["sweep"].models
        assert [kind for kind, *_ in before.final_models] == list(config.MODEL_KINDS)
        assert not set(_SINGLES) & set(before.not_trained) and before.contract_views == {}
        checked = _checked_run(folder, inputs, fixture.check_before(kinds=_SINGLES))
        assert checked.saved.since == nm.CodeSince(kinds=_SINGLES)
        update = nm.bring_up_to_date(checked, nm.train_again(checked))
        assert update.changed == _SINGLES
        _same_but_for_files(full_run.inputs["sweep"].models, update.sweep.models)

    def test_a_contract_s_hour_with_other_numbers_is_noticed(self, folder):
        """The pair database went bad there, so a model that learned from it is no changed one."""
        ours = folder / config.MODELS_DIRNAME / config.MODEL_PREDICTIONS_FILENAME
        newer = folder / "newer.sqlite"
        shutil.copyfile(ours, newer)
        first, last = ("WHERE (ticker, ts) = (SELECT ticker, ts FROM contract_test_rows "
                       f"ORDER BY ticker {way}, ts {way} LIMIT 1)" for way in ("ASC", "DESC"))
        # An hour only one of the two files has is no difference
        _edit(newer, f"DELETE FROM contract_test_rows {first}")
        assert not model_lab.same_hours_differ(ours, newer)
        _edit(newer, f"UPDATE contract_test_rows SET row_digest = 'other' {last}")
        assert model_lab.same_hours_differ(ours, newer)
        with pytest.raises(nm.Refused, match="holds other numbers") as refused:
            nm.check_same_numbers(ours, newer)
        assert refused.value.pair_data

    def test_the_page_s_model_menu_offers_them(self, full_run):
        kinds = (*config.MODEL_KINDS, *_SINGLES)
        page = nm.open_page(full_run.folder / config.DASHBOARD_FILENAME)
        assert tuple(page.block["grid_model"]) == kinds
        menu = re.search(r'<select id="flt-model" [^>]*title="[^"]*">(.*?)</select>', page.text)
        assert re.findall('<option value="([^"]+)"[^>]*>([^<]+)</option>', menu.group(1)) == [
            (kind, config.MODEL_NAMES[kind]) for kind in kinds]
