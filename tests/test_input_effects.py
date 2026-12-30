"""
File: test_input_effects.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Checks what the Models page says each input column does to a model's
    forecast: the sums themselves (kalshi_betting/input_effects.py) against
    answers worked out by hand, and that a training run measures the final
    models it writes, keeps the figures and works them out again only when the
    model or the method has changed.

Dependencies:
    kalshi_betting's input_effects, model_lab, pair_db and config, and the
    made-up pair database of tests/model_lab_fixture.py with the small
    settings of tests/test_model_lab.py.

Notes:
    Offline; no test reads a real model or asks Kalshi anything.
"""
import shutil
import sqlite3
from dataclasses import replace
from datetime import date

import numpy as np
import pandas as pd
import pytest

import tests.model_lab_fixture as fixture
from kalshi_betting import config, input_effects, model_lab, pair_db

from .test_model_lab import _SMALL

_NAN = float("nan")


# ── The sums ──────────────────────────────────────────────────────────────────

def _made_rows(count: int = 400) -> np.ndarray:
    """Rows of three columns that move together, a third of the last one's values empty, and one constant."""
    rng = np.random.default_rng(4)
    first = rng.normal(size=count)
    rows = np.column_stack([first, 3 * first + rng.normal(size=count) + 1000.0,
                            rng.normal(size=count) - first, np.full(count, 7.0)])
    rows[::3, 2] = _NAN
    return rows


def test_spreads_and_correlations_leave_empty_values_out():
    rows = _made_rows()
    spreads, correlations = input_effects.spreads_and_correlations(rows)
    frame = pd.DataFrame(rows)
    np.testing.assert_allclose(spreads, frame.std(ddof=0))
    np.testing.assert_allclose(correlations[:3, :3], frame.corr().to_numpy()[:3, :3])
    # A column that never changes goes with nothing, and with itself completely
    assert spreads[3] == 0.0 and list(correlations[3]) == [0.0, 0.0, 0.0, 1.0]


def test_the_two_effects_of_a_straight_line_model_are_the_formula():
    rows = _made_rows()
    rows[:, 2] = np.nan_to_num(rows[:, 2])
    slopes = np.array([0.02, -0.01, 0.03, 0.5])
    spreads, correlations = input_effects.spreads_and_correlations(rows)
    effects = input_effects.average_effects(lambda moved: moved @ slopes, rows, spreads,
                                            correlations)
    for column, (alone, together) in enumerate(effects):
        assert alone == pytest.approx(slopes[column] * spreads[column])
        # Another column's change = its correlation with this one x its own standard deviation
        assert together == pytest.approx(sum(
            slopes[other] * correlations[column, other] * spreads[other] for other in range(4)))


def test_an_empty_value_stays_empty_and_is_left_out_of_its_columns_average():
    rows = np.array([[1.0, 5.0], [2.0, _NAN], [3.0, 9.0], [4.0, _NAN]])
    seen = []

    def forecast(moved):
        seen.append(moved.copy())
        return np.where(np.isnan(moved[:, 1]), 0.5, 0.01 * moved[:, 1])

    effects = input_effects.average_effects(forecast, rows, np.array([1.0, 2.0]), np.eye(2))
    assert effects == [(0.0, 0.0), (pytest.approx(0.02), pytest.approx(0.02))]
    first, second = seen[1], seen[3]
    assert np.isnan(first[[1, 3], 1]).all() and list(first[:, 0]) == [2.0, 3.0, 4.0, 5.0]
    assert list(second[:, 1]) == [7.0, 11.0]
    empty = input_effects.average_effects(forecast, np.full((3, 2), _NAN), np.ones(2), np.eye(2))
    assert empty == [(None, None), (None, None)]


def test_shap_values_add_up_and_are_exact_for_a_sum_of_columns():
    rows = _made_rows(30)[:, :2]
    start = rows[:1]
    pushes = input_effects.shap_values(
        lambda moved: 0.02 * moved[:, 0] + 0.001 * moved[:, 1], rows, start, 3,
        np.random.default_rng(0))
    np.testing.assert_allclose(pushes, (rows - start) * [0.02, 0.001], atol=1e-12)
    # With columns that act together, the pushes still add up to the forecast less the start's
    def together(moved):
        """A forecast in which the two columns act on each other."""
        return np.tanh(moved[:, 0] * (moved[:, 1] - 1000.0))

    pushes = input_effects.shap_values(together, rows, start, 3, np.random.default_rng(0))
    np.testing.assert_allclose(pushes.sum(axis=1), together(rows) - together(start))


def test_a_yes_or_no_column_has_no_average_effect_in_a_tree_but_does_push_forecasts():
    from sklearn.tree import DecisionTreeClassifier
    flag = (np.arange(400) % 10 == 0).astype(np.float32)
    rows = np.column_stack([flag, np.arange(400) % 7]).astype(np.float32)
    tree = DecisionTreeClassifier(max_depth=2, random_state=0).fit(rows, flag.astype(int))

    def forecast(moved):
        """The tree's chance of the second outcome."""
        return tree.predict_proba(moved)[:, 1]

    spreads, correlations = input_effects.spreads_and_correlations(rows)
    assert input_effects.average_effects(forecast, rows, spreads, correlations)[0][0] == 0.0
    pushes = input_effects.shap_values(forecast, rows[:50], rows, 8, np.random.default_rng(0))
    assert np.abs(pushes[:, 0]).mean() > 0.05


def _conditional(forecast, rows, others, apart=None, walks=8, alike=5, seed=0):
    """Conditional SHAP values, every other hour being from another event unless told."""
    apart = np.ones((len(rows), len(others)), dtype=bool) if apart is None else apart
    found = input_effects.look_alikes(rows, others, apart, walks, alike, 0.01,
                                      np.random.default_rng(seed))
    return input_effects.conditional_shap_values(forecast, rows, others, apart, found)


def test_linked_columns_share_credit_only_when_they_are_kept_together():
    """A column the model ignores gets a conditional push from the one it copies, and no other push."""
    first = np.random.default_rng(1).normal(size=2_000)
    others = np.column_stack([first, first])
    rows = others[:40]

    def reads_the_first(moved):
        """A forecast that reads the first of two columns that say the same."""
        return 0.1 * moved[:, 0]

    alone = input_effects.shap_values(reads_the_first, rows, others, 8, np.random.default_rng(0))
    assert np.abs(alone[:, 1]).max() == 0.0
    together = np.abs(_conditional(reads_the_first, rows, others, walks=32)).mean(axis=0)
    assert together[1] == pytest.approx(together[0], rel=0.15)


def test_conditional_values_add_up_to_the_forecast_less_the_other_events_average():
    """The pushes account for the whole forecast, with empty values and a constant column too."""
    others = _made_rows(300)
    rows, apart = others[:20], np.ones((20, 300), dtype=bool)
    apart[:, :20] = False

    def forecast(moved):
        """A forecast that reads an empty value as 0."""
        return 0.5 + 0.1 * np.tanh(np.nan_to_num(moved[:, 0]) - np.nan_to_num(moved[:, 2]))

    pushes = _conditional(forecast, rows, others, apart)
    assert np.isfinite(pushes).all()          # one column is constant, another a third blank
    np.testing.assert_allclose(pushes.sum(axis=1), forecast(rows) - forecast(others[20:]).mean())


def test_hours_of_the_same_event_are_never_used():
    """They would nearly give the answer away, so no look-alike may be one."""
    others = np.random.default_rng(2).normal(size=(60, 4))
    apart = np.ones((10, 60), dtype=bool)
    apart[:, :30] = False
    found = input_effects.look_alikes(others[:10], others, apart, 2, 5, 0.01,
                                      np.random.default_rng(0))
    assert found.orders.shape == (4, 4) and found.picks.shape == (4, 3, 10, 5)
    assert found.picks.min() >= 30


def test_a_column_that_never_changes_decides_no_look_alike():
    """Even one whose value the sums cannot hold exactly, in an hour that has another value."""
    others = np.random.default_rng(3).normal(size=(5_000, 3)).astype(np.float32)
    others[:, 2] = 0.1
    rows = others[:6].copy()
    apart = np.ones((6, 5_000), dtype=bool)

    def picks():
        """The look-alikes of the six hours."""
        return input_effects.look_alikes(rows, others, apart, 2, 5, 0.01,
                                         np.random.default_rng(0)).picks

    before = np.sort(picks(), axis=-1)
    rows[:, 2] = 0.9
    np.testing.assert_array_equal(np.sort(picks(), axis=-1), before)


def test_hours_that_are_equally_alike_take_turns():
    """Always taking the same few would push a yes-or-no column's whole row of dots one way."""
    others = np.random.default_rng(4).normal(size=(400, 2))
    others[:, 0] = np.arange(400) % 2
    found = input_effects.look_alikes(others[:1], others, np.ones((1, 400), dtype=bool), 8, 5,
                                      0.01, np.random.default_rng(0))
    # The orders that show the yes-or-no column alone first: 200 hours are equally like the row
    picks = found.picks[found.orders[:, 0] == 0]
    assert set(others[picks, 0].ravel()) == {0.0}
    assert len(picks) == 8 and len(np.unique(picks)) > 20


def test_too_few_hours_of_other_events_is_an_error():
    """The caller then leaves the figures out, in place of figures from too few hours."""
    others = np.random.default_rng(2).normal(size=(20, 3))
    apart = np.zeros((2, 20), dtype=bool)
    apart[:, :4] = True
    with pytest.raises(ValueError, match="other events"):
        input_effects.look_alikes(others[:2], others, apart, 1, 5, 0.01, np.random.default_rng(0))


# ── In a training run ─────────────────────────────────────────────────────────

@pytest.fixture(scope="module", autouse=True)
def _small_constants():
    """Patch the training constants small, with reshaped inputs on."""
    small = _SMALL | {"MODEL_RESHAPED_INPUTS": True}
    with pytest.MonkeyPatch.context() as patcher:
        for name, value in small.items():
            patcher.setattr(config, name, value)
        yield


@pytest.fixture(scope="module")
def base_db(tmp_path_factory):
    """The made-up pair database, written once for the module."""
    return fixture.write_model_lab_fixture(tmp_path_factory.mktemp("effects_db") / "pairs.sqlite")


@pytest.mark.parametrize("kind, changes", [
    *((kind, changes) for changes in (
        {}, {"price_start": True}, {"calibration": "all_events"}, {"sized_to_events": True},
        # Both switches on, which is what config.py ships
        {"price_start": True, "calibration": "all_events"})
      for kind in config.MODEL_KINDS),
    # With no column reshaped, both sides are the same call for every kind
    ("logit", {"reshaped_inputs": False})],
    ids=lambda value: (value if isinstance(value, str)
                       else "+".join(value) or "reshaped inputs alone"))
def test_the_effects_ask_the_same_model_the_file_holds(base_db, kind, changes):
    constants = replace(model_lab._constants_now(), **changes)
    conn = pair_db.open_read_only(base_db)
    try:
        facts = model_lab._read_database(conn, base_db)
        training = model_lab._training_set(
            conn, facts, model_lab._plan(facts, date(2026, 8, 1), constants), constants)
    finally:
        conn.close()
    model, _ = model_lab._fit(kind, training, constants)
    inputs, forecast = model_lab._reads_its_columns(model, training, constants)
    rows = training.inputs[5:60:3].copy()
    np.testing.assert_allclose(forecast(inputs[5:60:3]), model_lab._forecast(model, rows),
                               rtol=1e-5)
    # With every price gap 10c wider too, which moves the price a forecast may start from
    rows[:, training.plan.columns.index("gate_mid_spread")] += 0.1
    moved = (model_lab._base_model(model).named_steps["reshape"].transform(rows)
             if constants.reshaped_inputs else rows)
    np.testing.assert_allclose(forecast(moved), model_lab._forecast(model, rows), rtol=1e-5)


@pytest.fixture(scope="module")
def run_and_folder(base_db, tmp_path_factory):
    """One training run on the made-up database, and its models folder."""
    folder = tmp_path_factory.mktemp("effects_run")
    return model_lab.train(base_db, folder / "models", log_file=folder / "lab.log"), folder


def _again(base_db, folder):
    """Train into the same folder once more; nothing about the models has changed."""
    run = model_lab.train(base_db, folder / "models", log_file=folder / "lab.log")
    assert run.finals_trained == ()
    return run


def test_a_run_measures_every_column_its_models_read(run_and_folder):
    run, _ = run_and_folder
    assert set(run.input_effects) == set(run.shap) == set(config.MODEL_KINDS)
    assert set(run.conditional_shap) == set(config.MODEL_KINDS)
    for kind in config.MODEL_KINDS:
        columns = [entry[0] for entry in run.input_effects[kind]]
        assert set(config.MODEL_RESHAPED_COLUMNS) <= set(columns)
        # The same weights the table of the heaviest columns shows, and every other column's
        assert tuple(entry[:2] for entry in run.input_effects[kind]
                     if entry[1] > 0)[:config.MODEL_IMPORTANCE_TOP] == run.importance[kind]
        assert sum(entry[1] for entry in run.input_effects[kind]) == pytest.approx(1.0)
        for found in (run.shap[kind], run.conditional_shap[kind]):
            sizes = [np.mean([abs(push) for _, push in dots]) for _, dots in found]
            assert len(sizes) == config.MODEL_IMPORTANCE_TOP
            assert all(low <= high + 1e-5 for high, low in zip(sizes, sizes[1:], strict=False))
            assert {len(dots) for _, dots in found} == {config.MODEL_SHAP_ROWS}


def test_the_figures_are_kept_and_worked_out_again_only_when_they_must_be(
        base_db, run_and_folder, monkeypatch):
    run, folder = run_and_folder
    asked = []
    real = input_effects.average_effects
    monkeypatch.setattr(input_effects, "average_effects",
                        lambda *given: asked.append(1) or real(*given))
    again = _again(base_db, folder)
    assert not asked and again.input_effects == run.input_effects and again.shap == run.shap
    assert again.conditional_shap == run.conditional_shap
    # A forecasts file from before there were any: worked out from the kept model files
    with sqlite3.connect(folder / "models" / config.MODEL_PREDICTIONS_FILENAME) as conn:
        conn.execute("DROP TABLE input_effects")
    # Training carries on only with a file that matches its checksum
    fixture.keep_checksum(folder / "models")
    again = _again(base_db, folder)
    assert len(asked) == 4 and again.input_effects == run.input_effects and again.shap == run.shap
    assert again.conditional_shap == run.conditional_shap
    # Read back with nothing trained, as the update of changed models alone does
    back = model_lab.run_from_file(folder / "models" / config.MODEL_PREDICTIONS_FILENAME,
                                   ["xgboost"], settle_dropped={}, changes=run.changes)
    assert back.input_effects == {"xgboost": run.input_effects["xgboost"]}
    assert back.conditional_shap == {"xgboost": run.conditional_shap["xgboost"]}
    monkeypatch.setattr(config, "MODEL_EFFECT_ROWS", 200)
    assert _again(base_db, folder).input_effects != run.input_effects and len(asked) == 8


def test_figures_from_before_conditional_values_are_measured_again(base_db, run_and_folder):
    """A file whose SHAP values are of one type only is neither misread nor handed on."""
    _, folder = run_and_folder
    # The folder's figures as the settings here give them, whatever an earlier test measured
    run = _again(base_db, folder)
    path = folder / "models" / config.MODEL_PREDICTIONS_FILENAME
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE input_effects SET method = 'input-effects-1 300 20 2 20 0', "
                     "shap = '[[\"cost\", [[1.0, 0.1]]]]'")
    fixture.keep_checksum(folder / "models")
    back = model_lab.run_from_file(path, ["logit"], settle_dropped={}, changes=run.changes)
    assert back.shap == back.conditional_shap == {}
    again = _again(base_db, folder)
    assert again.shap and (again.shap, again.conditional_shap) == (run.shap, run.conditional_shap)


def test_the_look_alikes_are_found_once_for_all_four_models(base_db, run_and_folder, monkeypatch):
    """The search is the slow part, and the four models read the same rows."""
    run, folder = run_and_folder
    asked, real = [], input_effects.look_alikes
    monkeypatch.setattr(input_effects, "look_alikes",
                        lambda *given: asked.append(1) or real(*given))
    monkeypatch.setattr(config, "MODEL_CONDITIONAL_ALIKE", 3)
    again = _again(base_db, folder)
    # 20 explained hours in groups of 10: two searches, not two for each model
    assert len(asked) == 2 and set(again.conditional_shap) == set(config.MODEL_KINDS)
    # The conditional values have random picks of their own, so the other type's stay as they were
    assert again.shap == run.shap and again.conditional_shap != run.conditional_shap


def _raises(*_):
    """Measuring that fails outright."""
    raise RuntimeError("no figures today")


def _no_number(_, rows, *__):
    """Measuring that ends in one push that is no number, as one odd forecast would give."""
    pushes = np.zeros(rows.shape)
    pushes[0, 0] = _NAN
    return pushes


def test_figures_kept_for_another_model_are_not_handed_on(run_and_folder, tmp_path):
    """They stay in the file when a new model's measuring fails."""
    run, folder = run_and_folder
    path = tmp_path / config.MODEL_PREDICTIONS_FILENAME
    shutil.copy(folder / "models" / config.MODEL_PREDICTIONS_FILENAME, path)
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE input_effects SET key = 'an older model' WHERE kind = 'logit'")
    back = model_lab.run_from_file(path, ["logit", "xgboost"], settle_dropped={},
                                   changes=run.changes)
    assert list(back.input_effects) == list(back.shap) == ["xgboost"]
    assert list(back.conditional_shap) == ["xgboost"]


@pytest.mark.parametrize("measure, broken, rows", [
    ("shap_values", _raises, 150), ("shap_values", _no_number, 160),
    ("conditional_shap_values", _no_number, 180)])
def test_a_failure_leaves_the_figures_out_and_keeps_the_models(
        base_db, run_and_folder, monkeypatch, measure, broken, rows):
    monkeypatch.setattr(input_effects, measure, broken)
    monkeypatch.setattr(config, "MODEL_EFFECT_ROWS", rows)
    run, folder = run_and_folder
    again = _again(base_db, folder)
    assert again.input_effects == again.shap == again.conditional_shap == {}
    assert again.final_models == run.final_models and again.importance == run.importance
