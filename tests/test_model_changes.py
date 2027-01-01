"""
File: test_model_changes.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Tests the switched changes to model training (config.MODEL_CHANGES),
    each turned on over settings with every change off, whatever config.py
    ships: what the model learns from, what it can never do, what its files
    hold, and that a live run can load them. It also tests which events a
    month holds back to pick settings on, which takes two of the changes on.
    test_model_lab.py tests training with every change off.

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
import shutil
import sqlite3
import subprocess
import sys
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

import tests.model_lab_fixture as fixture
from kalshi_betting import (
    config,
    model_lab,
    model_live,
    model_wrappers,
    pair_db,
    pair_features,
)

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


# ── As shipped ────────────────────────────────────────────────────────────────

def test_the_price_start_every_event_and_reshaped_inputs_are_on_as_shipped():
    source = Path(config.__file__).read_text(encoding="utf-8")
    assert "\nMODEL_PRICE_START = True\n" in source
    assert '\nMODEL_CALIBRATION = "all_events"\n' in source
    assert "\nMODEL_SIZED_TO_EVENTS = False\n" in source
    assert "\nMODEL_EQUAL_AVERAGE = False\n" in source
    assert "\nMODEL_RESHAPED_INPUTS = True\n" in source
    # This module turns every change off (_SMALL), whatever config.py ships
    off = model_lab._constants_now()
    assert off.changes == ()
    assert replace(off, price_start=True).changes == ("price_start",)
    assert replace(off, calibration="all_events").changes == ("all_events",)
    assert replace(off, sized_to_events=True).changes == ("sized_to_events",)
    assert replace(off, equal_average=True).changes == ("equal_average",)
    assert replace(off, reshaped_inputs=True).changes == ("reshaped_inputs",)
    # How much each row counts is recorded too, unless the change that sets it itself is on
    assert replace(off, row_weights="pair_leaf").changes == ("pair_leaf",)
    assert replace(off, row_weights="pair_leaf", sized_to_events=True).changes == (
        "sized_to_events",)
    assert tuple(config.MODEL_TRAINING_CHANGES) == config.MODEL_TRAINING_CHANGE_NAMES
    # What the Models page compares a run's record with
    assert config.model_training_changes_now() == off.changes
    assert set(config.MODEL_CHANGES) == {"price_start", "all_events", "sized_to_events",
                                         "equal_average", "reshaped_inputs"}


@pytest.mark.parametrize("name", ["MODEL_PRICE_START", "MODEL_SIZED_TO_EVENTS",
                                  "MODEL_EQUAL_AVERAGE", "MODEL_RESHAPED_INPUTS"])
@pytest.mark.parametrize("value", [None, 1, "yes"])
def test_a_switch_that_is_neither_on_nor_off_is_refused(monkeypatch, name, value):
    monkeypatch.setattr(config, name, value)
    with pytest.raises(ValueError, match=f"{name} must be True or False"):
        model_lab._constants_now()


@pytest.mark.parametrize(("name", "value"), [
    ("MODEL_CALIBRATION", "all"), ("MODEL_CALIBRATION", True), ("MODEL_CALIBRATION_FOLDS", 1)])
def test_an_unknown_way_to_calibrate_is_refused(monkeypatch, name, value):
    monkeypatch.setattr(config, name, value)
    with pytest.raises(ValueError, match=f"{name} must be"):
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

    owner = {"xgboost": XGBClassifier,
             "neural_network": model_wrappers.EventStopNetwork}.get(kind, Pipeline)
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


# ── Calibrating on every event ────────────────────────────────────────────────

@pytest.fixture(scope="module")
def facts(base_db) -> model_lab._Database:
    """The made-up database's facts."""
    conn = pair_db.open_read_only(base_db)
    try:
        return model_lab._read_database(conn, base_db)
    finally:
        conn.close()


def _rows_with(path: Path, facts: model_lab._Database, constants: model_lab._Constants
               ) -> model_lab._TrainingSet:
    """The month's training rows, from facts a test may have changed."""
    conn = pair_db.open_read_only(path)
    try:
        return model_lab._training_set(conn, facts, model_lab._plan(facts, _MONTH, constants),
                                       constants)
    finally:
        conn.close()


@pytest.fixture(scope="module")
def every_constants() -> model_lab._Constants:
    """The run's constants with every event calibrating the models."""
    return replace(model_lab._constants_now(), calibration="all_events")


@pytest.fixture(scope="module")
def every_rows(base_db, facts, every_constants) -> model_lab._TrainingSet:
    """The month's training rows, their events dealt into parts."""
    return _rows_with(base_db, facts, every_constants)


@pytest.fixture(scope="module")
def every_models(every_rows, every_constants) -> dict[str, model_wrappers.EveryEvent]:
    """Each kind of model, calibrated on every event."""
    return {kind: model_lab._fit(kind, every_rows, every_constants)[0]
            for kind in config.MODEL_KINDS}


def _told_each_part(kind: str, training: model_lab._TrainingSet, constants: model_lab._Constants
                    ) -> list[model_wrappers.LastStepModel]:
    """The model that forecasts each part, trained as _fit trains it, then the final one."""
    made, real = [], model_lab._own_model
    with pytest.MonkeyPatch.context() as patcher:
        patcher.setattr(model_lab, "_own_model",
                        lambda *given: made.append(real(*given)) or made[-1])
        model_lab._fit(kind, training, constants)
    return made


def _six_events() -> tuple[tuple[str, ...], np.ndarray, np.ndarray]:
    """Six events' names, then the event and the last day of each of their ten pairs.

    d ends newest, then b, c and e on one day; b's other pair is the oldest of all. Those three
    are numbered so that neither order by number is an order by name."""
    names = ("f", "c", "a", "d", "b", "e")
    days = {"a": [15], "b": [20, 1], "c": [20], "d": [30], "e": [20, 15, 15], "f": [2, 2]}
    return (names, np.array([names.index(name) for name, ends in days.items() for _ in ends]),
            np.array([end for ends in days.values() for end in ends]))


def _dealt(facts: model_lab._Database, plan: model_lab._Plan) -> np.ndarray:
    """The part of five each event of a plan is dealt into; -1 for an event of no pair of it."""
    return model_lab._deal_events(facts.group[plan.pairs], facts.deadline_b[plan.pairs],
                                  facts.groups, 5)


def _by_newest_deadline(facts: model_lab._Database, plan: model_lab._Plan) -> list[str]:
    """A plan's events in the order of (newest later deadline, name)."""
    newest: dict[str, int] = {}
    for pair in plan.pairs:
        name = facts.groups[facts.group[pair]]
        newest[name] = max(newest.get(name, 0), int(facts.deadline_b[pair]))
    return sorted(newest, key=lambda name: (newest[name], name))


@pytest.fixture(scope="module")
def mirrored(facts) -> model_lab._Database:
    """The same facts with each pair's other times running the other way from its later deadline.

    As made, any of them would put the same events newest. A pair's last hour and the moment it
    settled depend on its result, which must never decide what its event is used for."""
    turned = facts.first_ts.min() - facts.deadline_b
    return replace(facts, deadline_a=2 * facts.deadline_b.min() - facts.deadline_b,
                   label_known_ts=turned, first_ts=turned, last_ts=turned)


def test_the_events_are_dealt_out_by_their_newest_deadline(facts, every_constants):
    """1, 2, 3, 4, 5, 1, 2 ... in the order of (newest later deadline, name), each event once."""
    plan = model_lab._plan(facts, _MONTH, every_constants)
    dealt, order = _dealt(facts, plan), _by_newest_deadline(facts, plan)
    assert len(order) == plan.events > 10
    for place, name in enumerate(order):
        assert dealt[facts.groups.index(name)] == place % 5
    assert (np.delete(dealt, [facts.groups.index(name) for name in order]) == -1).all()


def test_events_that_end_on_one_day_are_dealt_out_by_name():
    names, event, day = _six_events()
    assert dict(zip(names, model_lab._deal_events(event, day, names, 3).tolist(), strict=True)) == {
        "f": 0, "a": 1, "b": 2, "c": 0, "e": 1, "d": 2}


def test_only_the_later_deadlines_order_the_events(base_db, mirrored, every_constants):
    """The rows' parts follow the later deadlines, though a pair's other times would give others."""
    training = _rows_with(base_db, mirrored, every_constants)
    order = _by_newest_deadline(mirrored, training.plan)
    parts = {name: place % 5 for place, name in enumerate(order)}
    assert training.folds.tolist() == [parts[mirrored.groups[event]] for event in training.events]


def test_no_event_is_kept_back_and_every_one_calibrates(base_db, facts, every_rows,
                                                        every_constants):
    """The same rows as ever, every event counted, and no event in two parts."""
    usual = _rows_with(base_db, facts, replace(every_constants, calibration="newest_events"))
    np.testing.assert_array_equal(every_rows.inputs, usual.inputs)
    np.testing.assert_array_equal(every_rows.pair, usual.pair)
    assert usual.held.any() and usual.folds is None and usual.fold_k == ()
    assert not every_rows.held.any() and every_rows.calibrated
    assert every_rows.plan.calibration_events == every_rows.plan.events == usual.plan.events
    assert every_rows.fold_k == (None,) * 5 and every_rows.month_k is None
    for event in np.unique(every_rows.events):
        assert len(set(every_rows.folds[every_rows.events == event])) == 1
    assert set(every_rows.folds) == set(range(5))


@pytest.mark.parametrize("price_start", [False, True])
@pytest.mark.parametrize("kind", config.MODEL_KINDS)
def test_a_parts_results_never_reach_the_model_that_forecasts_it(base_db, facts, every_constants,
                                                                 kind, price_start):
    """Its fill values, scaling, stopping point and k included; the other parts' models do change."""
    constants = replace(every_constants, price_start=price_start)
    first = _dealt(facts, model_lab._plan(facts, _MONTH, constants))[facts.group] == 0
    turned = replace(facts, paid=np.where(first, 1 - facts.paid, facts.paid).astype(np.int8))
    before, after = (_rows_with(base_db, told, constants) for told in (facts, turned))
    assert (before.paid != after.paid).tolist() == (before.folds == 0).tolist()
    if price_start:
        # The made-up k's are all held at 1; what they are made from is not
        assert before.fold_k[0] == after.fold_k[0]
        assert all(one.share_lost != other.share_lost for one, other in
                   zip(before.fold_k[1:], after.fold_k[1:], strict=True))
        assert before.month_k.share_lost != after.month_k.share_lost
    told = _told_each_part(kind, before, constants), _told_each_part(kind, after, constants)
    assert len(told[0]) == 6
    # A part's own quotes never reach its model either
    moved = before.inputs.copy()
    moved[before.folds == 0] += 7.0
    third = _told_each_part(kind, replace(before, inputs=moved), constants)[0]
    rows = before.inputs[before.folds == 0]
    price = told[0][0].price_odds(rows)
    kept = told[0][0].own_odds(rows, price).tolist()
    assert kept == told[1][0].own_odds(rows, price).tolist() == third.own_odds(rows, price).tolist()
    for one, other in zip(told[0][1:], told[1][1:], strict=True):
        assert one.own_odds(rows, price).tolist() != other.own_odds(rows, price).tolist()


def test_each_part_is_forecast_from_the_price_of_the_others_k(base_db, facts, every_constants):
    """The made-up pairs' own k's are all 1, so each part is given one of its own here."""
    constants = replace(every_constants, price_start=True)
    training = _rows_with(base_db, facts, constants)
    ks = tuple(replace(k, k=0.5 + part / 10) for part, k in enumerate(training.fold_k))
    made = _told_each_part("xgboost", replace(training, fold_k=ks), constants)
    assert [model.k for model in made] == [*(k.k for k in ks), training.month_k.k]
    assert [model.usual_gap for model in made] == [
        *(k.mean_gap for k in ks), training.month_k.mean_gap]


@pytest.mark.parametrize("price_start", [False, True])
@pytest.mark.parametrize("kind", config.MODEL_KINDS)
def test_the_last_step_is_fitted_on_every_parts_forecasts(base_db, facts, every_constants, kind,
                                                          price_start):
    """On all of them at once by their votes, and the final model learns from every row."""
    constants = replace(every_constants, price_start=price_start)
    training = _rows_with(base_db, facts, constants)
    *parts, final = _told_each_part(kind, training, constants)
    price, own = np.empty(len(training.paid)), np.empty(len(training.paid))
    for part, model in enumerate(parts):
        here = training.folds == part
        price[here] = model.price_odds(training.inputs[here])
        own[here] = model.own_odds(training.inputs[here], price[here])
    expected = (model_wrappers.fit_last_step(price, own, training.paid, training.votes,
                                             training.events) if price_start else
                model_wrappers.fit_level_and_slope(own, training.paid, training.votes))
    assert (final.level_, final.share_) == pytest.approx(expected)
    assert final.events_ == training.plan.events
    alone = model_lab._own_model(kind, training, np.ones(len(training.paid), dtype=bool),
                                 training.month_k, constants)
    start = final.price_odds(training.inputs)
    assert final.own_odds(training.inputs, start).tolist() == alone.own_odds(
        training.inputs, start).tolist()
    assert model_lab._ranking(final) == "fixed"
    assert model_lab._base_model(final) is final.model


@pytest.mark.parametrize("kind", config.MODEL_KINDS)
def test_the_forecast_is_a_level_and_a_slope_of_the_models_own(every_models, every_rows, kind):
    model, inputs = every_models[kind], every_rows.inputs
    low, high = config.MODEL_PROBABILITY_BOUNDS
    own = np.clip(model.model.predict_proba(inputs)[:, 1].astype(np.float64), low, high)
    odds = model.level_ + model.share_ * np.log(own / (1 - own))
    np.testing.assert_allclose(model.predict_proba(inputs)[:, 1], 1 / (1 + np.exp(-odds)))
    empty = np.full((2, inputs.shape[1]), np.nan, dtype=np.float32)
    forecasts = model_live.forecast(model, empty)
    assert np.isfinite(forecasts).all() and (0 < forecasts).all() and (forecasts < 1).all()


def _forecasts_and_results(seed: int = 3) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Made-up log-odds, results that follow them at half their size, and weights."""
    rng = np.random.default_rng(seed)
    own = rng.normal(0.5, 1.5, 600)
    return own, (rng.random(600) < 1 / (1 + np.exp(-0.5 * own - 0.4))).astype(np.int8), (
        rng.uniform(0.2, 3.0, 600))


def test_the_level_and_slope_make_the_weighted_misses_smallest():
    own, paid, weight = _forecasts_and_results()
    level, slope = model_wrappers.fit_level_and_slope(own, paid, weight)

    def total(level, slope):
        """The weighted log loss at one level and slope."""
        chance = 1 / (1 + np.exp(-(level + slope * own)))
        return -(weight * np.log(np.where(paid == 1, chance, 1 - chance))).sum()

    best = total(level, slope)
    for moved in ((level + 1e-3, slope), (level - 1e-3, slope), (level, slope + 1e-3),
                  (level, slope - 1e-3)):
        assert total(*moved) > best
    # Nothing pulls the two, so how the weights are scaled or how often a row is copied is no matter
    copied = model_wrappers.fit_level_and_slope(np.repeat(own, 10), np.repeat(paid, 10),
                                                np.repeat(weight, 10))
    assert copied == pytest.approx((level, slope), abs=1e-5)
    assert model_wrappers.fit_level_and_slope(own, paid, weight * 40) == pytest.approx(
        (level, slope), abs=1e-5)


def test_the_slope_can_never_turn_the_order_around(every_rows, every_constants):
    """Forecasts that were wrong throughout keep a slope of 0.1, and the log says so."""
    own, paid, weight = _forecasts_and_results()
    level, slope = model_wrappers.fit_level_and_slope(-own, paid, weight)
    assert slope == config.MODEL_LEAST_SLOPE == 0.1 and np.isfinite(level)
    model = model_wrappers.EveryEvent(None, ("a",))
    model.fit_to(np.zeros(len(own)), -own, paid, weight)
    assert "slope 0.10, the least allowed" in model_lab._change_text(model)
    assert model_lab._ranking(model) == "fixed"
    model.fit_to(np.zeros(len(own)), own, paid, weight)
    assert "the least allowed" not in model_lab._change_text(model)
    assert "fitted on 600 events" in model_lab._change_text(model)


def _same_rows(one: model_lab._TrainingSet, other: model_lab._TrainingSet) -> bool:
    """Whether two training sets would train the same model."""
    return (one.digest == other.digest and one.calibrated == other.calibrated
            and one.held.tolist() == other.held.tolist() and one.folds is other.folds is None
            and one.why_uncalibrated == other.why_uncalibrated
            and one.plan.calibration_events == other.plan.calibration_events)


@pytest.mark.parametrize("price_start", [False, True])
def test_a_month_whose_parts_hold_one_outcome_does_as_before(base_db, facts, every_constants,
                                                             caplog, price_start):
    """Only the first part's pairs lost, so its model would have nothing to tell apart."""
    constants = replace(every_constants, price_start=price_start)
    first = _dealt(facts, model_lab._plan(facts, _MONTH, constants))[facts.group] == 0
    turned = replace(facts, paid=(~first).astype(np.int8))
    with caplog.at_level("INFO", logger=model_lab.logger.name):
        training = _rows_with(base_db, turned, constants)
    assert _same_rows(training, _rows_with(
        base_db, turned, replace(constants, calibration="newest_events")))
    assert "outside part 1 of its events hold one outcome only" in caplog.text
    if price_start:
        # The last step of a model started from the price is then fitted on the newest events
        model, _ = model_lab._fit("logit", training, constants)
        assert model.events_ == len(set(training.events[training.held].tolist())) > 0


def test_a_month_with_too_few_events_does_as_before(base_db, facts, every_constants, caplog):
    constants = replace(every_constants, min_calibration_events=1_000)
    with caplog.at_level("INFO", logger=model_lab.logger.name):
        training = _rows_with(base_db, facts, constants)
    assert not training.calibrated and not training.held.any() and training.folds is None
    assert _same_rows(training, _rows_with(
        base_db, facts, replace(constants, calibration="newest_events")))
    assert ("it had too few event groups (41) to keep 41 back for calibration and learn from at "
            "least as many") in caplog.text


def test_a_part_with_no_price_gap_outside_it_does_as_before(base_db, facts, every_constants,
                                                            monkeypatch, caplog):
    real = model_lab._plan_k

    def none_for_some(conn, db, pairs, *rest):
        """No k for a part; the month's own as ever."""
        found = real(conn, db, pairs, *rest)
        whole = len(pairs) == len(model_lab._plan(db, _MONTH, every_constants).pairs)
        return found if whole else replace(found, mean_gap=None)

    monkeypatch.setattr(model_lab, "_plan_k", none_for_some)
    with caplog.at_level("INFO", logger=model_lab.logger.name):
        training = _rows_with(base_db, facts, replace(every_constants, price_start=True))
    assert training.folds is None and training.held.any()
    assert "no pair outside part 1 of its events has a price gap" in caplog.text


def test_weights_average_1_over_the_rows_each_model_learns_from(base_db, facts, every_constants,
                                                                monkeypatch):
    """With one vote per pair, whichever part is left out."""
    from xgboost import XGBClassifier
    constants = replace(every_constants, row_weights="pair_planned")
    training = _rows_with(base_db, facts, constants)
    # The made-up pairs all have one life, so one weight; real ones differ
    weights = np.random.default_rng(0).uniform(0.2, 3.0, len(training.paid)) * (
        1 + training.folds)
    training = replace(training, weights=weights / weights.mean())
    seen, real = [], XGBClassifier.fit
    monkeypatch.setattr(XGBClassifier, "fit", lambda self, *given, **named: (
        seen.append(named["sample_weight"]), real(self, *given, **named))[1])
    model_lab._fit("xgboost", training, constants)
    assert [len(weights) for weights in seen] == [
        *(int((training.folds != part).sum()) for part in range(5)), len(training.paid)]
    for weights in seen:
        assert weights.mean() == pytest.approx(1.0) and weights.std() > 0.1


def test_the_log_names_no_rows_kept_back_when_every_event_calibrates(base_db, facts,
                                                                     every_constants):
    """With "pair_capped" the keep multiplier decides only the rows kept back, and here none is."""
    def told(calibration: str) -> str:
        """The log's words for the month's rows, its model calibrated this way."""
        constants = replace(every_constants, row_weights="pair_capped", calibration=calibration)
        return model_lab._weighting_text(_rows_with(base_db, facts, constants), constants)

    capped = "row weights pair_capped (rows learned from kept with a chance of 16 / planned hours"
    assert told("newest_events").startswith(f"{capped}, rows calibrated on: keep multiplier ")
    assert told("all_events") == f"{capped})"


# ── Events held back to pick settings on ──────────────────────────────────────

@pytest.fixture(scope="module")
def tuned_constants() -> model_lab._Constants:
    """The run's constants, set so that a month holds events back to pick settings on.

    Models start from the price, and every event calibrates them. Each number differs from
    calibration's own, so a mix-up shows: the newest tenth of the pairs are 7 events here, where
    calibration's share gives 11, and a pick would deal them into 7 parts, not 5."""
    return replace(model_lab._constants_now(), price_start=True, calibration="all_events",
                   validation_share=0.1, min_validation_events=6, tuning_folds=7)


@pytest.fixture(scope="module")
def tuned_rows(base_db, facts, tuned_constants) -> model_lab._TrainingSet:
    """The month's training rows, its newest events held back to pick settings on."""
    return _rows_with(base_db, facts, tuned_constants)


def _assert_nothing_held_back(training: model_lab._TrainingSet, why: str) -> None:
    """Check that a month holds no event back to pick settings on, for this reason and no other."""
    assert training.validation is None and training.validation_k is None
    assert training.why_untuned == why


@pytest.mark.parametrize(("share", "least", "taken"), [
    (0.4, 2, "de"), (0.4, 3, "dec"), (0.5, 1, "dec")],
    ids=["both at once", "the least comes last", "the share comes last"])
def test_the_newest_events_are_taken_until_both_the_share_and_the_least_are_reached(share, least,
                                                                                   taken):
    """Newest first by each event's last deadline; of those on one day, the later name first."""
    names, event, day = _six_events()
    found, why = model_lab._newest_groups(event, day, names, share, least, "for calibration")
    assert "".join(names[place] for place in found) == taken and why is None


def test_no_event_is_taken_when_fewer_would_be_left():
    """Three of the six may be taken; this share of the pairs is only reached with a fourth."""
    names, event, day = _six_events()
    assert model_lab._newest_groups(event, day, names, 0.6, 1, "to pick settings on") == (
        [], "it had too few event groups (6) to keep 4 back to pick settings on and learn from at "
            "least as many")


def test_the_newest_events_are_held_back_whole(base_db, mirrored, tuned_constants):
    """The fewest that hold a tenth of the pairs, by their later deadlines and no other time."""
    training = _rows_with(base_db, mirrored, tuned_constants)
    plan, told = training.plan, training.validation
    newest = _by_newest_deadline(mirrored, plan)[-7:]
    assert {mirrored.groups[place] for place in np.flatnonzero(plan.validation_groups)} == set(
        newest)
    assert plan.validation_events == 7 and plan.why_untuned is None
    pairs = [sum(mirrored.groups[mirrored.group[pair]] == name for pair in plan.pairs)
             for name in newest]
    assert sum(pairs) >= 0.1 * len(plan.pairs) > sum(pairs[1:])
    # Every hour of those events is marked and no other, so no event is on both sides
    assert told.dtype == bool and told.tolist() == [
        mirrored.groups[event] in newest for event in training.events]
    assert not set(training.events[told]) & set(training.events[~told])
    assert training.why_untuned is None


def test_the_k_of_the_other_pairs_never_reads_one_held_back(base_db, facts, tuned_rows,
                                                            tuned_constants):
    """It reads every hour of the others, and no result or hour of the events held back."""
    held = tuned_rows.plan.validation_groups[facts.group]
    others = tuned_rows.plan.pairs[~held[tuned_rows.plan.pairs]]
    assert tuned_rows.validation_k.hours == facts.buyable_rows[others].sum()
    assert tuned_rows.validation_k.pairs == len(others)
    turned = replace(facts, paid=np.where(held, 1 - facts.paid, facts.paid).astype(np.int8))
    after = _rows_with(base_db, turned, tuned_constants)
    assert after.validation.tolist() == tuned_rows.validation.tolist()
    assert after.validation_k == tuned_rows.validation_k
    assert after.month_k.share_lost != tuned_rows.month_k.share_lost


def test_holding_events_back_changes_nothing_a_model_learns_from(base_db, facts, tuned_rows,
                                                                 tuned_constants):
    """The month's model still learns from every event and is calibrated on every one."""
    none = _rows_with(base_db, facts, replace(tuned_constants, min_validation_events=1_000))
    assert tuned_rows.validation.any() and none.validation is None
    assert tuned_rows.digest == none.digest and not tuned_rows.held.any()
    assert tuned_rows.folds.tolist() == none.folds.tolist()
    assert (tuned_rows.month_k, tuned_rows.fold_k) == (none.month_k, none.fold_k)
    assert tuned_rows.plan.calibration_events == none.plan.calibration_events == none.plan.events


def test_calibration_keeps_its_own_share_and_its_own_parts(mirrored, tuned_rows, tuned_constants):
    """Its fifth of the pairs is the 11 newest events, and it deals every event into 5 parts."""
    plan = model_lab._plan(mirrored, _MONTH, tuned_constants)
    assert {mirrored.groups[place] for place in np.flatnonzero(plan.held_groups)} == set(
        _by_newest_deadline(mirrored, plan)[-11:])
    assert set(tuned_rows.folds) == set(range(5)) and len(tuned_rows.fold_k) == 5


_NOT_ON_EVERY_EVENT = ("not every event calibrates it, and its newest ones cannot both calibrate "
                       "it and pick its settings")


@pytest.mark.parametrize(("changes", "why"), [
    ({"price_start": False}, "it does not start from Kalshi's price, which picking settings needs"),
    ({"sized_to_events": True}, "it is sized to events, which fixes its settings"),
    ({"calibration": "newest_events"}, _NOT_ON_EVERY_EVENT),
    # Too few events to calibrate on, whether on all of them or on the newest
    ({"min_calibration_events": 1_000},
     "no event calibrates it, so any settings would give the price it starts from"),
    ({"min_validation_events": 1_000},
     "it had too few event groups (41) to keep 41 back to pick settings on and learn from at "
     "least as many")],
    ids=["not from the price", "sized to events", "on its newest events", "on no event",
         "too few events"])
def test_a_month_trained_so_holds_nothing_back(base_db, facts, tuned_constants, changes, why):
    _assert_nothing_held_back(_rows_with(base_db, facts, replace(tuned_constants, **changes)), why)


def test_a_month_that_falls_back_to_its_newest_events_holds_nothing_back(base_db, facts,
                                                                         tuned_constants):
    """Only the first part's pairs lost, so its newest events calibrate it, not every one."""
    first = _dealt(facts, model_lab._plan(facts, _MONTH, tuned_constants))[facts.group] == 0
    training = _rows_with(base_db, replace(facts, paid=(~first).astype(np.int8)), tuned_constants)
    assert training.calibrated and training.held.any()
    _assert_nothing_held_back(training, _NOT_ON_EVERY_EVENT)


@pytest.mark.parametrize(("held", "why"), [
    (False, "the hours outside the events held back to pick settings on hold one outcome only"),
    (True, "the hours held back to pick settings on hold one outcome only")],
    ids=["outside them", "in them"])
def test_with_one_outcome_on_a_side_nothing_is_held_back(base_db, facts, tuned_rows,
                                                         tuned_constants, held, why):
    """Every pair on that side paid: no choice could be fitted, or none told from another."""
    side = tuned_rows.plan.validation_groups[facts.group] == held
    turned = replace(facts, paid=np.where(side, 1, facts.paid).astype(np.int8))
    _assert_nothing_held_back(_rows_with(base_db, turned, tuned_constants), why)


def test_with_no_price_gap_outside_them_nothing_is_held_back(base_db, facts, tuned_rows,
                                                             tuned_constants, monkeypatch):
    others = tuned_rows.plan.pairs[
        ~tuned_rows.plan.validation_groups[facts.group[tuned_rows.plan.pairs]]]
    real = model_lab._plan_k

    def none_outside(conn, db, pairs, *rest):
        """No gap for the pairs outside the events held back; every other k as ever."""
        found = real(conn, db, pairs, *rest)
        return replace(found, mean_gap=None) if np.array_equal(pairs, others) else found

    monkeypatch.setattr(model_lab, "_plan_k", none_outside)
    _assert_nothing_held_back(
        _rows_with(base_db, facts, tuned_constants),
        "no pair outside the events held back to pick settings on has a price gap")


def test_too_few_held_back_events_with_hours_hold_nothing_back(base_db, facts, tuned_constants):
    """Seven events are the newest, but so few hours are kept here that two of them have none.

    The other five would be enough for calibration's parts, but not for a pick's."""
    training = _rows_with(base_db, facts, replace(tuned_constants, max_rows=85))
    kept = len(set(training.events[training.plan.validation_groups[training.events]].tolist()))
    assert (training.plan.validation_events, kept) == (7, 5)
    _assert_nothing_held_back(
        training, "the events held back to pick settings on include only 5 with training hours, "
                  "and 7 are needed")


def test_the_tuning_settings_are_read_from_their_own_constants(monkeypatch):
    """As shipped three of them equal calibration's own, so each has a value of its own here."""
    grids = {kind: {"C": (0.1, 1.0), "depth": (1,)} for kind in config.MODEL_KINDS}
    for name, value in {"MODEL_VALIDATION_SHARE": 0.35, "MODEL_MIN_VALIDATION_EVENTS": 7,
                        "MODEL_TUNING_FOLDS": 4, "MODEL_TUNING_RULE": "one_standard_error",
                        "MODEL_TUNING_GRIDS": grids}.items():
        monkeypatch.setattr(config, name, value)
    constants = model_lab._constants_now()
    assert (constants.validation_share, constants.min_validation_events, constants.tuning_folds,
            constants.tuning_rule) == (0.35, 7, 4, "one_standard_error")
    # A copy in plain values, as a kind's settings are, in the order they are written
    assert constants.tuning_grids == {kind: {"C": [0.1, 1.0], "depth": [1]}
                                      for kind in config.MODEL_KINDS}
    assert all(list(grid) == ["C", "depth"] for grid in constants.tuning_grids.values())


@pytest.mark.parametrize(("name", "value", "said"), [
    ("MODEL_VALIDATION_SHARE", 0, "validation_share must be between 0 and 1"),
    ("MODEL_VALIDATION_SHARE", 1, "validation_share must be between 0 and 1"),
    ("MODEL_MIN_VALIDATION_EVENTS", -1, "min_validation_events must be a whole number"),
    ("MODEL_MIN_VALIDATION_EVENTS", 30.0, "min_validation_events must be a whole number"),
    ("MODEL_TUNING_FOLDS", 1, "MODEL_TUNING_FOLDS must be a whole number of at least 2"),
    ("MODEL_TUNING_FOLDS", 5.0, "MODEL_TUNING_FOLDS must be a whole number of at least 2"),
    ("MODEL_TUNING_RULE", "lowest", "MODEL_TUNING_RULE must be one of best, one_standard_error"),
    ("MODEL_TUNING_GRIDS", {"logit": {}}, "MODEL_TUNING_GRIDS must hold one dict of settings"),
    ("MODEL_TUNING_GRIDS", {kind: ("C",) for kind in config.MODEL_KINDS},
     "MODEL_TUNING_GRIDS must hold one dict of settings"),
    # One value written without its comma, one word, and no value at all
    *(("MODEL_TUNING_GRIDS", {**dict.fromkeys(config.MODEL_KINDS, {}), "logit": {"C": values}},
       "MODEL_TUNING_GRIDS must give each setting a list of at least one value to try, got .* for "
       "logit's C") for values in (1.0, "best", ()))])
def test_a_tuning_setting_that_cannot_be_used_is_refused(monkeypatch, name, value, said):
    monkeypatch.setattr(config, name, value)
    with pytest.raises(ValueError, match=said):
        model_lab._constants_now()


# ── Sized to events ───────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def sized_constants() -> model_lab._Constants:
    """The run's constants with models sized to events."""
    return replace(model_lab._constants_now(), sized_to_events=True)


@pytest.fixture(scope="module")
def sized_rows(base_db, facts, sized_constants) -> model_lab._TrainingSet:
    """The month's training rows, each pair of its own weight: the made-up ones all have one."""
    training = _rows_with(base_db, facts, sized_constants)
    np.testing.assert_allclose(training.weights, 1.0)
    pairs = np.random.default_rng(0).uniform(0.2, 3.0, len(facts.pair_id))[training.pair]
    weights = np.where(training.held, pairs / pairs[training.held].mean(),
                       pairs / pairs[~training.held].mean())
    return replace(training, weights=weights, votes=pairs)


def _handed(kind: str, training: model_lab._TrainingSet, constants: model_lab._Constants
            ) -> list[tuple]:
    """Fit a kind as training does, and keep each fitted model of its own with what it was given."""
    from sklearn.ensemble import RandomForestClassifier
    from sklearn.linear_model import LogisticRegression
    from xgboost import XGBClassifier
    learns = {"logit": model_wrappers.OffsetLogit if constants.price_start else LogisticRegression,
              "random_forest": RandomForestClassifier, "xgboost": XGBClassifier,
              "neural_network": model_wrappers.EventStopNetwork}[kind]
    seen, real = [], learns.fit
    with pytest.MonkeyPatch.context() as patcher:
        patcher.setattr(learns, "fit", lambda self, *given, **named: (
            seen.append((self, given, named)), real(self, *given, **named))[1])
        model_lab._fit(kind, training, constants)
    return seen


def test_sizing_to_events_stands_for_one_set_of_settings_and_one_vote_per_pair(monkeypatch):
    """However the constants were made, and whatever the weighting is set to."""
    monkeypatch.setattr(config, "MODEL_ROW_WEIGHTS", "pair_event")
    off = model_lab._constants_now()
    monkeypatch.setattr(config, "MODEL_SIZED_TO_EVENTS", True)
    for sized in (model_lab._constants_now(), replace(off, sized_to_events=True),
                  replace(off, sized_to_events=True, seed=off.seed)):
        assert sized.row_weights == "pair_planned"
        assert sized.params == json.loads(json.dumps(config.MODEL_SIZED_PARAMS))
    assert off.row_weights == "pair_event" and off.params != sized.params
    # A weighting that is not one of the choices is still refused, though nothing reads it
    monkeypatch.setattr(config, "MODEL_ROW_WEIGHTS", "all")
    with pytest.raises(ValueError, match="MODEL_ROW_WEIGHTS must be one of"):
        model_lab._constants_now()


def test_the_fixed_settings_are_the_plans():
    sized = config.MODEL_SIZED_PARAMS
    shipped = {"logit": {"max_iter": 2000}, "random_forest": {"n_jobs": 4},
               "xgboost": {"tree_method": "hist", "n_jobs": 4}, "neural_network": {}}
    falls = ("ask_spread", "bid_spread", "mid_spread", "gate_mid_spread", "b_yes_ask",
             "b_yes_bid", "a_no_ask")
    rises = ("a_yes_ask", "a_yes_bid", "b_no_ask", "cost", "break_even")
    assert sized == {
        "logit": {"C": 0.01, **shipped["logit"]},
        "random_forest": {"n_estimators": 200, "max_depth": 5, "min_weight_fraction_leaf": 0.05,
                          "min_samples_leaf": 1, **shipped["random_forest"]},
        "xgboost": {"n_estimators": 100, "max_depth": 2, "learning_rate": 0.05, "reg_lambda": 10,
                    "min_child_weight": 1, "subsample": 0.8, "colsample_bytree": 0.8,
                    "monotone_constraints": {**dict.fromkeys(falls, -1), **dict.fromkeys(rises, 1)},
                    **shipped["xgboost"]},
        "neural_network": {"hidden_layer_sizes": (64, 32), "penalty": 2_000, "held_share": 0.15,
                           "batch_rows": 200, "look_every": 50, "patience": 10,
                           "least_gain": 0.0001, "most_passes": 20}}
    # Every limit is on a column the models can read
    assert set(sized["xgboost"]["monotone_constraints"]) <= set(pair_features.SNAPSHOT_COLUMNS)


@pytest.mark.parametrize("changes", [
    {}, {"price_start": True}, {"calibration": "all_events"},
    {"price_start": True, "calibration": "all_events"}])
@pytest.mark.parametrize("kind", config.MODEL_KINDS)
def test_the_learning_weights_count_events(base_db, facts, sized_rows, sized_constants, kind,
                                           changes):
    """They add up to the events learned from for logit and XGBoost, and average 1 for the others."""
    constants = replace(sized_constants, **changes)
    training = _rows_with(base_db, facts, constants)
    pairs = np.random.default_rng(0).uniform(0.2, 3.0, len(facts.pair_id))[training.pair]
    weights = (pairs / pairs.mean() if training.folds is not None else sized_rows.weights)
    training = replace(training, weights=weights)
    seen = _handed(kind, training, constants)
    learned = ([training.folds != part for part in range(5)] + [np.ones(len(weights), dtype=bool)]
               if training.folds is not None else [~training.held])
    assert len(seen) == len(learned)
    for (_, _, named), rows in zip(seen, learned, strict=True):
        given = named["sample_weight"]
        np.testing.assert_allclose(given / given.sum(), weights[rows] / weights[rows].sum())
        total = (len(np.unique(training.events[rows])) if kind in ("logit", "xgboost")
                 else rows.sum())
        assert given.sum() == pytest.approx(total)


def test_xgboost_is_limited_by_each_columns_place(sized_rows, sized_constants):
    (model, _, _), = _handed("xgboost", sized_rows, sized_constants)
    limits = model.get_params()["monotone_constraints"]
    assert isinstance(limits, tuple) and {type(limit) for limit in limits} == {int}
    named = dict(zip(sized_rows.plan.columns, limits, strict=True))
    wanted = config.MODEL_SIZED_PARAMS["xgboost"]["monotone_constraints"]
    assert {name: limit for name, limit in named.items() if limit} == wanted
    assert named["fee"] == 0
    trained = json.loads(model.get_booster().save_config())
    assert str(limits).replace(" ", "") in json.dumps(trained).replace(" ", "")


@pytest.mark.parametrize("changes", [
    {}, {"price_start": True}, {"calibration": "all_events"},
    {"price_start": True, "calibration": "all_events"}])
def test_a_wider_gap_never_raises_xgboosts_forecast(base_db, facts, sized_constants, changes):
    """With the fee held still, before and after the last step."""
    constants = replace(sized_constants, **changes)
    training = _rows_with(base_db, facts, constants)
    # Results that rise with the gap, so a model with no limits would learn just that
    gap = training.inputs[:, training.plan.columns.index("gate_mid_spread")]
    rng = np.random.default_rng(2)
    paid = (rng.random(len(gap)) < np.where(gap > np.nanmedian(gap), 0.9, 0.3)).astype(np.int8)
    training = replace(training, paid=paid)
    model, _ = model_lab._fit("xgboost", training, constants)
    limits = config.MODEL_SIZED_PARAMS["xgboost"]["monotone_constraints"]
    base = model_lab._base_model(model)
    rows = training.inputs[rng.choice(len(gap), 300, replace=False)]
    last = {}
    for wider in np.linspace(0.0, 0.3, 13):
        moved = rows.copy()
        for name, limit in limits.items():
            # A wider gap: B's prices higher and A's lower, so the cost of the pair falls
            moved[:, training.plan.columns.index(name)] -= np.float32(limit * wider)
        given = ({} if not constants.price_start
                 else {"base_margin": model.price_odds(moved)})
        told = {"own": base.predict_proba(moved, **given)[:, 1],
                "final": model.predict_proba(moved)[:, 1]}
        for name, chances in told.items():
            if name in last and not (name == "final" and model_lab._ranking(model) == "reversed"):
                assert (chances <= last[name] + 1e-6).all()
        last = told
    free = replace(constants, sized_params={
        **constants.sized_params, "xgboost": {**constants.params["xgboost"],
                                              "monotone_constraints": {}}})
    loose = model_lab._base_model(model_lab._fit("xgboost", training, free)[0])
    if not constants.price_start:
        narrow, wide = rows.copy(), rows.copy()
        for name, limit in limits.items():
            wide[:, training.plan.columns.index(name)] -= np.float32(limit * 0.3)
        assert (loose.predict_proba(wide)[:, 1] > loose.predict_proba(narrow)[:, 1] + 0.01).any()


def _more_hours(training: model_lab._TrainingSet, times: int) -> model_lab._TrainingSet:
    """The same training rows, each there several times over."""
    return replace(training, inputs=np.repeat(training.inputs, times, axis=0), **{
        name: np.repeat(getattr(training, name), times)
        for name in ("paid", "pair", "held", "weights", "votes", "events")})


def test_ten_times_the_hours_change_nothing_for_logit(sized_rows, sized_constants):
    """Its penalty is set against events, so copies of the same hours say nothing new."""
    from sklearn.linear_model import LogisticRegression
    found = []
    real = LogisticRegression.fit
    with pytest.MonkeyPatch.context() as patcher:
        patcher.setattr(LogisticRegression, "fit", lambda self, *given, **named: real(
            self.set_params(tol=1e-10, max_iter=20_000), *given, **named))
        for times in (1, 10):
            model, _ = model_lab._fit("logit", _more_hours(sized_rows, times), sized_constants)
            found.append(model_lab._base_model(model).predict_proba(sized_rows.inputs)[:, 1])
    np.testing.assert_allclose(found[0], found[1], atol=1e-4)
    assert found[0].std() > 1e-3


def test_no_leaf_of_the_forest_holds_less_than_a_twentieth_of_the_votes(sized_rows,
                                                                       sized_constants):
    (forest, _, _), = _handed("random_forest", sized_rows, sized_constants)
    for tree in forest.estimators_:
        leaves = tree.tree_.children_left == -1
        assert tree.tree_.max_depth <= 5
        held = tree.tree_.weighted_n_node_samples
        assert (held[leaves] >= 0.05 * held[0] - 1e-9).all()


def test_the_log_names_the_biggest_events_share_of_the_votes(sized_rows, sized_constants):
    learned = ~sized_rows.held
    votes = {event: sized_rows.weights[learned & (sized_rows.events == event)].sum()
             for event in set(sized_rows.events[learned])}
    share = max(votes.values()) / sum(votes.values())
    told = model_lab._sized_text("random_forest", None, sized_rows, sized_constants)
    assert told == f", sized to events (the biggest event has {share:.0%} of the votes)"
    assert model_lab._sized_text("logit", None, sized_rows, sized_constants) == ", sized to events"
    off = replace(sized_constants, sized_to_events=False)
    assert model_lab._sized_text("random_forest", None, sized_rows, off) == ""


@pytest.mark.parametrize("price_start", [False, True])
@pytest.mark.parametrize("sized", [False, True])
def test_the_network_never_stops_on_events_kept_for_another_step(base_db, facts, sized,
                                                                 price_start):
    """The events it stops on are of its own learning events: never a calibration event or the part left out."""
    for calibration in config.MODEL_CALIBRATION_CHOICES:
        constants = replace(model_lab._constants_now(), sized_to_events=sized,
                            price_start=price_start, calibration=calibration)
        training = _rows_with(base_db, facts, constants)
        for place, (network, given, named) in enumerate(
                _handed("neural_network", training, constants)):
            rows = (~training.held if training.folds is None or place == 5
                    else training.folds != place)
            np.testing.assert_array_equal(named["events"], training.events[rows])
            np.testing.assert_array_equal(named["votes"], training.votes[rows])
            np.testing.assert_array_equal(given[0], training.inputs[rows])
            count = len(np.unique(training.events[rows]))
            assert network.held_events_ == int(np.ceil(round(0.15 * count, 9)))
            assert network.learned_events_ == count - network.held_events_


@pytest.mark.parametrize("kind", config.MODEL_KINDS)
def test_every_sized_forecast_is_a_number(sized_rows, sized_constants, kind):
    """At hours with no quotes at all too, which a live run at 9 in the morning can meet."""
    model, _ = model_lab._fit(kind, sized_rows, sized_constants)
    empty = np.full((3, len(sized_rows.plan.columns)), np.nan, dtype=np.float32)
    for rows in (empty, sized_rows.inputs[:50]):
        told = model_live.forecast(model, rows)
        assert np.isfinite(told).all() and ((told >= 0) & (told <= 1)).all()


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


# ── Reshaped inputs ───────────────────────────────────────────────────────────

_MADE = tuple(config.MODEL_RESHAPED_COLUMNS)
# The columns kept as stored that enough of the made-up database's events have: the
# wide event alone is a meeting, and nothing in it is any other type
_STORED_KEPT = (*pair_features.TRADE_COLUMNS, pair_features.NEIGHBOUR_COLUMN,
                *pair_features.VOLATILITY_COLUMNS, *pair_features.VOLATILITY_RATIO_COLUMNS,
                "type_ipo", "type_vote", "type_price_level", "decided_by_one", "decided_by_group", "decided_by_no_one")
# What a model of those events reads once its inputs are reshaped
_READ = (*_MADE, *_STORED_KEPT)
# The other changes a model can be trained with: none, each one alone, and all three
_WITH = [{}, {"price_start": True}, {"calibration": "all_events"}, {"sized_to_events": True},
         {"price_start": True, "calibration": "all_events", "sized_to_events": True}]


def _reshaped(**changes) -> model_lab._Constants:
    """The run's constants with inputs reshaped, and other changes on too."""
    return replace(model_lab._constants_now(), reshaped_inputs=True, **changes)


@pytest.fixture(scope="module")
def reshaped_rows(base_db, facts) -> model_lab._TrainingSet:
    """The month's training rows with inputs reshaped and nothing else."""
    return _rows_with(base_db, facts, _reshaped())


def test_reshaping_leaves_the_rows_and_the_files_columns_alone(base_db, facts, reshaped_rows):
    plain = _rows_with(base_db, facts, model_lab._constants_now())
    assert _same_rows(plain, reshaped_rows)
    assert plain.plan.columns == reshaped_rows.plan.columns


@pytest.mark.parametrize("changes", _WITH, ids=lambda changes: "+".join(changes) or "alone")
@pytest.mark.parametrize("kind", config.MODEL_KINDS)
def test_every_kind_learns_from_the_reshaped_columns(base_db, facts, kind, changes):
    constants = _reshaped(**changes)
    training = _rows_with(base_db, facts, constants)
    model, _ = model_lab._fit(kind, training, constants)
    base = model_lab._base_model(model)
    first, last = base.named_steps["reshape"], model_lab._last_part(base)
    assert first.names == _READ and first.columns == training.plan.columns
    # A live run hands over the stored columns, and the part that forecasts reads the new ones
    assert model.n_features_in_ == len(training.plan.columns)
    empties = getattr(base.named_steps.get("fill"), "indicator_", None)
    assert last.n_features_in_ == len(_READ) + (0 if empties is None else len(empties.features_))
    told = model_lab._forecast(model, training.inputs)
    assert np.isfinite(told).all() and told.std() > 0
    assert np.isfinite(model_lab._forecast(
        model, np.full_like(training.inputs[:2], np.nan))).all()
    assert f", reads {len(_READ)} reshaped columns" in model_lab._change_text(model)
    # What it leaned on is told by the columns it reads
    named = {name for name, _ in model_lab._shares(kind, model, training, constants)}
    assert named and named <= set(_READ)


@pytest.mark.parametrize("changes", _WITH[:2], ids=["alone", "price_start"])
def test_events_kept_back_never_reach_the_category_scores(base_db, facts, changes):
    constants = _reshaped(**changes)
    training = _rows_with(base_db, facts, constants)
    assert training.held.any()
    turned = replace(training, paid=np.where(training.held, 1 - training.paid, training.paid))

    def scores(rows: model_lab._TrainingSet) -> dict:
        """What the logit's first step learned."""
        return model_lab._base_model(model_lab._fit("logit", rows, constants)[0]
                                     ).named_steps["reshape"].scores_

    before, after = scores(training), scores(turned)
    assert before["cat"].any() and before["tag"].any()
    for kind in before:
        np.testing.assert_array_equal(before[kind], after[kind])


def test_a_parts_results_never_reach_the_scores_that_forecast_it(base_db, facts, monkeypatch):
    """With every event calibrating, each of the five models scores categories without its part."""
    constants = _reshaped(calibration="all_events")
    training = _rows_with(base_db, facts, constants)
    seen, real = [], model_wrappers.ReshapedInputs.fit_transform
    monkeypatch.setattr(model_wrappers.ReshapedInputs, "fit_transform", lambda self, *given, **named: (
        seen.append(named), real(self, *given, **named))[1])
    model_lab._fit("random_forest", training, constants)
    assert len(seen) == 6
    for part, named in enumerate(seen):
        rows = training.folds != part
        np.testing.assert_array_equal(named["events"], training.events[rows])
        np.testing.assert_array_equal(named["votes"], training.votes[rows])


def test_a_wider_gap_never_raises_xgboosts_forecast_from_reshaped_inputs(base_db, facts):
    """Contract A's price held still, as the new limits say."""
    constants = _reshaped(sized_to_events=True)
    training = _rows_with(base_db, facts, constants)
    place = training.plan.columns.index
    gap = training.inputs[:, place("gate_mid_spread")]
    rng = np.random.default_rng(2)
    # Results that rise with the gap, so a model with no limits would learn just that
    paid = (rng.random(len(gap)) < np.where(gap > np.nanmedian(gap), 0.9, 0.3)).astype(np.int8)
    base = model_lab._base_model(model_lab._fit("xgboost", replace(training, paid=paid),
                                                constants)[0])
    limits = base.named_steps["model"].get_params()["monotone_constraints"]
    assert {name: limit for name, limit in zip(_READ, limits, strict=True) if limit} == {
        "price_odds": 1, "gap_over_pace": -1}
    rows = training.inputs[rng.choice(len(gap), 300, replace=False)]
    last = None
    for wider in np.linspace(0.0, 0.3, 13):
        moved = rows.copy()
        for name in ("b_yes_ask", "b_yes_bid", "gate_mid_spread"):
            moved[:, place(name)] += np.float32(wider)
        told = base.predict_proba(moved)[:, 1]
        assert last is None or (told <= last + 1e-6).all()
        last = told


# ── Columns kept as stored ────────────────────────────────────────────────────

def test_every_model_reads_the_columns_enough_events_have(base_db, facts):
    training = _rows_with(base_db, facts, model_lab._constants_now())
    # In the database's order, and only the event types found on enough events
    stored = set(pair_features.KEPT_AS_STORED_COLUMNS)
    assert [name for name in training.plan.columns if name in stored] == list(_STORED_KEPT)
    assert set(pair_features.SNAPSHOT_COLUMNS) <= set(training.plan.columns)
    for name in _STORED_KEPT:
        assert np.nanstd(training.inputs[:, training.plan.columns.index(name)]) > 0, name


@pytest.mark.parametrize("reshaped", [False, True], ids=["as stored", "reshaped"])
@pytest.mark.parametrize("kind", config.MODEL_KINDS)
def test_every_kind_learns_from_the_columns_kept_as_stored(base_db, facts, kind, reshaped):
    constants = replace(model_lab._constants_now(), reshaped_inputs=reshaped)
    training = _rows_with(base_db, facts, constants)
    model, _ = model_lab._fit(kind, training, constants)
    column = training.plan.columns.index("decided_by_one")
    assert model.n_features_in_ == len(training.plan.columns)
    if reshaped:
        first = model_lab._base_model(model).named_steps["reshape"]
        assert first.names == _READ
        assert f", reads {len(_READ)} reshaped columns" in model_lab._change_text(model)
    # Results that follow one of them alone are learned from it, or from the event type
    # that marks the same pairs here. A category and a tag mark those pairs too, so they
    # are blanked: nothing but the columns kept as stored can tell the results
    inputs = training.inputs.copy()
    inputs[:, [i for i, name in enumerate(training.plan.columns)
               if "_cat_" in name or "_tag_" in name]] = 0.0
    told = replace(training, inputs=inputs, paid=inputs[:, column].astype(np.int8))
    taught, _ = model_lab._fit(kind, told, constants)
    ranked = [name for name, _ in model_lab._shares(kind, taught, told, constants)]
    assert {"decided_by_one", "type_ipo"} & set(ranked[:3])
    # The columns a model reads are part of its key: here the same rows and the wide event's
    # own type, which one event is enough for
    looser = replace(constants, min_onehot_events=1)
    more = _rows_with(base_db, facts, looser)
    assert "type_meeting" in set(more.plan.columns) - set(training.plan.columns)
    assert model_lab._model_key(kind, "2026-08", training, constants, {}) != model_lab._model_key(
        kind, "2026-08", more, constants, {})


# ── Keys ──────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name", ["MODEL_RESHAPE_LEAST_PRICE", "MODEL_RESHAPE_LEAST_HOURS",
                                  "MODEL_RESHAPE_SCORE_PULL", "MODEL_RESHAPE_SCORE_PARTS",
                                  "MODEL_RESHAPED_LIMITS", "MODEL_RESHAPED_COLUMNS"])
def test_a_models_key_covers_what_reshaping_its_inputs_adds(reshaped_rows, monkeypatch, name):
    def key(constants=None, training=reshaped_rows):
        """The month's logit key."""
        return model_lab._model_key("logit", "2026-08", training, constants or _reshaped(), {})

    votes = reshaped_rows.votes.copy()
    votes[3] *= 2
    off = model_lab._constants_now()
    keys = [key(), key(off), key(training=replace(reshaped_rows, votes=votes)),
            key(training=replace(reshaped_rows, events=np.zeros_like(reshaped_rows.events)))]
    assert len(set(keys)) == len(keys)
    with monkeypatch.context() as patcher:
        # What the pages say of a column is not something a model learns from
        patcher.setattr(config, "MODEL_RESHAPED_COLUMNS",
                        dict.fromkeys(config.MODEL_RESHAPED_COLUMNS, "in other words"))
        assert key() == keys[0]
    value = getattr(config, name)
    monkeypatch.setattr(config, name, dict(list(value.items())[1:]) if isinstance(value, dict)
                        else value + 1)
    assert key() not in keys and key(off) == keys[1]



def test_a_models_key_covers_what_starting_from_the_price_adds(price_rows, price_constants,
                                                               monkeypatch):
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
    monkeypatch.setattr(config, "MODEL_LAST_STEP_PULL", 9.0)
    assert key() not in keys and key(constants=off) == keys[1]


@pytest.mark.parametrize("change", ["price_start", "all_events", "sized_to_events"])
def test_a_models_key_covers_the_bounds_its_log_odds_are_held_within(request, monkeypatch, change):
    """Each change learns from log-odds held within two bounds, so other bounds are another model; with every change off the key is as it was."""
    name = {"price_start": "price", "all_events": "every", "sized_to_events": "sized"}[change]
    training, constants = (request.getfixturevalue(f"{name}_{part}")
                           for part in ("rows", "constants"))
    plain = replace(constants, price_start=False, calibration="newest_events",
                    sized_to_events=False)
    # Settings sized to events leave their row weights behind, which have a name of their own
    assert constants.changes == (change,) and not set(plain.changes) & set(config.MODEL_CHANGES)

    def keys() -> list[str]:
        """Each kind's key for the month, with the change on and then off."""
        return [model_lab._model_key(kind, "2026-08", training, told, {})
                for told in (constants, plain) for kind in config.MODEL_KINDS]

    before = keys()
    monkeypatch.setattr(config, "MODEL_PROBABILITY_BOUNDS", (0.01, 0.99))
    after = keys()
    kinds = len(config.MODEL_KINDS)
    assert not set(before[:kinds]) & set(after[:kinds])
    assert after[kinds:] == before[kinds:]


def test_a_models_key_covers_what_calibrating_on_every_event_adds(every_rows, every_constants,
                                                                  monkeypatch):
    """The choice, each event's part and each part's k; a month that did as before has a key of its own."""
    def key(training=every_rows, constants=every_constants):
        """The month's logit key."""
        return model_lab._model_key("logit", "2026-08", training, constants, {})

    k = model_lab.MonthlyK(0.8, 0.2, 0.16, 40, 900)
    ks = replace(every_rows, fold_k=(k,) * 5)
    keys = [key(), key(constants=replace(every_constants, calibration="newest_events")),
            key(replace(every_rows, folds=(every_rows.folds + 1) % 5)), key(ks),
            key(replace(ks, fold_k=(replace(k, k=0.7), *ks.fold_k[1:]))),
            key(replace(every_rows, folds=None, fold_k=()))]
    assert len(set(keys)) == len(keys)
    monkeypatch.setattr(config, "MODEL_LEAST_SLOPE", 0.2)
    assert key() not in keys


@pytest.mark.parametrize("kind", config.MODEL_KINDS)
def test_a_models_key_covers_what_sizing_to_events_adds(sized_rows, sized_constants, kind):
    """The switch, each fixed setting, the votes and the events; and no key without it."""
    def key(training=sized_rows, constants=sized_constants):
        """The month's key."""
        return model_lab._model_key(kind, "2026-08", training, constants, {})

    # The same settings, weights and rows with only the switch off
    alike = replace(model_lab._constants_now(), params=sized_constants.sized_params,
                    row_weights="pair_planned")
    votes = sized_rows.votes.copy()
    votes[3] *= 2
    keys = [key(), key(constants=alike), key(replace(sized_rows, votes=votes)),
            key(replace(sized_rows, events=np.zeros_like(sized_rows.events)))]
    for name, value in sized_constants.params[kind].items():
        params = {**sized_constants.sized_params, kind: {
            **sized_constants.params[kind], name: [value]}}
        keys.append(key(constants=replace(sized_constants, sized_params=params)))
    assert len(set(keys)) == len(keys) > 5
    off = replace(sized_constants, sized_to_events=False, params={kind: {}})
    assert key(constants=off) == key(constants=replace(off, sized_params={}))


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


@pytest.fixture(scope="module")
def every_run(base_db, tmp_path_factory) -> tuple[Path, str]:
    """The same for models calibrated on every event."""
    folder = tmp_path_factory.mktemp("every_run")
    _python(_TRAIN, json.dumps({**_SMALL, "MODEL_CALIBRATION": "all_events"}), folder / "lab.log",
            base_db, folder / "models")
    return folder / "models", (folder / "lab.log").read_text()


@pytest.fixture(scope="module")
def sized_run(base_db, tmp_path_factory) -> tuple[Path, str]:
    """The same for models sized to events."""
    folder = tmp_path_factory.mktemp("sized_run")
    _python(_TRAIN, json.dumps({**_SMALL, "MODEL_SIZED_TO_EVENTS": True}), folder / "lab.log",
            base_db, folder / "models")
    return folder / "models", (folder / "lab.log").read_text()


@pytest.fixture(scope="module")
def reshaped_run(base_db, tmp_path_factory) -> tuple[Path, str]:
    """The same for models that reshape their inputs."""
    folder = tmp_path_factory.mktemp("reshaped_run")
    _python(_TRAIN, json.dumps({**_SMALL, "MODEL_RESHAPED_INPUTS": True}), folder / "lab.log",
            base_db, folder / "models")
    return folder / "models", (folder / "lab.log").read_text()


# Every change switched on
_TOGETHER = {**_SMALL, "MODEL_PRICE_START": True, "MODEL_CALIBRATION": "all_events",
             "MODEL_SIZED_TO_EVENTS": True, "MODEL_EQUAL_AVERAGE": True,
             "MODEL_RESHAPED_INPUTS": True}


@pytest.fixture(scope="module")
def together_run(base_db, tmp_path_factory) -> tuple[Path, str]:
    """The same for every change at once."""
    folder = tmp_path_factory.mktemp("together_run")
    _python(_TRAIN, json.dumps(_TOGETHER), folder / "lab.log", base_db, folder / "models")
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
                          "usual_gap": held["model"].usual_gap, "pull": 8.0,
                          "bounds": [0.001, 0.999]}
        assert held["model"].columns == tuple(held["columns"])
    months = list((folder / config.MODEL_WALK_FORWARD_DIRNAME).glob("*.joblib"))
    assert months and all("price_start" in joblib.load(path)["changes"] for path in months)
    assert log.count("starts from the price (k 1.000") == len(months) + len(finals)


def test_a_run_calibrates_on_every_event_and_says_so(every_run, monkeypatch):
    import joblib
    folder, log = every_run
    monkeypatch.setattr(config, "MODELS_DIR", folder)
    entries = config.read_model_manifest()
    assert {entry.kind for entry in entries} == set(config.MODEL_KINDS)
    for entry in entries:
        held = joblib.load(folder / entry.file)
        assert held["changes"]["all_events"] == {"version": "all-events-1", "least_slope": 0.1,
                                                 "bounds": [0.001, 0.999],
                                                 "parts": 5, "k": [None] * 5}
        assert isinstance(held["model"], model_wrappers.EveryEvent)
        assert entry.calibrated_on_every_event
        assert entry.calibration_events == entry.training_events == held["model"].events_ > 0
    months = [joblib.load(path) for path in
              (folder / config.MODEL_WALK_FORWARD_DIRNAME).glob("*.joblib")]
    dealt = [held for held in months if held["changes"]["all_events"]["parts"] == 5]
    assert dealt and log.count("on every event (level") == len(dealt) + len(entries)


def test_a_run_sizes_every_model_and_says_so(sized_run):
    import joblib
    folder, log = sized_run
    finals = _finals(folder)
    assert {kind for kind, *_ in finals} == set(config.MODEL_KINDS)
    files = [folder / file for _, file, _ in finals] + sorted(
        (folder / config.MODEL_WALK_FORWARD_DIRNAME).glob("*.joblib"))
    for path in files:
        held = joblib.load(path)
        assert held["changes"] == {"sized_to_events": {
            "version": "sized-to-events-2", "bounds": [0.001, 0.999]}}
        assert held["row_weights"]["choice"] == "pair_planned"
    # Each trained model says so, and a forest how much of the votes one event has
    assert log.count(", sized to events") == len(files)
    assert log.count("(the biggest event has ") == len(files) / 4
    assert log.count("kept back to stop it, best after ") == len(files) / 4


def test_a_run_reshapes_every_models_inputs_and_says_so(reshaped_run):
    import joblib
    folder, log = reshaped_run
    finals = _finals(folder)
    assert {kind for kind, *_ in finals} == set(config.MODEL_KINDS)
    files = [folder / file for _, file, _ in finals] + sorted(
        (folder / config.MODEL_WALK_FORWARD_DIRNAME).glob("*.joblib"))
    for path in files:
        held = joblib.load(path)
        assert held["changes"] == {"reshaped_inputs": {
            "version": "reshaped-inputs-3", "columns": list(_MADE),
            "limits": {"price_odds": 1, "gap_over_pace": -1}, "least_price": 0.005,
            "least_hours": 12, "score_pull": 20, "score_parts": 5}}
        # The file lists the pair database's columns, which a live run builds its rows from
        assert set(pair_features.SNAPSHOT_COLUMNS) <= set(held["columns"])
    # Each month keeps the event types enough of its own events have
    assert log.count(" reshaped columns") == len(files)


def test_every_change_at_once_trains_every_kind(together_run):
    import joblib
    folder, log = together_run
    finals = _finals(folder)
    assert {kind for kind, *_ in finals} == {*config.MODEL_KINDS, config.MODEL_AVERAGE_KIND}
    for kind, file, _ in finals:
        held = joblib.load(folder / file)
        # What the four learned with; averaging them is the average's own
        assert set(held["changes"]) == set(config.MODEL_CHANGES) - {"equal_average"}
        assert set(_STORED_KEPT) <= set(held["columns"])
        # So a live run that scores with it reads one-minute prices, trades and later deadlines too
        listed = SimpleNamespace(columns=tuple(held["columns"]))
        assert model_live.reads_minutes(listed)
        assert model_live.reads_trades(listed) and model_live.reads_later_deadlines(listed)
        assert held["calibration_events"] == held["training_events"]
        inside = held["model"].models if kind == "equal_average" else {kind: held["model"]}
        for model in inside.values():
            assert isinstance(model, model_wrappers.PriceStart)
            # One event's only pair was open for few of its planned hours, and no row of it
            # was kept
            assert model.events_ == held["training_events"] - 1
    assert "not trained" not in log


def _by_month(folder: Path) -> dict[str, tuple[list, dict]]:
    """Each tested month -> what its models were built from, and its scores and forecasts."""
    conn = sqlite3.connect(folder / config.MODEL_PREDICTIONS_FILENAME)
    try:
        months = [month for month, in conn.execute("SELECT DISTINCT month FROM months")]
        return {month: (
            [conn.execute(f"SELECT {columns} FROM {table} WHERE month = ? ORDER BY 1", (month,)
                          ).fetchall() for columns, table in (
                ("kind, key, training_pairs, calibration_events, columns", "months"),
                ("kind, ranking", "month_checks"),
                ("k, mean_gap, share_lost, pairs, hours, why_one", "month_k"))],
            {(kind, place): score for kind, learned in conn.execute(
                "SELECT kind, learned FROM month_checks WHERE month = ?", (month,))
             for place, score in enumerate(np.hstack(json.loads(learned)))}
            | {row[:4]: row[4] for row in conn.execute(
                "SELECT f.kind, f.ticker_a, f.ticker_b, f.ts, f.p FROM forecasts AS f "
                "JOIN test_rows AS t ON t.ticker_a = f.ticker_a AND t.ticker_b = f.ticker_b "
                "AND t.ts = f.ts WHERE t.month = ?", (month,))}) for month in sorted(months)}
    finally:
        conn.close()


def test_results_known_later_never_reach_an_earlier_month(together_run, base_db, tmp_path):
    """With every change on, flip what was only known from August on: nothing up to August moves."""
    changed = tmp_path / "pairs.sqlite"
    shutil.copyfile(base_db, changed)
    conn = sqlite3.connect(changed)
    with conn:
        # The last contract of a ladder turns over while the ones before it stay NO, so each
        # of its pairs that paid now lost and the reverse
        last = [(ticker,) for ticker, in conn.execute(
            "SELECT DISTINCT ticker_b FROM pairs WHERE ticker_b NOT IN (SELECT ticker_a FROM "
            "pairs) AND ticker_b NOT IN (SELECT ticker_b FROM pairs WHERE a_resolved_yes = 1 "
            "OR label_known_ts < ?)", (datetime(2026, 8, 1, tzinfo=UTC).timestamp(),))]
        conn.executemany("UPDATE contracts SET resolved_yes = 1 - resolved_yes, result = CASE "
                         "result WHEN 'yes' THEN 'no' ELSE 'yes' END WHERE ticker = ?", last)
        flipped = conn.executemany("UPDATE pairs SET pair_paid = 1 - pair_paid, b_resolved_yes "
                                   "= 1 - b_resolved_yes WHERE ticker_b = ?", last).rowcount
    conn.close()
    assert flipped > 20
    _python(_TRAIN, json.dumps(_TOGETHER), tmp_path / "lab.log", changed, tmp_path / "models")
    before, after = _by_month(together_run[0]), _by_month(tmp_path / "models")
    assert list(before) == list(after)
    early = [month for month in before if month <= "2026-08"]
    assert len(early) > 3 and len(early) < len(before)
    for month in early:
        assert before[month][0] == after[month][0], month
        # The random forest's threads finish in varying order, so the last digits of two
        # identical trainings can differ
        assert before[month][1] and after[month][1] == pytest.approx(before[month][1], abs=1e-8)
    # The later months did learn from them
    assert before["2026-11"][0][0] != after["2026-11"][0][0]
    assert before["2026-11"][1] != pytest.approx(after["2026-11"][1], abs=1e-3)


@pytest.mark.parametrize("run", ["every_run", "reshaped_run", "together_run"])
def test_a_live_run_loads_each_kind_without_the_training_code(run, request, tmp_path):
    """In a process that never imported model_lab, with the same forecasts."""
    import joblib
    folder, _ = request.getfixturevalue(run)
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


def test_a_reshaped_model_on_other_columns_is_refused(reshaped_run, tmp_path, monkeypatch):
    """The step that finds its columns by their places is inside a calibrated model."""
    folder = Path(shutil.copytree(reshaped_run[0], tmp_path / "models"))
    pin = _pin(folder, monkeypatch, lambda payload: payload.update(
        columns=[*payload["columns"][1:], payload["columns"][0]]))
    with pytest.raises(model_live.ModelLoadError, match="was built on other columns"):
        model_live.load_pinned_model(pin)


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
