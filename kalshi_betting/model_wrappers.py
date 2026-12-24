"""
File: model_wrappers.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    The parts of a trained model that scikit-learn and XGBoost do not have.
    A model here gives the chance that a time-series pair (YES on the
    contract with the earlier deadline, NO on the later one) pays $1.

    It holds the last step that keeps a model close to Kalshi's own price:
    a forecast moves away from the price only as far as past events say the
    model deserves (fit_last_step, last_step).

Dependencies:
    kalshi_betting's config.py and nothing else of the package, plus numpy.
    model_lab.py (training) and scripts/model_accuracy_test.py import it. A
    saved model file names these functions and classes by this module's
    path, so a live run that loads such a file imports this module too,
    never model_lab.py.

Notes:
    - Log-odds are the natural log of a chance over its opposite: 0 for an
      even chance, about 6.9 for 99.9%. Every chance is first held within
      config.MODEL_PROBABILITY_BOUNDS, so none is infinite.
"""
import numpy as np

from . import config

# How hard the last step's two numbers are pulled towards 0, where a forecast
# is the price itself: 8 x each one squared is added to the misses it is fitted
# on, one miss per event. Fixed, never chosen from the data
LAST_STEP_PULL = 8.0


def log_odds(chance: np.ndarray) -> np.ndarray:
    """
    Turn chances into log-odds, each first held within config.MODEL_PROBABILITY_BOUNDS.

    Args:
        chance (np.ndarray): Chances, 0 to 1.

    Returns:
        np.ndarray: float64 log-odds (NaN where a chance is).
    """
    held = np.clip(np.asarray(chance, dtype=np.float64), *config.MODEL_PROBABILITY_BOUNDS)
    return np.log(held) - np.log1p(-held)


def chance_of(odds: np.ndarray) -> np.ndarray:
    """
    Turn log-odds back into chances.

    Args:
        odds (np.ndarray): Log-odds.

    Returns:
        np.ndarray: float64 chances, 0 to 1.
    """
    return np.exp(-np.logaddexp(0.0, -np.asarray(odds, dtype=np.float64)))


def last_step(price: np.ndarray, own: np.ndarray, level: float, share: float) -> np.ndarray:
    """
    Move a forecast away from the price by part of what the model added to it.

    In log-odds the forecast is price + level + share x (own - price). With
    both numbers 0 it is the price; with a level of 0 and a share of 1 it is
    the model's own.

    Args:
        price (np.ndarray): The log-odds of the month's own k's chance.
        own (np.ndarray): The model's own log-odds.
        level (float): What is added to every forecast.
        share (float): How much of the model's difference is kept, 0 to 1.

    Returns:
        np.ndarray: float64 log-odds.
    """
    return price + level + share * (own - price)


def fit_last_step(price: np.ndarray, own: np.ndarray, paid: np.ndarray, weight: np.ndarray,
                  events: np.ndarray) -> tuple[float, float]:
    """
    Find how far a model's forecasts deserve to move away from the price.

    The two numbers of last_step are the ones that make this smallest: each
    row's log loss (minus the log of the chance its forecast gave what
    happened) times its weight, added up, plus LAST_STEP_PULL x level^2 +
    LAST_STEP_PULL x share^2, with the share held from 0 to 1. The weights
    are first scaled to add up to the number of events, so a hundred hours of
    one event say no more than one, and few events cannot outweigh the pull.
    The rows must be of events the model did not learn from.

    The sum has one lowest point. It is found by Newton's method (stepping to
    the bottom of the curve that fits the sum best at each point); a share
    outside 0 to 1 is then put at that end and the level found again.

    Args:
        price (np.ndarray): float64: each row's log-odds from the month's k.
        own (np.ndarray): float64: each row's log-odds from the model.
        paid (np.ndarray): 1 for a row whose pair paid $1, else 0.
        weight (np.ndarray): float64: how much each row counts, above 0.
        events (np.ndarray): Each row's event group.

    Returns:
        tuple[float, float]: (level, share); (0.0, 0.0), the price itself,
            when there is no row or every row has one outcome.
    """
    paid = np.asarray(paid, dtype=np.float64)
    if not len(paid) or paid.min() == paid.max():
        return 0.0, 0.0
    weight = np.asarray(weight, dtype=np.float64)
    weight = weight * (len(np.unique(events)) / weight.sum())
    # What the level and the share each multiply, a column of ones and the model's difference
    columns = np.stack([np.ones(len(paid)), np.asarray(own, dtype=np.float64) - price])

    def total(found: np.ndarray) -> float:
        """The sum to make smallest, at one (level, share)."""
        odds = price + found @ columns
        return float(weight @ (np.logaddexp(0.0, odds) - paid * odds)
                     + LAST_STEP_PULL * found @ found)

    def lowest(found: np.ndarray, free: list[int]) -> np.ndarray:
        """The (level, share) with the smallest sum, moving only the numbers listed."""
        for _ in range(100):
            chance = chance_of(price + found @ columns)
            slope = columns[free] @ (weight * (chance - paid)) + 2 * LAST_STEP_PULL * found[free]
            bend = ((columns[free] * (weight * chance * (1.0 - chance))) @ columns[free].T
                    + 2 * LAST_STEP_PULL * np.eye(len(free)))
            step, size, here = np.zeros(2), 1.0, total(found)
            step[free] = np.linalg.solve(bend, slope)
            # A full step can pass the bottom; halve it until the sum does not grow
            while total(found - size * step) > here and size > 1e-9:
                size /= 2
            found = found - size * step
            if np.abs(size * step).max() < 1e-12:
                break
        return found

    level, share = lowest(np.zeros(2), [0, 1])
    if not 0.0 <= share <= 1.0:
        level, share = lowest(np.array([0.0, min(max(share, 0.0), 1.0)]), [0])
    return float(level), float(share)
