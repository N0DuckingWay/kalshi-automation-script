"""
File: test_model_wrappers.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Tests the parts of a trained model that scikit-learn and XGBoost do not
    have (kalshi_betting/model_wrappers.py): the last step, which moves a
    forecast away from Kalshi's own price only as far as past events support,
    and the neural network that stops learning on whole events.

Dependencies:
    kalshi_betting's config and model_wrappers, numpy and scipy (a second
    way to find the same lowest point).

Notes:
    Nothing is read from disk.
"""
import numpy as np
import pytest
from scipy import optimize

from kalshi_betting import config, model_wrappers


def _made_up(seed: int = 3, events: int = 40, hours: int = 6, skill: float = 1.0
             ) -> tuple[np.ndarray, ...]:
    """
    Make up some past hours: a price, a model that knows something more, and what happened.

    Args:
        seed (int): The random seed.
        events (int): How many events.
        hours (int): How many hours each has.
        skill (float): How much of what the model says is true.

    Returns:
        tuple[np.ndarray, ...]: price, own, paid, weight and events, as
            fit_last_step takes them.
    """
    rng = np.random.default_rng(seed)
    event = np.repeat(np.arange(events), hours)
    price = rng.normal(0.5, 0.5, events)[event]
    said = rng.normal(0.0, 1.0, events)[event]
    chance = 1 / (1 + np.exp(-(price + skill * said)))
    paid = (rng.random(events)[event] < chance).astype(np.int8)
    return price, price + said, paid, rng.uniform(0.2, 2.0, len(event)), event


def _total(found, price, own, paid, weight, events) -> float:
    """The sum the last step makes smallest, written out as the plan states it."""
    level, share = found
    chance = 1 / (1 + np.exp(-(price + level + share * (own - price))))
    misses = -np.log(np.where(paid == 1, chance, 1 - chance))
    return ((weight * len(set(events.tolist())) / weight.sum() * misses).sum()
            + 8 * level ** 2 + 8 * share ** 2)


def test_log_odds_and_chances_undo_each_other_within_the_bounds():
    chances = np.array([0.0, 0.001, 0.3, 0.5, 0.999, 1.0])
    odds = model_wrappers.log_odds(chances)
    assert odds[3] == 0.0 and np.isfinite(odds).all()
    np.testing.assert_allclose(model_wrappers.chance_of(odds),
                               np.clip(chances, *config.MODEL_PROBABILITY_BOUNDS))
    assert np.isnan(model_wrappers.log_odds(np.array([np.nan])))[0]


def test_the_last_step_is_the_price_at_nothing_and_the_model_at_everything():
    price, own = np.array([0.2, -1.0]), np.array([1.2, -3.0])
    assert model_wrappers.last_step(price, own, 0.0, 0.0).tolist() == price.tolist()
    np.testing.assert_allclose(model_wrappers.last_step(price, own, 0.0, 1.0), own)
    np.testing.assert_allclose(model_wrappers.last_step(price, own, 0.1, 0.5), [0.8, -1.9])


@pytest.mark.parametrize("skill", [1.0, 0.0, -2.0])
def test_the_fit_finds_the_lowest_sum(skill):
    """As another way of looking for it finds, with the share held from 0 to 1."""
    rows = _made_up(skill=skill)
    level, share = model_wrappers.fit_last_step(*rows)
    other = optimize.minimize(_total, np.array([0.0, 0.5]), args=rows, method="L-BFGS-B",
                              bounds=[(None, None), (0.0, 1.0)], options={"ftol": 1e-14,
                                                                          "gtol": 1e-10})
    np.testing.assert_allclose((level, share), other.x, atol=1e-5)
    # A model that is wrong more often than right is left out, never turned around
    assert share > 0.0 if skill > 0 else share == 0.0 or skill == 0


def test_the_share_stops_at_all_of_the_model():
    """A model far too timid would be stretched past itself without the limit."""
    price, own, paid, weight, events = _made_up(events=2_000, hours=1, skill=1.0)
    level, share = model_wrappers.fit_last_step(price, price + (own - price) / 5, paid, weight,
                                                events)
    assert share == 1.0 and np.isfinite(level)


def test_the_fit_counts_events_not_hours():
    """Ten copies of every hour, or weights ten times as large, say nothing more."""
    rows = _made_up()
    once = model_wrappers.fit_last_step(*rows)
    copied = model_wrappers.fit_last_step(*(np.tile(part, 10) for part in rows))
    price, own, paid, weight, events = rows
    heavier = model_wrappers.fit_last_step(price, own, paid, weight * 10, events)
    np.testing.assert_allclose(copied, once, atol=1e-9)
    np.testing.assert_allclose(heavier, once, atol=1e-9)
    # The same hours, each its own event, count for more
    alone = model_wrappers.fit_last_step(price, own, paid, weight, np.arange(len(paid)))
    assert alone[1] > once[1]


@pytest.mark.parametrize("paid", [[], [1, 1, 1], [0, 0, 0]])
def test_with_nothing_to_learn_from_the_forecast_is_the_price(paid):
    rows = len(paid)
    assert model_wrappers.fit_last_step(
        np.zeros(rows), np.ones(rows), np.array(paid), np.ones(rows), np.arange(rows)
    ) == (0.0, 0.0)


# ── The neural network that stops on whole events ─────────────────────────────

_COLUMNS = ("one", "two", "three")


def _hours(seed: int = 5, events: int = 40, hours: int = 30) -> tuple[np.ndarray, ...]:
    """Made-up rows with some empty values: inputs, paid, weight and events; the first column helps."""
    rng = np.random.default_rng(seed)
    event = np.repeat(rng.permutation(events) * 11, hours)
    inputs = rng.normal(size=(len(event), 3)).astype(np.float32)
    inputs[:, 0] += event % 7 - 3
    paid = np.repeat(rng.random(events) < 0.5, hours).astype(np.int8)
    paid = np.where(inputs[:, 0] > 1.5, 1, paid).astype(np.int8)
    inputs[rng.random(inputs.shape) < 0.05] = np.nan
    return inputs, paid, np.repeat(rng.uniform(0.2, 3.0, events), hours), event


def _network(**changes) -> model_wrappers.EventStopNetwork:
    """A small network with the plan's own steps, unless a test names others."""
    return model_wrappers.EventStopNetwork(_COLUMNS, **{
        "hidden_layer_sizes": (8, 4), "look_every": 5, "seed": 7, **changes})


def _spied(monkeypatch, network, rows) -> tuple[list[dict], model_wrappers.EventStopNetwork]:
    """Fit it, keeping what each of its steps was given and the weights after it."""
    steps, real = [], model_wrappers.MLPClassifier.partial_fit

    def step(self, inputs, paid, classes=None, sample_weight=None):
        """Stand in for one step of scikit-learn's own."""
        done = real(self, inputs, paid, classes=classes, sample_weight=sample_weight)
        steps.append({"rows": inputs, "paid": paid, "weight": sample_weight, "alpha": self.alpha,
                      "after": [part.copy() for part in (*self.coefs_, *self.intercepts_)]})
        return done

    monkeypatch.setattr(model_wrappers.MLPClassifier, "partial_fit", step)
    inputs, paid, weight, events = rows
    return steps, network.fit(inputs, paid, weight, events)


def test_the_network_keeps_back_whole_events_and_learns_nothing_from_them(monkeypatch):
    inputs, paid, weight, events = _hours()
    network = _network(most_passes=2)
    steps, _ = _spied(monkeypatch, network, (inputs, paid, weight, events))
    held = network._kept_back(events, np.random.default_rng(7))
    assert len(set(events[held])) == network.held_events_ == 6  # 15% of 40
    assert not set(events[held]) & set(events[~held]) and network.learned_events_ == 34
    # Each pass goes through every row of the others once, 200 at a time
    assert [len(step["rows"]) for step in steps] == [200] * 5 + [20] + [200] * 5 + [20]
    # The weights average 1 over the rows learned from, and the penalty counts their events
    assert np.concatenate([step["weight"] for step in steps[:6]]).mean() == pytest.approx(1.0)
    assert {step["alpha"] for step in steps} == {2_000 / 34}
    # Nothing it holds but its stopping point moves with what the kept-back events say
    fill, scale = network.prepare_[0], network.prepare_[1]
    np.testing.assert_allclose(fill.statistics_, np.nanmedian(inputs[~held], axis=0))
    assert scale.n_samples_seen_ == (~held).sum()


@pytest.mark.parametrize("events, kept", [
    (1, 0), (2, 1), (3, 1), (6, 1), (7, 2), (20, 3), (40, 6), (41, 7), (100, 15)])
def test_the_share_kept_back_is_rounded_up_to_whole_events(events, kept):
    """15% of them, and never the only one."""
    rows = np.repeat(np.arange(events), 3)
    assert _network()._kept_back(rows, np.random.default_rng(7)).sum() == 3 * kept


def test_one_step_is_the_plans_loss(monkeypatch):
    """The batch's weighted average log loss + alpha / (2 x its weight) x the squared weights."""
    inputs, paid, weight, events = _hours(events=8, hours=10)
    seen = []
    real = model_wrappers.MLPClassifier._backprop

    def backprop(self, rows, results, sample_weight, activations, deltas, slopes, levels):
        """Keep the loss scikit-learn works out for the batch, and what it is of."""
        before = [part.copy() for part in self.coefs_]
        told = real(self, rows, results, sample_weight, activations, deltas, slopes, levels)
        chance = activations[-1].ravel().astype(np.float64)
        seen.append((told[0], before, sample_weight, np.asarray(results).ravel(), chance.copy(),
                     self.alpha))
        return told

    monkeypatch.setattr(model_wrappers.MLPClassifier, "_backprop", backprop)
    _network(most_passes=1).fit(inputs, paid, weight, events)
    loss, coefficients, counts, results, chance, alpha = seen[0]
    misses = -np.log(np.where(results == 1, chance, 1 - chance))
    squares = sum((part.astype(np.float64) ** 2).sum() for part in coefficients)
    assert loss == pytest.approx(np.average(misses, weights=counts)
                                 + alpha / (2 * counts.sum()) * squares, rel=1e-4)


def test_it_keeps_the_weights_of_its_best_look(monkeypatch):
    inputs, paid, weight, events = _hours()
    network = _network(patience=3, most_passes=600, penalty=1.0)
    steps, _ = _spied(monkeypatch, network, (inputs, paid, weight, events))
    held = network._kept_back(events, np.random.default_rng(7))
    losses = []
    for place in range(4, len(steps), 5):
        after = steps[place]["after"]
        layers = len(after) // 2
        one = _network()
        one.prepare_, one.network_ = network.prepare_, model_wrappers.MLPClassifier()
        one.network_.__dict__.update(network.network_.__dict__)
        one.network_.coefs_, one.network_.intercepts_ = after[:layers], after[layers:]
        chance = np.clip(one.predict_proba(inputs[held])[:, 1].astype(np.float64),
                         *config.MODEL_PROBABILITY_BOUNDS)
        losses.append(np.average(-np.log(np.where(paid[held] == 1, chance, 1 - chance)),
                                 weights=weight[held]))
    best = int(np.argmin(losses))
    assert network.best_step_ == 5 * (best + 1) and network.steps_ == len(steps)
    assert network.steps_ % 5 == 0 and network.steps_ < 600 * 6
    for kept, then in zip((*network.network_.coefs_, *network.network_.intercepts_),
                          steps[network.best_step_ - 1]["after"], strict=True):
        np.testing.assert_array_equal(kept, then)
    # It stopped at the third look in a row that gained less than 0.0001 on the best before it
    gains = [min(losses[:at], default=np.inf) - loss >= 1e-4 for at, loss in enumerate(losses)]
    assert not any(gains[-3:]) and all(any(gains[at:at + 3]) for at in range(len(gains) - 3))


def test_a_gain_smaller_than_the_least_one_does_not_count():
    """The first look always gains. With 1.0 asked for, none after it does, so it stops there."""
    network = _network(patience=3, most_passes=600, penalty=1.0, least_gain=1.0).fit(*_hours())
    assert network.steps_ == 5 * (1 + 3)
    # A smaller gain is still kept when it is the best so far
    assert network.best_step_ == network.steps_


def test_results_of_the_events_kept_back_move_only_the_stopping_point(monkeypatch):
    inputs, paid, weight, events = _hours()
    held = _network()._kept_back(events, np.random.default_rng(7))
    runs = []
    for told in (paid, np.where(held, 1 - paid, paid)):
        with monkeypatch.context() as patcher:
            runs.append(_spied(patcher, _network(patience=100, most_passes=3),
                               (inputs, told, weight, events))[0])
    assert len(runs[0]) == len(runs[1]) == 18
    for one, other in zip(runs[0][-1]["after"], runs[1][-1]["after"], strict=True):
        np.testing.assert_array_equal(one, other)


def test_the_same_rows_give_the_same_network_whatever_the_events_are_called():
    inputs, paid, weight, events = _hours()
    names = np.random.default_rng(1).permutation(1_000)
    told = [_network(most_passes=5).fit(inputs, paid, weight, called).predict_proba(inputs)
            for called in (events, events, names[events])]
    assert told[0].tolist() == told[1].tolist() == told[2].tolist()
    # Its seed also picks the first weights
    assert _network().fit(inputs, paid, weight, events).network_.random_state == 7
    other = _network(most_passes=5, seed=8).fit(inputs, paid, weight, events)
    assert other.predict_proba(inputs).tolist() != told[0].tolist()


@pytest.mark.parametrize("events, hours, look_every", [(1, 300, 5), (40, 30, 1_000)])
def test_with_no_look_to_stop_on_it_learns_for_every_pass(events, hours, look_every):
    """One event cannot be kept back from itself, and a few steps can end before the first look."""
    rows = _hours(events=events, hours=hours)
    network = _network(look_every=look_every, most_passes=3).fit(*rows)
    per_pass = -(-(len(rows[1]) - (0 if events == 1 else 180)) // 200)
    assert network.held_events_ == (0 if events == 1 else 6)
    assert network.steps_ == network.best_step_ == 3 * per_pass
    assert np.isfinite(network.predict_proba(rows[0])).all()


def test_it_must_be_told_the_events():
    inputs, paid, weight, _ = _hours()
    with pytest.raises(ValueError, match="was not told the events"):
        _network().fit(inputs, paid, weight)


def test_a_saved_network_knows_its_columns_and_its_version(monkeypatch):
    import pickle
    inputs, paid, weight, events = _hours()
    network = _network(most_passes=1).fit(inputs, paid, weight, events)
    assert network.predict(inputs).tolist() == (
        network.predict_proba(inputs)[:, 1] > 0.5).astype(int).tolist()
    saved = pickle.dumps(network)
    again = pickle.loads(saved)
    assert again.columns == _COLUMNS and again.n_features_in_ == 3
    assert again.predict_proba(inputs).tolist() == network.predict_proba(inputs).tolist()
    monkeypatch.setattr(model_wrappers.EventStopNetwork, "VERSION", 2)
    with pytest.raises(model_wrappers.OtherVersionError, match="version 1 of EventStopNetwork"):
        pickle.loads(saved)


# ── The average of the four ───────────────────────────────────────────────────

class _Says:
    """A stand-in model that gives every row one chance, and may refuse a list of columns."""

    def __init__(self, chance: float, width: int = 3, problem: str | None = None) -> None:
        self.chance, self.n_features_in_, self.problem = chance, width, problem

    def predict_proba(self, inputs: np.ndarray) -> np.ndarray:
        """The chance of losing, then of paying."""
        return np.tile([1 - self.chance, self.chance], (len(inputs), 1))

    def problem_with(self, columns) -> str | None:
        """What it was told to say."""
        return self.problem


def _average(**changes) -> model_wrappers.EqualAverage:
    """An average of four stand-ins, some of them changed."""
    models = {"logit": _Says(0.2), "random_forest": _Says(0.4), "xgboost": _Says(0.9),
              "neural_network": _Says(0.7), **changes}
    return model_wrappers.EqualAverage({kind: model for kind, model in models.items()
                                        if model is not None}, _COLUMNS).fit()


def test_the_average_counts_each_model_the_same():
    average = _average()
    told = average.predict_proba(np.zeros((5, 3), dtype=np.float32))
    assert told[:, 1] == pytest.approx([0.55] * 5) and told.sum(axis=1) == pytest.approx([1] * 5)
    assert average.classes_.tolist() == [0, 1] and average.n_features_in_ == 3
    assert average.problem_with(_COLUMNS) is None


def test_one_model_without_a_number_leaves_the_average_without_one():
    told = _average(xgboost=_Says(np.nan)).predict_proba(np.zeros((2, 3), dtype=np.float32))
    assert np.isnan(told[:, 1]).all()


@pytest.mark.parametrize(("changes", "columns", "words"), [
    ({"xgboost": None}, _COLUMNS,
     "averages logit, random_forest, neural_network, not the four kinds of model"),
    ({}, _COLUMNS[::-1], "was built on other columns, or the same ones in another order"),
    ({"xgboost": _Says(0.5, width=2)}, _COLUMNS, "holds a xgboost model that reads 2 columns"),
    ({"logit": _Says(0.5, problem="looks elsewhere")}, _COLUMNS,
     "holds a logit model that looks elsewhere"),
])
def test_an_average_that_does_not_fit_its_file_says_why(changes, columns, words):
    assert words in _average(**changes).problem_with(columns)


def test_an_average_of_nothing_is_refused():
    with pytest.raises(ValueError, match="at least one model"):
        model_wrappers.EqualAverage({}, _COLUMNS).fit()


def test_a_saved_average_of_another_version_is_refused(monkeypatch):
    import pickle
    saved = pickle.dumps(_average())
    assert pickle.loads(saved).columns == _COLUMNS
    monkeypatch.setattr(model_wrappers.EqualAverage, "VERSION", 2)
    with pytest.raises(model_wrappers.OtherVersionError, match="version 1 of EqualAverage"):
        pickle.loads(saved)
