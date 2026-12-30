"""
File: model_live.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    The live side of model mode: loading the one trained model file a run
    is pinned to, and building the row that model scores a live
    time-series pair on, exactly as the pair database would store that
    pair's row for the same hour. A time-series pair is YES on contract A,
    the one whose wording states the earlier deadline, and NO on contract
    B, the later one; a trained model (model_lab.py) forecasts the chance
    such a pair pays from one hourly row of the pair database
    (pair_db.py), so a live run can use that forecast in place of k only
    if it builds the very same row from the very same kind of data.

    load_pinned_model reads the pinned file (config.ModelPin: a file in
    the models folder named by its SHA-256 fingerprint), checks it with
    config.check_model_pin, reads its bytes once, checks their fingerprint
    again, unpickles those same bytes and refuses (ModelLoadError, one
    plain sentence) a file whose contents do not fit: another format,
    kind, pair database format or set of library versions, no forecast
    method, or input columns the pair database's column rules
    (pair_features) cannot produce. forecast is the one rule that turns a
    fitted model's output into a chance that each row's pair pays; the
    model training (model_lab._forecast) calls it too.

    The row: scoring_hour gives the one hour a run scores at (the last
    whole UTC hour before the current one, so every candle the row reads
    has closed); CandleReads reads each market's recent hourly candles
    once per run (historical.recent_candles), on a few threads, and keeps
    only those that ended by that hour. Three more things are read only when
    the model reads a column made from them: each contract's one-minute
    candles of the last 30 days, its trades of the last week
    (historical.recent_trades), and the candles of the contracts asking the
    same question at a later deadline (scanner.same_question_later). build_row builds a pair's whole
    row through pair_features alone (leg_history, snapshot_columns,
    pair_columns, onehot_row and contract_labels, the functions the pair
    database's writer builds each row with), then lays out only the
    columns the model reads, in its own order.

    The scorers: score_pairs gives each priced pair a live run may buy or
    add to (scanner.CandidatePair) the model's chance of paying
    (CandidatePair.model_p, which the sizer prices the pair at) only when
    every test passes: both contracts have a current quote in the row,
    and the row's four asks and their mid spread are within 2 cents of the
    tops of the order books enrichment just read (config.quotes_held);
    every other pair keeps model_p None and is not bought. Its ScoreReport
    says what it scored and why it scored the rest not. HeldScorer is the
    scorer written for a live Kelly trim in model mode, scoring one held
    pair (seller._trim_one asks it, and runs the 2-cent test itself).
    Both build each row with build_row from one shared CandleReads, so a
    market is read once per run. main.py loads the model and calls both in
    every run in model mode, real-money runs included, so these scores size
    real orders once model mode is saved.

Dependencies:
    From the package it imports config (the pin check, the file and
    database formats, the library versions, the windows and quote age
    limit the row reads, MINUTE_CANDLE_PERIOD_MINUTES,
    MODEL_SCORE_READ_WORKERS, the 2-cent test
    quotes_held with quote_drift, and ModelScore), historical (the recent
    candle and trade reads and a series' ticker), pair_features (every
    column of the row, the column names, the one-hot name check and the
    filing rule)
    and scanner (a market's stated deadline, its fee multiplier and the
    markets asking its question at later deadlines).
    Besides those, numpy and the standard library; joblib (which loads
    scikit-learn and XGBoost models as it unpickles them) is imported only
    inside load_pinned_model, so importing this module stays light.
    main.py imports it (and uses it in every run in model mode, real-money
    runs included)
    and model_lab imports it for forecast. It imports nothing of the backtest,
    the pair database's writer, the model training, the depth model, the
    dashboards or the order code (trader.py).

Notes:
    A model file is a pickle, which runs code as it loads: only a file
    whose bytes match the pin's SHA-256 is ever unpickled, and the bytes
    unpickled are the very bytes checked, read once.
    The row is the WHOLE pair_features row (every hourly column, the pair
    facts and the model file's one-hot columns), whatever columns the
    model reads. The columns made from one-minute candles, trades and later
    deadlines are the exception: they are left missing when the model reads
    none made from the same reads, so that no request is sent for them, and no
    check reads them. The checks score_pairs, HeldScorer and the trim run on a row (each
    contract's current YES ask, the four asks of the 2-cent test,
    config.quotes_held, and the quote ages and mid spread the report names)
    read the row, never the model's own list of columns, so a model that
    reads fewer columns changes no check.
    A missing value is NaN (not a number) in the row, as the model
    training reads an empty database value.
"""
import dataclasses
import hashlib
import io
import logging
import math
import numbers
import os
import stat
import threading
import warnings
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

import numpy as np

from . import config, historical, pair_features, scanner

logger = logging.getLogger(__name__)

# Seconds in an hour
_SECONDS_PER_HOUR = 3_600

# The two kinds of one-hot column and the two legs one may stand for, as
# the pair database's onehot_columns table names them (pair_db.ONEHOT_KINDS
# and ONEHOT_LEGS, which this module may not import; tests/test_model_live.py
# pins the copies equal)
_ONEHOT_KINDS = ("category", "tag")
_ONEHOT_LEGS = ("a", "b")

# Why build_row gives no row for a pair, one plain phrase each; a caller
# counts its pairs not scored by these words
NO_LISTING = "Kalshi's list of series was not read, so no category can be looked up"
UNLISTED_SERIES = "its category cannot be looked up: Kalshi's list of series lacks its series"
DEADLINE_UNREAD = "a deadline cannot be read"
SAME_DAY_DEADLINES = "both deadlines fall on one day"
A_NOT_EARLIER = "A is not the earlier stated deadline"
CANDLES_UNREAD = "its candles could not be read"
MINUTES_UNREAD = "its one-minute prices could not be read in full"
TRADES_UNREAD = "its trades could not be read"
LATER_UNREAD = "the candles of a contract at a later deadline could not be read"

# Why score_pairs or a HeldScorer gives a pair no score, beyond build_row's
# reasons above
NOT_TIME_SERIES = "it is not a time-series pair"
NO_TOP_ASKS = "the tops of its order books were not read"
NO_CURRENT_QUOTE = (f"a contract has no current YES ask in the row (none at all, or none "
                    f"at most {config.PAIR_FEATURE_MAX_CARRY_HOURS} hours old)")
QUOTES_MOVED = (f"its four asks and their mid spread are not all within "
                f"{config.MODEL_MAX_QUOTE_DRIFT * 100:g} cents of the row's, or one is missing")
NO_FORECAST = "the model's forecast is not a finite number"
SCORING_FAILED = "scoring it raised an error"
LONE_LEG = ("a lone leg has no row: its partner has paid out, and a model scores a pair "
            "from both contracts' quotes")
NOT_YES_AND_NO = "its two markets are not held one YES and one NO"
MARKET_NOT_LISTED = "a held market is not in the run's market list"


class ModelLoadError(Exception):
    """The pinned model file cannot be used; the message says why in one plain sentence."""


@dataclass(frozen=True, eq=False)
class LoadedModel:
    """
    The pinned model, unpickled and checked, ready to score rows.

    load_pinned_model builds it, only from a file whose bytes match the
    pin. Equal only to itself (a fitted model has no meaningful equality).

    Attributes:
        pin (config.ModelPin): The pin the file was loaded by.
        estimator (Any): The fitted model: a scikit-learn pipeline, a
            calibrated model or an XGBoost classifier; its predict_proba
            gives the forecasts (forecast).
        columns (tuple[str, ...]): The columns the model reads, in its
            order: at least one, each a column pair_features produces
            (SNAPSHOT_COLUMNS, PAIR_INPUT_COLUMNS) or a one-hot column of
            onehot.
        onehot (dict[str, tuple[str, str, str]]): The model's one-hot
            columns: name -> (kind, "category" or "tag"; leg, "a" or "b";
            Kalshi's label for it). Every name is one of columns.
        built_with (dict[str, str]): The Python and library versions the
            model was trained under, each equal to the installed one.
        trained_at (str): When the model was trained, as the file records
            it (config.MODEL_MOMENT_FORMAT), for log lines.
        data_through (str): The last day of the data it learned from
            (YYYY-MM-DD), for log lines.
    """
    pin: config.ModelPin
    estimator: Any
    columns: tuple[str, ...]
    onehot: dict[str, tuple[str, str, str]]
    built_with: dict[str, str]
    trained_at: str
    data_through: str


def _read_pinned_bytes(pin: config.ModelPin) -> bytes:
    """
    Read the pinned file's bytes once, refusing a link or anything but a regular file.

    Args:
        pin (config.ModelPin): The pin, already passed by config.check_model_pin.

    Returns:
        bytes: The whole file.

    Raises:
        ModelLoadError: If the file cannot be opened or read, or is not a
            regular file when opened.
    """
    path = config.MODELS_DIR / pin.file
    try:
        # O_NOFOLLOW refuses a link put in the file's place since the check
        handle = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError as exc:
        raise ModelLoadError(f"the model file {pin.file} cannot be read "
                             f"({exc.strerror or exc})") from exc
    with os.fdopen(handle, "rb") as file:
        try:
            if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                raise ModelLoadError(f"the model file {pin.file} is not a regular file")
            return file.read()
        except OSError as exc:
            raise ModelLoadError(f"the model file {pin.file} cannot be read "
                                 f"({exc.strerror or exc})") from exc


def _checked_onehot(file: str, onehot: Any) -> dict[str, tuple[str, str, str]]:
    """
    Check a model file's one-hot map and return it as a plain dict of tuples.

    Args:
        file (str): The model file's name, for the messages.
        onehot (Any): The file's "onehot" value.

    Returns:
        dict[str, tuple[str, str, str]]: Name -> (kind, leg, label).

    Raises:
        ModelLoadError: If it is not a dict, a name fails
            pair_features.checked_onehot_names, or a value is not (kind
            "category" or "tag", leg "a" or "b", non-empty label text).
    """
    if not isinstance(onehot, dict):
        raise ModelLoadError(f"the model file {file} holds no map of its one-hot columns")
    try:
        # The pair database's own rule for a one-hot column's name
        pair_features.checked_onehot_names(list(onehot))
    except ValueError as exc:
        raise ModelLoadError(f"the model file {file} names a one-hot column the pair "
                             f"database could not have ({exc})") from exc
    checked = {}
    for name, value in onehot.items():
        if not (isinstance(value, (tuple, list)) and len(value) == 3
                and value[0] in _ONEHOT_KINDS and value[1] in _ONEHOT_LEGS
                and isinstance(value[2], str) and value[2]):
            raise ModelLoadError(f"the model file {file} describes its one-hot column "
                                 f"{name} as {value!r}, not (category or tag, a or b, "
                                 "Kalshi's label)")
        checked[name] = (value[0], value[1], value[2])
    return checked


def _checked_columns(file: str, columns: Any, onehot: dict[str, tuple[str, str, str]]
                     ) -> tuple[str, ...]:
    """
    Check the columns a model file says its model reads.

    The model may read any of the columns pair_features produces, in any
    order: none is required, so a model that reads fewer columns loads as
    well as one that reads them all.

    Args:
        file (str): The model file's name, for the messages.
        columns (Any): The file's "columns" value.
        onehot (dict[str, tuple[str, str, str]]): Its checked one-hot map.

    Returns:
        tuple[str, ...]: The columns, in the file's order.

    Raises:
        ModelLoadError: If it is not a non-empty list of distinct texts,
            names a column pair_features cannot produce, or the one-hot
            map names a column it does not list.
    """
    if (not isinstance(columns, (list, tuple)) or not columns
            or not all(isinstance(name, str) for name in columns)):
        raise ModelLoadError(f"the model file {file} does not list the columns its model "
                             "reads as a non-empty list of names")
    if len(set(columns)) != len(columns):
        raise ModelLoadError(f"the model file {file} lists a column twice")
    producible = set(pair_features.SNAPSHOT_COLUMNS) | set(pair_features.PAIR_INPUT_COLUMNS)
    unknown = [name for name in columns if name not in producible and name not in onehot]
    if unknown:
        raise ModelLoadError(f"the model file {file} reads columns a live row cannot hold: "
                             f"{', '.join(unknown[:5])}")
    unused = sorted(set(onehot) - set(columns))
    if unused:
        raise ModelLoadError(f"the model file {file} describes one-hot columns its model "
                             f"does not read: {', '.join(unused[:5])}")
    return tuple(columns)


def _check_estimator(file: str, estimator: Any, columns: tuple[str, ...]) -> None:
    """
    Check that the fitted model gives forecasts and reads as many columns as the file lists.

    Args:
        file (str): The model file's name, for the messages.
        estimator (Any): The file's "model" value.
        columns (tuple[str, ...]): Its checked columns.

    Raises:
        ModelLoadError: If it has no predict_proba, it says it reads a
            different number of columns (n_features_in_), it was fitted
            on named columns (feature_names_in_) other than these, in this
            order, or it is, or holds, a part of model_wrappers.py that was
            built on other columns, looks for the price gap in another one or
            is damaged, so that its own check of its columns fails.
    """
    if not callable(getattr(estimator, "predict_proba", None)):
        raise ModelLoadError(f"the model file {file} holds no model that gives forecasts")
    try:
        width = getattr(estimator, "n_features_in_", None)
    except Exception:
        width = None
    if width is not None and (not isinstance(width, numbers.Integral)
                              or int(width) != len(columns)):
        raise ModelLoadError(f"the model in {file} reads {width} columns, but the file "
                             f"lists {len(columns)}")
    try:
        # XGBoost raises AttributeError when it was fitted without names
        names = getattr(estimator, "feature_names_in_", None)
    except Exception:
        names = None
    if names is not None and [str(name) for name in names] != list(columns):
        raise ModelLoadError(f"the model in {file} was fitted on other column names, or "
                             "the same names in another order, than the file lists")
    for part in _parts_of(estimator):
        if not callable(getattr(part, "problem_with", None)):
            continue
        # A part that finds the columns it reads by their places, such as the price gap
        try:
            problem = part.problem_with(columns)
        except Exception as exc:
            # The run stops on a ModelLoadError before any request, and names it
            raise ModelLoadError(f"the model in {file} is damaged: it could not check the "
                                 f"columns it reads ({type(exc).__name__})") from exc
        if problem is not None:
            raise ModelLoadError(f"the model in {file} {problem}")


def _parts_of(estimator: Any) -> list[Any]:
    """
    List a fitted model and each part inside it that reads the file's own columns.

    A calibrated model holds the model it calibrates, one of
    model_wrappers.py holds the model whose forecasts it corrects, and the
    average holds four. Of a pipeline's steps only the first reads the file's
    columns; the others read what it hands on.

    Args:
        estimator (Any): The file's "model" value.

    Returns:
        list[Any]: The parts, the model itself first.
    """
    parts, waiting = [], [estimator]
    while waiting:
        part = waiting.pop(0)
        parts.append(part)
        steps, models = getattr(part, "steps", None), getattr(part, "models", None)
        inside = [getattr(part, "estimator", None), getattr(part, "model", None),
                  steps[0][1] if steps else None,
                  *(models.values() if isinstance(models, dict) else ())]
        waiting.extend(one for one in inside
                       if one is not None and all(one is not seen for seen in parts))
    return parts


def load_pinned_model(pin: config.ModelPin) -> LoadedModel:
    """
    Load the model file a run is pinned to, refusing any file that does not fit.

    First config.check_model_pin (the file is in the models folder, not a
    link, a regular file, its bytes' SHA-256 is the pin's, the manifest
    lists it and the library versions it needs are installed). Then the
    file's bytes are read once, their SHA-256 is checked again (the file
    could change between the two reads), and those same bytes are
    unpickled. The file's contents must then be model_lab's final model
    file for this pin: of config.MODEL_FILE_FORMAT, the pin's kind, built
    on a pair database of config.PAIR_DATA_FORMAT, under exactly the
    installed library versions, with a model that gives forecasts and
    reads the columns the file lists (_checked_columns, _check_estimator).
    The caller (a live run in model mode) refuses to run on a
    ModelLoadError.

    Args:
        pin (config.ModelPin): The pin.

    Returns:
        LoadedModel: The checked model.

    Raises:
        ModelLoadError: With one plain sentence: whatever check_model_pin
            says, a read that fails, bytes whose fingerprint changed, a
            file that cannot be unpickled (naming the error's type), or
            contents that do not fit as above.
    """
    # The one check of a pinned file (folder, link, fingerprint, manifest,
    # library versions) before any of its bytes is unpickled
    problem = config.check_model_pin(pin)
    if problem is not None:
        raise ModelLoadError(problem)
    data = _read_pinned_bytes(pin)
    actual = hashlib.sha256(data).hexdigest()
    if actual != pin.digest:
        raise ModelLoadError(f"the model file {pin.file} changed while it was read: its "
                             f"SHA-256 starts {actual[:8]}, not {pin.digest[:8]}")
    # Imported here so importing this module never loads the model libraries
    import joblib
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            bundle = joblib.load(io.BytesIO(data))
    except Exception as exc:
        raise ModelLoadError(f"the model file {pin.file} cannot be unpickled "
                             f"({type(exc).__name__})") from exc
    if not isinstance(bundle, dict):
        raise ModelLoadError(f"the model file {pin.file} does not hold a model file's contents")
    if bundle.get("format") != config.MODEL_FILE_FORMAT:
        raise ModelLoadError(f"the model file {pin.file} is of format {bundle.get('format')!r}, "
                             f"not {config.MODEL_FILE_FORMAT}")
    if bundle.get("kind") != pin.kind:
        raise ModelLoadError(f"the model file {pin.file} holds a {bundle.get('kind')!r} model, "
                             f"not the pin's {pin.kind}")
    if bundle.get("pair_data_format") != config.PAIR_DATA_FORMAT:
        raise ModelLoadError(f"the model file {pin.file} learned from a pair database of "
                             f"format {bundle.get('pair_data_format')!r}, not "
                             f"{config.PAIR_DATA_FORMAT}")
    versions = bundle.get("versions")
    # The one reader of the installed versions, as the training recorded them
    if not isinstance(versions, dict) or versions != config.installed_model_libraries():
        raise ModelLoadError(f"the model file {pin.file} records other library versions than "
                             "the installed ones")
    onehot = _checked_onehot(pin.file, bundle.get("onehot"))
    columns = _checked_columns(pin.file, bundle.get("columns"), onehot)
    estimator = bundle.get("model")
    _check_estimator(pin.file, estimator, columns)
    return LoadedModel(pin=pin, estimator=estimator, columns=columns, onehot=onehot,
                       built_with=dict(versions), trained_at=str(bundle.get("trained_at")),
                       data_through=str(bundle.get("data_through")))


def forecast(estimator: Any, inputs: np.ndarray) -> np.ndarray:
    """
    Give a fitted model's forecast that each row's pair pays.

    The one rule for reading a model's forecast: the chance of the outcome
    "paid" (predict_proba's second column), held within 0 to 1, with the
    libraries' warnings silenced. A value that is not a finite number (NaN
    or an infinity) comes back as NaN, never as 0 or 1, so a live run
    refuses it rather than pricing the pair at a sure win or loss. The
    model training (model_lab._forecast) and a live run both read
    forecasts through it.

    Args:
        estimator (Any): A fitted model (its predict_proba).
        inputs (np.ndarray): float32 rows in the model's column order.

    Returns:
        np.ndarray: float64 forecasts, 0 to 1, or NaN where the model gave
            no finite number; empty for no rows.
    """
    if len(inputs) == 0:
        return np.zeros(0, dtype=np.float64)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        raw = np.asarray(estimator.predict_proba(inputs)[:, 1], dtype=np.float64)
        return np.where(np.isfinite(raw), np.clip(raw, 0.0, 1.0), np.nan)


def scoring_hour(now: datetime) -> int:
    """
    The hour a run scores every pair at: the start of now's UTC hour, less one hour.

    The one place that hour is worked out. A pair database row at hour h
    reads each contract's latest candle that ended at or before h; a
    candle ends on the hour, so the hour before the current one has every
    candle it reads closed and published, and a forecast is 1 to 2 hours
    old when it is used.

    Args:
        now (datetime): The run's moment, with its time zone.

    Returns:
        int: The hour, in Unix seconds (a multiple of 3,600).

    Raises:
        ValueError: If now is not a datetime with a time zone.
    """
    if not isinstance(now, datetime) or now.utcoffset() is None:
        raise ValueError(f"the scoring moment must be a datetime with a time zone, not {now!r}")
    whole = math.floor(now.timestamp())
    return whole - whole % _SECONDS_PER_HOUR - _SECONDS_PER_HOUR


def candle_span_seconds() -> int:
    """
    How far back before the scoring hour a market's candles are read, in seconds.

    The longest movement and volume window (config.PAIR_FEATURE_WINDOWS,
    30 days) plus the longest a quote is carried forward
    (config.PAIR_FEATURE_MAX_CARRY_HOURS, 168 hours) plus one hour: every
    candle a row at the hour can read, its quotes one window earlier
    included. Read from config when called.

    Returns:
        int: The span, in seconds (37 days and 1 hour with today's values).
    """
    longest = max(seconds for _suffix, seconds in config.PAIR_FEATURE_WINDOWS)
    return (longest + config.PAIR_FEATURE_MAX_CARRY_HOURS * _SECONDS_PER_HOUR
            + _SECONDS_PER_HOUR)


def minute_span_seconds() -> int:
    """
    How far back before the scoring hour a market's one-minute candles are read, in seconds.

    The longest window volatility is measured over (config.PAIR_VOLATILITY_WINDOWS).
    Read from config when called.

    Returns:
        int: The span, in seconds (30 days with today's values).
    """
    lengths = dict(config.PAIR_FEATURE_WINDOWS)
    return max(lengths[suffix] for suffix in config.PAIR_VOLATILITY_WINDOWS)


def reads_trades(model: LoadedModel) -> bool:
    """
    Say whether a model reads a column made from the contracts' trades.

    Args:
        model (LoadedModel): The model.

    Returns:
        bool: True when it does, so a run must read them.
    """
    return not set(pair_features.TRADE_COLUMNS).isdisjoint(model.columns)


def reads_minutes(model: LoadedModel) -> bool:
    """
    Say whether a model reads a column made from the contracts' one-minute candles.

    Args:
        model (LoadedModel): The model.

    Returns:
        bool: True when it does, so a run must read them.
    """
    # A volatility percent is worked out from two volatilities, so it needs them too
    return not {*pair_features.VOLATILITY_COLUMNS,
                *pair_features.VOLATILITY_RATIO_COLUMNS}.isdisjoint(model.columns)


def reads_later_deadlines(model: LoadedModel) -> bool:
    """
    Say whether a model reads the column made from the contracts at later deadlines.

    Args:
        model (LoadedModel): The model.

    Returns:
        bool: True when it does, so a run must find them and read their candles.
    """
    return pair_features.NEIGHBOUR_COLUMN in model.columns


class _Read:
    """
    One market's read of one kind: done once its result is in.

    Attributes:
        done (threading.Event): Set when the read has finished.
        result (list | None): The candles or trades kept; None when the read failed.
    """

    def __init__(self) -> None:
        """Start an unfinished read."""
        self.done = threading.Event()
        self.result: list | None = None


class CandleReads:
    """
    Each market's recent hourly candles for one scoring hour, read at most once per run.

    It also reads a market's trades of the last week (trades) and its
    one-minute candles of the last 30 days (minutes) the same way, and finds
    the markets asking its question at later deadlines among the run's
    markets (list_markets, later): only a model that reads a column made from
    those asks for any of them.

    A run that scores pairs shares one of these among every pair (and every
    held pair) it scores, so a market on two pairs is read once. Each read
    of hourly candles is historical.recent_candles over
    [hour - candle_span_seconds(), hour], never cached on disk; a candle that ended after the hour is dropped, so
    no row reads one. A read that fails is remembered as failed and never
    sent again. Safe to use from several threads: a second asker of a
    market waits for the first's read.

    Attributes:
        hour_ts (int): The scoring hour, in Unix seconds (scoring_hour).
        start_ts (int): The first moment read, in Unix seconds.
    """

    def __init__(self, client: Any, hour_ts: int) -> None:
        """
        Start the reads for one scoring hour.

        Args:
            client (Any): An authenticated KalshiClient for the production API.
            hour_ts (int): The scoring hour, a whole number of Unix seconds
                on the hour (scoring_hour gives it).

        Raises:
            ValueError: If hour_ts is not a whole number on the hour.
        """
        if (isinstance(hour_ts, bool) or not isinstance(hour_ts, numbers.Integral)
                or int(hour_ts) % _SECONDS_PER_HOUR):
            raise ValueError(f"the scoring hour must be a whole number of seconds on the "
                             f"hour, not {hour_ts!r}")
        self._client = client
        self.hour_ts = int(hour_ts)
        self.start_ts = self.hour_ts - candle_span_seconds()
        self._lock = threading.Lock()
        # Keyed by the kind of read ("candles", "minutes" or "trades") and the ticker
        self._reads: dict[tuple[str, Any], _Read] = {}
        self._markets: list | None = None
        self._by_question: dict[str, list] | None = None

    def _once(self, kind: str, market: Any, read_it: Callable[[], list | None]) -> list | None:
        """
        Give one market's read of one kind, sending it the first time it is asked for.

        Args:
            kind (str): "candles", "minutes" or "trades".
            market (Any): The market (its .ticker).
            read_it (Callable[[], list | None]): Reads it from Kalshi.

        Returns:
            list | None: What was read; None when the read failed.
        """
        key = (kind, getattr(market, "ticker", None))
        with self._lock:
            read = self._reads.get(key)
            first = read is None
            if first:
                read = _Read()
                self._reads[key] = read
        if not first:
            read.done.wait()
            return read.result
        try:
            read.result = read_it()
        finally:
            read.done.set()
        return read.result

    def list_markets(self, markets: Iterable[Any]) -> None:
        """
        Take the run's whole market list, for finding contracts at later deadlines.

        Hand over every market the run fetched, held ones and ones it would
        never buy included: the pair database compares a pair with a contract
        whatever the account holds or the run may buy. For a model that reads
        later deadlines the fetch leaves none out (main._needs_every_market).
        Nothing is worked out until a model needs it (later).

        Args:
            markets (Iterable[Any]): The run's markets.
        """
        with self._lock:
            self._markets = list(markets)
            self._by_question = None

    def later(self, market: Any) -> list[tuple[Any, date]]:
        """
        Find the run's markets asking a market's question at a later deadline.

        Args:
            market (Any): A pair's contract B.

        Returns:
            list[tuple[Any, date]]: Each one with its stated deadline, nearest
                first (scanner.same_question_later).

        Raises:
            ValueError: If the run's markets were never handed over
                (list_markets): "none found" would then be a guess.
        """
        with self._lock:
            if self._markets is None:
                raise ValueError("the model compares a pair with contracts at later "
                                 "deadlines, and the run's market list was not handed over")
            if self._by_question is None:
                self._by_question = scanner.markets_by_question(self._markets)
            by_question = self._by_question
        # The live version of the pair database's rule for these contracts
        return scanner.same_question_later(market, by_question)

    def trades(self, market: Any) -> list[tuple] | None:
        """
        Give one market's trades of the last week, reading them the first time.

        Args:
            market (Any): A market of the run's market list (its .ticker).

        Returns:
            list[tuple] | None: Its trades over the window the net buying
                columns read (config.PAIR_NET_BUYING_WINDOW), up to the hour,
                as pair_features.trade_history takes them; None when the read
                failed.
        """
        ticker = getattr(market, "ticker", None)
        if not isinstance(ticker, str) or not ticker:
            return None
        start_ts = self.hour_ts - dict(config.PAIR_FEATURE_WINDOWS)[config.PAIR_NET_BUYING_WINDOW]
        # Read-only and never cached: the live list of trades, page by page
        return self._once("trades", market, lambda: historical.recent_trades(
            self._client, ticker, start_ts, self.hour_ts))

    def candles(self, market: Any) -> list[dict] | None:
        """
        Give one market's candles that ended at or before the hour, reading them the first time.

        Args:
            market (Any): A market of the run's market list (its .ticker
                and .event_ticker).

        Returns:
            list[dict] | None: The candles (historical.recent_candles'
                dicts; [] when the market had none); None when the read
                failed.
        """
        return self._once("candles", market, lambda: self._read(
            getattr(market, "ticker", None), getattr(market, "event_ticker", ""),
            self.start_ts, config.CANDLESTICK_PERIOD_INTERVAL_MINUTES))

    def minutes(self, market: Any) -> list[dict] | None:
        """
        Give one market's one-minute candles up to the scoring hour, reading them the first time.

        They go back over the longest volatility window (minute_span_seconds):
        up to 9 requests for 30 days, as Kalshi gives at most 5,000 minutes in
        one. A market listed since has no price before its first hourly
        candle, so nothing is asked for before that candle's hour.

        Args:
            market (Any): A market of the run's market list (its .ticker
                and .event_ticker).

        Returns:
            list[dict] | None: The candles; [] when nothing changed all that
                time, or when some went missing, which
                pair_features.minutes_complete tells apart; None when the
                read failed, or that of its hourly candles did.
        """
        hourly = self.candles(market)
        if hourly is None:
            return None
        if not hourly:
            # No price at all, so nothing to ask for
            return []
        start_ts = max(self.hour_ts - minute_span_seconds(),
                       min(candle["ts"] for candle in hourly) - _SECONDS_PER_HOUR)
        return self._once("minutes", market, lambda: self._read(
            getattr(market, "ticker", None), getattr(market, "event_ticker", ""),
            start_ts, config.MINUTE_CANDLE_PERIOD_MINUTES))

    def _read(self, ticker: Any, event_ticker: Any, start_ts: int, period_minutes: int
              ) -> list[dict] | None:
        """
        Read one market's candles from Kalshi and keep those that ended by the hour.

        Args:
            ticker (Any): The market's ticker.
            event_ticker (Any): Its event's ticker (its series is part of the address).
            start_ts (int): The first moment read, in Unix seconds.
            period_minutes (int): Minutes per candle.

        Returns:
            list[dict] | None: The candles kept, or None when the read failed.
        """
        if not isinstance(ticker, str) or not ticker:
            return None
        try:
            # Read-only and never cached: the latest candles, live endpoint first
            raw = historical.recent_candles(self._client, ticker, event_ticker,
                                            start_ts, self.hour_ts,
                                            period_minutes=period_minutes)
        except Exception as exc:
            logger.warning("Model scoring: the candles of %s could not be read (%s: %s)",
                           ticker, type(exc).__name__, exc)
            return None
        if raw is None:
            return None
        return [candle for candle in raw
                if isinstance(candle, Mapping) and isinstance(candle.get("ts"), int)
                and not isinstance(candle.get("ts"), bool) and candle["ts"] <= self.hour_ts]

    def read_all(self, read: Callable[[Any], list | None], markets: Iterable[Any]) -> None:
        """
        Read every market not read yet, config.MODEL_SCORE_READ_WORKERS at a time.

        Each market is read once however often it is listed; the same reader
        then gives its result without a request.

        Args:
            read (Callable[[Any], list | None]): What to read of each: this
                object's candles, minutes or trades.
            markets (Iterable[Any]): The markets (their .ticker and .event_ticker).

        Raises:
            ValueError: If config.MODEL_SCORE_READ_WORKERS is not a whole number of at least 1.
        """
        workers = config.MODEL_SCORE_READ_WORKERS
        if isinstance(workers, bool) or not isinstance(workers, int) or workers < 1:
            raise ValueError(f"MODEL_SCORE_READ_WORKERS must be a whole number of at least 1, "
                             f"not {workers!r}")
        unique: dict[Any, Any] = {}
        for market in markets:
            unique.setdefault(getattr(market, "ticker", None), market)
        if not unique:
            return
        with ThreadPoolExecutor(max_workers=min(workers, len(unique))) as pool:
            list(pool.map(read, unique.values()))


@dataclass(frozen=True, eq=False)
class _OnehotColumn:
    """
    One of the model's one-hot columns, as pair_features.onehot_row reads it.

    Attributes:
        name (str): The column's name.
        kind (str): "category" or "tag".
        leg (str): "a" or "b".
        label (str): Kalshi's words for the category or tag.
    """
    name: str
    kind: str
    leg: str
    label: str


@dataclass(frozen=True, eq=False)
class ModelRow:
    """
    One live pair's row at the scoring hour, built as the pair database builds its rows.

    Attributes:
        hour_ts (int): The hour, in Unix seconds.
        values (dict[str, float]): The whole row: every column of
            pair_features.SNAPSHOT_COLUMNS, then of PAIR_INPUT_COLUMNS,
            then the model's one-hot columns, each a float (NaN where the
            database would store an empty value; buyable, the pair facts
            and the one-hot values as whole numbers in a float). The columns
            made from one-minute candles, trades or later deadlines are NaN
            when the model reads none of them (reads_minutes, reads_trades,
            reads_later_deadlines).
        inputs (np.ndarray): The model's own columns of the row, in its
            order, as float32 of shape (1, number of columns): what
            forecast takes.
        row_quotes (tuple[float, float, float, float]): The row's four
            asks, in dollars, in config.ModelScore's order: A's YES ask,
            A's NO ask, B's YES ask, B's NO ask (NaN where missing).
    """
    hour_ts: int
    values: dict[str, float]
    inputs: np.ndarray
    row_quotes: tuple[float, float, float, float]


def _stated_deadline(market: Any) -> date | None:
    """
    A market's stated deadline, read as the live pair finder reads it.

    Args:
        market (Any): A market of the run's market list.

    Returns:
        date | None: The last day its wording includes; None when unread.
    """
    # The live finder's own reader of a market's wording
    return scanner._stated(market, scanner._market_deadline_profile(market))


def _checked_pair(market_a: Any, market_b: Any, series_categories: Mapping | None
                  ) -> tuple[date, date, tuple[str, str]] | str:
    """
    Run the checks on a pair that need no candles: its listing and its stated deadlines.

    build_row runs these before it reads any candle, and score_pairs runs
    them before it reads the candles of all its pairs at once, so a pair
    they refuse costs no request.

    Args:
        market_a (Any): The YES market.
        market_b (Any): The NO market.
        series_categories (Mapping | None): Kalshi's list of series; None
            when it was not read.

    Returns:
        tuple[date, date, tuple[str, str]] | str: A's and B's stated
            deadlines and the two contracts' series; or the reason the pair
            gets no row: NO_LISTING, UNLISTED_SERIES, DEADLINE_UNREAD,
            SAME_DAY_DEADLINES or A_NOT_EARLIER, checked in that order.

    Raises:
        ValueError: If series_categories is neither None nor a mapping.
    """
    if series_categories is None:
        return NO_LISTING
    if not isinstance(series_categories, Mapping):
        raise ValueError("series_categories must be Kalshi's list of series, or None")
    # Each contract's series, read from its event ticker as the database reads it
    series = tuple(historical.series_ticker(getattr(market, "event_ticker", "") or "")
                   for market in (market_a, market_b))
    if any(name not in series_categories for name in series):
        return UNLISTED_SERIES
    deadline_a, deadline_b = _stated_deadline(market_a), _stated_deadline(market_b)
    if type(deadline_a) is not date or type(deadline_b) is not date:
        return DEADLINE_UNREAD
    # The one order of two stated deadlines, shared with the finder and the database
    order = pair_features.stated_order(deadline_a, deadline_b)
    if order is None:
        return SAME_DAY_DEADLINES
    if order != (0, 1):
        return A_NOT_EARLIER
    return deadline_a, deadline_b, (series[0], series[1])


def build_row(market_a: Any, market_b: Any, reads: CandleReads, *,
              series_categories: Mapping | None, model: LoadedModel) -> ModelRow | str:
    """
    Build a live pair's row at the reads' hour, exactly as the pair database would store it.

    market_a is the market whose YES the pair buys or holds and market_b
    the one whose NO it does; the pair must be ordered as the pair
    database orders one: A's stated deadline (scanner's own reader of a
    market's wording) strictly the earlier, by pair_features.stated_order.
    Every value then comes from the functions the database's writer uses
    (pair_db._write_pairs): each contract's candles through
    pair_features.leg_history, the hourly columns through
    pair_features.snapshot_columns at the one hour (hours to deadline to
    pair_features.deadline_end_ts of each stated deadline, each contract
    charged its own fee multiplier, scanner.market_fee_multiplier, the
    rule the database's fee multipliers follow), the pair facts
    through pair_features.pair_columns (a ladder when both share an event
    ticker; the event type read off contract A's titles), and the one-hot
    values through pair_features.onehot_row on the model's own one-hot map,
    each contract filed by pair_features.contract_labels under its series
    (historical.series_ticker of its event ticker). A category or tag the
    model never saw has no column, and one the contract lacks is 0.

    A model that reads a volatility has both contracts' one-minute candles of
    the last 30 days read, one that reads net buying both contracts' trades,
    and one that reads the pace of the neighbouring deadlines has the
    contracts at later deadlines found and their candles read. If any of those
    reads fails, or a contract's one-minute candles are not complete in every
    hour (pair_features.minutes_complete), the pair gets no row: a missing value
    there means "no price", "too few trades" or "no such contract" to the
    model, not "Kalshi did not answer".

    Args:
        market_a (Any): The YES market (its .ticker, .event_ticker,
            .title, .subtitle, ._event_title and fee multiplier).
        market_b (Any): The NO market.
        reads (CandleReads): The run's candle reads; the row is built at
            its hour.
        series_categories (Mapping | None): Kalshi's list of series
            (historical.load_series_categories); None when it was not read.
        model (LoadedModel): The model, for its columns and one-hot map.

    Returns:
        ModelRow | str: The row; or, when there is none, the reason, one of
            NO_LISTING, UNLISTED_SERIES, DEADLINE_UNREAD,
            SAME_DAY_DEADLINES, A_NOT_EARLIER, CANDLES_UNREAD,
            MINUTES_UNREAD, TRADES_UNREAD and LATER_UNREAD.

    Raises:
        ValueError: If series_categories is neither None nor a mapping, a
            series' entry in it is not (category, tags), a value
            pair_features refuses (a mistake in the caller's data), or the
            model reads later deadlines and the run's market list was not
            handed to the reads (CandleReads.list_markets).
    """
    checked = _checked_pair(market_a, market_b, series_categories)
    if isinstance(checked, str):
        return checked
    deadline_a, deadline_b, series = checked
    candles_a = reads.candles(market_a)
    candles_b = None if candles_a is None else reads.candles(market_b)
    if candles_a is None or candles_b is None:
        return CANDLES_UNREAD
    legs = [pair_features.leg_history(candles) for candles in (candles_a, candles_b)]
    hours = np.array([reads.hour_ts], dtype=np.int64)
    minutes: list = [None, None]
    if reads_minutes(model):
        minutes = [reads.minutes(market_a), reads.minutes(market_b)]
        if None in minutes:
            return MINUTES_UNREAD
        # The database's own reading of a candle, and its test that none are
        # missing, for every hour of the longest window
        minutes = [pair_features.leg_history(found) for found in minutes]
        window = np.arange(reads.hour_ts - minute_span_seconds() + _SECONDS_PER_HOUR,
                           reads.hour_ts + 1, _SECONDS_PER_HOUR, dtype=np.int64)
        if not all(pair_features.minutes_complete(leg, found, window).all()
                   for leg, found in zip(legs, minutes, strict=True)):
            return MINUTES_UNREAD
    trades: list = [None, None]
    if reads_trades(model):
        trades = [reads.trades(market_a), reads.trades(market_b)]
        if None in trades:
            return TRADES_UNREAD
        # The database's own reading of a trade
        trades = [pair_features.trade_history(found) for found in trades]
    later = []
    if reads_later_deadlines(model):
        for market, deadline in reads.later(market_b):
            candles = reads.candles(market)
            if candles is None:
                return LATER_UNREAD
            later.append(pair_features.LaterContract(
                history=pair_features.leg_history(candles),
                deadline_ts=pair_features.deadline_end_ts(deadline)))
    # Every hourly column by its one definition, as the database's writer calls it
    snapshot = pair_features.snapshot_columns(
        legs[0], legs[1], hours,
        deadline_a_ts=pair_features.deadline_end_ts(deadline_a),
        deadline_b_ts=pair_features.deadline_end_ts(deadline_b),
        fee_multiplier_a=scanner.market_fee_multiplier(market_a),
        fee_multiplier_b=scanner.market_fee_multiplier(market_b),
        trades_a=trades[0], trades_b=trades[1],
        minutes_a=minutes[0], minutes_b=minutes[1], later_contracts=later)
    # One event's ladder or not, the days between the stated deadlines and
    # what kind of event contract A's titles are about
    facts = pair_features.pair_columns(
        deadline_a, deadline_b,
        same_event=getattr(market_a, "event_ticker", None) == getattr(market_b, "event_ticker",
                                                                       None),
        event_title=getattr(market_a, "_event_title", None),
        title=getattr(market_a, "title", None))
    records = [_OnehotColumn(name, *described) for name, described in model.onehot.items()]
    # Each contract's labels by the database's own filing rule
    labels = {"a": pair_features.contract_labels(series[0], series_categories),
              "b": pair_features.contract_labels(series[1], series_categories)}
    # The one-hot values by the database's own rule: 1 where the contract is
    # filed under the column's category or tag, else 0
    onehot = pair_features.onehot_row(records, labels)
    values: dict[str, float] = {name: float(snapshot[name][0])
                                for name in pair_features.SNAPSHOT_COLUMNS}
    values.update({name: float(facts[name]) for name in pair_features.PAIR_INPUT_COLUMNS})
    values.update({record.name: float(value)
                   for record, value in zip(records, onehot.tolist(), strict=True)})
    inputs = np.array([[values[name] for name in model.columns]], dtype=np.float32)
    quotes = (values["a_yes_ask"], values["a_no_ask"], values["b_yes_ask"], values["b_no_ask"])
    return ModelRow(hour_ts=reads.hour_ts, values=values, inputs=inputs, row_quotes=quotes)


def _current_quotes(row: ModelRow) -> bool:
    """
    Say whether both contracts have a current YES ask in the row.

    pair_features leaves a contract's quotes empty (NaN) when its latest
    candle is more than config.PAIR_FEATURE_MAX_CARRY_HOURS old, so a YES
    ask present in the row is a quote no older than that.

    Args:
        row (ModelRow): The row.

    Returns:
        bool: True when both YES asks are finite numbers.
    """
    return all(math.isfinite(row.values[name]) for name in ("a_yes_ask", "b_yes_ask"))


def _forecast_one(model: LoadedModel, row: ModelRow) -> float | None:
    """
    The model's chance that one row's pair pays.

    Args:
        model (LoadedModel): The model.
        row (ModelRow): The row; the model reads its inputs.

    Returns:
        float | None: The chance, 0 to 1; None when the model gave no
            finite number (forecast gives NaN for NaN or an infinity).
    """
    p = float(forecast(model.estimator, row.inputs)[0])
    return p if math.isfinite(p) else None


@dataclass(frozen=True)
class ScoredPair:
    """
    What score_pairs read for one pair it scored, for the run's log lines.

    Attributes:
        ticker_a (str): Contract A's ticker (the YES leg, the earlier deadline).
        ticker_b (str): Contract B's ticker (the NO leg, the later deadline).
        p (float): The model's chance the pair pays, 0 to 1.
        row_mid_spread (float): The row's mid spread at its four asks
            (gate_mid_spread), the one the 2-cent test compares, in dollars.
        live_mid_spread (float | None): The mid spread enrichment read off
            the books (CandidatePair.mid_spread), which the sizer prices
            the pair at, in dollars; None when the pair has none.
        a_quote_age_h (float): Hours from the end of contract A's latest
            candle to the scoring hour.
        b_quote_age_h (float): The same for contract B.
        largest_drift (float): The largest move of the four asks and the
            mid spread between the row and the tops of the books
            (config.quote_drift), in dollars.
        add_on (bool): True when the pair adds to a held pair or lone leg
            (CandidatePair.held is set).
    """
    ticker_a: str
    ticker_b: str
    p: float
    row_mid_spread: float
    live_mid_spread: float | None
    a_quote_age_h: float
    b_quote_age_h: float
    largest_drift: float
    add_on: bool


@dataclass(frozen=True)
class ScoreReport:
    """
    What one score_pairs call did: each pair scored, and each pair not scored with its reason.

    Attributes:
        hour_ts (int): The scoring hour, in Unix seconds (scoring_hour).
        scored (tuple[ScoredPair, ...]): The pairs scored, in the order given.
        not_scored (tuple[tuple[str, str, str], ...]): (contract A's
            ticker, contract B's ticker, the reason) of each pair not
            scored, in the order given; the reason is one of this module's
            reason phrases (NO_LISTING, UNLISTED_SERIES, DEADLINE_UNREAD,
            SAME_DAY_DEADLINES, A_NOT_EARLIER, CANDLES_UNREAD,
            MINUTES_UNREAD, TRADES_UNREAD, LATER_UNREAD, NOT_TIME_SERIES,
            NO_TOP_ASKS, NO_CURRENT_QUOTE, QUOTES_MOVED, NO_FORECAST, SCORING_FAILED).
    """
    hour_ts: int
    scored: tuple[ScoredPair, ...]
    not_scored: tuple[tuple[str, str, str], ...]

    def reason_counts(self) -> dict[str, int]:
        """
        Count the pairs not scored by their reason.

        Returns:
            dict[str, int]: Reason -> how many pairs it held back, in the
                order each reason first came up.
        """
        counts: dict[str, int] = {}
        for _a, _b, reason in self.not_scored:
            counts[reason] = counts.get(reason, 0) + 1
        return counts


def _ticker(market: Any) -> str:
    """
    A market's ticker for the logs and the report.

    Args:
        market (Any): The market.

    Returns:
        str: Its ticker; "?" when it has none.
    """
    return str(getattr(market, "ticker", "?"))


def _score_one(pair: Any, model: LoadedModel, reads: CandleReads,
               series_categories: Mapping) -> ScoredPair | str:
    """
    Score one pair to buy or add to, or say why it is not scored.

    The tests that need no candles have already passed (score_pairs ran
    them before reading every pair's candles at once).

    Args:
        pair (Any): The pair (a scanner.CandidatePair).
        model (LoadedModel): The model.
        reads (CandleReads): The run's candle reads.
        series_categories (Mapping): Kalshi's list of series.

    Returns:
        ScoredPair | str: What it read for the pair; or the reason it is
            not scored.
    """
    # The pair's whole row at the scoring hour, built as the database builds one
    row = build_row(pair.market_a, pair.market_b, reads,
                    series_categories=series_categories, model=model)
    if isinstance(row, str):
        return row
    if not _current_quotes(row):
        return NO_CURRENT_QUOTE
    # The one 2-cent test: the row's four asks against the tops of the books
    # enrichment just read, never the average fills or the finder's quote
    if not config.quotes_held(row.row_quotes, pair.top_asks):
        return QUOTES_MOVED
    p = _forecast_one(model, row)
    if p is None:
        return NO_FORECAST
    # The size of the largest of the five moves the 2-cent test passed
    drift = config.quote_drift(row.row_quotes, pair.top_asks)
    return ScoredPair(
        ticker_a=_ticker(pair.market_a), ticker_b=_ticker(pair.market_b), p=p,
        row_mid_spread=row.values["gate_mid_spread"], live_mid_spread=pair.mid_spread,
        a_quote_age_h=row.values["a_quote_age_h"], b_quote_age_h=row.values["b_quote_age_h"],
        largest_drift=float(drift), add_on=pair.held is not None)


def _first_problem(pair: Any, series_categories: Mapping | None) -> str | None:
    """
    Run the tests on a pair to buy that need no candles.

    Args:
        pair (Any): The pair (a scanner.CandidatePair).
        series_categories (Mapping | None): Kalshi's list of series.

    Returns:
        str | None: The reason it is not scored; None when it passed.
    """
    if getattr(pair, "pair_type", None) != "time_series":
        return NOT_TIME_SERIES
    checked = _checked_pair(pair.market_a, pair.market_b, series_categories)
    if isinstance(checked, str):
        return checked
    if pair.top_asks is None:
        return NO_TOP_ASKS
    return None


def _read_extras(pairs: list, model: LoadedModel, reads: CandleReads) -> None:
    """
    Read what only some models need for the pairs, a few markets at a time.

    build_row would read the same one market after another; reading them here
    first is only faster. Whatever goes wrong here goes wrong again there,
    where it costs that pair its score.

    Args:
        pairs (list): The pairs to be scored.
        model (LoadedModel): The model.
        reads (CandleReads): The run's reads.
    """
    markets = [market for pair in pairs for market in (pair.market_a, pair.market_b)]
    if reads_minutes(model):
        reads.read_all(reads.minutes, markets)
    if reads_trades(model):
        reads.read_all(reads.trades, markets)
    if reads_later_deadlines(model):
        later = []
        for pair in pairs:
            try:
                later += [market for market, _deadline in reads.later(pair.market_b)]
            except Exception as exc:
                logger.debug("Model scoring: finding the later deadlines of %s raised %s: %s",
                             _ticker(pair.market_b), type(exc).__name__, exc)
        reads.read_all(reads.candles, later)


def score_pairs(client: Any, pairs: list, model: LoadedModel, *, now: datetime,
                series_categories: Mapping | None, reads: CandleReads | None = None
                ) -> tuple[list, ScoreReport]:
    """
    Give each priced pair the pinned model's chance of paying, when every test passes.

    The scorer of pairs a live run may buy or add to (scanner.CandidatePair,
    after enrichment has priced each from its order books and before the
    sizer). Add-on candidates (pair.held set) are scored the same way.
    Every pair keeps its place in the list; a pair is given a chance
    (dataclasses.replace(pair, model_p=p)) only when it passes every test,
    and every other pair's model_p is None, so the sizer leaves it out
    (strategy.pair_k). The tests, in order:

    - it is a time-series pair;
    - Kalshi's list of series was read and lists both contracts' series
      (with no list, no pair is scored and no candle is read);
    - both stated deadlines read, on different days, A's the earlier;
    - the tops of its books were read (pair.top_asks);
    - both contracts' candles were read (each market once per run, through
      reads, config.MODEL_SCORE_READ_WORKERS at a time, only for the pairs
      that passed the tests above), and so were their one-minute candles
      (which must end every hour on the hourly price, pair_features.minutes_complete),
      their trades and the candles of the
      contracts at later deadlines when the model reads columns made from them;
    - each contract has a current YES ask in its row (one no older than
      config.PAIR_FEATURE_MAX_CARRY_HOURS);
    - config.quotes_held passes for the row's four asks against pair.top_asks
      (never pA, nB, the average fills, or nA, the finder's quote);
    - the forecast is a finite number;
    - and nothing raised while it was scored (an error is caught for that
      pair alone, logged and counted).

    The row is the whole row (build_row), whatever columns the model reads,
    so these tests never depend on the model's own list of columns. main.py
    calls it in every run in model mode, after enrichment and before sizing.

    Args:
        client (Any): An authenticated KalshiClient for the production API.
        pairs (list): The priced pairs (scanner.CandidatePair).
        model (LoadedModel): The pinned model (load_pinned_model).
        now (datetime): The run's moment, with its time zone; the pairs are
            scored at scoring_hour(now).
        series_categories (Mapping | None): Kalshi's list of series
            (historical.load_series_categories); None when it was not read.
        reads (CandleReads | None): The run's candle reads, shared with its
            HeldScorer so each market is read once; a new one when None. A
            model that compares a pair with later deadlines needs one that
            was handed the run's markets (CandleReads.list_markets): without
            them it scores no pair.

    Returns:
        tuple[list, ScoreReport]: The pairs, in the same order, the scored
            ones with model_p set and every other with model_p None; and
            what was scored and why the rest were not.

    Raises:
        ValueError: If now has no time zone, reads is for another hour than
            scoring_hour(now), or config.MODEL_SCORE_READ_WORKERS is not a
            whole number of at least 1.
    """
    hour_ts = scoring_hour(now)
    if reads is None:
        reads = CandleReads(client, hour_ts)
    elif reads.hour_ts != hour_ts:
        raise ValueError(f"the candle reads are for the hour {reads.hour_ts}, not the "
                         f"scoring hour {hour_ts}")
    if series_categories is None:
        logger.warning("Model scoring: Kalshi's list of series was not read, so no pair is "
                       "scored this run")
    problems: list[str | None] = []
    for pair in pairs:
        try:
            problems.append(_first_problem(pair, series_categories))
        except Exception as exc:
            logger.warning("Model scoring: checking %s/%s raised %s: %s",
                           _ticker(getattr(pair, "market_a", None)),
                           _ticker(getattr(pair, "market_b", None)), type(exc).__name__, exc)
            problems.append(SCORING_FAILED)
    # One read per market of every pair still in the running, a few at a time
    running = [pair for pair, problem in zip(pairs, problems, strict=True) if problem is None]
    reads.read_all(reads.candles, (market for pair in running
                                   for market in (pair.market_a, pair.market_b)))
    _read_extras(running, model, reads)
    scored_pairs: list = []
    scored: list[ScoredPair] = []
    not_scored: list[tuple[str, str, str]] = []
    for pair, problem in zip(pairs, problems, strict=True):
        tickers = (_ticker(getattr(pair, "market_a", None)),
                   _ticker(getattr(pair, "market_b", None)))
        result: ScoredPair | str
        if problem is not None:
            result = problem
        else:
            try:
                result = _score_one(pair, model, reads, series_categories)
            except Exception as exc:
                logger.warning("Model scoring: scoring %s/%s raised %s: %s", *tickers,
                               type(exc).__name__, exc)
                result = SCORING_FAILED
        if isinstance(result, ScoredPair):
            scored.append(result)
            scored_pairs.append(dataclasses.replace(pair, model_p=result.p))
            continue
        not_scored.append((*tickers, result))
        if result not in (NO_LISTING, SCORING_FAILED):
            unread = result in (CANDLES_UNREAD, MINUTES_UNREAD, TRADES_UNREAD, LATER_UNREAD)
            logger.log(logging.WARNING if unread else logging.INFO,
                       "Model scoring: not scoring %s/%s: %s", *tickers, result)
        # Never a chance left over from anywhere else: an unscored pair has none
        scored_pairs.append(pair if getattr(pair, "model_p", None) is None
                            else dataclasses.replace(pair, model_p=None))
    report = ScoreReport(hour_ts=hour_ts, scored=tuple(scored), not_scored=tuple(not_scored))
    counts = "; ".join(f"{reason}: {count}" for reason, count in report.reason_counts().items())
    logger.info("Model scoring at %s UTC: %d pair(s) scored, %d not scored%s",
                datetime.fromtimestamp(hour_ts, tz=UTC).strftime("%Y-%m-%d %H:%M"),
                len(scored), len(not_scored), f" ({counts})" if counts else "")
    return scored_pairs, report


class HeldScorer:
    """
    The pinned model's scorer for one held pair, written for a live Kelly trim in model mode.

    seller._trim_one asks the scorer a live run hands plan_trims (none
    does only in model mode) for a scanner.HeldPair's score once that pair's own wait has
    passed, and trims the pair at the score's chance only when the score's
    four asks are within 2 cents of the books it then reads
    (config.quotes_held, run there). A HeldPair holds only tickers and
    sides, so the wording, event tickers and fee multipliers come from the
    run's market objects (markets_by_ticker). The pair is oriented as
    _trim_one orients it: the market whose YES is held is A. Its row is
    built by build_row, at the same hour and from the same candle reads as
    score_pairs (hand both the same CandleReads and each market is read
    once per run). main.py's production runs in model mode hand one to
    plan_trims.

    Attributes:
        reads (CandleReads): The candle reads it scores from.
    """

    def __init__(self, client: Any, model: LoadedModel, *, hour: int,
                 series_categories: Mapping | None, markets_by_ticker: Mapping,
                 reads: CandleReads | None = None) -> None:
        """
        Set up the scorer for one run.

        Args:
            client (Any): An authenticated KalshiClient for the production API.
            model (LoadedModel): The pinned model (load_pinned_model).
            hour (int): The scoring hour, in Unix seconds (scoring_hour of
                the run's moment).
            series_categories (Mapping | None): Kalshi's list of series;
                None when it was not read (then no pair is scored).
            markets_by_ticker (Mapping): The run's markets by ticker.
            reads (CandleReads | None): The run's candle reads, shared with
                score_pairs; a new one when None.

        Raises:
            ValueError: If reads is for another hour, or hour is not a
                whole number of seconds on the hour.
        """
        if reads is None:
            reads = CandleReads(client, hour)
            # A model may look among the run's markets for later deadlines
            reads.list_markets(markets_by_ticker.values())
        elif reads.hour_ts != hour:
            raise ValueError(f"the candle reads are for the hour {reads.hour_ts}, not the "
                             f"scoring hour {hour}")
        self.reads = reads
        self._model = model
        self._series_categories = series_categories
        self._markets = markets_by_ticker

    def __call__(self, pair: Any) -> config.ModelScore | str:
        """
        Score one held pair, or say why it has no score.

        Args:
            pair (Any): The held pair (scanner.HeldPair).

        Returns:
            config.ModelScore | str: The model's chance and the row's four
                asks (A's YES ask, A's NO ask, B's YES ask, B's NO ask); or
                the reason there is none: LONE_LEG, NOT_YES_AND_NO,
                MARKET_NOT_LISTED, one of build_row's reasons,
                NO_CURRENT_QUOTE, NO_FORECAST or SCORING_FAILED. Never
                raises.
        """
        try:
            return self._score(pair)
        except Exception as exc:
            logger.warning("Model scoring: scoring the held pair %r raised %s: %s",
                           getattr(pair, "sides", pair), type(exc).__name__, exc)
            return SCORING_FAILED

    def _score(self, pair: Any) -> config.ModelScore | str:
        """
        Score one held pair (the body of __call__, which catches any error).

        Args:
            pair (Any): The held pair.

        Returns:
            config.ModelScore | str: As __call__.
        """
        sides = tuple(pair.sides)
        if len(sides) == 1:
            return LONE_LEG
        by_side = {side: ticker for ticker, side in sides}
        if len(sides) != 2 or set(by_side) != {"yes", "no"}:
            return NOT_YES_AND_NO
        market_a = self._markets.get(by_side["yes"])
        market_b = self._markets.get(by_side["no"])
        if market_a is None or market_b is None:
            return MARKET_NOT_LISTED
        # The pair's whole row at the scoring hour; A is the market whose YES is held
        row = build_row(market_a, market_b, self.reads,
                        series_categories=self._series_categories, model=self._model)
        if isinstance(row, str):
            return row
        if not _current_quotes(row):
            return NO_CURRENT_QUOTE
        p = _forecast_one(self._model, row)
        if p is None:
            return NO_FORECAST
        return config.ModelScore(p=p, row_quotes=row.row_quotes)
