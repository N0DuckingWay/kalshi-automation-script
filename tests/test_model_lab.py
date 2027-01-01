"""
File: test_model_lab.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Tests kalshi_betting/model_lab.py, which trains models of pairs and of
    single contracts on the pair database month by month and keeps their
    forecasts. This file trains the pair models alone
    (tests/test_contract_models.py trains the single-contract ones) on a
    made-up pair database (tests/model_lab_fixture.py) with small gates and
    tiny model settings, and checks what the plan asks of
    it: which pairs each month's model learns from (only pairs whose later
    deadline passed 14 days before the month and that had settled), which
    rows (buyable hours, kept by a fixed hash at one rate per month), which
    columns (a one-hot column on one event group alone is dropped), the
    calibration split (no calibration group in the first fit, and no
    calibration, never a crash, when either side has no training hour),
    the keys that let a later run reuse a month's model, the forecasts file
    and its three readers, the checksum without which nothing in that file is kept, the k each month's training pairs give and each
    test pair's facts, several forecasts scored against one of them, the
    daily checkpoint hours across both 2026 clock changes, the hourly first-buy check's Monday-eligible pairs, the final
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
    memory_use, model_live, model_wrappers, pair_db and pair_features of the
    package.

Dependencies:
    kalshi_betting.model_lab, config (the training constants, MODELS_DIR,
    read_model_manifest, model_entry_from_obj, check_model_pin and
    installed_model_libraries), pair_db, pair_features and backtester
    (ModelResults, its shape check and its builder of the model results),
    and tests/model_lab_fixture.py. scikit-learn, XGBoost and joblib must be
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
import contextlib
import hashlib
import inspect
import json
import math
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
from dataclasses import is_dataclass, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest

import tests.model_lab_fixture as fixture
from kalshi_betting import (
    backtester,
    config,
    event_types,
    model_lab,
    model_page,
    model_wrappers,
    pair_db,
    pair_features,
)

# The repository root, so a separate Python process imports this checkout's package
_ROOT = Path(__file__).resolve().parents[1]

# Small gates and tiny models, so a whole training run takes a few seconds
_SMALL = {
    "MODEL_MIN_TRAIN_PAIRS": 20,
    "MODEL_MIN_TRAIN_EVENTS": 6,
    "MODEL_MIN_CALIBRATION_EVENTS": 3,
    "MODEL_MIN_ONEHOT_EVENTS": 3,
    "MODEL_TRAIN_MAX_ROWS": 4_000,
    "MODEL_BOOTSTRAP_RESAMPLES": 40,
    "MODEL_PERMUTATION_ROWS": 400,
    "MODEL_PERMUTATION_REPEATS": 2,
    "MODEL_EFFECT_ROWS": 300,
    "MODEL_SHAP_ROWS": 20,
    "MODEL_SHAP_WALKS": 2,
    "MODEL_CONDITIONAL_HOURS": 60,
    "MODEL_CONDITIONAL_ALIKE": 2,
    "MODEL_CONDITIONAL_WALKS": 1,
    "MODEL_CONDITIONAL_GROUP": 10,
    "MODEL_CONDITIONAL_RIDGE": 0.01,
    # Every row counts the same, whatever config.py ships, in each test here that
    # does not choose a weighting
    "MODEL_ROW_WEIGHTS": "hour",
    "MODEL_WEIGHT_MIN_LIFE_HOURS": 24,
    "MODEL_PAIR_ROW_CAP": 16,
    # And no change to training is on (tests/test_model_changes.py and
    # tests/test_model_average.py turn each on)
    "MODEL_PRICE_START": False,
    "MODEL_CALIBRATION": "newest_events",
    "MODEL_SIZED_TO_EVENTS": False,
    "MODEL_EQUAL_AVERAGE": False,
    "MODEL_RESHAPED_INPUTS": False,
    # And no kind has settings to pick from
    "MODEL_TUNING_GRIDS": {kind: {} for kind in config.MODEL_KINDS},
    # And only the models of pairs are trained (tests/test_contract_models.py trains the
    # single-contract ones)
    "MODEL_CONTRACT_KINDS": (),
    "MODEL_PARAMS": {
        "logit": {"C": 1.0, "max_iter": 300},
        # Each split looks at most of the columns: few carry the made-up signal, and
        # 8 trees that each looked at a handful would find it only by luck
        "random_forest": {"n_estimators": 8, "max_depth": 4, "min_samples_leaf": 5, "n_jobs": 1,
                          "max_features": 0.75},
        "xgboost": {"n_estimators": 8, "max_depth": 3, "learning_rate": 0.3, "n_jobs": 1,
                    "tree_method": "hist"},
        "neural_network": {"hidden_layer_sizes": [32], "alpha": 1e-3, "held_share": 0.15,
                           "batch_rows": 100, "look_every": 10, "patience": 10,
                           "least_gain": 0.0001, "most_passes": 10},
    },
}
# The k the backtest's builder is given: the run's k and the saved settings' k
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
    """row_draw is the 8-byte BLAKE2b hash of 'A\\0B\\0hour', big-endian, over 2^64."""
    digest = hashlib.blake2b(b"KX-A\x00KX-B\x001767225600", digest_size=8).digest()
    assert model_lab.row_draw("KX-A", "KX-B", 1_767_225_600) == (
        int.from_bytes(digest, "big") / 2 ** 64)
    draws = model_lab._row_draws("KX-A", "KX-B", np.arange(1_767_225_600, 1_767_225_600
                                                            + 3_600 * 5_000, 3_600))
    assert draws.min() >= 0.0 and draws.max() < 1.0
    assert abs(draws.mean() - 0.5) < 0.02


def test_would_buy_needs_a_forecast_above_break_even():
    """A forecast must beat the break-even by more than PRICE_EPSILON; no break-even never buys."""
    p = np.array([0.9, 0.9, 0.9, 0.9])
    break_even = np.array([0.8, 0.9, 0.9 - config.PRICE_EPSILON / 2, np.nan])
    assert model_lab.would_buy(p, break_even).tolist() == [True, False, False, False]


def test_each_pairs_two_deadlines_are_its_own_contracts(base_db, facts):
    """Contract A's stated deadline is read from A's own row and B's from B's, never one for both."""
    stated = dict(_rows(base_db, "SELECT ticker, stated_deadline FROM contracts"))
    for tickers, days in ((facts.ticker_a, facts.deadline_a), (facts.ticker_b, facts.deadline_b)):
        assert [date.fromordinal(int(day)).isoformat() for day in days] == [
            stated[ticker] for ticker in tickers]
    assert (facts.deadline_a < facts.deadline_b).all()


# ── How much each training row counts ─────────────────────────────────────────

# Every choice that weights rows, in the order config lists them
_WEIGHTINGS = config.MODEL_ROW_WEIGHT_CHOICES[1:]


def _weighted_constants(choice: str, **changes) -> model_lab._Constants:
    """The run's constants with another way to count rows, and any other changes."""
    return replace(model_lab._constants_now(), row_weights=choice, **changes)


@pytest.fixture(scope="module")
def month_sets(base_db, facts) -> dict[str, model_lab._TrainingSet]:
    """
    August 2026's training rows under every choice, "hour" included.

    With room for every row: at the row limit each kept row's weight over its
    chance comes to one number, and pair_planned would weight nothing.
    """
    conn = pair_db.open_read_only(base_db)
    try:
        plan = model_lab._plan(facts, date(2026, 8, 1), model_lab._constants_now())
        # A cap of 4 keeps clearly fewer rows than one vote per pair does
        return {choice: model_lab._training_set(
                    conn, facts, plan,
                    _weighted_constants(choice, pair_row_cap=4, max_rows=100_000))
                for choice in config.MODEL_ROW_WEIGHT_CHOICES}
    finally:
        conn.close()


def _three_pairs(facts, *, groups=(0, 0, 0), first_days=(0, 0, 0), deadlines=(10, 10, 10)):
    """
    The made-up database's facts cut to three pairs with chosen lives.

    Args:
        facts (_Database): The facts to start from.
        groups (tuple): Each pair's event group.
        first_days (tuple): The day each pair's first hourly row falls on,
            counted from 1 June 2026.
        deadlines (tuple): The day contract A's stated deadline falls on,
            counted the same way.

    Returns:
        tuple: (the facts, each hour's pair, each hour's moment), with every
            hour from a pair's first row to the end of its deadline day.
    """
    start = date(2026, 6, 1)
    first = np.array([_ts(start) + day * 86_400 for day in first_days], dtype=np.int64)
    deadline = np.array([start.toordinal() + day for day in deadlines], dtype=np.int64)
    cut = replace(facts, group=np.array(groups, dtype=np.int64), first_ts=first,
                  deadline_a=deadline)
    hours = [np.arange(first[i], _ts(start) + (deadlines[i] + 1) * 86_400, 3_600)
             for i in range(3)]
    pair = np.repeat(np.arange(3), [len(ts) for ts in hours])
    return cut, pair, np.concatenate(hours).astype(np.int64)


def _key_of_even_rows(kind, label, training, constants, versions) -> str:
    """The key of a model whose rows all count the same, its rows' digest included, worked out here."""
    rows = hashlib.sha256(json.dumps(list(training.plan.columns)).encode())
    for part in (training.inputs, training.paid, training.held):
        rows.update(part.tobytes())
    digest = hashlib.sha256()
    for part in (kind, label, json.dumps(constants.params[kind], sort_keys=True),
                 str(constants.seed), rows.hexdigest(), json.dumps(versions, sort_keys=True),
                 "model-file-v1"):
        digest.update(part.encode() + b"\x00")
    if constants.training_versions[kind] != 1:
        digest.update(json.dumps(
            {"training_version": constants.training_versions[kind]}).encode() + b"\x00")
    if kind == "neural_network":
        # Its stop reads every row's vote and event, the events numbered as the rows meet them
        numbers = {}
        met = [numbers.setdefault(event, len(numbers)) for event in training.events.tolist()]
        digest.update(b"{}\x00" + training.votes.tobytes()
                      + np.array(met, dtype=np.int64).tobytes())
    return digest.hexdigest()


def test_every_row_counts_the_same_unless_the_setting_says_otherwise():
    """The shipped choice is "hour", with a floor of 24 hours and a cap of 16 rows."""
    source = Path(config.__file__).read_text(encoding="utf-8")
    assert '\nMODEL_ROW_WEIGHTS = "hour"\n' in source
    assert "\nMODEL_WEIGHT_MIN_LIFE_HOURS = 24\n" in source
    assert "\nMODEL_PAIR_ROW_CAP = 16\n" in source
    assert _WEIGHTINGS == ("pair_planned", "pair_event_root", "pair_event", "pair_capped",
                           "pair_leaf")


def test_hour_adds_nothing_to_a_month_s_key(base_db, base_run, facts):
    """With "hour" each month's key covers its rows and settings alone, and no weighting. The
    neural network's also covers what decides where it stops, whatever the choice."""
    constants = model_lab._constants_now()
    assert constants.row_weights == "hour"
    versions = config.installed_model_libraries()
    kept = {(kind, month): key for kind, month, key in _rows(
        base_run.predictions_file, "SELECT kind, month, key FROM months")}
    conn = pair_db.open_read_only(base_db)
    try:
        for month in (_FIRST_MONTH, date(2026, 8, 1), _LAST_MONTH):
            plan = model_lab._plan(facts, month, constants)
            training = model_lab._training_set(conn, facts, plan, constants)
            assert (training.weights, training.multiplier, training.leaf_size) == (None,) * 3
            for kind in config.MODEL_KINDS:
                label = month.strftime("%Y-%m")
                assert kept[(kind, label)] == _key_of_even_rows(
                    kind, label, training, constants, versions)
    finally:
        conn.close()


def test_hour_passes_no_weights_and_adds_no_field(month_sets, base_run, monkeypatch):
    """With "hour" neither the model's fit nor its calibration is handed a weight, and no file
    names a weighting."""
    import joblib
    from sklearn.calibration import CalibratedClassifierCV
    real, calibrations = CalibratedClassifierCV.fit, []

    def calibrate(self, inputs, outcomes, *more, **keywords):
        """Note anything passed beside the rows and their outcomes, then calibrate as usual."""
        calibrations.append((more, keywords))
        return real(self, inputs, outcomes, *more, **keywords)

    monkeypatch.setattr(CalibratedClassifierCV, "fit", calibrate)
    seen = _recorded_fits(month_sets["hour"], monkeypatch)
    assert seen == [{}] and calibrations == [((), {})]
    # The neural network is told only what it stops on
    seen, = _recorded_fits(month_sets["hour"], monkeypatch, "neural_network")
    assert list(seen) == ["events", "votes"] and calibrations == [((), {})] * 2
    for path in base_run.out_dir.rglob("*.joblib"):
        assert "row_weights" not in joblib.load(path)


def _recorded_fits(training, monkeypatch, kind="logit") -> list[dict]:
    """The extra keywords _fit hands the model it fits, one dict per fit."""
    from sklearn.linear_model import LogisticRegression
    seen, network_fit = [], model_wrappers.EventStopNetwork.fit

    def fit_network(self, inputs, outcomes, **keywords):
        """Note the keywords, then fit the neural network as usual."""
        seen.append(keywords)
        return network_fit(self, inputs, outcomes, **keywords)

    class Recorder(LogisticRegression):
        """A small model that notes the keywords it is fitted with."""

        def fit(self, inputs, outcomes, **keywords):
            """Note the keywords, then fit on the first column alone."""
            seen.append(keywords)
            return super().fit(np.nan_to_num(inputs), outcomes)

        def decision_function(self, inputs):
            """Score rows with their empty values read as 0."""
            return super().decision_function(np.nan_to_num(inputs))

    with monkeypatch.context() as patcher:
        # The neural network is a class of the package's own; the others come from _estimator
        if kind == "neural_network":
            patcher.setattr(model_wrappers.EventStopNetwork, "fit", fit_network)
        else:
            patcher.setattr(model_lab, "_estimator", lambda kind, constants: Recorder())
        model_lab._fit(kind, training, model_lab._constants_now())
    return seen


def test_two_pairs_with_the_same_planned_life_get_equal_votes(facts):
    """Pairs open every hour of equal planned lives have equal totals, of one vote each."""
    cut, pair, ts = _three_pairs(facts, groups=(0, 1, 2), first_days=(0, 5, 0),
                                 deadlines=(10, 15, 100))
    weights = model_lab._row_weights(cut, pair, ts, _weighted_constants("pair_planned"))
    totals = np.bincount(pair, weights=weights)
    np.testing.assert_allclose(totals, 1.0)
    # The long pair has nine times the rows, each counting a ninth as much
    assert weights[pair == 2][0] == pytest.approx(1 / (101 * 24))


def test_a_pair_listed_on_its_deadline_day_counts_as_a_day_long(facts):
    """Fewer than 24 planned hours are read as 24, so such a pair cannot outvote the rest."""
    cut, pair, ts = _three_pairs(facts)
    cut = replace(cut, first_ts=cut.first_ts + np.array([10 * 86_400 + 20 * 3_600, 0, 0]))
    hours = model_lab._planned_hours(cut, _weighted_constants("pair_planned"))
    assert hours.tolist() == [24.0, 264.0, 264.0]
    assert model_lab._planned_hours(
        cut, _weighted_constants("pair_planned", weight_min_life_hours=2))[0] == 4.0


@pytest.mark.parametrize("choice", _WEIGHTINGS)
def test_a_weight_uses_nothing_learned_later(base_db, facts, tmp_path, choice):
    """Cutting off a pair's later rows, or changing its result, moves none of its earlier weights."""
    changed = tmp_path / "changed.sqlite"
    shutil.copy(base_db, changed)
    constants = _weighted_constants(choice)
    cutoff = int(np.median(facts.last_ts))
    # A pair open on both sides of the cutoff, whose event is in no other event's pairs
    alone = np.bincount(facts.group)[facts.group] == 3
    target = int(np.flatnonzero(alone & (facts.first_ts < cutoff - 86_400)
                                & (facts.last_ts > cutoff + 86_400))[0])
    pair_id = int(facts.pair_id[target])

    def early_weights(path: Path) -> tuple[np.ndarray, np.ndarray]:
        """Each pair's weights at the hours before the cutoff, and those hours."""
        conn = pair_db.open_read_only(path)
        try:
            db = model_lab._read_database(conn, path)
            hours = [model_lab._pair_hours(conn, int(number), 2**40) for number in db.pair_id]
        finally:
            conn.close()
        pair = np.repeat(np.arange(len(hours)), [len(ts) for ts in hours])
        ts = np.concatenate(hours)
        weights = model_lab._row_weights(db, pair, ts, constants)
        return weights[ts < cutoff], ts[ts < cutoff]

    writer = sqlite3.connect(changed)
    with writer:
        writer.execute("DELETE FROM snapshots WHERE pair_id = ? AND ts >= ?", (pair_id, cutoff))
        writer.execute("UPDATE pairs SET last_ts = ?, label_known_ts = ? WHERE pair_id = ?",
                       (cutoff - 3_600, cutoff, pair_id))
        # The other result: if the pair paid, its event now happens between the
        # pair's two deadlines; if it lost, the event now never happens
        rungs = [ticker for ticker, in writer.execute(
            "SELECT ticker FROM contracts WHERE event_ticker = (SELECT event_ticker FROM "
            "contracts WHERE ticker = ?) ORDER BY stated_deadline", (facts.ticker_a[target],))]
        first = rungs.index(facts.ticker_a[target])
        for place, ticker in enumerate(rungs):
            happened = int(bool(facts.paid[target]) and place > first)
            writer.execute("UPDATE contracts SET result = ?, resolved_yes = ? WHERE ticker = ?",
                           ("yes" if happened else "no", happened, ticker))
        settled = "(SELECT resolved_yes FROM contracts WHERE ticker = ticker_{})"
        a_yes, b_yes = settled.format("a"), settled.format("b")
        writer.execute(f"UPDATE pairs SET a_resolved_yes = {a_yes}, b_resolved_yes = {b_yes}, "
                       f"pair_paid = ({a_yes} = 1 OR {b_yes} = 0), impossible = 0 "
                       "WHERE ticker_a IN (?, ?)", rungs[:2])
        (paid,), = writer.execute("SELECT pair_paid FROM pairs WHERE pair_id = ?", (pair_id,))
        assert paid != facts.paid[target]
    writer.close()
    for before, after in zip(early_weights(base_db), early_weights(changed), strict=True):
        np.testing.assert_array_equal(before, after)


@pytest.mark.parametrize("choice", ["pair_planned", "pair_event_root", "pair_event"])
def test_a_pairs_expected_total_is_the_same_with_and_without_the_row_limit(base_db, facts,
                                                                           choice):
    """Averaged over every draw, a pair's kept weights add up to its raw weights, and the
    month keeps as many rows as the limit allows, those kept back to calibrate included."""
    constants = _weighted_constants(choice, max_rows=15_000)
    conn = pair_db.open_read_only(base_db)
    try:
        plan = model_lab._plan(facts, date(2026, 8, 1), constants)
        everything = model_lab._choose_rows(conn, facts, plan,
                                            replace(constants, max_rows=10**9), {})
        assert math.isinf(everything.multiplier)
        assert all(kept.all() for kept in everything.kept.values())
        rows = np.array([len(everything.kept[int(i)]) for i in plan.pairs])
        raw = np.add.reduceat(everything.weights, np.r_[0, np.cumsum(rows)[:-1]])
        hours = {int(i): model_lab._pair_hours(conn, int(facts.pair_id[i]), _ts(plan.cutoff))
                 for i in plan.pairs}
        # Every row of a turn gets the same draw, and the turns' draws are spread evenly
        turns, totals, kept_rows = 60, np.zeros(len(plan.pairs)), 0.0
        for turn in range(turns):
            draws = {i: (ts, np.full(len(ts), (turn + 0.5) / turns)) for i, ts in hours.items()}
            choice_made = model_lab._choose_rows(conn, facts, plan, constants, draws)
            assert not math.isinf(choice_made.multiplier)
            kept = np.array([int(choice_made.kept[int(i)].sum()) for i in plan.pairs])
            kept_rows += kept.sum() / turns
            owner = np.repeat(np.arange(len(plan.pairs)), kept)
            totals += np.bincount(owner, weights=choice_made.weights,
                                  minlength=len(plan.pairs)) / turns
        # A turn is 1/60 of the draws, so a row's share of them is out by at most half a turn
        smallest = np.minimum(1.0, choice_made.multiplier * np.minimum.reduceat(
            everything.weights, np.r_[0, np.cumsum(rows)[:-1]]))
        assert (np.abs(totals - raw) <= raw / (2 * turns * smallest) + 1e-9).all()
        assert abs(totals.sum() - raw.sum()) < 0.01 * raw.sum()
        assert kept_rows == pytest.approx(constants.max_rows, rel=0.01)
    finally:
        conn.close()


def test_the_multiplier_keeps_the_rows_the_limit_allows():
    """The chances add up to the limit, however uneven the weights; under it every row is kept."""
    weights = 1.0 / np.random.default_rng(4).integers(24, 5_000, size=3_000)
    for limit in (1, 50, 1_500, 2_999):
        multiplier = model_lab._keep_multiplier(weights, limit)
        assert np.minimum(1.0, multiplier * weights).sum() == pytest.approx(limit, rel=1e-9)
    assert math.isinf(model_lab._keep_multiplier(weights, 3_000))


def test_an_events_pairs_share_one_pairs_say(facts):
    """Three alike pairs of one event add up to one pair's hourly weight; the root gives √3 times it."""
    cut, pair, ts = _three_pairs(facts)
    alone = 1 / (11 * 24)
    for choice, together in (("pair_event", alone), ("pair_event_root", alone * math.sqrt(3))):
        weights = model_lab._row_weights(cut, pair, ts, _weighted_constants(choice))
        _, hour = np.unique(ts, return_inverse=True)
        np.testing.assert_allclose(np.bincount(hour, weights=weights), together)
    # Only pairs buyable at that very hour share: on its own, a pair keeps its whole weight
    apart, pair, ts = _three_pairs(facts, first_days=(0, 20, 40), deadlines=(10, 30, 50))
    np.testing.assert_allclose(
        model_lab._row_weights(apart, pair, ts, _weighted_constants("pair_event")), alone)
    # Pairs of other events never share
    others, pair, ts = _three_pairs(facts, groups=(0, 1, 2))
    np.testing.assert_allclose(
        model_lab._row_weights(others, pair, ts, _weighted_constants("pair_event")), alone)


@pytest.mark.parametrize("cap", [4, 150])
def test_the_cap_keeps_rows_by_planned_life_alone_and_none_twice(base_db, facts, cap):
    """"pair_capped" keeps a row learned from when its draw is below cap / planned hours, and
    counts it as 1, also when the cap is above its pair's planned hours."""
    constants = _weighted_constants("pair_capped", pair_row_cap=cap)
    conn = pair_db.open_read_only(base_db)
    try:
        plan = model_lab._plan(facts, date(2026, 8, 1), constants)
        chosen = model_lab._choose_rows(conn, facts, plan, constants, None)
        votes = model_lab._choose_rows(conn, facts, plan,
                                       replace(constants, row_weights="pair_planned"), None)
        learned, lives, start = 0, set(), 0
        for index in map(int, plan.pairs):
            ts, _ = model_lab._pair_rows(conn, int(facts.pair_id[index]),
                                         end_ts=_ts(plan.cutoff))
            assert len(set(ts.tolist())) == len(ts) == len(chosen.kept[index])
            weights = chosen.weights[start:start + int(chosen.kept[index].sum())]
            start += len(weights)
            if plan.held_groups[facts.group[index]]:
                np.testing.assert_array_equal(chosen.kept[index], votes.kept[index])
                continue
            planned = (_ts(date.fromordinal(int(facts.deadline_a[index]))) + 86_400
                       - facts.first_ts[index]) / 3_600
            draws = model_lab._row_draws(facts.ticker_a[index], facts.ticker_b[index], ts)
            np.testing.assert_array_equal(chosen.kept[index],
                                          draws < min(1.0, cap / max(24.0, planned)))
            np.testing.assert_array_equal(weights, 1.0)
            learned += len(weights)
            lives.add(planned > cap)
        assert learned > 0 and start == len(chosen.weights)
        # Every life is above a cap of 4; some are below one of 150
        assert lives == ({True} if cap == 4 else {True, False})
    finally:
        conn.close()


def test_the_capped_choice_is_calibrated_on_exactly_the_votes_rows(month_sets):
    """"pair_capped" learns from rows that all count 1, and calibrates as "pair_planned" does."""
    capped, votes = month_sets["pair_capped"], month_sets["pair_planned"]
    assert capped.calibrated and votes.calibrated
    np.testing.assert_array_equal(capped.weights[~capped.held], 1.0)
    np.testing.assert_array_equal(capped.inputs[capped.held], votes.inputs[votes.held])
    np.testing.assert_array_equal(capped.weights[capped.held], votes.weights[votes.held])
    assert (~capped.held).sum() < (~votes.held).sum()


def test_weights_average_one_on_each_side_of_the_split(month_sets):
    """The rows learned from average 1, and so do the rows kept back to calibrate."""
    for choice in _WEIGHTINGS:
        training = month_sets[choice]
        assert len(training.weights) == len(training.paid) and training.held.any()
        for part in (training.held, ~training.held):
            assert training.weights[part].mean() == pytest.approx(1.0), choice
        assert (training.weights > 0).all()


def test_the_larger_leaf_holds_as_many_pairs_as_the_capped_rows_would(month_sets):
    """The leaf is 5 x the votes' rows / the capped rows, rounded; only "pair_leaf" has one."""
    votes, capped = month_sets["pair_planned"], month_sets["pair_capped"]
    leaf = month_sets["pair_leaf"]
    expected = round(5 * (~votes.held).sum() / (~capped.held).sum())
    assert leaf.leaf_size == expected > 5
    np.testing.assert_array_equal(leaf.inputs, votes.inputs)
    np.testing.assert_array_equal(leaf.weights, votes.weights)
    assert all(month_sets[choice].leaf_size is None
               for choice in config.MODEL_ROW_WEIGHT_CHOICES if choice != "pair_leaf")


def test_only_the_random_forest_gets_the_larger_leaf(month_sets):
    """The forest is built with the month's leaf; the other kinds are "pair_planned"'s models."""
    constants = _weighted_constants("pair_leaf")
    before = json.dumps(constants.params, sort_keys=True)
    leaf, votes = month_sets["pair_leaf"], month_sets["pair_planned"]
    model, _ = model_lab._fit("random_forest", leaf, constants)
    forest = model.estimator.estimator.named_steps["model"]
    assert forest.min_samples_leaf == leaf.leaf_size
    assert json.dumps(constants.params, sort_keys=True) == before
    for kind in ("logit", "xgboost", "neural_network"):
        one, _ = model_lab._fit(kind, leaf, constants)
        other, _ = model_lab._fit(kind, votes, constants)
        np.testing.assert_array_equal(one.predict_proba(leaf.inputs[:200]),
                                      other.predict_proba(leaf.inputs[:200]))


@pytest.mark.parametrize("kind, keywords", [
    ("logit", ["model__sample_weight"]), ("random_forest", ["model__sample_weight"]),
    ("neural_network", ["events", "votes", "sample_weight"]), ("xgboost", ["sample_weight"])])
def test_the_model_learns_with_its_rows_weights(month_sets, monkeypatch, kind, keywords):
    """Each kind is handed the weights of exactly the rows it learns from, calibrated or not, and
    the neural network those rows' events and votes too, which it stops on."""
    training = month_sets["pair_planned"]
    everything = replace(training, calibrated=False, held=np.zeros(len(training.held), dtype=bool))
    for rows in (training, everything):
        seen, = _recorded_fits(rows, monkeypatch, kind)
        assert list(seen) == keywords
        for name, values in seen.items():
            told = {"events": rows.events, "votes": rows.votes}.get(name, rows.weights)
            np.testing.assert_array_equal(values, told[~rows.held])


def test_every_kind_is_changed_by_the_weights_and_warns_of_nothing_new(month_sets):
    """Weights reach all four libraries, and scikit-learn's frozen-model warning is not counted."""
    training = month_sets["pair_planned"]
    even = replace(training, weights=np.ones(len(training.weights)))
    constants = _weighted_constants("pair_planned")
    for kind in config.MODEL_KINDS:
        weighted, warned = model_lab._fit(kind, training, constants)
        unweighted, warned_even = model_lab._fit(kind, even, constants)
        # The model itself, before its calibration, already differs
        rows = training.inputs[:300]
        assert not np.allclose(weighted.estimator.estimator.predict_proba(rows),
                               unweighted.estimator.estimator.predict_proba(rows)), kind
        assert (warned, warned_even) == (0, 0), kind


def test_the_calibration_uses_the_weights_of_the_rows_kept_back(month_sets):
    """The calibration curve is the one its rows' own weights give, not an even one."""
    from sklearn.calibration import CalibratedClassifierCV
    from sklearn.frozen import FrozenEstimator
    training = month_sets["pair_planned"]
    constants = _weighted_constants("pair_planned")
    model, _ = model_lab._fit("random_forest", training, constants)
    curve = model.calibrated_classifiers_[0].calibrators[0]

    def refit(weights) -> tuple[float, float]:
        """The curve fitted again on the frozen model with these weights."""
        inputs, paid = training.inputs[training.held], training.paid[training.held]
        cv = [(np.arange(len(paid)), np.arange(len(paid)))]
        with pytest.warns(UserWarning, match="FrozenEstimator"):
            again = CalibratedClassifierCV(FrozenEstimator(model.estimator.estimator),
                                           method="sigmoid", cv=cv, ensemble=True).fit(
                                               inputs, paid, sample_weight=weights)
        fitted = again.calibrated_classifiers_[0].calibrators[0]
        return fitted.a_, fitted.b_

    held = training.weights[training.held]
    assert (curve.a_, curve.b_) == pytest.approx(refit(held))
    assert (curve.a_, curve.b_) != pytest.approx(refit(np.ones(len(held))), rel=1e-3)


def test_the_networks_column_importance_counts_rows_by_their_weights(month_sets, monkeypatch):
    """The neural network's importance is measured with its rows' weights, or none with "hour"."""
    import sklearn.inspection
    real, seen = sklearn.inspection.permutation_importance, []

    def spy(*args, **keywords):
        """Note the weights, then measure as usual."""
        seen.append((args[1], keywords["sample_weight"]))
        return real(*args, **keywords)

    monkeypatch.setattr(sklearn.inspection, "permutation_importance", spy)
    for choice in ("pair_planned", "hour"):
        training = month_sets[choice]
        constants = _weighted_constants(choice)
        model, _ = model_lab._fit("neural_network", training, constants)
        assert model_lab._shares("neural_network", model, training, constants)
    (rows, weights), (_, none) = seen
    assert none is None and len(weights) == len(rows)
    training = month_sets["pair_planned"]
    held = {row.tobytes(): weight for row, weight in zip(
        training.inputs[training.held], training.weights[training.held], strict=True)}
    np.testing.assert_array_equal(weights, [held[row.tobytes()] for row in rows])


def test_each_way_of_counting_gives_every_model_its_own_key(month_sets):
    """The choice, the floor, the cap, the leaf size and any one weight each change the key."""
    versions = config.installed_model_libraries()

    def key(training, choice="pair_planned", **changes) -> str:
        """The August forest's key for these rows and constants."""
        return model_lab._model_key("random_forest", "2026-08", training,
                                    _weighted_constants(choice, **changes), versions)

    keys = [key(month_sets[choice], choice) for choice in config.MODEL_ROW_WEIGHT_CHOICES]
    votes = month_sets["pair_planned"]
    keys += [key(votes, choice) for choice in _WEIGHTINGS[1:]]
    keys += [key(votes, weight_min_life_hours=25), key(votes, pair_row_cap=17),
             key(replace(votes, leaf_size=70)), key(replace(votes, leaf_size=71))]
    for place in (np.flatnonzero(votes.held)[0], np.flatnonzero(~votes.held)[0]):
        moved = votes.weights.copy()
        moved[place] *= 1.0001
        keys.append(key(replace(votes, weights=moved)))
    assert len(set(keys)) == len(keys)
    assert key(votes) == key(votes)


def test_a_split_that_cannot_be_used_is_chosen_again_without_one(base_db, facts):
    """With nothing to calibrate on, the capped choice caps every row and the leaf counts them all."""
    conn = pair_db.open_read_only(base_db)
    try:
        plan = model_lab._plan(facts, date(2026, 8, 1), model_lab._constants_now())
        nobody = np.zeros(len(facts.groups), dtype=bool)
        nobody[np.setdiff1d(np.arange(len(facts.groups)), facts.group[plan.pairs])] = True
        everyone = np.zeros(len(facts.groups), dtype=bool)
        everyone[facts.group[plan.pairs]] = True
        found = {}
        for choice in ("pair_planned", "pair_capped", "pair_leaf"):
            constants = _weighted_constants(choice, pair_row_cap=4)
            sets = [model_lab._training_set(conn, facts, replace(plan, held_groups=held),
                                            constants) for held in (nobody, everyone)]
            for training in sets:
                assert not training.calibrated and not training.held.any()
                assert "have no hour" in training.why_uncalibrated
                assert training.weights.mean() == pytest.approx(1.0)
            assert sets[0].digest == sets[1].digest
            found[choice] = sets[0]
        np.testing.assert_array_equal(found["pair_capped"].weights, 1.0)
        assert found["pair_leaf"].leaf_size == round(
            5 * len(found["pair_planned"].paid) / len(found["pair_capped"].paid))
    finally:
        conn.close()


def test_a_weighted_run_is_recorded_loads_live_and_is_undone_by_the_setting(
        base_db, base_run, tmp_path, monkeypatch):
    """A weighted run names its weighting in the log and its files; "hour" then reuses its own months."""
    import joblib

    from kalshi_betting import model_live
    out = _copy_models(base_run, tmp_path / "models")
    monkeypatch.setattr(config, "MODELS_DIR", out)
    monkeypatch.setattr(config, "MODEL_ROW_WEIGHTS", "pair_leaf")
    monkeypatch.setattr(config, "MODEL_PAIR_ROW_CAP", 4)
    run = model_lab.train(base_db, out, log_file=tmp_path / "lab.log")
    assert all(months == base_run.tested_months for months in run.months_trained.values())
    assert "row weights pair_leaf (keep multiplier" in (tmp_path / "lab.log").read_text()
    named = {"choice": "pair_leaf", "min_life_hours": 24, "pair_row_cap": 4}
    # Every month's own file, which the run before the setting changed did not write
    before = {path.name for path in base_run.out_dir.rglob("*.joblib")}
    months = [path for path in (out / config.MODEL_WALK_FORWARD_DIRNAME).glob("*.joblib")
              if path.name not in before]
    assert len(months) == len(config.MODEL_KINDS) * len(run.tested_months)
    for path in months:
        weighting = joblib.load(path)["row_weights"]
        assert weighting.pop("leaf_size") >= 5 and weighting == named
    for kind, file, digest, *_ in run.final_models:
        held = joblib.load(out / file)
        assert held["format"] == config.MODEL_FILE_FORMAT
        weighting = held["row_weights"]
        assert weighting.pop("leaf_size") > 5 and weighting == named
        # The live loader ignores the field: it reads only the names it knows
        pin = config.ModelPin(kind=kind, file=file, digest=digest)
        assert model_live.load_pinned_model(pin).pin == pin
    monkeypatch.setattr(config, "MODEL_ROW_WEIGHTS", "hour")
    back = model_lab.train(base_db, out, log_file=tmp_path / "back.log")
    assert all(months == () for months in back.months_trained.values())
    assert all(months == base_run.tested_months for months in back.months_reused.values())
    assert back.history == base_run.history and back.entry_check == base_run.entry_check
    assert "row weights hour" in (tmp_path / "back.log").read_text()


def test_the_log_says_how_each_choice_keeps_its_rows(month_sets):
    """The keep multiplier is named for the rows it decides, and "pair_capped"'s rows by its cap."""
    def text(choice: str, **changes) -> str:
        """The log's words for August's rows, some of their facts changed."""
        return model_lab._weighting_text(replace(month_sets[choice], **changes),
                                         _weighted_constants(choice))

    assert text("hour") == "row weights hour"
    assert text("pair_planned") == "row weights pair_planned (every row kept)"
    assert text("pair_leaf", multiplier=812.5, leaf_size=140) == (
        "row weights pair_leaf (keep multiplier 812.5, smallest leaf 140)")
    capped = "row weights pair_capped (rows learned from kept with a chance of 16 / planned hours"
    assert text("pair_capped", multiplier=812.5) == (
        f"{capped}, rows calibrated on: keep multiplier 812.5)")
    assert text("pair_capped") == f"{capped}, rows calibrated on: every row kept)"
    assert text("pair_capped", calibrated=False) == f"{capped})"


@pytest.mark.parametrize("name, value", [
    ("MODEL_ROW_WEIGHTS", "pair"), ("MODEL_ROW_WEIGHTS", None), ("MODEL_ROW_WEIGHTS", ""),
    ("MODEL_WEIGHT_MIN_LIFE_HOURS", 0), ("MODEL_WEIGHT_MIN_LIFE_HOURS", 24.0),
    ("MODEL_PAIR_ROW_CAP", 0), ("MODEL_PAIR_ROW_CAP", True)])
def test_a_weighting_setting_out_of_range_is_refused(monkeypatch, name, value):
    """An unknown choice, or a floor or cap that is not a whole number of at least 1, is refused."""
    monkeypatch.setattr(config, name, value)
    with pytest.raises(ValueError):
        model_lab._constants_now()


def test_a_larger_leaf_needs_a_leaf_counted_in_rows(monkeypatch):
    """"pair_leaf" is refused when the forest's smallest leaf is a share of the rows."""
    params = json.loads(json.dumps(config.MODEL_PARAMS))
    params["random_forest"]["min_samples_leaf"] = 0.01
    monkeypatch.setattr(config, "MODEL_PARAMS", params)
    model_lab._constants_now()
    monkeypatch.setattr(config, "MODEL_ROW_WEIGHTS", "pair_leaf")
    with pytest.raises(ValueError, match="min_samples_leaf"):
        model_lab._constants_now()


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


def test_forecast_metrics_f_scores():
    """The F1 and F0.5 scores are scikit-learn's, and F0.5 is nearer to precision."""
    from sklearn.metrics import fbeta_score
    rng = np.random.default_rng(11)
    p = rng.random(400)
    paid = (rng.random(400) < p).astype(int)
    buy = p > 0.8
    scores = _metrics(p, paid, buy, np.arange(400) // 4)
    precision, recall = scores["precision"][0], scores["recall"][0]
    assert precision > recall
    for name, beta in (("f1", 1.0), ("f0_5", 0.5)):
        value, low, high = scores[name]
        assert value == pytest.approx(fbeta_score(paid, buy, beta=beta))
        assert low < value < high
    assert recall < scores["f1"][0] < scores["f0_5"][0] < precision


def test_forecast_metrics_f_scores_with_nothing_bought_or_paid():
    """Buying nothing scores 0 while some pair paid; with none bought or paid there is no score."""
    none = [False] * 4
    bought_none = _metrics([0.5] * 4, [1, 0, 1, 0], none, [1, 2, 3, 4])
    assert bought_none["f1"][0] == bought_none["f0_5"][0] == 0.0
    neither = _metrics([0.5] * 4, [0] * 4, none, [1, 2, 3, 4])
    assert neither["f1"] == neither["f0_5"] == (None, None, None)
    all_lost = _metrics([0.5] * 4, [0] * 4, [True] * 4, [1, 2, 3, 4])
    assert all_lost["f1"][0] == all_lost["f0_5"][0] == 0.0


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
    for table in ("month_k", "pair_facts"):
        assert _rows(again.predictions_file, f"SELECT * FROM {table}") == _rows(
            base_run.predictions_file, f"SELECT * FROM {table}")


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


def _alike(one, other) -> bool:
    """
    Whether two results are the same, but for the last digits of a number.

    The random forest adds its trees' chances up in whatever order its threads
    finish, so the same model can give a chance a last digit apart.
    """
    if is_dataclass(one):
        return type(one) is type(other) and _alike(vars(one), vars(other))
    if isinstance(one, dict):
        return list(one) == list(other) and _alike(list(one.values()), list(other.values()))
    if isinstance(one, (list, tuple)):
        return len(one) == len(other) and all(map(_alike, one, other))
    if isinstance(one, float) and isinstance(other, float):
        return one == other or abs(one - other) < 1e-9 or (math.isnan(one) and math.isnan(other))
    return one == other


def _made_again(base_run: model_lab.TrainingRun, again: model_lab.TrainingRun) -> None:
    """Check that a run made every forecast and final model again, as they were, and no month's model."""
    assert all(months == () for months in again.months_trained.values())
    assert again.finals_trained == config.MODEL_KINDS
    for name in ("entry_check", "calibration", "importance", "history", "month_checks",
                 "rows_scored", "not_trained"):
        assert _alike(getattr(again, name), getattr(base_run, name)), name
    for table in ("forecasts", "first_buys"):
        rows = [_rows(run.predictions_file, f"SELECT * FROM {table} ORDER BY 1, 2, 3, 4")
                for run in (base_run, again)]
        assert rows[0] and _alike(*rows), table


@pytest.mark.parametrize("change", [
    "UPDATE forecasts SET p = 0.25 WHERE (kind, ticker_a, ticker_b, ts) = "
    "(SELECT kind, ticker_a, ticker_b, ts FROM first_buys WHERE kind = 'random_forest' LIMIT 1)",
    None], ids=["a forecast", "cut short"])
def test_a_changed_forecasts_file_is_made_again(base_db, base_run, tmp_path, caplog, change):
    """Training keeps nothing from a forecasts file that is not as the last training left it."""
    out = _copy_models(base_run, tmp_path / "models")
    path = out / config.MODEL_PREDICTIONS_FILENAME
    if isinstance(change, str):
        conn = sqlite3.connect(path)
        with conn:
            assert conn.execute(change).rowcount > 0
        conn.close()
    else:
        whole = path.read_bytes()
        path.write_bytes(whole[:len(whole) // 2])
    again = model_lab.train(base_db, out, log_file=tmp_path / "lab.log")
    _made_again(base_run, again)
    assert "is not as the last training left it" in caplog.text
    # What it leaves is whole again, so the next run carries on from it
    third = model_lab.train(base_db, out, log_file=tmp_path / "lab.log")
    assert not any(third.rows_scored.values()) and third.finals_trained == ()


@pytest.mark.parametrize("checksum", [None, b"\xff\xfe"], ids=["missing", "not text"])
def test_forecasts_with_no_usable_checksum_are_made_again(base_db, base_run, tmp_path, checksum):
    """A forecasts file nothing vouches for is treated as a changed one: nobody could tell."""
    out = _copy_models(base_run, tmp_path / "models")
    path = out / config.MODEL_PREDICTIONS_CHECKSUM_FILENAME
    # What training left beside the file: its SHA-256, on one line
    assert path.read_text() == hashlib.sha256(
        (out / config.MODEL_PREDICTIONS_FILENAME).read_bytes()).hexdigest() + "\n"
    path.unlink()
    if checksum is not None:
        path.write_bytes(checksum)
    _made_again(base_run, model_lab.train(base_db, out, log_file=tmp_path / "lab.log"))


def test_a_forecasts_file_that_cannot_be_read_is_made_again(base_db, base_run, tmp_path, caplog):
    """A file the disk no longer gives back is a damaged one, and stops no training."""
    out = _copy_models(base_run, tmp_path / "models")
    path = out / config.MODEL_PREDICTIONS_FILENAME
    path.unlink()
    # Opening a link that leads to itself fails, whoever runs the tests
    path.symlink_to(path)
    real = Path.is_file
    with pytest.MonkeyPatch.context() as patcher:
        patcher.setattr(Path, "is_file", lambda self: self == path or real(self))
        again = model_lab.train(base_db, out, log_file=tmp_path / "lab.log")
    _made_again(base_run, again)
    assert "could not be copied" in caplog.text


def test_forecasts_damaged_before_their_checksum_was_taken_are_made_again(base_db, base_run,
                                                                          tmp_path, caplog):
    """The checksum matches then, and training would stop at the damage every time."""
    out = _copy_models(base_run, tmp_path / "models")
    path = out / config.MODEL_PREDICTIONS_FILENAME
    whole = bytearray(path.read_bytes())
    page = len(whole) // 4096 // 3 * 4096
    whole[page:page + 4096] = bytes(4096)
    path.write_bytes(bytes(whole))
    fixture.keep_checksum(out)
    _made_again(base_run, model_lab.train(base_db, out, log_file=tmp_path / "lab.log"))
    assert "is damaged" in caplog.text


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


# ── Final models and the process ──────────────────────────────────────────────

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
        assert held["history"] == [[entry[0].isoformat(), *entry[1:]]
                                   for entry in base_run.history[kind]]
        # Every hourly column, then every fact of the pair, but for the event types
        # and deciders too few events have
        listed = [name for name in held["columns"] if name not in facts.onehot_map]
        stored = pair_features.model_input_columns(())
        assert listed == [name for name in stored if name in listed]
        assert held["columns"][:len(listed)] == listed
        assert set(stored) - set(listed) <= set(event_types.EVENT_TYPE_COLUMNS)
        assert {"type_ipo", "decided_by_one"} <= set(listed)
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
            calibration_events=held["calibration_events"], calibrated=held["calibrated"]))
    assert len(entries) == len(config.MODEL_KINDS)


def test_installed_model_libraries_names_python_and_each_library():
    """The versions read are Python's and each library's, in order."""
    versions = config.installed_model_libraries()
    assert list(versions) == ["python", *config.MODEL_LIBRARIES]
    import sklearn
    import xgboost
    assert versions["sklearn"] == sklearn.__version__
    assert versions["xgboost"] == xgboost.__version__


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
    """
    Settings for one kind alone, a share outside 0 to 1, and a pair model listed
    as a single-contract one are each refused.
    """
    for name, value, words in (("MODEL_PARAMS", {"logit": {}}, "one dict of settings"),
                               ("MODEL_CALIBRATION_SHARE", 1.5, "between 0 and 1"),
                               ("MODEL_CONTRACT_KINDS", ("logit",), "may name only contract_")):
        with monkeypatch.context() as patch:
            patch.setattr(config, name, value)
            with pytest.raises(ValueError, match=words):
                model_lab._constants_now()


def test_train_in_process_returns_what_train_returns(base_db, base_run, tmp_path):
    """A run in its own process finds exactly what the run in this process found."""
    other = model_lab.train_in_process(base_db, tmp_path / "models",
                                       log_file=tmp_path / "lab.log")
    assert isinstance(other, model_lab.TrainingRun), other
    for name in ("entry_check", "calibration", "importance", "history", "settle_dropped",
                 "first_month", "data_through", "not_trained", "tested_months",
                 "months_trained", "rows_scored"):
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


# ── The results' layout ────────────────────────────────────────────────────────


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
        replace(base_run, changes=("price_start",)), saved=rule, entries=[], saved_entries=[],
        start_date=base_run.tested_months[0], initial_balance=1_000.0, run_k=_REPLAY_K,
        series_categories=None, live=saved)
    assert backtester.model_results_problems(results) == []
    trained = tuple(kind for kind, *_ in base_run.final_models)
    assert trained and results.changes == ("price_start",)
    # The same file gives the comparison with Kalshi's own price
    yardstick = results.yardstick
    assert yardstick.forecasts == ("price", "month_k", "saved_k", *trained)
    assert yardstick.hours.rows > yardstick.purchases.rows > 0
    assert yardstick.purchases.events == yardstick.purchases.rows
    columns = (*(config.MODEL_NAMES[kind] for kind in trained), rule.name)
    assert list(results.views) == [
        (start, row_set) for start in base_run.tested_months
        for row_set in (*config.MODEL_ROW_SETS, config.MODEL_ROW_SET_RULES)]
    scored = 0
    for (start, row_set), view in results.views.items():
        assert view.columns == columns
        forecasts = {}
        for kind in trained:
            # The same hours a read from the view's own month gives
            # (these settings' rules allow every hour, so My rules counts them all)
            rows = model_lab.scored_rows(
                base_run.predictions_file, kind, _ts(start),
                "all" if row_set == config.MODEL_ROW_SET_RULES else row_set)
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
    # Each month alone: the "all" hours of that month and no other, Kalshi's price beside the rest
    price = config.MODEL_YARDSTICK_NAMES["price"]
    assert list(results.month_scores) == list(base_run.tested_months)
    for start, found in results.month_scores.items():
        after = date(start.year + start.month // 12, start.month % 12 + 1, 1)
        for column in (*columns, price):
            kind = next((kind for kind in trained if config.MODEL_NAMES[kind] == column),
                        trained[0])
            rows = model_lab.scored_rows(base_run.predictions_file, kind, _ts(start), "all")
            here = rows.ts < _ts(after)
            assert found.rows == here.sum()
            names = np.array(rows.groups, dtype=object)[rows.group][here]
            assert found.events == len(set(names.tolist()))
            k = {rule.name: _REPLAY_K, price: 1.0}.get(column)
            p = rows.p[here] if k is None else np.array([
                config.time_series_profit_prob(
                    config.time_series_mid_spread(*map(float, asks)), k=k)
                for asks in rows.asks[here]])
            want = model_lab.forecast_metrics(p, rows.paid[here], model_lab.would_buy(
                p, rows.break_even[here]), names, seed=config.MODEL_SEED)
            for metric in config.MODEL_METRICS:
                assert found.metrics[metric][column] == want[metric], (start, column, metric)
    # The months split the first view's hours between them, none twice
    assert sum(found.rows for found in results.month_scores.values()) == results.views[
        (base_run.tested_months[0], "all")].rows
    # Each band of mid spread: the same scores on the hours of every month that fall in it
    assert list(results.band_scores) == list(range(10))
    for band, found in results.band_scores.items():
        for column in (*columns, price):
            kind = next((kind for kind in trained if config.MODEL_NAMES[kind] == column),
                        trained[0])
            rows = model_lab.scored_rows(base_run.predictions_file, kind,
                                         _ts(base_run.tested_months[0]), "all")
            spreads = [config.time_series_mid_spread(*map(float, asks)) for asks in rows.asks]
            here = np.array([band / 10 <= round(spread, 6) < (band + 1) / 10 for spread in spreads])
            assert found.rows == here.sum()
            names = np.array(rows.groups, dtype=object)[rows.group][here]
            assert found.events == len(set(names.tolist()))
            k = {rule.name: _REPLAY_K, price: 1.0}.get(column)
            p = (rows.p if k is None else np.array(
                [config.time_series_profit_prob(spread, k=k) for spread in spreads]))[here]
            want = model_lab.forecast_metrics(p, rows.paid[here], model_lab.would_buy(
                p, rows.break_even[here]), names, seed=config.MODEL_SEED)
            for metric in config.MODEL_METRICS:
                assert found.metrics[metric][column] == want[metric], (band, column, metric)
    # The bands split the first view's hours between them too, over more than one band
    counts = [found.rows for found in results.band_scores.values()]
    assert sum(counts) == results.views[(base_run.tested_months[0], "all")].rows
    assert sum(count > 0 for count in counts) > 1
    # A forecast at the price never beats the cost plus fee, so it never buys
    assert all(found.metrics["precision"][price][0] is None
               for found in results.month_scores.values())


def test_a_last_month_with_no_test_hour_keeps_every_model_result(base_db, base_run, tmp_path):
    """Data that ends on the first of a month tests that month on no hour, and the results stand with its k in the list."""
    db = tmp_path / "pairs.sqlite"
    shutil.copyfile(base_db, db)
    conn = sqlite3.connect(db)
    with conn:
        conn.execute("UPDATE meta SET value = '2026-12-01' WHERE key = 'data_through'")
    conn.close()
    run = model_lab.train(db, _copy_models(base_run, tmp_path / "models"),
                          log_file=tmp_path / "lab.log")
    empty = date(2026, 12, 1)
    assert run.tested_months == (*base_run.tested_months, empty)
    assert _rows(run.predictions_file,
                 "SELECT COUNT(*) FROM test_rows WHERE month = '2026-12'") == [(0,)]
    # The reader lists every tested month, beside the k its training measured
    trained = tuple(kind for kind, *_ in run.final_models)
    hours = model_lab.yardstick_hours(run.predictions_file, trained)
    assert hours.months == run.tested_months and len(hours.month_k) == len(hours.months)
    [(k, pairs)] = _rows(run.predictions_file,
                         "SELECT k, pairs FROM month_k WHERE month = '2026-12'")
    assert (hours.month_k[-1].k, hours.month_k[-1].pairs) == (k, pairs) and pairs > 0
    assert hours.month.max() == len(hours.months) - 2
    saved = replace(config.live_settings(), tier_floors=False, spread_band=(0.0, 1.0),
                    interval_discount=_REPLAY_K, size_cap=0.2)
    results = backtester._model_results(
        run, saved=backtester._saved_rule(saved, date(2026, 12, 17), 0.2), entries=[],
        saved_entries=[], start_date=run.tested_months[0], initial_balance=1_000.0,
        run_k=_REPLAY_K, series_categories=None, live=saved)
    assert results is not None and backtester.model_results_problems(results) == []
    assert [month for month, *_ in results.yardstick.months] == list(run.tested_months)
    # The Models page shows the month with its k, too
    page = tmp_path / "models.html"
    model_page.build_model_page(results, risk_free_rates=None, out_path=page)
    text = page.read_text(encoding="utf-8")
    listed = text[text.index(model_page.PRICE_MONTHS_HEADING):]
    assert "2026-12" in listed or "December 2026" in listed or "Dec 2026" in listed


# ── A training run read back from its forecasts file ──────────────────────────

_RUN_TABLES = ("entry_check", "calibration", "importance", "history", "month_checks", "picked")


def test_a_training_run_can_be_read_back_from_its_forecasts_file(base_run):
    """Every table the backtest takes from a training run comes back from the file exactly as the run handed it over."""
    kinds = tuple(kind for kind, *_ in base_run.final_models)
    assert kinds == config.MODEL_KINDS
    again = model_lab.run_from_file(base_run.predictions_file, kinds,
                                    settle_dropped=base_run.settle_dropped,
                                    changes=base_run.changes)
    for name in (*_RUN_TABLES, "settle_dropped", "first_month", "data_through", "trained_at",
                 "final_models", "not_trained", "tested_months", "predictions_file", "out_dir",
                 "changes"):
        assert getattr(again, name) == getattr(base_run, name), name


@pytest.mark.parametrize("kind", ["xgboost"])
def test_one_kind_can_be_read_back_alone(base_run, kind):
    """With one kind asked for, the run holds that kind's tables and says the others were not asked for."""
    again = model_lab.run_from_file(base_run.predictions_file, (kind,),
                                    settle_dropped=base_run.settle_dropped,
                                    changes=base_run.changes)
    for name in _RUN_TABLES:
        assert getattr(again, name) == {kind: getattr(base_run, name)[kind]}, name
    assert again.final_models == tuple(final for final in base_run.final_models
                                       if final[0] == kind)
    assert set(again.not_trained) == set(config.MODEL_KINDS) - {kind}
    assert again.tested_months == base_run.tested_months


def test_a_kind_the_forecasts_file_lacks_is_refused(base_run, tmp_path):
    """A kind with no final model in the file has nothing to read back."""
    copy = tmp_path / config.MODEL_PREDICTIONS_FILENAME
    shutil.copyfile(base_run.predictions_file, copy)
    conn = sqlite3.connect(copy)
    with conn:
        conn.execute("DELETE FROM finals WHERE kind = 'xgboost'")
    conn.close()
    with pytest.raises(model_lab.ModelLabError, match="holds no XGBoost model"):
        model_lab.run_from_file(copy, ("xgboost",), settle_dropped={}, changes=())


def test_a_forecasts_file_says_which_models_and_data_it_belongs_to(base_run, base_db):
    """The file names each final model by file and fingerprint, and the pair database it was made from."""
    models, built_at = model_lab.forecasts_belong_to(base_run.predictions_file)
    assert models == {kind: (file, digest) for kind, file, digest, *_ in base_run.final_models}
    assert [(built_at,)] == _rows(base_db, "SELECT value FROM meta WHERE key = 'built_at'")


def test_a_forecasts_file_says_which_of_its_settings_have_changed(base_run, tmp_path, monkeypatch):
    """
    The least planned life always counts, and so do the single contracts' scored
    hours; the pairs' count only when a month has more of them.
    """
    ours = base_run.predictions_file
    life, sample = "MODEL_WEIGHT_MIN_LIFE_HOURS", "MODEL_TEST_SAMPLE_ROWS"
    single = "MODEL_TEST_SAMPLE_CONTRACT_ROWS"
    was = {name: getattr(config, name) for name in (life, sample, single)}
    assert model_lab.settings_changed_since(ours) == {}
    busiest = max(hours for hours, in _rows(
        ours, "SELECT COUNT(*) FROM test_rows WHERE test = 1 GROUP BY month"))
    assert 1 < busiest < was[sample]
    for name, now, counts in ((life, 100, True), (single, was[single] + 1, True),
                              (sample, busiest, False), (sample, busiest - 1, True)):
        with monkeypatch.context() as patch:
            patch.setattr(config, name, now)
            expected = {name: (was[name], now)} if counts else {}
            assert model_lab.settings_changed_since(ours) == expected
    # A file that does not say them names none
    copy = tmp_path / config.MODEL_PREDICTIONS_FILENAME
    shutil.copyfile(ours, copy)
    with contextlib.closing(sqlite3.connect(copy)) as conn, conn:
        conn.execute("DELETE FROM meta WHERE key LIKE 'MODEL_%'")
    monkeypatch.setattr(config, life, 100)
    assert model_lab.settings_changed_since(copy) == {}


def test_two_forecasts_files_are_compared_by_the_hours_both_hold(base_run, tmp_path):
    """One changed fingerprint is found from either side, and an hour only one file holds is left out."""
    ours, copy = base_run.predictions_file, tmp_path / config.MODEL_PREDICTIONS_FILENAME
    shutil.copyfile(ours, copy)
    assert not model_lab.same_hours_differ(ours, copy)
    a_row = ("(ticker_a, ticker_b, ts) = "
             "(SELECT ticker_a, ticker_b, ts FROM test_rows ORDER BY 1, 2, 3 LIMIT 1)")
    for change, differ in ((f"UPDATE test_rows SET row_digest = 'other' WHERE {a_row}", True),
                           (f"DELETE FROM test_rows WHERE {a_row}", False)):
        with contextlib.closing(sqlite3.connect(copy)) as conn, conn:
            conn.execute(change)
        assert model_lab.same_hours_differ(ours, copy) is differ
        assert model_lab.same_hours_differ(copy, ours) is differ


def test_no_other_module_reads_the_forecasts_files_tables():
    """Its tables may then change without a search for who reads them."""
    package = Path(model_lab.__file__).parent
    named = re.compile(r"\b(FROM|JOIN)\s+(\w+\.)?"
                       r"(test_rows|forecasts|finals|first_buys|month_k|month_picks|"
                       r"leg_forecasts|tested_contracts|contract_test_rows|contract_forecasts)\b")
    assert [path.name for path in sorted(package.glob("*.py"))
            if named.search(path.read_text(encoding="utf-8"))] == ["model_lab.py"]


# ── The monthly k, each test pair's facts and every test hour ─────────────────

def test_the_monthly_k_is_the_share_lost_over_the_average_gap():
    """Worked by hand: each hour counts 1 / its pair's planned hours, so each pair has about one vote."""
    # Votes per hour 1/10 and 1/40. Weighted hours: 10/10 + 20/40 = 1.5, of
    # which the first pair's 1.0 lost; weighted gaps: 5/10 + 16/40 = 0.9
    found = model_lab.monthly_k(np.array([10.0, 40.0]), np.array([10, 20]),
                                np.array([5.0, 16.0]), np.array([True, False]))
    assert found.share_lost == pytest.approx(1.0 / 1.5)
    assert found.mean_gap == pytest.approx(0.9 / 1.5)
    # 1.11 is held at 1
    assert (found.k, found.pairs, found.hours, found.why_one) == (1.0, 2, 30, None)
    found = model_lab.monthly_k(np.array([10.0, 40.0]), np.array([10, 20]),
                                np.array([5.0, 16.0]), np.array([False, True]))
    assert found.k == pytest.approx((0.5 / 1.5) / (0.9 / 1.5)) and found.why_one is None


@pytest.mark.parametrize("hours, gaps, lost, words", [
    ([10, 20], [5.0, 16.0], [False, False], "no training pair lost"),
    ([10, 20], [0.0, 0.0], [True, False], "average gap is not above 0"),
    ([10, 20], [-1.0, 0.5], [True, False], "average gap is not above 0"),
    ([0, 0], [0.0, 0.0], [True, False], "no training pair has an hour with a gap"),
    ([], [], [], "no training pair has an hour with a gap"),
])
def test_a_monthly_k_that_cannot_be_measured_is_kalshis_own_price(hours, gaps, lost, words):
    """With no lost pair, no gap above 0 or no hour at all, k is 1 and says why: 0 would call every pair a win."""
    found = model_lab.monthly_k(np.full(len(hours), 24.0), np.array(hours), np.array(gaps),
                                np.array(lost, dtype=bool))
    assert found.k == 1.0 and words in found.why_one


def test_planned_hours_find_the_true_k_where_real_hours_miss_it():
    """A pair closes early when its event happens before both deadlines, which wins: counting real hours gives k away."""
    rng = np.random.default_rng(3)
    size, true_k, planned = 20_000, 0.80, 240
    # The event's steady chance per hour, and the hours between the two deadlines
    hazard, between = rng.uniform(0.002, 0.012, size), 120.0
    happens = np.ceil(rng.exponential(1.0 / hazard))
    hours = np.minimum(happens, planned)
    in_between = 1.0 - np.exp(-hazard * between)
    # Still open at the first deadline: it then loses true_k as often as its price says
    lost = (happens > planned) & (rng.random(size) < true_k * in_between)
    # At hour h the price says exp(-hazard x (planned - h)) x in_between, added up over the
    # hours the pair was open
    gaps = in_between * np.exp(-hazard * planned) * (
        (np.exp(hazard * hours) - 1.0) / (np.exp(hazard) - 1.0))
    by_plan = model_lab.monthly_k(np.full(size, float(planned)), hours, gaps, lost).k
    by_real = model_lab.monthly_k(hours, hours, gaps, lost).k
    assert by_plan == pytest.approx(true_k, abs=0.03)
    assert by_real < 0.70


def _k_by_sql(path: Path, cutoff: date) -> tuple[float, float, int, int]:
    """
    Work out a month's k straight from the pair database, with none of the training's code.

    Args:
        path (Path): The pair database.
        cutoff (date): The month's first day.

    Returns:
        tuple[float, float, int, int]: (average gap, share lost, pairs with
            an hour, hours).
    """
    latest = cutoff - timedelta(days=config.MODEL_LABEL_SETTLE_DAYS)
    top = bottom = total = 0.0
    pairs, hours = set(), 0
    for pair_id, a, first, paid, gap in _rows(path, (
            "SELECT p.pair_id, ca.stated_deadline, p.first_ts, p.pair_paid, s.gate_mid_spread "
            "FROM pairs AS p JOIN contracts AS ca ON ca.ticker = p.ticker_a "
            "JOIN contracts AS cb ON cb.ticker = p.ticker_b "
            "JOIN snapshots AS s ON s.pair_id = p.pair_id "
            "WHERE p.impossible = 0 AND s.buyable = 1 AND s.gate_mid_spread IS NOT NULL "
            "AND cb.stated_deadline < ? AND p.label_known_ts < ? AND s.ts < ?"),
            (latest.isoformat(), _ts(cutoff), _ts(cutoff))):
        end = pair_features.deadline_end_ts(date.fromisoformat(a))
        weight = 1.0 / max(config.MODEL_WEIGHT_MIN_LIFE_HOURS, (end - first) / 3_600)
        top += weight * (paid == 0)
        bottom += weight * gap
        total += weight
        pairs.add(pair_id)
        hours += 1
    return bottom / total, top / total, len(pairs), hours


def test_each_month_keeps_the_k_of_all_its_training_pairs(base_db, base_run):
    """month_k holds one k per tested month and one for the final models, over every hour before any is left out."""
    stored = {row[0]: row[1:] for row in _rows(
        base_run.predictions_file,
        "SELECT month, k, mean_gap, share_lost, pairs, hours, why_one FROM month_k")}
    months = [month.strftime("%Y-%m") for month in base_run.tested_months]
    assert set(stored) == {*months, "final"}
    sampled = []
    for label, cutoff in ((months[0], base_run.tested_months[0]),
                          (months[-1], base_run.tested_months[-1]),
                          ("final", base_run.data_through + timedelta(days=1))):
        gap, lost, pairs, hours = _k_by_sql(base_db, cutoff)
        # This database's pairs lose more often than their prices say, so k is held at 1
        assert stored[label][0] == pytest.approx(min(1.0, lost / gap))
        assert stored[label][1:3] == pytest.approx((gap, lost)) and gap > 0 and lost > 0
        assert stored[label][3:] == (pairs, hours, None)
        sampled.append(hours > _SMALL["MODEL_TRAIN_MAX_ROWS"])
    # At least one of them has more hours than a model may read, so it was not the sample
    assert any(sampled)


def test_a_result_known_later_never_changes_an_earlier_months_k(base_db, base_run, tmp_path):
    """Flipping every result known in a month or later leaves that month's k as it was."""
    changed = tmp_path / "pairs.sqlite"
    shutil.copyfile(base_db, changed)
    cutoff = base_run.tested_months[4]
    conn = sqlite3.connect(changed)
    with conn:
        # A stays NO and B's result turns over, so a pair that paid now lost and the reverse
        flipped = conn.execute(
            "UPDATE pairs SET pair_paid = 1 - pair_paid, b_resolved_yes = 1 - b_resolved_yes "
            "WHERE a_resolved_yes = 0 AND label_known_ts >= ?", (_ts(cutoff),)).rowcount
    conn.close()
    assert flipped > 20
    constants = model_lab._constants_now()
    found = []
    for path in (base_db, changed):
        reader = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            db = model_lab._read_database(reader, path)
            found.append([model_lab._plan_k(
                reader, db, model_lab._plan(db, month, constants).pairs, month, constants, {})
                for month in (cutoff, base_run.tested_months[-1])])
        finally:
            reader.close()
    assert found[0][0] == found[1][0] and found[0][1].share_lost != found[1][1].share_lost


def test_every_test_pairs_facts_are_kept(base_db, base_run):
    """pair_facts holds one row per pair with a test hour, each fact its own contract's."""
    kept = _rows(base_run.predictions_file, "SELECT * FROM pair_facts ORDER BY ticker_a, ticker_b")
    tested = _rows(base_run.predictions_file, "SELECT DISTINCT ticker_a, ticker_b FROM test_rows "
                   "WHERE test = 1 ORDER BY ticker_a, ticker_b")
    assert [row[:2] for row in kept] == tested and tested
    source = {row[:2]: row[2:] for row in _rows(base_db, (
        "SELECT p.ticker_a, p.ticker_b, ca.stated_deadline, cb.stated_deadline, p.gap_days, "
        "ca.category, ca.tags, cb.category, cb.tags, p.label_known_ts FROM pairs AS p "
        "JOIN contracts AS ca ON ca.ticker = p.ticker_a "
        "JOIN contracts AS cb ON cb.ticker = p.ticker_b"))}
    groups = {(a, b): group for a, b, group in _rows(
        base_run.predictions_file, "SELECT DISTINCT ticker_a, ticker_b, event_group FROM test_rows")}
    for row in kept:
        assert (*row[2:5], *row[6:]) == source[row[:2]] and row[5] == groups[row[:2]]
    # A cross pair's two contracts are filed differently, so neither stands for the other
    assert any(row[6] != row[8] for row in kept)


def test_the_yardsticks_reader_gives_every_test_hour(base_run):
    """yardstick_hours reads every test hour, not the sample, with its forecasts, facts and month's k."""
    path = base_run.predictions_file
    kinds = [kind for kind, *_ in base_run.final_models]
    found = model_lab.yardstick_hours(path, kinds)
    want = _rows(path, "SELECT ticker_a, ticker_b, ts, month, pair_paid, break_even, a_yes_ask, "
                 "a_no_ask, b_yes_ask, b_no_ask, event_group FROM test_rows WHERE test = 1 "
                 "ORDER BY ticker_a, ticker_b, ts")
    assert len(found.ts) == len(want) > 1_000
    assert [found.tickers[pair] for pair in found.pair] == [row[:2] for row in want]
    assert found.ts.tolist() == [row[2] for row in want]
    assert [found.months[month].strftime("%Y-%m") for month in found.month] == [
        row[3] for row in want]
    assert found.paid.tolist() == [row[4] for row in want]
    np.testing.assert_array_equal(found.break_even, [row[5] for row in want])
    np.testing.assert_array_equal(found.asks, [row[6:10] for row in want])
    assert [found.groups[group] for group in found.group] == [row[10] for row in want]
    for kind in kinds:
        stored = {row[:3]: row[3] for row in _rows(
            path, "SELECT ticker_a, ticker_b, ts, p FROM forecasts WHERE kind = ?", (kind,))}
        np.testing.assert_array_equal(found.forecasts[kind], [stored[row[:3]] for row in want])
    ks = dict(_rows(path, "SELECT month, k FROM month_k"))
    assert [one.k for one in found.month_k] == [ks[month.strftime("%Y-%m")]
                                                for month in found.months]
    assert found.final_k.k == ks["final"]
    facts = _rows(path, "SELECT * FROM pair_facts ORDER BY ticker_a, ticker_b")
    assert found.deadline_b.tolist() == [date.fromisoformat(row[3]).toordinal() for row in facts]
    assert found.gap_days.tolist() == [row[4] for row in facts]
    assert list(zip(found.category_a, found.tag_a, found.category_b, found.tag_b, strict=True)
                ) == [(row[6], json.loads(row[7])[0], row[8], json.loads(row[9])[0])
                      for row in facts]
    # pair_facts gives the same facts without the hours
    alone = model_lab.pair_facts(path)
    assert alone.tickers == found.tickers
    for name in ("deadline_a", "deadline_b", "gap_days"):
        np.testing.assert_array_equal(getattr(alone, name), getattr(found, name))
    for name in ("category_a", "tag_a", "category_b", "tag_b"):
        assert getattr(alone, name) == getattr(found, name), name


def test_the_yardsticks_live_run_hours_are_the_schedules_own(base_run):
    """An hour counts as a live run hour only from 1 AM to 11 PM Pacific, on both sides of a clock change."""
    from zoneinfo import ZoneInfo
    found = model_lab.yardstick_hours(base_run.predictions_file, [])
    zone = ZoneInfo(config.SCHEDULER_RUN_TIMES.timezone)
    local = [datetime.fromtimestamp(int(ts), zone).hour for ts in found.ts]
    assert found.live_run.tolist() == [1 <= hour <= 23 for hour in local] or (
        # On the autumn day 1 AM comes twice and the scheduler runs once, at the first
        sum(a != (1 <= b <= 23) for a, b in zip(found.live_run, local, strict=True))
        == sum(datetime.fromtimestamp(int(ts), zone).fold == 1 and hour == 1
               for ts, hour in zip(found.ts, local, strict=True)))
    assert 0 < (~found.live_run).sum() < len(local) / 12


def test_a_missing_forecast_reads_as_missing_and_a_file_with_no_yardstick_is_refused(
        base_run, tmp_path):
    """A forecast the file lacks is NaN; a file from before the yardstick's tables says what to do."""
    path = tmp_path / "predictions.sqlite"
    shutil.copyfile(base_run.predictions_file, path)
    conn = sqlite3.connect(path)
    with conn:
        gone = conn.execute("SELECT f.ticker_a, f.ticker_b, f.ts FROM forecasts AS f JOIN "
                            "test_rows AS t USING (ticker_a, ticker_b, ts) WHERE t.test = 1 AND "
                            "f.kind = 'logit' ORDER BY 1, 2, 3 LIMIT 1").fetchone()
        conn.execute("DELETE FROM forecasts WHERE kind = 'logit' AND ticker_a = ? AND "
                     "ticker_b = ? AND ts = ?", gone)
    found = model_lab.yardstick_hours(path, ["logit"])
    assert np.isnan(found.forecasts["logit"]).sum() == 1
    with conn:
        conn.execute("DELETE FROM pair_facts WHERE ticker_a = ? AND ticker_b = ?", gone[:2])
    with pytest.raises(model_lab.ModelLabError, match="holds no facts for"):
        model_lab.yardstick_hours(path, ["logit"])
    with conn:
        conn.execute("DROP TABLE pair_facts")
    conn.close()
    with pytest.raises(model_lab.ModelLabError, match="train again"):
        model_lab.yardstick_hours(path, ["logit"])
    with pytest.raises(model_lab.ModelLabError, match="train again"):
        model_lab.pair_facts(path)


# ── Each month's model on the hours it learned from and on new ones ───────────

def _by_hand(p, gap, paid, groups) -> tuple:
    """
    Score forecasts and Kalshi's price as a month check does, with forecast_metrics' own scores.

    Args:
        p: The model's forecasts.
        gap: Each hour's gap.
        paid: 1 for an hour whose pair paid.
        groups: Each hour's event group.

    Returns:
        tuple: (hours, event groups, the model's scores, the price's), each
            score rounded so the two ways of adding up agree.
    """
    nobody = np.zeros(len(p), dtype=bool)
    scores = [tuple(_metrics(chance, paid, nobody, groups)[score][0]
                    for score in model_lab.YARDSTICK_SCORES)
              for chance in (np.asarray(p), 1.0 - np.asarray(gap, dtype=np.float64))]
    return (len(p), len(set(groups)), *(pytest.approx(one) for one in scores))


def test_kalshis_price_is_one_less_the_gap_like_the_one_forecast_rule():
    """The many-rows form agrees with the bot's own forecast rule at a k of 1, below 0 and above 1 included."""
    gaps = np.array([0.0, 0.05, 0.3, 0.99, 1.0, -0.02])
    assert model_lab._price_chance(gaps).tolist() == [
        config.time_series_profit_prob(gap, k=1.0) for gap in gaps.tolist()]
    assert model_lab._price_chance(np.array([1.2])).tolist() == [0.0]


def test_a_month_check_leaves_out_an_hour_with_no_gap():
    """An hour with no gap has no price, so neither forecast is scored on it."""
    found = model_lab._scores_beside_price(
        np.array([0.8, 0.4, 0.1]), np.array([0.3, 0.5, np.nan]), np.array([True, False, True]),
        np.array([4, 4, 9]))
    assert found == _by_hand([0.8, 0.4], [0.3, 0.5], [1, 0], ["x", "x"])
    empty = model_lab._scores_beside_price(np.zeros(0), np.zeros(0), np.zeros(0, bool),
                                           np.zeros(0, int))
    assert empty == (0, 0, (None,) * 3, (None,) * 3)


def test_each_month_model_is_scored_on_the_hours_it_learned_from(base_db, base_run, facts):
    """month_checks scores the kept model on its own training rows, those kept back to calibrate it left out."""
    import joblib
    assert set(base_run.month_checks) == set(base_run.history)
    constants = model_lab._constants_now()
    conn = pair_db.open_read_only(base_db)
    try:
        for month in (base_run.tested_months[0], base_run.tested_months[-1]):
            plan = model_lab._plan(facts, month, constants)
            training = model_lab._training_set(conn, facts, plan, constants)
            assert training.calibrated and 0 < training.held.sum() < len(training.held)
            learned = ~training.held
            gap = training.inputs[learned][:, plan.columns.index("gate_mid_spread")]
            groups = [facts.groups[facts.group[pair]] for pair in training.pair[learned]]
            for kind, checks in base_run.month_checks.items():
                assert [check[0] for check in checks] == list(base_run.tested_months)
                [name] = [row[0] for row in _rows(
                    base_run.predictions_file, "SELECT model_file FROM months WHERE kind = ? "
                    "AND month = ?", (kind, month.strftime("%Y-%m")))]
                model = joblib.load(base_run.out_dir / config.MODEL_WALK_FORWARD_DIRNAME / name
                                    )["model"]
                p = model.predict_proba(training.inputs[learned])[:, 1].astype(np.float64)
                [found] = [check[1] for check in checks if check[0] == month]
                assert found == _by_hand(p, gap, training.paid[learned], groups)
    finally:
        conn.close()


def test_each_new_month_is_scored_twice(base_run, tmp_path):
    """The new month's hours are the ones the month table scores; new events leave out every event trained on."""
    path = tmp_path / "predictions.sqlite"
    shutil.copyfile(base_run.predictions_file, path)
    kind, months = "logit", list(base_run.tested_months[:3])
    # In the last of them only every other hour is in the scores' sample
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE test_rows SET sampled = 0 WHERE month = ? AND (ts / 3600) % 2 = 0",
                     (months[-1].strftime("%Y-%m"),))
    conn.close()
    by_month = {month: _rows(path, (
        "SELECT f.p, t.pair_paid, t.event_group, t.a_yes_ask, t.a_no_ask, t.b_yes_ask, "
        "t.b_no_ask FROM forecasts AS f JOIN test_rows AS t USING (ticker_a, ticker_b, ts) "
        "WHERE f.kind = ? AND t.month = ? AND t.test = 1 AND t.sampled = 1"),
        (kind, month.strftime("%Y-%m"))) for month in months}
    # As if each month's model had learned from the first event tested in it
    seen = {month: {min(row[2] for row in rows), "elsewhere"} for month, rows in by_month.items()}
    conn = sqlite3.connect(path)
    with conn:
        model_lab._check_new_months(conn, kind, months, seen)
        checks = {check[0]: check for check in model_lab._month_checks(conn, kind)}
    conn.close()
    assert list(checks) == list(base_run.tested_months)
    records = {record[0]: record for record in base_run.history[kind]}
    for month, rows in by_month.items():
        _, learned, new, unseen, _ranking = checks[month]
        for found, kept in ((new, rows),
                            (unseen, [row for row in rows if row[2] not in seen[month]])):
            assert found == _by_hand(
                [row[0] for row in kept], [config.time_series_mid_spread(*row[3:]) for row in kept],
                np.array([row[1] for row in kept], dtype=bool), [row[2] for row in kept])
        assert 0 < unseen[0] < new[0] and unseen[1] == new[1] - 1
        # (month, accuracy ratio, Brier score, hours, ...)
        if month == months[-1]:
            assert new[0] < records[month][3]
            continue
        assert new[0] == records[month][3]
        assert new[2][1:] == pytest.approx((records[month][2], records[month][1]))


@pytest.mark.parametrize("kind", ["logit", "xgboost"])
def test_a_model_wrong_on_the_events_kept_back_is_marked_reversed(base_db, base_run, facts, kind):
    """With the kept-back results flipped, calibration turns the order around and the check says so."""
    constants = model_lab._constants_now()
    conn = pair_db.open_read_only(base_db)
    try:
        plan = model_lab._plan(facts, base_run.tested_months[-1], constants)
        training = model_lab._training_set(conn, facts, plan, constants)
    finally:
        conn.close()
    held = training.held
    first, _ = model_lab._fit(kind, training, constants)
    own = first.estimator.predict_proba(training.inputs)[:, 1]
    # The kept-back pairs the model ranks in its upper half all pay, or none of them does
    agrees = (own > np.median(own[held])).astype(training.paid.dtype)
    for results, ranking in ((agrees, "kept"), (1 - agrees, "reversed")):
        model, _ = model_lab._fit(kind, replace(
            training, paid=np.where(held, results, training.paid)), constants)
        # Only the kept-back results changed, so the model inside is the same one
        assert model.estimator.predict_proba(training.inputs)[:, 1].tolist() == own.tolist()
        after = model.predict_proba(training.inputs[held])[:, 1]
        best, worst = after[own[held].argmax()], after[own[held].argmin()]
        assert (best > worst) == (ranking == "kept") and best != worst
        assert model_lab._ranking(model) == ranking
    # A model that was never calibrated has no order to turn around
    assert model_lab._ranking(model_lab._base_model(first)) is None


def test_every_month_says_what_calibration_did_to_its_ranking(base_run):
    """Each month's mark agrees with its kept model file: which way the calibrated forecast moves."""
    import joblib
    for kind, checks in base_run.month_checks.items():
        for month, *_parts, ranking in checks:
            [(name, calibrated)] = _rows(
                base_run.predictions_file, "SELECT model_file, calibrated FROM months "
                "WHERE kind = ? AND month = ?", (kind, month.strftime("%Y-%m")))
            model = joblib.load(base_run.out_dir / config.MODEL_WALK_FORWARD_DIRNAME / name
                                )["model"]
            if not calibrated:
                assert ranking is None
                continue
            low, high = model.calibrated_classifiers_[0].calibrators[0].predict(
                np.array([0.2, 0.8]))
            assert ranking == ("reversed" if high < low else "kept")


def test_new_events_are_those_the_month_trained_no_pair_of(base_db, base_run, facts, tmp_path,
                                                          monkeypatch):
    """A run hands the check every event group with a training pair, those kept back to calibrate included."""
    asked = {}
    real = model_lab._check_new_months
    monkeypatch.setattr(model_lab, "_check_new_months", lambda conn, kind, months, seen: (
        asked.update({kind: seen}), real(conn, kind, months, seen)))
    model_lab.train(base_db, _copy_models(base_run, tmp_path / "models"),
                    log_file=tmp_path / "lab.log")
    constants = model_lab._constants_now()
    plans = {month: model_lab._plan(facts, month, constants) for month in base_run.tested_months}
    want = {month: {facts.groups[group] for group in facts.group[plan.pairs]}
            for month, plan in plans.items()}
    assert asked == dict.fromkeys(config.MODEL_KINDS, want)
    # The groups kept back are among them
    assert all(plan.held_groups.any() and len(want[month]) == plan.events
               for month, plan in plans.items())


def test_checks_and_picks_of_models_no_longer_used_are_dropped(base_db, base_run, tmp_path,
                                                               monkeypatch):
    """A new key, a month no longer tested and a kind with no results leave neither behind."""
    folder = _copy_models(base_run, tmp_path / "models")
    path = folder / config.MODEL_PREDICTIONS_FILENAME
    conn = sqlite3.connect(path)
    with conn:
        conn.execute("INSERT INTO month_checks VALUES ('logit', '2020-01', 'x', '[]', NULL, '[]', '[]')")
        conn.execute("INSERT INTO month_picks VALUES ('logit', '2020-01', 'x', '{}')")
    conn.close()
    fixture.keep_checksum(folder)
    before = dict(_rows(path, "SELECT kind || month, key FROM months"))
    params = {**config.MODEL_PARAMS, "logit": {**config.MODEL_PARAMS["logit"], "C": 0.5}}
    monkeypatch.setattr(config, "MODEL_PARAMS", params)
    monkeypatch.setattr(model_lab, "_libraries_missing", lambda kinds: {"xgboost": "gone"})
    again = model_lab.train(base_db, folder, log_file=tmp_path / "lab.log")
    kept = _rows(path, "SELECT kind, month, key FROM month_checks")
    assert sorted(kept) == sorted(_rows(path, "SELECT kind, month, key FROM months"))
    assert {kind for kind, _, _ in kept} == set(config.MODEL_KINDS) - {"xgboost"}
    assert set(again.month_checks) == set(again.history)
    # A final model has a pick of its own beside the months'
    picked = _rows(path, "SELECT kind, month, key FROM month_picks")
    assert sorted(picked) == sorted(kept + _rows(path, "SELECT kind, 'final', key FROM finals"))
    assert set(again.picked) == set(again.history)
    # Logit's own settings changed, so each of its months has a new model and a new check
    assert all((before[kind + month] == key) == (kind != "logit") for kind, month, key in kept)
    assert again.month_checks["logit"] != base_run.month_checks["logit"]
    assert again.month_checks["random_forest"] == base_run.month_checks["random_forest"]


# ── Comparing forecasts with one of them ──────────────────────────────────────

def test_compare_forecasts_scores_each_and_its_difference():
    """Worked by hand: each score is forecast_metrics' own, and each difference is from the named forecast."""
    paid = np.array([1, 0, 1, 1])
    groups = ["x", "x", "y", "z"]
    forecasts = {"price": np.array([0.5, 0.5, 0.5, 0.5]), "good": np.array([0.8, 0.2, 0.8, 0.8])}
    found = model_lab.compare_forecasts(forecasts, "price", paid, groups, seed=1)
    assert list(found) == ["price", "good"]
    for name, p in forecasts.items():
        want = _metrics(p, paid, np.zeros(4, bool), groups)
        for score in model_lab.YARDSTICK_SCORES:
            assert found[name][score] == want[score][0]
    assert found["price"]["log_loss"] == pytest.approx(math.log(2))
    assert found["good"]["log_loss"] == pytest.approx(-math.log(0.8))
    assert found["price"]["average_gap"] == pytest.approx(-0.25)
    assert found["good"]["average_gap"] == pytest.approx(0.65 - 0.75)
    difference, low, high = found["good"]["against"]["log_loss"]
    assert difference == pytest.approx(-math.log(0.8) - math.log(2))
    # The same draws for both forecasts: every row is better by the same amount
    assert low == pytest.approx(difference) and high == pytest.approx(difference)
    assert found["price"]["against"] == dict.fromkeys(model_lab.YARDSTICK_SCORES,
                                                      (0.0, 0.0, 0.0))


def test_compare_forecasts_draws_the_same_events_for_every_forecast():
    """The price does well on some events and badly on others, and `good` is better on every row by the same amount, so only two different draws could move the difference."""
    paid = np.array([1, 0, 1, 0, 1, 0])
    of_what_happened = np.array([0.20, 0.60, 0.30, 0.65, 0.50, 0.35])
    price, good = (np.where(paid == 1, told, 1 - told)
                   for told in (of_what_happened, of_what_happened * 1.4))
    found = model_lab.compare_forecasts({"price": price, "good": good}, "price", paid,
                                        list("uvwxyz"), seed=1)
    for told in found["good"]["against"]["log_loss"]:
        assert told == pytest.approx(-math.log(1.4))
    # The price's own log loss does move with the events drawn
    even = model_lab.compare_forecasts({"price": price, "even": np.full(6, 0.5)}, "price", paid,
                                       list("uvwxyz"), seed=1)["even"]["against"]["log_loss"]
    assert even[2] - even[1] > 0.2


def test_compare_forecasts_gives_no_range_for_one_event_and_refuses_bad_input():
    """One event group has no range, no rows have no score, and a forecast that is no chance is refused."""
    found = model_lab.compare_forecasts({"p": [0.5, 0.6], "q": [0.4, 0.7]}, "p", [1, 1],
                                        ["x", "x"], seed=1)
    assert found["q"]["against"]["log_loss"][1:] == (None, None)
    # One outcome only: no ranking, so no difference in it either
    assert found["q"]["accuracy_ratio"] is None
    assert found["q"]["against"]["accuracy_ratio"] == (None, None, None)
    empty = model_lab.compare_forecasts({"p": []}, "p", [], [], seed=1)
    assert empty["p"]["log_loss"] is None and empty["p"]["average_gap"] is None
    with pytest.raises(ValueError, match="from 0 to 1"):
        model_lab.compare_forecasts({"p": [0.5, np.nan]}, "p", [1, 0], ["x", "y"], seed=1)
    with pytest.raises(ValueError, match="one forecast, outcome and group per row"):
        model_lab.compare_forecasts({"p": [0.5]}, "p", [1, 0], ["x", "y"], seed=1)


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


@pytest.mark.parametrize("change, words", [
    ({"kind": 3}, '"kind" must be a string'),
    ({"trained_at": "2026-12-02 08:00:00"}, "does not match format"),
    ({"data_through": "2026-11-31"}, "day is out of range"),
    ({"versions": ["numpy"]}, "versions must be an object"),
    ({"scores": None}, "scores must be an object"),
    ({"training": {"pairs": 1}}, 'training lacks "events"'),
], ids=["kind", "moment form", "day", "versions", "scores", "training keys"])
def test_model_entry_from_obj_names_what_is_wrong(change, words):
    """The one reader of an entry refuses a damaged one with a ValueError naming the fault."""
    obj = _entry_json("logit", datetime(2026, 12, 2, 8, 0, 0, tzinfo=UTC), "a" * 64, **change)
    with pytest.raises(ValueError, match=words):
        config.model_entry_from_obj(obj)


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
    assert lines[-1] == ("Model mode trades real money: main.py --mode prod with one of these "
                         "--model arguments sends real orders sized at that model's forecasts. "
                         "Add --dry-run to try one with no orders.")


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
    # Not every run makes the average or a single-contract model, so neither is missed
    assert out.count(": none (") == len(config.MODEL_KINDS)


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
    model_lab imports config, memory_use, model_live, model_wrappers, pair_db
    and pair_features from the package, nothing else, and model_wrappers
    imports config and pair_features at most.
    """
    def imported(path: Path) -> set[str]:
        """The package's modules one of its files imports, inside its functions included."""
        package = set()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.level:
                package |= {alias.name for alias in node.names} if not node.module else {
                    node.module}
            elif isinstance(node, ast.ImportFrom) and (node.module or "").startswith(
                    "kalshi_betting"):
                package.add(node.module)
            elif isinstance(node, ast.Import):
                package |= {alias.name for alias in node.names
                            if alias.name.startswith("kalshi_betting")}
        return package

    folder = Path(inspect.getsourcefile(model_lab)).parent
    assert imported(folder / "model_lab.py") == {
        "config", "input_effects", "memory_use", "model_live", "model_wrappers", "pair_db",
        "pair_features"}
    assert imported(folder / "model_wrappers.py") <= {"config", "pair_features"}
