"""
File: test_model_accuracy_test.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Tests scripts/model_accuracy_test.py, which tests whether changed models
    beat Kalshi's own price. It checks each rule on a few made-up hours
    worked out by hand (how purchases are scored, the ranges, what stops a
    winner, how tries are counted, which events are new), and runs all three
    parts of the test on the made-up pair database of
    tests/model_lab_fixture.py and the forecasts file a training run made
    from it: the main try, the blend that trains nothing, and the later check
    on new events. The runs are worked out again here: the models' forecasts
    by the bot's own training, the purchases by the backtest's own picker,
    and every score from the saved purchases. It also checks that a run that
    fails, or is stopped with Ctrl-C, leaves none of its processes running.

Dependencies:
    The script, loaded from its path; kalshi_betting's backtester, config,
    model_lab, model_wrappers and pair_db; tests/model_lab_fixture.py;
    tests/test_model_lab.py's small training settings; and
    tests/test_model_yardstick.py's made-up hours. No request to Kalshi.

Notes:
    The whole runs train one month at a time in this process: fresh
    processes would not see the small settings patched here. The tests of a
    run that stops do start fresh processes, which sleep in place of
    training, so they need nothing but Python itself.
"""
import concurrent.futures
import contextlib
import csv
import hashlib
import importlib.util
import json
import multiprocessing
import os
import pathlib
import re
import runpy
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import replace
from datetime import UTC, date, datetime
from types import SimpleNamespace

import numpy as np
import pytest

from kalshi_betting import backtester, config, model_lab, model_wrappers, pair_db, pair_features

from .model_lab_fixture import write_model_lab_fixture
from .test_model_lab import _SMALL
from .test_model_yardstick import HOUR, NINE, _hour, _hours, _pair, _settings

_SCRIPT = pathlib.Path(__file__).resolve().parent.parent / "scripts" / "model_accuracy_test.py"
_spec = importlib.util.spec_from_file_location("model_accuracy_test", _SCRIPT)
script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(script)
shared_code = script.weight_test

# How far two forecasts of one model may differ through rounding alone, with room to spare
_ROUNDING = 1e-5
_FOREST = "random_forest"
# The switches to training, and the settings each kind has to pick from, as config.py ships
# them, read before any test patches them
_SHIPPED = {"price_start": config.MODEL_PRICE_START, "calibration": config.MODEL_CALIBRATION,
            "sized_to_events": config.MODEL_SIZED_TO_EVENTS,
            "tuning_grids": config.MODEL_TUNING_GRIDS}


def _range(value: float, low: float | None, high: float | None):
    """A score's range, written by hand."""
    return shared_code.Range(value, low, high)


# ── Before anything runs ──────────────────────────────────────────────────────

@pytest.mark.parametrize("module", ["bot", "shared"])
def test_the_code_of_another_folder_is_refused_before_anything_is_made(monkeypatch, tmp_path,
                                                                       capsys, module):
    script.refuse_other_code()
    monkeypatch.setattr(config, "MODEL_ACCURACY_TEST_DIR", tmp_path / "test")
    package = script.kalshi_betting if module == "bot" else shared_code
    monkeypatch.setattr(package, "__file__", str(tmp_path / "elsewhere" / "__init__.py"))
    assert script.main(["--db", "none", "--settings", "none", "--forecasts", "none"]) == 1
    assert capsys.readouterr().out.startswith("Stopped: the bot's code was loaded from ")
    assert list(tmp_path.iterdir()) == []


def test_the_versions_are_today_all_together_and_each_alone():
    versions = script.versions()
    assert list(versions) == ["today", "together", "plain", "price", "events", "sized"]
    assert versions["today"].settings == {}
    # Each version's switches over config.py's, as training reads them. "today" is config.py
    # as it is, "plain" turns off the two of the script's changes that it has on, and each
    # change is one step from plain, so no two rows are alike
    shipped = replace(model_lab._constants_now(), **_SHIPPED)
    trained = {name: replace(shipped, **version.settings) for name, version in versions.items()}
    switches = {name: (made.price_start, made.calibration, made.sized_to_events)
                for name, made in trained.items()}
    assert switches == {
        "today": (True, "all_events", False),
        "together": (True, "all_events", True),
        "plain": (False, "newest_events", False),
        "price": (True, "newest_events", False),
        "events": (False, "all_events", False),
        "sized": (False, "newest_events", True)}
    # Only today's models pick their settings: a change is tested on settings that stay the same
    assert {name: [kind for kind, grid in made.tuning_grids.items() if grid]
            for name, made in trained.items()} == {
        **dict.fromkeys(versions, []), "today": ["logit", "xgboost", "neural_network"]}
    assert all(set(made.tuning_grids) == set(config.MODEL_KINDS) for made in trained.values())
    # The average trains nothing: it has a try of its own. No version changes how the
    # inputs are read: each reads them as config.py says
    assert not {"equal_average", "reshaped_inputs"} & {
        name for version in versions.values() for name in version.settings}


def test_only_the_deciding_model_has_more_than_one_seed():
    many = {(version, kind) for version in script.versions() for kind in config.MODEL_KINDS
            if script.seeds_of(version, kind) == script.SEED_COUNT == 5}
    assert many == {("today", _FOREST), ("together", _FOREST)}
    assert script.seeds_of("price", _FOREST) == script.seeds_of("together", "logit") == 1


def test_the_test_s_numbers_are_the_plan_s():
    assert (script.FIRST_MONTH, script.LAST_MONTH) == (date(2026, 1, 1), date(2026, 11, 1))
    assert (script.DRAWS, script.MIN_PURCHASES, script.TRY_LIMIT) == (10_000, 100, 6)
    assert script.DECIDING_LEVEL == pytest.approx(0.98333, abs=1e-5)
    assert (script.PROFIT_LEVEL, script.MIN_BLEND_EVENTS, script.NEW_PURCHASES) == (0.90, 30, 75)
    assert len(script.EARLIER_TRIES) == 2 and script.RIVALS == ("price", "month_k")


# ── Scoring ───────────────────────────────────────────────────────────────────

def test_a_range_is_the_middle_of_the_draws():
    drawn = np.arange(10_001) / 10_000
    whole = script.range_of((0.5, drawn), script.DECIDING_LEVEL)
    assert (whole.low, whole.high) == pytest.approx((1 / 120, 119 / 120))
    assert script.range_of((0.5, np.array([0.1, np.nan])), 0.9).low is None


def test_each_purchase_has_one_score_the_average_over_the_seeds():
    hours = _hours([_pair(name, name) for name in "PQR"],
                   [_hour("P", NINE), _hour("Q", NINE), _hour("R", NINE, paid=0)])
    bought = np.arange(3)
    chances = {"price": np.array([[0.6, 0.6, 0.6]]), "month_k": np.array([[0.7, 0.7, 0.7]]),
               "model": np.array([[0.9, 0.8, 0.3], [0.7, 0.8, 0.1]])}
    found = script.score_all(hours, chances, bought)
    price = -np.log([0.6, 0.6, 0.4])
    model = -(np.log([0.9, 0.8, 0.7]) + np.log([0.7, 0.8, 0.9])) / 2
    assert found["model"].log_loss == pytest.approx(model.mean())
    assert found["model"].brier == pytest.approx(
        np.mean([0.01, 0.04, 0.09, 0.09, 0.04, 0.01]))
    assert found["model"].average_gap == pytest.approx(3.6 / 6 - 2 / 3)
    assert (found["model"].ranking, found["price"].ranking) == (1.0, 0.0)
    against = found["model"].against["price"]
    assert against.value == pytest.approx((model - price).mean())
    # Three events drawn with repeats, by the weighting test's own draws
    counts = np.random.default_rng(config.MODEL_SEED).multinomial(3, [1 / 3] * 3, size=10_000)
    drawn = counts @ (model - price) / 3
    assert (against.low, against.high) == pytest.approx(
        tuple(np.percentile(drawn, [100 / 120, 100 - 100 / 120])))
    assert found["price"].against["price"].value == 0.0


def test_a_model_s_own_purchases_follow_the_saved_rules_with_its_own_chance():
    # Q's gap is outside the saved band; the saved k buys P and R, the model S alone
    hours = _hours([_pair(name, name) for name in "PQRS"],
                   [_hour("P", NINE), _hour("Q", NINE, yes_b=0.15), _hour("R", NINE, paid=0),
                    _hour("S", NINE + HOUR, yes_a=0.20, yes_b=0.35)])
    told = np.array([[0.1, 0.999, 0.1, 0.99], [0.1, 0.999, 0.1, 0.99]])
    settings = _settings(interval_discount=0.7)
    shared = script.shared_purchases(hours, settings)
    assert [hours.tickers[hours.pair[at]][0] for at in shared] == ["P-A", "R-A", "S-A"]
    own = script.own_purchases(hours, settings, told, shared, script.rows_of(hours))
    assert [places.tolist() for places in own.purchases] == [[3], [3]]
    earned = 1 / hours.break_even - 1
    assert own.profit.value == pytest.approx(earned[3])
    assert own.against.value == pytest.approx(
        earned[3] - (earned[0] - 1 + earned[3]) / 3)
    # Some draws hold none of its one event, so how far it could move cannot be told
    assert own.against.low is None
    assert own.cash > shared_code.START_CASH


def test_the_replay_s_hours_hold_every_fact_it_reads():
    hours = _hours([_pair("P", "E"), _pair("Q", "F")],
                   [_hour("P", NINE), _hour("Q", NINE, yes_a=0.3, paid=0)])
    rows = script.rows_of(hours)
    np.testing.assert_allclose(rows.gap, [0.4, 0.3])
    np.testing.assert_allclose(rows.cost, [0.6, 0.7])
    np.testing.assert_allclose(rows.fee, [0.02, 0.02])
    # From 9 AM Pacific on 1 June to the end of 11 September
    assert rows.days.tolist() == [102, 102] and rows.known_ts.tolist() == [1_900_000_000] * 2


# ── The answer ────────────────────────────────────────────────────────────────

def _passing() -> tuple:
    """Scores and own purchases that break no rule."""
    better = _range(-0.05, -0.08, -0.01)
    return (script.Scores(0.5, 0.2, 0.3, 0.01, {"price": better, "month_k": better}),
            script.Own([np.arange(3)], _range(0.1, 0.0, 0.2), _range(-0.01, -0.05, 0.03), 1.0))


def test_a_version_passes_only_when_it_breaks_no_rule():
    scores, own = _passing()
    assert script.reasons_against(scores, own, 100, 6) == []
    for rival, words in (("price", "Kalshi's price"), ("month_k", "the monthly k")):
        # A range that reaches 0 is not clearly below it
        worse = replace(scores, against={**scores.against, rival: _range(-0.05, -0.08, 0.0)})
        (reason,) = script.reasons_against(worse, own, 100, 3)
        assert words in reason
    (reason,) = script.reasons_against(scores, own, 99, 3)
    assert "99 purchases" in reason
    (reason,) = script.reasons_against(scores, replace(own, against=_range(-.2, -.3, -.01)), 100, 3)
    assert "earned clearly less" in reason
    (reason,) = script.reasons_against(scores, replace(own, against=_range(0.3, None, None)), 100,
                                       3)
    assert "too little itself" in reason
    (reason,) = script.reasons_against(scores, own, 100, 7)
    assert "try 7" in reason


def test_its_own_profit_can_never_make_a_winner():
    scores, own = _passing()
    lost = replace(scores, against={**scores.against, "price": _range(0.01, -0.02, 0.05)})
    rich = replace(own, against=_range(0.9, 0.8, 1.0))
    assert len(script.reasons_against(lost, rich, 5_000, 3)) == 1


# Another value for each saved setting that may pick the purchases
_ANOTHER = {"interval_discount": 0.7, "spread_band": (0.05, 0.40), "tier_floors": True,
            "buy_min_days_to_close": 3, "exclude_categories": ("Politics",),
            "exclude_tags": ("BTC",)}


class _Watched:
    """Saved settings that note the name of every one that is read."""

    def __init__(self, settings: config.LiveSettings) -> None:
        self._settings, self.read = settings, set()

    def __getattr__(self, name: str):
        """Note the setting's name and give its value."""
        self.read.add(name)
        return getattr(self._settings, name)


def test_a_try_is_named_by_every_saved_rule_that_picks_the_purchases():
    """The picker is watched as it reads the settings; another value of any it reads is another try."""
    saved = _settings(exclude_categories=("Economics",), exclude_tags=("ETH", "Sports · Golf"))
    watched = _Watched(saved)
    hours = _hours([_pair("A", "A")], [_hour("A", NINE)])
    assert len(backtester.yardstick_purchases(hours, watched)) == 1
    assert watched.read == set(_ANOTHER)
    inputs = script.Inputs(hours, saved, None, SimpleNamespace(data_through=_DAY), None,
                           model_lab._constants_now())

    def facts(**changes) -> dict:
        """The main try's facts with some saved settings changed, as they are read back from a file."""
        return json.loads(json.dumps(script.try_facts(
            "main", replace(inputs, settings=replace(saved, **changes)), [_DAY])))

    assert facts() == script.try_facts("main", inputs, [_DAY])
    for name in watched.read:
        assert facts(**{name: _ANOTHER[name]}) != facts(), name
    # The order of the excluded names, and settings that pick no purchase, make no other try
    assert facts(exclude_tags=("Sports · Golf", "ETH")) == facts()
    assert facts(size_cap=0.05) == facts()


@pytest.mark.parametrize("name, value", [
    ("MODEL_LAST_STEP_PULL", 4.0), ("MODEL_LEAST_SLOPE", 0.3),
    ("MODEL_PROBABILITY_BOUNDS", (0.01, 0.99)), ("MODEL_SEED", 7),
    ("MODEL_RESHAPED_INPUTS", False)])
def test_a_try_is_named_by_every_number_its_training_reads(monkeypatch, name, value):
    """The last step's numbers too, which training reads for itself from config.py."""
    def facts() -> dict:
        """The main try's facts with config.py as it is now."""
        return script.try_facts("main", script.Inputs(
            None, _settings(), None, SimpleNamespace(data_through=_DAY), None,
            model_lab._constants_now()), [_DAY])

    monkeypatch.setattr(config, "MODEL_RESHAPED_INPUTS", True)
    before = facts()
    assert facts() == before == json.loads(json.dumps(before))
    monkeypatch.setattr(config, name, value)
    assert facts() != before


def test_a_try_names_what_its_models_read(monkeypatch, tmp_path):
    """Reshaped inputs name a try only when they are on, by each of their numbers. The columns
    kept as stored always name it, so a try from before models read them is another."""
    def facts() -> dict:
        """The main try's facts with config.py as it is now."""
        return script.try_facts("main", script.Inputs(
            None, _settings(), None, SimpleNamespace(data_through=_DAY), None,
            model_lab._constants_now()), [_DAY])

    monkeypatch.setattr(config, "MODEL_RESHAPED_INPUTS", False)
    assert "reshape" not in json.dumps(facts())
    monkeypatch.setattr(config, "MODEL_RESHAPED_INPUTS", True)
    before = facts()
    assert before == json.loads(json.dumps(before))
    monkeypatch.setattr(config, "MODEL_RESHAPE_SCORE_PULL", 10)
    assert facts() != before
    now = facts()
    assert now["kept_as_stored"] == list(pair_features.KEPT_AS_STORED_COLUMNS)
    # Models that read none of them, or one fewer, used up another try
    used = script.count_tries(tmp_path, now)
    without = {name: value for name, value in now.items() if name != "kept_as_stored"}
    assert script.count_tries(tmp_path, without) == used + 1
    monkeypatch.setattr(pair_features, "KEPT_AS_STORED_COLUMNS",
                        pair_features.KEPT_AS_STORED_COLUMNS[:-1])
    assert script.count_tries(tmp_path, facts()) == used + 2


def test_the_same_try_again_is_not_another(tmp_path):
    one, other = {"try": "main", "months": ["2026-01", "2026-11"]}, {"try": "main", "months": []}
    assert [script.count_tries(tmp_path, facts) for facts in (one, one, other, one)] == [3, 3, 4, 4]


# ── New events ────────────────────────────────────────────────────────────────

def _new_check(chance: float, share_paid: float, purchases: int = 100, rival: float = 0.5):
    """The later check on made-up purchases, each event's pair forecast alike."""
    won = round(purchases * share_paid)
    names = [f"P{at:03d}" for at in range(purchases)]
    hours = _hours([_pair(name, name) for name in names],
                   [_hour(name, NINE, paid=int(at < won)) for at, name in enumerate(names)])
    told = np.full((2, purchases), chance)
    bought = np.arange(purchases)
    chances = {"price": np.full((1, purchases), rival), "month_k": np.full((1, purchases), rival),
               ("together", _FOREST): told}
    return script.new_event_lines(hours, script.score_all(hours, chances, bought),
                                  ("together", _FOREST), told, bought, date(2026, 12, 24))


def test_a_winner_stays_safe_only_while_it_is_no_worse_and_near_what_happened():
    assert _new_check(0.65, 0.65, rival=0.9)[0] is True
    # Two standard errors at 100 purchases and a 65% chance are 9.5 points
    assert _new_check(0.65, 0.56, rival=0.9)[0] is True
    assert _new_check(0.65, 0.55, rival=0.9)[0] is False
    safe, lines = _new_check(0.70, 0.62, rival=0.62)
    assert safe is False and any(line.startswith("- No: Its log loss") for line in lines)
    # As good as a rival is no worse than it; the least bit worse is worse
    assert _new_check(0.65, 0.65, rival=0.65)[0] is True
    assert _new_check(0.651, 0.65, rival=0.65)[0] is False
    assert _new_check(0.65, 0.65, rival=0.651)[0] is True
    safe, lines = _new_check(0.65, 0.65, purchases=74)
    assert safe is None and "Too early to say" in lines[2]


# ── The whole test, on the made-up database ───────────────────────────────────

# The saved rules: most made-up pairs are bought, and Economics is left out
_RULES = {"tier_floors": False, "spread_band": (0.02, 0.60), "interval_discount": 0.2,
          "buy_min_days_to_close": None, "exclude_categories": ("Economics",), "size_cap": 0.1}
# The months the whole runs test, and the day the later check calls the main try's
_MONTHS = ("2026-07", "2026-08")
_DAY = date(2026, 8, 5)


@pytest.fixture(scope="module")
def files(tmp_path_factory) -> dict:
    """
    The three files the test reads: the made-up database, a training run's forecasts, settings.

    Yields:
        dict: "db", "forecasts", "settings", "models" (the training run's
            folder), "home" (an empty folder) and "before" (each file's
            SHA-256), with the small training settings patched in until the
            module's last test.
    """
    home = tmp_path_factory.mktemp("accuracy")
    with pytest.MonkeyPatch.context() as patcher:
        for name, value in _SMALL.items():
            patcher.setattr(config, name, value)
        patcher.setattr(script, "SEED_COUNT", 2)
        db = write_model_lab_fixture(home / "pairs.sqlite")
        run = model_lab.train(db, home / "models", log_file=home / "lab.log")
        patcher.setattr(config, "LIVE_DEFAULTS_FILE", home / "live_defaults.json")
        config.save_live_defaults(replace(config.live_settings(), **_RULES), source="")
        read = {"db": db, "forecasts": run.predictions_file, "settings":
                home / "live_defaults.json"}
        yield {**read, "models": home / "models", "home": home, "before": _digests(read, home)}


def _digests(read: dict, home: pathlib.Path) -> dict[str, str]:
    """The SHA-256 of the three files and of everything in the models folder."""
    return {str(path): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in (*read.values(), *sorted((home / "models").rglob("*")))
            if path.is_file()}


def _run(files: dict, folder: pathlib.Path, *options: str) -> int:
    """Run the script into a folder, on _MONTHS unless the options name others."""
    with pytest.MonkeyPatch.context() as patcher:
        patcher.setattr(config, "MODEL_ACCURACY_TEST_DIR", folder)
        months = [] if "--first-month" in options else [
            "--first-month", _MONTHS[0], "--last-month", _MONTHS[1]]
        return script.main(["--db", str(files["db"]), "--settings", str(files["settings"]),
                            "--forecasts", str(files["forecasts"]), "--workers", "1", *months,
                            *options])


@pytest.fixture(scope="module")
def main_run(files) -> pathlib.Path:
    """The folder a main try on July and August 2026 leaves."""
    folder = files["home"] / "main"
    assert _run(files, folder) == 0
    return folder


def _purchases(folder: pathlib.Path) -> list[dict]:
    """The rows of the saved purchases."""
    with open(folder / "purchases.csv", newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def test_it_writes_only_to_its_own_folder(files, main_run):
    read = {name: files[name] for name in ("db", "forecasts", "settings")}
    assert _digests(read, files["home"]) == files["before"]
    assert {path.name for path in main_run.iterdir()} == {
        "pair_data.sqlite", "forecasts", "main_try.md", "main_try.json", "purchases.csv",
        "settings.json", "test.log", "tries.json"}


def _live_hours(files: dict):
    """July's and August's live run hours, read by the bot's own reader."""
    hours = model_lab.yardstick_hours(files["forecasts"], ())
    kept = np.isin(hours.month, [at for at, month in enumerate(hours.months)
                                 if month.month in (7, 8)]) & hours.live_run
    return hours, kept


def test_the_shared_purchases_are_the_models_page_s(files, main_run):
    hours, kept = _live_hours(files)
    settings = replace(config.live_settings(), **_RULES)
    bought = backtester.yardstick_purchases(hours, settings, among=kept)
    assert len(bought) > 5
    shared = [(row["contract_a"], row["contract_b"], int(row["ts"]))
              for row in _purchases(main_run) if row["picked_by"] == "saved k"]
    assert shared == [(*hours.tickers[hours.pair[at]], int(hours.ts[at])) for at in bought]
    simple = backtester.yardstick_forecasts(hours, 0.2)
    rows = [row for row in _purchases(main_run) if row["picked_by"] == "saved k"]
    for name in ("price", "month_k", "saved_k"):
        np.testing.assert_allclose([float(row[f"p_{name}_1"]) for row in rows],
                                   simple[name][bought], rtol=1e-12)


@pytest.mark.parametrize("version, kind, seed", [
    ("today", _FOREST, 1), ("together", _FOREST, 2), ("events", "logit", 1),
    ("sized", "xgboost", 1)])
def test_each_model_is_the_bot_s_own_training(files, main_run, version, kind, seed):
    """Trained again here for August, it gives the same chances for August's purchases."""
    rows = [row for row in _purchases(main_run) if row["hour_utc"].startswith("2026-08")]
    assert rows
    conn = pair_db.open_read_only(files["db"])
    try:
        db = model_lab._read_database(conn, files["db"])
        settings = replace(model_lab._constants_now(), **script.versions()[version].settings)
        plan = model_lab._plan(db, date(2026, 8, 1), settings)
        training = model_lab._training_set(conn, db, plan, settings)
        model, _ = model_lab._fit(kind, training,
                                  replace(settings, seed=settings.seed + seed - 1))
        for row in rows:
            index = list(zip(db.ticker_a, db.ticker_b, strict=True)).index(
                (row["contract_a"], row["contract_b"]))
            ts, snapshots = model_lab._pair_rows(conn, int(db.pair_id[index]),
                                                 start_ts=int(row["ts"]),
                                                 end_ts=int(row["ts"]) + 1)
            assert len(ts) == 1
            inputs = model_lab._inputs(db, np.array([index]), snapshots)[:, plan.column_index]
            assert float(row[f"p_{version}-{kind}_{seed}"]) == pytest.approx(
                float(np.clip(model_lab._forecast(model, inputs)[0],
                              *config.MODEL_PROBABILITY_BOUNDS)), abs=_ROUNDING)
    finally:
        conn.close()


def test_the_scores_can_be_worked_out_again_from_the_purchases(main_run):
    rows = [row for row in _purchases(main_run) if row["picked_by"] == "saved k"]
    paid = np.array([int(row["paid"]) for row in rows])
    told = np.array([[float(row[f"p_together-{_FOREST}_{seed}"]) for row in rows]
                     for seed in (1, 2)])
    price = np.clip([float(row["p_price_1"]) for row in rows], *config.MODEL_PROBABILITY_BOUNDS)
    loss = -np.log(np.where(paid == 1, told, 1 - told)).mean()
    against = loss + np.log(np.where(paid == 1, price, 1 - price)).mean()
    line = next(line for line in (main_run / "main_try.md").read_text().splitlines()
                if line.startswith("| Changes 1, 2 and 4 together: Random forest | "))
    cells = [cell.strip() for cell in line.split("|")[1:-1]]
    assert cells[1] == f"{loss:.4f}" and cells[2].startswith(f"{against:+.4f} (")


def test_the_report_gives_the_answer_the_tries_and_every_version(main_run):
    report = (main_run / "main_try.md").read_text()
    # So few purchases can never pass
    assert "**No. Keep the simple rule: trade with your k, not with a model.**" in report
    assert f"it needs {script.MIN_PURCHASES}." in report
    assert "Tries used so far on these months: 3 of 6" in report
    for version in script.versions().values():
        for kind in config.MODEL_KINDS:
            assert f"| {version.label}: {config.MODEL_NAMES[kind]} |" in report
    assert "Economics" not in report
    assert json.loads((main_run / "settings.json").read_text())["excluded_categories"] == [
        "Economics"]


def test_a_version_that_knows_the_answers_passes(files, tmp_path, monkeypatch, capsys):
    """Over every month, with forecasts handed over in place of trained ones."""
    def told(_inputs, hours, wanted, *_rest):
        """The changed random forest nearly knows what happened; every other model says a half."""
        sure = np.where(hours.paid == 1, 0.97, 0.03)
        return {run: np.tile(sure if run == ("together", _FOREST) else np.full(len(sure), 0.5),
                             (seeds, 1)) for run, seeds in wanted.items()}

    monkeypatch.setattr(script, "make_forecasts", told)
    monkeypatch.setattr(script, "MIN_PURCHASES", 10)
    assert _run(files, tmp_path, "--first-month", "2026-03") == 0
    assert "Answer: the changed random forest passes" in capsys.readouterr().out
    report = (tmp_path / "main_try.md").read_text()
    assert "**Yes: the random forest with changes 1, 2 and 4 passes.**" in report
    assert "trade it only with Model rules on \"My rules\"" in report
    assert f"`--new-since {datetime.now(UTC).date()}`" in report
    assert "by adding `--average` to this command. That is another try." in report
    assert json.loads((tmp_path / "main_try.json").read_text())["passed"] is True


def test_a_second_run_trains_nothing_and_says_the_same(files, main_run, tmp_path, monkeypatch):
    folder = tmp_path / "again"
    shutil.copytree(main_run, folder)

    def refuse(*_args):
        """Stand in for the training, which a second run must not start."""
        raise AssertionError("a model was trained again")

    monkeypatch.setattr(model_lab, "_fit", refuse)
    assert _run(files, folder) == 0
    for name in ("main_try.md", "main_try.json", "purchases.csv", "tries.json"):
        assert (folder / name).read_text() == (main_run / name).read_text()


def test_a_model_s_key_changes_with_everything_its_forecasts_depend_on(files, monkeypatch):
    base = model_lab._constants_now()
    usual = {"month": date(2026, 7, 1), "version": script.versions()["today"], "kind": "logit",
             "seeds": 1, "hours_digest": "a", "database_digest": "b", "base": base}
    keys = {script.model_key(**usual)}
    assert script.model_key(**usual) in keys
    for change in ({"month": date(2026, 8, 1)}, {"version": script.versions()["events"]},
                   {"kind": _FOREST}, {"seeds": 2}, {"hours_digest": "c"},
                   {"database_digest": "c"}, {"base": replace(base, seed=base.seed + 1)}):
        keys.add(script.model_key(**{**usual, **change}))
    monkeypatch.setattr(config, "installed_model_libraries", lambda: {"numpy": "0"})
    keys.add(script.model_key(**usual))
    assert len(keys) == 9


# ── The average ───────────────────────────────────────────────────────────────

_AVERAGE = ("together", "equal_average")


def _passed(main_run: pathlib.Path, folder: pathlib.Path) -> pathlib.Path:
    """A copy of the main try's folder whose answer says that it passed."""
    shutil.copytree(main_run, folder)
    answer = json.loads((folder / "main_try.json").read_text())
    assert answer["passed"] is False
    (folder / "main_try.json").write_text(json.dumps({**answer, "passed": True}))
    return folder


@pytest.fixture(scope="module")
def average_run(files, main_run) -> pathlib.Path:
    """The folder a try of the average leaves, after a main try taken to have passed."""
    folder = _passed(main_run, files["home"] / "average")
    assert _run(files, folder, "--average") == 0
    return folder


def _average_rows(folder: pathlib.Path) -> list[dict]:
    """The rows of the average try's saved purchases."""
    with open(folder / "purchases_average.csv", newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def test_the_average_is_the_four_models_of_one_seed(average_run, main_run):
    """Averaged before any chance is held within the bounds, on the main try's own purchases."""
    rows = _average_rows(average_run)
    kept = average_run / "forecasts"
    assert rows
    for month in _MONTHS:
        for kind in config.MODEL_KINDS:
            with np.load(kept / month / f"together-{kind}-2.npz") as held:
                assert len(held["told"]) == 2
    for row in rows:
        for seed in ("1", "2"):
            four = [float(row[f"p_together-{kind}_{seed}"]) for kind in config.MODEL_KINDS]
            # No made-up forecast is beyond the bounds, so the held ones average the same
            assert float(row[f"p_together-equal_average_{seed}"]) == pytest.approx(np.mean(four))
    shared = [[row for row in told if row["picked_by"] == "saved k"]
              for told in (rows, _purchases(main_run))]
    names = ("contract_a", "contract_b", "ts", "paid", "p_price_1", "p_month_k_1",
             *(f"p_together-{_FOREST}_{seed}" for seed in (1, 2)))
    assert [[row[name] for name in names] for row in shared[0]] == [
        [row[name] for name in names] for row in shared[1]]


def test_a_chance_beyond_the_bounds_is_averaged_as_it_is():
    """As a live run forecasts: the average of the raw chances, then held within the bounds."""
    told = {("together", kind): np.array([[chance]]) for kind, chance in zip(
        config.MODEL_KINDS, (1.0, 0.0, 0.0, 0.0), strict=True)}
    found = script.within_bounds(script.with_average(told))
    assert found[_AVERAGE].tolist() == [[0.25]]
    assert found[("together", "logit")].tolist() == [[0.999]]


def test_the_average_s_report_decides_and_counts_a_try(average_run, main_run):
    report = (average_run / "average.md").read_text()
    # So few purchases can never pass
    assert "**Keep the random forest.** The average does not pass." in report
    assert "Tries used so far on these months: 4 of 6" in report
    assert "| Against the random forest |" in report
    for kind in (*config.MODEL_KINDS, config.MODEL_AVERAGE_KIND):
        assert report.count(f"| Changes 1, 2 and 4 together: {config.MODEL_NAMES[kind]} |") == 2
    rows = [row for row in _average_rows(average_run) if row["picked_by"] == "saved k"]
    paid = np.array([int(row["paid"]) for row in rows])
    mine, forest = (-np.log(np.where(paid == 1, told, 1 - told)).mean() for told in (
        np.array([[float(row[f"p_together-{kind}_{seed}"]) for row in rows] for seed in (1, 2)])
        for kind in ("equal_average", _FOREST)))
    line = next(line for line in report.splitlines()
                if line.startswith("| Changes 1, 2 and 4 together: Equal average | "))
    cells = [cell.strip() for cell in line.split("|")[1:-1]]
    assert cells[1] == f"{mine:.4f}" and cells[4].startswith(f"{mine - forest:+.4f} (")
    # The main try's own files stay as they were
    for name in ("main_try.md", "purchases.csv"):
        assert (average_run / name).read_text() == (main_run / name).read_text()


def _decision(forest, *, against=()) -> tuple[str, str]:
    """The average's answer and report, with this range of its difference from the forest."""
    scores, own = _passing()
    scores = replace(scores, against={**scores.against, ("together", _FOREST): forest})
    return script.average_report(
        scores={_AVERAGE: scores, ("together", _FOREST): scores}, own={_AVERAGE: own},
        shared_profit=0.1, shared_cash=1_000.0, against=against, purchases=200,
        months=[date(2026, 1, 1), date(2026, 11, 1)], tries=4, facts={},
        today=date(2026, 12, 24))


def test_the_average_is_used_only_when_it_passes_and_clearly_beats_the_forest():
    answer, report = _decision(_range(-0.02, -0.03, -0.01))
    assert answer == "use the average of the four changed models"
    assert "**Use the average.**" in report and "`--new-since 2026-12-24`" in report
    # A range that reaches 0 is not clearly below it
    answer, report = _decision(_range(-0.02, -0.04, 0.0))
    assert answer == "keep the changed random forest"
    assert "passes, but it did not clearly beat the random forest" in report
    answer, report = _decision(_range(-0.02, -0.03, -0.01), against=["It lost."])
    assert answer == "keep the changed random forest"
    assert "The average does not pass." in report and "- It lost." in report


def test_the_average_waits_for_a_main_try_that_passed(files, main_run, tmp_path, capsys,
                                                      monkeypatch):
    def refuse(*_args):
        """Stand in for the training, which must not start."""
        raise AssertionError("a model was trained")

    monkeypatch.setattr(model_lab, "_fit", refuse)
    told = _stopped(files, tmp_path / "none", capsys, "--average")
    assert "has not been run. Run this command without --average first" in told
    lost = tmp_path / "lost"
    shutil.copytree(main_run, lost)
    told = _stopped(files, lost, capsys, "--average")
    assert ("the main try did not pass, so the average is not tried. Keep the simple rule: "
            "trade with your k, not with a model") in told
    # A main try on other months, or on other data, is another one
    passed = _passed(main_run, tmp_path / "passed")
    months = ("--first-month", "2026-08", "--last-month", "2026-08")
    assert "has not been run" in _stopped(files, passed, capsys, "--average", *months)
    answer = json.loads((passed / "main_try.json").read_text())
    (passed / "main_try.json").write_text(json.dumps({**answer, "database": "0" * 64}))
    assert "has not been run" in _stopped(files, passed, capsys, "--average")
    assert not any((folder / "average.md").exists() for folder in (lost, passed))


def test_a_stopped_main_try_leaves_no_answer(files, main_run, tmp_path, capsys, monkeypatch):
    folder = _passed(main_run, tmp_path / "again")
    monkeypatch.setattr(script, "score_all", None)
    with pytest.raises(TypeError):
        _run(files, folder)
    assert not (folder / "main_try.json").exists()


def test_the_bot_s_own_average_changes_no_try(files, main_run, tmp_path, monkeypatch):
    """Switched on in config.py, it asks for no new training and is not another try."""
    folder = tmp_path / "again"
    shutil.copytree(main_run, folder)
    monkeypatch.setattr(model_lab, "_fit", None)
    monkeypatch.setattr(config, "MODEL_EQUAL_AVERAGE", True)
    assert _run(files, folder) == 0
    assert (folder / "tries.json").read_text() == (main_run / "tries.json").read_text()


def test_other_saved_rules_are_another_try_and_no_report_names_them(files, average_run, tmp_path,
                                                                    capsys, monkeypatch):
    """Nothing is trained again. The rules go into the private files, and into no report."""
    folder, other = tmp_path / "again", tmp_path / "live_defaults.json"
    shutil.copytree(average_run, folder)
    # Values so odd that no score is likely to be one of them
    rules = {**_RULES, "interval_discount": 0.2643, "spread_band": (0.0837, 0.6131),
             "buy_min_days_to_close": 3, "exclude_categories": ("Economics", "Zebras"),
             "exclude_tags": ("Okapis",)}
    with monkeypatch.context() as patcher:
        patcher.setattr(config, "LIVE_DEFAULTS_FILE", other)
        config.save_live_defaults(replace(config.live_settings(), **rules), source="")
    changed = {**files, "settings": other}
    with monkeypatch.context() as patcher:
        patcher.setattr(model_lab, "_fit", None)
        # The main try that passed was on the first rules
        assert "the same saved rules" in _stopped(changed, folder, capsys, "--average")
        assert _run(changed, folder) == 0
        assert "Tries used so far on these months: 5 of 6" in (folder / "main_try.md").read_text()
        answer = json.loads((folder / "main_try.json").read_text())
        (folder / "main_try.json").write_text(json.dumps({**answer, "passed": True}))
        assert "the same saved rules" in _stopped(files, folder, capsys, "--average")
        assert _run(changed, folder, "--average") == 0
        assert _run(changed, folder, "--blend-only", "--first-month", "2026-03") == 0
    assert _run(changed, folder, "--new-since", str(_DAY), "--first-month", "2026-08",
                "--last-month", "2026-09") == 0

    kept = answer["facts"]["saved_rules"]
    assert kept == json.loads((folder / "tries.json").read_text())[-1]["saved_rules"]
    assert kept["one_k"] == 0.2643 and kept["excluded_categories"] == ["Economics", "Zebras"]
    # The k and the band's two ends as a report could show them: as they are, rounded or in percent
    shown = {told for value in (0.2643, 0.0837, 0.6131)
             for told in (f"{value:.4f}", f"{value:.3f}", f"{value:.2%}", f"{value:.1%}")}
    reports = {path.name: path.read_text() for path in folder.glob("*.md")}
    assert set(reports) == {"main_try.md", "average.md", "blend.md", "new_events.md"}
    for name, report in reports.items():
        assert not set(re.findall(r"\d+\.\d+%?", report)) & shown, name
        for word in (*kept, "Economics", "Zebras", "Okapis", "tier floor", "closing within"):
            assert word.casefold() not in report.casefold(), (name, word)


def test_the_average_and_the_blend_cannot_be_asked_for_together(files, tmp_path, capsys):
    with pytest.raises(SystemExit) as stopped:
        _run(files, tmp_path, "--average", "--blend-only")
    assert stopped.value.code == 2
    assert "use one of them" in capsys.readouterr().err


# ── The blend ─────────────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def inputs(files) -> script.Inputs:
    """What the test reads, with every kind's kept forecasts."""
    found = script.read_inputs(files["db"], files["forecasts"], replace(
        config.live_settings(), **_RULES), config.MODEL_KINDS)
    yield found
    shared_code.close_database(files["db"])


def _blend_of(inputs: script.Inputs, month: date, paid: np.ndarray | None = None) -> dict | None:
    """blend_month's answer for one month, with other results in place of the real ones if given."""
    hours = inputs.hours if paid is None else replace(inputs.hours, paid=paid)
    simple = backtester.yardstick_forecasts(hours, 0.2)
    return script.blend_month(
        replace(inputs, hours=hours), hours.months.index(month),
        model_wrappers.log_odds(simple["month_k"]), model_lab._planned_hours(inputs.db, inputs.base))


def test_the_blend_learns_only_from_results_known_before_its_month(inputs):
    month, hours = date(2026, 10, 1), inputs.hours
    known = ((hours.deadline_b + 14 < month.toordinal())
             & (hours.label_known_ts < datetime(2026, 10, 1, tzinfo=UTC).timestamp()))[hours.pair]
    earlier = hours.ts < datetime(2026, 10, 1, tzinfo=UTC).timestamp()
    usual = _blend_of(inputs, month)
    # Hours of earlier months whose result nobody knew yet, and later months' hours
    assert (earlier & ~known).any() and (~earlier).any()
    unknown = np.where(earlier & known, hours.paid, 1 - hours.paid)
    assert _blend_of(inputs, month, unknown) == usual
    first = np.flatnonzero(earlier & known)[0]
    one = np.where(hours.group == hours.group[first], 1 - hours.paid, hours.paid)
    assert _blend_of(inputs, month, one) != usual


def test_the_blend_is_the_last_step_on_those_hours(inputs):
    """Fitted again here: each hour with its own month's k, each pair with about one vote."""
    month, hours = date(2026, 10, 1), inputs.hours
    start = datetime(2026, 10, 1, tzinfo=UTC).timestamp()
    rows = np.flatnonzero((hours.ts < start) & (hours.deadline_b[hours.pair] + 14
                                                < month.toordinal())
                          & (hours.label_known_ts[hours.pair] < start))
    asks = hours.asks[rows]
    gap = ((asks[:, 2] + 1 - asks[:, 3]) - (asks[:, 0] + 1 - asks[:, 1])) / 2
    k = np.array([one.k for one in hours.month_k])[hours.month[rows]]
    price = model_wrappers.log_odds(1 - k * np.maximum(gap, 0))
    planned = model_lab._planned_hours(inputs.db, inputs.base)[inputs.index[hours.pair[rows]]]
    found = _blend_of(inputs, month)
    assert list(found) == list(config.MODEL_KINDS)
    for kind, blended in found.items():
        assert blended == pytest.approx(model_wrappers.fit_last_step(
            price, model_wrappers.log_odds(hours.forecasts[kind][rows]), hours.paid[rows],
            1 / planned, hours.group[rows]), abs=1e-6)


def test_a_month_with_too_few_known_events_is_left_out(inputs, monkeypatch):
    month = date(2026, 10, 1)
    hours = inputs.hours
    start = datetime(2026, 10, 1, tzinfo=UTC).timestamp()
    known = (hours.deadline_b + 14 < month.toordinal()) & (hours.label_known_ts < start)
    events = len(np.unique(hours.group[known[hours.pair] & (hours.ts < start)]))
    monkeypatch.setattr(script, "MIN_BLEND_EVENTS", events)
    assert _blend_of(inputs, month) is not None
    monkeypatch.setattr(script, "MIN_BLEND_EVENTS", events + 1)
    assert _blend_of(inputs, month) is None


def test_the_blend_trains_nothing_and_says_what_it_can_t_show(files, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(model_lab, "_fit", None)
    assert _run(files, tmp_path, "--blend-only", "--first-month", "2026-03") == 0
    assert "not a try" in capsys.readouterr().out
    assert {path.name for path in tmp_path.iterdir()} == {"blend.md", "settings.json", "test.log"}
    report = (tmp_path / "blend.md").read_text()
    assert "For information only: this is not a try and decides nothing" in report
    assert "whose ranking was reversed. So it can understate" in report
    # March to June have too few events with a known result before them
    assert "Left out, with fewer than 30 known events before them: March 2026" in report
    for kind in config.MODEL_KINDS:
        name = config.MODEL_NAMES[kind]
        assert report.count(f"| {name} | ") >= 2 and report.count(f"| {name}, blended | ") == 2
    assert _digests({name: files[name] for name in ("db", "forecasts", "settings")},
                    files["home"]) == files["before"]


# ── New events ────────────────────────────────────────────────────────────────

def test_an_event_is_new_only_when_none_of_its_results_was_known(inputs):
    found = script.new_groups(inputs, _DAY)
    after = datetime(2026, 8, 6, tzinfo=UTC).timestamp()
    db = inputs.db
    wanted = [db.label_known_ts[db.group == db.groups.index(name)].min() >= after
              for name in inputs.hours.groups]
    assert found.tolist() == wanted and 0 < sum(wanted) < len(wanted)


def test_the_later_check_scores_new_events_only(files, inputs, tmp_path, capsys):
    assert _run(files, tmp_path, "--new-since", str(_DAY), "--first-month", "2026-07",
                "--last-month", "2026-09") == 0
    assert "Answer: too early to say" in capsys.readouterr().out
    assert {path.name for path in tmp_path.iterdir()} == {
        "pair_data.sqlite", "forecasts_new_events", "new_events.md", "settings.json", "test.log"}
    hours = inputs.hours
    among = (np.isin(hours.month, [hours.months.index(date(2026, month, 1))
                                   for month in (7, 8, 9)])
             & script.new_groups(inputs, _DAY)[hours.group])
    bought = backtester.yardstick_purchases(hours, inputs.settings, among=among)
    report = (tmp_path / "new_events.md").read_text()
    assert len(bought) > 5
    assert f"{len(bought)} purchases on events whose results came in after 05 August 2026" in report


def test_the_later_check_can_score_the_average(files, tmp_path, capsys):
    assert _run(files, tmp_path, "--average", "--new-since", str(_DAY), "--first-month",
                "2026-08", "--last-month", "2026-09") == 0
    assert "Answer: too early to say" in capsys.readouterr().out
    report = (tmp_path / "new_events.md").read_text()
    for kind in (*config.MODEL_KINDS, config.MODEL_AVERAGE_KIND):
        assert f"| Changes 1, 2 and 4 together: {config.MODEL_NAMES[kind]} |" in report
    # The bullets judge the average: its gap is the one in its own row of the table
    line = next(line for line in report.splitlines()
                if line.startswith("| Changes 1, 2 and 4 together: Equal average | "))
    gap = line.split("|")[-2].strip()
    assert f"Its average forecast is {gap} points from what happened" in report


# ── What stops it ─────────────────────────────────────────────────────────────

def _stopped(files: dict, folder: pathlib.Path, capsys, *options: str) -> str:
    """What the script says when it stops."""
    assert _run(files, folder, *options) == 1
    return capsys.readouterr().out.partition("Stopped: ")[2]


@pytest.mark.parametrize("options", [(), ("--blend-only",)])
def test_forecasts_of_another_database_stop_every_part(files, tmp_path, capsys, options):
    other = tmp_path / "other.sqlite"
    shutil.copyfile(files["db"], other)
    with sqlite3.connect(other) as conn:
        conn.execute("UPDATE meta SET value = '2020-01-01T00:00:00Z' WHERE key = 'built_at'")
    conn.close()
    told = _stopped({**files, "db": other}, tmp_path / "test", capsys, *options)
    assert "the forecasts were made from a pair database built at" in told
    assert "Train the models again" in told


def test_it_stops_without_a_tested_month_or_purchases(files, tmp_path, capsys, monkeypatch):
    told = _stopped(files, tmp_path, capsys, "--first-month", "2027-01", "--last-month", "2027-02")
    assert told.startswith("the forecasts file holds no tested month from January 2027 to February")
    settings = tmp_path / "narrow.json"
    monkeypatch.setattr(config, "LIVE_DEFAULTS_FILE", settings)
    config.save_live_defaults(replace(config.live_settings(), **{
        **_RULES, "spread_band": (0.95, 0.99)}), source="")
    told = _stopped({**files, "settings": settings}, tmp_path, capsys)
    assert told.startswith("your saved settings would have made 0 purchase(s) in these months")


def test_a_month_that_cannot_be_trained_stops_it(files, tmp_path, capsys, monkeypatch):
    def refuse(*_args):
        """Stand in for a month whose rows all have one result."""
        raise model_lab._Untrainable("every row paid")

    monkeypatch.setattr(model_lab, "_training_set", refuse)
    assert _stopped(files, tmp_path, capsys).startswith("July 2026, Today: every row paid")
    monkeypatch.undo()
    monkeypatch.setattr(model_lab, "_forecast", lambda _model, rows: np.full(len(rows), np.nan))
    assert "gave a forecast that is not a number" in _stopped(files, tmp_path, capsys)


# ── Stopping it while its processes train ─────────────────────────────────────

class _Asleep(ProcessPoolExecutor):
    """
    The real pool of fresh processes, given other work in place of a month's training.

    Attributes:
        jobs (tuple): What to run for the first months, each a function and
            its arguments. Every later month sleeps.
        sleep (float): For how many seconds.
        presses (bool): Whether Ctrl-C is pressed again as the pool is shut down.
    """
    jobs, sleep, presses = (), 20.0, False

    def submit(self, _train, *_month):
        """Hand a process the next job in place of the month."""
        job, *arguments = self.jobs[0] if self.jobs else (time.sleep, self.sleep)
        self.jobs = self.jobs[1:]
        return super().submit(job, *arguments)

    def shutdown(self, *args, **options):
        """Shut the pool down, after another Ctrl-C if one is wanted."""
        if self.presses:
            signal.raise_signal(signal.SIGINT)
        super().shutdown(*args, **options)


def _three_months(module, folder: pathlib.Path) -> None:
    """Have the script, as this module, forecast three made-up months, two at a time, none kept."""
    hours = SimpleNamespace(month=np.arange(3), months=[date(2026, at, 1) for at in (6, 7, 8)],
                            pair=np.zeros(3, dtype=np.int64), ts=np.arange(3))
    inputs = SimpleNamespace(index=np.zeros(1, dtype=np.int64), path=folder / "none.sqlite",
                             base=model_lab._constants_now())
    module.make_forecasts(inputs, hours, {("today", "logit"): 1}, folder, "", 2)


@pytest.mark.parametrize("ending, error", [
    ("every month done", script.AccuracyTestError), ("a month fails", ZeroDivisionError),
    ("Ctrl-C", KeyboardInterrupt), ("Ctrl-C twice", KeyboardInterrupt),
    ("a month fails, then Ctrl-C", ZeroDivisionError)])
def test_no_process_is_left_training_however_a_run_ends(tmp_path, monkeypatch, ending, error):
    """
    The children are killed before anything waits for them, and Ctrl-C works again afterwards.

    A child that was waited for would sleep to its end and leave with exit
    code 0. With every month "done", the run still stops: nothing was kept.
    A Ctrl-C pressed while a failed month's run is ending changes nothing: the
    run still stops with that month's error.
    """
    children = []

    def waited(running):
        """Note the children, press Ctrl-C if this run is stopped with it, and wait as usual."""
        children.extend(multiprocessing.active_children())
        if error is KeyboardInterrupt:
            try:
                signal.raise_signal(signal.SIGINT)
            finally:
                # From the first one on, so that no second one can cut the ending short
                assert signal.getsignal(signal.SIGINT) == signal.SIG_IGN
        return as_completed(running)

    class Pool(_Asleep):
        """The pool this ending needs."""
        jobs = {"every month done": ((list, "a"),) * 3, "a month fails": ((divmod, 1, 0),),
                "a month fails, then Ctrl-C": ((divmod, 1, 0),)}.get(ending, ())
        presses = ending in ("Ctrl-C twice", "a month fails, then Ctrl-C")

    monkeypatch.setattr(script, "ProcessPoolExecutor", Pool)
    monkeypatch.setattr(script, "as_completed", waited)
    usual = signal.getsignal(signal.SIGINT)
    try:
        # A Ctrl-C that gets out where none should fails this test, and does not stop pytest
        with pytest.raises((error, KeyboardInterrupt)) as ended:
            _three_months(script, tmp_path)
        assert ended.type is error
        assert signal.getsignal(signal.SIGINT) is usual
        assert len(children) == 2
        codes = [child.exitcode for child in children]
        assert None not in codes
        if ending != "every month done":
            assert codes == [-signal.SIGKILL] * 2
    finally:
        signal.signal(signal.SIGINT, usual)
        for child in children:
            child.kill()


# What each process of the test below does: take a lock, as training does, say so, and sleep
_WORK = """
import multiprocessing, os, signal, time
lock = multiprocessing.get_context("spawn").Lock()
print("asleep", os.getpid(), signal.getsignal(signal.SIGINT) == signal.SIG_IGN, flush=True)
time.sleep(600)
"""


def _run_asleep(folder: str) -> None:
    """
    Run the script as its command does, with processes that sleep for ten minutes.

    The test below calls it in a Python of its own.
    """
    config.MODEL_ACCURACY_TEST_DIR = pathlib.Path(folder)
    _Asleep.jobs = ((exec, _WORK),) * 3
    concurrent.futures.ProcessPoolExecutor = _Asleep
    # The script reads the saved settings first, and here goes straight on to the forecasts
    shared_code.read_settings = lambda _path: _three_months(sys.modules["__main__"],
                                                            pathlib.Path(folder))
    sys.argv = ["model_accuracy_test", "--db", "none", "--settings", "none", "--forecasts", "none"]
    runpy.run_module("scripts.model_accuracy_test", run_name="__main__", alter_sys=True)


def test_ctrl_c_twice_in_a_terminal_ends_the_run_and_its_processes(tmp_path):
    """
    A terminal's Ctrl-C reaches the run and its processes alike: one plain line, and all are gone.

    Only the run acts on it, and ends the others. The minute it may take is
    for a busy machine: waiting for the sleeping processes would take ten.
    """
    code = f"from tests import test_model_accuracy_test as test; test._run_asleep({str(tmp_path)!r})"
    run = subprocess.Popen([sys.executable, "-c", code], cwd=_SCRIPT.parent.parent, text=True,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           start_new_session=True)
    try:
        asleep = [next(line for line in run.stdout if line.startswith("asleep ")).split()
                  for _ in range(2)]
        os.killpg(run.pid, signal.SIGINT)
        time.sleep(0.1)
        # Gone already, perhaps
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(run.pid, signal.SIGINT)
        told, _ = run.communicate(timeout=60)
    finally:
        # Whatever is left of the run, which has a process group of its own
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(run.pid, signal.SIGKILL)
        run.communicate()
    assert run.returncode == 130
    assert re.fullmatch(r"\d\d:\d\d:\d\d  Stopped: .* the same command carries on from there\.\n",
                        told)
    for _, child, ignores_ctrl_c in asleep:
        assert ignores_ctrl_c == "True"
        with pytest.raises(ProcessLookupError):
            os.kill(int(child), 0)
