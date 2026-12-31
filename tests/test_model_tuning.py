"""
File: test_model_tuning.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Tests how training picks a model's settings. Each candidate (one choice of
    the settings config.MODEL_TUNING_GRIDS lists for a kind of model) is fitted
    on a month's older events and scored on its newest ones, held back for
    that, and the month's model is then fitted with the settings picked. The
    tests check what a candidate learns from, how it is scored, which one is
    picked, what is kept of a pick and where, and that a later run picks again
    only for a model it has to train again. Which events are held back is
    tested in tests/test_model_changes.py.

Dependencies:
    kalshi_betting's backtester (its check of a run's results), config,
    model_lab, model_wrappers, new_models (its strict comparison) and pair_db,
    the made-up pair database (tests/model_lab_fixture.py) and the small
    training settings of tests/test_model_lab.py. scikit-learn, XGBoost and
    joblib must be installed.

Notes:
    - Nothing here reads the real pair database or the real models folder.
    - The settings to pick from are tiny lists of this file's own, never
      config.py's.
"""
import json
import shutil
import sqlite3
import warnings
from collections.abc import Sequence
from dataclasses import asdict, replace
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import joblib
import numpy as np
import pytest

import tests.model_lab_fixture as fixture
from kalshi_betting import backtester, config, model_lab, model_wrappers, new_models, pair_db

from .test_model_lab import _SMALL

# The small settings, with a pick in every month: models start from the price, every event
# calibrates them and the newest events are held back. Only October and November 2026 have
# enough pairs here, so a whole training run stays short
_TUNED = {
    **_SMALL,
    "MODEL_PRICE_START": True,
    "MODEL_CALIBRATION": "all_events",
    "MODEL_VALIDATION_SHARE": 0.1,
    "MODEL_MIN_VALIDATION_EVENTS": 6,
    "MODEL_TUNING_FOLDS": 3,
    "MODEL_TUNING_RULE": "best",
    "MODEL_MIN_TRAIN_PAIRS": 230,
    "MODEL_TRAIN_MAX_ROWS": 2_000,
    "MODEL_TUNING_GRIDS": {
        "logit": {"C": (0.001, 1.0)},
        "random_forest": {},
        # A branch needs far more weight than 2,000 rows have together, so no tree splits
        "xgboost": {"min_child_weight": (1_500,)},
        "neural_network": {"passes": (1, config.MODEL_TUNING_EVENT_STOP)}},
}
# Two candidates for every kind, each of which learns something
_TWO_EACH = {"logit": {"C": [0.001, 1.0]}, "random_forest": {"max_depth": [1, 3]},
             "xgboost": {"max_depth": [1, 3]},
             "neural_network": {"passes": [1, config.MODEL_TUNING_EVENT_STOP]}}
# The month whose training rows the tests that run no whole training use
_MONTH = date(2026, 8, 1)
_NOTHING_TO_PICK = "it has no settings to pick"


@pytest.fixture(scope="module", autouse=True)
def _small_constants():
    """Patch the training constants for every test of the module."""
    with pytest.MonkeyPatch.context() as patcher:
        for name, value in _TUNED.items():
            patcher.setattr(config, name, value)
        yield


@pytest.fixture(scope="module")
def base_db(tmp_path_factory) -> Path:
    """The made-up pair database, written once for the module."""
    return fixture.write_model_lab_fixture(tmp_path_factory.mktemp("tuning_db") / "pairs.sqlite")


@pytest.fixture(scope="module")
def constants() -> model_lab._Constants:
    """The run's constants, with two candidates for every kind."""
    return replace(model_lab._constants_now(), tuning_grids=_TWO_EACH)


@pytest.fixture(scope="module")
def rows(base_db, constants) -> model_lab._TrainingSet:
    """The month's training rows, its newest events held back to pick settings on."""
    conn = pair_db.open_read_only(base_db)
    try:
        facts = model_lab._read_database(conn, base_db)
        training = model_lab._training_set(conn, facts, model_lab._plan(facts, _MONTH, constants),
                                           constants)
    finally:
        conn.close()
    assert training.validation.any() and not training.validation.all()
    return training


@pytest.fixture(scope="module")
def run(base_db, tmp_path_factory) -> model_lab.TrainingRun:
    """One training run that picks settings, into its own models folder."""
    folder = tmp_path_factory.mktemp("tuning_run")
    return model_lab.train(base_db, folder / "models", log_file=folder / "lab.log")


@pytest.fixture
def folder(run, tmp_path) -> Path:
    """A copy of that run's models folder, which a test may change."""
    return Path(shutil.copytree(run.out_dir, tmp_path / "models"))


def _train_again(db: Path, folder: Path) -> model_lab.TrainingRun:
    """Train once more into a folder."""
    return model_lab.train(db, folder, log_file=folder.parent / "lab.log")


def _change(path: Path, *statements: str) -> None:
    """Change a forecasts file, and keep its checksum as training would have left it."""
    conn = sqlite3.connect(path)
    with conn:
        for statement in statements:
            conn.execute(statement)
    conn.close()
    fixture.keep_checksum(path.parent)


def _stored(path: Path) -> dict[tuple[str, str], tuple[str, dict]]:
    """Every pick a forecasts file holds: (kind, month) -> (the model's key, the pick)."""
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        found = conn.execute("SELECT kind, month, key, picked FROM month_picks").fetchall()
        models = {(kind, month): key for kind, month, key in conn.execute(
            "SELECT kind, month, key FROM months UNION ALL SELECT kind, 'final', key FROM finals")}
    finally:
        conn.close()
    # One row for each model the file lists, under that model's key
    assert {(kind, month): key for kind, month, key, _ in found} == models
    assert len(found) == len(models)
    return {(kind, month): (key, json.loads(picked)) for kind, month, key, picked in found}


# ── What a candidate learns from ──────────────────────────────────────────────

@pytest.mark.parametrize("kind", config.MODEL_KINDS)
def test_a_candidate_never_learns_from_a_held_back_event(rows, constants, monkeypatch, kind):
    """
    It is fitted on the other events alone, from those pairs' own price, and scored on the rest.

    The rest are dealt into as many parts as the run asks for, and each hour counts by its vote.
    """
    fits, scored = [], []
    fit, score = model_lab._own_model, model_lab._held_back_losses
    monkeypatch.setattr(model_lab, "_own_model", lambda kind, training, told, k, constants: (
        fits.append((told, k)), fit(kind, training, told, k, constants))[1])
    monkeypatch.setattr(model_lab, "_held_back_losses", lambda *given: (
        scored.append(given), score(*given))[1])
    pick = model_lab._tune(kind, rows, constants)
    assert len(pick.tried) == len(fits) == len(scored) == 2
    held = set(rows.events[rows.validation].tolist())
    for (told, k), (model, price, own, paid, votes, events, parts), (*_, far) in zip(
            fits, scored, pick.tried, strict=True):
        learned = set(rows.events[told].tolist())
        assert not learned & held and learned | held == set(rows.events.tolist())
        assert set(events.tolist()) == held and k == rows.validation_k
        assert price.tolist() == model.price_odds(rows.inputs[rows.validation]).tolist()
        assert paid.tolist() == rows.paid[rows.validation].tolist()
        # A vote is one over its pair's planned hours. One over the hours the pair really lasted
        # would give its result away
        assert votes.tolist() == rows.votes[rows.validation].tolist()
        assert parts == constants.tuning_folds
        # How far its forecasts sit from the price, above it or below, each pair counted once
        assert far == pytest.approx(np.average(np.abs(own - price), weights=votes))
    # With their results turned around each candidate still says the same of them, to the last
    # digit, so it had read none; only its score is another
    turned = replace(rows, paid=np.where(rows.validation, 1 - rows.paid, rows.paid))
    again = model_lab._tune(kind, turned, constants)
    assert [far for *_, far in again.tried] == [far for *_, far in pick.tried]
    assert all(one[1] != other[1] for one, other in zip(again.tried, pick.tried, strict=True))


def test_a_number_of_passes_keeps_no_event_back(rows, constants):
    """A network told how often to go through its rows learns from every event; its own stop, as
    shipped, keeps some of them back."""
    for passes, steps in ((1, 1), (3, 3)):
        told = model_lab._with_settings(constants, "neural_network", {"passes": passes})
        network = model_lab._own_model("neural_network", rows, ~rows.validation,
                                       rows.validation_k, told).model
        learned = int((~rows.validation).sum())
        assert network.held_events_ == 0
        assert network.steps_ == steps * int(np.ceil(learned / network.batch_rows))
    own_stop = model_lab._with_settings(constants, "neural_network",
                                        {"passes": config.MODEL_TUNING_EVENT_STOP})
    assert own_stop == constants


# ── How a candidate is scored ─────────────────────────────────────────────────

def test_each_event_is_scored_with_a_last_step_fitted_on_other_events():
    """The events are dealt out in the order the rows meet them, and the figures' mean is the log
    loss with each row counted by its vote."""
    rng = np.random.default_rng(4)
    # Numbered in another order than the rows meet them in
    events = np.repeat([7, 2, 9, 4, 1, 8, 3], [5, 3, 6, 4, 2, 7, 5])
    price, votes = rng.normal(0.8, 0.6, len(events)), rng.uniform(0.5, 2.0, len(events))
    own, paid = price + rng.normal(0.3, 0.8, len(events)), np.isin(events, [7, 4, 1, 3]).astype(int)
    model = model_wrappers.PriceStart(None, (model_wrappers.GAP_COLUMN,), k=1.0, usual_gap=0.1)
    found = model_lab._held_back_losses(model, price, own, paid, votes, events, 3)
    dealt = {event: place % 3 for place, event in enumerate(dict.fromkeys(events.tolist()))}
    part, losses = np.array([dealt[event] for event in events.tolist()]), np.empty(len(events))
    for one in range(3):
        told = part == one
        level, share = model_wrappers.fit_last_step(price[~told], own[~told], paid[~told],
                                                    votes[~told], events[~told])
        chance = 1 / (1 + np.exp(-(price + level + share * (own - price))[told]))
        losses[told] = -np.log(np.where(paid[told] == 1, chance, 1 - chance))
    # In the order of the events' own numbers
    assert found == pytest.approx([(losses * votes)[events == event].sum() * 7 / votes.sum()
                                   for event in sorted(dealt)])
    assert found.mean() == pytest.approx(np.average(losses, weights=votes))


def test_the_score_does_not_reward_short_lives():
    """
    The price is right at every hour, so raising the pairs that can end early never scores better.

    Each pair is planned for two hours. Of the 100 that can end early, at 60%, 40 pay in the
    first hour and are gone in the second, when 20 of the other 60 pay: a third. The other 100
    last both hours at 60%, and 60 of them pay.
    """
    pairs = np.arange(200)
    early = pairs < 100
    paid = np.where(early, pairs < 60, pairs < 160).astype(int)
    second = np.flatnonzero(~early | (pairs >= 40))
    events = np.concatenate([pairs, second])
    right = np.concatenate([np.full(200, 0.6), np.where(early[second], 1 / 3, 0.6)])
    for hour, chance in ((slice(0, 100), 0.6), (slice(200, 260), 1 / 3)):
        assert paid[events[hour]].mean() == pytest.approx(chance) == right[hour][0]
    price = np.log(right / (1 - right))
    raised = price + 0.2 * early[events]
    # Each candidate's own forecasts, as they stand
    as_they_are = SimpleNamespace(last_step_for=lambda *told: (0.0, 1.0))

    def score(own: np.ndarray, votes: np.ndarray) -> float:
        """The score of these forecasts, each row counted by its vote."""
        return model_lab._held_back_losses(as_they_are, price, own, paid[events], votes, events,
                                           5).mean()

    planned = np.full(len(events), 1 / 2)
    assert score(raised, planned) > score(price, planned)
    # Counted by the hours each pair really lasted, those that paid early would weigh double, and
    # the same candidate would look better than a price that is right
    lasted = 1 / np.bincount(events)[events]
    assert score(raised, lasted) < score(price, lasted)


# ── Which candidate is picked ─────────────────────────────────────────────────

def _by_hand(monkeypatch, losses: dict[str, Sequence[float]], far: dict[str, float], *,
             rule: str = "best", events: np.ndarray | None = None,
             votes: np.ndarray | None = None) -> model_lab._Pick:
    """
    Pick between candidates whose losses and distances from the price are written by hand.

    Args:
        monkeypatch: pytest's patcher.
        losses (dict[str, Sequence[float]]): Each candidate -> its loss on each held-back event, in
            the order they stand in the grid. The candidates are the values of logit's C.
        far (dict[str, float]): Each candidate -> how far its own forecasts sit from the price.
        rule (str): The rule to pick by.
        events (np.ndarray | None): Each held-back row's event; None for one row an event.
        votes (np.ndarray | None): Each row's vote; None counts every row alike.

    Returns:
        model_lab._Pick: The pick.
    """
    events = np.arange(len(next(iter(losses.values())))) if events is None else events

    def fitted(kind, training, told, k, constants):
        """Stand in for a fitted candidate."""
        name = constants.params[kind]["C"]
        return SimpleNamespace(name=name, price_odds=lambda inputs: np.zeros(len(inputs)),
                               own_odds=lambda inputs, price: price + far[name])

    monkeypatch.setattr(model_lab, "_own_model", fitted)
    monkeypatch.setattr(model_lab, "_held_back_losses",
                        lambda model, *given: np.array(losses[model.name]))
    held = SimpleNamespace(
        validation=np.ones(len(events), dtype=bool), validation_k=None, events=events,
        votes=np.ones(len(events)) if votes is None else votes,
        inputs=np.zeros((len(events), 1)), paid=np.zeros(len(events)))
    return model_lab._tune("logit", held, replace(
        model_lab._constants_now(), tuning_rule=rule, tuning_grids={"logit": {"C": list(losses)}}))


@pytest.mark.parametrize("rule", config.MODEL_TUNING_RULES)
def test_a_candidate_behind_on_every_event_alike_is_clearly_worse(monkeypatch, rule):
    """
    However close to the price it is, and by either rule: such a gap has no error at all.

    One event is far harder to forecast than another, which moves every candidate's score and
    says nothing about the gap between two of them.
    """
    best = np.array([0.16, 0.5, 1.9])
    pick = _by_hand(monkeypatch, {"bold": best + 0.1, "best": best, "close": best + 0.01},
                    {"bold": 0.4, "best": 0.9, "close": 0.0}, rule=rule)
    assert (pick.settings, pick.score, pick.events) == (
        {"C": "best"}, pytest.approx(best.mean()), 3)
    assert (pick.near, pick.other, pick.rule, pick.why_not) == (0, {"C": "best"}, rule, None)


def test_each_rule_picks_its_own_and_records_what_the_other_would_take(monkeypatch):
    best = np.array([0.2, 0.4, 0.3, 1.1])
    # Both are behind by 0.05 on average. Give or take 0.12, the first is not told apart from the
    # best; give or take almost nothing, the second is
    unsure, behind = [0.3, -0.2, 0.2, -0.1], [0.06, 0.04, 0.05, 0.05]
    losses = {"best": best, "unsure": best + unsure, "behind": best + behind}
    far = {"best": 1.0, "unsure": 0.5, "behind": 0.0}
    lowest = _by_hand(monkeypatch, losses, far)
    cautious = _by_hand(monkeypatch, losses, far, rule="one_standard_error")
    assert (lowest.settings, lowest.other, lowest.rule) == ({"C": "best"}, {"C": "unsure"}, "best")
    assert (cautious.settings, cautious.other, cautious.rule) == (
        {"C": "unsure"}, {"C": "best"}, "one_standard_error")
    assert (lowest.score, cautious.score) == pytest.approx((0.5, 0.55))
    for pick in (lowest, cautious):
        assert pick.near == 1
        # Every candidate's score, the error of its gap to the best and its distance
        assert [settings for settings, *_ in pick.tried] == [{"C": name} for name in losses]
        assert np.array([entry[1:] for entry in pick.tried]) == pytest.approx(np.array(
            [(0.5, 0.0, 1.0), (0.55, np.std(unsure, ddof=1) / 2, 0.5),
             (0.55, np.std(behind, ddof=1) / 2, 0.0)]))


@pytest.mark.parametrize(("far", "picked"), [
    ({"a": 0.3, "b": 0.2, "c": 0.1}, "c"), ({"a": 0.3, "b": 0.1, "c": 0.1}, "b"),
    ({"a": 0.1, "b": 0.1, "c": 0.1}, "a")])
def test_a_tie_goes_to_the_one_closest_to_the_price_then_to_the_earliest(monkeypatch, far, picked):
    """Three candidates with the very same score, right and wrong on different events."""
    pick = _by_hand(monkeypatch, {"a": [0.25, 0.75], "b": [0.75, 0.25], "c": [0.5, 0.5]}, far)
    assert pick.settings == {"C": picked} and pick.near == 2


@pytest.mark.parametrize(("pairs", "worth"), [([1] * 40, 40.0), ([1] * 39 + [28], 5.45)],
                         ids=["40 single pairs", "39 and a ladder of 28"])
def test_the_held_back_events_are_worth_less_when_one_has_most_votes(monkeypatch, pairs, worth):
    """Every pair has one vote, spread over its hours: one, two or three of them."""
    events = np.repeat(np.arange(len(pairs)), pairs)
    hours = 1 + np.arange(len(events)) % 3
    pick = _by_hand(monkeypatch, {"only": [0.5] * len(pairs)}, {"only": 0.0},
                    events=np.repeat(events, hours), votes=np.repeat(1 / hours, hours))
    assert (pick.events, pick.near) == (len(pairs), 0)
    assert pick.worth == pytest.approx(worth, abs=0.01)


@pytest.mark.parametrize("kind", ["logit", "xgboost", "neural_network"])
def test_the_same_rows_give_the_same_pick_however_the_events_are_numbered(rows, constants, kind):
    """A new event elsewhere in the database can renumber them."""
    pick = model_lab._tune(kind, rows, constants)
    assert pick.settings and model_lab._tune(kind, rows, constants) == pick
    numbers = np.random.default_rng(0).permutation(rows.events.max() + 1)
    again = model_lab._tune(kind, replace(rows, events=numbers[rows.events]), constants)
    assert (again.settings, again.other, again.near, again.events) == (
        pick.settings, pick.other, pick.near, pick.events)
    assert (again.score, again.worth) == pytest.approx((pick.score, pick.worth))


# ── When a candidate cannot be scored, or there is nothing to pick ────────────

@pytest.mark.parametrize("how", ["its fit fails", "its forecasts are not numbers"])
def test_a_candidate_that_cannot_be_scored_is_never_picked(rows, constants, monkeypatch, caplog,
                                                           how):
    """The other one is, and the model is still trained; its own figures are kept as missing."""
    real = model_lab._own_model

    def fitted(kind, training, told, k, constants):
        """Fit a model, unless it is the candidate that cannot be scored."""
        if constants.params[kind]["C"] != 0.001:
            return real(kind, training, told, k, constants)
        if how == "its fit fails":
            raise ValueError("the weights blew up")
        model = real(kind, training, told, k, constants)
        model.own_odds = lambda inputs, price: np.full(len(inputs), np.nan)
        return model

    monkeypatch.setattr(model_lab, "_own_model", fitted)
    with caplog.at_level("WARNING", logger=model_lab.logger.name):
        pick = model_lab._fit_picked("logit", rows, constants).pick
    assert pick.settings == pick.other == {"C": 1.0} and pick.near == 0
    assert pick.tried[0] == ({"C": 0.001}, None, None, None)
    assert np.isfinite(pick.tried[1][1:]).all()
    assert caplog.text.count(
        "Model training: Logit candidate {'C': 0.001} of a pair model could not be scored: "
        "ValueError: ") == 1
    # Neither infinity nor NaN is JSON, which the forecasts file holds a pick as
    assert json.loads(json.dumps(asdict(pick), allow_nan=False))["tried"][0] == [
        {"C": 0.001}, None, None, None]


def _shipped_forecasts(rows, constants) -> list[float]:
    """The logit's forecasts of its own rows, fitted with the run's settings and nothing picked."""
    return model_lab._fit_on_every_event("logit", rows, constants).predict_proba(
        rows.inputs)[:, 1].tolist()


def test_when_no_candidate_can_be_scored_the_shipped_settings_are_kept(rows, constants,
                                                                       monkeypatch):
    real = model_lab._own_model

    def fitted(kind, training, told, k, constants):
        """Fit a model, unless it is a candidate: only those start from the other pairs' own k."""
        if k is training.validation_k:
            raise ValueError("no")
        return real(kind, training, told, k, constants)

    monkeypatch.setattr(model_lab, "_own_model", fitted)
    fitted = model_lab._fit_picked("logit", rows, constants)
    assert fitted.pick == model_lab._Pick({}, None, 0, (),
                                          why_not="no setting gave usable forecasts")
    assert fitted.model.predict_proba(rows.inputs)[:, 1].tolist() == _shipped_forecasts(
        rows, constants)


@pytest.mark.parametrize("nothing", ["to pick", "to pick on"])
def test_with_nothing_to_pick_the_shipped_settings_are_kept_and_why(rows, constants, nothing):
    """A kind with an empty grid, and a month with no event held back."""
    why = _NOTHING_TO_PICK if nothing == "to pick" else "it had too few event groups"
    training, told = ((rows, replace(constants, tuning_grids={"logit": {}}))
                      if nothing == "to pick" else
                      (replace(rows, validation=None, validation_k=None, why_untuned=why),
                       constants))
    fitted = model_lab._fit_picked("logit", training, told)
    assert fitted.pick == model_lab._Pick({}, None, 0, (), why_not=why)
    assert fitted.model.predict_proba(rows.inputs)[:, 1].tolist() == _shipped_forecasts(
        rows, constants)


# ── The model fitted with the pick ────────────────────────────────────────────

def test_the_model_is_fitted_with_the_settings_picked_and_no_other_kind_sees_them(
        rows, constants, monkeypatch):
    """On every event, as a month that picks nothing fits its own."""
    before = json.dumps(constants.params)
    keys = [_key(kind, rows, constants) for kind in config.MODEL_KINDS]
    monkeypatch.setattr(model_lab, "_tune", lambda *given: model_lab._Pick(
        {"C": 0.02}, 0.4, 7, (), other={"C": 0.02}, rule="best", worth=5.0))
    fitted = model_lab._fit_picked("logit", rows, constants)
    assert fitted.pick.settings == {"C": 0.02}
    by_hand = replace(constants, params={
        **constants.params, "logit": {**constants.params["logit"], "C": 0.02}})
    told = fitted.model.predict_proba(rows.inputs)[:, 1].tolist()
    assert told == _shipped_forecasts(rows, by_hand) != _shipped_forecasts(rows, constants)
    # The two scripts that test training call _fit, and get the same model
    model, warned = model_lab._fit("logit", rows, constants)
    assert model.predict_proba(rows.inputs)[:, 1].tolist() == told and warned == fitted.warned
    # Another pick is no reason to train a month again: it changes no key
    assert json.dumps(constants.params) == before
    assert [_key(kind, rows, constants) for kind in config.MODEL_KINDS] == keys


def test_the_warnings_of_every_fit_are_counted(rows, constants, monkeypatch):
    """Two candidates, one model for each of the five parts, and the month's own."""
    real = model_lab._own_model

    def fitted(*given):
        """Fit a model, with a warning from the library."""
        warnings.warn("did not converge", stacklevel=1)
        return real(*given)

    monkeypatch.setattr(model_lab, "_own_model", fitted)
    assert model_lab._fit_picked("logit", rows, constants).warned == 2 + 5 + 1


# ── When a later run picks again ──────────────────────────────────────────────

def _key(kind: str, training: model_lab._TrainingSet, constants: model_lab._Constants) -> str:
    """One kind's key for these rows."""
    return model_lab._model_key(kind, "2026-08", training, constants, {"python": "3"})


def test_another_grid_or_the_same_in_another_order_gives_another_key(rows, constants):
    """The order decides between two candidates that tie."""
    keys = {_key("xgboost", rows, replace(constants, tuning_grids={**_TWO_EACH, "xgboost": grid}))
            for grid in ({"max_depth": [1, 3], "n_estimators": [2, 4]},
                         {"n_estimators": [2, 4], "max_depth": [1, 3]},
                         {"max_depth": [3, 1], "n_estimators": [2, 4]},
                         {"max_depth": [1, 3], "n_estimators": [2, 5]},
                         {"max_depth": [1, 3]})}
    assert len(keys) == 5


@pytest.mark.parametrize(("name", "value"), [
    ("validation_share", 0.2), ("min_validation_events", 7), ("tuning_folds", 4),
    ("tuning_rule", "one_standard_error"), ("the code that picks", "tuning-2")])
def test_what_decides_a_pick_counts_only_for_a_kind_that_picks(rows, constants, monkeypatch, name,
                                                               value):
    """A kind with an empty grid keeps its key, so it is not trained again for nothing."""
    before = replace(constants, tuning_grids={**_TWO_EACH, "random_forest": {}})
    keys = {kind: _key(kind, rows, before) for kind in config.MODEL_KINDS}
    after = before
    if name == "the code that picks":
        monkeypatch.setattr(model_lab, "_TUNING_VERSION", value)
    else:
        after = replace(before, **{name: value})
    assert [kind for kind in config.MODEL_KINDS if _key(kind, rows, after) != keys[kind]] == [
        "logit", "xgboost", "neural_network"]


def test_a_later_run_picks_nothing_again(base_db, run, folder, monkeypatch):
    """Every month and final model is reused with its pick."""
    monkeypatch.setattr(model_lab, "_fit_picked", lambda *given: pytest.fail("picked again"))
    read = []
    monkeypatch.setattr(model_lab, "_load_month_model", lambda *given: read.append(given))
    again = _train_again(base_db, folder)
    assert not any(again.months_trained.values()) and again.finals_trained == ()
    assert not again.not_trained and not read
    assert again.picked == run.picked
    assert _stored(again.predictions_file) == _stored(run.predictions_file)


def test_picks_are_read_from_the_months_files_when_the_forecasts_file_is_gone(base_db, run, folder):
    for name in (config.MODEL_PREDICTIONS_FILENAME, config.MODEL_PREDICTIONS_CHECKSUM_FILENAME):
        (folder / name).unlink()
    again = _train_again(base_db, folder)
    assert not any(again.months_trained.values()) and not again.not_trained
    assert again.picked == run.picked
    assert _stored(again.predictions_file) == _stored(run.predictions_file)


def test_a_month_trained_again_replaces_its_pick(base_db, run, folder):
    """Its model file is gone, so it is trained again under the same key."""
    gone, = (folder / config.MODEL_WALK_FORWARD_DIRNAME).glob("logit-2026-10-*")
    gone.unlink()
    path = folder / config.MODEL_PREDICTIONS_FILENAME
    _change(path, """UPDATE month_picks SET picked = '{"settings": {"C": 9.0}}' """
                  "WHERE kind = 'logit' AND month = '2026-10'")
    again = _train_again(base_db, folder)
    assert not again.not_trained
    assert {kind: months for kind, months in again.months_trained.items() if months} == {
        "logit": (date(2026, 10, 1),)}
    assert _stored(path) == _stored(run.predictions_file) and again.picked == run.picked


def test_a_forecasts_file_without_picks_is_carried_on_with_and_gains_them(base_db, run, folder):
    """As one an earlier version of this program wrote, with no table of single contracts either."""
    path = folder / config.MODEL_PREDICTIONS_FILENAME
    _change(path, *(f"DROP TABLE {table}" for table in (
        "month_picks", "leg_forecasts", "tested_contracts", "contract_test_rows",
        "contract_forecasts")))
    kinds = tuple(kind for kind, *_ in run.final_models)
    told = model_lab.run_from_file(path, kinds, settle_dropped=run.settle_dropped,
                                   changes=run.changes)
    assert told.picked == {} and told.history == run.history
    again = _train_again(base_db, folder)
    # Carried on with: no month's forecasts were made again, and no final model was trained again
    assert not any(again.rows_scored.values()) and again.finals_trained == ()
    assert again.picked == run.picked and _stored(path) == _stored(run.predictions_file)


# ── What is kept of a pick ────────────────────────────────────────────────────

def test_a_run_hands_over_every_pick_as_its_files_hold_it(run):
    """In the forecasts file, in each model's own file in plain values, and with the run itself."""
    stored = _stored(run.predictions_file)
    assert list(run.picked) == list(config.MODEL_KINDS)
    files = {(kind, f"{month:%Y-%m}"): file
             for kind in config.MODEL_KINDS for month in run.tested_months
             for file in (run.out_dir / config.MODEL_WALK_FORWARD_DIRNAME).glob(
                 f"{kind}-{month:%Y-%m}-*")}
    files |= {(kind, "final"): run.out_dir / file for kind, file, *_ in run.final_models}
    assert len(files) == len(stored) == 4 * 3
    for kind, picks in run.picked.items():
        assert [month for month, _ in picks] == [*run.tested_months, "final"]
        for month, pick in picks:
            label = month if month == "final" else f"{month:%Y-%m}"
            key, picked = stored[kind, label]
            held = joblib.load(files[kind, label])
            assert held["key"] == key and held["picked"] == asdict(pick)
            assert json.loads(json.dumps(held["picked"], allow_nan=False)) == picked
            if kind == "random_forest":
                assert pick == model_lab._Pick({}, None, 0, (), why_not=_NOTHING_TO_PICK)
                continue
            grid = model_lab._candidates(kind, model_lab._constants_now())
            assert [settings for settings, *_ in pick.tried] == grid and pick.settings in grid
            assert pick.score == min(score for _, score, *_ in pick.tried)
            assert pick.rule == "best" and pick.other in grid and pick.why_not is None
            assert pick.near in range(len(grid)) and 1 <= pick.worth <= pick.events
            assert pick.events >= config.MODEL_MIN_VALIDATION_EVENTS


def test_the_picks_read_back_from_the_forecasts_file_have_the_same_shape(run):
    """The rerun of changed models compares the two strictly, a list against a tuple included."""
    kinds = tuple(kind for kind, *_ in run.final_models)
    told = model_lab.run_from_file(run.predictions_file, kinds, settle_dropped=run.settle_dropped,
                                   changes=run.changes)
    assert new_models.first_difference(run.picked, told.picked, "picked") is None


def test_the_log_says_what_was_picked_and_what_else_could_have_been():
    pick = model_lab._Pick(
        {"n_estimators": 25, "max_depth": 2, "min_child_weight": 1}, 0.43119, 41, ((),) * 24,
        near=18, other={"n_estimators": 5, "max_depth": 1, "min_child_weight": 1_500},
        rule="best", worth=22.3)
    told = ("picked n_estimators=25, max_depth=2, min_child_weight=1 (log loss 0.4312 on 41 "
            "held-back events, worth 22 equal ones; 24 tried, 18 others not told apart from it; "
            "the cautious rule would take n_estimators=5, max_depth=1, min_child_weight=1500)")
    assert model_lab._pick_text(pick) == told
    # By the other rule the others are told apart from the best, which need not be the one picked
    assert model_lab._pick_text(replace(pick, rule="one_standard_error", near=1)) == told.replace(
        "18 others not told apart from it; the cautious rule",
        "1 other not told apart from the best; the lowest score")


def test_the_log_names_each_months_pick_and_each_final_models(run):
    lines = (run.out_dir.parent / "lab.log").read_text(encoding="utf-8").splitlines()
    for kind, picks in run.picked.items():
        for month, pick in picks:
            label = "final model" if month == "final" else f"{month:%Y-%m}"
            told = f"Model training: {config.MODEL_NAMES[kind]} {label} {model_lab._pick_text(pick)}"
            assert sum(line.endswith(told) for line in lines) == 1, told
    assert sum(f"kept its shipped settings: {_NOTHING_TO_PICK}" in line for line in lines) == 3


# ── A model that reads no column ──────────────────────────────────────────────

def test_a_model_whose_settings_split_nothing_is_the_price_and_one_number(run, rows):
    """It reads no column, so the run lists no column for it, and the results are still whole."""
    for month, pick in run.picked["xgboost"]:
        assert pick.settings == {"min_child_weight": 1_500}, month
    file, = (file for kind, file, *_ in run.final_models if kind == "xgboost")
    model = joblib.load(run.out_dir / file)["model"]
    inputs = np.random.default_rng(1).uniform(0.05, 0.6, (300, len(model.columns)))
    price = model.price_odds(inputs)
    assert np.ptp(price) > 0.5
    assert np.ptp(model.own_odds(inputs, price) - price) < 1e-5
    assert np.ptp(np.log(1 / model.predict_proba(inputs)[:, 0] - 1) - price) < 1e-5
    # No column has a weight in it, and the run's own list has no entry for the kind
    constants = model_lab._constants_now()
    alone = model_lab._fit("xgboost", rows, constants)[0]
    shares = model_lab._shares("xgboost", alone, rows, constants)
    assert len(shares) == len(rows.plan.columns)
    assert model_lab._importance(shares, constants) == ()
    assert set(run.importance) == {"logit", "random_forest", "neural_network"}
    # The backtest takes such a run
    saved = replace(config.live_settings(), tier_floors=False, spread_band=(0.0, 1.0),
                    size_cap=0.2)
    results = backtester._model_results(
        run, saved=backtester._saved_rule(saved, date(2026, 12, 17), 0.2), entries=[],
        saved_entries=[], start_date=run.tested_months[0], initial_balance=1_000.0, run_k=0.75,
        series_categories=None, live=saved)
    assert backtester.model_results_problems(results) == []
    assert "xgboost" in {kind for kind, *_ in results.final_models}
    assert "xgboost" not in results.importance
