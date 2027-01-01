"""
File: test_model_wrappers.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Tests the parts of a trained model that scikit-learn and XGBoost do not
    have (kalshi_betting/model_wrappers.py): the last step, which moves a
    forecast away from Kalshi's own price only as far as past events support,
    the neural network that stops learning on whole events, and the step that
    turns the pair database's columns into ones that are easier to learn from.
    And the parts a single-contract model has of its own: that step for one
    contract's columns, the last step that starts from the contract's price,
    and the wrapper that asks the model about both of a pair's contracts.

Dependencies:
    kalshi_betting's config, event_types and pair_features (the names of the
    pair database's columns), model_live (its check of a model file's
    columns), model_wrappers, numpy and scipy (a second way to find the same
    lowest point).

Notes:
    Nothing is read from disk.
"""
import numpy as np
import pytest
from scipy import optimize
from sklearn.pipeline import Pipeline

from kalshi_betting import config, event_types, model_live, model_wrappers, pair_features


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


@pytest.mark.parametrize("events, hours, changes, kept", [
    (1, 300, {}, 0), (40, 30, {"look_every": 1_000}, 6), (40, 30, {"held_share": 0}, 0)])
def test_with_no_look_to_stop_on_it_learns_for_every_pass(events, hours, changes, kept):
    """One event cannot be kept back from itself, a few steps can end before the first look, and
    a share of 0 keeps no event back."""
    rows = _hours(events=events, hours=hours)
    network = _network(most_passes=3, **changes).fit(*rows)
    per_pass = -(-(events - kept) * hours // 200)
    assert network.held_events_ == kept
    assert network.steps_ == network.best_step_ == 3 * per_pass
    assert np.isfinite(network.predict_proba(rows[0])).all()


def test_a_fixed_penalty_is_used_as_it_is():
    """Not divided by the events learned from, as the one that counts them is."""
    network = _network(alpha=0.001, most_passes=1).fit(*_hours())
    assert network.network_.alpha == 0.001 and network.learned_events_ == 34


def test_two_events_kept_back_have_the_same_say_whatever_their_hours():
    """With 2,000 hours and 20, one vote each, they stop it where they do with 20 hours each."""
    def stopped(hours_of_one: int, votes: bool) -> model_wrappers.EventStopNetwork:
        """Fit it on ten events of 20 hours, one of the two kept back having hours_of_one."""
        network = _network(held_share=0.2, patience=5, most_passes=2_000)
        one, other = np.flatnonzero(network._kept_back(np.arange(10), np.random.default_rng(7)))
        hours = np.full(10, 20)
        hours[one] = hours_of_one
        # A high first column pays. Of the two kept back, one goes a little against that
        # and the other far with it, so what the network learns helps only the other
        value, paid = np.linspace(-2.0, 2.0, 10), np.arange(10) >= 5
        value[one], paid[one], value[other], paid[other] = 0.2, False, 2.5, True
        inputs = np.zeros((10, 3), dtype=np.float32)
        inputs[:, 0] = value
        event = np.repeat(np.arange(10), hours)
        return network.fit(inputs[event], paid[event].astype(np.int8), events=event,
                           votes=1 / hours[event] if votes else None)

    alike, apart, by_hours = stopped(20, True), stopped(2_000, True), stopped(2_000, False)
    assert (apart.steps_, apart.best_step_) == (alike.steps_, alike.best_step_)
    for one, other in zip(apart.network_.coefs_, alike.network_.coefs_, strict=True):
        np.testing.assert_array_equal(one, other)
    # Counted by its hours, the long one would have stopped it at once
    assert by_hours.best_step_ == 5 < alike.best_step_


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
    monkeypatch.setattr(model_wrappers.EventStopNetwork, "VERSION", 3)
    with pytest.raises(model_wrappers.OtherVersionError, match="version 2 of EventStopNetwork"):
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


# ── Inputs that are easier to learn from ──────────────────────────────────────

# The pair database's columns, with three categories and two tags on each contract
_STORED = pair_features.model_input_columns(
    [f"{leg}_{label}" for leg in ("a", "b")
     for label in ("cat_crypto", "cat_politics", "cat_sports", "tag_btc", "tag_eth")])
_MADE = tuple(config.MODEL_RESHAPED_COLUMNS)
_WINDOWS = [suffix for suffix, _ in config.PAIR_FEATURE_WINDOWS]


def _stored(count: int = 1, **values) -> np.ndarray:
    """
    Make up stored rows: A asks 40c and bids 36c, B asks 60c and bids 58c; 10 and 20 days left.

    Args:
        count (int): How many rows.
        **values: Column -> its value in every row, or one value per row, in
            place of the usual one. Any column not named and with no usual
            value is empty; a category or tag is 0.

    Returns:
        np.ndarray: float32 rows in _STORED's order.
    """
    usual = {name: 0.0 for name in _STORED if "_cat_" in name or "_tag_" in name}
    usual |= {"a_yes_ask": 0.40, "a_yes_bid": 0.36, "b_yes_ask": 0.60, "b_yes_bid": 0.58,
              "gate_mid_spread": 0.21, "a_hours_to_deadline": 240.0,
              "b_hours_to_deadline": 480.0, "gap_days": 10.0, "a_quote_age_h": 0.0,
              "b_quote_age_h": 3.0, "a_open_interest": 0.0, "b_open_interest": 99.0,
              **{f"{leg}_volume_{suffix}": 0.0 for leg in ("a", "b") for suffix in _WINDOWS}}
    rows = np.full((count, len(_STORED)), np.nan, dtype=np.float32)
    for name, value in {**usual, **values}.items():
        rows[:, _STORED.index(name)] = value
    return rows


def _step(**settings) -> model_wrappers.ReshapedInputs:
    """An unfitted step for _STORED's columns, with config.py's numbers unless named."""
    return model_wrappers.ReshapedInputs(_STORED, _MADE, **{
        "least_price": config.MODEL_RESHAPE_LEAST_PRICE,
        "least_hours": config.MODEL_RESHAPE_LEAST_HOURS,
        "score_pull": config.MODEL_RESHAPE_SCORE_PULL,
        "score_parts": config.MODEL_RESHAPE_SCORE_PARTS, **settings})


def _made(rows: np.ndarray) -> dict[str, np.ndarray]:
    """What the step turns rows into, by column, having learned from two plain rows."""
    step = _step().fit(_stored(2), np.array([0, 1]), events=np.array([0, 1]))
    out = step.transform(rows)
    assert out.shape == (len(rows), len(_MADE)) and out.dtype == np.float32
    return dict(zip(_MADE, out.T, strict=True))


def _odds(chance: float) -> float:
    """A chance's log-odds."""
    return float(np.log(chance / (1 - chance)))


def test_the_price_columns_are_merged_and_in_log_odds():
    made = {name: float(value[0]) for name, value in _made(_stored()).items()}
    assert made["price_odds"] == pytest.approx(_odds(0.79), abs=1e-5)
    assert made["a_price_odds"] == pytest.approx(_odds(0.38), abs=1e-5)
    assert made["a_no_bid"] == 0.0
    assert made["a_width"] == pytest.approx(0.04, abs=1e-6)
    assert made["b_width"] == pytest.approx(0.02, abs=1e-6)
    # Twice the days: the event not happening twice over
    assert made["gap_over_pace"] == pytest.approx(0.21 - (1 - 0.62 ** 2 - 0.38), abs=1e-6)
    assert made["gap_days"] == 10.0


def test_one_width_is_one_number_whatever_the_price():
    """32-bit prices would give a 3-cent width a slightly different value at each price."""
    asks = np.arange(4, 100) / 100
    assert len(np.unique(asks.astype(np.float32) - (asks - 0.03).astype(np.float32))) > 1
    made = _made(_stored(len(asks), a_yes_ask=asks, a_yes_bid=asks - 0.03, b_yes_ask=asks,
                         b_yes_bid=asks - 0.03, ask_spread_chg_1d=asks,
                         bid_spread_chg_1d=asks - 0.03))
    for name in ("a_width", "b_width", "width_move_1d"):
        assert np.unique(made[name]).tolist() == [np.float32(0.03)]


def test_a_missing_bid_counts_as_a_bid_of_nothing():
    rows = _stored(2, a_yes_ask=[0.04, np.nan], a_yes_bid=np.nan, gate_mid_spread=[0.565, np.nan])
    made = _made(rows)
    assert made["a_no_bid"][0] == 1.0
    assert made["a_width"][0] == pytest.approx(0.04)
    assert made["a_price_odds"][0] == pytest.approx(_odds(0.02), abs=1e-5)
    # With no ask either there is no price at all, which is not a price of $0
    assert all(np.isnan(made[name][1]) for name in
               ("a_no_bid", "a_width", "a_price_odds", "price_odds", "gap_over_pace"))
    # A 1-cent ask with no bid is the lowest price there is
    assert _made(_stored(a_yes_ask=0.01, a_yes_bid=np.nan))["a_price_odds"][0] == pytest.approx(
        _odds(0.005), abs=1e-4)


def test_huge_counts_are_drawn_in():
    made = _made(_stored(a_volume_1m=1e6, b_open_interest=99, b_quote_age_h=3,
                         a_hours_to_deadline=-5, b_hours_to_deadline=235))
    assert made["a_volume_1m_log"][0] == pytest.approx(np.log1p(1e6), abs=1e-4)
    assert made["b_open_interest_log"][0] == pytest.approx(np.log(100), abs=1e-5)
    assert made["b_quote_age_log"][0] == pytest.approx(np.log(4), abs=1e-6)
    assert made["a_quote_age_log"][0] == 0.0
    # A deadline that has passed is no hours away
    assert made["a_hours_left_log"][0] == 0.0
    assert made["b_hours_left_log"][0] == pytest.approx(np.log(236), abs=1e-5)


def test_the_steady_pace_holds_near_the_first_deadline():
    # One hour left and 10 days more: contract A counts as having 12 hours
    made = _made(_stored(3, a_hours_to_deadline=[1, 12, -3], b_hours_to_deadline=[241, 252, 237]))
    pace = 1 - 0.62 ** ((12 + 240) / 12) - 0.38
    np.testing.assert_allclose(made["gap_over_pace"], 0.21 - pace, atol=1e-6)


def test_trading_is_set_against_what_is_usual():
    made = _made(_stored(2, b_volume_1w=[700, 0], b_volume_1d=[299, 0], b_open_interest=[99, 99]))
    assert made["b_turnover"][0] == pytest.approx(np.log(701) - np.log(100), abs=1e-5)
    assert made["b_pickup"][0] == pytest.approx(np.log(300) - np.log(101), abs=1e-5)
    assert made["b_turnover"][1] == pytest.approx(-np.log(100), abs=1e-5)
    assert made["b_pickup"][1] == 0.0


def test_the_percent_differences_are_handed_on_as_they_are():
    names = [*(f"volume_{size}diff_pct_{suffix}" for size in ("", "abs_")
               for suffix in config.PAIR_VOLUME_DIFF_WINDOWS),
             "open_interest_diff_pct", "open_interest_abs_diff_pct"]
    assert len(names) == 8
    given = {name: [-200.0 + 7.25 * place, np.nan] for place, name in enumerate(names)}
    made = _made(_stored(2, **given))
    for name in names:
        np.testing.assert_allclose(made[name], given[name], atol=1e-4)


def test_moves_are_in_log_odds_and_the_longest_stands_in_for_the_month():
    moved = {"a_mid_chg": 0.08, "b_mid_chg": -0.01, "ask_spread_chg": -0.10,
             "bid_spread_chg": -0.08}
    made = {name: float(value[0]) for name, value in _made(_stored(
        **{f"{name}_{suffix}": value for name, value in moved.items() for suffix in ("1h", "1w")},
        )).items()}
    # A went from 30c to 38c and B from 60c to 59c, so the gap from 30c to 21c
    assert made["a_price_move_1w"] == pytest.approx(_odds(0.38) - _odds(0.30), abs=1e-5)
    assert made["price_move_1w"] == pytest.approx(_odds(0.79) - _odds(0.70), abs=1e-5)
    assert made["width_move_1w"] == pytest.approx(-0.02, abs=1e-6)
    assert np.isnan(made["a_price_move_1d"]) and np.isnan(made["price_move_1d"])
    for name in ("a_price_move", "price_move", "width_move"):
        assert made[f"{name}_longest"] == made[f"{name}_1w"]
    assert made["longest_hours_log"] == pytest.approx(np.log(169), abs=1e-5)
    # Nothing to compare with yet
    fresh = _made(_stored())
    assert np.isnan(fresh["price_move_longest"][0]) and fresh["longest_hours_log"][0] == 0.0


def test_a_move_is_worked_out_when_nobody_bid_at_one_end():
    # A asked 10c a day ago and nobody is taken to have bid then, so its mid was 5c. The
    # first asks 4c now with no bid now; the second bids now
    made = _made(_stored(2, a_yes_ask=[0.04, 0.40], a_yes_bid=[np.nan, 0.36], b_mid_chg_1d=0.0,
                         ask_spread_chg_1d=[0.06, -0.30]))
    np.testing.assert_allclose(made["a_price_move_1d"], [
        _odds(0.02) - _odds(0.05), _odds(0.38) - _odds(0.05)], atol=1e-4)
    np.testing.assert_allclose(made["price_move_1d"], [
        _odds(1 - 0.57) - _odds(1 - 0.54), _odds(1 - 0.21) - _odds(1 - 0.54)], atol=1e-4)
    # How far the widths moved is not known
    assert np.isnan(made["width_move_1d"]).all()


def test_nothing_moves_when_no_price_did_and_nobody_bids():
    """A quiet market with no bid for A shows no move, and none at all over a single hour."""
    still = {f"{name}_{suffix}": 0.0 for name in ("b_mid_chg", "ask_spread_chg")
             for suffix in ("1h", "1d")}
    made = _made(_stored(a_yes_ask=0.05, a_yes_bid=np.nan, b_yes_ask=0.20, b_yes_bid=0.18, **still))
    for name in ("a_price_move", "price_move"):
        assert made[f"{name}_1d"] == made[f"{name}_longest"] == 0.0
        assert np.isnan(made[f"{name}_1h"])
    assert made["longest_hours_log"] == pytest.approx(np.log1p(24))
    # With a bid now, one hour's move is worked out too
    made = _made(_stored(a_yes_ask=0.05, a_yes_bid=0.03, b_yes_ask=0.20, b_yes_bid=0.18, **still))
    assert made["a_price_move_1h"] == pytest.approx(_odds(0.04) - _odds(0.025), abs=1e-4)


def _judged(seed: int = 5, events: int = 60) -> tuple[np.ndarray, ...]:
    """Rows of three categories and two tags, their results, events and votes."""
    rng = np.random.default_rng(seed)
    event = np.repeat(np.arange(events), 4)
    label = rng.integers(0, 4, events)[event]
    # The fourth kind of event has no category; the first two have a tag, the first both
    rows = _stored(len(event), gate_mid_spread=rng.uniform(0.1, 0.5, len(event)), **{
        f"{leg}_{name}": label == place for leg in ("a", "b") for place, name in enumerate(
            ("cat_crypto", "cat_politics", "cat_sports"))})
    for leg in ("a", "b"):
        rows[:, _STORED.index(f"{leg}_tag_btc")] = label <= 1
        rows[:, _STORED.index(f"{leg}_tag_eth")] = label == 0
    paid = (rng.random(events) < 0.7)[event].astype(np.int8)
    return rows, paid, event, rng.uniform(0.1, 1.0, len(event))


def _score(rows, paid, event, votes, name: str, pull: float) -> float:
    """A label's score written out event by event."""
    missed = paid - (1.0 - rows[:, _STORED.index("gate_mid_spread")].astype(float))

    def each(of: np.ndarray) -> list[float]:
        return [np.average(missed[of & (event == one)], weights=votes[of & (event == one)])
                for one in np.unique(event[of])]
    own = each(rows[:, _STORED.index(f"a_{name}")] > 0.5)
    whole = np.mean(each(np.ones(len(rows), dtype=bool)))
    return 0.0 if not own else (sum(own) + pull * whole) / (len(own) + pull) - whole


def test_a_category_is_scored_by_how_its_events_beat_their_price():
    rows, paid, event, votes = _judged()
    step = _step().fit(rows, paid, events=event, votes=votes)
    made = dict(zip(_MADE, step.transform(rows).T, strict=True))
    told = {name: _score(rows, paid, event, votes, name, 20)
            for name in ("cat_crypto", "cat_politics", "cat_sports", "tag_btc", "tag_eth")}
    # The crypto events are the ones tagged eth
    assert len(set(told.values())) == 4 and told["cat_crypto"] == told["tag_eth"]
    on = {name: rows[:, _STORED.index(f"a_{name}")] > 0.5 for name in told}
    wanted = sum(on[name] * told[name] for name in ("cat_crypto", "cat_politics", "cat_sports"))
    np.testing.assert_allclose(made["category_score"], wanted, atol=1e-6)
    tags = on["tag_btc"].astype(int) + on["tag_eth"]
    np.testing.assert_allclose(made["tag_score"], (
        on["tag_btc"] * told["tag_btc"] + on["tag_eth"] * told["tag_eth"])
        / np.maximum(tags, 1), atol=1e-6)
    # A pair with no known category or tag is an ordinary one
    none = ~(on["cat_crypto"] | on["cat_politics"] | on["cat_sports"])
    assert none.any() and not made["category_score"][none].any()
    assert not made["tag_score"][none].any()


def test_a_row_is_never_scored_by_its_own_events_result():
    rows, paid, event, votes = _judged()
    given = {"events": event, "votes": votes}
    before = _step().fit_transform(rows, paid, **given)
    scores = [_MADE.index("category_score"), _MADE.index("tag_score")]
    for one in (0, 7, 33):
        turned = np.where(event == one, 1 - paid, paid)
        after = _step().fit_transform(rows, turned, **given)
        np.testing.assert_array_equal(after[event == one], before[event == one])
        assert (after[event != one][:, scores] != before[event != one][:, scores]).any()
    # Every other column reads no result, so it is the same however it is asked for
    later = _step().fit(rows, paid, **given).transform(rows)
    rest = [place for place in range(len(_MADE)) if place not in scores]
    np.testing.assert_array_equal(before[:, rest], later[:, rest])
    assert (before[:, scores] != later[:, scores]).any()


def test_hours_of_one_event_count_as_one_and_other_numbers_change_nothing():
    rows, paid, event, votes = _judged()
    step = _step().fit(rows, paid, events=event, votes=votes)
    many = np.concatenate([np.arange(len(rows)), np.repeat(np.flatnonzero(event == 3), 50)])
    again = _step().fit(rows[many], paid[many], events=event[many], votes=votes[many])
    np.testing.assert_allclose(step.transform(rows), again.transform(rows), atol=1e-6)
    renamed = np.random.default_rng(1).permutation(1_000)[event]
    np.testing.assert_array_equal(
        _step().fit_transform(rows, paid, events=event, votes=votes),
        _step().fit_transform(rows, paid, events=renamed, votes=votes))


def test_a_row_with_no_gap_scores_nothing_and_one_event_has_no_other_to_learn_from():
    rows, paid, event, votes = _judged()
    empty = rows.copy()
    empty[event == 2, _STORED.index("gate_mid_spread")] = np.nan
    kept = event != 2
    np.testing.assert_allclose(
        _step().fit(empty, paid, events=event, votes=votes).transform(rows),
        _step().fit(rows[kept], paid[kept], events=event[kept], votes=votes[kept])
        .transform(rows), atol=1e-6)
    alone = _step().fit_transform(rows[:4], paid[:4], events=event[:4], votes=votes[:4])
    assert not alone[:, _MADE.index("category_score")].any()


def test_the_step_refuses_what_it_cannot_read():
    rows = _stored(2)
    with pytest.raises(ValueError, match="was not told the events"):
        _step().fit(rows, np.array([0, 1]))
    short = model_wrappers.ReshapedInputs(_STORED[1:], _MADE)
    with pytest.raises(ValueError, match="needs the column a_yes_ask"):
        short.fit(rows[:, 1:], np.array([0, 1]), events=np.array([0, 1]))
    fitted = _step().fit(rows, np.array([0, 1]), events=np.array([0, 1]))
    assert fitted.n_features_in_ == len(_STORED) and fitted.problem_with(_STORED) is None
    assert "was built on other columns" in fitted.problem_with(_STORED[::-1])


def test_every_stored_column_is_read_or_left_out_on_purpose():
    """A new column of the pair database must be added here or to the step."""
    left_out = {
        # Worked out from the prices kept: A's price, the gap and both widths
        "a_no_ask", "b_no_ask", "ask_spread", "bid_spread", "mid_spread", "cost", "fee",
        "break_even", "a_width", "b_width", *(f"mid_spread_chg_{suffix}" for suffix in _WINDOWS),
        # The same in every row a model learns from
        "buyable", "ladder",
        # Handed on as stored (the next test)
        *pair_features.KEPT_AS_STORED_COLUMNS}
    labels = {name for name in _STORED if "_cat_" in name or "_tag_" in name}
    rows, needed = _stored(2), set()
    for name in set(_STORED) - labels:
        columns = [other for other in _STORED if other != name]
        try:
            model_wrappers.ReshapedInputs(columns, _MADE).fit(
                np.delete(rows, _STORED.index(name), axis=1), np.array([0, 1]),
                events=np.array([0, 1]))
        except ValueError as exc:
            assert f"needs the column {name}" in str(exc)
            needed.add(name)
    assert needed == set(_STORED) - labels - left_out


def test_a_stored_column_among_the_names_is_handed_on_as_it_is():
    names = (*_MADE, "net_buying_diff_1w", "type_ipo", "gap_over_neighbour_pace")
    step = model_wrappers.ReshapedInputs(_STORED, names).fit(
        _stored(2), np.array([0, 1]), events=np.array([0, 1]))
    rows = _stored(3, net_buying_diff_1w=[-1.5, np.nan, 0.25], type_ipo=[1, 0, 1],
                   gap_over_neighbour_pace=[0.02, -0.03, np.nan])
    made = step.transform(rows)
    assert made.shape == (3, len(_MADE) + 3)
    np.testing.assert_allclose(made[:, -3:], [[-1.5, 1, 0.02], [np.nan, 0, -0.03],
                                              [0.25, 1, np.nan]], atol=1e-6)
    # The ones it makes are what they are without the others
    alone = _step().fit(_stored(2), np.array([0, 1]), events=np.array([0, 1])).transform(rows)
    np.testing.assert_array_equal(made[:, :-3], alone)
    # A name that is neither made nor stored is refused
    with pytest.raises(ValueError, match="needs the column not_a_column"):
        model_wrappers.ReshapedInputs(_STORED, (*_MADE, "not_a_column")).fit(
            _stored(2), np.array([0, 1]), events=np.array([0, 1]))


# ── One contract's inputs ─────────────────────────────────────────────────────

# One contract's stored columns: a pair's own with "own_" in place of "a_", then what
# the event is about and the same categories and tags as above
_OWN = (*(f"own_{name.removeprefix('a_')}" for name in pair_features.SNAPSHOT_COLUMNS
          if name.startswith("a_")), *event_types.EVENT_TYPE_COLUMNS,
        "own_cat_crypto", "own_cat_politics", "own_cat_sports", "own_tag_btc", "own_tag_eth")
_OWN_KEPT = tuple(f"own_{name}" for name in pair_features.CONTRACT_KEPT_AS_STORED_COLUMNS)
# What a single-contract model reads: the columns made, then the ones kept as stored
_OWN_MADE = (*config.MODEL_CONTRACT_RESHAPED_COLUMNS, *_OWN_KEPT, *event_types.EVENT_TYPE_COLUMNS)


def _pair_name(own: str, leg: str) -> str:
    """The pair's column that holds, for contract "a" or "b", what one of _OWN does."""
    return f"{leg}_{own.removeprefix('own_')}" if own.startswith("own_") else own


def _contract_a(rows: np.ndarray) -> np.ndarray:
    """The columns of the pairs' contract A, in _OWN's order."""
    return rows[:, [_STORED.index(_pair_name(own, "a")) for own in _OWN]]


def _contract_step(columns=_OWN) -> model_wrappers.ContractInputs:
    """An unfitted step for one contract's columns, with config.py's numbers."""
    return model_wrappers.ContractInputs(
        columns, _OWN_MADE, least_price=config.MODEL_RESHAPE_LEAST_PRICE,
        score_pull=config.MODEL_RESHAPE_SCORE_PULL, score_parts=config.MODEL_RESHAPE_SCORE_PARTS)


def _made_for_a(rows: np.ndarray) -> dict[str, np.ndarray]:
    """What the step turns contract A of the pairs into, by column."""
    step = _contract_step().fit(_contract_a(_stored(2)), np.array([0, 1]), events=np.array([0, 1]))
    return dict(zip(_OWN_MADE, step.transform(_contract_a(rows)).T, strict=True))


def _quoted(count: int = 300, seed: int = 8) -> np.ndarray:
    """Make up pairs with a bid for both contracts, a fifth of whose moves are not known."""
    rng = np.random.default_rng(seed)
    given = {name: rng.normal(size=count) for name in pair_features.KEPT_AS_STORED_COLUMNS}
    given |= {f"{name}_{suffix}": 0.0 for name in ("ask_spread_chg", "bid_spread_chg")
              for suffix in _WINDOWS}
    for leg in ("a", "b"):
        bid = rng.integers(1, 95, count) / 100
        # Kalshi's NO ask is 1 less the YES bid
        given |= {f"{leg}_yes_bid": bid, f"{leg}_no_ask": 1 - bid,
                  f"{leg}_yes_ask": bid + rng.integers(1, 5, count) / 100,
                  f"{leg}_hours_to_deadline": rng.uniform(-5, 3_000, count),
                  f"{leg}_quote_age_h": rng.uniform(0, 30, count),
                  f"{leg}_open_interest": rng.integers(0, 90_000, count)}
        for suffix in _WINDOWS:
            given[f"{leg}_volume_{suffix}"] = rng.integers(0, 90_000, count)
            given[f"{leg}_mid_chg_{suffix}"] = np.where(
                rng.random(count) < 0.2, np.nan, rng.integers(-9, 10, count) / 200)
    middle = {leg: (given[f"{leg}_yes_ask"] + given[f"{leg}_yes_bid"]) / 2 for leg in ("a", "b")}
    return _stored(count, gate_mid_spread=middle["b"] - middle["a"], **given)


def test_one_contracts_columns_are_what_the_pair_form_makes_of_contract_a():
    rows = _quoted()
    pair, one = _made(rows), _made_for_a(rows)
    alike = ("price_odds", "no_bid", "width", "hours_left_log", "quote_age_log",
             "open_interest_log", *(f"volume_{suffix}_log" for suffix in _WINDOWS))
    for name in alike:
        np.testing.assert_allclose(one[f"own_{name}"], pair[f"a_{name}"], atol=1e-6, err_msg=name)
    known = {(leg, suffix): np.isfinite(rows[:, _STORED.index(f"{leg}_mid_chg_{suffix}")])
             for leg in ("a", "b") for suffix in _WINDOWS}
    for suffix in ("1h", "1d", "1w"):
        own = known["a", suffix]
        assert 0 < own.sum() < len(rows)
        np.testing.assert_allclose(one[f"own_price_move_{suffix}"][own],
                                   pair[f"a_price_move_{suffix}"][own], atol=1e-6)
        # With no move of its own there is no other contract to work it out from
        assert np.isnan(one[f"own_price_move_{suffix}"][~own]).all()
    # The pair form takes the longest window the pair's price is known for, so both contracts'
    both = np.all(list(known.values()), axis=0)
    assert both.sum() > 20
    for own, other in (("own_price_move_longest", "a_price_move_longest"),
                       ("own_longest_hours_log", "longest_hours_log")):
        np.testing.assert_allclose(one[own][both], pair[other][both], atol=1e-6)


def test_a_single_contract_model_reads_44_columns_27_of_them_as_they_are_stored():
    assert pair_features.CONTRACT_KEPT_AS_STORED_COLUMNS == (
        "net_buying_1w", "volatility_1h", "volatility_1d", "volatility_1w", "volatility_1m",
        "volatility_pct_1h_of_1d", "volatility_pct_1h_of_1w", "volatility_pct_1d_of_1w")
    rows = _quoted()
    made = _made_for_a(rows)
    kept = (*_OWN_KEPT, *event_types.EVENT_TYPE_COLUMNS)
    assert (len(made), len(kept)) == (44, 27)
    for name in kept:
        np.testing.assert_allclose(made[name], rows[:, _STORED.index(_pair_name(name, "a"))],
                                   atol=1e-6, err_msg=name)


def test_a_contracts_longest_move_is_over_the_longest_time_it_has_a_price_for():
    made = _made_for_a(_stored(3, a_no_ask=0.64, a_mid_chg_1h=[0.01, 0.01, np.nan],
                               a_mid_chg_1w=[0.08, np.nan, np.nan]))
    # From 30c to 38c in a week, from 37c in an hour, and no price to compare with
    np.testing.assert_allclose(made["own_price_move_longest"], [
        _odds(0.38) - _odds(0.30), _odds(0.38) - _odds(0.37), np.nan], atol=1e-5)
    np.testing.assert_allclose(made["own_longest_hours_log"], np.log1p([168, 1, 0]), atol=1e-6)


def test_a_contract_nobody_bids_for_is_priced_from_its_no_ask():
    """That is $0.99, a bid of 1 cent, as in Kalshi's own chance for a pair. Its width has none."""
    made = _made_for_a(_stored(2, a_yes_ask=[0.05, np.nan], a_yes_bid=np.nan, a_no_ask=0.99))
    assert made["own_price_odds"][0] == pytest.approx(_odds(0.03), abs=1e-5)
    assert made["own_no_bid"][0] == 1.0
    assert made["own_width"][0] == pytest.approx(0.05)
    # With no ask either there is no price at all
    assert all(np.isnan(made[f"own_{name}"][1]) for name in ("price_odds", "no_bid", "width"))


def test_a_contracts_category_is_scored_by_how_its_events_beat_the_contracts_price():
    rows, settled, event, votes = _judged()
    rows[:, _STORED.index("a_no_ask")] = np.random.default_rng(6).uniform(0.4, 0.9, len(rows))
    step = _contract_step().fit(_contract_a(rows), settled, events=event, votes=votes)
    made = dict(zip(_OWN_MADE, step.transform(_contract_a(rows)).T, strict=True))
    # A pair whose own chance is that same price is scored by the same sum
    price = (rows[:, _STORED.index("a_yes_ask")] + 1.0 - rows[:, _STORED.index("a_no_ask")]) / 2
    rows[:, _STORED.index("gate_mid_spread")] = 1.0 - price
    pairs = _step().fit(rows, settled, events=event, votes=votes).transform(rows)
    for name in ("category_score", "tag_score"):
        assert len(np.unique(made[f"own_{name}"])) > 2
        np.testing.assert_allclose(made[f"own_{name}"], pairs[:, _MADE.index(name)], atol=2e-6)


def test_a_contracts_step_asks_for_every_column_it_reads():
    """Without one of them it does not learn, and a model file that lacks it is refused by name."""
    labels = {name for name in _OWN if "_cat_" in name or "_tag_" in name}
    rows, needed = _contract_a(_stored(2)), set()
    for name in set(_OWN) - labels:
        columns = [other for other in _OWN if other != name]
        step = _contract_step(columns)
        problem = step.problem_with(columns)
        try:
            step.fit(np.delete(rows, _OWN.index(name), axis=1), np.array([0, 1]),
                     events=np.array([0, 1]))
            assert problem is None
        except ValueError as exc:
            assert str(exc).endswith(f"needs the column {name}")
            assert problem == f"is incomplete: {exc}"
            needed.add(name)
    # The stored width is worked out again from the two prices
    assert needed == set(_OWN) - labels - {"own_width"}
    assert _contract_step().problem_with(_OWN) is None
    assert "was built on other columns" in _contract_step().problem_with(_OWN[::-1])


# ── A pair's chance from one contract's model ─────────────────────────────────

@pytest.mark.parametrize("chance_a, chance_b, pays", [
    (0.30, 0.50, 0.80),
    # With no chance left for the days between them, the pair is still not taken as certain
    (0.6, 0.5, 0.999), (0.5, 0.5, 0.999), (0.0, 1.0, 0.001)])
def test_a_pair_pays_unless_the_event_comes_between_its_dates(chance_a, chance_b, pays):
    told = model_wrappers.pair_chance(np.array([chance_a, np.nan, chance_a]),
                                      np.array([chance_b, chance_b, np.nan]))
    assert told[0] == pytest.approx(pays) and np.isnan(told[1:]).all()


class _Asked:
    """A stand-in for one contract's model: it keeps what it is asked, and says the YES ask."""

    def __init__(self) -> None:
        self.asked: list[np.ndarray] = []

    def predict_proba(self, inputs: np.ndarray) -> np.ndarray:
        """The chance of NO, then of YES."""
        self.asked.append(inputs)
        chance = inputs[:, _OWN.index("own_yes_ask")].astype(np.float64)
        return np.stack([1 - chance, chance], axis=1)


def _numbered(count: int = 5) -> np.ndarray:
    """Pairs whose every value is another number from 0 to 1."""
    size = count * len(_STORED)
    values = np.random.default_rng(9).permutation(size) / size
    return values.reshape(count, -1).astype(np.float32)


def test_each_contract_is_asked_about_in_its_own_columns():
    rows, contract = _numbered(), _Asked()
    model_wrappers.PairFromContracts(contract, _STORED, _OWN).fit().predict_proba(rows)
    for leg, asked in zip(("a", "b"), contract.asked, strict=True):
        for own, values in zip(_OWN, asked.T, strict=True):
            # What the event is about is one column, the same for both
            name = _pair_name(own, leg)
            np.testing.assert_array_equal(values, rows[:, _STORED.index(name)], err_msg=name)


def test_contracts_that_change_places_change_their_chances_places():
    rows = _numbered()
    wrapper = model_wrappers.PairFromContracts(_Asked(), _STORED, _OWN).fit()
    other = {"a_": "b_", "b_": "a_"}
    turned = rows[:, [_STORED.index(other.get(name[:2], name[:2]) + name[2:]) for name in _STORED]]
    chance_a, chance_b = wrapper.leg_chances(rows)
    assert (chance_a != chance_b).all()
    for told, wanted in zip(wrapper.leg_chances(turned), (chance_b, chance_a), strict=True):
        np.testing.assert_array_equal(told, wanted)


def _untaught(model=None) -> model_wrappers.OwnPriceStart:
    """A single-contract model with no event to be judged on: it says the contract's price."""
    return model_wrappers.OwnPriceStart(model or _Says(0.9, width=len(_OWN)), _OWN,
                                        usual_price=0.30).fit(
        np.zeros((0, len(_OWN)), dtype=np.float32), np.zeros(0))


def _asks_about_both(**changes) -> model_wrappers.PairFromContracts:
    """That model asked about both contracts of a pair, some of it changed."""
    return model_wrappers.PairFromContracts(**{
        "contract_model": _untaught(), "columns": _STORED, "contract_columns": _OWN,
        **changes}).fit()


def test_a_model_that_learned_nothing_gives_the_pair_kalshis_own_chance():
    rows = _quoted()
    told = _asks_about_both().predict_proba(rows)
    gap = rows[:, _STORED.index("gate_mid_spread")].astype(np.float64)
    np.testing.assert_allclose(told[:, 1], np.clip(1 - gap, *config.MODEL_PROBABILITY_BOUNDS),
                               atol=config.PRICE_EPSILON)
    np.testing.assert_allclose(told.sum(axis=1), 1.0)
    # Nobody bids for the first A, so its NO ask is $0.99 and its middle price 3c, as in the
    # stored gap. The second has no price, and gets the usual one
    rows = _stored(2, a_yes_ask=[0.05, np.nan], a_yes_bid=np.nan, a_no_ask=0.99, b_no_ask=0.42)
    np.testing.assert_allclose(_asks_about_both().predict_proba(rows)[:, 1],
                               [1 - (0.59 - 0.03), 1 - (0.59 - 0.30)], atol=config.PRICE_EPSILON)


def test_prices_in_log_odds_keep_the_shape_they_are_given_in():
    told = _untaught().odds_of_price(np.array([[0.4, np.nan], [0.0, 0.5]]))
    np.testing.assert_allclose(told, [[_odds(0.4), _odds(0.30)], [_odds(0.001), 0.0]])


def test_a_live_run_reads_the_wrapper_and_refuses_its_columns_in_another_order():
    wrapper = _asks_about_both()
    model_live._check_estimator("m.joblib", wrapper, _STORED)
    with pytest.raises(model_live.ModelLoadError, match="was built on other columns"):
        model_live._check_estimator("m.joblib", wrapper, (*_STORED[1::-1], *_STORED[2:]))


# The contract's columns with the first two, the YES ask and the YES bid, changed around
_TURNED = (*_OWN[1::-1], *_OWN[2:])


def _asks_elsewhere() -> model_wrappers.OwnPriceStart:
    """A single-contract model whose columns were renamed after it noted where the asks are."""
    model = _untaught()
    model.columns = _TURNED
    return model


@pytest.mark.parametrize(("changes", "words"), [
    (lambda: {"columns": tuple(name for name in _STORED if name != "b_volume_1d")},
     "needs the column b_volume_1d, which the file does not list"),
    (lambda: {"contract_columns": _OWN[:-1]},
     "holds a single-contract model that reads 47 columns, not 46"),
    (lambda: {"contract_columns": _TURNED},
     "holds a single-contract model that was built on other columns"),
    # The last step was built on the right ones and the first was not
    (lambda: {"contract_model": _untaught(Pipeline([("reshape", _contract_step(_TURNED)),
                                                    ("model", _Says(0.9))]))},
     "holds a single-contract model that was built on other columns"),
    (lambda: {"contract_model": _asks_elsewhere(), "contract_columns": _TURNED},
     "holds a single-contract model that looks for own_yes_ask in the column own_yes_bid")],
    ids=["a missing pair column", "another number of columns", "its last step", "its first step",
         "the asks"])
def test_a_wrapper_that_does_not_fit_says_why(changes, words):
    """A live run reads this before it trades, and only the wrapper looks inside itself."""
    wrapper = _asks_about_both(**changes())
    assert words in wrapper.problem_with(wrapper.columns)
