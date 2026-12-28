"""
File: test_input_effects.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Checks what the Models page says each input column does to a model's
    forecast: the sums themselves (kalshi_betting/input_effects.py) against
    answers worked out by hand.

Dependencies:
    kalshi_betting's input_effects, numpy, pandas and scikit-learn.

Notes:
    Offline; no test reads a real model or asks Kalshi anything.
"""
import numpy as np
import pandas as pd
import pytest

from kalshi_betting import input_effects

_NAN = float("nan")


# ── The sums ──────────────────────────────────────────────────────────────────

def _made_rows(count: int = 400) -> np.ndarray:
    """Rows of three columns that move together, a third of the last one's values empty, and one constant."""
    rng = np.random.default_rng(4)
    first = rng.normal(size=count)
    rows = np.column_stack([first, 3 * first + rng.normal(size=count) + 1000.0,
                            rng.normal(size=count) - first, np.full(count, 7.0)])
    rows[::3, 2] = _NAN
    return rows


def test_spreads_and_correlations_leave_empty_values_out():
    rows = _made_rows()
    spreads, correlations = input_effects.spreads_and_correlations(rows)
    frame = pd.DataFrame(rows)
    np.testing.assert_allclose(spreads, frame.std(ddof=0))
    np.testing.assert_allclose(correlations[:3, :3], frame.corr().to_numpy()[:3, :3])
    # A column that never changes goes with nothing, and with itself completely
    assert spreads[3] == 0.0 and list(correlations[3]) == [0.0, 0.0, 0.0, 1.0]


def test_the_two_effects_of_a_straight_line_model_are_the_formula():
    rows = _made_rows()
    rows[:, 2] = np.nan_to_num(rows[:, 2])
    slopes = np.array([0.02, -0.01, 0.03, 0.5])
    spreads, correlations = input_effects.spreads_and_correlations(rows)
    effects = input_effects.average_effects(lambda moved, _: moved @ slopes, rows, spreads,
                                            correlations)
    for column, (alone, together) in enumerate(effects):
        assert alone == pytest.approx(slopes[column] * spreads[column])
        # Another column's change = its correlation with this one x its own standard deviation
        assert together == pytest.approx(sum(
            slopes[other] * correlations[column, other] * spreads[other] for other in range(4)))


def test_an_empty_value_stays_empty_and_is_left_out_of_its_columns_average():
    rows = np.array([[1.0, 5.0], [2.0, _NAN], [3.0, 9.0], [4.0, _NAN]])
    seen = []

    def forecast(moved, places):
        seen.append((moved.copy(), places.copy()))
        return np.where(np.isnan(moved[:, 1]), 0.5, 0.01 * moved[:, 1])

    effects = input_effects.average_effects(forecast, rows, np.array([1.0, 2.0]), np.eye(2))
    assert effects == [(0.0, 0.0), (pytest.approx(0.02), pytest.approx(0.02))]
    first, second = seen[1], seen[3]
    assert np.isnan(first[0][[1, 3], 1]).all() and list(first[1]) == [0, 1, 2, 3]
    assert list(second[1]) == [0, 2] and list(second[0][:, 1]) == [7.0, 11.0]
    empty = input_effects.average_effects(forecast, np.full((3, 2), _NAN), np.ones(2), np.eye(2))
    assert empty == [(None, None), (None, None)]


def test_shap_values_add_up_and_are_exact_for_a_sum_of_columns():
    rows = _made_rows(30)[:, :2]
    start = rows[:1]
    pushes = input_effects.shap_values(
        lambda moved, _: 0.02 * moved[:, 0] + 0.001 * moved[:, 1], rows, start, 3,
        np.random.default_rng(0))
    np.testing.assert_allclose(pushes, (rows - start) * [0.02, 0.001], atol=1e-12)
    # With columns that act together, the pushes still add up to the forecast less the start's
    def together(moved, _):
        """A forecast in which the two columns act on each other."""
        return np.tanh(moved[:, 0] * (moved[:, 1] - 1000.0))

    pushes = input_effects.shap_values(together, rows, start, 3, np.random.default_rng(0))
    np.testing.assert_allclose(pushes.sum(axis=1), together(rows, None) - together(start, None))


def test_a_yes_or_no_column_has_no_average_effect_in_a_tree_but_does_push_forecasts():
    from sklearn.tree import DecisionTreeClassifier
    flag = (np.arange(400) % 10 == 0).astype(np.float32)
    rows = np.column_stack([flag, np.arange(400) % 7]).astype(np.float32)
    tree = DecisionTreeClassifier(max_depth=2, random_state=0).fit(rows, flag.astype(int))

    def forecast(moved, _):
        """The tree's chance of the second outcome."""
        return tree.predict_proba(moved)[:, 1]

    spreads, correlations = input_effects.spreads_and_correlations(rows)
    assert input_effects.average_effects(forecast, rows, spreads, correlations)[0][0] == 0.0
    pushes = input_effects.shap_values(forecast, rows[:50], rows, 8, np.random.default_rng(0))
    assert np.abs(pushes[:, 0]).mean() > 0.05
