"""
File: test_model_wrappers.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Tests the parts of a trained model that scikit-learn and XGBoost do not
    have (kalshi_betting/model_wrappers.py): the last step, which moves a
    forecast away from Kalshi's own price only as far as past events support.

Dependencies:
    kalshi_betting's config and model_wrappers, numpy and scipy (a second
    way to find the same lowest point).

Notes:
    Nothing is trained and nothing is read from disk.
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
