"""
File: input_effects.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Works out what each input column does to a trained model's forecast that a
    pair pays, for the Models page. Three figures, all in the forecast's own
    units (0.05 is 5 points of chance): how far the forecast moves on average
    when a column goes up by one standard deviation, how far it moves when the
    other columns move with it as they usually do, and, hour by hour, how much
    each column pushed the forecast up or down (its SHAP values). Every figure
    comes from asking the model for forecasts, so one method serves all four
    kinds of model and their figures can be compared.

Dependencies:
    numpy alone, and nothing from the project. model_lab.py calls it once for
    each final model, on rows its own code prepared. Nothing on the live
    trading path imports it.

Notes:
    - A forecast function takes rows and, for each, the number of the sampled
      row it was made from (Forecast), since a model can need a fact of the
      original row that its input columns do not hold.
    - An empty value stays empty when its column moves.
"""
from collections.abc import Callable

import numpy as np

# Rows of input columns, and the sampled row each was made from -> each row's chance of paying
Forecast = Callable[[np.ndarray, np.ndarray], np.ndarray]


def spreads_and_correlations(rows: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """
    Give each column's standard deviation, and how closely each two columns move together.

    An empty value is left out: a column's standard deviation is over the
    rows where it has a value, and a correlation (Pearson's) over the rows
    where both columns do.

    Args:
        rows (np.ndarray): One row per hour, one column per input; NaN is empty.

    Returns:
        tuple[np.ndarray, np.ndarray]: float64: the standard deviations, 0 for
            a column with no value or one value only, and the square table of
            correlations, 1 for a column with itself and 0 wherever one of the
            two does not vary.
    """
    known = np.isfinite(rows)
    counts = known.sum(axis=0)
    values = np.where(known, rows, 0.0).astype(np.float64)
    # Measured from each column's mean, so large values lose no precision
    values = np.where(known, values - values.sum(axis=0) / np.maximum(counts, 1), 0.0)
    spreads = np.sqrt((values ** 2).sum(axis=0) / np.maximum(counts, 1))
    seen = known.astype(np.float64)
    both = np.maximum(seen.T @ seen, 1.0)
    # Row i, column j: column i's total, and its total of squares, where j has a value too
    totals, squares = values.T @ seen, (values ** 2).T @ seen
    together = values.T @ values - totals * totals.T / both
    alone = np.maximum(squares - totals ** 2 / both, 0.0)
    size = np.sqrt(alone * alone.T)
    correlations = np.divide(together, size, out=np.zeros_like(together), where=size > 0.0)
    np.fill_diagonal(correlations, 1.0)
    return spreads, np.clip(correlations, -1.0, 1.0)


def average_effects(forecast: Forecast, rows: np.ndarray, spreads: np.ndarray,
                    correlations: np.ndarray) -> list[tuple[float | None, float | None]]:
    """
    Move each column up one standard deviation, and average how far the forecast moves.

    Twice for each column: with every other column left as it is, and with
    every other column moved by its correlation with this one times its own
    standard deviation. A row where the column is empty has nothing to move
    and is left out of that column's averages.

    Args:
        forecast (Forecast): The model.
        rows (np.ndarray): The rows to average over.
        spreads (np.ndarray): Each column's standard deviation.
        correlations (np.ndarray): The table of correlations.

    Returns:
        list[tuple[float | None, float | None]]: For each column, the average
            change alone and combined, as shares of 1. None for a column that
            is empty in every row, or when the model gave no number.
    """
    before = forecast(rows, np.arange(len(rows)))
    effects = []
    for column, spread in enumerate(spreads):
        places = np.flatnonzero(np.isfinite(rows[:, column]))
        alone = np.zeros(len(spreads))
        alone[column] = spread
        moved = []
        for steps in (alone, correlations[column] * spreads):
            if not len(places):
                moved.append(None)
                continue
            after = forecast((rows[places] + steps).astype(rows.dtype), places)
            change = float(np.mean(after - before[places]))
            moved.append(change if np.isfinite(change) else None)
        effects.append((moved[0], moved[1]))
    return effects


def shap_values(forecast: Forecast, rows: np.ndarray, others: np.ndarray, walks: int,
                rng: np.random.Generator) -> np.ndarray:
    """
    Split each row's forecast into what each column pushed it by: its SHAP values.

    Each walk starts from another row picked at random and changes it into the
    row being explained one column at a time, in a random order; a column is
    given the change in the forecast at its turn. Walking the same order
    backwards as well makes the average settle sooner. A row's values add up
    to its forecast less the average forecast of the rows its walks started
    from.

    Args:
        forecast (Forecast): The model.
        rows (np.ndarray): The rows to explain.
        others (np.ndarray): The rows a walk can start from.
        walks (int): How many random orders each row gets, each walked both ways.
        rng (np.random.Generator): Picks the orders and the starting rows.

    Returns:
        np.ndarray: float64, one row per explained row and one column per
            input, as shares of 1.
    """
    count, width = rows.shape
    each = np.arange(count)
    turns = np.arange(width + 1)[None, :, None]
    pushes = np.zeros((count, width))
    for _ in range(walks):
        start = others[rng.integers(len(others), size=count)]
        order = np.argsort(rng.random((count, width)), axis=1)
        for way in (order, order[:, ::-1]):
            # Each column's place in the order: it holds the row's own value from then on
            place = np.argsort(way, axis=1)[:, None, :]
            path = np.where(place < turns, rows[:, None, :], start[:, None, :])
            chances = forecast(path.reshape(-1, width), np.repeat(each, width + 1))
            pushes[each[:, None], way] += np.diff(chances.reshape(count, width + 1), axis=1)
    return pushes / (2 * walks)
