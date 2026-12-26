"""
File: test_new_models.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Tests for kalshi_betting/new_models.py, which brings the last full
    backtest up to date after only the forecasting models changed.

Dependencies:
    Imports kalshi_betting.new_models and the modules it uses, and
    tests/new_models_fixture.py (one small full backtest, with all its files).

Notes:
    The small full backtest is run once for the module; each test works on a
    copy of its folder. No test makes a request.
"""
import ast
import base64
import copy
import gzip
import json
import pickle
import shutil
import sqlite3
from dataclasses import replace
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from kalshi_betting import backtest, backtester, config, dashboard, model_lab
from kalshi_betting import new_models as nm
from kalshi_betting.treasury import SOURCE_UNAVAILABLE
from tests import new_models_fixture as fixture
from tests.conftest import apply_pre_toggle_defaults, make_k_by_days, make_k_table, make_model_pin

_HERE = Path(backtest.__file__).parent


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
    folder = tmp_path_factory.mktemp("full_run")
    live = replace(config.live_settings(), tier_floors=False, origin="saved for the test")
    with pytest.MonkeyPatch.context() as patcher:
        fixture.point_at(patcher, folder)
        trained = fixture.train(folder)
        inputs, handed = fixture.simulate(live, trained, patcher)
        fixture.publish(folder, inputs)
    # The models buy, and each buys something else, so a mix-up would show
    bought = {kind: [trade.ticker_a for trade in point.trades]
              for (kind, cap, choice), point in inputs["sweep"].models.cap_replays.items()
              if (cap, choice) == (0.2, "no")}
    assert all(bought.values()) and len(set(map(tuple, bought.values()))) == len(bought) == 4
    return SimpleNamespace(folder=folder, inputs=inputs, live=live, trained=trained,
                           handed=handed)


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
        folder / config.BACKTEST_SWEEP_FILENAME, folder / config.DASHBOARD_FILENAME,
        folder / config.PAIR_DATA_FILENAME,
        [folder / config.MODELS_DIRNAME / config.MODEL_PREDICTIONS_FILENAME])


def _refusal(folder: Path) -> nm.Refused:
    """Run the starting checks, which must refuse, and return the refusal."""
    before = _files(folder)
    with pytest.raises(nm.Refused) as refused:
        _checks(folder)
    assert _files(folder) == before
    return refused.value


def _files(folder: Path) -> dict[str, bytes]:
    """Every file of a folder, by its path in it."""
    return {str(path.relative_to(folder)): path.read_bytes()
            for path in sorted(folder.rglob("*")) if path.is_file()}


def _save(folder: Path, inputs: dict, parts: dict | None = None) -> None:
    """Write a saved run again, as a full run saves it, with other inputs or another check."""
    assert backtest._save_dashboard_inputs(
        folder / config.BACKTEST_SWEEP_FILENAME, inputs,
        parts or dict(backtest._loaded_simulator_fingerprint()))


def _change_block(folder: Path, **changes) -> None:
    """Change values of the page's data block."""
    path = folder / config.DASHBOARD_FILENAME
    text = path.read_text("utf-8")
    packed = nm._between(text, nm._BLOCK_HEAD, nm._BLOCK_TAIL)
    block = {**nm.unpack(packed), **changes}
    path.write_text(text.replace(packed, dashboard._pack_text(json.dumps(block))), "utf-8")


# ── The checks pass on a run nothing changed since ────────────────────────────

def test_a_run_nothing_changed_since_passes_every_check(full_run, folder):
    before = _files(folder)
    checked = _checks(folder)
    assert checked.saved.since == nm.CodeSince()
    assert checked.saved.kinds == config.MODEL_KINDS
    assert [rate for _, rate in checked.page.risk_free.auctions] == [0.04, 0.035]
    # Reading and working the results out again changed no file
    assert _files(folder) == before


# ── The simulator's code ──────────────────────────────────────────────────────

def _config_source() -> str:
    """config.py's text."""
    return (_HERE / "config.py").read_text("utf-8")


@pytest.fixture(scope="module")
def names_read() -> set[str]:
    """The names the simulator reads from config.py."""
    return set().union(*(backtest._config_names_read(ast.parse((_HERE / f"{name}.py")
                                                               .read_text("utf-8")))
                         for name in backtest._SIMULATOR_MODULES))


def _check_of(source: str, read: set[str]) -> str:
    """The check of a text of config.py."""
    return backtest._config_fingerprint(ast.parse(source), read)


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
    """config.py's text with a made-up kind of model added."""
    for old, new in (
            ('MODEL_KINDS: tuple[str, ...] = (', f'MODEL_KINDS: tuple[str, ...] = ("{kind}", '),
            ('MODEL_NAMES: dict[str, str] = {\n',
             f'MODEL_NAMES: dict[str, str] = {{\n    "{kind}": "Made up",\n')):
        assert source.count(old) == 1
        source = source.replace(old, new)
    return source


@pytest.mark.parametrize("kinds, switches", [
    ((), ("made_up",)), ((), ("made_up", "another")), (("made_up_kind",), ()),
    (("made_up_kind",), ("made_up",))],
    ids=["a switch", "two switches", "a kind", "a kind and a switch"])
def test_added_names_are_recognised(names_read, kinds, switches):
    """Without the names added since, the check is the one from before, so the saved run stands."""
    before = _config_source()
    after = _with_switches(before, *switches)
    for kind in kinds:
        after = _with_kind(after, kind)
    saved = _check_of(before, names_read)
    assert _check_of(after, names_read) != saved
    found = nm.names_added(after, names_read, saved, kinds,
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
    ("PRICE_EPSILON                 = ", "PRICE_EPSILON                 = 2 * ")],
    ids=["wording", "a removed name", "seed", "settle days", "row cap", "bins", "importance",
         "bounds", "price tolerance"])
def test_any_other_change_to_the_settings_is_not_taken_for_an_added_name(names_read, change):
    before = _config_source()
    old, new = change
    assert before.count("\n" + old) + before.count("    " + old) >= 1, old
    after = _with_switches(before.replace(old, new, 1), "made_up")
    ast.parse(after)
    assert nm.names_added(after, names_read, _check_of(before, names_read), (),
                          ("made_up", "reshaped_inputs")) is None


def test_a_changed_simulator_file_is_refused(folder, full_run):
    parts = dict(backtest._loaded_simulator_fingerprint())
    _save(folder, full_run.inputs, {**parts, "strategy": "0" * 64, "config": "0" * 64})
    refused = _refusal(folder)
    assert "strategy.py, config.py" in str(refused) and "Python" in str(refused)
    assert refused.fix == nm.FIX_FULL_RUN


def test_a_changed_config_that_no_added_name_explains_is_refused(folder, full_run):
    parts = dict(backtest._loaded_simulator_fingerprint())
    _save(folder, full_run.inputs, {**parts, "config": "0" * 64})
    refused = _refusal(folder)
    assert "config.py" in str(refused) and refused.fix == nm.FIX_FULL_RUN


def test_a_switch_added_since_the_saved_run_still_passes(folder, full_run, names_read):
    """The real case: the saved run's code did not have the last change to training yet."""
    last = list(config.MODEL_CHANGES)[-1]
    tree = nm._without_names(ast.parse(_config_source()), (), (last,))
    parts = dict(backtest._loaded_simulator_fingerprint())
    then = {**parts, "config": backtest._config_fingerprint(tree, names_read)}
    assert then != parts
    _save(folder, full_run.inputs, then)
    assert _checks(folder).saved.since == nm.CodeSince(changes=(last,))


def test_a_switch_that_was_on_in_the_saved_run_is_never_taken_out(monkeypatch, names_read):
    tried = []
    monkeypatch.setattr(nm, "names_added", lambda *given: tried.append(given[4]))
    parts = {**dict(backtest._loaded_simulator_fingerprint()), "config": "0" * 64}
    with pytest.raises(nm.Refused):
        nm.code_added_since(parts, config.MODEL_KINDS, ("price_start",))
    assert tried == [[name for name in config.MODEL_CHANGES if name != "price_start"]]


# ── The saved run ─────────────────────────────────────────────────────────────

def test_with_no_saved_run_it_asks_for_a_full_one(folder):
    (folder / config.BACKTEST_SWEEP_FILENAME).unlink()
    refused = _refusal(folder)
    assert "no saved backtest" in str(refused) and refused.fix == nm.FIX_FULL_RUN


def test_a_damaged_saved_run_is_refused(folder):
    path = folder / config.BACKTEST_SWEEP_FILENAME
    path.write_bytes(path.read_bytes()[:-2_000])
    assert "cannot be used" in str(_refusal(folder))


@pytest.mark.parametrize("without", ["models", "trades"])
def test_a_saved_run_without_model_results_is_refused(folder, full_run, without):
    sweep = full_run.inputs["sweep"]
    models = None if without == "models" else replace(sweep.models, cap_replays=None)
    _save(folder, {**full_run.inputs, "sweep": replace(sweep, models=models)})
    refused = _refusal(folder)
    assert "no results for the models" in str(refused) and refused.fix == nm.FIX_FULL_RUN


def test_a_kind_removed_since_is_refused(folder, monkeypatch):
    monkeypatch.setattr(model_lab, "kinds_asked_for",
                        lambda *a: ("logit", "random_forest", "xgboost"))
    refused = _refusal(folder)
    assert "Neural network" in str(refused) and refused.fix == nm.FIX_FULL_RUN


def test_the_average_switched_off_since_is_refused(folder, full_run):
    sweep = full_run.inputs["sweep"]
    first = sweep.models.final_models[0]
    _save(folder, {**full_run.inputs, "sweep": replace(sweep, models=replace(
        sweep.models, final_models=(*sweep.models.final_models,
                                    (config.MODEL_AVERAGE_KIND, *first[1:]))))})
    refused = _refusal(folder)
    assert "Equal average" in str(refused) and refused.fix == nm.FIX_FULL_RUN


# ── The page ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("damage, says, fix", [
    (lambda page: page.unlink(), "cannot be read", nm.FIX_REBUILD),
    (lambda page: page.write_text("<html></html>"), "no working filter bar", nm.FIX_REBUILD),
    (lambda page: page.write_text(page.read_text("utf-8").replace(nm._BLOCK_HEAD,
                                                                  nm._BLOCK_HEAD + "!"), "utf-8"),
     "no working filter bar", nm.FIX_REBUILD),
    (lambda page: shutil.rmtree(page.with_name(config.DASHBOARD_FILES_DIRNAME)),
     "folder of files is missing", nm.FIX_REBUILD)],
    ids=["missing", "another page", "damaged", "folder gone"])
def test_a_page_nothing_can_be_added_to_is_refused(folder, damage, says, fix):
    damage(folder / config.DASHBOARD_FILENAME)
    refused = _refusal(folder)
    assert says in str(refused) and refused.fix == fix


@pytest.mark.parametrize("changes, says, fix", [
    ({"sidecar_dir": None}, "inside itself", nm.FIX_REBUILD),
    ({"model_offer": False, "model_why": "rates"}, "models' menus", nm.FIX_FULL_RUN),
    ({"model_offer": False, "model_why": "not_run"}, "models' menus", nm.FIX_FULL_RUN),
    ({"model_offer": False, "model_why": "unavailable"}, "models' menus", nm.FIX_REBUILD)],
    ids=["keeps everything inside", "its reason", "no models run", "could not be built"])
def test_a_page_without_files_or_model_menus_is_refused(folder, changes, says, fix):
    _change_block(folder, **changes)
    refused = _refusal(folder)
    assert says in str(refused) and refused.fix == fix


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


def test_a_page_with_fewer_size_caps_than_the_run_is_its_page(full_run):
    """A cap that could not be simulated is left off the page's menu; the rest still match."""
    page = nm.open_page(full_run.folder / config.DASHBOARD_FILENAME)
    saved = nm.SavedRun(header={}, inputs=full_run.inputs, since=nm.CodeSince())
    band, k, cap = page.block["primary"]
    assert cap == len(page.block["caps"]) - 1 > 0
    fewer = {**page.block, "caps": page.block["caps"][1:], "primary": [band, k, cap - 1]}
    nm.check_page_is_the_runs(saved, replace(page, block=fewer))
    # What it packs then has the page's caps alone
    packer = nm.page_packer(saved, replace(page, block=fewer))
    assert packer.source.caps == (0.2,)


def test_the_t_bill_rates_come_from_the_page(full_run):
    block = nm.open_page(full_run.folder / config.DASHBOARD_FILENAME).block
    rates = nm._page_rates(block)
    days = [date.fromisoformat(day) for day in block["dates"]]
    change = days.index(date(2026, 6, 1))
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


def test_forecasts_of_another_training_are_refused(folder):
    _edit(folder / config.MODELS_DIRNAME / config.MODEL_PREDICTIONS_FILENAME,
          "UPDATE finals SET digest = 'other' WHERE kind = 'logit'")
    refused = _refusal(folder)
    assert "forecasts" in str(refused) and refused.fix == nm.FIX_FULL_RUN


def test_missing_forecasts_are_refused(folder):
    (folder / config.MODELS_DIRNAME / config.MODEL_PREDICTIONS_FILENAME).unlink()
    assert "forecasts" in str(_refusal(folder))


def test_the_saved_run_s_forecasts_are_found_under_either_name(folder):
    """Training replaces the forecasts file; the saved run's then stay under a second name."""
    ours = folder / config.MODELS_DIRNAME / config.MODEL_PREDICTIONS_FILENAME
    second = ours.with_name("second")
    shutil.copyfile(ours, second)
    _edit(ours, "UPDATE finals SET digest = 'newer' WHERE kind = 'logit'")
    saved = nm.load_saved_run(folder / config.BACKTEST_SWEEP_FILENAME)
    assert nm.forecasts_of(saved, [ours, second], config.PAIR_DATA_FILE) == second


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


# ── The pairs and the settings ────────────────────────────────────────────────

def _saved_settings() -> dict[str, config.LiveSettings | None]:
    """The saved live settings of each kind a full backtest can start with."""
    base = replace(config.live_settings(), origin="saved for the test")
    model = {**config.MODEL_FIXED_TOGGLES, "model": make_model_pin("xgboost")}
    rules = {**config.model_fixed_toggles("my_rules"), "model": make_model_pin("logit"),
             "model_rules": "my_rules", "spread_band": (0.1, 1.0)}
    return {
        "none saved": None,
        "one k": base,
        "one k, a band": replace(base, spread_band=(0.1, 1.0), tier_floors=False),
        "one k, closing rule": replace(base, buy_min_days_to_close=3),
        "per-category k": replace(base, **config.CATEGORY_K_FIXED_TOGGLES,
                                  category_k=make_k_table(categories=("Crypto", "Politics"))),
        "K by days": replace(base, k_by_days=make_k_by_days(),
                             pair_choice=config.PAIR_CHOICE_EXPECTED),
        "a model, all pairs": replace(base, **model),
        "a model, my rules": replace(base, **rules),
        "the average": replace(base, **{**model,
                                        "model": make_model_pin(config.MODEL_AVERAGE_KIND)}),
    }


@pytest.mark.parametrize("options", [
    {}, {"close_sweep": False}, {"rebalance_sweep": False, "move_sweep": False,
                                 "maturity_sweep": False}, {"category_k_sweep": False},
    {"buy_min_days_to_close": 3}],
    ids=["every family", "no closing sweep", "no rebalance sweep", "no per-category k sweep",
         "a closing rule of its own"])
def test_the_pairs_and_settings_are_the_ones_the_full_run_used(full_run, monkeypatch, options):
    """For settings of every kind, everything handed to the models' own function is what the full run handed it."""
    handed_again: dict = {}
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
            except nm.Refused as refused:
                # Only a band the short grid lacks with that closing rule
                assert options and "spread band" in str(refused), (name, refused)
                continue
        for given in (handed, handed_again):
            # A choice left at its own default, or named: the same thing
            given.setdefault("rank_by", config.RANK_BY_DEFAULT)
        assert set(handed_again) == set(handed), name
        for key, value in handed.items():
            assert nm.first_difference(value, handed_again[key], key) is None, name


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


def test_a_spread_band_the_page_does_not_offer_is_named(folder, full_run):
    sweep = replace(full_run.inputs["sweep"], live_spread_band=(0.25, 0.9))
    _save(folder, {**full_run.inputs, "sweep": sweep})
    refused = _refusal(folder)
    assert "25% to 90%" in str(refused) and refused.fix == nm.FIX_FULL_RUN


def test_the_settings_saved_now_are_never_read(folder, monkeypatch):
    """The saved run's own settings are used, whatever is saved today."""
    def refuse(*_args, **_kwargs):
        raise AssertionError("the live settings saved now were read")

    for module, name in ((config, "live_defaults"), (backtester, "_live_settings_for_report")):
        monkeypatch.setattr(module, name, refuse)
    checked = _checks(folder)
    assert checked.pairs.live.origin == "saved for the test"


# ── The same results ──────────────────────────────────────────────────────────

def _models(full_run) -> backtester.ModelResults:
    """A copy of the full run's results for the models, to change."""
    return copy.deepcopy(full_run.inputs["sweep"].models)


def _view(models: backtester.ModelResults) -> backtester.ModelView:
    """One of its views."""
    return models.views[date(2026, 3, 1), "all"]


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
    lambda m: _set(m.views[date(2026, 3, 1), "my_rules"], "events", 1),
    lambda m: _view(m).metrics["brier_score"].__setitem__(m.saved_name, 0.5),
    lambda m: m.cap_replays["logit", 0.1, "7"].trades.pop(),
    lambda m: m.month_checks.__setitem__("logit", ()),
    lambda m: m.calibration.__setitem__("logit", ()),
    lambda m: m.rules_replays.replays[date(2026, 3, 1)]["Logit"].trades.pop(),
    lambda m: _set(m, "settle_dropped", -1),
    lambda m: m.yardstick.hours.scores["logit"].__setitem__(
        next(iter(m.yardstick.hours.scores["logit"])), 0.5),
    lambda m: m.yardstick.purchases.scores["price"].__setitem__(
        next(iter(m.yardstick.purchases.scores["price"])), 0.5)],
    ids=["a profit", "a trade's prices while open", "a balance", "a score", "hours scored",
         "events under My rules", "the saved settings' score", "a trade at another cap",
         "a month's check", "a calibration", "a trade under My rules", "pairs left out",
         "a score beside the price", "the price's own score"])
def test_one_difference_anywhere_is_found(full_run, change):
    changed = _models(full_run)
    assert nm.results_difference(full_run.inputs["sweep"].models, changed, ("logit",)) is None
    change(changed)
    assert nm.results_difference(full_run.inputs["sweep"].models, changed, ("logit",))


def test_another_model_s_change_is_not_counted_against_this_one(full_run):
    changed = _models(full_run)
    _view(changed).replays["XGBoost"].trades.pop()
    changed.cap_replays["xgboost", 0.1, "7"].trades.pop()
    _set(changed, "trained_at", None)
    assert nm.results_difference(full_run.inputs["sweep"].models, changed, ("logit",)) is None
    assert nm.results_difference(full_run.inputs["sweep"].models, changed, ("logit", "xgboost"))


def test_two_values_are_the_same_only_when_everything_in_them_is():
    nan = float("nan")
    same = [(1, 1), (nan, nan), ("a", "a"), ([1, nan], [1, nan]), ({"a": 1}, {"a": 1}),
            (np.array([1.0, nan]), np.array([1.0, nan])),
            (pd.DataFrame({"a": [1.0, nan]}), pd.DataFrame({"a": [1.0, nan]}))]
    for one, two in same:
        assert nm.first_difference(one, two, "it") is None
    for one, two in [(1, 2), (1, 1.0), (nan, 1.0), (True, 1), ([1], (1,)), ([1], [1, 2]),
                     ({"a": 1, "b": 2}, {"b": 2, "a": 1}), ({"a": 1}, {"a": 2}),
                     (np.array([1.0]), np.array([1])), (np.array([1.0]), np.array([[1.0]])),
                     (np.array([1.0]), np.array([2.0])),
                     (pd.DataFrame({"a": [1.0]}), pd.DataFrame({"a": [2.0]})),
                     (pd.DataFrame({"a": [1.0]}), pd.DataFrame({"b": [1.0]})),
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
    assert "cannot be reproduced" in str(refused) and "Logit" in str(refused)
    assert refused.fix == nm.FIX_FULL_RUN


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

def test_a_changed_file_beside_the_page_is_refused(folder):
    page = nm.open_page(folder / config.DASHBOARD_FILENAME)
    number = page.block["grid_model"]["logit"][0]["no"]
    path = dashboard._chunk_file(page.folder, number)
    text = path.read_text("utf-8")
    packed = dashboard._chunk_file_packed(text)
    chunk = nm.unpack(packed)
    chunk["strings"][0] += "x"
    path.write_text(text.replace(packed, dashboard._pack_text(json.dumps(chunk))), "utf-8")
    refused = _refusal(folder)
    assert "other code" in str(refused) and refused.fix == nm.FIX_REBUILD
    path.unlink()
    assert "missing or damaged" in str(_refusal(folder))


def test_trades_the_page_code_packs_another_way_are_refused(folder, monkeypatch):
    real = dashboard._ChunkVisitor._chunk

    def other(self, *args, **kwargs):
        """Pack a trade list as another version of the page might."""
        number = real(self, *args, **kwargs)
        if number and self.chunks[number]:
            head, packed = self.chunks[number].split(">", 1)
            chunk = nm.unpack(packed.split("<")[0])
            chunk["list"]["new_field"] = 1
            self.chunks[number] = dashboard._packed_element(f"dash-chunk-{number}",
                                                            json.dumps(chunk))
        return number

    monkeypatch.setattr(dashboard._ChunkVisitor, "_chunk", other)
    refused = _refusal(folder)
    assert "other code" in str(refused) and refused.fix == nm.FIX_REBUILD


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
    with pytest.raises(ValueError):
        nm.unpack("not packed!")


# ── Training again, and the new results ───────────────────────────────────────

# For each kind, settings far enough from the small models' own to buy other pairs
_OTHER = {
    "logit": {"C": 0.0005, "max_iter": 300},
    "random_forest": {"n_estimators": 3, "max_depth": 1, "min_samples_leaf": 200, "n_jobs": 1},
    "xgboost": {"n_estimators": 2, "max_depth": 1, "learning_rate": 0.05, "n_jobs": 1,
                "tree_method": "hist"},
    "neural_network": {"hidden_layer_sizes": [2], "alpha": 10.0, "max_iter": 5},
}


def _give(patcher, *kinds: str) -> None:
    """Give some kinds of model other settings."""
    patcher.setattr(config, "MODEL_PARAMS",
                    {**fixture.SMALL["MODEL_PARAMS"], **{kind: _OTHER[kind] for kind in kinds}})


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


def test_with_nothing_changed_there_is_no_update(folder):
    _checked, update = _brought_up_to_date(folder)
    assert update is None


def _whole_run(folder: Path, live, patcher, **options) -> dict:
    """A full run from the start with the settings in force, in a folder of its own."""
    folder.mkdir()
    with patcher.context() as inner:
        fixture.point_at(inner, folder)
        return fixture.simulate(live, fixture.train(folder), inner, **options)[0]


def _same_but_for_files(old: backtester.ModelResults, new: backtester.ModelResults) -> None:
    """Two sets of results agree on everything but their model files' names and times."""
    def plain(models):
        return replace(models, final_models=tuple(
            (kind, through) for kind, _file, _digest, _at, through in models.final_models),
            trained_at=None)
    assert nm.first_difference(plain(old), plain(new), "models") is None


@pytest.mark.parametrize("kind", ["logit", "xgboost", "neural_network", "random_forest"])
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


def test_every_kind_retrained_gives_what_a_full_run_gives(full_run, folder, tmp_path, monkeypatch):
    """A change to training itself: every kind runs, and the results name the change."""
    monkeypatch.setattr(config, "MODEL_CALIBRATION", "all_events")
    _checked, update = _brought_up_to_date(folder)
    assert update.changed == config.MODEL_KINDS
    assert update.sweep.models.changes == ("all_events",)
    whole = _whole_run(tmp_path / "whole", full_run.live, monkeypatch)
    _same_but_for_files(whole["sweep"].models, update.sweep.models)


def test_the_average_switched_on_is_added(full_run, folder, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "MODEL_EQUAL_AVERAGE", True)
    _checked, update = _brought_up_to_date(folder)
    assert update.changed == (config.MODEL_AVERAGE_KIND,)
    whole = _whole_run(tmp_path / "whole", full_run.live, monkeypatch)
    _same_but_for_files(whole["sweep"].models, update.sweep.models)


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


def _checked_run(folder: Path, inputs: dict) -> nm.Checked:
    """What the starting checks hand over for a run whose page was not built."""
    _save(folder, inputs)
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
    before = checked.saved.sweep.ranking_replays
    if checked.saved.models.saved_model_kind is None:
        # No model in it, so it is the saved run's own
        assert update.sweep.ranking_replays is before
    else:
        assert nm.first_difference(before, update.sweep.ranking_replays, "it") is not None


def test_a_kind_added_since_gives_what_a_full_run_gives(full_run, folder, tmp_path, monkeypatch,
                                                        names_read):
    """The saved run was made before the last kind of model existed."""
    added = config.MODEL_KINDS[-1]
    before = tmp_path / "before"
    before.mkdir()
    with monkeypatch.context() as patcher:
        fixture.without_kind(patcher, added)
        fixture.point_at(patcher, before)
        inputs = fixture.simulate(full_run.live, fixture.train(before), patcher)[0]
    assert added not in {kind for kind, *_ in inputs["sweep"].models.final_models}
    tree = nm._without_names(ast.parse(_config_source()), (added,), ())
    parts = {**dict(backtest._loaded_simulator_fingerprint()),
             "config": backtest._config_fingerprint(tree, names_read)}
    _save(before, inputs, parts)
    fixture.point_at(monkeypatch, before)
    saved = nm.load_saved_run(before / config.BACKTEST_SWEEP_FILENAME)
    assert saved.since == nm.CodeSince(kinds=(added,))
    forecasts = config.MODELS_DIR / config.MODEL_PREDICTIONS_FILENAME
    checked = nm.Checked(saved=saved, page=None, pairs=nm.find_pairs(saved), forecasts=forecasts,
                         built_at=model_lab.forecasts_belong_to(forecasts)[1])
    update = nm.bring_up_to_date(checked, nm.train_again(checked))
    assert update.changed == (added,)
    # The full run of this module has all four kinds
    _same_but_for_files(full_run.inputs["sweep"].models, update.sweep.models)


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


def test_a_try_that_stopped_after_training_is_published_by_the_next(folder, monkeypatch):
    """The second try trains nothing, and the model is still new."""
    _give(monkeypatch, "xgboost")
    checked = _checks(folder)
    first = nm.train_again(checked)
    second = nm.train_again(checked)
    assert second.final_models == first.final_models
    assert nm.bring_up_to_date(checked, second).changed == ("xgboost",)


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
    monkeypatch.setattr(model_lab, "train_in_process", lambda *a, **k: "the training failed: disk")
    assert "the training failed: disk" in str(_refused_after_training(folder))


def test_a_model_that_no_longer_trains_is_named_with_its_reason(folder, monkeypatch):
    real = model_lab._fit

    def fit(kind, *args, **kwargs):
        """Fail for one kind."""
        if kind == "xgboost":
            raise RuntimeError("no such setting")
        return real(kind, *args, **kwargs)

    _give(monkeypatch, "xgboost")
    monkeypatch.setattr(model_lab, "_fit", fit)
    refused = _refused_after_training(folder)
    assert "XGBoost" in str(refused) and "no such setting" in str(refused)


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


def test_other_tested_months_are_refused(folder, monkeypatch):
    monkeypatch.setattr(config, "MODEL_MIN_TRAIN_PAIRS", 60)
    refused = _refused_after_training(folder)
    assert "other months" in str(refused) and refused.fix == nm.FIX_FULL_RUN


def test_kinds_are_named_in_a_sentence():
    assert nm._names(()) == ""
    assert nm._names(("logit",)) == "Logit"
    assert nm._names(("logit", "xgboost", "neural_network")) == "Logit, XGBoost and Neural network"
