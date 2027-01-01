"""
File: model_weight_test.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Tests whether the models forecast better when their training rows do not
    all count the same (config.MODEL_ROW_WEIGHTS). It trains each choice on
    the same past months, lets each one pick the pairs a live run in model
    mode would have bought, and compares how good the forecasts were on
    those purchases. A pair here is YES on contract A, whose wording states
    the earlier deadline, and NO on contract B; it pays $1 unless the event
    happens between the two deadlines.

    Run it from the top of the repository, with the bot's own two files, and
    only when no backtest is running: both are heavy, and it does not check
    for one.

        caffeinate -ims nice -n 10 python3 -m scripts.model_weight_test \
            --db <pair_data.sqlite> --settings <live_defaults.json>

    The steps: copy the database; train every choice for each tested month
    and keep its forecasts; pick each choice's purchases hour by hour; score
    them; name the winner, or none; write the report. It reads the two files
    and writes only to its own folder, config.MODEL_WEIGHT_TEST_DIR. It
    sends no request to Kalshi, changes no setting and saves no model.

Dependencies:
    kalshi_betting's config.py (the settings, the ranking score, the live
    rules and each pair's k), model_lab.py (training, forecasting and the
    "would this forecast buy" rule), pair_db.py (opens the database read-only)
    and pair_features.py (when a stated deadline ends), plus numpy. Imported
    by nothing; tests load it from its path (tests/test_model_weight_test.py).

Notes:
    - The folder it writes to is ignored by git. settings.json there names
      the user's own settings, purchases.csv lists every purchase, and
      events.csv lists only the events the saved exclusions leave in, which
      hints at what they are: keep all three out of anything public.
      report.md holds the scores and says which kind of k is in use (one k,
      K by days or a k for each category), never its values or any other
      setting.
    - Each tested month's forecasts are kept, so a run that was stopped
      carries on with the months it had not finished, and changing only how
      purchases are scored needs no new training.
    - The random forest decides; the other three models are only reported.
    - Every choice's models have their settings picked as the bot's training
      picks them (model_lab._fit, config.MODEL_TUNING_GRIDS), for each month,
      choice and seed on its own, so a choice's figures include that picking.
      The random forest has no settings to pick.
"""
import argparse
import contextlib
import csv
import hashlib
import heapq
import inspect
import json
import logging
import math
import multiprocessing
import os
import sqlite3
import sys
import time
import zipfile
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np

import kalshi_betting
from kalshi_betting import config, model_lab, pair_db, pair_features

# ── The test's own numbers ────────────────────────────────────────────────────
# The first and last months tested. December 2026 has too few finished pairs to test on
FIRST_MONTH = date(2026, 1, 1)
LAST_MONTH = date(2026, 11, 1)
# How many times the deciding model is trained for each choice that can win,
# each time with another random seed (the first is the bot's own). Each seed
# makes its own purchases, and a score is the average over the seeds
SEED_COUNT = 5
# How many times the events are drawn again to see how far a score could move
DRAWS = 2_000
# The share of those draws a range covers
RANGE_LEVEL = 0.90
# The fewest purchases each side of a comparison needs, in every seed, to win
MIN_PURCHASES = 100
# The cash replay's starting money, in dollars
START_CASH = 10_000.0
# A pair whose rows add up to more than this many votes is counted in the log:
# it stayed open well past contract A's stated deadline
MANY_VOTES = 1.5
# How many months are trained at once. Each may need 2 GiB of memory or more
# (an estimate) and 4 processor cores
WORKERS = 2

# ── The choices ───────────────────────────────────────────────────────────────
TODAY = "hour"
# Each choice's name in the report, today's first
LABELS = {"hour": "A. Today", "pair_planned": "B. Per pair",
          "pair_event_root": "C. Between pair and event", "pair_event": "D. Per event",
          "pair_capped": "E. Per pair, capped", "pair_leaf": "F. Per pair, larger leaf"}
# What each choice means, for the report's reader ({cap} is config.MODEL_PAIR_ROW_CAP)
MEANINGS = {
    "hour": "Every hour the same, so a pair open for months has far more say than one open for "
            "days",
    "pair_planned": "Each pair has about one vote, spread over the hours it was planned to be open",
    "pair_event_root": "As B, then partly shared with the other pairs on the same event",
    "pair_event": "As B, then shared equally with the other pairs on the same event",
    "pair_capped": "Only about {cap} hours are learned from, picked at random, of a pair that "
                   "could be bought all its planned life. Each counts the same",
    "pair_leaf": "As B, and the random forest sorts the hours into larger groups"}
# The choices that can win, simplest first: when several pass and none beats
# all the others, the simplest is taken
CONTENDERS = ("pair_planned", "pair_leaf", "pair_capped")
# The choices that are only reported
REPORTED = ("pair_event_root", "pair_event")
# The model that decides, and the only one whose leaf size "pair_leaf" changes
DECIDER = "random_forest"
# The two sets of purchases picked with the user's own k (how much of the
# market's chance of losing the bot believes) instead of a model
K_WIDE = "k, any gap"
K_SAVED = "k, saved rules"

# What the test leaves in its folder
COPY_NAME = "pair_data.sqlite"
FORECASTS_NAME = "forecasts"
PURCHASES_NAME = "purchases.csv"
EVENTS_NAME = "events.csv"
SCORES_NAME = "scores.json"
REPORT_NAME = "report.md"
SETTINGS_NAME = "settings.json"
LOG_NAME = "test.log"

ROOT = Path(__file__).resolve().parent.parent
_DAY = 86_400

logger = logging.getLogger("model_weight_test")

# One set of forecasts: (kind of model, choice, seed number from 0)
Run = tuple[str, str, int]


class WeightTestError(RuntimeError):
    """The test cannot go on; its message says why in plain words."""


# ── Before anything runs ──────────────────────────────────────────────────────

def refuse_other_code() -> None:
    """
    Stop unless the bot's code that was loaded sits in this script's own repository.

    Several copies of the repository can be on one computer. Testing another
    copy's training code would give a result about the wrong code, so this
    looks at where Python found the package.

    Raises:
        WeightTestError: If the package was loaded from anywhere else.
    """
    loaded = Path(kalshi_betting.__file__).resolve().parent.parent
    if loaded != ROOT:
        raise WeightTestError(f"the bot's code was loaded from {loaded}, not from {ROOT}: run "
                              "this from the top of its own folder")


def copy_database(source: Path, folder: Path) -> tuple[Path, str]:
    """
    Copy the pair database into the test's folder and work out its fingerprint.

    The original is only ever opened for reading, and is first checked to be
    a whole pair database. When source is the copy an earlier run made, it
    is used as it is.

    Args:
        source (Path): The pair database to test on.
        folder (Path): The test's folder; it must exist.

    Returns:
        tuple[Path, str]: The copy, and its SHA-256 in hex.

    Raises:
        kalshi_betting.pair_db.PairDataError: If source is not a pair
            database this version reads.
    """
    copy = folder / COPY_NAME
    # Refuses anything but a finished pair database, and changes nothing in it
    pair_db.open_read_only(source).close()
    digest = hashlib.sha256()
    if copy.exists() and copy.samefile(source):
        with open(copy, "rb") as whole:
            while block := whole.read(1 << 24):
                digest.update(block)
        return copy, digest.hexdigest()
    partial = folder / f"{COPY_NAME}.partial"
    with open(source, "rb") as original, open(partial, "wb") as out:
        while block := original.read(1 << 24):
            digest.update(block)
            out.write(block)
    partial.replace(copy)
    return copy, digest.hexdigest()


def read_settings(path: Path) -> config.LiveSettings:
    """
    Read the user's saved live settings from where they are, with any model left out.

    Args:
        path (Path): The saved settings file (live_defaults.json).

    Returns:
        config.LiveSettings: The settings, with model mode off, since the
            check with the user's own k needs that k.

    Raises:
        WeightTestError: If nothing is saved there.
        config.LiveDefaultsError: If the file breaks one of its rules.
    """
    config.LIVE_DEFAULTS_FILE = Path(path)
    # The bot's own strict reader of the saved settings
    saved = config.read_saved_live_defaults()
    if saved is None:
        raise WeightTestError(f"no saved live settings at {path}")
    return replace(saved, model=None, model_rules=config.MODEL_RULES_ALL)


def settings_record(saved: config.LiveSettings) -> dict:
    """
    List the few saved settings the test depends on, for its private record.

    Args:
        saved (config.LiveSettings): The saved settings.

    Returns:
        dict: Values JSON can hold: the k in use, the gap limits, tier
            floors, "Skip if closing within", the size cap and the
            excluded categories and tags.
    """
    return {
        "k_in_use": which_k(saved), "one_k": saved.interval_discount,
        "k_for_each_category": (None if saved.category_k is None
                                else config.k_table_to_json(saved.category_k)),
        "k_by_days": (None if saved.k_by_days is None
                      else config.k_by_days_to_json(saved.k_by_days)),
        "gap_limits": list(saved.spread_band), "tier_floors": saved.tier_floors,
        "skip_if_closing_within_days": saved.buy_min_days_to_close,
        "size_cap": saved.size_cap,
        "excluded_categories": list(saved.exclude_categories or ()),
        "excluded_tags": list(saved.exclude_tags or ())}


def which_k(saved: config.LiveSettings) -> str:
    """
    Name the kind of k the saved settings use, in plain words.

    Args:
        saved (config.LiveSettings): The saved settings.

    Returns:
        str: One of three phrases.
    """
    if saved.category_k is not None:
        return "a k for each category"
    return "one k" if saved.k_by_days is None else "K by days"


# ── Training and forecasting, one month at a time ─────────────────────────────

def seeds_of(kind: str, choice: str) -> range:
    """
    Say how many times one kind of model is trained for one choice.

    Args:
        kind (str): One of config.MODEL_KINDS.
        choice (str): One of config.MODEL_ROW_WEIGHT_CHOICES.

    Returns:
        range: The seed numbers, from 0: SEED_COUNT of them for the deciding
            model on today's rows and on each choice that can win, else one.
    """
    many = kind == DECIDER and (choice == TODAY or choice in CONTENDERS)
    return range(SEED_COUNT if many else 1)


def shared_seeds(kind: str, one: str, other: str) -> range:
    """
    List the seed numbers two choices of one kind of model were both trained with.

    Args:
        kind (str): One of config.MODEL_KINDS.
        one (str): A choice.
        other (str): Another.

    Returns:
        range: The seed numbers, from 0.
    """
    return min(seeds_of(kind, one), seeds_of(kind, other), key=len)


def run_hours(first: date, last: date) -> np.ndarray:
    """
    List the moments live runs start, over whole days in Pacific time.

    Args:
        first (date): The first day.
        last (date): The last day, included.

    Returns:
        np.ndarray: int64 Unix seconds, in order, each once (on the day the
            clocks go forward two run times are the same moment).
    """
    found = set()
    day = first
    while day <= last:
        # The scheduler's own run times, and each one's moment on this day
        found.update(int(run.instant(day).timestamp())
                     for run in config.SCHEDULER_RUN_TIMES.on(day))
        day += timedelta(days=1)
    return np.array(sorted(found), dtype=np.int64)


def tested_months(db: "model_lab._Database", base: "model_lab._Constants") -> list[date]:
    """
    List the months to test: FIRST_MONTH to LAST_MONTH, from the first with enough to learn from.

    Args:
        db (model_lab._Database): The database's facts.
        base (model_lab._Constants): The training settings.

    Returns:
        list[date]: Each month's first day, in order.

    Raises:
        WeightTestError: If no month in that span can be tested.
    """
    # Training's own rule for which months have enough settled pairs before them
    months, why = model_lab._tested_months(db, base)
    months = [month for month in months if FIRST_MONTH <= month <= LAST_MONTH]
    if not months:
        raise WeightTestError(f"no month from {FIRST_MONTH:%B %Y} to {LAST_MONTH:%B %Y} can be "
                              f"tested{f': {why}' if why else ''}")
    return months


def month_key(month: date, database_digest: str, base: "model_lab._Constants") -> str:
    """
    Fingerprint everything one month's kept forecasts depend on.

    Args:
        month (date): The month's first day.
        database_digest (str): The database copy's SHA-256.
        base (model_lab._Constants): The training settings.

    Returns:
        str: SHA-256 hex. It changes with the database, a training setting,
            a library version, the bot's training code, or the code below
            that trains and forecasts, never with how purchases are scored.
    """
    digest = hashlib.sha256()
    package = Path(kalshi_betting.__file__).resolve().parent
    for name in ("config", "model_lab", "model_live", "model_wrappers", "pair_db", "pair_features"):
        digest.update((package / f"{name}.py").read_bytes())
    for code in (seeds_of, run_hours, forecast_month):
        digest.update(inspect.getsource(code).encode())
    facts = [month.isoformat(), database_digest, repr(base), SEED_COUNT, CONTENDERS, REPORTED,
             DECIDER, list(LABELS), PRICE_COLUMNS,
             # The versions of the libraries that train the models
             sorted(config.installed_model_libraries().items())]
    digest.update(json.dumps(facts, default=list).encode())
    return digest.hexdigest()


# The database this process has open, so a worker that trains several months
# reads its facts once
_open_database: dict[Path, tuple[sqlite3.Connection, "model_lab._Database"]] = {}


def database_facts(path: Path) -> tuple[sqlite3.Connection, "model_lab._Database"]:
    """
    Open the database copy and read every pair's fixed facts, once per process.

    Args:
        path (Path): The copy.

    Returns:
        tuple[sqlite3.Connection, model_lab._Database]: A read-only
            connection and the facts.
    """
    if path not in _open_database:
        # Opened for reading only, then read by training's own reader
        conn = pair_db.open_read_only(path)
        _open_database[path] = (conn, model_lab._read_database(conn, path))
    return _open_database[path]


def close_database(path: Path) -> None:
    """
    Close the database copy if this process has it open.

    Args:
        path (Path): The copy.
    """
    if path in _open_database:
        _open_database.pop(path)[0].close()


def forecast_month(path: Path, out: Path, month: date, key: str,
                   base: "model_lab._Constants") -> list[str]:
    """
    Train every choice for one month and keep its forecasts for that month's hours.

    The models learn exactly as the bot's own training does: from pairs whose
    results were known before the month began. They then forecast every hour of
    the month at which a live run starts and a test pair could be bought. A
    test pair's later stated deadline plus the settle days is on or before the
    database's last day of data, so its result had time to come in.

    For the three models that are not random forests, "pair_leaf" is
    "pair_planned" and is not trained again.

    Args:
        path (Path): The database copy.
        out (Path): The file to write (.npz): each hour's pair, time and
            prices, each run's forecasts, the key and the lines below.
        month (date): The month's first day.
        key (str): month_key's fingerprint, kept in the file.
        base (model_lab._Constants): The training settings.

    Returns:
        list[str]: What each choice learned from, one plain line each.

    Raises:
        WeightTestError: If a model cannot be trained or gives a forecast
            that is not a number, since the choices could not then be
            compared on the same months.
    """
    refuse_other_code()
    conn, db = database_facts(path)
    after = (month.replace(day=1) + timedelta(days=32)).replace(day=1)
    start, end = (int(datetime(day.year, day.month, 1, tzinfo=UTC).timestamp())
                  for day in (month, after))
    # A Pacific day can start or end inside the month on either side
    runs = run_hours(month - timedelta(days=1), after)
    tested = np.flatnonzero(db.deadline_b + base.settle_days <= db.data_through.toordinal())
    pairs, hours, values = [], [], []
    for index in tested:
        if db.first_ts[index] >= end or db.last_ts[index] < start:
            continue
        # The hours of this month at which the pair could be bought
        ts, snapshots = model_lab._pair_rows(conn, int(db.pair_id[index]), start_ts=start,
                                             end_ts=end)
        live = np.isin(ts, runs)
        pairs.append(np.full(int(live.sum()), index, dtype=np.int64))
        hours.append(ts[live])
        values.append(snapshots[live])
    if not sum(map(len, pairs)):
        raise WeightTestError(f"{month:%B %Y} has no hour at which a test pair could be bought")
    pair, ts, snapshots = np.concatenate(pairs), np.concatenate(hours), np.concatenate(values)
    # Every row's full list of model inputs, laid out as training lays them out
    inputs = model_lab._inputs(db, pair, snapshots)

    # Which pairs teach the month, its columns and its calibration groups
    plan = model_lab._plan(db, month, base)
    lines = [votes_line(db, plan, month, base)]
    forecasts: dict[str, np.ndarray] = {}
    draws: dict = {}
    for choice in LABELS:
        settings = replace(base, row_weights=choice)
        try:
            # The rows this choice learns from, and how much each counts
            training = model_lab._training_set(conn, db, plan, settings, draws)
        except model_lab._Untrainable as exc:
            raise WeightTestError(f"{month:%B %Y}, {LABELS[choice]}: {exc}") from exc
        warned = 0
        for kind in config.MODEL_KINDS:
            if choice == "pair_leaf" and kind != DECIDER:
                continue
            for number in seeds_of(kind, choice):
                # Fit and calibrate the model, then ask it about the month
                model, count = model_lab._fit(kind, training,
                                              replace(settings, seed=base.seed + number))
                told = model_lab._forecast(model, inputs[:, plan.column_index])
                if not np.isfinite(told).all():
                    raise WeightTestError(f"{month:%B %Y}, {LABELS[choice]}: the "
                                          f"{config.MODEL_NAMES[kind]} model gave a forecast "
                                          "that is not a number")
                forecasts["|".join((kind, choice, str(number)))] = told
                warned += count
        lines.append(training_line(month, choice, training, settings, warned))
    place = {name: at for at, name in enumerate(pair_features.SNAPSHOT_COLUMNS)}
    partial = out.with_name(f"{out.name}.partial")
    with open(partial, "wb") as handle:
        np.savez(handle, key=np.array(key), lines=np.array(lines), pair=pair, ts=ts,
                 **{f"column|{name}": snapshots[:, place[name]] for name in PRICE_COLUMNS},
                 **{f"forecast|{name}": told for name, told in forecasts.items()})
    partial.replace(out)
    return lines


# The hourly columns the purchases are picked and priced by
PRICE_COLUMNS = ("ask_spread", "gate_mid_spread", "cost", "fee", "break_even")


def votes_line(db: "model_lab._Database", plan: "model_lab._Plan", month: date,
               base: "model_lab._Constants") -> str:
    """
    Say how many of a month's training pairs have clearly more than one vote.

    A pair's votes are the hours it could be bought divided by its planned
    hours. A pair still open after contract A's stated deadline goes over one.

    Args:
        db (model_lab._Database): The database's facts.
        plan (model_lab._Plan): The month's training pairs.
        month (date): The month's first day.
        base (model_lab._Constants): The training settings.

    Returns:
        str: One plain line.
    """
    # Every training pair settled before the month, so all its hours count
    votes = db.buyable_rows[plan.pairs] / model_lab._planned_hours(db, base)[plan.pairs]
    return (f"{month:%Y-%m}  {len(plan.pairs):,} pairs on {plan.events:,} events to learn from; "
            f"{int((votes > MANY_VOTES).sum()):,} have more than {MANY_VOTES} votes (the most: "
            f"{votes.max():.1f})")


def training_line(month: date, choice: str, training: "model_lab._TrainingSet",
                  settings: "model_lab._Constants", warned: int) -> str:
    """
    Say what one choice learned from in one month.

    Args:
        month (date): The month's first day.
        choice (str): The choice.
        training (model_lab._TrainingSet): Its rows.
        settings (model_lab._Constants): Its training settings.
        warned (int): How many warnings the libraries gave while fitting.

    Returns:
        str: One plain line: the rows learned from and calibrated on, c (what
            a row's weight is multiplied by to give its chance of being
            kept), and the random forest's smallest leaf. With every event
            calibrating, it says so and in how many parts. For "pair_capped",
            c is for the rows kept back to calibrate on alone ("no c" when
            none is), and the line gives the chance each row learned from was
            kept with.
    """
    if training.multiplier is None:
        c = f"no c (each row kept with a chance of {training.rate:.4f})"
    elif math.isinf(training.multiplier):
        c = "no c (every row kept)"
    else:
        c = f"c {training.multiplier:,.4f}"
    learned = "rows learned from"
    if choice == "pair_capped":
        # The cap alone decides which rows it learns from
        learned += (f" (each kept with a chance of {settings.pair_row_cap} / its pair's planned "
                    "hours)")
        c = f"{c} for those alone" if training.held.any() else "no c"
    leaf = training.leaf_size or settings.params[DECIDER]["min_samples_leaf"]
    held = int(training.held.sum())
    # With every event calibrating the model, none is kept back
    calibrated_on = (f"{held:,} calibrated on" if training.folds is None
                     else f"calibrated on every one, in {len(training.fold_k)} parts")
    return (f"{month:%Y-%m}  {LABELS[choice]}: {len(training.paid) - held:,} {learned}, "
            f"{calibrated_on}, {c}, leaf size {leaf}"
            + ("" if training.calibrated else f"; NOT calibrated: {training.why_uncalibrated}")
            + (f"; warnings from the libraries: {warned}" if warned else ""))


def make_forecasts(path: Path, folder: Path, months: Sequence[date], digest: str,
                   base: "model_lab._Constants", workers: int) -> list[Path]:
    """
    Make every month's forecasts, keeping the ones an earlier run already made.

    Args:
        path (Path): The database copy.
        folder (Path): Where the months' files go.
        months (Sequence[date]): The months.
        digest (str): The copy's SHA-256.
        base (model_lab._Constants): The training settings.
        workers (int): How many months to train at once. The forecasts do
            not depend on it.

    Returns:
        list[Path]: The months' files, in order.
    """
    folder.mkdir(exist_ok=True)
    files = {month: folder / f"{month:%Y-%m}.npz" for month in months}
    keys = {month: month_key(month, digest, base) for month in months}
    waiting = []
    for month in months:
        kept = kept_lines(files[month], keys[month])
        if kept is None:
            waiting.append(month)
            continue
        logger.info("%s  kept from an earlier run:", f"{month:%Y-%m}")
        for line in kept:
            logger.info("%s", line)
    began = time.monotonic()

    def finished(month: date, lines: list[str]) -> None:
        """Log one trained month and how long the training has taken so far."""
        for line in lines:
            logger.info("%s", line)
        logger.info("%s  done, %.0f minutes in", f"{month:%Y-%m}",
                    (time.monotonic() - began) / 60)

    if workers < 2 or len(waiting) < 2:
        for month in waiting:
            finished(month, forecast_month(path, files[month], month, keys[month], base))
        return [files[month] for month in months]
    # Fresh processes, never forked ones: the libraries run threads of their own
    with ProcessPoolExecutor(min(workers, len(waiting)),
                             mp_context=multiprocessing.get_context("spawn")) as pool:
        jobs = {pool.submit(forecast_month, path, files[month], month, keys[month], base): month
                for month in waiting}
        try:
            for job in as_completed(jobs):
                finished(jobs[job], job.result())
        except BaseException:
            pool.shutdown(cancel_futures=True)
            raise
    return [files[month] for month in months]


def kept_lines(file: Path, key: str) -> list[str] | None:
    """
    Read what a month learned from out of its kept forecasts, if they still fit.

    Args:
        file (Path): The month's file.
        key (str): The fingerprint it must hold.

    Returns:
        list[str] | None: Its lines; None when there is no such file, it
            cannot be read or it was made from anything else.
    """
    try:
        with np.load(file) as held:
            return [str(line) for line in held["lines"]] if str(held["key"]) == key else None
    except (OSError, ValueError, KeyError, EOFError, zipfile.BadZipFile):
        return None


# ── The hours a purchase could be made at ─────────────────────────────────────

@dataclass(frozen=True)
class Rows:
    """
    Every hour at which a test pair could be bought, one row each.

    Attributes:
        pair (np.ndarray): int64: the pair, numbered in the order of the two
            contracts' names, so the smaller number wins an exact tie.
        ts (np.ndarray): int64: the hour, in Unix seconds.
        event (np.ndarray): int64: the pair's event group: pairs that share
            an event on either contract, which settle together.
        gap (np.ndarray): float64: contract B's YES ask less contract A's, $.
        mid (np.ndarray): float64: the same gap between the two mid prices.
        cost (np.ndarray): float64: what the two contracts cost, $.
        fee (np.ndarray): float64: the fees on them, $.
        break_even (np.ndarray): float64: cost plus fee, $.
        days (np.ndarray): int64: whole days to the end of contract B's
            stated deadline, at least 1.
        paid (np.ndarray): int8: 1 when the pair paid $1, 0 when nothing.
        known_ts (np.ndarray): int64: when both results were known.
    """
    pair: np.ndarray
    ts: np.ndarray
    event: np.ndarray
    gap: np.ndarray
    mid: np.ndarray
    cost: np.ndarray
    fee: np.ndarray
    break_even: np.ndarray
    days: np.ndarray
    paid: np.ndarray
    known_ts: np.ndarray


def load_forecasts(files: Iterable[Path], db: "model_lab._Database"
                   ) -> tuple[Rows, dict[Run, np.ndarray]]:
    """
    Put the months' kept forecasts together, with each hour's facts.

    Args:
        files (Iterable[Path]): The months' files, in order.
        db (model_lab._Database): The database's facts.

    Returns:
        tuple[Rows, dict[Run, np.ndarray]]: The hours, and each run's chance
            that the pair pays at each of them, held within
            config.MODEL_PROBABILITY_BOUNDS as model mode holds it.
    """
    parts: dict[str, list[np.ndarray]] = {}
    for file in files:
        with np.load(file) as held:
            for name in held.files:
                if name not in ("key", "lines"):
                    parts.setdefault(name, []).append(held[name])
    whole = {name: np.concatenate(arrays) for name, arrays in parts.items()}
    pair, ts = whole["pair"], whole["ts"]
    # When contract B's stated deadline ends; never its recorded close, which
    # can give the result away
    ends = np.array([pair_features.deadline_end_ts(date.fromordinal(int(day)))
                     for day in db.deadline_b], dtype=np.int64)
    rows = Rows(pair=pair, ts=ts, event=db.group[pair],
                **dict(zip(("gap", "mid", "cost", "fee", "break_even"),
                           (whole[f"column|{name}"] for name in PRICE_COLUMNS), strict=True)),
                days=np.maximum(1, (ends[pair] - ts) // _DAY), paid=db.paid[pair],
                known_ts=db.label_known_ts[pair])
    chances = {}
    for name, told in whole.items():
        if name.startswith("forecast|"):
            _, kind, choice, number = name.split("|")
            chances[(kind, choice, int(number))] = np.clip(told, *config.MODEL_PROBABILITY_BOUNDS)
    for kind in config.MODEL_KINDS:
        if kind != DECIDER:
            # A larger leaf changes only the random forest
            chances[(kind, "pair_leaf", 0)] = chances[(kind, "pair_planned", 0)]
    return rows, chances


def kept_pairs(conn: sqlite3.Connection, db: "model_lab._Database", saved: config.LiveSettings
               ) -> tuple[np.ndarray, list[str | None]]:
    """
    Say which pairs the saved category and tag exclusions leave in, and file each pair.

    Each contract is judged by its own category and first tag, as a live run
    judges a market. While anything is excluded, a contract with no category
    is left out, since what it is cannot be known.

    Args:
        conn (sqlite3.Connection): The database copy.
        db (model_lab._Database): Its facts.
        saved (config.LiveSettings): The saved settings.

    Returns:
        tuple[np.ndarray, list[str | None]]: bool by pair, True when both
            contracts may be bought; and contract A's category by pair, None
            for none.
    """
    labels = {ticker: (category, (json.loads(tags) or ["General"])[0]) for ticker, category, tags
              in conn.execute("SELECT ticker, category, tags FROM contracts")}
    categories = [labels[ticker][0] for ticker in db.ticker_a]
    if saved.exclude_categories is None and saved.exclude_tags is None:
        return np.ones(len(db.pair_id), dtype=bool), categories
    # The live bot's one definition of the category and tag filter
    keeps = config.trade_filter(saved)
    fits = {ticker: category is not None and keeps(category, tag)
            for ticker, (category, tag) in labels.items()}
    return (np.array([fits[a] and fits[b] for a, b in zip(db.ticker_a, db.ticker_b, strict=True)],
                     dtype=bool), categories)


def model_rules(saved: config.LiveSettings) -> config.LiveSettings:
    """
    Give the saved settings the values model mode holds fixed: any gap, no closing limit.

    Args:
        saved (config.LiveSettings): The saved settings, with no model.

    Returns:
        config.LiveSettings: A copy with those values.
    """
    fixed = config.model_fixed_toggles(config.MODEL_RULES_ALL)
    return replace(saved, **{name: value for name, value in fixed.items() if name != "model"})


def rules_allow(rows: Rows, db: "model_lab._Database", gap_days: np.ndarray, kept: np.ndarray,
                rules: config.LiveSettings) -> np.ndarray:
    """
    Say at which hours a live run with these settings could buy the pair at all.

    It applies the gap limits, "Skip if closing within" and the exclusions,
    never the test of whether the pair is worth its price.

    Args:
        rows (Rows): The hours.
        db (model_lab._Database): The database's facts.
        gap_days (np.ndarray): int64 by pair: the days between its deadlines.
        kept (np.ndarray): bool by pair: kept_pairs' answer.
        rules (config.LiveSettings): The settings.

    Returns:
        np.ndarray: bool by row.
    """
    allowed = kept[rows.pair].copy()
    # As in the backtest, each contract is taken to close when its stated
    # deadline's day starts
    closes = [[datetime.combine(date.fromordinal(int(day)), datetime.min.time(), UTC)
               for day in pair] for pair in zip(db.deadline_a, db.deadline_b, strict=True)]
    for at in np.flatnonzero(allowed):
        pair = rows.pair[at]
        # The live gap rule, then the live rule for a market that closes too soon
        allowed[at] = (config.time_series_spread_refusal(float(rows.gap[at]),
                                                         int(gap_days[pair]), rules) is None
                       and config.closes_far_enough(closes[pair],
                                                    datetime.fromtimestamp(int(rows.ts[at]), UTC),
                                                    rules.buy_min_days_to_close))
    return allowed


def k_chances(rows: Rows, gap_days: np.ndarray, categories: Sequence[str | None],
              saved: config.LiveSettings) -> np.ndarray:
    """
    Give each hour the chance of winning the user's own k gives the pair.

    Args:
        rows (Rows): The hours.
        gap_days (np.ndarray): int64 by pair: the days between its deadlines.
        categories (Sequence[str | None]): Contract A's category by pair.
        saved (config.LiveSettings): The saved settings, with no model.

    Returns:
        np.ndarray: float64 by row; NaN where the settings give the pair no
            k, so it is not bought.
    """
    told = np.full(len(rows.pair), np.nan)
    for at, (pair, mid) in enumerate(zip(rows.pair.tolist(), rows.mid.tolist(), strict=True)):
        # The one rule for a pair's k, then the chance of winning it gives
        k = config.pair_interval_discount(saved, categories[pair], mid,
                                          gap_days=int(gap_days[pair]))
        if k is not None:
            told[at] = config.time_series_profit_prob(mid, k)
    return told


# ── Picking the purchases ─────────────────────────────────────────────────────

def monthly_return(rows: Rows, chance: np.ndarray, at: int) -> float:
    """
    Score one possible purchase: what it is expected to earn per 30 days for each dollar in it.

    Args:
        rows (Rows): The hours.
        chance (np.ndarray): Each row's chance that the pair pays.
        at (int): The row.

    Returns:
        float: The bot's own ranking score.
    """
    # The one score live runs and the backtest rank pairs by
    return config.expected_monthly_return(float(chance[at]), float(rows.cost[at]),
                                          float(rows.fee[at]), int(rows.days[at]))


def best_first(rows: Rows, chance: np.ndarray) -> Callable[[int], tuple[float, float, int]]:
    """
    Give the order purchases are ranked in: score, then the widest gap, then the names.

    Args:
        rows (Rows): The hours.
        chance (np.ndarray): Each row's chance that the pair pays.

    Returns:
        Callable[[int], tuple]: A row's sort key, the best purchase's smallest.
    """
    def key(at: int) -> tuple[float, float, int]:
        """This row's place in that order."""
        return -monthly_return(rows, chance, at), -float(rows.gap[at]), int(rows.pair[at])

    return key


def pick_purchases(rows: Rows, chance: np.ndarray, allowed: np.ndarray) -> np.ndarray:
    """
    Pick what a run with these forecasts would have bought, hour by hour.

    At each hour, each event with nothing held buys its best pair among those
    the rules allow and whose chance beats their price with fees. It is held
    until both its results are known; from then on the event may buy again.

    Args:
        rows (Rows): The hours, in any order.
        chance (np.ndarray): float64 by row: the chance that the pair pays;
            NaN never buys.
        allowed (np.ndarray): bool by row: rules_allow's answer.

    Returns:
        np.ndarray: int64: the rows bought, in order of time, best first
            within an hour; empty when nothing may be bought.
    """
    # The models' own rule for whether a forecast beats a price
    may_buy = np.flatnonzero(allowed & model_lab.would_buy(chance, rows.break_even))
    if not len(may_buy):
        return may_buy
    order = may_buy[np.lexsort((rows.ts[may_buy], rows.event[may_buy]))]
    rank = best_first(rows, chance)
    bought: list[int] = []
    starts = np.flatnonzero(np.diff(rows.event[order], prepend=-1))
    for start, end in zip(starts, np.append(starts[1:], len(order)), strict=True):
        places = order[start:end].tolist()
        hours = rows.ts[order[start:end]]
        at = 0
        while at < len(places):
            hour_end = int(np.searchsorted(hours, hours[at], side="right"))
            best = min(places[at:hour_end], key=rank)
            bought.append(best)
            # Skip every hour before both results are known
            at = max(hour_end, int(np.searchsorted(hours, rows.known_ts[best])))
    bought.sort(key=lambda place: (int(rows.ts[place]), *rank(place)))
    return np.array(bought, dtype=np.int64)


# ── Scoring ───────────────────────────────────────────────────────────────────

class Events:
    """
    The events a purchase could be made on, and the draws that show how far a score could move.

    Pairs on one event settle together, so a score is tested by drawing
    whole events again, with repeats. Every score uses the same draws.
    scripts/model_accuracy_test.py draws its events here too.

    Attributes:
        numbers (np.ndarray): int64: the event groups, in order.
        counts (np.ndarray): float64, one row per draw and one column per
            event: how many times the draw holds it.
    """

    def __init__(self, rows: Rows, allowed: np.ndarray, draws: int = DRAWS) -> None:
        """
        List the events and draw them.

        Args:
            rows (Rows): The hours.
            allowed (np.ndarray): bool by row: where model mode could buy.
            draws (int): How many times to draw them.

        Raises:
            WeightTestError: If there are fewer than two events.
        """
        self.numbers = np.unique(rows.event[allowed])
        size = len(self.numbers)
        if size < 2:
            raise WeightTestError("fewer than two events could be bought on in these months, once "
                                  "your excluded categories and tags were left out. Comparing "
                                  "versions needs at least two.")
        # The bot's fixed training seed, so the same data gives the same ranges
        self.counts = np.random.default_rng(config.MODEL_SEED).multinomial(
            size, np.full(size, 1.0 / size), size=draws).astype(np.float64)
        self._event = rows.event

    def mean(self, places: np.ndarray, values: np.ndarray) -> tuple[float, np.ndarray]:
        """
        Average a value over some purchases, and over the same purchases in every draw.

        Args:
            places (np.ndarray): The purchases' rows.
            values (np.ndarray): float64: one value for each of them.

        Returns:
            tuple[float, np.ndarray]: The average, and each draw's; NaN
                where there is no purchase.
        """
        if not len(places):
            return math.nan, np.full(len(self.counts), math.nan)
        column = np.searchsorted(self.numbers, self._event[places])
        size = len(self.numbers)
        totals = np.bincount(column, weights=values, minlength=size)
        numbers = np.bincount(column, minlength=size).astype(np.float64)
        with np.errstate(invalid="ignore", divide="ignore"):
            return float(totals.sum() / numbers.sum()), (self.counts @ totals
                                                         / (self.counts @ numbers))


# A score and its value in every draw
Drawn = tuple[float, np.ndarray]


def average(parts: Sequence[Drawn]) -> Drawn:
    """
    Average several scores, and their draws, with equal say.

    Args:
        parts (Sequence[Drawn]): The scores.

    Returns:
        Drawn: Their average.
    """
    return (float(np.mean([value for value, _ in parts])),
            np.mean([drawn for _, drawn in parts], axis=0))


def log_loss(chance: np.ndarray, paid: np.ndarray) -> np.ndarray:
    """
    Score each forecast against what happened: minus the log of the chance it gave it.

    Args:
        chance (np.ndarray): Chances that the pair pays, above 0 and below 1.
        paid (np.ndarray): 1 where it paid, else 0.

    Returns:
        np.ndarray: float64, 0 for a perfect forecast, larger for a worse one.
    """
    return -np.log(np.where(paid == 1, chance, 1.0 - chance))


@dataclass(frozen=True)
class Range:
    """
    A score with how far it could move.

    Attributes:
        value (float): The score.
        low (float | None): The range's lower end; None when it cannot be told.
        high (float | None): Its upper end.
        p (float | None): The chance of a score at least this far from 0 with
            no real difference, allowing for the comparisons made together.
    """
    value: float
    low: float | None = None
    high: float | None = None
    p: float | None = None

    @property
    def better(self) -> bool:
        """Whether the whole range is above 0."""
        return self.low is not None and self.low > 0

    @property
    def worse(self) -> bool:
        """Whether the whole range is below 0."""
        return self.high is not None and self.high < 0


def joint_ranges(scores: Sequence[Drawn]) -> list[Range]:
    """
    Give several scores one 90% range each that together cover all of them.

    Looking at three scores at once makes a lucky one likelier, so each range
    is widened to hold for all together: every score's distance from its
    draws is measured in its own standard errors, the largest distance in
    each draw is noted, and the ranges reach as far as 90% of those.

    Args:
        scores (Sequence[Drawn]): The scores compared together.

    Returns:
        list[Range]: One for each, with no ends when some draw had no
            purchases or no draw moved the score.
    """
    errors = [float(np.std(drawn, ddof=1)) for _, drawn in scores]
    told = [math.isfinite(error) and error > 0 for error in errors]
    distances = [np.abs(drawn - value) / error for (value, drawn), error, usable
                 in zip(scores, errors, told, strict=True) if usable]
    if not distances:
        return [Range(value) for value, _ in scores]
    largest = np.max(distances, axis=0)
    reach = float(np.quantile(largest, RANGE_LEVEL))
    return [Range(value, value - reach * error, value + reach * error,
                  float(np.mean(largest >= abs(value) / error))) if usable else Range(value)
            for (value, _), error, usable in zip(scores, errors, told, strict=True)]


def plain_range(score: Drawn) -> Range:
    """
    Give one score the range that the middle 90% of its draws fall in.

    Args:
        score (Drawn): The score.

    Returns:
        Range: Its range, with no ends when some draw had no purchases.
    """
    value, drawn = score
    if not np.isfinite(drawn).all():
        return Range(value)
    edge = (1 - RANGE_LEVEL) / 2
    low, high = np.quantile(drawn, (edge, 1 - edge))
    return Range(value, float(low), float(high))


@dataclass(frozen=True)
class Test:
    """
    Everything the scores are worked out from.

    Attributes:
        rows (Rows): The hours.
        chances (dict[Run, np.ndarray]): Each run's chance at each hour.
        bought (dict[Run, np.ndarray]): Each run's purchases.
        k_bought (dict[str, np.ndarray]): The purchases the user's k picks,
            by K_WIDE and K_SAVED.
        events (Events): The events and their draws.
    """
    rows: Rows
    chances: dict[Run, np.ndarray]
    bought: dict[Run, np.ndarray]
    k_bought: dict[str, np.ndarray]
    events: Events

    def without(self, ts: int) -> "Test":
        """
        Leave out every purchase made at one moment.

        Args:
            ts (int): The moment.

        Returns:
            Test: The same test with those purchases gone.
        """
        def rest(places: np.ndarray) -> np.ndarray:
            """The purchases made at any other moment."""
            return places[self.rows.ts[places] != ts]

        return replace(self, bought={run: rest(places) for run, places in self.bought.items()},
                       k_bought={name: rest(places) for name, places in self.k_bought.items()})

    def gain(self, kind: str, base: str, choice: str, number: int, places: np.ndarray) -> Drawn:
        """
        Say how much better one choice's forecasts were than another's on some purchases.

        Args:
            kind (str): The kind of model.
            base (str): The choice compared with.
            choice (str): The choice judged.
            number (int): The seed number of both.
            places (np.ndarray): The purchases.

        Returns:
            Drawn: The average log loss of base less that of choice: above 0
                when choice was better.
        """
        paid = self.rows.paid[places]
        return self.events.mean(places, *(
            log_loss(self.chances[(kind, base, number)][places], paid)
            - log_loss(self.chances[(kind, choice, number)][places], paid),))

    def score(self, kind: str, base: str, choice: str) -> Drawn:
        """
        Compare two choices fairly: on what each would have bought, with equal say.

        Args:
            kind (str): The kind of model.
            base (str): The choice compared with.
            choice (str): The choice judged.

        Returns:
            Drawn: The main score, averaged over the seeds both have: above
                0 when choice was better.
        """
        return average([self.gain(kind, base, choice, number, self.bought[(kind, side, number)])
                        for number in shared_seeds(kind, base, choice) for side in (base, choice)])

    def profit(self, kind: str, choice: str) -> Drawn:
        """
        Work out a choice's profit for each dollar spent, after fees, on its own purchases.

        Args:
            kind (str): The kind of model.
            choice (str): The choice.

        Returns:
            Drawn: The average of what each purchase paid over what it cost
                with fees, less 1, averaged over the seeds.
        """
        return average([self.profit_of(self.bought[(kind, choice, number)])
                        for number in seeds_of(kind, choice)])

    def profit_gain(self, kind: str, base: str, choice: str) -> Drawn:
        """
        Compare two choices' profit for each dollar spent, seed by seed.

        Args:
            kind (str): The kind of model.
            base (str): The choice compared with.
            choice (str): The choice judged.

        Returns:
            Drawn: Choice's profit per dollar less base's, averaged over the
                seeds both have.
        """
        parts = []
        for number in shared_seeds(kind, base, choice):
            ours, theirs = (self.profit_of(self.bought[(kind, side, number)])
                            for side in (choice, base))
            parts.append((ours[0] - theirs[0], ours[1] - theirs[1]))
        return average(parts)

    def profit_of(self, places: np.ndarray) -> Drawn:
        """
        Work out the profit for each dollar spent, after fees, on some purchases.

        Args:
            places (np.ndarray): The purchases.

        Returns:
            Drawn: The average of what each paid over its cost with fees, less 1.
        """
        return self.events.mean(places, self.rows.paid[places] / self.rows.break_even[places] - 1)


@dataclass(frozen=True)
class Scores:
    """
    One kind of model's scores under every choice.

    Attributes:
        gains (dict[str, Range]): Choice -> its main score against today's.
        profits (dict[str, Range]): Choice -> its profit per dollar.
        profit_gains (dict[str, Range]): Choice -> its profit per dollar less
            today's.
        seeds (dict[str, list[dict]]): Choice -> each seed's own figures
            (seed_figures).
    """
    gains: dict[str, Range]
    profits: dict[str, Range]
    profit_gains: dict[str, Range]
    seeds: dict[str, list[dict]]


def seed_figures(test: Test, run: Run) -> dict:
    """
    Describe one run's purchases.

    Args:
        test (Test): The test.
        run (Run): The run.

    Returns:
        dict: How many it bought, on how many events; the share that paid;
            its average forecast on them; its profit per dollar; and its log
            loss. The averages are None when it bought nothing.
    """
    places = test.bought[run]
    paid, told = test.rows.paid[places], test.chances[run][places]
    figures = {"purchases": len(places), "events": len(np.unique(test.rows.event[places])),
               "share_paid": None, "average_forecast": None, "profit_per_dollar": None,
               "log_loss": None}
    if len(places):
        figures.update(share_paid=float(paid.mean()), average_forecast=float(told.mean()),
                       profit_per_dollar=test.profit_of(places)[0],
                       log_loss=float(log_loss(told, paid).mean()))
    return figures


def score_kind(test: Test, kind: str) -> Scores:
    """
    Score one kind of model under every choice, each against today's.

    The three choices that can win share one set of ranges. The two that are
    only reported share another, so they do not widen the first.

    Args:
        test (Test): The test.
        kind (str): The kind of model.

    Returns:
        Scores: Its scores.
    """
    gains: dict[str, Range] = {}
    for family in (CONTENDERS, REPORTED):
        ranges = joint_ranges([test.score(kind, TODAY, choice) for choice in family])
        gains.update(zip(family, ranges, strict=True))
    return Scores(
        gains=gains, profits={choice: plain_range(test.profit(kind, choice)) for choice in LABELS},
        profit_gains={choice: plain_range(test.profit_gain(kind, TODAY, choice))
                      for choice in LABELS if choice != TODAY},
        seeds={choice: [seed_figures(test, (kind, choice, number))
                        for number in seeds_of(kind, choice)] for choice in LABELS})


@dataclass(frozen=True)
class Verdict:
    """
    Which choice won, and why each of the others did not.

    Attributes:
        winner (str | None): The choice that won; None to keep today's.
        reasons (dict[str, str]): Each choice that can win -> why it passed
            or not, in plain words.
        between (dict[tuple[str, str], Range]): When several passed: (one,
            other) -> how much better the first was than the second.
    """
    winner: str | None
    reasons: dict[str, str]
    between: dict[tuple[str, str], Range]


def pick_winner(test: Test, scores: Scores) -> Verdict:
    """
    Decide whether any choice beats today's, by the rules fixed before the test ran.

    A choice passes when its whole range is better than today's, its profit
    per dollar is not clearly worse, and both sides bought at least
    MIN_PURCHASES pairs in every seed. When several pass, one wins outright
    only if its whole range beats every other that passed; otherwise the
    simplest of them wins.

    Args:
        test (Test): The test.
        scores (Scores): The deciding model's scores.

    Returns:
        Verdict: The winner, if any, and the reasons.
    """
    few = {choice: min(figures["purchases"] for figures in scores.seeds[choice])
           for choice in (TODAY, *CONTENDERS)}
    passed, reasons = [], {}
    for choice in CONTENDERS:
        fewest = min(few[TODAY], few[choice])
        if fewest < MIN_PURCHASES:
            reasons[choice] = (f"cannot win: one seed has only {fewest} purchases on one side, "
                               f"fewer than {MIN_PURCHASES}")
        elif not scores.gains[choice].better:
            reasons[choice] = ("clearly worse than today" if scores.gains[choice].worse
                               else "not clearly better than today")
        elif scores.profit_gains[choice].worse:
            reasons[choice] = "better forecasts, but clearly less profit per dollar"
        else:
            reasons[choice] = "passed: clearly better than today"
            passed.append(choice)
    if len(passed) < 2:
        return Verdict(passed[0] if passed else None, reasons, {})
    couples = [(one, other) for at, one in enumerate(passed) for other in passed[at + 1:]]
    between: dict[tuple[str, str], Range] = {}
    for (one, other), told in zip(couples, joint_ranges(
            [test.score(DECIDER, other, one) for one, other in couples]), strict=True):
        between[(one, other)] = told
        between[(other, one)] = (told if told.low is None else
                                 Range(-told.value, -told.high, -told.low, told.p))
    for choice in passed:
        if all(between[(choice, other)].better for other in passed if other != choice):
            return Verdict(choice, reasons, between)
    # CONTENDERS, and so passed, lists the simplest first
    return Verdict(passed[0], reasons, between)


def score_k(test: Test) -> dict[str, dict]:
    """
    Compare the choices on the purchases the user's own k would have made.

    Every choice is judged on the same purchases here, and none of them
    picked them. As in score_kind, the choices that can win share one set of
    ranges and the two that are only reported share another; those two are
    trained once, so each is compared with today's first seed. It is a check
    only and never decides the winner.

    Args:
        test (Test): The test.

    Returns:
        dict[str, dict]: K_WIDE and K_SAVED -> the purchases' number, share
            that paid and profit per dollar, and each choice's gain.
    """
    told = {}
    for name, places in test.k_bought.items():
        gains: dict[str, Range] = {}
        for family in (CONTENDERS, REPORTED):
            gains.update(zip(family, joint_ranges([
                average([test.gain(DECIDER, TODAY, choice, number, places)
                         for number in seeds_of(DECIDER, choice)])
                for choice in family]), strict=True))
        told[name] = {"purchases": len(places),
                      "share_paid": float(test.rows.paid[places].mean()) if len(places) else None,
                      "profit": plain_range(test.profit_of(places)),
                      "gains": gains}
    return told


# ── The cash replay ───────────────────────────────────────────────────────────

def replay(rows: Rows, chance: np.ndarray, places: np.ndarray, size_cap: float) -> float:
    """
    Follow a starting sum through one run's purchases, in order.

    Each purchase takes the smaller of the size cap and Kelly's share of the
    account (the share that grows it fastest at the forecast's odds), never
    more than the cash, in whole contracts at the best prices with fees. It
    is held until its result is known. Open purchases count at what they cost.
    There is no rebalancing and no limit on how many contracts were for sale.

    Args:
        rows (Rows): The hours.
        chance (np.ndarray): The run's chance at each hour.
        places (np.ndarray): Its purchases, in the order they were made.
        size_cap (float): The most of the account one purchase may take, 0 to 1.

    Returns:
        float: The account once every purchase has settled, in dollars.
    """
    cash, held = START_CASH, []
    for place in places.tolist():
        while held and held[0][0] <= rows.ts[place]:
            cash += heapq.heappop(held)[2]
        price = float(rows.break_even[place])
        share = max(0.0, (float(chance[place]) - price) / (1.0 - price))
        # The bot's one rule for what a purchase may spend
        spend = config.kelly_budget(cash + sum(cost for _, cost, _ in held),
                                    min(size_cap, share), cash)
        contracts = math.floor(spend / price + config.PRICE_EPSILON)
        if contracts:
            cash -= contracts * price
            heapq.heappush(held, (int(rows.known_ts[place]), contracts * price,
                                  float(contracts * int(rows.paid[place]))))
    return cash + sum(payout for _, _, payout in held)


# ── The answer and every figure behind it ─────────────────────────────────────

@dataclass(frozen=True)
class Results:
    """
    The answer and every figure behind it, for one set of purchases.

    Attributes:
        verdict (Verdict): The answer.
        scores (dict[str, Scores]): Kind of model -> its scores, the deciding
            one first.
        k_checks (dict[str, dict]): score_k's answer.
        cash (dict[str, list[float]]): Choice -> each seed's final account in
            the cash replay, in dollars.
    """
    verdict: Verdict
    scores: dict[str, Scores]
    k_checks: dict[str, dict]
    cash: dict[str, list[float]]


def all_results(test: Test, size_cap: float) -> Results:
    """
    Work out everything the report shows for one set of purchases.

    It is asked twice: for every purchase, and for those left without the
    first hour, so the two are always judged by the same figures.

    Args:
        test (Test): The test.
        size_cap (float): The saved size cap, for the cash replay.

    Returns:
        Results: The answer and its figures.
    """
    scores = {kind: score_kind(test, kind) for kind in (DECIDER, *(
        kind for kind in config.MODEL_KINDS if kind != DECIDER))}
    cash = {choice: [replay(test.rows, test.chances[run], test.bought[run], size_cap)
                     for run in ((DECIDER, choice, number)
                                 for number in seeds_of(DECIDER, choice))] for choice in LABELS}
    return Results(verdict=pick_winner(test, scores[DECIDER]), scores=scores,
                   k_checks=score_k(test), cash=cash)


# ── What is written ───────────────────────────────────────────────────────────

def write_purchases(path: Path, test: Test, db: "model_lab._Database") -> None:
    """
    Save every purchase with every choice's forecast for it, so a person can check the scores.

    A run's seed 1 sits on its own rows and its seed 2 on others. The k's
    purchases are listed once for each of the deciding model's seeds, since
    each seed scores them again.

    Args:
        path (Path): The file (.csv).
        test (Test): The test.
        db (model_lab._Database): The database's facts.
    """
    rows = test.rows
    sets = [(kind, choice, number, places, test.chances[(kind, choice, number)])
            for (kind, choice, number), places in test.bought.items()]
    sets += [(DECIDER, name, number, places, None) for name, places in test.k_bought.items()
             for number in range(SEED_COUNT)]
    with open(path, "w", newline="", encoding="utf-8") as handle:
        out = csv.writer(handle)
        out.writerow(["model", "picked_by", "seed", "hour_utc", "ts", "event", "contract_a",
                      "contract_b", "gap", "cost", "fee", "break_even", "days", "monthly_return",
                      "known_ts", "paid", *(f"p_{choice}" for choice in LABELS)])
        for kind, picked_by, number, places, chance in sets:
            told = [test.chances.get((kind, choice, number)) for choice in LABELS]
            for at in places.tolist():
                pair = int(rows.pair[at])
                out.writerow([
                    kind, picked_by, number + 1,
                    f"{datetime.fromtimestamp(int(rows.ts[at]), UTC):%Y-%m-%d %H:%M}",
                    int(rows.ts[at]), db.groups[rows.event[at]], db.ticker_a[pair],
                    db.ticker_b[pair], *(repr(float(values[at])) for values in (
                        rows.gap, rows.cost, rows.fee, rows.break_even)), int(rows.days[at]),
                    "" if chance is None else repr(monthly_return(rows, chance, at)),
                    int(rows.known_ts[at]), int(rows.paid[at]),
                    *("" if one is None else repr(float(one[at])) for one in told)])


def write_events(path: Path, events: Events, db: "model_lab._Database") -> None:
    """
    Save the list of events the draws are made from, in the order they are drawn.

    Args:
        path (Path): The file (.csv).
        events (Events): The events.
        db (model_lab._Database): The database's facts.
    """
    with open(path, "w", newline="", encoding="utf-8") as handle:
        out = csv.writer(handle)
        out.writerow(["place", "event"])
        out.writerows((place, db.groups[number]) for place, number in enumerate(events.numbers))


def as_plain(value: object) -> object:
    """
    Turn the test's own objects into what JSON can hold.

    Args:
        value (object): A Range, Scores, Verdict or Results, or a dict or list
            of such.

    Returns:
        object: The same as dicts, lists, numbers and text; NaN becomes None.
    """
    if isinstance(value, (Range, Scores, Verdict, Results)):
        return {name: as_plain(part) for name, part in vars(value).items()}
    if isinstance(value, dict):
        return {" over ".join(key) if isinstance(key, tuple) else str(key): as_plain(part)
                for key, part in value.items()}
    if isinstance(value, (list, tuple)):
        return [as_plain(part) for part in value]
    return None if isinstance(value, float) and not math.isfinite(value) else value


def shown(value: float | None, form: str) -> str:
    """
    Write a number for the report, or a dash when there is none.

    Args:
        value (float | None): The number.
        form (str): How to format it.

    Returns:
        str: The text.
    """
    return "–" if value is None or not math.isfinite(value) else format(value, form)


def shown_range(told: Range, form: str) -> str:
    """
    Write a range for the report.

    Args:
        told (Range): The range.
        form (str): How to format each end.

    Returns:
        str: "low to high", or a dash.
    """
    return "–" if told.low is None else f"{shown(told.low, form)} to {shown(told.high, form)}"


def table(header: Sequence[str], lines: Iterable[Sequence[str]]) -> list[str]:
    """
    Lay out a Markdown table.

    Args:
        header (Sequence[str]): The column names.
        lines (Iterable[Sequence[str]]): Each row's cells.

    Returns:
        list[str]: The table's lines, with an empty one after it.
    """
    return [f"| {' | '.join(cells)} |" for cells in (header, ["---"] * len(header), *lines)] + [""]


def scores_table(scores: Scores) -> list[str]:
    """
    Lay out one kind of model's scores.

    Args:
        scores (Scores): The scores.

    Returns:
        list[str]: A Markdown table's lines.
    """
    def typical(choice: str, name: str) -> float | None:
        """A figure's average over the choice's seeds."""
        values = [figures[name] for figures in scores.seeds[choice]]
        return None if None in values else float(np.mean(values))

    lines = []
    for choice, label in LABELS.items():
        gain = scores.gains.get(choice)
        told, paid = typical(choice, "average_forecast"), typical(choice, "share_paid")
        lines.append([
            label, "–" if gain is None else shown(gain.value, "+.4f"),
            "–" if gain is None else shown_range(gain, "+.4f"),
            shown(gain.p, ".3f") if choice in CONTENDERS else "–",
            shown(typical(choice, "purchases"), ",.0f"), shown(paid, ".1%"),
            "–" if told is None else f"{(told - paid) * 100:+.1f}",
            shown(scores.profits[choice].value, "+.1%"),
            shown_range(scores.profits[choice], "+.1%")])
    return table(["Version", "Score against today", "Range of the score", "p-value", "Purchases",
                  "Paid", "Forecast − result, points", "Profit per $1", "Range of the profit"],
                 lines)


def verdict_lines(verdict: Verdict) -> list[str]:
    """
    List why each choice passed or not, and how the ones that passed compare.

    When several passed, it also says why the one named was taken: a simpler
    version can be taken over one that scored higher (pick_winner's rule).

    Args:
        verdict (Verdict): The answer.

    Returns:
        list[str]: A Markdown list's lines, with an empty one after it.
    """
    rule = []
    if verdict.between:
        beat_all = all(told.better for (one, _), told in verdict.between.items()
                       if one == verdict.winner)
        rule = ["- **Several versions passed:** one is taken for its score only if it clearly "
                "beats every other that passed. If none does, the simplest of them is taken. "
                + (f"Here {LABELS[verdict.winner]} does." if beat_all else
                   f"Here none does, so it is {LABELS[verdict.winner]}.")]
    return [*(f"- **{LABELS[choice]}:** {reason}." for choice, reason in verdict.reasons.items()),
            *rule,
            *(f"- **{LABELS[one]} against {LABELS[other]}:** {told.value:+.4f} "
              f"({shown_range(told, '+.4f')})." for (one, other), told in verdict.between.items()),
            ""]


def meaning_lines() -> list[str]:
    """
    Explain the report's versions and columns to a reader who does not code.

    Returns:
        list[str]: Markdown lines.
    """
    level = f"{RANGE_LEVEL:.0%}"
    return [
        "## What the words mean", "",
        "A model learns from past hours at which a pair could be bought: its training rows. The "
        "versions differ in how much each of those hours counts:", "",
        *table(["Version", "How much an hour counts"],
               ([LABELS[choice], meaning.format(cap=config.MODEL_PAIR_ROW_CAP)]
                for choice, meaning in MEANINGS.items())),
        "- **Score against today:** how much smaller the forecasts' errors were than today's (log "
        "loss), on what each side would have bought. Above 0 is better.",
        f"- **Range of the score:** how far the score could move with other events. It is widened "
        f"to hold for all the versions compared together {level} of the time. A version passes "
        "only if all of it is above 0.",
        "- **p-value:** how often luck alone would give a score this far from 0, allowing for the "
        f"{len(CONTENDERS)} versions that can win.",
        "- **Forecast − result:** how far the average forecast was above (+) or below (−) the "
        "share of pairs that paid.",
        "- **Profit per $1:** the average profit on each dollar spent, after fees.",
        f"- **Range of the profit:** the middle {level} of the profits found by drawing the events "
        "again at random. It is for one version alone, so it is not widened as the score's range "
        "is. The range of the difference from today's profit is made the same way.",
        "- **Seed:** the number that starts a model's random choices. Another seed gives slightly "
        f"different forecasts, so A, B, E and F are trained with {SEED_COUNT} and their figures "
        "are averages. C and D are only reported and cannot win: they are trained once, and "
        "compared with today's first seed. The other three models are trained once for every "
        "version.",
        f"- **Cash replay:** each run starts with ${START_CASH:,.0f} and follows its own "
        "purchases. It has no rebalancing and assumes enough contracts were for sale, so it will "
        "not match the backtest page. It never decides.",
        "- **–:** there is no such figure. The column is not for that version, or nothing was "
        "bought (for an average, by one of its seeds). A range is also missing when the purchases "
        "are on too few events to say how far the score could move, or when the two forecasts "
        "compared are the same. A version whose score has no range cannot win.", ""]


def results_lines(results: Results) -> list[str]:
    """
    Lay out every table for one set of purchases.

    Args:
        results (Results): The figures.

    Returns:
        list[str]: Markdown lines.
    """
    name, decides = config.MODEL_NAMES[DECIDER], results.scores[DECIDER]
    lines = [f"### {name}, which decides", "", *scores_table(decides)]
    lines += table(["Version", "Profit per $1 less today's", "Range of the difference"], (
        [LABELS[choice], shown(told.value, "+.1%"), shown_range(told, "+.1%")]
        for choice, told in decides.profit_gains.items()))
    lines += [f"### {name}, each seed", ""] + table(
        ["Version", "Seed", "Purchases", "Events", "Paid", "Average forecast", "Profit per $1"],
        ([LABELS[choice], str(number), f"{one['purchases']:,}", f"{one['events']:,}",
          shown(one["share_paid"], ".1%"), shown(one["average_forecast"], ".1%"),
          shown(one["profit_per_dollar"], "+.1%")]
         for choice, seeds in decides.seeds.items() for number, one in enumerate(seeds, 1)))
    lines += [f"### {name}, cash replay", ""] + table(
        ["Version", "Average end", "Lowest seed", "Highest seed"], (
            [LABELS[choice], *(f"${value:,.0f}" for value in (np.mean(ends), min(ends), max(ends)))]
            for choice, ends in results.cash.items()))
    for kind, scores in results.scores.items():
        if kind != DECIDER:
            lines += [f"### {config.MODEL_NAMES[kind]}, only reported", "", *scores_table(scores)]
    return lines + ["The larger groups change only the random forest, so F is the same as B for "
                    "the other three models.", ""]


def report_text(*, whole: Results, rest: Results, first_hour: int, months: Sequence[date],
                facts: dict, k_name: str) -> str:
    """
    Write the report: the answer first, then the figures behind it.

    Args:
        whole (Results): The answer and figures on every purchase.
        rest (Results): What they would be without the first hour's purchases.
        first_hour (int): That hour, in Unix seconds.
        months (Sequence[date]): The months tested.
        facts (dict): What the test ran on: names and values.
        k_name (str): The kind of k the user's settings use.

    Returns:
        str: Markdown.
    """
    winner = whole.verdict.winner
    lines = ["# Which training rows should count more?", ""]
    if winner is None:
        lines += ["**No version beat today's. Keep every row counting the same (`hour`).** This "
                  "test can only see large gains, so a small real one would usually look like "
                  "this too.", ""]
    else:
        lines += [f"**{LABELS[winner]} (`{winner}`) beat today's.**", ""]
        lines += [f"**Careful:** the {config.MODEL_NAMES[kind]} model's forecasts are clearly "
                  "worse with it. Don't trade that model with it.\n"
                  for kind, scores in whole.scores.items()
                  if kind != DECIDER and scores.gains[winner].worse]
    lines += [*verdict_lines(whole.verdict), f"Tested on {months[0]:%B %Y} to {months[-1]:%B %Y}."]
    if months[0] > FIRST_MONTH:
        lines += [f"{FIRST_MONTH:%B %Y} had too few settled events to learn from, so the test "
                  f"starts in {months[0]:%B %Y}."]
    lines += ["", *meaning_lines(), "## Every purchase", "", *results_lines(whole),
              "## Without the first hour", "",
              f"At {datetime.fromtimestamp(first_hour, UTC):%Y-%m-%d %H:%M} UTC every event "
              "already running could buy at once. These figures leave out the purchases made "
              "then. The answer would be "
              + ("the same." if rest.verdict.winner == winner else
                 f"different: {LABELS[rest.verdict.winner or TODAY]}. Why:"), ""]
    if rest.verdict.winner != winner:
        lines += verdict_lines(rest.verdict)
    others = [choice for choice in LABELS if choice != TODAY]
    lines += [*results_lines(rest), "## A check on what your own k would buy", "",
              "k is how much of the market's chance of losing the bot believes when it trades "
              f"without a model. You use {k_name}. Here it picks the purchases, so every version "
              "is scored on the same ones. This never decides. If k was measured on these same "
              "months, its profit here is not a fair test.", "",
              f"- **{K_WIDE}:** what it would buy at any price gap between the two contracts and "
              "however soon they close, as a run with a model may.",
              f"- **{K_SAVED}:** the same, but within your saved limits on that gap and on how soon "
              "they close.",
              "- Under each version is its score against today on those purchases. The ranges, in "
              "brackets, are made as above.", ""]
    for title, results in (("", whole), (", without the first hour", rest)):
        lines += table(["Purchases picked by", "Purchases", "Paid", "Profit per $1",
                        *(LABELS[choice] for choice in others)], (
            [name + title, f"{one['purchases']:,}", shown(one["share_paid"], ".1%"),
             f"{shown(one['profit'].value, '+.1%')} ({shown_range(one['profit'], '+.1%')})",
             *(f"{shown(one['gains'][choice].value, '+.4f')} "
               f"({shown_range(one['gains'][choice], '+.4f')})" for choice in others)]
            for name, one in results.k_checks.items()))
    lines += ["## What it ran on", ""] + table(["Fact", "Value"], (
        [name, str(value)] for name, value in facts.items()))
    return "\n".join(lines)


# ── The whole test ────────────────────────────────────────────────────────────

def run_test(source: Path, settings: Path, workers: int = WORKERS) -> Verdict:
    """
    Run the whole test and leave its report in its folder.

    Args:
        source (Path): The pair database; only read.
        settings (Path): The saved live settings; only read.
        workers (int): How many months to train at once.

    Returns:
        Verdict: The answer.

    Raises:
        WeightTestError: If the test cannot be run fairly.
    """
    folder = config.MODEL_WEIGHT_TEST_DIR
    saved = read_settings(settings)
    logger.info("Copying the pair database")
    path, digest = copy_database(source, folder)
    # An earlier run's results go before anything new is written, so a run that
    # stops never leaves them beside another run's purchases or settings
    for name in (PURCHASES_NAME, EVENTS_NAME, SCORES_NAME, REPORT_NAME):
        (folder / name).unlink(missing_ok=True)
    (folder / SETTINGS_NAME).write_text(json.dumps(settings_record(saved), indent=2) + "\n",
                                        encoding="utf-8")
    conn, db = database_facts(path)
    # Training's settings as config.py has them, checked by training itself
    base = model_lab._constants_now()
    months = tested_months(db, base)
    # The versions of the libraries that train the models
    versions = config.installed_model_libraries()
    facts = {"Last day of data": db.data_through.isoformat(), "Pairs": f"{len(db.pair_id):,}",
             "Database SHA-256": digest, **versions}
    logger.info("Data through %s, SHA-256 %s; %s", db.data_through, digest,
                ", ".join(f"{name} {version}" for name, version in versions.items()))
    logger.info("Testing %s to %s, %d at a time", f"{months[0]:%Y-%m}", f"{months[-1]:%Y-%m}",
                workers)
    if months[0] > FIRST_MONTH:
        logger.warning("%s has too few settled events to learn from: starting later",
                       f"{FIRST_MONTH:%Y-%m}")
    files = make_forecasts(path, folder / FORECASTS_NAME, months, digest, base, workers)

    logger.info("Picking the purchases")
    rows, chances = load_forecasts(files, db)
    days_by_id = dict(conn.execute("SELECT pair_id, gap_days FROM pairs"))
    gap_days = np.array([days_by_id[number] for number in db.pair_id.tolist()], dtype=np.int64)
    kept, categories = kept_pairs(conn, db, saved)
    close_database(path)
    allowed = rules_allow(rows, db, gap_days, kept, model_rules(saved))
    own_k = k_chances(rows, gap_days, categories, saved)
    test = Test(rows=rows, chances=chances, events=Events(rows, allowed),
                bought={run: pick_purchases(rows, chance, allowed)
                        for run, chance in chances.items()},
                k_bought={K_WIDE: pick_purchases(rows, own_k, allowed),
                          K_SAVED: pick_purchases(rows, own_k, rules_allow(
                              rows, db, gap_days, kept, saved))})
    write_purchases(folder / PURCHASES_NAME, test, db)
    write_events(folder / EVENTS_NAME, test.events, db)

    logger.info("Scoring %s hours on %s events", f"{int(allowed.sum()):,}",
                f"{len(test.events.numbers):,}")
    first_hour = int(rows.ts.min())
    whole, rest = (all_results(one, saved.size_cap) for one in (test, test.without(first_hour)))
    (folder / SCORES_NAME).write_text(json.dumps(as_plain({
        **vars(whole), "without_first_hour": rest,
        "months": [month.isoformat() for month in months], "facts": facts}), indent=2) + "\n",
        encoding="utf-8")
    (folder / REPORT_NAME).write_text(report_text(
        whole=whole, rest=rest, first_hour=first_hour, months=months, facts=facts,
        k_name=which_k(saved)), encoding="utf-8")
    return whole.verdict


def main(argv: Sequence[str] | None = None) -> int:
    """
    Read the command line and run the test.

    Args:
        argv (Sequence[str] | None): The arguments; None reads the command line.

    Returns:
        int: 0 when the test finished, whatever its answer; 1 when it could not.
    """
    parser = argparse.ArgumentParser(
        prog="python3 -m scripts.model_weight_test",
        description="Test whether models forecast better when long-lived pairs do not dominate "
                    "their training rows.")
    parser.add_argument("--db", type=Path, required=True,
                        help="the pair database (pair_data.sqlite); it is only read and copied")
    parser.add_argument("--settings", type=Path, required=True,
                        help="the saved live settings (live_defaults.json); only read")
    parser.add_argument("--workers", type=int, default=WORKERS,
                        help=f"months trained at once (default {WORKERS}); the answer is the same")
    args = parser.parse_args(argv)
    try:
        # Before anything is made: the folder below belongs to the code that was loaded
        refuse_other_code()
    except WeightTestError as exc:
        print(f"Stopped: {exc}")
        return 1
    folder = config.MODEL_WEIGHT_TEST_DIR
    folder.mkdir(parents=True, exist_ok=True)
    handlers = [logging.StreamHandler(sys.stdout),
                logging.FileHandler(folder / LOG_NAME, encoding="utf-8")]
    for handler in handlers:
        handler.setFormatter(logging.Formatter("%(asctime)s  %(message)s", "%H:%M:%S"))
        logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        verdict = run_test(args.db, args.settings, args.workers)
    except (WeightTestError, pair_db.PairDataError, model_lab.ModelLabError,
            config.LiveDefaultsError) as exc:
        logger.error("Stopped: %s", exc)
        return 1
    finally:
        for path in list(_open_database):
            close_database(path)
        for handler in handlers:
            logger.removeHandler(handler)
            handler.close()
    print(f"Answer: {LABELS[verdict.winner] if verdict.winner else 'keep today (hour)'}")
    print(f"Report: {os.path.relpath(folder / REPORT_NAME)}")
    return 0


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt):
        sys.exit(main())
    sys.exit(130)
