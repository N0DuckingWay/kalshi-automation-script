"""
File: model_accuracy_test.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Tests whether three changes to model training (CHANGES) make a model that
    forecasts better than Kalshi's own price. config.py has two of them on
    (starting from the price and calibrating on every event), so each change
    is added to a plain version with both of those turned off. A pair here is
    YES on contract A, whose wording states the earlier deadline, and NO on
    contract B; it pays $1 unless the event happens between the two
    deadlines.

    Run it from the top of the repository, after a training run or a full
    backtest has written the forecasts file, and only when no backtest is
    running: both are heavy, and it does not check for one.

        caffeinate -ims nice -n 10 python3 -m scripts.model_accuracy_test \\
            --db pair_data.sqlite --settings live_defaults.json \\
            --forecasts models/predictions.sqlite

    It does one of four things:
    - The main try (no option): trains today's models, the plain ones and the
      changed ones on the same past months, and scores them all on the same
      purchases, those the saved settings would have made with their single k.
      It says whether the changed random forest passes.
    - --average: only after the main try passed. Averages the four changed
      models, scores the average on the same purchases, and says whether to use
      it or keep the random forest.
    - --blend-only: trains nothing. Asks how much of the kept models' own
      opinion would have helped, for information only.
    - --new-since DAY: scores the changed random forest on events whose
      results came in after that day, the check a winner waits for. With
      --average it scores the average instead.

    It reads the three files and writes only to its own folder,
    config.MODEL_ACCURACY_TEST_DIR. It sends no request to Kalshi, changes no
    setting and saves no model.

Dependencies:
    kalshi_betting's backtester.py (the shared purchases and simple
    forecasts, the ones the Models page shows), config.py, model_lab.py
    (training, forecasting and the scores), model_wrappers.py (the last step
    --blend-only fits, and the plain average) and pair_features.py (when a
    stated deadline ends),
    plus numpy; and scripts/model_weight_test.py for what the two tests share
    (the copy of the database, the saved settings, the redrawing of events,
    the cash replay and the report's tables). Imported by nothing; tests load
    it from its path (tests/test_model_accuracy_test.py).

Notes:
    - The folder it writes to is ignored by git. settings.json, tries.json
      and main_try.json there name the user's own settings, and purchases.csv
      and purchases_average.csv list every purchase: keep all five out of
      anything public. The reports hold scores, never a setting.
    - A try is one way of training on one set of months, one last day of data
      and one set of saved rules for what to buy. Other saved rules pick
      other purchases, so running again on them is another try, and --average
      goes on only from a main try on the same ones.
    - Each month's forecasts are kept, so a run that was stopped carries on
      with what it had not finished. Ctrl-C stops it at once, together with
      the processes that train for it.
    - The main try's answer is kept in main_try.json, where --average reads
      whether it passed.
    - A yes can only come from the shared purchases. What a model would have
      bought itself can turn a yes into a no, never the other way round.
    - Only Today picks its models' settings, as the bot's training does
      (model_lab._fit, config.MODEL_TUNING_GRIDS). Every other version is
      built on the plain one, whose lists of settings to pick are empty.
"""
import argparse
import contextlib
import csv
import hashlib
import inspect
import json
import logging
import math
import multiprocessing
import os
import signal
import sqlite3
import sys
import time
import zipfile
from collections.abc import Iterable, Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from scripts import model_weight_test as weight_test

import kalshi_betting
from kalshi_betting import config, model_lab, model_wrappers, pair_db, pair_features

# ── The test's own numbers ────────────────────────────────────────────────────
# The months of the main try. December 2026 has too few finished pairs to test on
FIRST_MONTH = date(2026, 1, 1)
LAST_MONTH = date(2026, 11, 1)
# How many times the deciding model is trained, each time with another random
# seed (the first is the bot's own). A purchase's score is the average over them
SEED_COUNT = 5
# How many times the events are drawn again to see how far a score could move
DRAWS = 10_000
# How many tries the same past months can bear, and what has used some already.
# Every try is another chance to be lucky, so the 10% allowed for luck is shared
# between them
TRY_LIMIT = 6
EARLIER_TRIES = ("how much each training row counts (scripts/model_weight_test.py)",
                 "K by days between deadlines")
# The share of the draws a deciding range covers: all but one try's part, 1.67%
DECIDING_LEVEL = 1.0 - 0.10 / TRY_LIMIT
# The same for the profit check, which can only stop a winner
PROFIT_LEVEL = 0.90
# The fewest shared purchases a yes needs
MIN_PURCHASES = 100
# The fewest events a month's blend is fitted on
MIN_BLEND_EVENTS = 30
# How many purchases on newly settled events the later check waits for, and
# about how many new events that takes
NEW_PURCHASES = 75
NEW_EVENTS = 150
# How many months are trained at once. Each may need 2 GiB of memory or more
# (an estimate)
WORKERS = 2

# ── The versions ──────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Version:
    """
    One way of training the models.

    Attributes:
        label (str): Its name in the report.
        meaning (str): What it changes, for the report's reader.
        settings (dict): The training settings it changes: a field of
            model_lab._Constants -> its value.
    """
    label: str
    meaning: str
    settings: dict


TODAY = "today"
TOGETHER = "together"
PLAIN = "plain"
# What the plain version trains with: the two of CHANGES that config.py has on, turned
# off, and no settings to pick, so each model has those of config.MODEL_PARAMS. config.py's
# other settings, its reshaped inputs included, stay as they are
PLAIN_SETTINGS = {"price_start": False, "calibration": "newest_events",
                  "tuning_grids": {kind: {} for kind in config.MODEL_KINDS}}
# Each change to training that a try can hold, by its number in the report
CHANGES = {
    "price": Version(
        "Change 1 alone", "Each model starts from Kalshi's price and moves away from it only as "
        "far as past events say it should", {"price_start": True}),
    "events": Version(
        "Change 2 alone", "Each model is calibrated on every past event instead of the newest "
        "ones only", {"calibration": "all_events"}),
    "sized": Version(
        "Change 4 alone", "Each model uses simpler settings, chosen for the number of events "
        "instead of the number of hours", {"sized_to_events": True}),
}
# The model that decides, and the forecasts it must beat
DECIDER = "random_forest"
RIVALS = ("price", "month_k")
# The changed random forest, and the plain average of the four changed models,
# which must beat it too before it is used
FOREST_RUN = (TOGETHER, DECIDER)
AVERAGE_RUN = (TOGETHER, config.MODEL_AVERAGE_KIND)

# What the test leaves in its folder
FORECASTS_NAME = "forecasts"
NEW_FORECASTS_NAME = "forecasts_new_events"
PURCHASES_NAME = "purchases.csv"
AVERAGE_PURCHASES_NAME = "purchases_average.csv"
SETTINGS_NAME = "settings.json"
TRIES_NAME = "tries.json"
LOG_NAME = "test.log"
MAIN_REPORT = "main_try.md"
MAIN_ANSWER = "main_try.json"
AVERAGE_REPORT = "average.md"
BLEND_REPORT = "blend.md"
NEW_REPORT = "new_events.md"

ROOT = Path(__file__).resolve().parent.parent
_DAY = 86_400

logger = logging.getLogger("model_accuracy_test")

# One trained model's place in the results: (version, kind of model)
Run = tuple[str, str]


class AccuracyTestError(RuntimeError):
    """The test cannot go on; its message says why in plain words."""


def versions() -> dict[str, Version]:
    """
    List every version the main try trains, today's first.

    "Today" is config.py as it is. Every other version is built on the plain
    one (PLAIN_SETTINGS), so that each change is one difference from it: all of
    CHANGES together, the plain one itself, then each change alone.

    Returns:
        dict[str, Version]: By name, in the report's order.
    """
    together = {name: value for change in CHANGES.values()
                for name, value in change.settings.items()}
    return {TODAY: Version("Today", "The models as the bot trains them now", {}),
            TOGETHER: Version("Changes 1, 2 and 4 together", "The version that can win",
                              {**PLAIN_SETTINGS, **together}),
            PLAIN: Version("Plain", "Changes 1 and 2 turned off: each model does not start "
                           "from Kalshi's price and is calibrated on its newest events only. "
                           "No settings are picked for it either. "
                           "Every other version but Today adds changes to this one",
                           PLAIN_SETTINGS),
            **{name: replace(change, settings={**PLAIN_SETTINGS, **change.settings})
               for name, change in CHANGES.items()}}


def seeds_of(version: str, kind: str) -> int:
    """
    Say how many times one kind of model is trained in one version.

    Args:
        version (str): A name in versions().
        kind (str): One of config.MODEL_KINDS.

    Returns:
        int: SEED_COUNT for the deciding model, today's and all changes
            together; 1 for the ones that only explain the result.
    """
    return SEED_COUNT if kind == DECIDER and version in (TODAY, TOGETHER) else 1


# ── What the test reads ───────────────────────────────────────────────────────

def refuse_other_code() -> None:
    """
    Stop unless the bot's code and the shared test code sit in this script's own repository.

    Several copies of the repository can be on one computer, and testing
    another copy's training code would give a result about the wrong code.

    Raises:
        AccuracyTestError: If either was loaded from anywhere else.
    """
    for loaded in (kalshi_betting.__file__, weight_test.__file__):
        if Path(loaded).resolve().parent.parent != ROOT:
            raise AccuracyTestError(f"the bot's code was loaded from {Path(loaded).parent}, not "
                                    f"from {ROOT}: run this from the top of its own folder")


@dataclass(frozen=True)
class Inputs:
    """
    What every mode of the test starts from.

    Attributes:
        hours (model_lab.YardstickHours): The test hours, from the forecasts file.
        settings (config.LiveSettings): The saved settings, with no model.
        path (Path): The pair database.
        db (model_lab._Database): Its facts.
        index (np.ndarray): int64: each of hours' pairs' place in db.
        base (model_lab._Constants): Training's settings as config.py has them.
    """
    hours: "model_lab.YardstickHours"
    settings: config.LiveSettings
    path: Path
    db: "model_lab._Database"
    index: np.ndarray
    base: "model_lab._Constants"


def read_inputs(path: Path, forecasts: Path, saved: config.LiveSettings,
                kinds: Iterable[str] = ()) -> Inputs:
    """
    Read the pair database and the forecasts file, and check that they belong together.

    Args:
        path (Path): The pair database.
        forecasts (Path): The forecasts file a training run wrote.
        saved (config.LiveSettings): The saved settings, with no model.
        kinds (Iterable[str]): The kinds of model whose kept forecasts to read.

    Returns:
        Inputs: Both, and how their pairs match.

    Raises:
        AccuracyTestError: If the forecasts were made from another pair
            database, so the two would not agree on what was known when.
        model_lab.ModelLabError: If the forecasts file cannot be read.
    """
    # Training's own reader of the pair database, opened for reading only
    _, db = weight_test.database_facts(path)
    # Checks that the file is a forecasts file, and opens it for reading only
    conn = model_lab._open_predictions(forecasts)
    try:
        (built_at,) = conn.execute("SELECT value FROM meta WHERE key = ?",
                                   (model_lab._PREDICTIONS_META_BUILT_AT,)).fetchone() or ("",)
    finally:
        conn.close()
    if built_at != db.built_at:
        raise AccuracyTestError(
            f"the forecasts were made from a pair database built at {built_at or 'no known time'}, "
            f"not from this one, built at {db.built_at}. Train the models again "
            "(python3 -m kalshi_betting.model_lab), then run this again")
    # Every test hour with its pair's facts and its month's own k
    hours = model_lab.yardstick_hours(forecasts, kinds)
    place = {names: at for at, names in enumerate(zip(db.ticker_a, db.ticker_b, strict=True))}
    return Inputs(hours=hours, settings=saved, path=path, db=db,
                  index=np.array([place[names] for names in hours.tickers], dtype=np.int64),
                  # Training's settings, checked by training itself. The bot's own average
                  # is left out: it changes no model, and --average works out its own
                  base=replace(model_lab._constants_now(), equal_average=False))


def only(hours: "model_lab.YardstickHours", keep: np.ndarray) -> "model_lab.YardstickHours":
    """
    Keep some of the test hours.

    Args:
        hours (model_lab.YardstickHours): The hours.
        keep (np.ndarray): bool by hour.

    Returns:
        model_lab.YardstickHours: Those hours, with every pair, event and
            month still listed.
    """
    by_hour = {name: getattr(hours, name)[keep] for name in (
        "pair", "ts", "month", "group", "live_run", "paid", "break_even", "asks")}
    return replace(hours, **by_hour, forecasts={kind: told[keep] for kind, told
                                                in hours.forecasts.items()})


def in_months(hours: "model_lab.YardstickHours", first: date, last: date) -> np.ndarray:
    """
    Say which test hours fall in a span of tested months.

    Args:
        hours (model_lab.YardstickHours): The hours.
        first (date): The first month's first day.
        last (date): The last month's.

    Returns:
        np.ndarray: bool by hour.

    Raises:
        AccuracyTestError: If the forecasts file tested no month in the span.
    """
    wanted = [at for at, month in enumerate(hours.months) if first <= month <= last]
    if not wanted:
        raise AccuracyTestError(f"the forecasts file holds no tested month from {first:%B %Y} to "
                                f"{last:%B %Y}")
    return np.isin(hours.month, wanted)


# ── Training and forecasting, one month at a time ─────────────────────────────

@dataclass(frozen=True)
class Job:
    """
    One month's models still to be trained.

    Attributes:
        month (date): The month's first day.
        pair (np.ndarray): int64: each hour's pair, as a place in the database.
        ts (np.ndarray): int64: the hours to forecast, in Unix seconds.
        runs (tuple): One (version's name, kind of model, seeds, file, the
            file's key) for each.
    """
    month: date
    pair: np.ndarray
    ts: np.ndarray
    runs: tuple[tuple[str, str, int, Path, str], ...]


def forecast_month(path: Path, job: Job, base: "model_lab._Constants") -> list[str]:
    """
    Train one month's models and keep their forecasts for that month's live run hours.

    The models learn exactly as the bot's own training does, from pairs whose
    results were known before the month began.

    Args:
        path (Path): The database copy.
        job (Job): The month, its hours and its models.
        base (model_lab._Constants): The training settings.

    Returns:
        list[str]: What each version learned from, one plain line each.

    Raises:
        AccuracyTestError: If a model cannot be trained or gives a forecast
            that is not a number, or the database lacks one of the hours.
    """
    refuse_other_code()
    conn, db = weight_test.database_facts(path)
    # Every wanted hour's full list of model inputs, laid out as training lays them out
    inputs = np.empty((len(job.ts), len(db.columns)), dtype=np.float32)
    for index in np.unique(job.pair):
        rows = np.flatnonzero(job.pair == index)
        ts, snapshots = model_lab._pair_rows(conn, int(db.pair_id[index]),
                                             start_ts=int(job.ts[rows].min()),
                                             end_ts=int(job.ts[rows].max()) + 1)
        found = np.isin(ts, job.ts[rows])
        if found.sum() != len(rows):
            raise AccuracyTestError(f"the pair database lacks test hours of {db.ticker_a[index]} "
                                    "that the forecasts file holds")
        inputs[rows[np.argsort(job.ts[rows])]] = model_lab._inputs(
            db, np.full(len(rows), index, dtype=np.int64), snapshots[found])
    lines, draws, totals = [], {}, {}
    for version in dict.fromkeys(run[0] for run in job.runs):
        settings = replace(base, **versions()[version].settings)
        # Which pairs teach the month, its columns and its calibration groups
        plan = model_lab._plan(db, job.month, settings)
        try:
            # The rows this version learns from, and how much each counts
            training = model_lab._training_set(conn, db, plan, settings, draws, totals)
        except model_lab._Untrainable as exc:
            raise AccuracyTestError(f"{job.month:%B %Y}, {versions()[version].label}: {exc}"
                                    ) from exc
        for _, kind, seeds, file, key in (run for run in job.runs if run[0] == version):
            told = []
            for number in range(seeds):
                # Fit and calibrate the model, then ask it about the month
                model, _ = model_lab._fit(kind, training,
                                          replace(settings, seed=base.seed + number))
                told.append(model_lab._forecast(model, inputs[:, plan.column_index]))
            if not np.isfinite(told).all():
                raise AccuracyTestError(f"{job.month:%B %Y}, {versions()[version].label}: the "
                                        f"{config.MODEL_NAMES[kind]} model gave a forecast that "
                                        "is not a number")
            file.parent.mkdir(parents=True, exist_ok=True)
            partial = file.with_name(f"{file.name}.partial")
            with open(partial, "wb") as handle:
                np.savez(handle, key=np.array(key), told=np.array(told))
            partial.replace(file)
        held = int(training.held.sum())
        # With every event calibrating the model, none is kept back
        calibrated_on = (f"{held:,} kept back to calibrate on" if training.folds is None
                         else f"calibrated on every one, in {len(training.fold_k)} parts")
        lines.append(
            f"{job.month:%Y-%m}  {versions()[version].label}: {len(training.paid) - held:,} hours "
            f"learned from, {calibrated_on}"
            + ("" if training.calibrated else f"; NOT calibrated: {training.why_uncalibrated}"))
    return lines


def model_key(month: date, version: Version, kind: str, seeds: int, hours_digest: str,
              database_digest: str, base: "model_lab._Constants") -> str:
    """
    Fingerprint everything one month's kept forecasts depend on.

    Args:
        month (date): The month's first day.
        version (Version): How the models are trained.
        kind (str): The kind of model.
        seeds (int): How many times it is trained.
        hours_digest (str): The fingerprint of the hours it forecasts.
        database_digest (str): The database copy's SHA-256.
        base (model_lab._Constants): The training settings.

    Returns:
        str: SHA-256 hex. It changes with any of these, a library version,
            the bot's training code or the code above that trains, never with
            how purchases are picked or scored.
    """
    digest = hashlib.sha256()
    package = Path(kalshi_betting.__file__).resolve().parent
    for name in ("config", "model_lab", "model_live", "model_wrappers", "pair_db",
                 "pair_features"):
        digest.update((package / f"{name}.py").read_bytes())
    digest.update(inspect.getsource(forecast_month).encode())
    facts = [month.isoformat(), kind, seeds, hours_digest, database_digest,
             repr(replace(base, **version.settings)),
             # The versions of the libraries that train the models
             sorted(config.installed_model_libraries().items())]
    digest.update(json.dumps(facts).encode())
    return digest.hexdigest()


def kept_forecasts(file: Path, key: str) -> np.ndarray | None:
    """
    Read one model's kept forecasts for a month, if they still fit.

    Args:
        file (Path): Their file.
        key (str): The fingerprint it must hold.

    Returns:
        np.ndarray | None: One row per seed and one column per hour; None
            when there is no such file, it cannot be read or it was made from
            anything else.
    """
    try:
        with np.load(file) as held:
            return held["told"] if str(held["key"]) == key else None
    except (OSError, ValueError, KeyError, EOFError, zipfile.BadZipFile):
        return None


def make_forecasts(inputs: Inputs, hours: "model_lab.YardstickHours", wanted: Mapping[Run, int],
                   folder: Path, digest: str, workers: int) -> dict[Run, np.ndarray]:
    """
    Get every wanted model's forecast of every hour, training what no earlier run left.

    Args:
        inputs (Inputs): What the test reads.
        hours (model_lab.YardstickHours): The live run hours to forecast.
        wanted (Mapping[Run, int]): (version, kind) -> how many seeds.
        folder (Path): Where the kept forecasts are.
        digest (str): The database copy's SHA-256.
        workers (int): How many months to train at once. The forecasts do
            not depend on it.

    Returns:
        dict[Run, np.ndarray]: One row per seed and one column per hour, as
            the models gave them (within_bounds holds them as model mode does).

    Raises:
        AccuracyTestError: If a month cannot be trained (forecast_month), or
            its forecasts, just kept, cannot be read back.
        KeyboardInterrupt: If Ctrl-C is pressed. The processes that train
            other months are ended first, as they are after an error.
    """
    jobs, places = [], {}
    for number in np.unique(hours.month):
        month, rows = hours.months[number], np.flatnonzero(hours.month == number)
        pair, ts = inputs.index[hours.pair[rows]], hours.ts[rows]
        hours_digest = hashlib.sha256(pair.tobytes() + ts.tobytes()).hexdigest()
        runs = tuple(
            (version, kind, seeds, folder / f"{month:%Y-%m}" / f"{version}-{kind}-{seeds}.npz",
             model_key(month, versions()[version], kind, seeds, hours_digest, digest, inputs.base))
            for (version, kind), seeds in wanted.items())
        places[month] = rows, runs
        waiting = tuple(run for run in runs if kept_forecasts(run[3], run[4]) is None)
        if waiting:
            jobs.append(Job(month=month, pair=pair, ts=ts, runs=waiting))
        logger.info("%s  %d of %d models kept from an earlier run", f"{month:%Y-%m}",
                    len(runs) - len(waiting), len(runs))
    began = time.monotonic()

    def finished(month: date, lines: list[str]) -> None:
        """
        Log one trained month and how long the training has taken so far.

        Args:
            month (date): The month's first day.
            lines (list[str]): What its training has to say, a line each.
        """
        for line in lines:
            logger.info("%s", line)
        logger.info("%s  done, %.0f minutes in", f"{month:%Y-%m}",
                    (time.monotonic() - began) / 60)

    if workers < 2 or len(jobs) < 2:
        for job in jobs:
            finished(job.month, forecast_month(inputs.path, job, inputs.base))
    else:
        # Fresh processes, never forked ones: the libraries run threads of their own
        pool = ProcessPoolExecutor(min(workers, len(jobs)),
                                   mp_context=multiprocessing.get_context("spawn"))
        # A process started while Ctrl-C is ignored never acts on one, so the children leave it
        # to this process, which ends them below
        usual = signal.signal(signal.SIGINT, signal.SIG_IGN)

        def first_press(number: int, frame: object) -> None:
            """
            Ignore any later Ctrl-C, then do what a Ctrl-C usually does.

            A second one could cut the ending of the children short, and
            leave them running with this process waiting for them.

            Args:
                number (int): The signal's number.
                frame (object): Where this process was.
            """
            signal.signal(signal.SIGINT, signal.SIG_IGN)
            usual(number, frame)

        try:
            running = {pool.submit(forecast_month, inputs.path, job, inputs.base): job.month
                       for job in jobs}
            # Left ignored if whatever started this script had it ignored
            if callable(usual):
                signal.signal(signal.SIGINT, first_press)
            for done in as_completed(running):
                finished(running[done], done.result())
        finally:
            # Every month is done, one failed or Ctrl-C was pressed. Ending the children at once
            # loses no kept model: a file gets its name only when it is whole. The next run
            # trains what they had not finished
            signal.signal(signal.SIGINT, signal.SIG_IGN)
            for child in multiprocessing.active_children():
                child.kill()
            pool.shutdown(cancel_futures=True)
            signal.signal(signal.SIGINT, usual)
    told = {run: np.empty((seeds, len(hours.ts))) for run, seeds in wanted.items()}
    for month, (rows, runs) in places.items():
        for version, kind, _, file, key in runs:
            found = kept_forecasts(file, key)
            if found is None:
                raise AccuracyTestError(f"{month:%B %Y}'s forecasts could not be read back from "
                                        f"{file}")
            told[(version, kind)][:, rows] = found
    return told


def within_bounds(told: Mapping[Run, np.ndarray]) -> dict[Run, np.ndarray]:
    """
    Hold every chance within config.MODEL_PROBABILITY_BOUNDS, as model mode holds it.

    Args:
        told (Mapping[Run, np.ndarray]): Each model's forecasts.

    Returns:
        dict[Run, np.ndarray]: The same, none below or above the bounds.
    """
    return {run: np.clip(chances, *config.MODEL_PROBABILITY_BOUNDS)
            for run, chances in told.items()}


def with_average(told: Mapping[Run, np.ndarray]) -> dict[Run, np.ndarray]:
    """
    Add the plain average of the four changed models, seed by seed.

    Each seed's four models are averaged as a final file of the average
    does it, before any chance is held within the bounds.

    Args:
        told (Mapping[Run, np.ndarray]): The four's forecasts, as
            make_forecasts gives them, one row per seed.

    Returns:
        dict[Run, np.ndarray]: The same, then AVERAGE_RUN's.
    """
    four = [told[(TOGETHER, kind)] for kind in config.MODEL_KINDS]
    # The bot's own way of averaging, which its saved file uses too
    return {**told, AVERAGE_RUN: model_wrappers.plain_average(four)}


# ── Scoring ───────────────────────────────────────────────────────────────────

def range_of(score: "weight_test.Drawn", level: float) -> "weight_test.Range":
    """
    Give a score the range the middle part of its draws falls in.

    Args:
        score (weight_test.Drawn): The score and its value in every draw.
        level (float): The share of the draws to cover, 0 to 1.

    Returns:
        weight_test.Range: The range; with no ends when some draw held no
            purchase to work it out from.
    """
    value, drawn = score
    if not np.isfinite(drawn).all():
        return weight_test.Range(value)
    low, high = np.quantile(drawn, ((1 - level) / 2, (1 + level) / 2))
    return weight_test.Range(value, float(low), float(high))


def events_of(hours: "model_lab.YardstickHours", *purchases: np.ndarray) -> "weight_test.Events":
    """
    Draw the events of some purchases again, DRAWS times.

    Pairs on one event settle together, so whole events are drawn.

    Args:
        hours (model_lab.YardstickHours): The hours.
        *purchases (np.ndarray): Places in hours, one array per set bought.

    Returns:
        weight_test.Events: The events and their draws.
    """
    bought = np.zeros(len(hours.ts), dtype=bool)
    bought[np.concatenate(purchases)] = True
    return weight_test.Events(SimpleNamespace(event=hours.group), bought, DRAWS)


@dataclass(frozen=True)
class Scores:
    """
    One forecast's scores on the shared purchases, averaged over its seeds.

    Attributes:
        log_loss (float): Its log loss; lower is better.
        brier (float): Its average squared miss; lower is better.
        ranking (float | None): Its accuracy ratio: 1 when every pair that
            paid was ranked above every one that lost, 0 for a coin; None
            when every pair had one result.
        average_gap (float): Its average forecast less the share that paid.
        against (dict[object, weight_test.Range]): Each rival -> its log loss
            less theirs, below 0 when it did better.
    """
    log_loss: float
    brier: float
    ranking: float | None
    average_gap: float
    against: dict[object, "weight_test.Range"]


def score_all(hours: "model_lab.YardstickHours", chances: Mapping[object, np.ndarray],
              bought: np.ndarray, rivals: Sequence[object] = RIVALS) -> dict[object, Scores]:
    """
    Score every forecast on the same purchases.

    A purchase's score is averaged over the seeds first, so each purchase has
    one score, and whole events are then drawn again.

    Args:
        hours (model_lab.YardstickHours): The hours.
        chances (Mapping): Name -> its forecasts, one row per seed and one
            column per hour. It must hold every rival.
        bought (np.ndarray): The purchases, as places in hours.
        rivals (Sequence[object]): The forecasts each one is compared with.

    Returns:
        dict: Name -> its scores.
    """
    paid = hours.paid[bought]
    held = {name: np.clip(told[:, bought], *config.MODEL_PROBABILITY_BOUNDS)
            for name, told in chances.items()}
    # Each purchase's log loss: minus the log of the chance given to what happened
    losses = {name: weight_test.log_loss(told, paid).mean(axis=0) for name, told in held.items()}
    events = events_of(hours, bought)
    found = {}
    for name, told in held.items():
        # Training's own rule for how well a forecast ranks the pairs (0.5 is a coin)
        areas = [model_lab._auc(chance[bought], paid == 1) for chance in chances[name]]
        found[name] = Scores(
            log_loss=float(losses[name].mean()), brier=float(((told - paid) ** 2).mean()),
            ranking=None if None in areas else float(2 * np.mean(areas) - 1),
            average_gap=float(told.mean() - paid.mean()),
            against={rival: range_of(events.mean(bought, losses[name] - losses[rival]),
                                     DECIDING_LEVEL) for rival in rivals})
    return found


@dataclass(frozen=True)
class Own:
    """
    What one model would have bought itself, within the saved rules.

    Attributes:
        purchases (list[np.ndarray]): Each seed's, as places in the hours.
        profit (weight_test.Range): Its profit for each dollar spent, after
            fees, averaged over the seeds.
        against (weight_test.Range): That less the shared purchases' profit.
        cash (float): What the cash replay ends with, averaged over the seeds.
    """
    purchases: list[np.ndarray]
    profit: "weight_test.Range"
    against: "weight_test.Range"
    cash: float


def own_purchases(hours: "model_lab.YardstickHours", settings: config.LiveSettings,
                  told: np.ndarray, shared: np.ndarray, rows: "weight_test.Rows") -> Own:
    """
    Pick what a model would have bought with its own forecasts, and what that earned.

    Everything but the chance is as for the shared purchases: one per event,
    within the saved rules.

    Args:
        hours (model_lab.YardstickHours): The hours.
        settings (config.LiveSettings): The saved settings.
        told (np.ndarray): Its forecasts, one row per seed.
        shared (np.ndarray): The shared purchases.
        rows (weight_test.Rows): The hours, as the cash replay reads them.

    Returns:
        Own: Its purchases and their figures.
    """
    from kalshi_betting import backtester
    # The one picker of the test's purchases, with this model's own chance
    bought = [backtester.yardstick_purchases(hours, settings, chance=chance) for chance in told]
    events = events_of(hours, shared, *bought)
    earned = hours.paid / hours.break_even - 1
    # Each set's profit per dollar, in the test and in every draw
    base, *sets = [events.mean(places, earned[places]) for places in (shared, *bought)]
    profit = weight_test.average(sets)
    return Own(
        purchases=bought, profit=range_of(profit, PROFIT_LEVEL),
        against=range_of((profit[0] - base[0], profit[1] - base[1]), PROFIT_LEVEL),
        # A starting sum followed through the purchases, sized as the bot sizes them
        cash=float(np.mean([weight_test.replay(rows, chance, places, settings.size_cap)
                            for chance, places in zip(told, bought, strict=True)])))


def rows_of(hours: "model_lab.YardstickHours") -> "weight_test.Rows":
    """
    Lay the test hours out as the weighting test's cash replay reads them.

    Args:
        hours (model_lab.YardstickHours): The hours.

    Returns:
        weight_test.Rows: The same hours.
    """
    yes_a, _, yes_b, no_b = hours.asks.T
    # When contract B's stated deadline ends; never its recorded close, which
    # can give the result away
    ends = np.array([pair_features.deadline_end_ts(date.fromordinal(int(day)))
                     for day in hours.deadline_b], dtype=np.int64)
    return weight_test.Rows(
        pair=hours.pair, ts=hours.ts, event=hours.group, gap=yes_b - yes_a,
        mid=np.full(len(hours.ts), np.nan), cost=yes_a + no_b,
        fee=hours.break_even - yes_a - no_b, break_even=hours.break_even,
        days=np.maximum(1, (ends[hours.pair] - hours.ts) // _DAY), paid=hours.paid,
        known_ts=hours.label_known_ts[hours.pair])


# ── The answer ────────────────────────────────────────────────────────────────

def reasons_against(scores: Scores, own: Own, purchases: int, tries: int) -> list[str]:
    """
    List every rule a version breaks. It passes only when there is none.

    Args:
        scores (Scores): Its scores on the shared purchases.
        own (Own): What it would have bought itself.
        purchases (int): How many shared purchases there are.
        tries (int): How many tries have now been used, this one included.

    Returns:
        list[str]: One plain sentence for each rule it breaks.
    """
    found = []
    if purchases < MIN_PURCHASES:
        found.append(f"There are {purchases:,} purchases to score it on, and it needs "
                     f"{MIN_PURCHASES}.")
    for rival, name in zip(RIVALS, ("Kalshi's price", "the monthly k"), strict=True):
        told = scores.against[rival]
        if not told.worse:
            found.append(f"It did not clearly beat {name}: the whole range of the difference in "
                         "log loss must be below 0, and it is "
                         f"{weight_test.shown_range(told, '+.4f')}.")
    if own.against.low is None:
        found.append("It would have bought too little itself to compare its profit.")
    elif own.against.worse:
        found.append("Its own purchases earned clearly less for each dollar than the shared ones.")
    if tries > TRY_LIMIT:
        found.append(f"This is try {tries} on the same months, and they can bear {TRY_LIMIT}.")
    return found


def picking_rules(settings: config.LiveSettings) -> dict:
    """
    List the saved rules that pick the purchases every forecast is scored on.

    They are all that backtester.yardstick_purchases reads of the settings.
    They name the user's own settings, so they go only into the private files
    of the test's folder, never into a report.

    Args:
        settings (config.LiveSettings): The saved settings.

    Returns:
        dict: Values JSON can hold, under settings.json's names, each list of
            excluded names in alphabetical order.
    """
    # The names and values settings.json has
    saved = weight_test.settings_record(settings)
    return {**{name: saved[name] for name in ("one_k", "gap_limits", "tier_floors",
                                              "skip_if_closing_within_days")},
            **{name: sorted(saved[name]) for name in ("excluded_categories", "excluded_tags")}}


def try_facts(name: str, inputs: Inputs, months: Sequence[date]) -> dict:
    """
    List what makes a try the one it is.

    Args:
        name (str): "main" or "average".
        inputs (Inputs): What the test reads.
        months (Sequence[date]): The months tested.

    Returns:
        dict: Its name, months, last day of data, training settings and saved
            rules for what to buy. It names the user's own settings: for
            tries.json and main_try.json, never for a report.
    """
    training = replace(inputs.base, **versions()[TOGETHER].settings)
    # Reshaped inputs are named only when they are on, with all that decides how: a try
    # kept without them then stays the same try
    reshaped = {"reshaped_inputs": model_lab._reshape_facts()} if training.reshaped_inputs else {}
    return {"try": name, "months": [f"{months[0]:%Y-%m}", f"{months[-1]:%Y-%m}"],
            "last_day_of_data": inputs.db.data_through.isoformat(),
            "training": repr(training).replace(", reshaped_inputs=False", ""), **reshaped,
            # The columns the models also read as stored, named one by one: models that
            # read another list, or none of them, are another try
            "kept_as_stored": list(pair_features.KEPT_AS_STORED_COLUMNS),
            # What the last step reads from config.py for itself
            "last_step": [config.MODEL_LAST_STEP_PULL, config.MODEL_LEAST_SLOPE,
                          *config.MODEL_PROBABILITY_BOUNDS],
            "saved_rules": picking_rules(inputs.settings)}


def check_main_try(folder: Path, facts: dict, digest: str) -> None:
    """
    Stop unless the main try passed on these months, data, training and saved rules.

    The average is only worth a try of its own on top of a model that beat
    the price.

    Args:
        folder (Path): The test's folder.
        facts (dict): The main try's facts, as they would be now (try_facts).
        digest (str): The database copy's SHA-256.

    Raises:
        AccuracyTestError: If it has no answer yet, was another try or did
            not pass.
    """
    try:
        answer = json.loads((folder / MAIN_ANSWER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        answer = {}
    if answer.get("facts") != facts or answer.get("database") != digest:
        raise AccuracyTestError(
            "the average is tried only after the main try has passed on the same months, the same "
            "data and the same saved rules for what to buy, and that has not been run. Run this "
            "command without --average first")
    if answer.get("passed") is not True:
        raise AccuracyTestError(
            "the main try did not pass, so the average is not tried. Keep the simple rule: "
            "trade with your k, not with a model")


def count_tries(folder: Path, facts: dict) -> int:
    """
    Record this try and count how many the same past months have now had.

    Args:
        folder (Path): The test's folder.
        facts (dict): What makes this try the one it is. The same facts again
            are the same try, not another.

    Returns:
        int: The tries used: EARLIER_TRIES and each different one recorded here.
    """
    file = folder / TRIES_NAME
    tries = json.loads(file.read_text(encoding="utf-8")) if file.exists() else []
    if facts not in tries:
        tries.append(facts)
        file.write_text(json.dumps(tries, indent=2) + "\n", encoding="utf-8")
    return len(EARLIER_TRIES) + len(tries)


# ── What is written ───────────────────────────────────────────────────────────

def name_of(forecast: object) -> str:
    """
    Name a forecast for the report.

    Args:
        forecast (object): One of config.MODEL_YARDSTICK_NAMES' keys, or a Run.

    Returns:
        str: Its name.
    """
    if isinstance(forecast, tuple):
        version, kind = forecast
        return f"{versions()[version].label}: {config.MODEL_NAMES[kind]}"
    return config.MODEL_YARDSTICK_NAMES[forecast]


def scores_lines(scores: Mapping[object, Scores], rivals: Sequence[object] = RIVALS) -> list[str]:
    """
    Lay out every forecast's scores on the shared purchases.

    Args:
        scores (Mapping[object, Scores]): score_all's answer.
        rivals (Sequence[object]): The forecasts each one was compared with.

    Returns:
        list[str]: A Markdown table's lines.
    """
    def cells(told: "weight_test.Range") -> str:
        """
        Write a difference and its range.

        Args:
            told (weight_test.Range): Both.

        Returns:
            str: "+0.0123 (+0.0100 to +0.0150)".
        """
        return (f"{weight_test.shown(told.value, '+.4f')} "
                f"({weight_test.shown_range(told, '+.4f')})")

    headings = {"price": "Against the price", "month_k": "Against the monthly k",
                FOREST_RUN: "Against the random forest"}
    return weight_test.table(
        ["Forecast", "Log loss", *(headings[rival] for rival in rivals), "Brier score",
         "Ranking", "Forecast − result, points"],
        ([name_of(name), f"{one.log_loss:.4f}",
          *("–" if name == rival else cells(one.against[rival]) for rival in rivals),
          f"{one.brier:.4f}", weight_test.shown(one.ranking, "+.2f"),
          f"{one.average_gap * 100:+.1f}"] for name, one in scores.items()))


def tries_line(tries: int) -> str:
    """
    Say how many tries the same past months have had.

    Args:
        tries (int): The tries used, this one included.

    Returns:
        str: A sentence.
    """
    return (f"Tries used so far on these months: {tries} of {TRY_LIMIT}: "
            f"{', '.join(EARLIER_TRIES)}, and {tries - len(EARLIER_TRIES)} here.")


def own_lines(own: Mapping[Run, Own], purchases: int, shared_profit: float, shared_cash: float
              ) -> list[str]:
    """
    Lay out what each model would have bought itself, below the shared purchases.

    Args:
        own (Mapping[Run, Own]): Each model's purchases and their figures.
        purchases (int): How many shared purchases there are.
        shared_profit (float): Their profit per dollar.
        shared_cash (float): What the cash replay of them ends with.

    Returns:
        list[str]: The section's Markdown lines.
    """
    shown, shown_range = weight_test.shown, weight_test.shown_range
    return ["## What each model would have bought itself", "",
            "The same rules, with the model's own chance in place of your k's. This can stop a "
            "winner, never make one. Profit is for each dollar spent, after fees, and its ranges "
            f"cover {PROFIT_LEVEL:.0%} of the redraws. The last column follows "
            f"${weight_test.START_CASH:,.0f} through the purchases, sized as the bot sizes them, "
            "with no limit on how many contracts were for sale.", "",
            *weight_test.table(
                ["Picked by", "Purchases", "Profit per $1", "Against the shared ones",
                 "Cash at the end"],
                [["Your saved k (the shared ones)", f"{purchases:,}",
                  shown(shared_profit, "+.1%"), "–", f"${shared_cash:,.0f}"],
                 *([name_of(run), f"{np.mean([len(one) for one in found.purchases]):,.0f}",
                    f"{shown(found.profit.value, '+.1%')} "
                    f"({shown_range(found.profit, '+.1%')})",
                    f"{shown(found.against.value, '+.1%')} "
                    f"({shown_range(found.against, '+.1%')})", f"${found.cash:,.0f}"]
                   for run, found in own.items())])]


def main_report(*, scores: Mapping[object, Scores], rest: Mapping[object, Scores] | None,
                own: Mapping[Run, Own], shared_profit: float, shared_cash: float,
                against: Sequence[str], purchases: int, first_hour: int, months: Sequence[date],
                tries: int, facts: Mapping[str, str], today: date) -> str:
    """
    Write the main try's report.

    Args:
        scores (Mapping[object, Scores]): Every forecast's scores.
        rest (Mapping[object, Scores] | None): The same without the first
            hour's purchases; None when fewer than two are left.
        own (Mapping[Run, Own]): What each model would have bought itself.
        shared_profit (float): The shared purchases' profit per dollar.
        shared_cash (float): What the cash replay of them ends with.
        against (Sequence[str]): Why it does not pass; empty when it does.
        purchases (int): How many shared purchases there are.
        first_hour (int): How many of them fall in the test's first hour.
        months (Sequence[date]): The months tested.
        tries (int): The tries used, this one included.
        facts (Mapping[str, str]): What the test ran on.
        today (date): The day of this run, which the later check needs.

    Returns:
        str: Markdown.
    """
    passed = not against
    lines = ["# Do the changed models beat Kalshi's price?", "",
             "**Yes: the random forest with changes 1, 2 and 4 passes.**" if passed else
             "**No. Keep the simple rule: trade with your k, not with a model.**", "",
             *(f"- {reason}" for reason in against), *([""] if against else [])]
    if passed:
        lines += ["It covers only pairs your saved rules would buy, so trade it only with Model "
                  f"rules on \"My rules\". First wait for about {NEW_EVENTS} newly settled events, "
                  f"roughly {NEW_PURCHASES} purchases, and check it on those by adding "
                  f"`--new-since {today}` to this command.", "",
                  "Before that, the average of the four changed models may be tried, by adding "
                  "`--average` to this command. That is another try.", ""]
    else:
        lines += ["That is the expected answer. On made-up data with about 150 purchases, even a "
                  "model that knew something modest the price missed passed only about 6 times in "
                  "100.", ""]
    lines += [tries_line(tries),
              f"Tested on {months[0]:%B %Y} to {months[-1]:%B %Y}, on {purchases:,} purchases.", "",
              "## On the shared purchases", "",
              "Your saved settings with their single k picked these purchases, one for each event, "
              "so every forecast is scored on the same ones. Log loss decides, and lower is "
              "better. A difference below 0 beat that forecast. Its range, in brackets, is the "
              f"middle {DECIDING_LEVEL:.2%} of {DRAWS:,} redraws of whole events. The deciding "
              f"model and today's are the average of {SEED_COUNT} trainings each.", "",
              *scores_lines(scores),
              *(f"- **{version.label}:** {version.meaning}." for version in versions().values()),
              "", "## Without the first hour", "",
              f"{first_hour:,} of the purchases were made in the test's first live run hour, when "
              "every event already running could be bought at once. These scores leave them out.",
              "", *(scores_lines(rest) if rest else ["Fewer than two purchases are left.", ""]),
              *own_lines(own, purchases, shared_profit, shared_cash),
              "## What it ran on", "",
              *weight_test.table(["Fact", "Value"], facts.items())]
    return "\n".join(lines)


def average_report(*, scores: Mapping[object, Scores], own: Mapping[Run, Own],
                   shared_profit: float, shared_cash: float, against: Sequence[str],
                   purchases: int, months: Sequence[date], tries: int,
                   facts: Mapping[str, str], today: date) -> tuple[str, str]:
    """
    Decide between the average and the random forest, and write the report.

    The average must pass the main try's rules and clearly beat the changed
    random forest as well: the whole range of their difference must be below
    zero.

    Args:
        scores (Mapping[object, Scores]): Every forecast's scores, compared
            with RIVALS and FOREST_RUN.
        own (Mapping[Run, Own]): What each model would have bought itself.
        shared_profit (float): The shared purchases' profit per dollar.
        shared_cash (float): What the cash replay of them ends with.
        against (Sequence[str]): The rules the average breaks.
        purchases (int): How many shared purchases there are.
        months (Sequence[date]): The months tested.
        tries (int): The tries used, this one included.
        facts (Mapping[str, str]): What the test ran on.
        today (date): The day of this run, which the later check needs.

    Returns:
        tuple[str, str]: The answer in a line, and the report in Markdown.
    """
    beside = scores[AVERAGE_RUN].against[FOREST_RUN]
    told = weight_test.shown_range(beside, "+.4f")
    if not against and beside.worse:
        answer = "use the average of the four changed models"
        lines = ["**Use the average.** It passes, and it clearly beat the random forest: the whole "
                 f"range of the difference in log loss is below 0, {told}.", "",
                 "It covers only pairs your saved rules would buy, so trade it only with Model "
                 f"rules on \"My rules\". First wait for about {NEW_EVENTS} newly settled events, "
                 f"roughly {NEW_PURCHASES} purchases, and check it on those by adding "
                 f"`--new-since {today}` to this command.", ""]
    else:
        answer = "keep the changed random forest"
        lines = ["**Keep the random forest.** The average "
                 + ("does not pass." if against else "passes, but it did not clearly beat the "
                    "random forest: the whole range of the difference in log loss must be below "
                    f"0, and it is {told}."), "",
                 *(f"- {reason}" for reason in against), *([""] if against else [])]
    return answer, "\n".join([
        "# Is the average of the four models better still?", "", *lines, tries_line(tries),
        f"Tested on {months[0]:%B %Y} to {months[-1]:%B %Y}, on {purchases:,} purchases, the main "
        "try's own.", "", "## On the shared purchases", "",
        f"Each of the four models was trained {SEED_COUNT} times, and each average is made from "
        "the four trained with the same seed. A difference below 0 beat that forecast. Its range, "
        f"in brackets, is the middle {DECIDING_LEVEL:.2%} of {DRAWS:,} redraws of whole events.",
        "", *scores_lines(scores, (*RIVALS, FOREST_RUN)),
        *own_lines(own, purchases, shared_profit, shared_cash), "## What it ran on", "",
        *weight_test.table(["Fact", "Value"], facts.items())])


def write_purchases(path: Path, hours: "model_lab.YardstickHours",
                    chances: Mapping[object, np.ndarray],
                    sets: Mapping[str, np.ndarray]) -> None:
    """
    Save every purchase with every forecast of it, so a person can check the scores.

    Args:
        path (Path): The file (.csv).
        hours (model_lab.YardstickHours): The hours.
        chances (Mapping[object, np.ndarray]): Every forecast, one row per seed.
        sets (Mapping[str, np.ndarray]): Who picked them -> the purchases.
    """
    columns = [("-".join(name) if isinstance(name, tuple) else name, number, told)
               for name, rows in chances.items() for number, told in enumerate(rows, 1)]
    with open(path, "w", newline="", encoding="utf-8") as handle:
        out = csv.writer(handle)
        out.writerow(["picked_by", "hour_utc", "ts", "event", "contract_a", "contract_b",
                      "break_even", "paid", *(f"p_{name}_{number}" for name, number, _ in columns)])
        for picked_by, places in sets.items():
            for at in places.tolist():
                out.writerow([
                    picked_by, f"{datetime.fromtimestamp(int(hours.ts[at]), UTC):%Y-%m-%d %H:%M}",
                    int(hours.ts[at]), hours.groups[hours.group[at]],
                    *hours.tickers[hours.pair[at]], repr(float(hours.break_even[at])),
                    int(hours.paid[at]), *(repr(float(told[at])) for _, _, told in columns)])


# ── The main try ──────────────────────────────────────────────────────────────

def live_hours(inputs: Inputs, first: date, last: date) -> "model_lab.YardstickHours":
    """
    Keep the hours of a span of months at which a scheduled live run starts.

    Args:
        inputs (Inputs): What the test reads.
        first (date): The first month's first day.
        last (date): The last month's.

    Returns:
        model_lab.YardstickHours: Those hours.
    """
    return only(inputs.hours, in_months(inputs.hours, first, last) & inputs.hours.live_run)


def simple_forecasts(hours: "model_lab.YardstickHours", settings: config.LiveSettings
                     ) -> dict[object, np.ndarray]:
    """
    Work out Kalshi's price, the monthly k and the saved k as forecasts of each hour.

    Args:
        hours (model_lab.YardstickHours): The hours.
        settings (config.LiveSettings): The saved settings.

    Returns:
        dict[object, np.ndarray]: Each one's name -> its chances, as one row.
    """
    from kalshi_betting import backtester
    # The same simple forecasts the Models page shows
    simple = backtester.yardstick_forecasts(replace(hours, forecasts={}),
                                            settings.interval_discount)
    return {name: chance[np.newaxis] for name, chance in simple.items()}


def shared_purchases(hours: "model_lab.YardstickHours", settings: config.LiveSettings,
                     among: np.ndarray | None = None) -> np.ndarray:
    """
    Pick the purchases every forecast is scored on: the saved settings' own.

    Args:
        hours (model_lab.YardstickHours): The hours.
        settings (config.LiveSettings): The saved settings.
        among (np.ndarray | None): bool by hour: only these are looked at.

    Returns:
        np.ndarray: int64 places in hours, one per event at most.

    Raises:
        AccuracyTestError: If there are fewer than two, since a range needs two events.
    """
    from kalshi_betting import backtester
    # The one picker of the test's purchases, which the Models page uses too
    bought = backtester.yardstick_purchases(hours, settings, among=among)
    if len(bought) < 2:
        raise AccuracyTestError(f"your saved settings would have made {len(bought)} purchase(s) in "
                                "these months, and comparing forecasts needs at least two")
    return bought


def run_main(inputs: Inputs, folder: Path, digest: str, workers: int, first: date, last: date
             ) -> str:
    """
    Run the main try and leave its report in the test's folder.

    Args:
        inputs (Inputs): What the test reads.
        folder (Path): The test's folder.
        digest (str): The database copy's SHA-256.
        workers (int): How many months to train at once.
        first (date): The first month's first day.
        last (date): The last month's.

    Returns:
        str: The answer, in a line.
    """
    # An earlier run's results go before anything new is written
    for name in (PURCHASES_NAME, MAIN_REPORT, MAIN_ANSWER):
        (folder / name).unlink(missing_ok=True)
    hours, settings = live_hours(inputs, first, last), inputs.settings
    shared = shared_purchases(hours, settings)
    wanted = {(version, kind): seeds_of(version, kind) for version in versions()
              for kind in (DECIDER, *(kind for kind in config.MODEL_KINDS if kind != DECIDER))}
    trained = within_bounds(make_forecasts(inputs, hours, wanted, folder / FORECASTS_NAME, digest,
                                           workers))

    logger.info("Scoring %s purchases", f"{len(shared):,}")
    chances = {**simple_forecasts(hours, settings), **trained}
    scores = score_all(hours, chances, shared)
    rows = rows_of(hours)
    own = {run: own_purchases(hours, settings, told, shared, rows)
           for run, told in trained.items()}
    early = hours.ts[shared] == hours.ts.min()
    later = shared[~early]
    months = [hours.months[number] for number in np.unique(hours.month)]
    this_try = try_facts("main", inputs, months)
    tries = count_tries(folder, this_try)
    against = reasons_against(scores[FOREST_RUN], own[FOREST_RUN], len(shared), tries)
    write_purchases(folder / PURCHASES_NAME, hours, chances, {
        "saved k": shared, **{f"{'-'.join(run)} {number}": places for run, found in own.items()
                              for number, places in enumerate(found.purchases, 1)}})
    (folder / MAIN_REPORT).write_text(main_report(
        scores=scores, rest=score_all(hours, chances, later) if len(later) > 1 else None, own=own,
        shared_profit=float((hours.paid / hours.break_even - 1)[shared].mean()),
        shared_cash=weight_test.replay(rows, chances["saved_k"][0], shared, settings.size_cap),
        against=against, purchases=len(shared), first_hour=int(early.sum()), months=months,
        tries=tries, today=datetime.now(UTC).date(), facts=ran_on(inputs, digest)),
        encoding="utf-8")
    # Kept last, for --average: only a finished try has an answer
    (folder / MAIN_ANSWER).write_text(json.dumps(
        {"passed": not against, "facts": this_try, "database": digest}, indent=2) + "\n",
        encoding="utf-8")
    logger.info("Tries used: %d of %d", tries, TRY_LIMIT)
    return ("the changed random forest does not pass" if against else
            "the changed random forest passes")


def ran_on(inputs: Inputs, digest: str) -> dict[str, str]:
    """
    List what a try ran on, for its report. The saved rules are left out: they are private.

    Args:
        inputs (Inputs): What the test reads.
        digest (str): The database copy's SHA-256.

    Returns:
        dict[str, str]: Each fact's name -> its value.
    """
    return {"Last day of data": inputs.db.data_through.isoformat(),
            "Pairs": f"{len(inputs.db.pair_id):,}", "Database SHA-256": digest,
            **config.installed_model_libraries()}


# ── The average of the four ───────────────────────────────────────────────────

def run_average(inputs: Inputs, folder: Path, digest: str, workers: int, first: date, last: date
                ) -> str:
    """
    Try the plain average of the four changed models, once the main try has passed.

    Every model is trained with the same seeds. The random forest's
    forecasts are the main try's own, kept in the same folder.

    Args:
        inputs (Inputs): What the test reads.
        folder (Path): The test's folder.
        digest (str): The database copy's SHA-256.
        workers (int): How many months to train at once.
        first (date): The first month's first day.
        last (date): The last month's.

    Returns:
        str: The answer, in a line.

    Raises:
        AccuracyTestError: If the main try did not pass on the same months,
            data and saved rules.
    """
    hours, settings = live_hours(inputs, first, last), inputs.settings
    months = [hours.months[number] for number in np.unique(hours.month)]
    check_main_try(folder, try_facts("main", inputs, months), digest)
    for name in (AVERAGE_PURCHASES_NAME, AVERAGE_REPORT):
        (folder / name).unlink(missing_ok=True)
    shared = shared_purchases(hours, settings)
    trained = within_bounds(with_average(make_forecasts(
        inputs, hours, {(TOGETHER, kind): SEED_COUNT for kind in config.MODEL_KINDS},
        folder / FORECASTS_NAME, digest, workers)))

    logger.info("Scoring %s purchases", f"{len(shared):,}")
    chances = {**simple_forecasts(hours, settings), **trained}
    scores = score_all(hours, chances, shared, (*RIVALS, FOREST_RUN))
    rows = rows_of(hours)
    own = {run: own_purchases(hours, settings, told, shared, rows)
           for run, told in trained.items()}
    tries = count_tries(folder, try_facts("average", inputs, months))
    write_purchases(folder / AVERAGE_PURCHASES_NAME, hours, chances, {
        "saved k": shared, **{f"{'-'.join(run)} {number}": places for run, found in own.items()
                              for number, places in enumerate(found.purchases, 1)}})
    answer, report = average_report(
        scores=scores, own=own,
        shared_profit=float((hours.paid / hours.break_even - 1)[shared].mean()),
        shared_cash=weight_test.replay(rows, chances["saved_k"][0], shared, settings.size_cap),
        against=reasons_against(scores[AVERAGE_RUN], own[AVERAGE_RUN], len(shared), tries),
        purchases=len(shared), months=months, tries=tries, today=datetime.now(UTC).date(),
        facts=ran_on(inputs, digest))
    (folder / AVERAGE_REPORT).write_text(report, encoding="utf-8")
    logger.info("Tries used: %d of %d", tries, TRY_LIMIT)
    return answer


# ── The blend, which trains nothing ───────────────────────────────────────────

def blend_month(inputs: Inputs, number: int, price: np.ndarray, planned: np.ndarray
                ) -> dict[str, tuple[float, float]] | None:
    """
    Fit, for one tested month, how much of each kept model's opinion earlier months support.

    It learns from the test hours of earlier months, each with its own
    month's k and its own month's model, and only from pairs the month's own
    training may learn from: their later deadline is more than the settle
    days before the month and both contracts had settled by then. Without
    that rule most earlier hours would carry a result nobody knew yet.

    Args:
        inputs (Inputs): What the test reads.
        number (int): The month's place in the hours' months.
        price (np.ndarray): float64 by hour: the log-odds of its month's k's chance.
        planned (np.ndarray): float64 by pair of the database: its planned hours.

    Returns:
        dict[str, tuple[float, float]] | None: Kind -> (level, share)
            (model_wrappers.last_step); None when fewer than MIN_BLEND_EVENTS
            events could be learned from.
    """
    hours = inputs.hours
    known = np.zeros(len(inputs.db.pair_id), dtype=bool)
    # Which pairs' results were known before the month began
    known[model_lab._plan(inputs.db, hours.months[number], inputs.base).pairs] = True
    pair = inputs.index[hours.pair]
    learn = np.flatnonzero((hours.month < number) & known[pair])
    if len(np.unique(hours.group[learn])) < MIN_BLEND_EVENTS:
        return None
    return {kind: model_wrappers.fit_last_step(
                price[learn], model_wrappers.log_odds(told[learn]), hours.paid[learn],
                1.0 / planned[pair[learn]], hours.group[learn])
            for kind, told in hours.forecasts.items()}


def run_blend(inputs: Inputs, folder: Path, first: date, last: date) -> str:
    """
    Ask what mixing the kept models into the monthly k would have done, and write its report.

    Args:
        inputs (Inputs): What the test reads, with every kind's kept
            forecasts of every test hour.
        folder (Path): The test's folder.
        first (date): The first month's first day.
        last (date): The last month's.

    Returns:
        str: The answer, in a line.

    Raises:
        AccuracyTestError: If no month has enough known events before it.
    """
    from kalshi_betting import backtester
    (folder / BLEND_REPORT).unlink(missing_ok=True)
    hours = inputs.hours
    simple = {name: told[0] for name, told in simple_forecasts(hours, inputs.settings).items()}
    price = model_wrappers.log_odds(simple["month_k"])
    # Each pair's hours as planned on its first day, so each pair has about one vote
    planned = model_lab._planned_hours(inputs.db, inputs.base)
    blends = {kind: np.full(len(hours.ts), np.nan) for kind in hours.forecasts}
    fitted, skipped = [], []
    for number in np.unique(hours.month[in_months(hours, first, last)]):
        found = blend_month(inputs, int(number), price, planned)
        if found is None:
            skipped.append(hours.months[number])
            continue
        here = hours.month == number
        fitted.append((hours.months[number], found))
        for kind, (level, share) in found.items():
            blends[kind][here] = model_wrappers.chance_of(model_wrappers.last_step(
                price[here], model_wrappers.log_odds(hours.forecasts[kind][here]), level, share))
    if not fitted:
        raise AccuracyTestError(f"no month has {MIN_BLEND_EVENTS} events whose results were known "
                                "before it, so nothing can be blended")
    used = np.isfinite(blends[next(iter(blends))])
    # The one picker of the test's purchases, on the months that have a blend
    bought = backtester.yardstick_purchases(hours, inputs.settings, among=used)
    lines = ["# Would the kept models have added anything to the price?", "",
             "For information only: this is not a try and decides nothing. Nothing was trained. "
             "For each month, a blend of the monthly k and each kept model was fitted on earlier "
             "test months, using only results known before that month.", "",
             "It tests the models that were kept, which may have learnt their old events by "
             "heart, and includes any month whose ranking was reversed. So it can understate what "
             "better-trained models could add. On made-up data, a model that really knew "
             "something still beat the price only about half the time.", "",
             *([f"Left out, with fewer than {MIN_BLEND_EVENTS} known events before them: "
                f"{', '.join(f'{month:%B %Y}' for month in skipped)}.", ""] if skipped else [])]
    for title, places in (("Every test hour", np.flatnonzero(used)),
                          ("The purchases your saved settings would have made", bought)):
        lines += [f"## {title}", "",
                  f"{len(places):,} rows on {len(np.unique(hours.group[places])):,} events. A "
                  "difference below 0 beat that forecast. Its range, in brackets, covers "
                  f"{config.MODEL_RANGE_LEVEL:.0%} of the redraws of whole events.", ""]
        if not len(places):
            continue
        told = {**{name: simple[name][places] for name in RIVALS},
                **{(part, kind): values[kind][places] for kind in blends
                   for part, values in (("model", hours.forecasts), ("blend", blends))}}
        # Training's own scores, with each forecast's difference from the price, then the monthly k
        by_rival = {rival: model_lab.compare_forecasts(
            told, rival, hours.paid[places], hours.group[places], seed=config.MODEL_SEED)
            for rival in RIVALS}
        rows = []
        for name in told:
            label = (config.MODEL_YARDSTICK_NAMES[name] if isinstance(name, str) else
                     f"{config.MODEL_NAMES[name[1]]}{', blended' if name[0] == 'blend' else ''}")
            cells = []
            for rival in RIVALS:
                told_range = weight_test.Range(*by_rival[rival][name]["against"]["log_loss"])
                cells.append("–" if name == rival else
                             f"{weight_test.shown(told_range.value, '+.4f')} "
                             f"({weight_test.shown_range(told_range, '+.4f')})")
            rows.append([label, weight_test.shown(by_rival["price"][name]["log_loss"], ".4f"),
                         *cells])
        lines += weight_test.table(["Forecast", "Log loss", "Against the price",
                                    "Against the monthly k"], rows)
    lines += ["## How much of each model was used", "",
              "The share of the model's difference from the monthly k that earlier months "
              "supported: 0% is the monthly k, 100% the model's own. The level, in brackets, is "
              "added to every forecast, in log-odds.", "",
              *weight_test.table(["Month", *(config.MODEL_NAMES[kind] for kind in blends)], (
                  [f"{month:%B %Y}", *(f"{share:.0%} ({level:+.2f})"
                                       for level, share in found.values())]
                  for month, found in fitted))]
    (folder / BLEND_REPORT).write_text("\n".join(lines), encoding="utf-8")
    return f"{len(fitted)} month(s) blended; for information only, not a try"


# ── The later check on newly settled events ───────────────────────────────────

def new_groups(inputs: Inputs, day: date) -> np.ndarray:
    """
    Say which event groups had no result known by the end of a day.

    Args:
        inputs (Inputs): What the test reads.
        day (date): The day, in UTC.

    Returns:
        np.ndarray: bool by the hours' event groups. A group is left out as
            soon as one of its pairs' results was known.
    """
    after = int(datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp()) + _DAY
    db = inputs.db
    old = {db.groups[group] for group in np.unique(db.group[db.label_known_ts < after])}
    return np.array([name not in old for name in inputs.hours.groups], dtype=bool)


def new_event_lines(hours: "model_lab.YardstickHours", scores: Mapping[object, Scores],
                    decider: object, told: np.ndarray, bought: np.ndarray, day: date
                    ) -> tuple[bool | None, list[str]]:
    """
    Judge a winner on newly settled events and write the check's report.

    It is safe so far when its log loss is no worse than the price's and the
    monthly k's, and its average forecast is within two standard errors of
    the share that paid (how far chance alone moves that share, if the
    forecasts are right).

    Args:
        hours (model_lab.YardstickHours): The hours.
        scores (Mapping[object, Scores]): Every forecast's scores on them.
        decider (object): The forecast judged.
        told (np.ndarray): Its forecasts, one row per seed.
        bought (np.ndarray): The new events' purchases.
        day (date): The day the events are new since.

    Returns:
        tuple[bool | None, list[str]]: Whether it is safe so far, None when
            there are too few purchases to say; and the report's lines.
    """
    chance = told[:, bought].mean(axis=0)
    allowed = 2 * math.sqrt(float((chance * (1 - chance)).sum())) / len(bought)
    one = scores[decider]
    checks = [(f"Its log loss is no worse than that of {name}", one.against[rival].value <= 0)
              for rival, name in zip(RIVALS, ("Kalshi's price", "the monthly k"), strict=True)]
    checks.append((f"Its average forecast is {one.average_gap * 100:+.1f} points from what "
                   f"happened, and may be up to {allowed * 100:.1f} away",
                   abs(one.average_gap) <= allowed))
    enough = len(bought) >= NEW_PURCHASES
    safe = all(passed for _, passed in checks) if enough else None
    answer = {True: "Safe so far. This is a check, not proof.",
              False: "Not safe: don't trade this model.",
              None: "Too early to say. Don't trade this model yet."}[safe]
    return safe, [
        "# Does the winner still hold on new events?", "", f"**{answer}**", "",
        f"{len(bought):,} purchases on events whose results came in after {day:%d %B %Y}. It "
        f"waits for {NEW_PURCHASES}, which takes about {NEW_EVENTS} new events.", "",
        *(f"- {'Yes' if passed else 'No'}: {text}." for text, passed in checks), "",
        *scores_lines(scores)]


def run_new(inputs: Inputs, folder: Path, digest: str, workers: int, first: date, last: date,
            day: date, average: bool = False) -> str:
    """
    Score the changed random forest, or the average, on events settled after a day.

    Only months in which such an event could be bought are trained. This is
    not a try: it can only stop a version that has already passed.

    Args:
        inputs (Inputs): What the test reads.
        folder (Path): The test's folder.
        digest (str): The database copy's SHA-256.
        workers (int): How many months to train at once.
        first (date): The first month's first day.
        last (date): The last month's.
        day (date): The day of the try that passed.
        average (bool): Whether to judge the average of the four changed
            models instead of the random forest.

    Returns:
        str: The answer, in a line.
    """
    (folder / NEW_REPORT).unlink(missing_ok=True)
    hours = live_hours(inputs, first, last)
    hours = only(hours, new_groups(inputs, day)[hours.group])
    bought = shared_purchases(hours, inputs.settings)
    # Only the hours bought need a forecast, and only their months a model
    hours = only(hours, np.isin(np.arange(len(hours.ts)), bought))
    bought = np.arange(len(hours.ts))
    decider = AVERAGE_RUN if average else FOREST_RUN
    wanted = [(TOGETHER, kind) for kind in config.MODEL_KINDS] if average else [FOREST_RUN]
    trained = make_forecasts(inputs, hours, dict.fromkeys(wanted, SEED_COUNT),
                             folder / NEW_FORECASTS_NAME, digest, workers)
    trained = within_bounds(with_average(trained) if average else trained)
    chances = {**simple_forecasts(hours, inputs.settings), **trained}
    safe, lines = new_event_lines(hours, score_all(hours, chances, bought), decider,
                                  trained[decider], bought, day)
    (folder / NEW_REPORT).write_text("\n".join(lines), encoding="utf-8")
    return {True: "safe so far", False: "not safe", None: "too early to say"}[safe]


# ── The command line ──────────────────────────────────────────────────────────

def month_of(text: str) -> date:
    """
    Read a month from the command line.

    Args:
        text (str): YYYY-MM.

    Returns:
        date: Its first day.

    Raises:
        ValueError: If it is not a month written that way.
    """
    return datetime.strptime(text, "%Y-%m").date()


def run_test(args: argparse.Namespace) -> tuple[str, Path]:
    """
    Read the three files and run the part of the test asked for.

    Args:
        args (argparse.Namespace): The command line (main).

    Returns:
        tuple[str, Path]: The answer, in a line, and its report.

    Raises:
        AccuracyTestError: If the test cannot be run fairly.
    """
    folder = config.MODEL_ACCURACY_TEST_DIR
    # The bot's own strict reader of the saved settings, with any model left out
    saved = weight_test.read_settings(args.settings)
    (folder / SETTINGS_NAME).write_text(
        json.dumps(weight_test.settings_record(saved), indent=2) + "\n", encoding="utf-8")
    if args.blend_only:
        inputs = read_inputs(args.db, args.forecasts, saved, config.MODEL_KINDS)
        hours = inputs.hours
        # A kind with no forecast of some hour cannot be compared on the same hours
        whole = {kind: told for kind, told in hours.forecasts.items() if np.isfinite(told).all()}
        if not whole or not len(hours.ts):
            raise AccuracyTestError("the forecasts file holds no kind of model's forecast of "
                                    "every test hour")
        return (run_blend(replace(inputs, hours=replace(hours, forecasts=whole)), folder,
                          args.first_month or FIRST_MONTH, args.last_month or LAST_MONTH),
                folder / BLEND_REPORT)
    logger.info("Copying the pair database")
    # A copy of its own, so a backtest that rebuilds the database changes nothing here
    path, digest = weight_test.copy_database(args.db, folder)
    inputs = read_inputs(path, args.forecasts, saved)
    logger.info("Data through %s, SHA-256 %s", inputs.db.data_through, digest)
    first = args.first_month or FIRST_MONTH
    if args.new_since is None:
        run, report = (run_average, AVERAGE_REPORT) if args.average else (run_main, MAIN_REPORT)
        return (run(inputs, folder, digest, args.workers, first, args.last_month or LAST_MONTH),
                folder / report)
    # New events settle after the main try's months, so every tested month counts
    return (run_new(inputs, folder, digest, args.workers, first, args.last_month or date.max,
                    args.new_since, args.average), folder / NEW_REPORT)


def main(argv: Sequence[str] | None = None) -> int:
    """
    Read the command line and run the test.

    Args:
        argv (Sequence[str] | None): The arguments; None reads the command line.

    Returns:
        int: 0 when the test finished, whatever its answer; 1 when it could not.

    Raises:
        KeyboardInterrupt: If Ctrl-C is pressed, once a line has said so. The
            command then exits with 130.
    """
    parser = argparse.ArgumentParser(
        prog="python3 -m scripts.model_accuracy_test",
        description="Test whether the changed models forecast better than Kalshi's own price.")
    parser.add_argument("--db", type=Path, required=True,
                        help="the pair database (pair_data.sqlite); it is only read and copied")
    parser.add_argument("--settings", type=Path, required=True,
                        help="the saved live settings (live_defaults.json); only read")
    parser.add_argument("--forecasts", type=Path, required=True,
                        help="the forecasts file a training run wrote (models/predictions.sqlite); "
                             "only read")
    parser.add_argument("--first-month", type=month_of, metavar="YYYY-MM",
                        help=f"the first month to test (default {FIRST_MONTH:%Y-%m})")
    parser.add_argument("--last-month", type=month_of, metavar="YYYY-MM",
                        help=f"the last month to test (default {LAST_MONTH:%Y-%m}; with "
                             "--new-since, the last one tested)")
    parser.add_argument("--workers", type=int, default=WORKERS,
                        help=f"months trained at once (default {WORKERS}); the answer is the same")
    parts = parser.add_mutually_exclusive_group()
    parts.add_argument("--blend-only", action="store_true",
                       help="train nothing: ask what the kept models would have added to the price "
                            "(for information, not a try)")
    parts.add_argument("--new-since", type=date.fromisoformat, metavar="YYYY-MM-DD",
                       help="score the changed random forest only on events whose results came in "
                            "after this day, the day of the try that passed")
    parser.add_argument("--average", action="store_true",
                        help="after the main try has passed: try the plain average of the four "
                             "changed models (another try). With --new-since, score the average "
                             "instead of the random forest")
    args = parser.parse_args(argv)
    if args.average and args.blend_only:
        parser.error("--average trains models and --blend-only trains none: use one of them")
    try:
        # Before anything is made: the folder below belongs to the code that was loaded
        refuse_other_code()
    except AccuracyTestError as exc:
        print(f"Stopped: {exc}")
        return 1
    folder = config.MODEL_ACCURACY_TEST_DIR
    folder.mkdir(parents=True, exist_ok=True)
    handlers = [logging.StreamHandler(sys.stdout),
                logging.FileHandler(folder / LOG_NAME, encoding="utf-8")]
    for handler in handlers:
        handler.setFormatter(logging.Formatter("%(asctime)s  %(message)s", "%H:%M:%S"))
        logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        answer, report = run_test(args)
    except (AccuracyTestError, weight_test.WeightTestError, pair_db.PairDataError,
            model_lab.ModelLabError, config.LiveDefaultsError, sqlite3.Error) as exc:
        logger.error("Stopped: %s", exc)
        return 1
    except KeyboardInterrupt:
        logger.error("Stopped: Ctrl-C was pressed. The models already trained are kept, and the "
                     "same command carries on from there.")
        raise
    finally:
        for path in list(weight_test._open_database):
            weight_test.close_database(path)
        for handler in handlers:
            logger.removeHandler(handler)
            handler.close()
    print(f"Answer: {answer}")
    print(f"Report: {os.path.relpath(report)}")
    return 0


if __name__ == "__main__":
    # A process killed while it trains cannot give back its locks. Python then does, with a
    # warning that would look like a fault
    os.environ.setdefault("PYTHONWARNINGS", "ignore:resource_tracker")
    with contextlib.suppress(KeyboardInterrupt):
        sys.exit(main())
    # Stopped with Ctrl-C: Python has only to close, which another one would litter with warnings
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    sys.exit(130)
