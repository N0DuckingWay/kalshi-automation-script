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
    the plain average of their chances (plain_average).

Dependencies:
    kalshi_betting's config.py (the bounds every chance is held within and
    the last steps' two fixed numbers) and nothing else of the package, plus numpy, scipy and scikit-learn.
    model_lab.py (training) imports it only inside the functions that need
    it, since importing scikit-learn is slow; scripts/model_accuracy_test.py
    imports it too. A saved model file names these classes by this module's
    path, so a live run that loads such a file imports this module, never
    model_lab.py.

Notes:
    - Log-odds are the natural log of a chance over its opposite: 0 for an
      even chance, about 6.9 for 99.9%. Every chance is first held within
      config.MODEL_PROBABILITY_BOUNDS, so none is infinite.
    - Change a class's VERSION whenever a saved one would no longer give the
      same forecasts. Loading a file that holds another version fails, so
      training trains that model again and a live run refuses the file.
"""
import math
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
    happened) times its weight, added up, plus config.MODEL_LAST_STEP_PULL x
    (level^2 + share^2), with the share held from 0 to 1. The weights are
    first scaled to add up to the number of events, so a hundred hours of one
    event say no more than one, and few events cannot outweigh the pull.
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
        paid (np.ndarray): 1 for a row whose pair paid $1, else 0; both must
            appear.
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


# ── The model classes ─────────────────────────────────────────────────────────

class OtherVersionError(ValueError):
    """A saved model part is of another version than this code's."""


class _SavedPart(ClassifierMixin, BaseEstimator):
    """
    What every class here shares: the two outcomes it forecasts and the version it is saved under.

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
            paid (np.ndarray): 1 for a row whose pair paid $1, else 0.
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
    with the weights that forecast them best.

    The network and each step of its learning are scikit-learn's. Empty
    values are filled with the column's median, a "was empty" column is added
    for each column that had any, and every column is scaled, all measured
    without the events kept back.

    Args:
        columns (Sequence[str]): The columns of a row, in order.
        hidden_layer_sizes (tuple[int, ...]): The size of each hidden layer.
        penalty (float): Its penalty on large weights is this / the number of
            events it learns from.
        held_share (float): The share of the events kept back, rounded up to
            whole events.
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
            event, and it then learns for most_passes.
        steps_ (int): The steps it took.
        best_step_ (int): The step whose weights it kept.
    """

    def __init__(self, columns: Sequence[str] = (), hidden_layer_sizes: tuple[int, ...] = (64, 32),
                 penalty: float = 2_000, held_share: float = 0.15, batch_rows: int = 200,
                 look_every: int = 50, patience: int = 10, least_gain: float = 1e-4,
                 most_passes: int = 20, seed: int = 0) -> None:
        """
        Keep the settings, each said in full above; fit learns the rest.

        Args:
            columns (Sequence[str]): The columns of a row, in order.
            hidden_layer_sizes (tuple[int, ...]): The hidden layers' sizes.
            penalty (float): The penalty on large weights.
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
            events: np.ndarray | None = None) -> "EventStopNetwork":
        """
        Learn from most of the events, and stop on the rest.

        Args:
            inputs (np.ndarray): The rows, in the columns' order; NaN where a
                value is empty.
            paid (np.ndarray): 1 for a row whose pair paid $1, else 0.
            sample_weight (np.ndarray | None): How much each row counts; None
                counts every row alike.
            events (np.ndarray): Each row's event.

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
        network = MLPClassifier(self.hidden_layer_sizes, alpha=self.penalty / self.learned_events_,
                                random_state=self.seed)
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
                                        weights=weight[held]))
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
    Kalshi's price, and EveryEvent from nothing. Each finds the level and the
    share in its own way (_find), and in both the share is never below 0, so
    the step never turns the model's order around.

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
            paid (np.ndarray): 1 for a row whose pair paid $1, else 0.
            votes (np.ndarray): How much each row counts.
            events (np.ndarray): Each row's event.

        Returns:
            tuple[float, float]: (level, share).

        Raises:
            NotImplementedError: Always; each class has a way of its own.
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

    def fit(self, inputs: np.ndarray, paid: np.ndarray, votes: np.ndarray | None = None,
            events: np.ndarray | None = None) -> "LastStepModel":
        """
        Fit the last step on rows of events the model did not learn from. The model stays as it is.

        Args:
            inputs (np.ndarray): The rows; none leaves the step unfitted.
            paid (np.ndarray): 1 for a row whose pair paid $1, else 0.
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
            paid (np.ndarray): 1 for a row whose pair paid $1, else 0.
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
            paid (np.ndarray): 1 for a row whose pair paid $1, else 0.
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
