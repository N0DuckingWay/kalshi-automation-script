"""
File: test_model_changes.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Tests the changes to training that are off as shipped
    (config.MODEL_CHANGES), each switched on: what the model learns from,
    what it can never do, what its files hold, and that a live run can load
    them. test_model_lab.py checks that with every change off training is as
    it always was.

Dependencies:
    kalshi_betting's config, model_lab, model_live, model_wrappers and
    pair_db, the made-up pair database (tests/model_lab_fixture.py) and the
    small training settings of tests/test_model_lab.py. scikit-learn, XGBoost
    and joblib must be installed.

Notes:
    - Nothing here reads the real pair database or the real models folder.
    - Every month's k is 1 on the made-up database, so a test that needs
      another one builds its own.
"""
import json
import os
import subprocess
import sys
from dataclasses import replace
from datetime import date
from pathlib import Path

import numpy as np
import pytest

import tests.model_lab_fixture as fixture
from kalshi_betting import config, model_lab, model_live, model_wrappers, pair_db

from .test_model_lab import _SMALL

# The repository root, so a separate Python process imports this checkout's package
_ROOT = Path(__file__).resolve().parents[1]
# The month whose training rows most tests here use
_MONTH = date(2026, 8, 1)
# The kinds that learn what to add to the price, and the keyword each takes it by
_ADDS_TO_PRICE = {"logit": "offset", "xgboost": "base_margin"}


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
    return fixture.write_model_lab_fixture(tmp_path_factory.mktemp("changes_db") / "pairs.sqlite")


def _rows_of(path: Path, constants: model_lab._Constants, month: date = _MONTH
             ) -> model_lab._TrainingSet:
    """One month's training rows under these settings."""
    conn = pair_db.open_read_only(path)
    try:
        facts = model_lab._read_database(conn, path)
        return model_lab._training_set(conn, facts, model_lab._plan(facts, month, constants),
                                       constants)
    finally:
        conn.close()


@pytest.fixture(scope="module")
def price_constants() -> model_lab._Constants:
    """The run's constants with models starting from the price."""
    return replace(model_lab._constants_now(), price_start=True)


@pytest.fixture(scope="module")
def price_rows(base_db, price_constants) -> model_lab._TrainingSet:
    """The month's training rows, with a k of 0.8: the made-up pairs' own is 1."""
    training = _rows_of(base_db, price_constants)
    assert training.month_k.k == 1.0
    return replace(training, month_k=replace(training.month_k, k=0.8))


@pytest.fixture(scope="module")
def price_models(price_rows, price_constants) -> dict[str, model_wrappers.PriceStart]:
    """Each kind of model, started from the price."""
    return {kind: model_lab._fit(kind, price_rows, price_constants)[0]
            for kind in config.MODEL_KINDS}


# ── Off as shipped ────────────────────────────────────────────────────────────

def test_every_change_is_off_as_shipped():
    source = Path(config.__file__).read_text(encoding="utf-8")
    assert "\nMODEL_PRICE_START = False\n" in source
    assert model_lab._constants_now().changes == ()
    assert replace(model_lab._constants_now(), price_start=True).changes == ("price_start",)
    assert set(config.MODEL_CHANGES) == {"price_start"}


@pytest.mark.parametrize("value", [None, 1, "yes"])
def test_a_switch_that_is_neither_on_nor_off_is_refused(monkeypatch, value):
    monkeypatch.setattr(config, "MODEL_PRICE_START", value)
    with pytest.raises(ValueError, match="MODEL_PRICE_START must be True or False"):
        model_lab._constants_now()


def test_a_change_never_changes_the_rows(base_db, price_rows):
    """The same rows, outcomes and split; only a k is added."""
    off = _rows_of(base_db, model_lab._constants_now())
    assert off.month_k is None and off.digest == price_rows.digest
    assert off.weights is None and price_rows.weights is None
    np.testing.assert_array_equal(off.votes, price_rows.votes)


# ── The rows' votes and events ────────────────────────────────────────────────

def test_each_row_carries_its_event_and_its_pairs_vote(base_db, price_rows, price_constants):
    """A vote is 1 / the pair's planned hours / the chance the row had, whatever the rows' weights."""
    conn = pair_db.open_read_only(base_db)
    try:
        facts = model_lab._read_database(conn, base_db)
    finally:
        conn.close()
    np.testing.assert_array_equal(price_rows.events, facts.group[price_rows.pair])
    planned = model_lab._planned_hours(facts, price_constants)[price_rows.pair]
    np.testing.assert_allclose(price_rows.votes, 1.0 / planned / price_rows.rate)
    # No event has rows both to learn from and to fit the last step on
    held = price_rows.held
    assert held.any() and not set(price_rows.events[held]) & set(price_rows.events[~held])


def test_the_votes_are_the_weights_of_one_vote_per_pair(base_db, price_constants):
    """With pair_planned rows are kept at different chances, and the votes undo them like the weights."""
    training = _rows_of(base_db, replace(price_constants, row_weights="pair_planned",
                                         max_rows=1_000))
    shares = training.votes / training.weights
    for side in (training.held, ~training.held):
        np.testing.assert_allclose(shares[side], shares[side][0])


# ── Starting from the price ───────────────────────────────────────────────────

def test_the_price_is_the_months_k_times_the_gap(price_models, price_rows):
    """The one forecast rule, for every row; a row with no gap gets the pairs' usual one."""
    model = price_models["logit"]
    gap = price_rows.inputs[:, price_rows.plan.columns.index("gate_mid_spread")]
    inputs = price_rows.inputs.copy()
    inputs[0, model.gap_place_] = np.nan
    chances = model_wrappers.chance_of(model.price_odds(inputs))
    low, high = config.MODEL_PROBABILITY_BOUNDS
    for place in range(1, len(gap), 97):
        # float32 gaps, so the two agree to about seven figures
        assert chances[place] == pytest.approx(
            min(max(config.time_series_profit_prob(float(gap[place]), 0.8), low), high))
    assert model.usual_gap == price_rows.month_k.mean_gap > 0
    assert chances[0] == pytest.approx(1 - 0.8 * model.usual_gap)


@pytest.mark.parametrize("kind", config.MODEL_KINDS)
def test_the_forecast_is_the_price_the_level_and_a_share_of_the_model(price_models, price_rows,
                                                                      kind):
    model, inputs = price_models[kind], price_rows.inputs
    price = model.price_odds(inputs)
    given = {_ADDS_TO_PRICE[kind]: price} if kind in _ADDS_TO_PRICE else {}
    low, high = config.MODEL_PROBABILITY_BOUNDS
    own = np.clip(model.model.predict_proba(inputs, **given)[:, 1].astype(np.float64), low, high)
    own = np.log(own / (1 - own))
    odds = price + model.level_ + model.share_ * (own - price)
    np.testing.assert_allclose(model.predict_proba(inputs)[:, 1], 1 / (1 + np.exp(-odds)))
    np.testing.assert_allclose(model.predict_proba(inputs).sum(axis=1), 1.0)
    assert 0 < model.share_ <= 1 and model.start == _ADDS_TO_PRICE.get(kind)


@pytest.mark.parametrize("kind", config.MODEL_KINDS)
def test_the_last_step_is_fitted_on_the_events_kept_back(price_models, price_rows,
                                                         price_constants, kind):
    """On those rows alone, by their votes, and it never touches the model inside."""
    model, held = price_models[kind], price_rows.held
    price = model.price_odds(price_rows.inputs[held])
    own = model.own_odds(price_rows.inputs[held], price)
    assert (model.level_, model.share_) == pytest.approx(model_wrappers.fit_last_step(
        price, own, price_rows.paid[held], price_rows.votes[held], price_rows.events[held]))
    assert model.events_ == price_rows.plan.calibration_events > 0
    other, _ = model_lab._fit(kind, replace(
        price_rows, paid=np.where(held, 1 - price_rows.paid, price_rows.paid)), price_constants)
    assert other.own_odds(price_rows.inputs[held], price).tolist() == own.tolist()
    assert other.share_ != model.share_


@pytest.mark.parametrize("kind", config.MODEL_KINDS)
def test_the_price_is_given_when_learning_and_at_every_forecast(price_rows, price_constants,
                                                                monkeypatch, kind):
    """XGBoost quietly starts from its own value when it is not told the price."""
    from sklearn.pipeline import Pipeline
    from xgboost import XGBClassifier
    seen = []

    def spying(real, what):
        """The same method, noting the price it was given."""
        def call(self, inputs, *args, **keywords):
            seen.append((what, len(inputs), next(
                (value for name, value in keywords.items()
                 if name.split("__")[-1] in ("base_margin", "offset")), None)))
            return real(self, inputs, *args, **keywords)
        return call

    owner = XGBClassifier if kind == "xgboost" else Pipeline
    for what in ("fit", "predict_proba"):
        monkeypatch.setattr(owner, what, spying(getattr(owner, what), what))
    model, _ = model_lab._fit(kind, price_rows, price_constants)
    model.predict_proba(price_rows.inputs[:7])
    learned = ~price_rows.held
    expected = [("fit", price_rows.inputs[learned]),
                ("predict_proba", price_rows.inputs[~learned]),
                ("predict_proba", price_rows.inputs[:7])]
    assert [(what, rows) for what, rows, _ in seen] == [
        (what, len(rows)) for what, rows in expected]
    for (_, _, given), (_, rows) in zip(seen, expected, strict=True):
        if kind in _ADDS_TO_PRICE:
            np.testing.assert_array_equal(given, model.price_odds(rows))
        else:
            assert given is None


def test_xgboost_and_logit_learn_only_what_the_price_leaves_out(price_rows, price_constants):
    """When the price is right about how often pairs pay, there is little to add to it."""
    learned, rng = ~price_rows.held, np.random.default_rng(2)
    gap = rng.uniform(0.02, 0.98, len(price_rows.paid)).astype(np.float32)
    inputs = np.zeros_like(price_rows.inputs)
    inputs[:, price_rows.plan.columns.index("gate_mid_spread")] = gap
    told = replace(price_rows, inputs=inputs, month_k=replace(price_rows.month_k, k=1.0),
                   paid=(rng.random(len(gap)) < 1 - gap).astype(price_rows.paid.dtype))
    for kind in _ADDS_TO_PRICE:
        model, _ = model_lab._fit(kind, told, price_constants)
        price = model.price_odds(inputs[learned])
        added = model.own_odds(inputs[learned], price) - price
        # The price itself runs from -3.9 to 3.9, which a model not told it must learn
        assert np.abs(price).max() > 3.5 and np.abs(added).mean() < 0.3, kind


@pytest.mark.parametrize("kind", config.MODEL_KINDS)
def test_with_nothing_kept_back_the_forecast_is_the_price(price_rows, price_constants, kind):
    none = np.zeros_like(price_rows.held)
    model, _ = model_lab._fit(kind, replace(price_rows, held=none), price_constants)
    assert (model.level_, model.share_, model.events_) == (0.0, 0.0, 0)
    np.testing.assert_allclose(
        model.predict_proba(price_rows.inputs)[:, 1],
        model_wrappers.chance_of(model.price_odds(price_rows.inputs)))
    assert model_lab._ranking(model) is None


@pytest.mark.parametrize("kind", config.MODEL_KINDS)
def test_the_order_never_goes_against_both_the_price_and_the_model(price_models, price_rows,
                                                                   price_constants, kind):
    """Even for a model that was wrong on every event kept back."""
    held, inputs = price_rows.held, price_rows.inputs
    price = price_models[kind].price_odds(inputs)
    beyond = price_models[kind].own_odds(inputs, price) - price
    wrong = np.where(held, beyond < np.median(beyond[held]), price_rows.paid).astype(np.int8)
    flipped, _ = model_lab._fit(kind, replace(price_rows, paid=wrong), price_constants)
    # What the model said beyond the price was wrong, so next to none of it is kept
    assert 0.0 <= flipped.share_ < 0.1
    for model in (price_models[kind], flipped):
        own = model.own_odds(inputs, price)
        final = model_wrappers.last_step(price, own, model.level_, model.share_)
        rng = np.random.default_rng(0)
        one, other = rng.integers(len(price), size=(2, 50_000))
        both = (price[one] >= price[other]) & (own[one] >= own[other])
        assert both.any() and (final[one] >= final[other])[both].all()
        # Rows of one price keep the model's order, or tie
        level = np.full(len(own), 0.7)
        same = model_wrappers.last_step(level, own, model.level_, model.share_)
        assert (np.diff(same[np.argsort(own)]) >= 0).all()
        assert model_lab._ranking(model) == "fixed"


@pytest.mark.parametrize("kind", config.MODEL_KINDS)
def test_every_forecast_is_a_number(price_models, price_rows, kind):
    """At an hour with no quotes at all, and where the model is certain."""
    model = price_models[kind]
    empty = np.full((2, len(model.columns)), np.nan, dtype=np.float32)
    forecasts = model_live.forecast(model, empty)
    assert np.isfinite(forecasts).all() and (0 < forecasts).all() and (forecasts < 1).all()

    class Certain:
        """A model sure of every row, one way or the other."""

        def predict_proba(self, inputs, **_given):
            """Exactly 0 for the first row and exactly 1 for the rest."""
            chances = np.ones(len(inputs))
            chances[0] = 0.0
            return np.stack([1 - chances, chances], axis=1)

    sure = model_wrappers.PriceStart(Certain(), model.columns, k=0.8, usual_gap=0.1,
                                     start=model.start)
    sure.fit(price_rows.inputs[:200], price_rows.paid[:200])
    forecasts = model_live.forecast(sure, price_rows.inputs[:200])
    assert np.isfinite(forecasts).all() and (0 < forecasts).all() and (forecasts < 1).all()


def test_a_month_whose_pairs_have_no_gap_cannot_start_from_the_price(base_db, price_constants,
                                                                     monkeypatch):
    nothing = model_lab.MonthlyK(1.0, None, None, 0, 0, "no gap")
    monkeypatch.setattr(model_lab, "_plan_k", lambda *_: nothing)
    with pytest.raises(model_lab._Untrainable, match="no.* price gap to start from"):
        _rows_of(base_db, price_constants)


def test_useless_models_give_the_price_back():
    """Models of pure noise, 20 times over: almost nothing of them is kept."""
    shares, extra = [], []
    for seed in range(20):
        rng = np.random.default_rng(seed)
        event = np.repeat(np.arange(120), 5)
        gap = rng.uniform(0.05, 0.6, 120)[event]
        paid = (rng.random(120)[event] < 1 - 0.8 * gap).astype(np.int8)
        price = model_wrappers.log_odds(1 - 0.8 * gap)
        own = price + rng.normal(0, 1, len(event))
        kept = event < 60
        level, share = model_wrappers.fit_last_step(price[kept], own[kept], paid[kept],
                                                    np.ones(kept.sum()), event[kept])
        shares.append(share)
        misses = [np.logaddexp(0, odds) - paid[~kept] * odds for odds in (
            model_wrappers.last_step(price, own, level, share)[~kept], price[~kept])]
        extra.append(misses[0].mean() - misses[1].mean())
    assert np.mean(shares) < 0.10
    assert abs(np.mean(extra)) < 0.01


# ── The logistic regression that starts from a value ──────────────────────────

def _logit_rows(seed: int = 1) -> tuple[np.ndarray, ...]:
    """Made-up scaled rows, outcomes, weights and starting values."""
    rng = np.random.default_rng(seed)
    inputs = rng.normal(size=(400, 4))
    offset = rng.normal(0.5, 1.0, 400)
    odds = offset + inputs @ np.array([1.0, -0.5, 0.0, 0.2]) - 0.3
    return inputs, (rng.random(400) < 1 / (1 + np.exp(-odds))).astype(int), rng.uniform(
        0.2, 3.0, 400), offset


@pytest.mark.parametrize("C", [0.01, 1.0])
def test_with_no_starting_value_it_is_scikit_learns_own(C):
    from sklearn.linear_model import LogisticRegression
    inputs, paid, weight, _ = _logit_rows()
    ours = model_wrappers.OffsetLogit(C=C).fit(inputs, paid, weight, offset=np.zeros(400))
    theirs = LogisticRegression(C=C, tol=1e-10, max_iter=1_000).fit(inputs, paid, weight)
    np.testing.assert_allclose(ours.coef_, theirs.coef_, atol=1e-4)
    np.testing.assert_allclose(ours.intercept_, theirs.intercept_, atol=1e-4)
    np.testing.assert_allclose(ours.predict_proba(inputs, offset=np.zeros(400)),
                               theirs.predict_proba(inputs), atol=1e-4)


def test_its_weights_make_the_plans_sum_smallest():
    """Half the squared weights + C x each row's weighted log loss, the level not penalized."""
    inputs, paid, weight, offset = _logit_rows()
    model = model_wrappers.OffsetLogit(C=0.1).fit(inputs, paid, weight, offset=offset)

    def total(found):
        """The sum at one set of weights and level."""
        chance = 1 / (1 + np.exp(-(offset + inputs @ found[:4] + found[4])))
        return 0.5 * (found[:4] ** 2).sum() - 0.1 * (
            weight * np.log(np.where(paid == 1, chance, 1 - chance))).sum()

    best = np.append(model.coef_[0], model.intercept_)
    for place in range(5):
        for step in (-1e-3, 1e-3):
            moved = best.copy()
            moved[place] += step
            assert total(moved) > total(best)
    # The starting value is part of every forecast
    np.testing.assert_allclose(
        model.predict_proba(inputs, offset=offset)[:, 1],
        1 / (1 + np.exp(-(offset + inputs @ best[:4] + best[4]))))


def test_it_refuses_to_guess_a_starting_value():
    inputs, paid, _, offset = _logit_rows()
    with pytest.raises(ValueError, match="was given none"):
        model_wrappers.OffsetLogit().fit(inputs, paid)
    model = model_wrappers.OffsetLogit().fit(inputs, paid, offset=offset)
    with pytest.raises(ValueError, match="was given none"):
        model.predict_proba(inputs)


# ── Keys ──────────────────────────────────────────────────────────────────────

def test_a_models_key_covers_what_starting_from_the_price_adds(price_rows, price_constants):
    """The switch, the k, the usual gap, the votes and the events; and not how events are numbered."""
    off = replace(price_constants, price_start=False)

    def key(training=price_rows, constants=price_constants):
        """The month's logit key."""
        return model_lab._model_key("logit", "2026-08", training, constants, {})

    k = price_rows.month_k
    votes = price_rows.votes.copy()
    votes[3] *= 2
    keys = [key(), key(constants=off), key(replace(price_rows, month_k=replace(k, k=0.81))),
            key(replace(price_rows, month_k=replace(k, mean_gap=0.5))),
            key(replace(price_rows, votes=votes)),
            key(replace(price_rows, events=np.zeros_like(price_rows.events)))]
    assert len(set(keys)) == len(keys)
    assert key(replace(price_rows, events=price_rows.events * 7 + 3)) == keys[0]
    assert key(replace(price_rows, votes=votes, month_k=None), off) == keys[1]


# ── A whole run, its files and a live run's loading of them ───────────────────

# Trains as "python3 -m kalshi_betting.model_lab" does, after making the settings small
_TRAIN = """
import json, runpy, sys
from kalshi_betting import config
for name, value in json.loads(sys.argv[1]).items():
    setattr(config, name, value)
config.MODEL_LAB_LOG_FILE = config.Path(sys.argv[2])
sys.argv = ["model_lab", "--db", sys.argv[3], "--out", sys.argv[4]]
runpy.run_module("kalshi_betting.model_lab", run_name="__main__")
"""
# Loads each final model as a live run does and forecasts, without the training code
_LOAD = """
import json, sys
import numpy as np
from pathlib import Path
from kalshi_betting import config, model_live
config.MODELS_DIR = Path(sys.argv[1])
told = {}
for kind, file, digest in json.loads(sys.argv[2]):
    loaded = model_live.load_pinned_model(config.ModelPin(kind=kind, file=file, digest=digest))
    rows = np.load(sys.argv[3])[:, :len(loaded.columns)]
    told[kind] = model_live.forecast(loaded.estimator, rows).tolist()
assert "kalshi_betting.model_lab" not in sys.modules
print(json.dumps(told))
"""


def _python(code: str, *arguments) -> str:
    """Run code in a Python process of its own; its printed lines."""
    done = subprocess.run([sys.executable, "-c", code, *map(str, arguments)], cwd=_ROOT,
                          capture_output=True, text=True,
                          env={**os.environ, "PYTHONPATH": str(_ROOT)}, check=False)
    assert done.returncode == 0, done.stderr[-3_000:]
    return done.stdout


@pytest.fixture(scope="module")
def price_run(base_db, tmp_path_factory) -> tuple[Path, str]:
    """The models folder and log of the training command with models starting from the price."""
    folder = tmp_path_factory.mktemp("price_run")
    _python(_TRAIN, json.dumps({**_SMALL, "MODEL_PRICE_START": True}), folder / "lab.log",
            base_db, folder / "models")
    return folder / "models", (folder / "lab.log").read_text()


def _finals(folder: Path) -> list[tuple[str, str, str]]:
    """Each final model's kind, file and SHA-256, from the manifest."""
    manifest = json.loads((folder / config.MODEL_MANIFEST_FILENAME).read_text())
    return [(entry["kind"], entry["file"], entry["digest"]) for entry in manifest["models"]]


def test_a_run_trains_every_kind_and_says_what_was_on(price_run, base_db):
    import joblib
    folder, log = price_run
    finals = _finals(folder)
    assert {kind for kind, *_ in finals} == set(config.MODEL_KINDS)
    for _, file, _ in finals:
        held = joblib.load(folder / file)
        change = held["changes"]["price_start"]
        assert held["format"] == config.MODEL_FILE_FORMAT
        assert change == {"version": "price-start-1", "k": held["model"].k,
                          "usual_gap": held["model"].usual_gap}
        assert held["model"].columns == tuple(held["columns"])
    months = list((folder / config.MODEL_WALK_FORWARD_DIRNAME).glob("*.joblib"))
    assert months and all("price_start" in joblib.load(path)["changes"] for path in months)
    assert log.count("starts from the price (k 1.000") == len(months) + len(finals)


def test_a_live_run_loads_each_kind_without_the_training_code(price_run, tmp_path):
    """In a process that never imported model_lab, with the same forecasts."""
    import joblib
    folder, _ = price_run
    finals = _finals(folder)
    width = max(len(joblib.load(folder / file)["columns"]) for _, file, _ in finals)
    rng = np.random.default_rng(5)
    rows = rng.uniform(0.0, 0.6, size=(40, width)).astype(np.float32)
    rows[rng.random(rows.shape) < 0.2] = np.nan
    np.save(tmp_path / "rows.npy", rows)
    told = json.loads(_python(_LOAD, folder, json.dumps(finals), tmp_path / "rows.npy"))
    for kind, file, _ in finals:
        held = joblib.load(folder / file)
        here = model_live.forecast(held["model"], rows[:, :len(held["columns"])])
        np.testing.assert_allclose(told[kind], here, atol=1e-12)
        assert np.isfinite(here).all()


def test_switching_on_and_off_again_reuses_each_ways_own_models(price_run, base_db, tmp_path,
                                                                monkeypatch):
    """A second run on the same folder with the change on trains nothing, and carries its name."""
    import shutil
    folder = Path(shutil.copytree(price_run[0], tmp_path / "models"))
    monkeypatch.setattr(config, "MODEL_PRICE_START", True)
    again = model_lab.train(base_db, folder, log_file=tmp_path / "again.log")
    assert not any(again.months_trained.values()) and again.finals_trained == ()
    assert again.changes == ("price_start",) and set(again.importance) == set(config.MODEL_KINDS)
    # Every month calibrated on events of its own says its order cannot be turned around
    for kind, checks in again.month_checks.items():
        calibrated = [entry[-1] for entry in again.history[kind]]
        assert [ranking for *_, ranking in checks] == [
            "fixed" if yes else None for yes in calibrated] and any(calibrated)
    monkeypatch.setattr(config, "MODEL_PRICE_START", False)
    off = model_lab.train(base_db, folder, log_file=tmp_path / "off.log")
    assert off.changes == () and all(off.months_trained.values())


# ── Refusals ──────────────────────────────────────────────────────────────────

def _pin(folder: Path, monkeypatch, change) -> config.ModelPin:
    """Save the first final model again after change(payload), and pin the new file."""
    import hashlib

    import joblib
    kind, file, _ = _finals(folder)[0]
    payload = joblib.load(folder / file)
    change(payload)
    target = folder / "changed.joblib"
    joblib.dump(payload, target)
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    name = file.replace(file.rsplit("-", 1)[-1], f"{digest[:8]}.joblib")
    target.rename(folder / name)
    # The manifest names the changed file in place of the first one
    manifest = folder / config.MODEL_MANIFEST_FILENAME
    listed = json.loads(manifest.read_text())
    for entry in listed["models"]:
        if entry["file"] == file:
            entry.update(file=name, digest=digest)
    manifest.write_text(json.dumps(listed))
    monkeypatch.setattr(config, "MODELS_DIR", folder)
    return config.ModelPin(kind=kind, file=name, digest=digest)


@pytest.fixture
def price_folder(price_run, tmp_path) -> Path:
    """A copy of the run's models folder that a test may change."""
    import shutil
    return Path(shutil.copytree(price_run[0], tmp_path / "models"))


def test_a_saved_part_of_another_version_is_refused(price_folder, monkeypatch):
    monkeypatch.setattr(model_wrappers.PriceStart, "VERSION", 2)
    pin = _pin_unread(price_folder, monkeypatch)
    with pytest.raises(model_live.ModelLoadError, match="cannot be unpickled .OtherVersionError"):
        model_live.load_pinned_model(pin)
    # Training trains such a month again rather than fail
    month = next((price_folder / config.MODEL_WALK_FORWARD_DIRNAME).glob("logit-*.joblib"))
    assert model_lab._load_month_model(month, "logit", "any") is None


def _pin_unread(folder: Path, monkeypatch) -> config.ModelPin:
    """Pin the first final model as it is."""
    monkeypatch.setattr(config, "MODELS_DIR", folder)
    kind, file, digest = _finals(folder)[0]
    return config.ModelPin(kind=kind, file=file, digest=digest)


@pytest.mark.parametrize(("change", "words"), [
    (lambda payload: payload.update(columns=[*payload["columns"][1:], payload["columns"][0]]),
     "was built on other columns, or the same ones in another order"),
    (lambda payload: setattr(payload["model"], "gap_place_", 0),
     "looks for the price gap in the column"),
])
def test_a_model_that_would_read_the_wrong_gap_is_refused(price_folder, monkeypatch, change,
                                                          words):
    pin = _pin(price_folder, monkeypatch, change)
    with pytest.raises(model_live.ModelLoadError, match=words):
        model_live.load_pinned_model(pin)
