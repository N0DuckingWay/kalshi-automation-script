"""
File: model_wrappers.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    The parts of a trained model that scikit-learn and XGBoost do not have.
    A model here gives the chance that a time-series pair (YES on the
    contract with the earlier deadline, NO on the later one) pays $1.

    PriceStart keeps a model close to Kalshi's own price: a forecast moves
    away from the price only as far as past events say the model deserves
    (fit_last_step, last_step). EveryEvent calibrates a model on every event
    it learned from (fit_level_and_slope), and OffsetLogit is a logistic
    regression that learns only what to add to the price. EventStopNetwork is a
    neural network that stops learning once it no longer does better on whole
    events it was not shown. EqualAverage holds four trained models and gives
    the plain average of their chances (plain_average). ReshapedInputs is a
    model's first step: it turns the pair database's columns into ones that
    are easier to learn from.

    A single-contract model gives the chance that one contract settles YES.
    OwnPriceStart keeps it close to that contract's own price, and
    ContractInputs is its first step. PairFromContracts, the model its file
    holds, takes a pair's row, asks about each of the two contracts in turn
    (leg_column) and works out the chance that the pair pays (pair_chance).

Dependencies:
    kalshi_betting's config.py (the bounds a chance is held within, the last
    steps' two fixed numbers, the names of the four kinds of pair model and the
    windows a price's move is measured over) and nothing else of the package,
    plus numpy, scipy and scikit-learn.
    model_lab.py (training) imports it only inside the functions that need
    it, since importing scikit-learn is slow; scripts/model_accuracy_test.py
    imports it too. A saved model file names these classes by this module's
    path, so a live run that loads such a file imports this module, never
    model_lab.py.

Notes:
    - Log-odds are the natural log of a chance over its opposite: 0 for an
      even chance, about 6.9 for 99.9%. Every chance is first held within
      config.MODEL_PROBABILITY_BOUNDS, so none is infinite. ReshapedInputs
      holds its prices within narrower bounds of its own.
    - Change a class's VERSION whenever a saved one would no longer give the
      same forecasts. A live run then refuses a file that holds the old one.
      That alone trains nothing again: training keeps a model for as long as
      its key is the same, and the key does not hold this number. So change
      the version word of every switch that uses the class with it
      (_PRICE_START_VERSION and the others at the top of model_lab.py), as
      any other change to this module's code needs too. EventStopNetwork is
      the neural network whatever the switches say, so a change to it raises
      that kind's number in config.MODEL_TRAINING_VERSIONS as well as
      model_lab._SIZED_VERSION. tests/test_training_versions.py names what to
      change.
"""
import math
import re
import warnings
from collections.abc import Sequence
from typing import Any

import numpy as np
from scipy import optimize
from sklearn.base import BaseEstimator, ClassifierMixin
from sklearn.exceptions import ConvergenceWarning
from sklearn.impute import SimpleImputer
from sklearn.neural_network import MLPClassifier
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from . import config

# The input column that holds a pair's price gap: contract B's mid price less
# contract A's, in dollars
GAP_COLUMN = "gate_mid_spread"
# The start of every column of the one contract a single-contract model forecasts:
# "own_yes_ask" is that contract's YES ask, whichever contract of a pair it is
OWN_PREFIX = "own_"
# The two columns that contract's middle price is worked out from (middle_price)
_OWN_ASKS = (f"{OWN_PREFIX}yes_ask", f"{OWN_PREFIX}no_ask")
# The columns that hold 1 when a contract carries a category or a tag of Kalshi's, else 0:
# "a_cat_sports" is contract A's, and "own_cat_sports" a single contract's
_LABEL_COLUMN = re.compile(r"[ab]_(?P<label>(?P<kind>cat|tag)_.+)")
_OWN_LABEL_COLUMN = re.compile(rf"{OWN_PREFIX}(?P<label>(?P<kind>cat|tag)_.+)")
# What problem_with says of a model whose columns are not the file's
_OTHER_COLUMNS = "was built on other columns, or the same ones in another order, than the file lists"


# ── Chances, log-odds and the last step ───────────────────────────────────────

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
        price (np.ndarray): The log-odds of the chance the price gives.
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
    happened) times its weight, added up, plus config.MODEL_LAST_STEP_PULL x
    (level^2 + share^2), with the share held from 0 to 1. The weights are
    first scaled to add up to the number of events, so a hundred hours of one
    event say no more than one, and few events cannot outweigh the pull.
    The rows must be of events the model did not learn from.

    The sum has one lowest point. It is found by Newton's method (stepping to
    the bottom of the curve that fits the sum best at each point); a share
    outside 0 to 1 is then put at that end and the level found again.

    Args:
        price (np.ndarray): float64: each row's log-odds from the price.
        own (np.ndarray): float64: each row's log-odds from the model.
        paid (np.ndarray): 1 for a row whose pair paid $1, or whose contract
            settled YES, else 0.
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
    pull = config.MODEL_LAST_STEP_PULL
    # What the level and the share each multiply, a column of ones and the model's difference
    columns = np.stack([np.ones(len(paid)), np.asarray(own, dtype=np.float64) - price])

    def total(found: np.ndarray) -> float:
        """
        Work out the sum to make smallest.

        Args:
            found (np.ndarray): The level and the share to try.

        Returns:
            float: The rows' log loss, each counted by its weight, plus the
                pull toward 0 and 0.
        """
        odds = price + found @ columns
        return float(weight @ (np.logaddexp(0.0, odds) - paid * odds)
                     + pull * found @ found)

    def lowest(found: np.ndarray, free: list[int]) -> np.ndarray:
        """
        Find the level and the share with the smallest sum, moving only some of the two.

        Args:
            found (np.ndarray): The level and the share to start from.
            free (list[int]): Which of the two may move: 0 is the level, 1
                the share.

        Returns:
            np.ndarray: The level and the share.
        """
        for _ in range(100):
            chance = chance_of(price + found @ columns)
            slope = columns[free] @ (weight * (chance - paid)) + 2 * pull * found[free]
            bend = ((columns[free] * (weight * chance * (1.0 - chance))) @ columns[free].T
                    + 2 * pull * np.eye(len(free)))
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


def fit_level_and_slope(own: np.ndarray, paid: np.ndarray, weight: np.ndarray
                        ) -> tuple[float, float]:
    """
    Find the level and the slope that best turn a model's forecasts into chances.

    The two numbers make each row's log loss at level + slope x its log-odds,
    times its weight, add up to the least. The slope is held at
    config.MODEL_LEAST_SLOPE or more, so the forecasts can be drawn together
    but never turned around. Nothing pulls the two toward any value.

    Args:
        own (np.ndarray): float64: each row's log-odds, from a model that did
            not learn from the row's event.
        paid (np.ndarray): 1 for a row whose pair paid $1, or whose contract
            settled YES, else 0; both must appear.
        weight (np.ndarray): float64: how much each row counts, above 0.

    Returns:
        tuple[float, float]: (level, slope).
    """
    own, paid = np.asarray(own, dtype=np.float64), np.asarray(paid, dtype=np.float64)
    weight = np.asarray(weight, dtype=np.float64)
    weight = weight / weight.sum()

    def misses(found: np.ndarray) -> tuple[float, np.ndarray]:
        """
        Work out the sum to make smallest, and which way it falls.

        Args:
            found (np.ndarray): The level and the slope to try.

        Returns:
            tuple[float, np.ndarray]: The rows' log loss, each counted by its
                weight, and how fast it rises with each of the two.
        """
        odds = found[0] + found[1] * own
        slope = weight * (chance_of(odds) - paid)
        return (float(weight @ (np.logaddexp(0.0, odds) - paid * odds)),
                np.array([slope.sum(), slope @ own]))

    found = optimize.minimize(misses, np.array([0.0, 1.0]), jac=True, method="L-BFGS-B",
                              bounds=[(None, None), (config.MODEL_LEAST_SLOPE, None)],
                              options={"maxiter": 500, "gtol": 1e-9, "ftol": 1e-15})
    return float(found.x[0]), float(found.x[1])


# ── A pair and its two contracts ──────────────────────────────────────────────

def leg_column(own: str, leg: str) -> str:
    """
    Name the pair column that holds, for contract "a" or "b", what an own_ column holds.

    A column with no own_ start (an event type) is the pair's own column for both.

    Args:
        own (str): A column of a single-contract model, e.g. "own_yes_ask".
        leg (str): "a" for the contract with the earlier deadline, "b" for the later one.

    Returns:
        str: The pair's column, e.g. "b_yes_ask".
    """
    return f"{leg}_{own.removeprefix(OWN_PREFIX)}" if own.startswith(OWN_PREFIX) else own


def middle_price(yes_ask: np.ndarray, no_ask: np.ndarray) -> np.ndarray:
    """
    A contract's middle price as a pair's mid spread reads it: (YES ask + 1 - NO ask) / 2.

    Args:
        yes_ask (np.ndarray): float64: YES asks in dollars.
        no_ask (np.ndarray): float64: NO asks in dollars. One less it is the YES bid.

    Returns:
        np.ndarray: float64 dollars; NaN where either ask is.
    """
    return (yes_ask + 1.0 - no_ask) / 2.0


def pair_chance(p_a: np.ndarray, p_b: np.ndarray) -> np.ndarray:
    """
    The chance a pair pays, from the chance each of its contracts settles YES: 1 - (p_b - p_a).

    Capped within config.MODEL_PROBABILITY_BOUNDS, the limits a chance is held to when a
    pair is priced. Contract B's chance is normally the higher (its deadline is later). The
    upper cap sets the number when a model gives contract A a chance equal to or above
    contract B's, or within a tenth of a point below it. Not a number where either forecast
    is not.

    Args:
        p_a (np.ndarray): Each pair's chance that contract A settles YES.
        p_b (np.ndarray): Each pair's chance that contract B does.

    Returns:
        np.ndarray: float64: each pair's chance of paying.
    """
    low, high = config.MODEL_PROBABILITY_BOUNDS
    return np.clip(1.0 - (np.asarray(p_b, dtype=np.float64)
                          - np.asarray(p_a, dtype=np.float64)), low, high)


# ── The model classes ─────────────────────────────────────────────────────────

class OtherVersionError(ValueError):
    """A saved model part is of another version than this code's."""


class _Versioned(BaseEstimator):
    """
    What every class here shares: the version it is saved under.

    Attributes:
        VERSION (int): The class's version. A saved one of any other version
            does not load.
    """
    VERSION = 1

    def __getstate__(self) -> dict:
        """
        Give what is saved: everything the part holds, and its version.

        Returns:
            dict: The saved values.
        """
        return {**super().__getstate__(), "saved_version": self.VERSION}

    def __setstate__(self, state: dict) -> None:
        """
        Take back what was saved, refusing another version.

        Args:
            state (dict): The saved values.

        Raises:
            OtherVersionError: If it was saved by another version.
        """
        if state.get("saved_version") != self.VERSION:
            raise OtherVersionError(f"it holds version {state.get('saved_version')} of "
                                    f"{type(self).__name__}, and this code reads version "
                                    f"{self.VERSION}")
        super().__setstate__(state)


class _SavedPart(ClassifierMixin, _Versioned):
    """What every model here shares: the two outcomes it forecasts, and how it says it is fitted."""

    def _fitted_on(self, width: int) -> None:
        """
        Note the two outcomes and how many columns a row has, as scikit-learn's own models do.

        Args:
            width (int): The columns of a row.
        """
        self.classes_ = np.array([0, 1])
        self.n_features_in_ = int(width)


def plain_average(chances: Sequence[np.ndarray]) -> np.ndarray:
    """
    Average several models' chances, each model counting the same.

    Args:
        chances (Sequence[np.ndarray]): One array per model, all of one shape.

    Returns:
        np.ndarray: float64: each row's average; not a number where any of
            its chances is not one.
    """
    return np.sum([np.asarray(chance, dtype=np.float64) for chance in chances],
                  axis=0) / len(chances)


def _both_chances(paid: np.ndarray) -> np.ndarray:
    """
    Lay a chance out as scikit-learn does: the chance of losing, then of paying.

    Args:
        paid (np.ndarray): float64: each row's chance of paying.

    Returns:
        np.ndarray: float64, two columns.
    """
    return np.stack([1.0 - paid, paid], axis=1)


class ReshapedInputs(_Versioned):
    """
    The first step of a model: it turns the pair database's columns into ones easier to learn from.

    It is the step "reshape" of a model's pipeline, so it is saved inside the
    model's file and every reader of the model (training, the monthly tests,
    the backtest's replays and a live run) hands over the database's own
    columns. The columns it makes are config.MODEL_RESHAPED_COLUMNS, which
    says what each holds; any other name it is given is one of the database's
    columns, handed on as it is stored. The rules behind the ones it makes:

    - No bid. A contract with a YES ask and no YES bid counts as having a bid
      of $0. With no ask either, everything worked out from its price is empty.
    - Prices. A price is held between least_price and $1 less it, then turned
      into log-odds, so a move from 2c to 4c counts for more than one from 50c
      to 52c.
    - Steady pace. If the event were equally likely on every day left, the
      chance of it by contract B's deadline would be 1 - (1 - A's
      price)^(days to B / days to A). gap_over_pace is the real gap less the
      gap that would give.
    - Moves. Contract A's move is empty in the database when nobody bid for
      it at one end. It is then worked out from the asks (_earlier), but for
      a window shorter than a day when nobody bids now: that one stays empty.
    - Category and tag scores (_learn_scores), the only part that reads
      results. fit learns them from every row. fit_transform, which a pipeline
      calls on the rows its model is about to learn from, scores each row
      from the events of the other parts alone: scored by its own result, a
      row would tell the model the answer.

    Args:
        columns (Sequence[str]): The database's columns of a row, in order.
        names (Sequence[str]): The columns to make, in order.
        least_price (float): How near a price may come to $0 or $1, in dollars.
        least_hours (float): The fewest hours contract A counts as having left
            when the steady pace is worked out.
        score_pull (float): How many ordinary events each score is mixed with.
        score_parts (int): How many parts the events are dealt into.

    Attributes:
        labels_ (dict[str, list[str]]): "cat" and "tag" -> the categories and
            the tags among the columns.
        scores_ (dict[str, np.ndarray]): "cat" and "tag" -> each one's score.
    """
    # Which of the columns say what categories and tags a row carries
    _label_column = _LABEL_COLUMN

    def __init__(self, columns: Sequence[str] = (), names: Sequence[str] = (),
                 least_price: float = 0.005, least_hours: float = 12, score_pull: float = 20,
                 score_parts: int = 5) -> None:
        """
        Keep the settings, each said in full above; fit learns the scores.

        Args:
            columns (Sequence[str]): The database's columns of a row, in order.
            names (Sequence[str]): The columns to make, in order.
            least_price (float): How near a price may come to $0 or $1.
            least_hours (float): The fewest hours contract A counts as having.
            score_pull (float): How many ordinary events a score is mixed with.
            score_parts (int): How many parts the events are dealt into.
        """
        self.columns = columns
        self.names = names
        self.least_price = least_price
        self.least_hours = least_hours
        self.score_pull = score_pull
        self.score_parts = score_parts

    # ── What it learns: the category and tag scores ──

    def _marks(self, inputs: np.ndarray, kind: str) -> np.ndarray:
        """
        Say which categories, or which tags, each row's pair carries on either contract.

        Args:
            inputs (np.ndarray): Rows in the columns' order.
            kind (str): "cat" or "tag".

        Returns:
            np.ndarray: bool, a row per row and a column per labels_[kind].
        """
        marks = np.zeros((len(inputs), len(self.labels_[kind])), dtype=bool)
        for place, name in enumerate(self.columns):
            found = self._label_column.fullmatch(name)
            if found and found["kind"] == kind:
                marks[:, self.labels_[kind].index(found["label"])] |= inputs[:, place] > 0.5
        return marks

    def _learn_scores(self, missed: np.ndarray, counts: np.ndarray) -> np.ndarray:
        """
        Score each category or tag from some of the events.

        An event says how much more often its pairs paid than their price
        said, whatever its number of hours. A score is the average of the
        events that carry the category and of score_pull ordinary ones, less
        the average of all events. So one with few events stays near 0, and
        one with none is 0.

        Args:
            missed (np.ndarray): float64, a row per event and a column per
                category, and one last column for every row: the event's
                paid less its price, added up over the rows by their votes.
            counts (np.ndarray): float64, the same shape: those rows' votes.

        Returns:
            np.ndarray: float64, one score per category.
        """
        carried = counts > 0
        average = np.divide(missed, counts, out=np.zeros_like(missed), where=carried)
        events = carried.sum(axis=0)
        mean = average.sum(axis=0) / np.maximum(events, 1)
        return (events / (events + self.score_pull) * (mean - mean[-1]))[:-1]

    def _priced_chance(self, inputs: np.ndarray) -> np.ndarray:
        """
        Give Kalshi's own chance that each row's pair pays: 1 less its price gap.

        Args:
            inputs (np.ndarray): Rows in the columns' order.

        Returns:
            np.ndarray: float64 chances; NaN where a row has no price.
        """
        return 1.0 - self._column(inputs, GAP_COLUMN)

    def _tables(self, inputs: np.ndarray, paid: np.ndarray, event: np.ndarray,
                votes: np.ndarray, kind: str) -> tuple[np.ndarray, np.ndarray]:
        """
        Add up each event's rows, by category or by tag.

        Args:
            inputs (np.ndarray): The rows.
            paid (np.ndarray): 1 for a row whose pair paid $1, else 0.
            event (np.ndarray): Each row's event, numbered from 0.
            votes (np.ndarray): How much each row counts within its event.
            kind (str): "cat" or "tag".

        Returns:
            tuple[np.ndarray, np.ndarray]: _learn_scores' two tables. A row
                with no price is in neither.
        """
        missed = np.asarray(paid, dtype=np.float64) - self._priced_chance(inputs)
        priced = np.isfinite(missed)
        marks = np.column_stack([self._marks(inputs, kind), np.ones(len(inputs), dtype=bool)])
        tables = np.zeros((2, int(event.max()) + 1, marks.shape[1]))
        for place in range(marks.shape[1]):
            rows = marks[:, place] & priced
            for table, value in zip(tables, (votes * missed, votes), strict=True):
                table[:, place] = np.bincount(event[rows], weights=value[rows],
                                              minlength=len(table))
        return tables[0], tables[1]

    def fit(self, inputs: np.ndarray, paid: np.ndarray, events: np.ndarray | None = None,
            votes: np.ndarray | None = None) -> "ReshapedInputs":
        """
        Learn every category's and tag's score from all of the rows.

        Args:
            inputs (np.ndarray): The rows, in the columns' order; NaN where a
                value is empty.
            paid (np.ndarray): 1 for a row whose pair paid $1, else 0.
            events (np.ndarray): Each row's event.
            votes (np.ndarray | None): How much each row counts within its
                event; None counts every row alike.

        Returns:
            ReshapedInputs: Itself.

        Raises:
            ValueError: If events is missing, or the columns lack one it reads.
        """
        self.fit_transform(inputs, paid, events, votes)
        return self

    def fit_transform(self, inputs: np.ndarray, paid: np.ndarray,
                      events: np.ndarray | None = None, votes: np.ndarray | None = None
                      ) -> np.ndarray:
        """
        Learn the scores, and make the columns of the rows a model is about to learn from.

        The rows' own scores each come from the events of the other parts
        (the class says why). Every other row is scored by transform.

        Args:
            inputs (np.ndarray): As in fit.
            paid (np.ndarray): As in fit.
            events (np.ndarray): As in fit.
            votes (np.ndarray | None): As in fit.

        Returns:
            np.ndarray: float32, one column per name.

        Raises:
            ValueError: As in fit.
        """
        if events is None:
            raise ValueError("a step that scores categories by event was not told the events")
        votes = (np.ones(len(paid)) if votes is None else np.asarray(votes, dtype=np.float64))
        found = [match for match in map(self._label_column.fullmatch, self.columns) if match]
        self.labels_ = {kind: sorted({match["label"] for match in found if match["kind"] == kind})
                        for kind in ("cat", "tag")}
        # Numbered in the order the rows meet them, so other numbers for the same events
        # deal them into the same parts
        _, first, place = np.unique(events, return_index=True, return_inverse=True)
        event = np.argsort(np.argsort(first))[place]
        part = np.arange(len(first)) % self.score_parts
        self.scores_, told = {}, {}
        for kind in self.labels_:
            missed, counts = self._tables(inputs, paid, event, votes, kind)
            self.scores_[kind] = self._learn_scores(missed, counts)
            marks, told[kind] = self._marks(inputs, kind), np.zeros(len(inputs))
            for one in range(self.score_parts):
                rows = part[event] == one
                told[kind][rows] = _average_of(marks[rows], self._learn_scores(
                    missed[part != one], counts[part != one]))
        made = self._reshape(inputs, told)
        self.n_features_in_ = len(self.columns)
        return made

    # ── What it makes ──

    def _column(self, inputs: np.ndarray, name: str) -> np.ndarray:
        """
        Read one of the database's columns, without the rounding its 32-bit form carries.

        A 32-bit 0.42 less a 32-bit 0.39 is not the same number as 0.97 less
        0.94, and a model could tell the two 3c widths apart by it. Six
        decimals hold every price exactly.

        Args:
            inputs (np.ndarray): Rows in the columns' order.
            name (str): The column.

        Returns:
            np.ndarray: float64; NaN where a value is empty.

        Raises:
            ValueError: If the rows have no such column.
        """
        if name not in self.columns:
            raise ValueError(f"the step that reshapes a model's inputs needs the column {name}")
        return np.round(np.asarray(inputs[:, list(self.columns).index(name)], dtype=np.float64), 6)

    def _price_odds(self, price: np.ndarray) -> np.ndarray:
        """
        Turn prices into log-odds, each first held least_price or more from $0 and $1.

        Args:
            price (np.ndarray): Prices in dollars.

        Returns:
            np.ndarray: float64 log-odds; NaN where a price is.
        """
        held = np.clip(price, self.least_price, 1.0 - self.least_price)
        return np.log(held) - np.log1p(-held)

    def _earlier(self, inputs: np.ndarray, suffix: str, ask: np.ndarray, bid: np.ndarray
                 ) -> np.ndarray:
        """
        Work out contract A's mid price one window ago.

        Its move gives it when A had a bid now and then. Otherwise its bid then is
        taken as $0, and its ask then is worked out from how B's mid and the gap
        between the two asks moved (taking B's width as unchanged). So when
        nobody bids for A now, its ask now is compared with its ask then, and a
        market where nothing changed shows no move.

        Args:
            inputs (np.ndarray): Rows in the columns' order.
            suffix (str): The window, as the columns' names end: "1d".
            ask (np.ndarray): A's YES ask now.
            bid (np.ndarray): A's YES bid now; NaN when nobody bids.

        Returns:
            np.ndarray: float64 dollars; NaN when it cannot be told: A had no
                ask then, or B's own move is empty.
        """
        ask_then = np.clip(ask - (self._column(inputs, f"b_mid_chg_{suffix}")
                                  - self._column(inputs, f"ask_spread_chg_{suffix}")), 0.0, 1.0)
        moved = self._column(inputs, f"a_mid_chg_{suffix}")
        return np.where(np.isfinite(moved), (ask + bid) / 2 - moved, ask_then / 2)

    def _reshape(self, inputs: np.ndarray, scores: dict[str, np.ndarray]) -> np.ndarray:
        """
        Make every column of config.MODEL_RESHAPED_COLUMNS, and hand on the rest of the names.

        Args:
            inputs (np.ndarray): Rows in the columns' order.
            scores (dict[str, np.ndarray]): "cat" and "tag" -> each row's score.

        Returns:
            np.ndarray: float32, one column per name.

        Raises:
            ValueError: If the columns lack one it reads.
        """
        def raw(name: str) -> np.ndarray:
            """
            Read one of the database's columns (_column).

            Args:
                name (str): The column.

            Returns:
                np.ndarray: float64 values.
            """
            return self._column(inputs, name)

        def logged(name: str) -> np.ndarray:
            """
            Read a count or an age in log form: the log of 1 + it, a value below 0 as 0.

            Args:
                name (str): The column.

            Returns:
                np.ndarray: float64 values.
            """
            return np.log1p(np.maximum(raw(name), 0.0))

        made = {"category_score": scores["cat"], "tag_score": scores["tag"],
                "gap_days": raw("gap_days")}
        mid, width = {}, {}
        for leg in ("a", "b"):
            ask, bid = raw(f"{leg}_yes_ask"), raw(f"{leg}_yes_bid")
            # An empty ask leaves everything empty, whatever the bid
            bid = np.where(np.isnan(bid), 0.0, bid)
            mid[leg], width[leg] = (ask + bid) / 2, ask - bid
            made[f"{leg}_width"] = width[leg]
            made[f"{leg}_hours_left_log"] = logged(f"{leg}_hours_to_deadline")
            made[f"{leg}_quote_age_log"] = logged(f"{leg}_quote_age_h")
            made[f"{leg}_open_interest_log"] = logged(f"{leg}_open_interest")
            for suffix, _ in config.PAIR_FEATURE_WINDOWS:
                made[f"{leg}_volume_{suffix}_log"] = logged(f"{leg}_volume_{suffix}")
        a_ask, a_bid = raw("a_yes_ask"), raw("a_yes_bid")
        made["a_no_bid"] = np.where(np.isnan(a_ask), np.nan, np.isnan(a_bid))

        gap = raw(GAP_COLUMN)
        made["price_odds"] = self._price_odds(1.0 - gap)
        made["a_price_odds"] = self._price_odds(mid["a"])
        a_hours = raw("a_hours_to_deadline")
        between = np.maximum(raw("b_hours_to_deadline") - a_hours, 0.0)
        a_hours = np.maximum(a_hours, self.least_hours)
        steady = 1.0 - (1.0 - mid["a"]) ** ((a_hours + between) / a_hours)
        made["gap_over_pace"] = gap - (steady - mid["a"])

        # How the two contracts compare is already in percent, from -200 to 200, so
        # it is handed on as it is stored
        for size in ("", "abs_"):
            for name in (*(f"volume_{size}diff_pct_{suffix}"
                           for suffix in config.PAIR_VOLUME_DIFF_WINDOWS),
                         f"open_interest_{size}diff_pct"):
                made[name] = raw(name)
        made["b_turnover"] = made["b_volume_1w_log"] - made["b_open_interest_log"]
        made["b_pickup"] = (made["b_volume_1d_log"]
                            - np.log1p(np.maximum(raw("b_volume_1w"), 0.0) / 7.0))

        measures = ("a_price_move", "price_move", "width_move")
        longest = {name: np.full(len(inputs), np.nan) for name in measures}
        hours = np.zeros(len(inputs))
        # From the shortest window to the longest, so the last one with a price stands
        for suffix, seconds in sorted(config.PAIR_FEATURE_WINDOWS, key=lambda window: window[1]):
            a_then = self._earlier(inputs, suffix, a_ask, a_bid)
            if seconds < 86_400:
                # In so short a time a change in B's width, which cannot be told from A's
                # move here, is larger than most real moves
                a_then = np.where(np.isnan(a_bid), np.nan, a_then)
            b_then = mid["b"] - raw(f"b_mid_chg_{suffix}")
            moves = (self._price_odds(mid["a"]) - self._price_odds(a_then),
                     self._price_odds(1.0 - (mid["b"] - mid["a"]))
                     - self._price_odds(1.0 - (b_then - a_then)),
                     # B's width less A's is the gap between the asks less that between the bids
                     raw(f"ask_spread_chg_{suffix}") - raw(f"bid_spread_chg_{suffix}"))
            known = np.isfinite(moves[1])
            hours = np.where(known, seconds / 3_600, hours)
            for name, move in zip(measures, moves, strict=True):
                made[f"{name}_{suffix}"] = move
                longest[name] = np.where(known, move, longest[name])
        made |= {f"{name}_longest": move for name, move in longest.items()}
        made["longest_hours_log"] = np.log1p(hours)
        # A name that is not made here is one of the database's columns (raw says so if not)
        return np.stack([made[name] if name in made else raw(name) for name in self.names],
                        axis=1).astype(np.float32)

    def transform(self, inputs: np.ndarray) -> np.ndarray:
        """
        Make the columns of rows whose results the model is not learning from.

        Args:
            inputs (np.ndarray): Rows in the columns' order.

        Returns:
            np.ndarray: float32, one column per name.
        """
        return self._reshape(inputs, {
            kind: _average_of(self._marks(inputs, kind), self.scores_[kind])
            for kind in self.labels_})

    def problem_with(self, columns: Sequence[str]) -> str | None:
        """
        Check that a model file lists the columns this step reads, in order.

        Args:
            columns (Sequence[str]): The columns the file lists.

        Returns:
            str | None: What is wrong, to follow "the model in <file>"; None
                when nothing is.
        """
        return None if list(self.columns) == list(columns) else _OTHER_COLUMNS


def _average_of(marks: np.ndarray, scores: np.ndarray) -> np.ndarray:
    """
    Average the scores of the categories, or the tags, each row carries.

    Args:
        marks (np.ndarray): bool: a row per row, a column per category.
        scores (np.ndarray): float64: each category's score.

    Returns:
        np.ndarray: float64, one value per row; 0 for a row that carries none.
    """
    return marks @ scores / np.maximum(marks.sum(axis=1), 1)


class ContractInputs(ReshapedInputs):
    """
    The first step of a single-contract model: ReshapedInputs for one contract's own columns.

    A row is one contract at one hour, its columns' names start with
    OWN_PREFIX, and where ReshapedInputs says that a pair paid, read that the
    contract settled YES. The columns it makes are
    config.MODEL_CONTRACT_RESHAPED_COLUMNS. The rules are the ones
    ReshapedInputs has for contract A, but for these:

    - No bid. The price is the contract's middle_price. The NO ask it reads is
      $0.99 when nobody bids, so there a missing YES bid counts as 1 cent. In
      the width it counts as $0.
    - Moves. A move is empty when the contract's own change is empty: there is
      no other contract to work it out from. The longest is the one over the
      longest window whose own move is known.
    - Category and tag scores. An event says how much more often its contracts
      settled YES than their middle price said.

    Args:
        columns, names, least_price, score_pull, score_parts: As in
            ReshapedInputs, for the contract's own columns.
        least_hours (float): Not read: only a pair has a steady pace.
    """
    VERSION = 1
    _label_column = _OWN_LABEL_COLUMN

    def _priced_chance(self, inputs: np.ndarray) -> np.ndarray:
        """
        Give Kalshi's own chance that each row's contract settles YES: its middle price.

        Args:
            inputs (np.ndarray): Rows in the columns' order.

        Returns:
            np.ndarray: float64 chances; NaN where a row has no price.
        """
        return middle_price(*(self._column(inputs, name) for name in _OWN_ASKS))

    def _reshape(self, inputs: np.ndarray, scores: dict[str, np.ndarray]) -> np.ndarray:
        """
        Make every column of config.MODEL_CONTRACT_RESHAPED_COLUMNS, and hand on the other names.

        Args:
            inputs (np.ndarray): Rows in the columns' order.
            scores (dict[str, np.ndarray]): "cat" and "tag" -> each row's score.

        Returns:
            np.ndarray: float32, one column per name.

        Raises:
            ValueError: If the columns lack one it reads.
        """
        def raw(name: str) -> np.ndarray:
            """
            Read one of the contract's columns (_column).

            Args:
                name (str): The column, without its own_.

            Returns:
                np.ndarray: float64 values.
            """
            return self._column(inputs, f"{OWN_PREFIX}{name}")

        def logged(name: str) -> np.ndarray:
            """
            Read a count or an age in log form: the log of 1 + it, a value below 0 as 0.

            Args:
                name (str): The column, without its own_.

            Returns:
                np.ndarray: float64 values.
            """
            return np.log1p(np.maximum(raw(name), 0.0))

        ask, bid, price = raw("yes_ask"), raw("yes_bid"), self._priced_chance(inputs)
        made = {"price_odds": self._price_odds(price),
                # An empty ask leaves everything empty, whatever the bid
                "no_bid": np.where(np.isnan(ask), np.nan, np.isnan(bid)),
                "width": ask - np.where(np.isnan(bid), 0.0, bid),
                "hours_left_log": logged("hours_to_deadline"),
                "quote_age_log": logged("quote_age_h"),
                "open_interest_log": logged("open_interest"),
                "category_score": scores["cat"], "tag_score": scores["tag"]}
        longest, hours = np.full(len(inputs), np.nan), np.zeros(len(inputs))
        # From the shortest window to the longest, so the last one with a price stands
        for suffix, seconds in sorted(config.PAIR_FEATURE_WINDOWS, key=lambda window: window[1]):
            made[f"volume_{suffix}_log"] = logged(f"volume_{suffix}")
            move = made["price_odds"] - self._price_odds(price - raw(f"mid_chg_{suffix}"))
            made[f"price_move_{suffix}"] = move
            known = np.isfinite(move)
            longest = np.where(known, move, longest)
            hours = np.where(known, seconds / 3_600, hours)
        made |= {"price_move_longest": longest, "longest_hours_log": np.log1p(hours)}
        made = {f"{OWN_PREFIX}{name}": values for name, values in made.items()}
        # A name that is not made here is one of the contract's columns (_column says so if not)
        return np.stack([made[name] if name in made else self._column(inputs, name)
                         for name in self.names], axis=1).astype(np.float32)

    def problem_with(self, columns: Sequence[str]) -> str | None:
        """
        Check that a model file lists the columns this step reads, in order, and all it needs.

        Args:
            columns (Sequence[str]): The columns the file lists.

        Returns:
            str | None: What is wrong, to follow "the model in <file>"; None
                when nothing is.
        """
        problem = super().problem_with(columns)
        if problem is None:
            try:
                # One empty row goes through every column it reads
                self._reshape(np.full((1, len(self.columns)), np.nan),
                              {"cat": np.zeros(1), "tag": np.zeros(1)})
            except ValueError as exc:
                return f"is incomplete: {exc}"
        return problem


class OffsetLogit(_SavedPart):
    """
    A logistic regression that learns what to add to a starting value given with each row.

    A row's log-odds are its starting value + a level + the sum of its columns
    times their weights. The level and the weights are those that make half
    the sum of the squared weights + C x the rows' log losses (each times its
    row's weight) smallest: scikit-learn's own rule for its logistic
    regression, which takes no starting value. The level carries no penalty.

    It is the last step ("model") of a pipeline that first fills and scales
    the columns.

    Args:
        columns (Sequence[str]): The columns the whole pipeline reads.
        C (float): How much the rows count against the penalty, above 0.
        max_iter (int): The most steps scipy's solver takes.

    Attributes:
        coef_ (np.ndarray): float64, one row: each scaled column's weight.
        intercept_ (np.ndarray): float64, one value: the level.
        n_iter_ (int): The steps it took.
    """

    def __init__(self, columns: Sequence[str] = (), C: float = 1.0, max_iter: int = 100) -> None:
        """
        Keep the settings; fit learns the rest.

        Args:
            columns (Sequence[str]): The columns the whole pipeline reads.
            C (float): How much the rows count against the penalty, above 0.
            max_iter (int): The most steps scipy's solver takes.
        """
        self.columns = columns
        self.C = C
        self.max_iter = max_iter

    def fit(self, inputs: np.ndarray, paid: np.ndarray, sample_weight: np.ndarray | None = None,
            offset: np.ndarray | None = None) -> "OffsetLogit":
        """
        Find the level and the weights.

        Args:
            inputs (np.ndarray): The filled and scaled rows.
            paid (np.ndarray): 1 for a row whose pair paid $1, or whose
                contract settled YES, else 0.
            sample_weight (np.ndarray | None): How much each row counts; None
                counts every row as 1.
            offset (np.ndarray): Each row's starting value, in log-odds.

        Returns:
            OffsetLogit: Itself.

        Raises:
            ValueError: If offset is missing.
        """
        if offset is None:
            raise ValueError("a logistic regression with a starting value was given none")
        inputs = np.asarray(inputs, dtype=np.float64)
        paid = np.asarray(paid, dtype=np.float64)
        weight = (np.ones(len(paid)) if sample_weight is None
                  else np.asarray(sample_weight, dtype=np.float64))
        total = weight.sum()
        # Both parts divided by C x the total weight, which moves nothing and
        # keeps the numbers near 1 for the solver
        weight, penalty = weight / total, 1.0 / (self.C * total)

        def misses(found: np.ndarray) -> tuple[float, np.ndarray]:
            """
            Work out the sum to make smallest, and which way it falls.

            Args:
                found (np.ndarray): The columns' weights to try, then the
                    level.

            Returns:
                tuple[float, np.ndarray]: The rows' log loss, each counted by
                    its weight, plus the penalty on the columns' weights; and
                    how fast it rises with each of them and with the level.
            """
            odds = offset + inputs @ found[:-1] + found[-1]
            slope = weight * (chance_of(odds) - paid)
            return (float(weight @ (np.logaddexp(0.0, odds) - paid * odds)
                          + penalty / 2 * found[:-1] @ found[:-1]),
                    np.append(slope @ inputs + penalty * found[:-1], slope.sum()))

        found = optimize.minimize(
            misses, np.zeros(inputs.shape[1] + 1), jac=True, method="L-BFGS-B",
            options={"maxiter": self.max_iter, "maxls": 50, "gtol": 1e-6, "ftol": 1e-15})
        if found.nit >= self.max_iter:
            warnings.warn(f"the solver stopped after {found.nit} steps, before it had settled",
                          ConvergenceWarning, stacklevel=2)
        self.coef_, self.intercept_ = found.x[np.newaxis, :-1], found.x[-1:]
        self.n_iter_ = int(found.nit)
        self._fitted_on(inputs.shape[1])
        return self

    def predict_proba(self, inputs: np.ndarray, offset: np.ndarray | None = None) -> np.ndarray:
        """
        Give each row's chance of losing and of paying.

        Args:
            inputs (np.ndarray): The filled and scaled rows.
            offset (np.ndarray): Each row's starting value, in log-odds.

        Returns:
            np.ndarray: float64, two columns.

        Raises:
            ValueError: If offset is missing: without it the forecast would
                be wrong and look right.
        """
        if offset is None:
            raise ValueError("a logistic regression with a starting value was given none")
        odds = offset + np.asarray(inputs, dtype=np.float64) @ self.coef_[0] + self.intercept_[0]
        return _both_chances(chance_of(odds))


class EventStopNetwork(_SavedPart):
    """
    A neural network that stops learning once it no longer does better on events it was not shown.

    scikit-learn's own early stopping keeps back some of the rows. An event's
    hours all share its result, so rows kept back that way are mostly ones the
    network has as good as seen, and it stops too late. This one keeps back
    whole events, looks at its forecasts for them every few steps, and ends
    with the weights that forecast them best. Given each row's vote, it counts
    the rows kept back by their votes at every look, so a pair or a contract
    followed for thousands of hours has no more say in the stop than one
    followed for a day.

    The network and each step of its learning are scikit-learn's. Empty
    values are filled with the column's median, a "was empty" column is added
    for each column that had any, and every column is scaled, all measured
    without the events kept back.

    Args:
        columns (Sequence[str]): The columns of a row, in order.
        hidden_layer_sizes (tuple[int, ...]): The size of each hidden layer.
        penalty (float): With no alpha, its penalty on large weights is this
            / the number of events it learns from.
        alpha (float | None): A penalty of its own that no number of events
            changes; None for the one penalty gives.
        held_share (float): The share of the events kept back, rounded up to
            whole events; 0 keeps none back.
        batch_rows (int): The rows of one step.
        look_every (int): The steps between two looks at the events kept back.
        patience (int): The looks in a row with no gain after which it stops.
        least_gain (float): The smallest gain in log loss that counts as one.
        most_passes (int): The most times it goes through its rows.
        seed (int): Picks the events kept back, the first weights and the
            order of the rows.

    Attributes:
        prepare_ (Any): The fitted filling and scaling.
        network_ (MLPClassifier): The fitted network.
        learned_events_ (int): The events it learned from.
        held_events_ (int): The events kept back; 0 when there is only one
            event or held_share is 0, and it then learns for most_passes.
        steps_ (int): The steps it took.
        best_step_ (int): The step whose weights it kept.
    """
    VERSION = 2

    def __init__(self, columns: Sequence[str] = (), hidden_layer_sizes: tuple[int, ...] = (64, 32),
                 penalty: float = 2_000, alpha: float | None = None, held_share: float = 0.15,
                 batch_rows: int = 200, look_every: int = 50, patience: int = 10,
                 least_gain: float = 1e-4, most_passes: int = 20, seed: int = 0) -> None:
        """
        Keep the settings, each said in full above; fit learns the rest.

        Args:
            columns (Sequence[str]): The columns of a row, in order.
            hidden_layer_sizes (tuple[int, ...]): The hidden layers' sizes.
            penalty (float): The penalty on large weights, sized to the events.
            alpha (float | None): A fixed penalty in its place, if any.
            held_share (float): The share of the events kept back.
            batch_rows (int): The rows in one step.
            look_every (int): The steps between looks at the events kept back.
            patience (int): The looks in a row without a gain that stop it.
            least_gain (float): The smallest gain that counts.
            most_passes (int): The most times it goes through its rows.
            seed (int): Picks the events kept back, the first weights and the
                order of the rows.
        """
        self.columns = columns
        self.hidden_layer_sizes = hidden_layer_sizes
        self.penalty = penalty
        self.alpha = alpha
        self.held_share = held_share
        self.batch_rows = batch_rows
        self.look_every = look_every
        self.patience = patience
        self.least_gain = least_gain
        self.most_passes = most_passes
        self.seed = seed

    def _kept_back(self, events: np.ndarray, rng: np.random.Generator) -> np.ndarray:
        """
        Pick the events that say when to stop.

        Args:
            events (np.ndarray): Each row's event.
            rng (np.random.Generator): Picks them.

        Returns:
            np.ndarray: bool: whether each row is of an event kept back.
        """
        _, first, place = np.unique(events, return_index=True, return_inverse=True)
        # By the order the rows meet them, so other numbers for the same events pick the same ones
        count = min(math.ceil(round(self.held_share * len(first), 9)), len(first) - 1)
        kept = np.zeros(len(first), dtype=bool)
        kept[np.argsort(first)[rng.permutation(len(first))[:count]]] = True
        return kept[place]

    def fit(self, inputs: np.ndarray, paid: np.ndarray, sample_weight: np.ndarray | None = None,
            events: np.ndarray | None = None, votes: np.ndarray | None = None
            ) -> "EventStopNetwork":
        """
        Learn from most of the events, and stop on the rest.

        Args:
            inputs (np.ndarray): The rows, in the columns' order; NaN where a
                value is empty.
            paid (np.ndarray): 1 for a row whose pair paid $1, or whose
                contract settled YES, else 0.
            sample_weight (np.ndarray | None): How much each row counts; None
                counts every row alike.
            events (np.ndarray): Each row's event.
            votes (np.ndarray | None): How much each row kept back counts when
                it decides where to stop; None counts it by sample_weight.

        Returns:
            EventStopNetwork: Itself.

        Raises:
            ValueError: If events is missing.
        """
        if events is None:
            raise ValueError("a neural network that stops on whole events was not told the events")
        paid, events = np.asarray(paid), np.asarray(events)
        weight = (np.ones(len(paid)) if sample_weight is None
                  else np.asarray(sample_weight, dtype=np.float64))
        looked = weight if votes is None else np.asarray(votes, dtype=np.float64)
        rng = np.random.default_rng(self.seed)
        held = self._kept_back(events, rng)
        learned = np.flatnonzero(~held)
        self.held_events_ = len(np.unique(events[held]))
        self.learned_events_ = len(np.unique(events[learned]))
        self.prepare_ = make_pipeline(
            SimpleImputer(strategy="median", add_indicator=True, keep_empty_features=True),
            StandardScaler())
        rows = self.prepare_.fit_transform(inputs[learned])
        results, counts = paid[learned], weight[learned] / weight[learned].mean()
        looked_at = self.prepare_.transform(inputs[held]) if held.any() else None
        network = MLPClassifier(
            self.hidden_layer_sizes, random_state=self.seed,
            # A fixed penalty when one is given; else one sized to the events learned from
            alpha=self.penalty / self.learned_events_ if self.alpha is None else self.alpha)
        best, kept, misses, step = math.inf, None, 0, 0
        for _ in range(self.most_passes):
            order = rng.permutation(len(rows))
            for begin in range(0, len(order), self.batch_rows):
                batch = order[begin:begin + self.batch_rows]
                # One step of its solver: the batch's average log loss, each row by its
                # weight, + alpha / (2 x the batch's total weight) x the squared weights
                network.set_params(batch_size=len(batch))
                network.partial_fit(rows[batch], results[batch], classes=[0, 1],
                                    sample_weight=counts[batch])
                step += 1
                if looked_at is None or step % self.look_every:
                    continue
                odds = log_odds(network.predict_proba(looked_at)[:, 1])
                loss = float(np.average(np.logaddexp(0.0, odds) - paid[held] * odds,
                                        weights=looked[held]))
                misses = 0 if loss <= best - self.least_gain else misses + 1
                if loss < best:
                    best, self.best_step_ = loss, step
                    kept = [part.copy() for part in (*network.coefs_, *network.intercepts_)]
                if misses >= self.patience:
                    break
            if misses >= self.patience:
                break
        self.steps_ = step
        if kept is None:
            # Never looked: no event kept back, or fewer steps than one look needs
            self.best_step_ = step
        else:
            layers = len(network.coefs_)
            network.coefs_, network.intercepts_ = kept[:layers], kept[layers:]
        self.network_ = network
        self._fitted_on(inputs.shape[1])
        return self

    def predict_proba(self, inputs: np.ndarray) -> np.ndarray:
        """
        Give each row's chance of losing and of paying.

        Args:
            inputs (np.ndarray): Rows in the columns' order.

        Returns:
            np.ndarray: Two columns.
        """
        return self.network_.predict_proba(self.prepare_.transform(inputs))

    def predict(self, inputs: np.ndarray) -> np.ndarray:
        """
        Give each row's likelier outcome. scikit-learn's calibration refuses a model without this.

        Args:
            inputs (np.ndarray): Rows in the columns' order.

        Returns:
            np.ndarray: 1 where paying is the likelier, else 0.
        """
        return self.classes_[np.argmax(self.predict_proba(inputs), axis=1)]


class LastStepModel(_SavedPart):
    """
    A fitted model whose forecasts one last step corrects, on events it did not learn from.

    In log-odds a forecast is a starting value + a level + a share of the
    model's difference from that value (last_step). PriceStart starts from
    Kalshi's price for the pair, OwnPriceStart from its price for one contract,
    and EveryEvent from nothing. The first two find the level and the share with
    fit_last_step, EveryEvent with fit_level_and_slope (_find). In each the share
    is never below 0, so the step never turns the model's order around.

    Attributes:
        level_ (float): What the last step adds to every forecast.
        share_ (float): How much of the model's difference it keeps.
        events_ (int): How many events it was fitted on; 0 when it was not.
    """

    def _find(self, price: np.ndarray, own: np.ndarray, paid: np.ndarray, votes: np.ndarray,
              events: np.ndarray) -> tuple[float, float]:
        """
        Find the level and the share.

        Args:
            price (np.ndarray): Each row's starting value, in log-odds.
            own (np.ndarray): Each row's own forecast, in log-odds.
            paid (np.ndarray): 1 for a row whose pair paid $1, or whose
                contract settled YES, else 0.
            votes (np.ndarray): How much each row counts.
            events (np.ndarray): Each row's event.

        Returns:
            tuple[float, float]: (level, share).

        Raises:
            NotImplementedError: Always; each class has a _find of its own.
        """
        raise NotImplementedError

    def price_odds(self, inputs: np.ndarray) -> np.ndarray:
        """
        Give each row's starting value: 0, an even chance, unless a class says otherwise.

        Args:
            inputs (np.ndarray): Rows in the columns' order.

        Returns:
            np.ndarray: float64 log-odds, every one a number.
        """
        return np.zeros(len(inputs))

    def own_odds(self, inputs: np.ndarray, price: np.ndarray) -> np.ndarray:
        """
        Give the log-odds of the model's own chance for each row, before the last step.

        Args:
            inputs (np.ndarray): Rows in the columns' order.
            price (np.ndarray): Their price_odds. A model that learned what to
                add to the price needs them for every forecast.

        Returns:
            np.ndarray: float64 log-odds.
        """
        if not len(inputs):
            return np.zeros(0)
        start = getattr(self, "start", None)
        given = {} if start is None else {start: price}
        return log_odds(self.model.predict_proba(inputs, **given)[:, 1])

    def last_step_for(self, price: np.ndarray, own: np.ndarray, paid: np.ndarray,
                      votes: np.ndarray, events: np.ndarray) -> tuple[float, float]:
        """
        Find the last step fit_to would fit on these forecasts, without keeping it.

        Training scores a model with it before it settles which settings to use
        (model_lab._held_back_losses). The rows must be of events the model did
        not learn from.

        Args:
            price (np.ndarray): Each row's starting value, in log-odds.
            own (np.ndarray): Each row's own forecast, in log-odds.
            paid (np.ndarray): 1 for a row whose pair paid $1, or whose
                contract settled YES, else 0.
            votes (np.ndarray): How much each row counts.
            events (np.ndarray): Each row's event.

        Returns:
            tuple[float, float]: (level, share), as level_ and share_ hold them.
        """
        return self._find(price, own, paid, votes, events)

    def fit(self, inputs: np.ndarray, paid: np.ndarray, votes: np.ndarray | None = None,
            events: np.ndarray | None = None) -> "LastStepModel":
        """
        Fit the last step on rows of events the model did not learn from. The model stays as it is.

        Args:
            inputs (np.ndarray): The rows; none leaves the step unfitted.
            paid (np.ndarray): 1 for a row whose pair paid $1, or whose
                contract settled YES, else 0.
            votes (np.ndarray | None): How much each row counts; None counts
                every row alike.
            events (np.ndarray | None): Each row's event; None makes each row
                its own.

        Returns:
            LastStepModel: Itself.
        """
        price = self.price_odds(inputs)
        return self.fit_to(price, self.own_odds(inputs, price), paid, votes, events)

    def fit_to(self, price: np.ndarray, own: np.ndarray, paid: np.ndarray,
               votes: np.ndarray | None = None, events: np.ndarray | None = None
               ) -> "LastStepModel":
        """
        Fit the last step on forecasts already made, by this model or by others built like it.

        Args:
            price (np.ndarray): Each row's starting value, in log-odds.
            own (np.ndarray): Each row's own forecast, in log-odds.
            paid (np.ndarray): 1 for a row whose pair paid $1, or whose
                contract settled YES, else 0.
            votes (np.ndarray | None): As in fit.
            events (np.ndarray | None): As in fit.

        Returns:
            LastStepModel: Itself.
        """
        paid = np.asarray(paid)
        votes = np.ones(len(paid)) if votes is None else votes
        events = np.arange(len(paid)) if events is None else events
        self.level_, self.share_ = self._find(price, own, paid, votes, events)
        self.events_ = int(len(np.unique(events))) if len(np.unique(paid)) == 2 else 0
        self._fitted_on(len(self.columns))
        return self

    def predict_proba(self, inputs: np.ndarray) -> np.ndarray:
        """
        Give each row's chance of losing and of paying.

        Args:
            inputs (np.ndarray): Rows in the columns' order.

        Returns:
            np.ndarray: float64, two columns.
        """
        price = self.price_odds(inputs)
        return _both_chances(chance_of(last_step(price, self.own_odds(inputs, price),
                                                 self.level_, self.share_)))

    def problem_with(self, columns: Sequence[str]) -> str | None:
        """
        Check that a model file lists the columns this model was built on, in order.

        Args:
            columns (Sequence[str]): The columns the file lists.

        Returns:
            str | None: What is wrong, to follow "the model in <file>"; None
                when nothing is.
        """
        if list(self.columns) != list(columns):
            return _OTHER_COLUMNS
        return None


class EveryEvent(LastStepModel):
    """
    A fitted model calibrated on every event it learned from.

    In log-odds a forecast is a level + a slope x the model's own
    (fit_level_and_slope; share_ holds the slope). The two are fitted with
    fit_to on forecasts made by other models built like this one, each for
    events it had not learned from, so this model can learn from every event.

    Args:
        model (Any): The fitted model (a scikit-learn pipeline, an XGBoost
            classifier or an EventStopNetwork).
        columns (Sequence[str]): The columns of a row, in order.
    """

    def __init__(self, model: Any = None, columns: Sequence[str] = ()) -> None:
        """
        Keep the model as it is; fit_to finds its level and slope.

        Args:
            model (Any): The fitted model.
            columns (Sequence[str]): The columns of a row, in order.
        """
        self.model = model
        self.columns = columns

    def _find(self, price: np.ndarray, own: np.ndarray, paid: np.ndarray, votes: np.ndarray,
              events: np.ndarray) -> tuple[float, float]:
        """
        Find the level and the slope.

        Args:
            price (np.ndarray): Not read: the starting value is always 0.
            own (np.ndarray): Each row's own forecast, in log-odds.
            paid (np.ndarray): 1 for a row whose pair paid $1, or whose
                contract settled YES, else 0.
            votes (np.ndarray): How much each row counts.
            events (np.ndarray): Not read.

        Returns:
            tuple[float, float]: (level, slope).
        """
        return fit_level_and_slope(own, paid, votes)


class PriceStart(LastStepModel):
    """
    A fitted model held close to Kalshi's own price by a last step.

    The price is the chance the month's single k gives the pair: 1 - k x its
    gap. In log-odds a forecast is the price + a level + a share of the
    model's difference from the price, the two found by fit_last_step on
    events the model did not learn from. Without such events both are 0 and
    every forecast is the price.

    The final order of the pairs never goes against both the price and the
    model: of two rows with one price, the one the model likes more is never
    ranked lower.

    Args:
        model (Any): The fitted model (a scikit-learn pipeline, an XGBoost
            classifier or an EventStopNetwork).
        columns (Sequence[str]): The columns of a row, in order; one is
            GAP_COLUMN.
        k (float): The k of the pairs the model learned from, 0 to 1.
        usual_gap (float): Their average gap, in dollars, used for a row that
            has none.
        start (str | None): For a model that learned what to add to the price:
            the keyword its predict_proba takes the price by. None for a
            model that reads the columns alone.

    Attributes:
        gap_place_ (int): Where GAP_COLUMN is among the columns.
    """

    def __init__(self, model: Any = None, columns: Sequence[str] = (), k: float = 1.0,
                 usual_gap: float = 0.0, start: str | None = None) -> None:
        """
        Keep the model and what its price is worked out from; fit_to finds its last step.

        Args:
            model (Any): The fitted model.
            columns (Sequence[str]): The columns of a row, in order; one is
                GAP_COLUMN.
            k (float): The k of the pairs the model learned from, 0 to 1.
            usual_gap (float): Their average gap, in dollars.
            start (str | None): The keyword its predict_proba takes the price
                by; None for a model that reads the columns alone.
        """
        self.model = model
        self.columns = columns
        self.k = k
        self.usual_gap = usual_gap
        self.start = start

    def _find(self, price: np.ndarray, own: np.ndarray, paid: np.ndarray, votes: np.ndarray,
              events: np.ndarray) -> tuple[float, float]:
        """
        Find the level and the share that past events support.

        Args:
            price (np.ndarray): The price of each row, in log-odds.
            own (np.ndarray): Each row's own forecast, in log-odds.
            paid (np.ndarray): 1 for a row whose pair paid $1, else 0.
            votes (np.ndarray): How much each row counts.
            events (np.ndarray): Each row's event.

        Returns:
            tuple[float, float]: (level, share).
        """
        self.gap_place_ = list(self.columns).index(GAP_COLUMN)
        return fit_last_step(price, own, paid, votes, events)

    def price_odds(self, inputs: np.ndarray) -> np.ndarray:
        """
        Give the log-odds of each row's price: the chance 1 - k x its gap.

        The rule of config.time_series_profit_prob for many rows at once: a
        gap below 0 counts as 0. A row with no gap gets the usual one.

        Args:
            inputs (np.ndarray): Rows in the columns' order.

        Returns:
            np.ndarray: float64 log-odds, every one a number.
        """
        gap = np.asarray(inputs[:, list(self.columns).index(GAP_COLUMN)], dtype=np.float64)
        gap = np.where(np.isfinite(gap), gap, self.usual_gap)
        return log_odds(1.0 - self.k * np.maximum(gap, 0.0))

    def problem_with(self, columns: Sequence[str]) -> str | None:
        """
        Check that a model file lists this model's columns, with the gap where it looks for it.

        Args:
            columns (Sequence[str]): The columns the file lists.

        Returns:
            str | None: What is wrong, to follow "the model in <file>"; None
                when nothing is.
        """
        problem = super().problem_with(columns)
        if problem is None and columns[self.gap_place_] != GAP_COLUMN:
            return f"looks for the price gap in the column {columns[self.gap_place_]}"
        return problem


class OwnPriceStart(LastStepModel):
    """
    A single-contract model held close to that contract's own price by a last step.

    The price is middle_price of own_yes_ask and own_no_ask, so a model that has learned
    nothing gives a pair Kalshi's own chance, 1 less the mid spread. A row with no price
    gets usual_price, the average over the rows the model learned from.

    The last step is PriceStart's (fit_last_step), and a row is one contract at
    one hour.

    Args:
        model (Any): The fitted model (a scikit-learn pipeline, an XGBoost
            classifier or an EventStopNetwork).
        columns (Sequence[str]): The columns of a row, in order; own_yes_ask
            and own_no_ask are among them.
        usual_price (float): The average middle price of the rows it learned
            from, in dollars.
        start (str | None): As PriceStart's.

    Attributes:
        ask_places_ (tuple[int, ...]): Where own_yes_ask and own_no_ask are
            among the columns.
    """

    def __init__(self, model: Any = None, columns: Sequence[str] = (), usual_price: float = 0.5,
                 start: str | None = None) -> None:
        """
        Keep the model and what its price is worked out from; fit_to finds its last step.

        Args:
            model (Any): The fitted model.
            columns (Sequence[str]): The columns of a row, in order.
            usual_price (float): The price of a row that has none, in dollars.
            start (str | None): The keyword its predict_proba takes the price
                by; None for a model that reads the columns alone.
        """
        self.model = model
        self.columns = columns
        self.usual_price = usual_price
        self.start = start

    def _find(self, price: np.ndarray, own: np.ndarray, paid: np.ndarray, votes: np.ndarray,
              events: np.ndarray) -> tuple[float, float]:
        """
        Find the level and the share that past events support.

        Args:
            price (np.ndarray): The price of each row, in log-odds.
            own (np.ndarray): Each row's own forecast, in log-odds.
            paid (np.ndarray): 1 for a row whose contract settled YES, else 0.
            votes (np.ndarray): How much each row counts.
            events (np.ndarray): Each row's event.

        Returns:
            tuple[float, float]: (level, share).
        """
        self.ask_places_ = tuple(list(self.columns).index(name) for name in _OWN_ASKS)
        return fit_last_step(price, own, paid, votes, events)

    def odds_of_price(self, price: np.ndarray) -> np.ndarray:
        """
        Turn middle prices into log-odds, a missing one as usual_price.

        Args:
            price (np.ndarray): Middle prices in dollars; NaN for none.

        Returns:
            np.ndarray: float64 log-odds in the shape of price, every one a number.
        """
        price = np.asarray(price, dtype=np.float64)
        return log_odds(np.where(np.isfinite(price), price, self.usual_price))

    def price_odds(self, inputs: np.ndarray) -> np.ndarray:
        """
        Give the log-odds of each row's price: its contract's middle price.

        Args:
            inputs (np.ndarray): Rows in the columns' order.

        Returns:
            np.ndarray: float64 log-odds, every one a number.
        """
        return self.odds_of_price(middle_price(*(
            np.asarray(inputs[:, list(self.columns).index(name)], dtype=np.float64)
            for name in _OWN_ASKS)))

    def problem_with(self, columns: Sequence[str]) -> str | None:
        """
        Check that a model file lists this model's columns, with the two asks where it looks.

        Args:
            columns (Sequence[str]): The columns the file lists.

        Returns:
            str | None: What is wrong, to follow "the model in <file>"; None
                when nothing is.
        """
        problem = super().problem_with(columns)
        if problem is None:
            for name, place in zip(_OWN_ASKS, self.ask_places_, strict=True):
                if columns[place] != name:
                    return f"looks for {name} in the column {columns[place]}"
        return problem


class EqualAverage(_SavedPart):
    """
    Several trained models in one, whose forecast is the plain average of theirs.

    It learns nothing itself. Every model in it is a finished one, its own
    calibration or last step included, and reads the same columns.

    Args:
        models (dict[str, Any]): Each kind of model -> its fitted model.
        columns (Sequence[str]): The columns of a row, in order.
    """

    def __init__(self, models: dict[str, Any] | None = None, columns: Sequence[str] = ()) -> None:
        """
        Keep the models; there is nothing to learn.

        Args:
            models (dict[str, Any] | None): Each kind of model -> its fitted
                model.
            columns (Sequence[str]): The columns of a row, in order.
        """
        self.models = models
        self.columns = columns

    def fit(self, inputs: np.ndarray | None = None, paid: np.ndarray | None = None
            ) -> "EqualAverage":
        """
        Note what a row looks like. Nothing is learned: the models inside are already trained.

        Args:
            inputs (np.ndarray | None): Not read.
            paid (np.ndarray | None): Not read.

        Returns:
            EqualAverage: Itself.

        Raises:
            ValueError: If it holds no model.
        """
        if not self.models:
            raise ValueError("an average needs at least one model")
        self._fitted_on(len(self.columns))
        return self

    def predict_proba(self, inputs: np.ndarray) -> np.ndarray:
        """
        Give each row's chance of losing and of paying.

        Args:
            inputs (np.ndarray): Rows in the columns' order.

        Returns:
            np.ndarray: float64, two columns.
        """
        return _both_chances(plain_average(
            [model.predict_proba(inputs)[:, 1] for model in self.models.values()]))

    def problem_with(self, columns: Sequence[str]) -> str | None:
        """
        Check that it and every model in it read the columns a model file lists, in order.

        Args:
            columns (Sequence[str]): The columns the file lists.

        Returns:
            str | None: What is wrong, to follow "the model in <file>"; None
                when nothing is.
        """
        if set(self.models) != set(config.MODEL_KINDS):
            return f"averages {', '.join(self.models) or 'nothing'}, not the four kinds of model"
        if list(self.columns) != list(columns):
            return _OTHER_COLUMNS
        for kind, model in self.models.items():
            width = getattr(model, "n_features_in_", len(columns))
            if width != len(columns):
                return f"holds a {kind} model that reads {width} columns, not {len(columns)}"
            # A model with a last step checks its own columns, the price gap's place among them
            asked = getattr(model, "problem_with", None)
            problem = asked(columns) if callable(asked) else None
            if problem is not None:
                return f"holds a {kind} model that {problem}"
        return None


class PairFromContracts(_SavedPart):
    """
    One single-contract model asked twice, for the chance that a time-series pair pays.

    It reads a pair's row. For each of its contract_columns it takes the pair column
    leg_column names: contract A's row from the "a" names, contract B's from the "b"
    names, in the same places. Its inner model is named contract_model, never model,
    estimator or models: a live run's column check walks those names with the pair's
    columns.

    Args:
        contract_model (Any): The fitted single-contract model (a LastStepModel,
            or scikit-learn's calibrated one).
        columns (Sequence[str]): The columns of a pair's row, in order.
        contract_columns (Sequence[str]): The columns of a row of
            contract_model, in order.
    """
    VERSION = 1

    def __init__(self, contract_model: Any = None, columns: Sequence[str] = (),
                 contract_columns: Sequence[str] = ()) -> None:
        """
        Keep the model; there is nothing to learn.

        Args:
            contract_model (Any): The fitted single-contract model.
            columns (Sequence[str]): The columns of a pair's row, in order.
            contract_columns (Sequence[str]): contract_model's, in order.
        """
        self.contract_model = contract_model
        self.columns = columns
        self.contract_columns = contract_columns

    def fit(self, inputs: np.ndarray | None = None, paid: np.ndarray | None = None
            ) -> "PairFromContracts":
        """
        Note what a pair's row looks like. Nothing is learned: the model inside is already trained.

        Args:
            inputs (np.ndarray | None): Not read.
            paid (np.ndarray | None): Not read.

        Returns:
            PairFromContracts: Itself.

        Raises:
            ValueError: If it holds no model.
        """
        if self.contract_model is None:
            raise ValueError("a pair's chance needs a single-contract model")
        self._fitted_on(len(self.columns))
        return self

    def leg_chances(self, inputs: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """
        Ask the model about each pair's contract A, then about its contract B.

        Args:
            inputs (np.ndarray): Pairs' rows in the columns' order.

        Returns:
            tuple[np.ndarray, np.ndarray]: Each pair's chance that contract A
                settles YES, and that contract B does.
        """
        places = {name: place for place, name in enumerate(self.columns)}
        p_a, p_b = (self.contract_model.predict_proba(
            inputs[:, [places[leg_column(own, leg)] for own in self.contract_columns]])[:, 1]
            for leg in ("a", "b"))
        return p_a, p_b

    def predict_proba(self, inputs: np.ndarray) -> np.ndarray:
        """
        Give each pair's chance of losing and of paying.

        Args:
            inputs (np.ndarray): Pairs' rows in the columns' order.

        Returns:
            np.ndarray: float64, two columns.
        """
        p_a, p_b = self.leg_chances(inputs)
        return _both_chances(pair_chance(p_a, p_b))

    def problem_with(self, columns: Sequence[str]) -> str | None:
        """
        Check that a model file lists the pair's columns, in order, and that the model inside fits.

        The file's columns are this wrapper's, every leg_column is among them, and
        the inner model fits contract_columns: the inner last-step model, and the first
        step of its pipeline, are each asked with contract_columns.

        Args:
            columns (Sequence[str]): The columns the file lists.

        Returns:
            str | None: What is wrong, to follow "the model in <file>"; None
                when nothing is.
        """
        if list(self.columns) != list(columns):
            return _OTHER_COLUMNS
        for name in (leg_column(own, leg) for leg in ("a", "b") for own in self.contract_columns):
            if name not in columns:
                return f"needs the column {name}, which the file does not list"
        width = getattr(self.contract_model, "n_features_in_", len(self.contract_columns))
        if width != len(self.contract_columns):
            return (f"holds a single-contract model that reads {width} columns, not "
                    f"{len(self.contract_columns)}")
        part = self.contract_model
        while part is not None:
            asked = getattr(part, "problem_with", None)
            problem = asked(self.contract_columns) if callable(asked) else None
            if problem is not None:
                return f"holds a single-contract model that {problem}"
            # Then the model it corrects, or of a pipeline the first step: the
            # others read what that one hands on
            steps = getattr(part, "steps", None)
            part = (steps[0][1] if steps
                    else getattr(part, "model", getattr(part, "estimator", None)))
        return None
