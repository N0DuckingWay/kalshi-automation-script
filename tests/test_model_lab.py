"""
File: test_model_lab.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Tests kalshi_betting/model_lab.py, which trains four kinds of model on
    the pair database month by month and keeps their forecasts. It runs the
    training on a made-up pair database (tests/model_lab_fixture.py) with
    small gates and tiny model settings, and checks what the plan asks of
    it: which pairs each month's model learns from (only pairs whose later
    deadline passed 14 days before the month and that had settled), which
    rows (buyable hours, kept by a fixed hash at one rate per month), which
    columns (a one-hot column on one event group alone is dropped), the
    calibration split (no calibration group in the first fit, and no
    calibration, never a crash, when either side has no training hour),
    the keys that let a later run reuse a month's model, the forecasts file
    and its two readers, the daily checkpoint hours across both 2026 clock
    changes, the hourly first-buy check's Monday-eligible pairs, the final
    model files and the manifest, the temporary files a stopped run left,
    the one-run-at-a-time lock on a models folder, the forecast scores on
    hand-worked cases, a run in its own process, and that a run's results
    fill the backtester's ModelResults layout, also when no kind was
    trained. It also checks config.py's reader of
    the manifest (read_model_manifest and model_entry_from_obj: the
    manifest a run wrote reads back newest first, and a damaged manifest or
    entry is skipped, never raised) and its model check (check_model_pin:
    each way a pinned model file can fail is named), the command line
    (training, --show-pins and its usage errors, and running as
    python3 -m kalshi_betting.model_lab), that conftest's guards keep
    config.MODELS_DIR and config.MODEL_LAB_LOG_FILE off the checkout's
    models folder and training log, and that model_lab imports only config,
    memory_use, model_live, pair_db and pair_features of the package.

Dependencies:
    kalshi_betting.model_lab, config (the training constants, MODELS_DIR,
    read_model_manifest, model_entry_from_obj, check_model_pin and
    installed_model_libraries), pair_db, pair_features and backtester
    (ModelResults, ModelView, SweepPoint and its shape check), and
    tests/model_lab_fixture.py. scikit-learn, XGBoost and joblib must be
    installed.

Notes:
    - The training constants are patched small for the whole module (a
      module-scoped fixture), and one training run on the made-up database
      (base_run) serves most tests; a test that runs the training again
      copies its models folder first, so the base run's files never change.
    - Nothing here reads the real pair database or the real models folder,
      or writes the real training log: conftest's two models-folder guards
      point config.MODELS_DIR and config.MODEL_LAB_LOG_FILE into a
      temporary folder, and a test of the manifest or the model check
      points the models folder at its own copy of the base run's folder.
"""
import ast
import hashlib
import inspect
import json
import math
import os
import shlex
import shutil
import sqlite3
import subprocess
import sys
from dataclasses import fields, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest

import tests.model_lab_fixture as fixture
from kalshi_betting import backtester, config, model_lab, pair_db, pair_features

# The repository root, so a separate Python process imports this checkout's package
_ROOT = Path(__file__).resolve().parents[1]

# How each kind chooses its columns as config.py ships it, read before the
# module's fixture patches it: the neural network on the spread alone
_SHIPPED_SELECTION = dict(config.MODEL_FEATURE_SELECTION)
# Small gates and tiny models, so a whole training run takes a few seconds.
# Every kind reads every column in the base run, as before kinds chose their
# columns; spread_run trains again with the shipped choice
_SMALL = {
    "MODEL_MIN_TRAIN_PAIRS": 20,
    "MODEL_MIN_TRAIN_EVENTS": 6,
    "MODEL_MIN_CALIBRATION_EVENTS": 3,
    "MODEL_MIN_ONEHOT_EVENTS": 3,
    "MODEL_TRAIN_MAX_ROWS": 4_000,
    "MODEL_BOOTSTRAP_RESAMPLES": 40,
    "MODEL_PERMUTATION_ROWS": 400,
    "MODEL_PERMUTATION_REPEATS": 2,
    "MODEL_PARAMS": {
        "logit": {"C": 1.0, "max_iter": 300},
        "random_forest": {"n_estimators": 8, "max_depth": 4, "min_samples_leaf": 5, "n_jobs": 1},
        "xgboost": {"n_estimators": 8, "max_depth": 3, "learning_rate": 0.3, "n_jobs": 1,
                    "tree_method": "hist"},
        "neural_network": {"hidden_layer_sizes": [8], "alpha": 1e-3, "max_iter": 30},
    },
    "MODEL_FEATURE_SELECTION": dict.fromkeys(config.MODEL_KINDS, "full"),
}
# The k each empty replay records (any k: a replay with no trades never uses it)
_REPLAY_K = 0.75
# The settings every column of a built ModelResults kept (the run's own)
_KEPT = {"size_cap": config.BUDGET_FRACTION, "rebalance": False, "min_price_move": None,
         "rebalance_min_days_to_maturity": None,
         "rebalance_wait_days": config.REBALANCE_MIN_DAYS_SINCE_TRADE,
         "exclude_categories": (), "exclude_tags": (), "source": "the run's own"}
# The first and last tested months these gates give on the made-up database
_FIRST_MONTH = date(2026, 3, 1)
_LAST_MONTH = date(2026, 11, 1)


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
    return fixture.write_model_lab_fixture(tmp_path_factory.mktemp("lab_db") / "pairs.sqlite")


@pytest.fixture(scope="module")
def extra_db(tmp_path_factory) -> Path:
    """The made-up pair database with the extra events, which add only test pairs."""
    return fixture.write_model_lab_fixture(tmp_path_factory.mktemp("lab_db_extra")
                                           / "pairs.sqlite", extra=True)


@pytest.fixture(scope="module")
def base_run(base_db, tmp_path_factory) -> model_lab.TrainingRun:
    """One training run on the made-up database, into its own models folder."""
    folder = tmp_path_factory.mktemp("lab_run")
    return model_lab.train(base_db, folder / "models", log_file=folder / "lab.log")


@pytest.fixture(scope="module")
def facts(base_db):
    """What the training reads from the made-up database (model_lab's own reader)."""
    conn = pair_db.open_read_only(base_db)
    try:
        return model_lab._read_database(conn, base_db)
    finally:
        conn.close()


def _copy_models(run: model_lab.TrainingRun, target: Path) -> Path:
    """
    Copy a run's models folder, so a later run can change the copy.

    Args:
        run (model_lab.TrainingRun): The run.
        target (Path): Where the copy goes (must not exist).

    Returns:
        Path: The copy.
    """
    shutil.copytree(run.out_dir, target)
    return target


def _rows(path: Path, sql: str, params=()) -> list[tuple]:
    """
    Read rows from a SQLite file, read-only.

    Args:
        path (Path): The file.
        sql (str): The query.
        params: Its parameters.

    Returns:
        list[tuple]: The rows.
    """
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def _ts(day: date) -> int:
    """00:00 UTC on a day, in Unix seconds."""
    return int(datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp())


# ── The import, the row draw and the would-buy rule ───────────────────────────

def test_importing_model_lab_loads_no_model_library():
    """Importing the module alone imports neither scikit-learn nor XGBoost (nor joblib, nor scipy)."""
    code = ("import sys, kalshi_betting.model_lab\n"
            "print([m for m in sys.modules if m.split('.')[0] in "
            "('sklearn', 'xgboost', 'joblib', 'scipy')])")
    done = subprocess.run([sys.executable, "-c", code], cwd=_ROOT, capture_output=True,
                          text=True, env={**os.environ, "PYTHONPATH": str(_ROOT)}, check=True)
    assert done.stdout.strip() == "[]", done.stdout


def test_row_draw_is_the_blake2b_rule():
    """row_draw is the first 8 bytes of BLAKE2b of 'A\\0B\\0hour', big-endian, over 2^64."""
    digest = hashlib.blake2b(b"KX-A\x00KX-B\x001767225600", digest_size=8).digest()
    assert model_lab.row_draw("KX-A", "KX-B", 1_767_225_600) == (
        int.from_bytes(digest, "big") / 2 ** 64)
    draws = model_lab._row_draws("KX-A", "KX-B", np.arange(1_767_225_600, 1_767_225_600
                                                            + 3_600 * 5_000, 3_600))
    assert draws.min() >= 0.0 and draws.max() < 1.0
    assert abs(draws.mean() - 0.5) < 0.02


def test_doubling_a_pairs_life_doubles_its_expected_rows():
    """At one rate, a pair open twice as many hours keeps about twice as many rows."""
    start = 1_767_225_600
    short = model_lab._row_draws("KXQ-A", "KXQ-B", np.arange(start, start + 3_600 * 2_000,
                                                              3_600))
    long = model_lab._row_draws("KXQ-A", "KXQ-B", np.arange(start, start + 3_600 * 4_000,
                                                             3_600))
    ratio = (long < 0.5).sum() / (short < 0.5).sum()
    assert 1.8 <= ratio <= 2.2, ratio


def test_would_buy_needs_a_forecast_above_break_even():
    """A forecast must beat the break-even by more than PRICE_EPSILON; no break-even never buys."""
    p = np.array([0.9, 0.9, 0.9, 0.9])
    break_even = np.array([0.8, 0.9, 0.9 - config.PRICE_EPSILON / 2, np.nan])
    assert model_lab.would_buy(p, break_even).tolist() == [True, False, False, False]


# ── Forecast scores ────────────────────────────────────────────────────────────

def _metrics(p, paid, buy, groups):
    """forecast_metrics with a fixed seed."""
    return model_lab.forecast_metrics(p, paid, buy, groups, seed=3)


def test_forecast_metrics_perfect_forecasts():
    """Forecasts equal to the outcomes score perfectly."""
    paid = np.array([1, 0, 1, 1, 0, 0, 1, 0])
    scores = _metrics(paid.astype(float), paid, paid == 1, np.arange(8) // 2)
    assert scores["accuracy_ratio"][0] == 1.0
    assert scores["precision"][0] == 1.0 and scores["recall"][0] == 1.0
    assert scores["brier_score"][0] == 0.0
    low, high = config.MODEL_PROBABILITY_BOUNDS
    assert scores["log_loss"][0] == pytest.approx(-math.log(high))
    assert scores["share_paid"][0] == 0.5
    assert list(scores) == list(config.MODEL_METRICS)


def test_forecast_metrics_coin():
    """A forecast of 0.5 for every row: accuracy ratio 0, Brier 0.25, log loss ln 2."""
    paid = np.array([1, 0] * 10)
    scores = _metrics(np.full(20, 0.5), paid, np.zeros(20, dtype=bool), np.arange(20))
    assert scores["accuracy_ratio"][0] == 0.0
    assert scores["brier_score"][0] == 0.25
    assert scores["log_loss"][0] == pytest.approx(math.log(2))
    # No row would buy: no precision, and a recall of 0
    assert scores["precision"] == (None, None, None)
    assert scores["recall"][0] == 0.0


def test_forecast_metrics_one_outcome():
    """With every row paid, the accuracy ratio cannot be worked out; the rest can."""
    scores = _metrics([0.2, 0.7, 0.9], [1, 1, 1], [False, True, True], ["e1", "e2", "e3"])
    assert scores["accuracy_ratio"] == (None, None, None)
    assert scores["precision"][0] == 1.0
    assert scores["recall"][0] == pytest.approx(2 / 3)
    assert scores["share_paid"][0] == 1.0


def test_forecast_metrics_no_rows_and_one_group():
    """No rows: every cell empty. One group: values but no ranges."""
    empty = _metrics([], [], [], [])
    assert all(cell == (None, None, None) for cell in empty.values())
    one = _metrics([0.2, 0.8], [0, 1], [False, True], ["e", "e"])
    assert one["accuracy_ratio"] == (1.0, None, None)
    assert one["brier_score"][1:] == (None, None)


def test_forecast_metrics_accuracy_ratio_counts_ties_half():
    """The accuracy ratio is 2 x AUC - 1, ties counting half, as scikit-learn's AUC."""
    from sklearn.metrics import roc_auc_score
    rng = np.random.default_rng(5)
    p = np.round(rng.random(400), 1)
    paid = (rng.random(400) < p).astype(int)
    scores = _metrics(p, paid, p > 0.5, np.arange(400) // 4)
    assert scores["accuracy_ratio"][0] == pytest.approx(2 * roc_auc_score(paid, p) - 1)


def test_forecast_metrics_ranges_hold_the_value_and_narrow_with_more_groups():
    """Each range holds its value within the score's bounds and narrows as groups grow."""
    def widths(groups: int) -> dict[str, float]:
        rng = np.random.default_rng(groups)
        rows = groups * 20
        p = rng.random(rows)
        paid = (rng.random(rows) < p).astype(int)
        scores = _metrics(p, paid, p > 0.6, np.arange(rows) // 20)
        for metric, (value, low, high) in scores.items():
            assert low <= value <= high, metric
            assert -1.0 <= low and (high <= 1.0 or metric == "log_loss")
        return {metric: high - low for metric, (_, low, high) in scores.items()}
    few, many = widths(10), widths(400)
    for metric in config.MODEL_METRICS:
        assert many[metric] < few[metric], metric


def test_forecast_metrics_refuses_bad_input():
    """Mismatched lengths, or a forecast outside 0 to 1, are refused."""
    with pytest.raises(ValueError):
        _metrics([0.5, 0.5], [1], [True], [1])
    with pytest.raises(ValueError):
        _metrics([1.5], [1], [True], [1])


# ── Event groups, the database's rows and the plans ───────────────────────────

def test_event_groups_join_events_that_share_a_pair():
    """Events joined by pairs form one group, named by its first event ticker."""
    group, names = model_lab._event_groups(["E3", "E1", "E5", "E4"], ["E5", "E2", "E2", "E4"])
    assert names == ("E1", "E4")
    assert [names[g] for g in group] == ["E1", "E1", "E1", "E4"]


def test_cross_pairs_put_two_events_in_one_group(base_db, facts):
    """A pair on two events (the fixture's cross pairs) puts both events in one group."""
    def event(ticker: str) -> str:
        """The fixture's event ticker of a contract: its ticker less the rung."""
        return ticker.rsplit("-", 1)[0]
    group_of_event = {}
    for a, b, group in zip(facts.ticker_a, facts.ticker_b, facts.group, strict=True):
        for ticker in (a, b):
            group_of_event.setdefault(event(ticker), set()).add(int(group))
    assert all(len(groups) == 1 for groups in group_of_event.values())
    crossed = [(a, b) for a, b in zip(facts.ticker_a, facts.ticker_b, strict=True)
               if event(a) != event(b)]
    assert crossed
    for a, b in crossed:
        (first,), (second,) = group_of_event[event(a)], group_of_event[event(b)]
        assert first == second
        assert facts.groups[first] == min(event(a), event(b))
    # Pairs that settled A YES with B NO are left out
    (possible,), = _rows(base_db, "SELECT COUNT(*) FROM pairs WHERE impossible = 0")
    (impossible,), = _rows(base_db, "SELECT COUNT(*) FROM pairs WHERE impossible = 1")
    assert impossible > 0 and len(facts.ticker_a) == possible
    assert set(facts.outcome) <= set(config.MODEL_OUTCOMES)


def test_rows_read_match_the_modelling_view(base_db, facts):
    """A pair's buyable rows, laid out as model inputs, are the modelling view's values."""
    conn = pair_db.open_read_only(base_db)
    try:
        select = ", ".join(f'"{name}"' for name in facts.columns)
        for place in (0, 40, len(facts.pair_id) - 1):
            pair_id = int(facts.pair_id[place])
            ts, snapshots = model_lab._pair_rows(conn, pair_id)
            inputs = model_lab._inputs(facts, np.full(len(ts), place), snapshots)
            view = conn.execute(f"SELECT ts, {select} FROM modelling WHERE pair_id = ? "
                                "AND buyable = 1 ORDER BY ts", (pair_id,)).fetchall()
            expected = np.array([[np.nan if v is None else v for v in row[1:]] for row in view],
                                dtype=np.float32)
            assert ts.tolist() == [row[0] for row in view]
            np.testing.assert_array_equal(inputs, expected)
    finally:
        conn.close()


def test_training_pairs_were_known_and_settled_before_the_cutoff(base_db, facts, base_run):
    """Each month's pairs: later deadline plus 14 days before it, both settled before it."""
    constants = model_lab._constants_now()
    assert base_run.tested_months[0] == _FIRST_MONTH
    assert base_run.tested_months[-1] == _LAST_MONTH
    conn = pair_db.open_read_only(base_db)
    try:
        for month in base_run.tested_months:
            plan = model_lab._plan(facts, month, constants)
            cutoff_ts = _ts(month)
            assert all(date.fromordinal(int(facts.deadline_b[i]))
                       + timedelta(days=config.MODEL_LABEL_SETTLE_DAYS) < month
                       for i in plan.pairs)
            assert all(facts.label_known_ts[i] < cutoff_ts for i in plan.pairs)
            # Every training row is before the cutoff
            assert all(facts.last_ts[i] < cutoff_ts for i in plan.pairs)
            # The pairs left out for settling late, counted by outcome, independently
            late = conn.execute(
                "SELECT p.a_resolved_yes, p.b_resolved_yes, COUNT(*) FROM pairs AS p "
                "JOIN contracts AS c ON c.ticker = p.ticker_b WHERE p.impossible = 0 "
                "AND date(c.stated_deadline, ?) < ? AND p.label_known_ts >= ? "
                "GROUP BY 1, 2", (f"+{config.MODEL_LABEL_SETTLE_DAYS} days",
                                  month.isoformat(), cutoff_ts)).fetchall()
            expected = dict.fromkeys(config.MODEL_OUTCOMES, 0)
            for a_yes, b_yes, count in late:
                expected[f"{'yes' if a_yes else 'no'}/{'yes' if b_yes else 'no'}"] = count
            assert base_run.settle_dropped[month] == expected
    finally:
        conn.close()
    assert sum(sum(counts.values()) for counts in base_run.settle_dropped.values()) > 0


def test_training_rows_are_the_buyable_hours_under_the_months_rate(base_db, facts):
    """A month's training rows are exactly its pairs' buyable hours whose draw is below its rate."""
    constants = model_lab._constants_now()
    conn = pair_db.open_read_only(base_db)
    try:
        plan = model_lab._plan(facts, date(2026, 8, 1), constants)
        training = model_lab._training_set(conn, facts, plan, constants)
        buyable = int(facts.buyable_rows[plan.pairs].sum())
        assert training.rate == pytest.approx(config.MODEL_TRAIN_MAX_ROWS / buyable)
        expected = 0
        for index in plan.pairs:
            ts, _ = model_lab._pair_rows(conn, int(facts.pair_id[index]))
            draws = model_lab._row_draws(facts.ticker_a[index], facts.ticker_b[index], ts)
            expected += int((draws < training.rate).sum())
        assert len(training.paid) == expected
        assert abs(expected - config.MODEL_TRAIN_MAX_ROWS) < 0.1 * config.MODEL_TRAIN_MAX_ROWS
        assert training.inputs.dtype == np.float32
        assert training.inputs.shape[1] == len(plan.columns)
    finally:
        conn.close()


def test_one_hot_column_of_one_event_group_is_dropped(base_run, facts):
    """The tag carried by the wide event's 45 pairs alone is no model's input; a common one is."""
    solo = [name for name in facts.columns if name.endswith("_tag_solo")]
    assert solo == ["a_tag_solo", "b_tag_solo"]
    place = facts.columns.index("a_tag_solo") - len(pair_features.SNAPSHOT_COLUMNS)
    carriers = np.flatnonzero(facts.pair_inputs[:, place] > 0.5)
    assert len(carriers) == 45 and len(set(facts.group[carriers].tolist())) == 1
    for (columns,) in _rows(base_run.predictions_file, "SELECT columns FROM months"):
        names = json.loads(columns)
        assert "a_tag_solo" not in names and "b_tag_solo" not in names
        assert "a_tag_btc" in names
    import joblib
    for _, file, *_ in base_run.final_models:
        held = joblib.load(base_run.out_dir / file)
        assert "a_tag_solo" not in held["columns"] and "a_tag_btc" in held["columns"]


def test_no_calibration_group_has_a_row_in_the_first_fit(base_db, facts, monkeypatch):
    """The groups kept back are the newest, hold their share, and none is in the first fit."""
    constants = model_lab._constants_now()
    conn = pair_db.open_read_only(base_db)
    try:
        plan = model_lab._plan(facts, date(2026, 7, 1), constants)
        training = model_lab._training_set(conn, facts, plan, constants)
    finally:
        conn.close()
    assert training.calibrated
    held_groups = set(facts.group[training.pair[training.held]].tolist())
    fit_groups = set(facts.group[training.pair[~training.held]].tolist())
    assert held_groups and not held_groups & fit_groups
    assert len(held_groups) == plan.calibration_events >= config.MODEL_MIN_CALIBRATION_EVENTS
    held_pairs = [i for i in plan.pairs if plan.held_groups[facts.group[i]]]
    assert len(held_pairs) >= config.MODEL_CALIBRATION_SHARE * len(plan.pairs)
    newest = {}
    for i in plan.pairs:
        group = int(facts.group[i])
        newest[group] = max(newest.get(group, 0), int(facts.deadline_b[i]))
    assert min(newest[g] for g in held_groups) >= max(
        newest[g] for g in set(newest) - held_groups)

    # The first fit sees exactly the rows of the groups not kept back
    from sklearn.base import BaseEstimator, ClassifierMixin

    class Recorder(ClassifierMixin, BaseEstimator):
        """A stand-in model that records the rows it is fitted on."""

        def fit(self, inputs, outcomes):
            """Record the rows."""
            self.seen_ = inputs.copy()
            self.classes_ = np.array([0, 1])
            return self

        def predict_proba(self, inputs):
            """Forecast from the first column, so calibration has something to fit."""
            score = 1 / (1 + np.exp(-np.nan_to_num(inputs[:, 0])))
            return np.column_stack([1 - score, score])

        def predict(self, inputs):
            """The likelier outcome of each row."""
            return (self.predict_proba(inputs)[:, 1] > 0.5).astype(int)

    monkeypatch.setattr(model_lab, "_estimator", lambda kind, constants: Recorder())
    model, _ = model_lab._fit("logit", training, constants)
    np.testing.assert_array_equal(model.estimator.estimator.seen_,
                                  training.inputs[~training.held])
    assert len(model.calibrated_classifiers_) == 1


def test_groups_with_no_buyable_hour_on_either_side_leave_the_month_uncalibrated(base_db, facts):
    """Kept-back groups with no training hour, or groups to learn from with none: uncalibrated, no crash."""
    constants = model_lab._constants_now()
    conn = pair_db.open_read_only(base_db)
    try:
        plan = model_lab._plan(facts, date(2026, 7, 1), constants)
        assert plan.why_uncalibrated is None
        in_plan = np.zeros(len(facts.groups), dtype=bool)
        in_plan[facts.group[plan.pairs]] = True
        # Kept back: only groups the plan has no pair on (so no training hour),
        # then every group the plan has (so none left to learn from)
        for held_groups, words in ((~in_plan, "kept back to calibrate it have no hour"),
                                   (in_plan, "it would learn from have no hour")):
            training = model_lab._training_set(conn, facts, replace(plan, held_groups=held_groups),
                                               constants)
            assert not training.calibrated and words in training.why_uncalibrated
            assert not training.held.any()
    finally:
        conn.close()


# ── The forecasts kept ─────────────────────────────────────────────────────────

def test_every_forecast_comes_from_its_own_months_model(base_run):
    """Every kept forecast's key is its row's month model's key, and every row has one per kind."""
    path = base_run.predictions_file
    assert _rows(path, "SELECT COUNT(*) FROM forecasts AS f JOIN test_rows AS t "
                       "ON t.ticker_a = f.ticker_a AND t.ticker_b = f.ticker_b AND t.ts = f.ts "
                       "JOIN months AS m ON m.kind = f.kind AND m.month = t.month "
                       "WHERE m.key <> f.key")[0][0] == 0
    (rows,), = _rows(path, "SELECT COUNT(*) FROM test_rows")
    for kind in config.MODEL_KINDS:
        (count,), = _rows(path, "SELECT COUNT(*) FROM forecasts WHERE kind = ?", (kind,))
        assert count == rows == base_run.rows_scored[kind]
    months = _rows(path, "SELECT kind, month, key, model_file FROM months")
    assert len(months) == len(config.MODEL_KINDS) * len(base_run.tested_months)
    import joblib
    for kind, month, key, model_file in months:
        held = joblib.load(base_run.out_dir / config.MODEL_WALK_FORWARD_DIRNAME / model_file)
        assert (held["kind"], held["month"], held["key"]) == (kind, month, key)
        assert model_file == f"{kind}-{month}-{key[:16]}.joblib"
    # A test row is a buyable hour
    assert _rows(path, "SELECT COUNT(*) FROM test_rows WHERE test = 1 AND buyable = 0")[0][0] == 0


def test_first_buys_are_each_pairs_first_hour_above_break_even(base_run):
    """Each kind's first buy of a pair is its earliest test hour whose forecast beat break-even."""
    path = base_run.predictions_file
    for kind in config.MODEL_KINDS:
        rows = model_lab.scored_rows(path, kind, 0, "all")
        buy = model_lab.would_buy(rows.p, rows.break_even)
        first = {}
        for place in np.flatnonzero(buy):
            first.setdefault(rows.tickers[rows.pair[place]], (int(rows.ts[place]),
                                                              float(rows.p[place])))
        held = {(a, b): (ts, p) for a, b, ts, p in _rows(
            path, "SELECT ticker_a, ticker_b, ts, p FROM first_buys WHERE kind = ?", (kind,))}
        assert held == first
        check = base_run.entry_check[kind]["all"]
        assert check["bought"] == len(first)


def test_the_entry_check_counts_a_pair_open_at_a_monday_checkpoint_as_monday_eligible(base_run):
    """A test pair with a row at a Monday checkpoint, buyable or not, is Monday-eligible; the rest are short-lived."""
    pairs = _rows(base_run.predictions_file,
                  "SELECT ticker_a, ticker_b, MAX(monday), MAX(test * monday) FROM test_rows "
                  "GROUP BY ticker_a, ticker_b HAVING MAX(test) = 1")
    monday = {(a, b) for a, b, at_monday, _ in pairs if at_monday}
    # Some pairs are open at a Monday checkpoint without being buyable at one:
    # the rule counts them as Monday-eligible
    assert any(at_monday and not buyable_then for _, _, at_monday, buyable_then in pairs)
    for kind, check in base_run.entry_check.items():
        assert check["all"]["pairs"] == len(pairs), kind
        assert check["monday_eligible"]["pairs"] == len(monday), kind
        assert check["short_lived"]["pairs"] == len(pairs) - len(monday), kind


def test_readers_give_the_test_hours_and_the_daily_hours(base_db, base_run, facts):
    """scored_rows gives test hours with the database's asks; daily_forecasts the checkpoint hours."""
    path = base_run.predictions_file
    test_pair = {(a, b) for a, b, d in zip(facts.ticker_a, facts.ticker_b, facts.deadline_b,
                                           strict=True)
                 if date.fromordinal(int(d)) + timedelta(days=config.MODEL_LABEL_SETTLE_DAYS)
                 <= facts.data_through}
    rows = model_lab.scored_rows(path, "logit", _ts(date(2026, 6, 1)), "all")
    assert set(rows.tickers) <= test_pair
    assert rows.ts.min() >= _ts(date(2026, 6, 1))
    assert len(rows.p) == sum(entry[3] for entry in base_run.history["logit"]
                              if entry[0] >= date(2026, 6, 1))
    conn = pair_db.open_read_only(base_db)
    try:
        for place in range(0, len(rows.p), 997):
            a, b = rows.tickers[rows.pair[place]]
            found = conn.execute(
                "SELECT s.a_yes_ask, s.a_no_ask, s.b_yes_ask, s.b_no_ask, s.break_even "
                "FROM snapshots AS s JOIN pairs AS p ON p.pair_id = s.pair_id "
                "WHERE p.ticker_a = ? AND p.ticker_b = ? AND s.ts = ?",
                (a, b, int(rows.ts[place]))).fetchone()
            assert rows.asks[place].tolist() == list(found[:4])
            assert rows.break_even[place] == found[4]
    finally:
        conn.close()
    monday = model_lab.scored_rows(path, "logit", 0, "monday")
    assert len(monday.p) and all(
        datetime.fromtimestamp(int(ts), UTC).astimezone(config.SCHEDULED_RUN.zone()).weekday()
        == config.SCHEDULED_RUN.weekday
        for ts in monday.ts)
    daily = model_lab.daily_forecasts(path, "logit")
    checkpoints = {ts for ts, _ in model_lab._checkpoints(_FIRST_MONTH, facts.data_through)}
    assert daily and {ts for _, _, ts in daily} <= checkpoints
    # Pairs that are not test pairs have checkpoint rows too
    assert {(a, b) for a, b, _ in daily} - test_pair
    with pytest.raises(ValueError):
        model_lab.scored_rows(path, "logit", 0, "weekly")
    with pytest.raises(model_lab.ModelLabError):
        model_lab.daily_forecasts(path.with_name("missing.sqlite"), "logit")


def test_every_daily_checkpoint_across_both_clock_changes_finds_its_row(base_run):
    """The long pair has a forecast at every day's 9am Pacific, 1 Mar to 4 Nov 2026."""
    hours_utc = set()
    for kind in config.MODEL_KINDS:
        daily = model_lab.daily_forecasts(base_run.predictions_file, kind)
        day = fixture.LONG_OPEN
        while day <= fixture.LONG_DEADLINES[0]:
            moment = config.SCHEDULED_RUN.instant(day)
            assert (fixture.LONG_A, fixture.LONG_B, int(moment.timestamp())) in daily, day
            hours_utc.add((day < date(2026, 3, 8) or day >= date(2026, 11, 1), moment.hour))
            day += timedelta(days=1)
    # 17:00 UTC in winter time, 16:00 UTC in summer time
    assert hours_utc == {(True, 17), (False, 16)}


# ── Reuse ──────────────────────────────────────────────────────────────────────

def test_a_second_run_with_nothing_changed_trains_and_scores_nothing(base_db, base_run,
                                                                     tmp_path):
    """Running again on the same database reuses every model and keeps every forecast."""
    out = _copy_models(base_run, tmp_path / "models")
    again = model_lab.train(base_db, out, log_file=tmp_path / "lab.log")
    assert all(months == () for months in again.months_trained.values())
    assert all(months == base_run.tested_months for months in again.months_reused.values())
    assert all(count == 0 for count in again.rows_scored.values())
    assert again.finals_trained == ()
    assert again.final_models == base_run.final_models
    for name in ("entry_check", "calibration", "importance", "history", "settle_dropped",
                 "first_month", "data_through", "not_trained"):
        assert getattr(again, name) == getattr(base_run, name), name


def test_changing_one_setting_rekeys_every_month_of_its_kind(base_db, base_run, tmp_path,
                                                            monkeypatch):
    """A new logit setting trains every logit month again and leaves no old-key forecast."""
    out = _copy_models(base_run, tmp_path / "models")
    before = {(kind, month): key for kind, month, key in _rows(
        base_run.predictions_file, "SELECT kind, month, key FROM months")}
    params = json.loads(json.dumps(config.MODEL_PARAMS))
    params["logit"]["C"] = 0.5
    monkeypatch.setattr(config, "MODEL_PARAMS", params)
    again = model_lab.train(base_db, out, log_file=tmp_path / "lab.log")
    assert again.months_trained["logit"] == base_run.tested_months
    assert again.finals_trained == ("logit",)
    for kind in config.MODEL_KINDS[1:]:
        assert again.months_trained[kind] == () and again.rows_scored[kind] == 0
    after = {(kind, month): key for kind, month, key in _rows(
        again.predictions_file, "SELECT kind, month, key FROM months")}
    for (kind, month), key in after.items():
        assert (key != before[(kind, month)]) == (kind == "logit")
    for table in ("forecasts", "first_buys"):
        stale = _rows(again.predictions_file,
                      f"SELECT COUNT(*) FROM {table} AS f WHERE NOT EXISTS (SELECT 1 FROM "
                      "months AS m WHERE m.kind = f.kind AND m.key = f.key)")
        assert stale[0][0] == 0, table
    # The manifest only gains: the old four entries, then the new logit file
    manifest = json.loads((out / config.MODEL_MANIFEST_FILENAME).read_text())
    assert [entry["file"] for entry in manifest["models"]] == (
        [file for _, file, *_ in base_run.final_models] + [again.final_models[0][1]])


def test_a_run_after_the_database_gains_test_pairs_scores_only_their_rows(extra_db, base_run,
                                                                         tmp_path):
    """New test pairs that train no month are the only rows forecast again."""
    out = _copy_models(base_run, tmp_path / "models")
    again = model_lab.train(extra_db, out, log_file=tmp_path / "lab.log")
    assert all(months == () for months in again.months_trained.values())
    (new_rows,), = _rows(again.predictions_file,
                         "SELECT COUNT(*) FROM test_rows WHERE ticker_a LIKE 'KXEXTRA-%'")
    assert new_rows > 0
    assert again.rows_scored == dict.fromkeys(config.MODEL_KINDS, new_rows)
    (tested,), = _rows(again.predictions_file, "SELECT COUNT(*) FROM test_rows WHERE test = 1 "
                                               "AND ticker_a LIKE 'KXEXTRA-%'")
    assert tested > 0


def test_a_kind_that_cannot_load_its_library_is_not_trained(base_db, base_run, tmp_path,
                                                           monkeypatch):
    """A kind whose library is missing has no results and nothing kept; the others go on."""
    out = _copy_models(base_run, tmp_path / "models")
    monkeypatch.setattr(model_lab, "_libraries_missing",
                        lambda kinds: {"xgboost": "ModuleNotFoundError: no xgboost"})
    run = model_lab.train(base_db, out, log_file=tmp_path / "lab.log")
    assert set(run.not_trained) == {"xgboost"}
    assert "XGBoost" in run.not_trained["xgboost"]
    assert [kind for kind, *_ in run.final_models] == ["logit", "random_forest",
                                                       "neural_network"]
    assert "xgboost" not in run.history and "xgboost" not in run.entry_check
    for table in ("months", "forecasts", "first_buys", "finals"):
        assert _rows(run.predictions_file,
                     f"SELECT COUNT(*) FROM {table} WHERE kind = 'xgboost'")[0][0] == 0


def test_no_month_with_enough_pairs_trains_nothing_and_writes_nothing(base_db, tmp_path,
                                                                     monkeypatch):
    """With gates no month passes, every kind is not trained, with the reason, and no file is written."""
    monkeypatch.setattr(config, "MODEL_MIN_TRAIN_PAIRS", 100_000)
    out = tmp_path / "models"
    run = model_lab.train(base_db, out, log_file=tmp_path / "lab.log")
    assert run.final_models == () and run.predictions_file is None
    assert set(run.not_trained) == set(config.MODEL_KINDS)
    assert all("at least 100000 on at least" in reason for reason in run.not_trained.values())
    assert not out.exists()


def _ended_process_number() -> int:
    """The process number of a Python process that has started and ended."""
    process = subprocess.Popen([sys.executable, "-c", "pass"])
    process.wait()
    return process.pid


def test_a_run_removes_the_temporary_files_a_stopped_run_left(base_db, base_run, tmp_path):
    """Each of a run's own temporary files whose process has ended is removed; any other file is left."""
    out = _copy_models(base_run, tmp_path / "models")
    ended = _ended_process_number()
    left = [out / f".{config.MODEL_PREDICTIONS_FILENAME}.{ended}.tmp",
            out / f".logit.joblib.{ended}.tmp",
            out / f".{config.MODEL_MANIFEST_FILENAME}.{ended}.tmp",
            out / config.MODEL_WALK_FORWARD_DIRNAME / f".logit-2026-03-0123456789abcdef.joblib."
                                                      f"{ended}.tmp"]
    # pytest's own parent process is still running
    running = out / f".xgboost.joblib.{os.getppid()}.tmp"
    # Named as a temporary file, but not one a training run writes: a folder
    # named by --out may hold other programs' files
    others = [out / f".notes.txt.{ended}.tmp",
              out / config.MODEL_WALK_FORWARD_DIRNAME / f".logit-2026-03.joblib.{ended}.tmp"]
    for path in [*left, running, *others]:
        path.write_bytes(b"part of a file")
    model_lab.train(base_db, out, log_file=tmp_path / "lab.log")
    assert [path.name for path in left if path.exists()] == []
    assert running.exists()
    assert all(path.exists() for path in others)


def test_a_second_run_on_a_folder_another_run_holds_refuses_at_once(base_db, base_run, tmp_path):
    """While one run holds the models folder, a second refuses and changes nothing there."""
    out = _copy_models(base_run, tmp_path / "models")
    before = {path.name: path.read_bytes() for path in out.iterdir() if path.is_file()}
    with model_lab._models_folder_lock(out):
        with pytest.raises(model_lab.ModelLabError, match="another training run is writing"):
            model_lab.train(base_db, out, log_file=tmp_path / "lab.log")
    assert {path.name: path.read_bytes() for path in out.iterdir() if path.is_file()} == before
    # Given back when the first run's block ends
    with model_lab._models_folder_lock(out):
        pass


def test_an_unreadable_manifest_is_kept_aside_under_a_name_of_its_own(tmp_path, monkeypatch):
    """Each unreadable manifest is kept under its own name; one that cannot be moved aside stops the run."""
    out = tmp_path / "models"
    out.mkdir()
    entry = config.model_entry_from_obj(
        _entry_json("logit", datetime(2026, 12, 2, 8, 0, 0, tzinfo=UTC), "a" * 64))
    manifest = out / config.MODEL_MANIFEST_FILENAME
    for text in ("BROKEN ONE", "BROKEN TWO"):
        manifest.write_text(text, encoding="utf-8")
        model_lab._add_to_manifest(out, [entry])
    kept = sorted(out.glob(f"{config.MODEL_MANIFEST_FILENAME}.unreadable-*"))
    assert sorted(path.read_text(encoding="utf-8") for path in kept) == ["BROKEN ONE",
                                                                          "BROKEN TWO"]
    assert json.loads(manifest.read_text(encoding="utf-8"))["models"] == [
        config.model_entry_to_json(entry)]
    real_replace = os.replace

    def refuse_to_move_aside(source, target):
        """os.replace, refusing to move the manifest aside."""
        if ".unreadable-" in Path(target).name:
            raise PermissionError("not allowed")
        return real_replace(source, target)

    manifest.write_text("BROKEN THREE", encoding="utf-8")
    monkeypatch.setattr(model_lab.os, "replace", refuse_to_move_aside)
    with pytest.raises(model_lab.ModelLabError, match="cannot be moved aside"):
        model_lab._add_to_manifest(out, [entry])
    assert manifest.read_text(encoding="utf-8") == "BROKEN THREE"


# ── Final models, the log and the process ─────────────────────────────────────

def test_final_model_files_are_named_hashed_and_hold_what_a_run_needs(base_run, facts):
    """Each final file's name, SHA-256 and contents, and its manifest entry."""
    import joblib
    assert [kind for kind, *_ in base_run.final_models] == list(config.MODEL_KINDS)
    manifest = json.loads((base_run.out_dir / config.MODEL_MANIFEST_FILENAME).read_text())
    assert manifest["format"] == config.MODEL_MANIFEST_FORMAT
    entries = {entry["file"]: entry for entry in manifest["models"]}
    for kind, file, digest, trained_at, data_through in base_run.final_models:
        match = config.MODEL_FILE_PATTERN.fullmatch(file)
        assert match and match["kind"] == kind and match["prefix"] == digest[:8]
        assert match["moment"] == trained_at.strftime("%Y%m%dT%H%M%SZ")
        assert trained_at.tzinfo is UTC and data_through == fixture.DATA_THROUGH
        path = base_run.out_dir / file
        assert hashlib.sha256(path.read_bytes()).hexdigest() == digest
        config.ModelPin(kind=kind, file=file, digest=digest)
        held = joblib.load(path)
        assert held["format"] == config.MODEL_FILE_FORMAT and held["kind"] == kind
        assert held["pair_data_format"] == config.PAIR_DATA_FORMAT
        assert held["data_through"] == fixture.DATA_THROUGH.isoformat()
        assert held["trained_at"] == trained_at.strftime(config.MODEL_MOMENT_FORMAT)
        assert held["versions"] == config.installed_model_libraries()
        assert set(held["onehot"]) == {name for name in held["columns"]
                                       if name in facts.onehot_map}
        assert held["onehot"]["a_tag_btc"] == ("tag", "a", "BTC")
        # Every kind reads every column in the base run
        assert held["column_method"] == "full"
        assert held["history"] == [[entry[0].isoformat(), *entry[1:]]
                                   for entry in base_run.history[kind]]
        assert held["columns"][:len(pair_features.SNAPSHOT_COLUMNS)] == list(
            pair_features.SNAPSHOT_COLUMNS)
        rows = np.zeros((3, len(held["columns"])), dtype=np.float32)
        forecasts = held["model"].predict_proba(rows)[:, 1]
        assert ((forecasts >= 0) & (forecasts <= 1)).all()
        entry = entries[file]
        # The made-up database's signal is learnable: every kind beats a coin
        assert entry["scores"]["accuracy_ratio"] > 0.1, kind
        assert entry == config.model_entry_to_json(config.ModelEntry(
            kind=kind, file=file, digest=digest, trained_at=trained_at,
            data_through=data_through, versions=tuple(config.installed_model_libraries().items()),
            tested_months=len(base_run.tested_months), first_month=_FIRST_MONTH,
            accuracy_ratio=entry["scores"]["accuracy_ratio"],
            brier_score=entry["scores"]["brier_score"],
            test_hours=sum(month[3] for month in base_run.history[kind]),
            training_pairs=held["training_pairs"], training_events=held["training_events"],
            calibration_events=held["calibration_events"], calibrated=held["calibrated"],
            column_method="full", column_count=len(held["columns"])))
    assert len(entries) == len(config.MODEL_KINDS)


def test_installed_model_libraries_names_python_and_each_library():
    """The versions read are Python's and each library's, in order."""
    versions = config.installed_model_libraries()
    assert list(versions) == ["python", *config.MODEL_LIBRARIES]
    import sklearn
    import xgboost
    assert versions["sklearn"] == sklearn.__version__
    assert versions["xgboost"] == xgboost.__version__


def test_the_log_names_the_start_each_month_and_the_finish(base_run, base_db, tmp_path):
    """The log file holds the start, one line per month and kind, and the finish or failure."""
    text = (base_run.out_dir.parent / "lab.log").read_text()
    assert "Model training: reading" in text and "Model training finished" in text
    for month in base_run.tested_months:
        assert f"Logit {month:%Y-%m} trained" in text
    broken = tmp_path / "broken.sqlite"
    broken.write_bytes(b"not a database")
    with pytest.raises(pair_db.PairDataError):
        model_lab.train(broken, tmp_path / "models", log_file=tmp_path / "failed.log")
    assert "Model training failed" in (tmp_path / "failed.log").read_text()


def test_month_rows_sample_the_test_hours_by_the_draw(base_db, facts):
    """With fewer allowed than a month's test hours, the sample is the hours drawn below the rate."""
    constants = replace(model_lab._constants_now(), test_sample_rows=500)
    test_pair = (facts.deadline_b + config.MODEL_LABEL_SETTLE_DAYS
                 <= facts.data_through.toordinal())
    conn = pair_db.open_read_only(base_db)
    try:
        rows = model_lab._month_rows(conn, facts, date(2026, 7, 1), test_pair, constants)
    finally:
        conn.close()
    tested = int(rows.test.sum())
    rate = 500 / tested
    assert tested > 500
    for place in range(len(rows.pair)):
        index = int(rows.pair[place])
        drawn = model_lab.row_draw(facts.ticker_a[index], facts.ticker_b[index],
                                   int(rows.ts[place])) < rate
        assert rows.sampled[place] == (bool(rows.test[place]) and drawn)
    assert rows.buyable[rows.test].all()


def test_constants_out_of_range_are_refused(monkeypatch):
    """A MODEL_PARAMS without every kind, or a share outside 0 to 1, is refused."""
    monkeypatch.setattr(config, "MODEL_PARAMS", {"logit": {}})
    with pytest.raises(ValueError):
        model_lab._constants_now()
    monkeypatch.setattr(config, "MODEL_PARAMS", _SMALL["MODEL_PARAMS"])
    monkeypatch.setattr(config, "MODEL_CALIBRATION_SHARE", 1.5)
    with pytest.raises(ValueError):
        model_lab._constants_now()


def test_train_in_process_returns_what_train_returns(base_db, base_run, tmp_path):
    """A run in its own process finds exactly what the run in this process found."""
    other = model_lab.train_in_process(base_db, tmp_path / "models",
                                       log_file=tmp_path / "lab.log")
    assert isinstance(other, model_lab.TrainingRun), other
    for name in ("entry_check", "calibration", "importance", "history", "settle_dropped",
                 "first_month", "data_through", "not_trained", "tested_months",
                 "months_trained", "rows_scored", "columns_used"):
        assert getattr(other, name) == getattr(base_run, name), name
    assert [(kind, data_through) for kind, _, _, _, data_through in other.final_models] == [
        (kind, data_through) for kind, _, _, _, data_through in base_run.final_models]
    assert other.out_dir == tmp_path / "models"


def test_train_in_process_says_why_it_failed(tmp_path):
    """A failure in the training process comes back as one line."""
    broken = tmp_path / "broken.sqlite"
    broken.write_bytes(b"not a database")
    result = model_lab.train_in_process(broken, tmp_path / "models",
                                        log_file=tmp_path / "lab.log")
    assert isinstance(result, str) and result.startswith("the training failed: PairDataError")


# ── Each kind's own columns ────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def spread_run(base_db, base_run, tmp_path_factory) -> model_lab.TrainingRun:
    """The base run's models folder trained again with each kind's columns as config.py ships them."""
    folder = tmp_path_factory.mktemp("lab_spread")
    out = _copy_models(base_run, folder / "models")
    with pytest.MonkeyPatch.context() as patcher:
        patcher.setattr(config, "MODEL_FEATURE_SELECTION", dict(_SHIPPED_SELECTION))
        return model_lab.train(base_db, out, log_file=folder / "lab.log")


def _key_before_columns(kind: str, label: str, training, constants, versions: dict) -> str:
    """
    A model's key as it was worked out before kinds chose their columns.

    Args:
        kind (str): The kind.
        label (str): Its month (YYYY-MM) or "final <last day of data>".
        training: The month's training set (model_lab._TrainingSet).
        constants: The run's constants (model_lab._Constants).
        versions (dict): The installed library versions.

    Returns:
        str: The SHA-256 of the seven parts, each followed by a zero byte.
    """
    digest = hashlib.sha256()
    for part in (kind, label, json.dumps(constants.params[kind], sort_keys=True),
                 str(constants.seed), training.digest, json.dumps(versions, sort_keys=True),
                 config.MODEL_FILE_FORMAT):
        digest.update(part.encode())
        digest.update(b"\x00")
    return digest.hexdigest()


def _forecasts(run: model_lab.TrainingRun, kind: str) -> dict[tuple[str, str, int], float]:
    """Every forecast of one kind a run kept, by (ticker A, ticker B, hour)."""
    return {(a, b, ts): p for a, b, ts, p in _rows(
        run.predictions_file, "SELECT ticker_a, ticker_b, ts, p FROM forecasts WHERE kind = ?",
        (kind,))}


def _month_keys(run: model_lab.TrainingRun) -> dict[tuple[str, str], tuple[str, list[str]]]:
    """Each kind and month's model key and input columns, from a run's months table."""
    return {(kind, month): (key, json.loads(columns)) for kind, month, key, columns in _rows(
        run.predictions_file, "SELECT kind, month, key, columns FROM months")}


def test_config_ships_the_neural_network_on_the_spread_alone():
    """The experiment's one recommended change: the neural network reads gate_mid_spread only."""
    assert _SHIPPED_SELECTION == {"logit": "full", "random_forest": "full", "xgboost": "full",
                                  "neural_network": "spread_only"}
    assert config.MODEL_SPREAD_ONLY_COLUMNS == ("gate_mid_spread",)
    assert config.MODEL_COLUMN_METHODS == ("full", "spread_only")


def test_full_kinds_keep_the_keys_they_had_before_kinds_chose_columns(base_db, base_run, facts):
    """Every "full" month and final key is the seven-part key of before, so nothing retrains."""
    constants = model_lab._constants_now()
    versions = config.installed_model_libraries()
    stored = _month_keys(base_run)
    finals = dict(_rows(base_run.predictions_file, "SELECT kind, key FROM finals"))
    conn = pair_db.open_read_only(base_db)
    try:
        for month in base_run.tested_months:
            plan = model_lab._plan(facts, month, constants)
            training = model_lab._training_set(conn, facts, plan, constants)
            label = model_lab._month_text(month)
            for kind in config.MODEL_KINDS:
                old = _key_before_columns(kind, label, training, constants, versions)
                assert model_lab._model_key(kind, label, training, constants, versions) == old
                assert stored[(kind, label)] == (old, list(plan.columns))
            assert [base_run.columns_used[kind][base_run.tested_months.index(month)]
                    for kind in config.MODEL_KINDS] == [len(plan.columns)] * 4
        plan = model_lab._plan(facts, facts.data_through + timedelta(days=1), constants)
        training = model_lab._training_set(conn, facts, plan, constants)
        label = f"final {facts.data_through.isoformat()}"
        for kind in config.MODEL_KINDS:
            assert finals[kind] == _key_before_columns(kind, label, training, constants,
                                                       versions)
    finally:
        conn.close()


def test_a_changed_method_retrains_only_its_kind(base_run, spread_run):
    """Moving the neural network to the spread alone re-keys only its months; the rest keep their forecasts."""
    assert spread_run.months_trained["neural_network"] == base_run.tested_months
    assert spread_run.finals_trained == ("neural_network",)
    for kind in config.MODEL_KINDS[:3]:
        assert spread_run.months_trained[kind] == () and spread_run.rows_scored[kind] == 0
        assert spread_run.months_reused[kind] == base_run.tested_months
        assert _forecasts(spread_run, kind) == _forecasts(base_run, kind), kind
        assert spread_run.history[kind] == base_run.history[kind]
        assert spread_run.columns_used[kind] == base_run.columns_used[kind]
    before, after = _month_keys(base_run), _month_keys(spread_run)
    assert set(before) == set(after)
    for (kind, month), (key, _) in after.items():
        assert (key != before[(kind, month)][0]) == (kind == "neural_network"), (kind, month)
    assert set(_forecasts(spread_run, "neural_network")) == set(
        _forecasts(base_run, "neural_network"))
    # The base run's four files, then the new neural network file: the manifest only gains
    manifest = json.loads((spread_run.out_dir / config.MODEL_MANIFEST_FILENAME).read_text())
    assert [entry["file"] for entry in manifest["models"]] == (
        [file for _, file, *_ in base_run.final_models] + [spread_run.final_models[3][1]])


def test_a_spread_only_kind_s_files_and_tables_hold_its_one_column(spread_run):
    """The neural network's month files, months table, final file and manifest entry each name gate_mid_spread alone."""
    import joblib
    keys = _month_keys(spread_run)
    for month in spread_run.tested_months:
        key, columns = keys[("neural_network", model_lab._month_text(month))]
        assert columns == ["gate_mid_spread"]
        held = joblib.load(model_lab._month_file(spread_run.out_dir, "neural_network", month,
                                                 key))
        assert held["columns"] == ["gate_mid_spread"] and held["key"] == key
        forecasts = held["model"].predict_proba(np.full((4, 1), 0.1, dtype=np.float32))[:, 1]
        assert ((forecasts >= 0) & (forecasts <= 1)).all()
    assert spread_run.columns_used["neural_network"] == (1,) * len(spread_run.tested_months)
    kind, file, digest, *_ = spread_run.final_models[3]
    assert kind == "neural_network"
    final = joblib.load(spread_run.out_dir / file)
    assert final["columns"] == ["gate_mid_spread"] and final["onehot"] == {}
    assert final["column_method"] == "spread_only" and final["column_count"] == 1
    assert set(spread_run.importance.get("neural_network", (("gate_mid_spread", 1.0),))) <= {
        ("gate_mid_spread", 1.0)}
    manifest = json.loads((spread_run.out_dir / config.MODEL_MANIFEST_FILENAME).read_text())
    entry = next(obj for obj in manifest["models"] if obj["file"] == file)
    assert entry["training"]["column_method"] == "spread_only"
    assert entry["training"]["column_count"] == 1
    # The other kinds' final files are the base run's, reused
    for kind, file, *_ in spread_run.final_models[:3]:
        assert joblib.load(spread_run.out_dir / file)["column_method"] == "full", kind


def test_a_spread_only_forecast_is_its_month_model_fitted_on_that_column(base_db, spread_run,
                                                                         facts):
    """A month's neural network forecasts equal a fit on the month's training rows' gate_mid_spread alone, to the last bit."""
    constants = model_lab._constants_now()
    month = spread_run.tested_months[1]
    conn = pair_db.open_read_only(base_db)
    try:
        plan = model_lab._plan(facts, month, constants)
        training = model_lab._training_set(conn, facts, plan, constants)
        test_pair = facts.deadline_b + constants.settle_days <= facts.data_through.toordinal()
        rows = model_lab._month_rows(conn, facts, month, test_pair, constants)
    finally:
        conn.close()
    place = plan.columns.index("gate_mid_spread")
    one = replace(training, plan=replace(plan, columns=("gate_mid_spread",),
                                         column_index=plan.column_index[[place]]),
                  inputs=np.ascontiguousarray(training.inputs[:, [place]]))
    model, _ = model_lab._fit("neural_network", one, constants)
    expected = model_lab._forecast(
        model, rows.inputs[:, [list(facts.columns).index("gate_mid_spread")]])
    kept = _forecasts(spread_run, "neural_network")
    got = np.array([kept[(facts.ticker_a[int(pair)], facts.ticker_b[int(pair)], int(ts))]
                    for pair, ts in zip(rows.pair, rows.ts, strict=True)])
    assert len(got) > 0
    np.testing.assert_array_equal(got, expected)


def test_a_kept_one_column_model_forecasts_new_rows(extra_db, spread_run, tmp_path,
                                                   monkeypatch):
    """New test pairs are forecast by the kept one-column month models, exactly as a fresh run would."""
    monkeypatch.setattr(config, "MODEL_FEATURE_SELECTION", dict(_SHIPPED_SELECTION))
    out = _copy_models(spread_run, tmp_path / "models")
    again = model_lab.train(extra_db, out, log_file=tmp_path / "lab.log")
    assert all(months == () for months in again.months_trained.values())
    (new_rows,), = _rows(again.predictions_file,
                         "SELECT COUNT(*) FROM test_rows WHERE ticker_a LIKE 'KXEXTRA-%'")
    assert new_rows > 0 and again.rows_scored["neural_network"] == new_rows
    fresh = model_lab.train(extra_db, tmp_path / "fresh", log_file=tmp_path / "fresh.log")
    for kind in config.MODEL_KINDS:
        assert _forecasts(again, kind) == _forecasts(fresh, kind), kind
    assert again.columns_used == fresh.columns_used


def test_a_month_file_naming_a_column_the_database_lacks_is_trained_again(base_db, spread_run,
                                                                         tmp_path, monkeypatch):
    """A kept month model whose file names an unknown column is never used: that month is trained again."""
    import joblib
    monkeypatch.setattr(config, "MODEL_FEATURE_SELECTION", dict(_SHIPPED_SELECTION))
    out = _copy_models(spread_run, tmp_path / "models")
    month = spread_run.tested_months[2]
    key, _ = _month_keys(spread_run)[("neural_network", model_lab._month_text(month))]
    path = model_lab._month_file(out, "neural_network", month, key)
    held = joblib.load(path)
    held["columns"] = ["no_such_column"]
    joblib.dump(held, path)
    # Its rows lose their forecasts, so the run must read the kept file to forecast them
    conn = sqlite3.connect(out / config.MODEL_PREDICTIONS_FILENAME)
    with conn:
        conn.execute("DELETE FROM forecasts WHERE kind = 'neural_network' AND key = ?", (key,))
    conn.close()
    again = model_lab.train(base_db, out, log_file=tmp_path / "lab.log")
    assert again.months_trained["neural_network"] == (month,)
    assert joblib.load(path)["columns"] == ["gate_mid_spread"]
    assert _forecasts(again, "neural_network") == _forecasts(spread_run, "neural_network")


def test_the_one_column_final_model_passes_the_model_check(spread_run, tmp_path, monkeypatch):
    """The neural network's one-column file and its manifest entry round-trip through read_model_manifest and check_model_pin."""
    folder = _copy_models(spread_run, tmp_path / "pinned")
    monkeypatch.setattr(config, "MODELS_DIR", folder)
    for pin in _pins(spread_run):
        assert config.check_model_pin(pin) is None, pin
    entries = config.read_model_manifest()
    assert len(entries) == len(config.MODEL_KINDS) + 1
    newest = entries[0]
    assert (newest.kind, newest.file) == spread_run.final_models[3][:2]
    assert (newest.column_method, newest.column_count) == ("spread_only", 1)
    assert all(entry.column_method == "full" and entry.column_count > 1 for entry in entries[1:])
    for entry in entries:
        assert config.model_entry_from_obj(config.model_entry_to_json(entry)) == entry


@pytest.mark.parametrize("name, value, words", [
    ("MODEL_FEATURE_SELECTION", {"logit": "full", "random_forest": "full", "xgboost": "full"},
     "MODEL_FEATURE_SELECTION must name"),
    ("MODEL_FEATURE_SELECTION", {**dict.fromkeys(config.MODEL_KINDS, "full"), "svm": "full"},
     "MODEL_FEATURE_SELECTION must name"),
    ("MODEL_FEATURE_SELECTION", {**dict.fromkeys(config.MODEL_KINDS, "full"),
                                 "logit": "l1_logit"}, "MODEL_FEATURE_SELECTION must name"),
    ("MODEL_FEATURE_SELECTION", [("logit", "full")], "MODEL_FEATURE_SELECTION must name"),
    ("MODEL_SPREAD_ONLY_COLUMNS", (), "MODEL_SPREAD_ONLY_COLUMNS must be"),
    ("MODEL_SPREAD_ONLY_COLUMNS", ["gate_mid_spread"], "MODEL_SPREAD_ONLY_COLUMNS must be"),
    ("MODEL_SPREAD_ONLY_COLUMNS", ("no_such_column",), "MODEL_SPREAD_ONLY_COLUMNS must be"),
    ("MODEL_SPREAD_ONLY_COLUMNS", ("a_tag_btc",), "MODEL_SPREAD_ONLY_COLUMNS must be"),
    ("MODEL_SPREAD_ONLY_COLUMNS", ("gate_mid_spread", "gate_mid_spread"),
     "MODEL_SPREAD_ONLY_COLUMNS must be"),
], ids=["a kind missing", "an unknown kind", "an unknown method", "not a mapping",
        "no column", "a list", "an unknown column", "a one-hot column", "a column twice"])
def test_a_bad_column_choice_is_refused(name, value, words, monkeypatch):
    """_constants_now refuses each way the column choice can be wrong."""
    monkeypatch.setattr(config, name, value)
    with pytest.raises(ValueError, match=words):
        model_lab._constants_now()


def test_a_manifest_entry_records_its_column_choice_both_keys_or_neither():
    """An entry reads with both column keys or neither, and refuses one alone or a bad value."""
    moment = datetime(2026, 12, 2, 8, 0, 0, tzinfo=UTC)
    old = _entry_json("logit", moment, "a" * 64)
    assert "column_method" not in old["training"]
    entry = config.model_entry_from_obj(old)
    assert (entry.column_method, entry.column_count) == (None, None)
    assert config.model_entry_to_json(entry) == old
    new = _entry_json("neural_network", moment, "b" * 64,
                      training={**old["training"], "column_method": "spread_only", "column_count": 1})
    entry = config.model_entry_from_obj(new)
    assert (entry.column_method, entry.column_count) == ("spread_only", 1)
    assert config.model_entry_to_json(entry) == new
    for training, words in (
            ({**old["training"], "column_method": "full"}, 'training lacks "column_count"'),
            ({**old["training"], "column_count": 3}, 'training lacks "column_method"'),
            ({**new["training"], "column_method": "l1"}, "column_method must be one of"),
            ({**new["training"], "column_count": 0}, "column_count must be at least 1"),
            ({**new["training"], "column_count": True},
             "column_count must be a whole number")):
        with pytest.raises(ValueError, match=words):
            config.model_entry_from_obj({**new, "training": training})


# ── The results' layout ────────────────────────────────────────────────────────

def _empty_replay(start: date, end: date, kept: dict) -> backtester.SweepPoint:
    """
    A replay with no trades from a From month to the last day of data.

    Args:
        start (date): The From month's first day.
        end (date): The last day of data.
        kept (dict): The kept settings.

    Returns:
        backtester.SweepPoint: The replay.
    """
    return backtester.SweepPoint(
        k=_REPLAY_K, trades=[], equity_df=backtester._build_equity_curve([], start, 1_000.0,
                                                                         end_date=end),
        spread_band=(0.0, 1.0), population="all", tier_floors=False,
        size_cap=kept["size_cap"], add_to_held=False, trim_to_kelly=False, min_move=None,
        moves=None, rebalance_min_days_to_maturity=None, rebalance_days_left=None,
        rebalance_wait_days=None, rebalance_waits=None, daily_rebalance=False,
        category_k_digest=None)


def test_a_runs_results_fill_the_model_results_layout(base_run):
    """A ModelResults built from the run, with views scored by forecast_metrics, has no problem."""
    kept = dict(_KEPT)
    trained = tuple(kind for kind, *_ in base_run.final_models)
    columns = tuple(config.MODEL_NAMES[kind] for kind in trained)
    views = {}
    for start in base_run.tested_months:
        replays = {column: _empty_replay(start, base_run.data_through, kept)
                   for column in columns}
        for row_set in config.MODEL_ROW_SETS:
            metrics = {metric: {} for metric in config.MODEL_METRICS}
            for kind, column in zip(trained, columns, strict=True):
                rows = model_lab.scored_rows(base_run.predictions_file, kind, _ts(start),
                                             row_set)
                scores = model_lab.forecast_metrics(
                    rows.p, rows.paid, model_lab.would_buy(rows.p, rows.break_even),
                    rows.group, seed=1)
                for metric, cell in scores.items():
                    metrics[metric][column] = cell
            views[(start, row_set)] = backtester.ModelView(
                start=start, end=base_run.data_through, row_set=row_set, rows=len(rows.p),
                events=len(set(rows.group.tolist())), set_aside_pairs=0,
                saved_trades_set_aside=None, columns=columns, metrics=metrics,
                replays=dict(replays), trades_excluded=dict.fromkeys(columns, 0))
    results = backtester.ModelResults(
        saved_name=None, saved_model_kind=None, saved_read_on=None, kept_settings=kept,
        views=views, entry_check=base_run.entry_check, calibration=base_run.calibration,
        importance=base_run.importance, history=base_run.history,
        settle_dropped=base_run.settle_dropped, first_month=base_run.first_month,
        data_through=base_run.data_through, trained_at=base_run.trained_at,
        final_models=base_run.final_models, not_trained=base_run.not_trained)
    assert backtester.model_results_problems(results) == []
    assert {field.name for field in fields(model_lab.TrainingRun)} >= {
        "entry_check", "calibration", "importance", "history", "settle_dropped",
        "first_month", "data_through", "trained_at", "final_models", "not_trained"}
    for kind in trained:
        assert len(base_run.calibration[kind]) == config.MODEL_CALIBRATION_BINS
        assert 1 <= len(base_run.importance[kind]) <= config.MODEL_IMPORTANCE_TOP


def test_a_run_that_trains_no_kind_still_fills_the_model_results_layout(base_db, tmp_path,
                                                                        monkeypatch):
    """Months tested but no kind trained: no first month and no pairs left out, so the layout holds."""
    monkeypatch.setattr(model_lab, "_libraries_missing",
                        lambda kinds: dict.fromkeys(kinds, "ModuleNotFoundError: gone"))
    run = model_lab.train(base_db, tmp_path / "models", log_file=tmp_path / "lab.log")
    assert run.final_models == () and set(run.not_trained) == set(config.MODEL_KINDS)
    assert run.tested_months and run.first_month is None and run.settle_dropped == {}
    results = backtester.ModelResults(
        saved_name=None, saved_model_kind=None, saved_read_on=None, kept_settings=dict(_KEPT),
        views={}, entry_check=run.entry_check, calibration=run.calibration,
        importance=run.importance, history=run.history, settle_dropped=run.settle_dropped,
        first_month=run.first_month, data_through=run.data_through, trained_at=run.trained_at,
        final_models=run.final_models, not_trained=run.not_trained)
    assert backtester.model_results_problems(results) == []


def test_the_backtest_builds_the_model_results_from_a_run_s_forecasts_file(base_run):
    """The backtest's builder reads the run's forecasts file: each view scores its month's hours on, the saved settings at 1 - k x each hour's mid spread."""
    saved = replace(config.live_settings(), tier_floors=False, spread_band=(0.0, 1.0),
                    interval_discount=_REPLAY_K, size_cap=0.2)
    rule = backtester._saved_rule(saved, date(2026, 12, 17), 0.2)
    # No entries: every replay holds no trade, and the scores are the file's
    results = backtester._model_results(
        base_run, saved=rule, entries=[], saved_entries=[],
        start_date=base_run.tested_months[0], initial_balance=1_000.0, run_k=_REPLAY_K,
        series_categories=None)
    assert backtester.model_results_problems(results) == []
    trained = tuple(kind for kind, *_ in base_run.final_models)
    assert trained
    columns = (*(config.MODEL_NAMES[kind] for kind in trained), rule.name)
    assert list(results.views) == [(start, row_set) for start in base_run.tested_months
                                   for row_set in config.MODEL_ROW_SETS]
    scored = 0
    for (start, row_set), view in results.views.items():
        assert view.columns == columns
        forecasts = {}
        for kind in trained:
            # The same hours a read from the view's own month gives
            rows = model_lab.scored_rows(base_run.predictions_file, kind, _ts(start), row_set)
            forecasts[config.MODEL_NAMES[kind]] = rows.p
        names = np.array(rows.groups, dtype=object)[rows.group]
        assert (view.rows, view.events) == (len(rows.p), len(set(names.tolist())))
        scored += view.rows
        forecasts[rule.name] = np.array([
            config.time_series_profit_prob(config.time_series_mid_spread(*map(float, asks)),
                                           k=_REPLAY_K) for asks in rows.asks])
        for column, p in forecasts.items():
            want = model_lab.forecast_metrics(p, rows.paid, model_lab.would_buy(
                p, rows.break_even), names, seed=config.MODEL_SEED)
            for metric in config.MODEL_METRICS:
                if metric != "share_paid":
                    assert view.metrics[metric][column] == want[metric], (start, row_set,
                                                                          column, metric)
            assert view.metrics["share_paid"][column] == view.metrics["share_paid"][columns[0]]
    assert scored
    # The column counts come over from the run as they are
    assert results.columns_used == base_run.columns_used
    assert set(results.columns_used) == set(trained)


# ── The manifest, the model check and the command line ────────────────────────

@pytest.fixture
def models_dir(base_run, tmp_path, monkeypatch) -> Path:
    """A copy of the base run's models folder, where config.MODELS_DIR points for one test."""
    folder = _copy_models(base_run, tmp_path / "pinned")
    monkeypatch.setattr(config, "MODELS_DIR", folder)
    return folder


def _pins(run: model_lab.TrainingRun) -> list[config.ModelPin]:
    """The pin of each of a run's final model files, in config.MODEL_KINDS order."""
    return [config.ModelPin(kind=kind, file=file, digest=digest)
            for kind, file, digest, *_ in run.final_models]


def _entry_json(kind: str, moment: datetime, digest: str, /, **changes) -> dict:
    """
    A made-up manifest entry's JSON object, with some of its keys changed.

    Args:
        kind (str): The kind.
        moment (datetime): When it was trained, in UTC.
        digest (str): Its file's SHA-256.
        **changes: Keys to set in the object after it is made.

    Returns:
        dict: model_entry_to_json's object, then the changes.
    """
    entry = config.ModelEntry(
        kind=kind, file=f"{kind}-{moment:%Y%m%dT%H%M%SZ}-{digest[:8]}.joblib", digest=digest,
        trained_at=moment, data_through=date(2026, 11, 20),
        versions=tuple(config.installed_model_libraries().items()), tested_months=9,
        first_month=date(2026, 3, 1), accuracy_ratio=0.4, brier_score=0.15, test_hours=1_000,
        training_pairs=50, training_events=10, calibration_events=3, calibrated=True)
    obj = config.model_entry_to_json(entry)
    obj.update(changes)
    return obj


def _write_manifest(folder: Path, models) -> None:
    """Write a manifest holding these entries into a models folder (made if missing)."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / config.MODEL_MANIFEST_FILENAME).write_text(json.dumps(
        {"format": config.MODEL_MANIFEST_FORMAT, "models": models}), encoding="utf-8")


def test_the_models_folder_never_is_the_checkout_s(tmp_path):
    """conftest's guards point config.MODELS_DIR and model_lab's log away from the checkout's."""
    assert config.MODELS_DIR != config.PROJECT_ROOT / config.MODELS_DIRNAME
    assert config.MODELS_DIR.name == config.MODELS_DIRNAME
    assert config.MODEL_LAB_LOG_FILE == tmp_path / config.MODEL_LAB_LOG_FILENAME
    assert config.MODEL_LAB_LOG_FILE != config.PROJECT_ROOT / config.MODEL_LAB_LOG_FILENAME


def test_the_manifest_model_lab_wrote_reads_back_newest_first(base_run, models_dir):
    """read_model_manifest gives back every entry model_lab wrote, the newest first."""
    held = json.loads((models_dir / config.MODEL_MANIFEST_FILENAME).read_text())["models"]
    entries = config.read_model_manifest()
    assert len(entries) == len(held) == len(config.MODEL_KINDS)
    by_file = {obj["file"]: obj for obj in held}
    for entry in entries:
        assert config.model_entry_to_json(entry) == by_file[entry.file]
        assert config.model_entry_from_obj(by_file[entry.file]) == entry
        assert entry.trained_at.tzinfo is UTC
    stamps = [entry.trained_at for entry in entries]
    assert stamps == sorted(stamps, reverse=True)
    assert {(entry.kind, entry.file, entry.digest) for entry in entries} == {
        (pin.kind, pin.file, pin.digest) for pin in _pins(base_run)}


def test_the_manifest_keeps_good_entries_newest_first_and_skips_damaged_ones():
    """Damaged entries are skipped; of two trained in the same second, the later listed is first."""
    older = datetime(2026, 12, 1, 8, 0, 0, tzinfo=UTC)
    newer = datetime(2026, 12, 2, 8, 0, 0, tzinfo=UTC)
    first, second, third = _entry_json("logit", newer, "a" * 64), _entry_json(
        "xgboost", newer, "b" * 64), _entry_json("logit", older, "c" * 64)
    damaged = [
        "an entry", [1, 2], None,
        _entry_json("logit", older, "d" * 64, digest="D" * 64),
        _entry_json("logit", older, "e" * 64, trained_at="2026-12-01T08:00:01Z"),
        _entry_json("logit", older, "f" * 64, kind="svm"),
        _entry_json("logit", older, "1" * 64, extra=1),
        {key: value for key, value in _entry_json("logit", older, "2" * 64).items()
         if key != "versions"},
        _entry_json("logit", older, "3" * 64, versions={"numpy": 2}),
        _entry_json("logit", older, "4" * 64, data_through="20261120"),
        _entry_json("logit", older, "5" * 64,
                    scores={**third["scores"], "accuracy_ratio": 1.5}),
        _entry_json("logit", older, "6" * 64,
                    scores={**third["scores"], "brier_score": float("nan")}),
        _entry_json("logit", older, "7" * 64, scores={**third["scores"], "test_hours": True}),
        _entry_json("logit", older, "8" * 64,
                    training={**third["training"], "calibrated": 1}),
        _entry_json("logit", older, "9" * 64, training={**third["training"], "pairs": -1}),
    ]
    _write_manifest(config.MODELS_DIR, [third, *damaged[:5], first, *damaged[5:], second])
    entries = config.read_model_manifest()
    assert [config.model_entry_to_json(entry) for entry in entries] == [second, first, third]


@pytest.mark.parametrize("text", [
    None, b"\xff\xfe not UTF-8", "not JSON", "[1, 2]",
    json.dumps({"format": "model-manifest-v0", "models": []}),
    json.dumps({"format": config.MODEL_MANIFEST_FORMAT, "models": {"a": 1}}),
    "[" * 100_000], ids=["missing", "not UTF-8", "not JSON", "a list", "another format",
                         "models not a list", "nested too deeply"])
def test_a_missing_or_damaged_manifest_lists_nothing(text):
    """A manifest that is missing, cannot be read or is not of this format lists nothing, and raises nothing."""
    path = config.MODELS_DIR / config.MODEL_MANIFEST_FILENAME
    if text is not None:
        config.MODELS_DIR.mkdir(parents=True)
        if isinstance(text, bytes):
            path.write_bytes(text)
        else:
            path.write_text(text, encoding="utf-8")
    assert config.read_model_manifest() == ()


def test_a_folder_in_the_manifest_s_place_lists_nothing():
    """A folder where the manifest belongs lists nothing, and raises nothing."""
    (config.MODELS_DIR / config.MODEL_MANIFEST_FILENAME).mkdir(parents=True)
    assert config.read_model_manifest() == ()


@pytest.mark.parametrize("change, words", [
    ({"digest": "A" * 64}, "64 lower-case hex digits"),
    ({"kind": 3}, '"kind" must be a string'),
    ({"trained_at": "2026-12-02 08:00:00"}, "does not match format"),
    ({"trained_at": "2026-12-02T08:00:01Z"}, "does not carry its trained_at"),
    ({"data_through": "2026-11-31"}, "day is out of range"),
    ({"versions": ["numpy"]}, "versions must be an object"),
    ({"scores": None}, "scores must be an object"),
    ({"training": {"pairs": 1}}, 'training lacks "events"'),
    ({"other": 1}, "holds an unknown key 'other'"),
], ids=["digest", "kind", "moment form", "moment and name", "day", "versions", "scores",
        "training keys", "unknown key"])
def test_model_entry_from_obj_names_what_is_wrong(change, words):
    """The one reader of an entry refuses a damaged one with a ValueError naming the fault."""
    obj = _entry_json("logit", datetime(2026, 12, 2, 8, 0, 0, tzinfo=UTC), "a" * 64, **change)
    with pytest.raises(ValueError, match=words):
        config.model_entry_from_obj(obj)


def test_every_final_model_passes_the_model_check(base_run, models_dir):
    """check_model_pin passes each final model file the run wrote."""
    for pin in _pins(base_run):
        assert config.check_model_pin(pin) is None, pin


def test_the_model_check_names_each_kind_of_failure(base_run, models_dir, tmp_path, monkeypatch):
    """A missing file, a changed byte, an unlisted file, other versions, a link and a folder are each named."""
    logit, forest, boosted, network = _pins(base_run)
    assert config.check_model_pin("logit") == "'logit' is not a model pin"
    # Missing
    (models_dir / logit.file).unlink()
    assert config.check_model_pin(logit) == (
        f"the model file {logit.file} is not in the models folder ({models_dir})")
    # A folder in the file's place
    (models_dir / logit.file).mkdir()
    assert config.check_model_pin(logit) == f"the model file {logit.file} is not a regular file"
    # A link to a copy of the file kept elsewhere
    kept = tmp_path / "kept.joblib"
    shutil.copyfile(base_run.out_dir / forest.file, kept)
    (models_dir / forest.file).unlink()
    (models_dir / forest.file).symlink_to(kept)
    assert config.check_model_pin(forest) == f"the model file {forest.file} is a link, not a file"
    # One byte changed
    data = bytearray((models_dir / boosted.file).read_bytes())
    data[-1] ^= 0xFF
    (models_dir / boosted.file).write_bytes(bytes(data))
    changed = hashlib.sha256(bytes(data)).hexdigest()
    assert config.check_model_pin(boosted) == (
        f"the model file {boosted.file} has changed: its SHA-256 starts {changed[:8]}, not "
        f"{boosted.digest[:8]}")
    # Under other library versions
    assert config.check_model_pin(network) is None
    reader = config.installed_model_libraries
    installed = reader()
    monkeypatch.setattr(config, "installed_model_libraries",
                        lambda: {**installed, "numpy": "0.1"})
    assert config.check_model_pin(network) == (
        f"the model file {network.file} was trained under other library versions: numpy "
        f"{installed['numpy']} (installed: 0.1)")
    monkeypatch.setattr(config, "installed_model_libraries", reader)
    assert config.check_model_pin(network) is None
    # Not listed in the manifest
    manifest = models_dir / config.MODEL_MANIFEST_FILENAME
    held = json.loads(manifest.read_text())
    held["models"] = [obj for obj in held["models"] if obj["file"] != network.file]
    manifest.write_text(json.dumps(held))
    assert config.check_model_pin(network) == (
        f"the model file {network.file} is not listed in the models folder's manifest "
        f"({config.MODEL_MANIFEST_FILENAME})")


def test_the_model_check_names_a_library_the_entry_did_not_record(base_run, models_dir):
    """An entry missing a library, or naming one not installed, fails the version check."""
    pin = _pins(base_run)[0]
    manifest = models_dir / config.MODEL_MANIFEST_FILENAME
    held = json.loads(manifest.read_text())
    for obj in held["models"]:
        if obj["file"] == pin.file:
            del obj["versions"]["joblib"]
            obj["versions"]["torch"] = "2.0"
    manifest.write_text(json.dumps(held))
    installed = config.installed_model_libraries()
    assert config.check_model_pin(pin) == (
        f"the model file {pin.file} was trained under other library versions: joblib not "
        f"recorded (installed: {installed['joblib']}), torch 2.0 (installed: "
        f"{config.MODEL_LIBRARY_MISSING})")


def test_show_pins_prints_a_ready_model_argument_for_each_kind(base_run, models_dir, capsys):
    """--show-pins prints each kind's final model as a --model argument main.py reads."""
    assert model_lab.main(["--show-pins"]) == 0
    lines = capsys.readouterr().out.splitlines()
    arguments = [line for line in lines if line.startswith("--model=")]
    assert len(arguments) == len(config.MODEL_KINDS)
    pins = []
    for line in arguments:
        # The shell's own reading of the line: one argument, --model=<the pin's JSON>
        (word,) = shlex.split(line)
        text = word.removeprefix("--model=")
        assert json.loads(text) == config.model_pin_to_json(config.model_pin_from_json(text))
        pins.append(config.model_pin_from_json(text))
    assert pins == _pins(base_run)
    assert all(config.check_model_pin(pin) is None for pin in pins)
    assert f"UTC on data through {fixture.DATA_THROUGH.isoformat()}:" in lines[1]
    assert lines[-1].startswith("Model mode runs only as a dry run for now")


def test_show_pins_names_a_kind_with_no_file_that_passes(base_run, models_dir, capsys):
    """A kind whose only file changed is named with what is wrong; the others are still printed."""
    pin = _pins(base_run)[1]
    (models_dir / pin.file).write_bytes(b"changed")
    assert model_lab.main(["--show-pins"]) == 0
    out = capsys.readouterr().out
    assert out.count("--model=") == len(config.MODEL_KINDS) - 1
    assert (f"Random forest: none passes the model check (the newest: the model file "
            f"{pin.file} has changed") in out


def test_show_pins_with_no_manifest_names_every_kind(capsys):
    """With nothing trained, every kind is named as having none, and the exit code is 1."""
    assert model_lab.main(["--show-pins"]) == 1
    out = capsys.readouterr().out
    for kind in config.MODEL_KINDS:
        name = config.MODEL_NAMES[kind]
        assert f"{name}: none (the manifest lists no {name} model file)" in out


@pytest.mark.parametrize("argv", [["--show-pins", "--out", "elsewhere"],
                                  ["--show-pins", "--db", "pairs.sqlite"], ["--show"],
                                  ["--model"]])
def test_the_command_line_refuses_a_bad_call(argv, capsys):
    """--show-pins takes neither --db nor --out, and options must be spelled in full (exit 2)."""
    with pytest.raises(SystemExit) as stopped:
        model_lab.main(argv)
    assert stopped.value.code == 2


def test_the_command_line_trains_and_says_what_it_did(base_db, base_run, tmp_path, capsys):
    """python3 -m kalshi_betting.model_lab trains, logs to config.MODEL_LAB_LOG_FILE and prints each kind."""
    out_dir = _copy_models(base_run, tmp_path / "models")
    handlers = list(model_lab.logger.handlers)
    assert model_lab.main(["--db", str(base_db), "--out", str(out_dir)]) == 0
    assert model_lab.logger.handlers == handlers
    printed = capsys.readouterr()
    for kind, file, *_ in base_run.final_models:
        assert f"{config.MODEL_NAMES[kind]}: {out_dir / file} (kept from an earlier run)" in (
            printed.out)
    assert (f"Tested months: {_FIRST_MONTH:%Y-%m} to {_LAST_MONTH:%Y-%m} "
            f"({len(base_run.tested_months)} months)") in printed.out
    assert f"Manifest: {out_dir / config.MODEL_MANIFEST_FILENAME}" in printed.out
    assert "--show-pins" not in printed.out
    # The log lines go to the terminal and to the log file (conftest's guard
    # points it at this test's folder)
    log_file = config.MODEL_LAB_LOG_FILE
    assert log_file == tmp_path / config.MODEL_LAB_LOG_FILENAME
    assert f"Log: {log_file}" in printed.out
    assert "Model training finished" in log_file.read_text()
    assert "Model training finished" in printed.err


def test_the_command_line_says_in_one_line_why_training_failed(tmp_path, capsys):
    """A database that cannot be read is exit 1, one line on stderr, the details in the log."""
    broken = tmp_path / "broken.sqlite"
    broken.write_bytes(b"not a database")
    assert model_lab.main(["--db", str(broken), "--out", str(tmp_path / "models")]) == 1
    err = capsys.readouterr().err
    assert ("model_lab: the training failed: PairDataError" in err
            and f"({tmp_path / config.MODEL_LAB_LOG_FILENAME} has the details)" in err)
    assert "Model training failed" in (tmp_path / config.MODEL_LAB_LOG_FILENAME).read_text()


def test_the_module_runs_as_a_command():
    """python3 -m kalshi_betting.model_lab --help prints its usage and exits 0."""
    done = subprocess.run([sys.executable, "-m", "kalshi_betting.model_lab", "--help"],
                          cwd=_ROOT, capture_output=True, text=True,
                          env={**os.environ, "PYTHONPATH": str(_ROOT)})
    assert done.returncode == 0, done.stderr
    assert "--show-pins" in done.stdout and "--db" in done.stdout


def test_its_package_imports():
    """
    model_lab imports config, memory_use, model_live, pair_db and pair_features
    from the package, nothing else.
    """
    tree = ast.parse(inspect.getsource(model_lab))
    package = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level:
            package |= {alias.name for alias in node.names} if not node.module else {
                node.module}
        elif isinstance(node, ast.ImportFrom) and (node.module or "").startswith("kalshi_betting"):
            package.add(node.module)
        elif isinstance(node, ast.Import):
            package |= {alias.name for alias in node.names
                        if alias.name.startswith("kalshi_betting")}
    assert package == {"config", "memory_use", "model_live", "pair_db", "pair_features"}
