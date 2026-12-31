"""
File: input_effects.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Works out what each input column does to a trained model's forecast, for the
    Models page: that a pair pays, or, for a single-contract model, that one
    contract settles YES. Four figures, all in the forecast's own
    units (0.05 is 5 points of chance): how far the forecast moves on average
    when a column goes up by one standard deviation, how far it moves when the
    other columns move with it as they usually do, and, hour by hour, how much
    each column pushed the forecast up or down (its SHAP values), of two
    types. An interventional value changes each column on its own. A
    conditional one also counts what the column says about the columns that
    usually move with it. Every figure comes from asking the model for
    forecasts, so one method serves every kind of model and their figures
    can be compared.

Dependencies:
    numpy alone, and nothing from the project. model_lab.py calls it once for
    each final model, on rows its own code prepared. Nothing on the live
    trading path imports it.

Notes:
    - An empty value stays empty when its column moves.
    - Conditional values are estimates: they fill the columns not shown yet
      from the most similar hours of other events, since hours of the same
      event would nearly give the answer away. They can credit a column the
      model never reads, because it moves with one the model does read.
"""
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

# Rows of input columns -> each row's chance of paying
Forecast = Callable[[np.ndarray], np.ndarray]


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
    before = forecast(rows)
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
            after = forecast((rows[places] + steps).astype(rows.dtype))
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
            chances = forecast(path.reshape(-1, width))
            pushes[each[:, None], way] += np.diff(chances.reshape(count, width + 1), axis=1)
    return pushes / (2 * walks)


@dataclass(frozen=True)
class LookAlikes:
    """
    The orders columns are shown in, and the hours that fill the hidden ones at each step.

    look_alikes finds them and conditional_shap_values reads them. They depend
    on the rows alone, not on a model, so models that read the same rows can
    share one search.

    Attributes:
        orders (np.ndarray): int32, one row per walk: the columns' places in
            the order that walk shows them.
        picks (np.ndarray): int32, walk x step x explained row x look-alike:
            places in the other hours. Step 0 is the one with one column shown.
    """
    orders: np.ndarray
    picks: np.ndarray


def look_alikes(rows: np.ndarray, others: np.ndarray, apart: np.ndarray, walks: int, alike: int,
                ridge: float, rng: np.random.Generator) -> LookAlikes:
    """
    Find, for each hour explained and each set of columns shown, the other hours most like it.

    The columns shown give a straight-line guess at each hidden column (a
    linear regression on the other hours). The hours whose guesses are closest
    to the explained hour's are its look-alikes, so a shown column counts only
    as far as it says something about the hidden ones. An empty value counts
    as its column's average here. Which of several equally close hours are
    taken is left to chance, anew for each order.

    Args:
        rows (np.ndarray): The hours to explain, one column per input; NaN is
            empty.
        others (np.ndarray): The hours to search, in the same columns.
        apart (np.ndarray): bool, explained hour x other hour: True where the
            two are of different events. Only those can be look-alikes.
        walks (int): How many random orders to show the columns in, each
            walked both ways.
        alike (int): How many look-alikes to find at each step.
        ridge (float): Added to each column's link with itself, above 0, so
            that the guesses can be worked out when two columns say the same.
        rng (np.random.Generator): Picks the orders, and between equally close
            hours.

    Returns:
        LookAlikes: The orders and the hours found, for 2 x walks walks.

    Raises:
        ValueError: If an explained hour has fewer than alike hours of other
            events to be compared with.
    """
    if apart.sum(axis=1).min() < alike:
        raise ValueError(f"fewer than {alike} hours of other events to compare an hour with")
    known = np.isfinite(others)
    counts = np.maximum(known.sum(axis=0), 1)
    # At full precision, so that a column that never changes has a spread of exactly 0
    values = np.where(known, others, 0.0).astype(np.float64)
    centre = values.sum(axis=0) / counts
    spread = np.sqrt((np.where(known, values - centre, 0.0) ** 2).sum(axis=0) / counts)
    spread[spread == 0.0] = 1.0
    # An empty value counts as the column's average, for the comparison only
    ours, theirs = (np.nan_to_num((part - centre) / spread).astype(np.float32)
                    for part in (rows, others))
    width = rows.shape[1]
    # The ridge keeps the sums solvable when two columns say the same thing
    linked = theirs.T @ theirs / len(theirs) + ridge * np.eye(width, dtype=np.float32)
    barred = np.where(apart, 0.0, np.inf).astype(np.float32)
    orders = np.empty((2 * walks, width), dtype=np.int32)
    picks = np.empty((2 * walks, width - 1, len(rows), alike), dtype=np.int32)
    for walk in range(walks):
        orders[2 * walk] = rng.permutation(width)
        orders[2 * walk + 1] = orders[2 * walk][::-1]
    for walk, order in enumerate(orders):
        # Many hours can be equally close, as when only a yes-or-no column is shown. The search
        # takes those it meets first, so each order searches the hours in a new random order
        mixed = rng.permutation(len(others))
        searched, shut = theirs[mixed], barred[:, mixed]
        for step in range(1, width):
            shown, hidden = order[:step], order[step:]
            # What the shown columns say each hidden one should be, here and in every other hour
            says = np.linalg.solve(linked[np.ix_(shown, shown)], linked[np.ix_(shown, hidden)])
            here, there = ours[:, shown] @ says, searched[:, shown] @ says
            # Squared distance, less the part that is the same for every other hour
            gaps = shut + (there ** 2).sum(axis=1) - 2.0 * here @ there.T
            picks[walk, step - 1] = mixed[np.argpartition(gaps, alike - 1, axis=1)[:, :alike]]
    return LookAlikes(orders, picks)


def conditional_shap_values(forecast: Forecast, rows: np.ndarray, others: np.ndarray,
                            apart: np.ndarray, found: LookAlikes) -> np.ndarray:
    """
    Split each row's forecast into its conditional SHAP values: each column with what it says of the rest.

    Each walk shows the row's columns one at a time. The columns not shown yet
    are filled from the row's look-alikes, and the forecasts of those are
    averaged; a column is given the change in that average at its turn. The
    look-alikes' values are copied whole, so an empty value stays empty and a
    yes-or-no stays one. A row's values add up to its forecast less the
    average forecast of the other hours of other events.

    Args:
        forecast (Forecast): The model.
        rows (np.ndarray): The rows to explain.
        others (np.ndarray): The hours that were searched.
        apart (np.ndarray): bool, explained row x other hour: True where the
            two are of different events, as look_alikes was given it.
        found (LookAlikes): What look_alikes found for these rows.

    Returns:
        np.ndarray: float64, one row per explained row and one column per
            input, as shares of 1.
    """
    count, width = rows.shape
    # With nothing shown, any hour of another event could be the one
    start = apart @ forecast(others) / apart.sum(axis=1)
    end = forecast(rows)
    pushes = np.zeros((count, width))
    for order, picks in zip(found.orders, found.picks, strict=True):
        # The look-alikes' own rows, with every column shown so far set to the explained hour's
        mixed = others[picks]
        for step in range(1, width):
            mixed[step - 1][:, :, order[:step]] = rows[:, None, order[:step]]
        middle = forecast(mixed.reshape(-1, width)).reshape(width - 1, count, -1).mean(axis=2)
        pushes[:, order] += np.diff(np.vstack([start, middle, end]), axis=0).T
    return pushes / len(found.orders)
