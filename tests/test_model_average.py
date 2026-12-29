"""
File: test_model_average.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Tests the fifth forecast a training run can add
    (config.MODEL_EQUAL_AVERAGE, off as shipped): the plain average of the
    four models' chances. It must be exactly that average in every month and
    in its own file, train nothing again, be missing with a reason when one of
    the four is, and leave no trace while it is off, except that a choice of
    it saved earlier can still be read.

Dependencies:
    kalshi_betting's backtester, config, model_lab, model_live, model_wrappers
    and pair_db, the made-up pair database (tests/model_lab_fixture.py), the
    small training settings of tests/test_model_lab.py and the separate
    process of tests/test_model_changes.py. scikit-learn, XGBoost and joblib
    must be installed.

Notes:
    - Nothing here reads the real pair database or the real models folder.
"""
import hashlib
import json
import shutil
import sqlite3
from dataclasses import replace
from datetime import date
from pathlib import Path

import joblib
import numpy as np
import pytest

import tests.model_lab_fixture as fixture
from kalshi_betting import backtester, config, model_lab, model_live, model_wrappers, pair_db

from .test_model_changes import _LOAD, _python
from .test_model_lab import _SMALL, _ended_process_number

AVERAGE = "equal_average"
FOUR = ("logit", "random_forest", "xgboost", "neural_network")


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
    return fixture.write_model_lab_fixture(tmp_path_factory.mktemp("average_db") / "pairs.sqlite")


@pytest.fixture(scope="module")
def off_run(base_db, tmp_path_factory) -> model_lab.TrainingRun:
    """A training run with the average off."""
    folder = tmp_path_factory.mktemp("average_off")
    return model_lab.train(base_db, folder / "models", log_file=folder / "lab.log")


@pytest.fixture(scope="module")
def average_run(base_db, off_run, tmp_path_factory) -> model_lab.TrainingRun:
    """The next run on a copy of that run's folder, with the average switched on."""
    folder = tmp_path_factory.mktemp("average_on")
    shutil.copytree(off_run.out_dir, folder / "models")
    return _train(base_db, folder / "models")


def _train(db: Path, folder: Path, on: bool = True) -> model_lab.TrainingRun:
    """Train into a folder with the average on, or off."""
    with pytest.MonkeyPatch.context() as patcher:
        patcher.setattr(config, "MODEL_EQUAL_AVERAGE", on)
        return model_lab.train(db, folder, log_file=folder.parent / "lab.log")


@pytest.fixture
def folder(average_run, tmp_path) -> Path:
    """A copy of the averaged run's folder that a test may change."""
    return Path(shutil.copytree(average_run.out_dir, tmp_path / "models"))


def _rows(path: Path, sql: str, params=()) -> list[tuple]:
    """Read rows from a SQLite file, read-only."""
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def _change(path: Path, sql: str, params=()) -> int:
    """Change a SQLite file; how many rows changed."""
    conn = sqlite3.connect(path)
    with conn:
        changed = conn.execute(sql, params).rowcount
    conn.close()
    return changed


def _forecasts(path: Path) -> dict[tuple, dict[str, float]]:
    """Each row forecast -> each kind's forecast of it."""
    told: dict[tuple, dict[str, float]] = {}
    for kind, a, b, ts, p in _rows(path, "SELECT kind, ticker_a, ticker_b, ts, p FROM forecasts"):
        told.setdefault((a, b, ts), {})[kind] = p
    return told


def _mean(chances) -> float:
    """The plain average of four chances, added up in the kinds' order."""
    first, second, third, fourth = chances
    return (first + second + third + fourth) / 4


# ── Off, as shipped ───────────────────────────────────────────────────────────

def test_it_is_off_as_shipped():
    source = Path(config.__file__).read_text(encoding="utf-8")
    assert "\nMODEL_EQUAL_AVERAGE = False\n" in source
    assert model_lab.kinds_asked_for() == config.MODEL_KINDS == FOUR


def test_a_run_with_it_off_never_mentions_it(off_run, monkeypatch, capsys):
    kinds = {kind for kind, *_ in off_run.final_models}
    assert kinds == set(FOUR) and not off_run.not_trained and off_run.changes == ()
    for table in ("months", "month_checks", "forecasts", "first_buys", "finals"):
        found = {kind for kind, in _rows(off_run.predictions_file,
                                         f"SELECT DISTINCT kind FROM {table}")}
        assert found == set(FOUR), table
    assert "Equal average" not in (off_run.out_dir.parent / "lab.log").read_text()
    model_lab._print_run(off_run, Path("lab.log"), show_pins_hint=True)
    monkeypatch.setattr(config, "MODELS_DIR", off_run.out_dir)
    assert model_lab.main(["--show-pins"]) == 0
    assert "Equal average" not in capsys.readouterr().out


def test_a_saved_choice_of_it_is_read_whatever_the_switch_says(average_run, monkeypatch):
    """Or every live run would stop as soon as the average was switched off."""
    assert config.MODEL_EQUAL_AVERAGE is False
    kind, file, digest, *_ = average_run.final_models[-1]
    pin = config.ModelPin(kind=kind, file=file, digest=digest)
    saved = replace(config.live_settings(), model=pin,
                    **config.model_fixed_toggles(config.MODEL_RULES_ALL))
    assert kind == AVERAGE and saved.model == pin
    monkeypatch.setattr(config, "MODELS_DIR", average_run.out_dir)
    assert config.check_model_pin(pin) is None
    assert model_live.load_pinned_model(pin).pin == pin


# ── On ────────────────────────────────────────────────────────────────────────

def test_switching_it_on_trains_no_model_again(off_run, average_run):
    assert average_run.changes == ("equal_average",) and not average_run.not_trained
    for kind in FOUR:
        assert average_run.months_trained[kind] == () and average_run.rows_scored[kind] == 0
    assert average_run.months_trained[AVERAGE] == average_run.tested_months
    (rows,), = _rows(average_run.predictions_file, "SELECT COUNT(*) FROM test_rows")
    assert average_run.rows_scored[AVERAGE] == rows > 0
    assert average_run.finals_trained == (AVERAGE,)
    # The four are the files the earlier run wrote, with the same scores
    assert average_run.final_models[:4] == off_run.final_models
    for table in ("entry_check", "calibration", "importance", "history", "month_checks"):
        found = getattr(average_run, table)
        assert {kind: found[kind] for kind in FOUR} == getattr(off_run, table), table


def test_every_months_forecast_is_the_plain_average_of_the_four(average_run):
    path = average_run.predictions_file
    told = _forecasts(path)
    assert told
    for chances in told.values():
        assert set(chances) == set(config.MODEL_FILE_KINDS)
        assert chances[AVERAGE] == _mean(chances[kind] for kind in FOUR)
    keys: dict[str, dict[str, str]] = {}
    for kind, month, key in _rows(path, "SELECT kind, month, key FROM months"):
        keys.setdefault(month, {})[kind] = key
    assert len(keys) == len(average_run.tested_months)
    for held in keys.values():
        assert held[AVERAGE] == hashlib.sha256(json.dumps(
            ["equal-average-1", *(held[kind] for kind in FOUR)]).encode()).hexdigest()
    # No forecast is under another key than its month's
    assert _rows(path, "SELECT COUNT(*) FROM forecasts AS f JOIN test_rows AS t USING "
                       "(ticker_a, ticker_b, ts) JOIN months AS m ON m.kind = f.kind "
                       "AND m.month = t.month WHERE m.key <> f.key")[0][0] == 0


def test_it_is_scored_on_the_hours_the_four_learned_from(base_db, average_run):
    """Each month's scores there are the average's, though no month's model file holds it."""
    month = date(2026, 8, 1)
    constants = model_lab._constants_now()
    conn = pair_db.open_read_only(base_db)
    try:
        facts = model_lab._read_database(conn, base_db)
        training = model_lab._training_set(conn, facts, model_lab._plan(facts, month, constants),
                                           constants)
    finally:
        conn.close()
    names, = _rows(average_run.predictions_file, "SELECT model_file FROM months WHERE kind = ? "
                                                 "AND month = '2026-08'", (AVERAGE,))
    files = names[0].split(", ")
    assert [name.split("-")[0] for name in files] == list(FOUR)
    learned = ~training.held
    chances = [joblib.load(average_run.out_dir / config.MODEL_WALK_FORWARD_DIRNAME / name)[
        "model"].predict_proba(training.inputs[learned])[:, 1].astype(np.float64)
        for name in files]
    gap = training.inputs[learned, training.plan.columns.index("gate_mid_spread")]
    want = model_lab._scores_beside_price(_mean(chances), gap, training.paid[learned],
                                          facts.group[training.pair[learned]])
    checks = {entry[0]: entry for entry in average_run.month_checks[AVERAGE]}
    assert checks[month][1] == want
    # It has no calibration of its own to turn an order around
    assert {entry[-1] for entry in checks.values()} == {None}
    assert set(checks) == set(average_run.tested_months)


def test_its_months_have_the_scores_of_its_own_forecasts(average_run):
    """By month it learned from what the four learned from, and its scores are its own."""
    path = average_run.predictions_file
    for mine, logit in zip(average_run.history[AVERAGE], average_run.history["logit"],
                           strict=True):
        assert (mine[0], *mine[3:]) == (logit[0], *logit[3:])
        rows = _rows(path, "SELECT f.p, t.pair_paid FROM forecasts AS f JOIN test_rows AS t "
                           "USING (ticker_a, ticker_b, ts) WHERE f.kind = ? AND t.month = ? "
                           "AND t.test = 1 AND t.sampled = 1", (AVERAGE, f"{mine[0]:%Y-%m}"))
        assert mine[2] == pytest.approx(np.mean([(p - paid) ** 2 for p, paid in rows]))
    assert average_run.entry_check[AVERAGE]["all"]["pairs"] > 0
    assert average_run.calibration[AVERAGE] and AVERAGE not in average_run.importance


def test_its_file_holds_the_four_final_models(average_run, tmp_path):
    """The file a live run would load gives the average of the other four files' forecasts."""
    folder, finals = average_run.out_dir, average_run.final_models
    held = {kind: joblib.load(folder / file) for kind, file, *_ in finals}
    mine = held[AVERAGE]
    assert isinstance(mine["model"], model_wrappers.EqualAverage)
    assert (mine["kind"], mine["format"]) == (AVERAGE, config.MODEL_FILE_FORMAT)
    assert mine["key"] == hashlib.sha256(json.dumps(
        ["equal-average-1", *(held[kind]["key"] for kind in FOUR)]).encode()).hexdigest()
    for name in ("columns", "onehot", "versions", "training_pairs", "training_events",
                 "calibration_events", "calibrated", "data_through", "pair_data_format"):
        assert mine[name] == held["logit"][name], name
    rng = np.random.default_rng(5)
    rows = rng.uniform(0.0, 0.6, size=(40, len(mine["columns"]))).astype(np.float32)
    rows[rng.random(rows.shape) < 0.2] = np.nan
    want = _mean(model_live.forecast(held[kind]["model"], rows) for kind in FOUR)
    assert model_live.forecast(mine["model"], rows).tolist() == want.tolist()
    # And in a process that never imported the training code, loaded as a live run loads it
    np.save(tmp_path / "rows.npy", rows)
    told = json.loads(_python(_LOAD, folder, json.dumps([entry[:3] for entry in finals]),
                              tmp_path / "rows.npy"))
    np.testing.assert_allclose(told[AVERAGE], want, atol=1e-12)


def test_a_second_run_reads_no_model_and_writes_no_file(base_db, average_run, folder, monkeypatch):
    read = []
    real = model_lab._load_month_model
    monkeypatch.setattr(model_lab, "_load_month_model",
                        lambda path, *rest: read.append(path) or real(path, *rest))
    again = _train(base_db, folder)
    assert not read and again.finals_trained == ()
    assert not any(again.months_trained.values()) and not any(again.rows_scored.values())
    assert again.months_reused[AVERAGE] == average_run.tested_months
    assert again.final_models == average_run.final_models
    assert again.month_checks == average_run.month_checks
    assert _forecasts(again.predictions_file) == _forecasts(average_run.predictions_file)


def test_switching_it_off_again_keeps_its_file_and_drops_its_results(base_db, off_run,
                                                                     average_run, folder,
                                                                     monkeypatch):
    again = _train(base_db, folder, on=False)
    assert again.changes == () and AVERAGE not in again.not_trained
    assert again.final_models == off_run.final_models and not again.finals_trained
    assert again.history == off_run.history and again.month_checks == off_run.month_checks
    assert _forecasts(again.predictions_file) == _forecasts(off_run.predictions_file)
    # Its file is still there for a live run that was told to trade it
    monkeypatch.setattr(config, "MODELS_DIR", folder)
    kind, file, digest, *_ = average_run.final_models[-1]
    assert config.check_model_pin(config.ModelPin(kind=kind, file=file, digest=digest)) is None
    assert AVERAGE in {entry.kind for entry in config.read_model_manifest()}


@pytest.mark.parametrize("kind", ["logit", AVERAGE])
def test_a_row_without_a_forecast_is_averaged_again(base_db, average_run, folder, kind):
    """
    Whichever forecast was missing, only those rows are done again.

    A model adds up its score in 32-bit numbers. Asked for seven rows on
    their own it can round them a little differently than among a month's,
    and by how much depends on the machine.
    """
    path = folder / config.MODEL_PREDICTIONS_FILENAME
    redone = _rows(path, "SELECT ticker_a, ticker_b, ts FROM test_rows LIMIT 7")
    assert _change(path, "DELETE FROM forecasts WHERE kind = ? AND (ticker_a, ticker_b, ts) IN "
                         "(SELECT ticker_a, ticker_b, ts FROM test_rows LIMIT 7)", (kind,)) == 7
    if kind == "logit":
        # As if it had been averaged from another forecast of these rows
        _change(path, "UPDATE forecasts SET p = 0.123 WHERE kind = ? AND (ticker_a, ticker_b, ts) "
                      "IN (SELECT ticker_a, ticker_b, ts FROM test_rows LIMIT 7)", (AVERAGE,))
    fixture.keep_checksum(folder)
    again = _train(base_db, folder)
    assert again.rows_scored == {**dict.fromkeys(FOUR, 0), kind: 7, AVERAGE: 7}
    after, before = (_forecasts(run.predictions_file) for run in (again, average_run))
    assert set(after) == set(before)
    for row, chances in after.items():
        assert chances[AVERAGE] == _mean(chances[one] for one in FOUR)
        for one, chance in chances.items():
            if row in redone and kind == "logit" and one in ("logit", AVERAGE):
                # These seven are all so close to 1 that rounding moves them far less than this
                assert chance == pytest.approx(before[row][one], abs=1e-8)
            else:
                assert chance == before[row][one]


def test_a_change_to_one_model_gives_a_new_average(base_db, average_run, folder, monkeypatch):
    params = json.loads(json.dumps(config.MODEL_PARAMS))
    params["logit"]["C"] = 0.5
    monkeypatch.setattr(config, "MODEL_PARAMS", params)
    again = _train(base_db, folder)
    assert set(again.finals_trained) == {"logit", AVERAGE}
    assert again.months_trained[AVERAGE] == again.tested_months
    before = {(month, key) for month, key in _rows(
        average_run.predictions_file, "SELECT month, key FROM months WHERE kind = ?", (AVERAGE,))}
    after = {(month, key) for month, key in _rows(
        again.predictions_file, "SELECT month, key FROM months WHERE kind = ?", (AVERAGE,))}
    assert len(after) == len(before) and not after & before
    for chances in _forecasts(again.predictions_file).values():
        assert chances[AVERAGE] == _mean(chances[kind] for kind in FOUR)


# ── When one of the four is missing ───────────────────────────────────────────

def _left_out(run: model_lab.TrainingRun, kind: str) -> None:
    """Check that a run has neither one kind nor the average, and says why of both."""
    name = config.MODEL_NAMES[kind]
    assert set(run.not_trained) == {kind, AVERAGE}
    assert run.not_trained[AVERAGE] == (
        "The Equal average model was not trained: it needs all four models, and this run has no "
        f"{name} model.")
    assert [one for one, *_ in run.final_models] == [one for one in FOUR if one != kind]
    for table in ("months", "month_checks", "forecasts", "first_buys", "finals"):
        assert _rows(run.predictions_file, f"SELECT COUNT(*) FROM {table} WHERE kind IN (?, ?)",
                     (kind, AVERAGE))[0][0] == 0, table


def test_without_one_library_there_is_no_average(base_db, folder, monkeypatch, capsys):
    monkeypatch.setattr(model_lab, "_libraries_missing", lambda kinds: {"xgboost": "gone"})
    run = _train(base_db, folder)
    _left_out(run, "xgboost")
    model_lab._print_run(run, Path("lab.log"), show_pins_hint=False)
    assert run.not_trained[AVERAGE] in capsys.readouterr().out


@pytest.mark.parametrize("fails_at", ["a month", "the end"])
def test_when_one_model_fails_there_is_no_average(base_db, folder, monkeypatch, fails_at):
    """Whether its training fails in the middle of the test or only its final model does."""
    if fails_at == "a month":
        gone, = (folder / config.MODEL_WALK_FORWARD_DIRNAME).glob("neural_network-2026-08-*")
    else:
        gone, = folder.glob("neural_network-*")
    gone.unlink()
    real = model_lab._fit

    def fail(kind, *rest):
        """Fail for the neural network, whose file is missing."""
        if kind == "neural_network":
            raise RuntimeError("no memory")
        return real(kind, *rest)

    monkeypatch.setattr(model_lab, "_fit", fail)
    run = _train(base_db, folder)
    _left_out(run, "neural_network")
    assert "no memory" in run.not_trained["neural_network"]


def test_with_no_month_to_test_it_has_the_same_reason_as_the_four(base_db, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "MODEL_MIN_TRAIN_PAIRS", 100_000)
    on, off = (_train(base_db, tmp_path / "models", on=on) for on in (True, False))
    assert tuple(on.not_trained) == config.MODEL_FILE_KINDS and tuple(off.not_trained) == FOUR
    assert on.not_trained[AVERAGE] == on.not_trained["logit"].replace("Logit", "Equal average")


# ── Choosing it, and its files ────────────────────────────────────────────────

def test_show_pins_and_the_printed_run_list_it(average_run, monkeypatch, capsys):
    monkeypatch.setattr(config, "MODELS_DIR", average_run.out_dir)
    assert model_lab.main(["--show-pins"]) == 0
    printed = capsys.readouterr().out
    file = average_run.final_models[-1][1]
    assert file.startswith("equal_average-") and file in printed
    assert printed.count("--model=") == 5
    model_lab._print_run(average_run, Path("lab.log"), show_pins_hint=False)
    assert f"Equal average: {average_run.out_dir / file} (trained)" in capsys.readouterr().out


def test_a_part_of_its_file_left_by_a_stopped_run_is_removed(tmp_path):
    left = tmp_path / f".equal_average.joblib.{_ended_process_number()}.tmp"
    left.write_bytes(b"part of a file")
    model_lab._remove_dead_temporaries(tmp_path)
    assert not left.exists()


def test_the_backtest_shows_it_beside_the_four(average_run):
    """Its views, its scores against the price and its shape check, from a real training run."""
    saved = replace(config.live_settings(), tier_floors=False, spread_band=(0.0, 1.0),
                    size_cap=0.2)
    results = backtester._model_results(
        average_run, saved=backtester._saved_rule(saved, date(2026, 12, 17), 0.2), entries=[],
        saved_entries=[], start_date=average_run.tested_months[0], initial_balance=1_000.0,
        run_k=0.75, series_categories=None, live=saved)
    assert backtester.model_results_problems(results) == []
    assert results.yardstick.forecasts[-5:] == config.MODEL_FILE_KINDS
    for view in results.views.values():
        assert view.columns[:5] == tuple(config.MODEL_NAMES[kind]
                                         for kind in config.MODEL_FILE_KINDS)
    start = average_run.tested_months[0]
    rows = model_lab.scored_rows(average_run.predictions_file, AVERAGE,
                                 backtester._day_start_ts(start), "all")
    view = results.views[(start, "all")]
    assert view.metrics["brier_score"]["Equal average"][0] == pytest.approx(
        np.mean((rows.p - rows.paid) ** 2))


@pytest.mark.parametrize("on", [False, True])
def test_when_the_whole_training_failed_it_is_only_named_while_it_is_on(monkeypatch, on):
    monkeypatch.setattr(config, "MODEL_EQUAL_AVERAGE", on)
    saved = config.live_settings()
    results = backtester._model_results(
        "the disk is full", saved=backtester._saved_rule(saved, date(2026, 12, 17), 0.2),
        entries=[], saved_entries=[], start_date=date(2026, 1, 1), initial_balance=1_000.0,
        run_k=0.75, series_categories=None, live=saved)
    kinds = config.MODEL_FILE_KINDS if on else FOUR
    assert results.not_trained == dict.fromkeys(kinds, "the disk is full")
    assert backtester.model_results_problems(results) == []
