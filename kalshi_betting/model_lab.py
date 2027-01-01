"""
File: model_lab.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Trains the models on the pair database and tests them month by month. The
    pair database (pair_data.sqlite, whose tables pair_db.py defines) holds
    settled potential time-series pairs: YES on contract A, whose wording
    states the earlier deadline, and NO on contract B, the later one, with
    one row for each whole UTC hour both were open. A pair pays $1 unless the
    event happens between the two deadlines. Four models each forecast, from
    a row's columns, the chance that the pair pays: a logistic regression
    ("logit"), a random forest, XGBoost and a small neural network
    (config.MODEL_KINDS). With config.MODEL_EQUAL_AVERAGE on there is also
    their plain average (below).

    The database also holds single contracts, each one question at one
    deadline, with one row for each hour it was quoted. Four more models, of
    the same four methods (config.MODEL_CONTRACT_KINDS), each forecast from
    one contract's columns the chance that it settles YES. A pair loses only
    when contract B settles YES and contract A does not, so its chance is 1
    less B's chance and plus A's (model_wrappers.pair_chance). These models
    therefore forecast, and can trade, the same pairs as the first four.

    The test is walk-forward. Each tested month has its own model of each
    kind, which learned only from pairs whose later deadline had passed
    config.MODEL_LABEL_SETTLE_DAYS (14) days before the month began and
    whose two contracts had both settled by then (a single-contract model:
    from contracts of which the same holds, by their own deadline), and is
    scored on that month's hours. The first tested month is the first whose
    pair models would learn from config.MODEL_MIN_TRAIN_PAIRS pairs on
    config.MODEL_MIN_TRAIN_EVENTS event groups; every month after it, to
    the last day of data, is tested. An event group is the events joined by
    pairs (pairs that share an event on either contract are one group),
    since every pair on an event resolves with it; every gate, the
    calibration split and every range count groups. A final model of each
    kind is then built the same way from everything known by the day after
    the last day of data: the file a live run in model mode would name by
    its pin, real-money runs included, once it is picked on the dashboard's
    Trading tab and saved.

    train() runs it all and returns a TrainingRun, which holds the parts of
    the backtester's ModelResults training can fill (the hourly first-buy
    check, calibration, the heaviest columns, each month's record, the
    pairs left out of training and the final model files).
    train_in_process() runs train() in a fresh process, so its memory is
    given back when it ends. It writes, under the models folder
    (config.MODELS_DIR, or the out_dir it is given): each month's model in
    config.MODEL_WALK_FORWARD_DIRNAME, each kind's final model file, named by
    config.MODEL_FILE_PATTERN, the manifest listing those files
    (config.MODEL_MANIFEST_FILENAME), the forecasts it kept
    (config.MODEL_PREDICTIONS_FILENAME), which daily_forecasts,
    scored_rows, contract_scored_rows, leg_rows, pair_facts and
    yardstick_hours read, and that file's
    checksum (config.MODEL_PREDICTIONS_CHECKSUM_FILENAME), which the next run
    compares it with before it keeps any forecast. The forecasts file also holds each month's
    single k (monthly_k: the share of the month's training pairs that lost
    divided by their average gap) and each test pair's deadlines,
    categories and tags, so the backtest can compare the models with
    Kalshi's own price, and each month's model's scores on the hours it
    learned from, which show a model that memorized them, and the settings
    picked for each model. Of a single-contract model it also holds both
    contracts' chances behind each pair's, and its forecasts of single
    contracts. The run scores each tested month (its accuracy ratio
    and Brier score) with no ranges; forecast_metrics works out all eight
    forecast scores with their 90% ranges for the backtest's views of the
    results (backtester._model_views, which backtester._model_results runs
    when a backtest is handed a training run), on the hours scored_rows
    reads, and of single contracts on those contract_scored_rows and
    leg_rows read.

    The command line, python3 -m kalshi_betting.model_lab [--db PATH]
    [--out DIR], runs train() on the pair database already on disk
    (config.PAIR_DATA_FILE unless --db) into the models folder
    (config.MODELS_DIR unless --out), with no request to Kalshi, and prints
    what it did. Its log lines go to the terminal and to
    config.MODEL_LAB_LOG_FILE (config.MODEL_LAB_LOG_FILENAME in the
    repository root). With --show-pins it trains nothing and prints, for
    each kind, the newest final model in config.MODELS_DIR that passes
    config.check_model_pin, as a ready
    --model='{"kind": ..., "file": ..., "digest": ...}' argument for
    main.py, which trades real money in a production run without
    --dry-run.

Dependencies:
    From the package it imports config (the training constants, the model
    kinds and names, the outcomes, the file-name pattern, the schedule's
    clock, the library versions and the manifest entry's form), pair_db (its
    read-only reader, open_read_only, the meta key of the input columns, and
    files_beside, for what SQLite left beside the forecasts),
    pair_features (the column names, the one-hot name check and
    the moment a stated deadline ends, deadline_end_ts), model_live
    (forecast, the one rule for reading a model's forecast, shared with live
    model scoring) and memory_use (the run's peak memory);
    besides those, numpy and the
    standard library. scikit-learn, XGBoost, joblib and the package's own
    model_wrappers (the parts a saved model is made of) are imported inside
    the functions that need them, so importing this module stays light. It
    imports none of the backtester, scanner, strategy or trader itself
    (pair_features and model_live bring in scanner and historical, never
    trader or strategy), and nothing on the live trading path imports it. The
    backtester imports it inside the functions that read it
    (backtester._forecast_lookups, _ranking_replays, _model_views and the
    functions that work out parts of a view for it, yardstick_purchases,
    compare_on, _model_yardstick and _model_results). Together they read
    daily_forecasts, scored_rows, contract_scored_rows, leg_rows,
    pair_facts, yardstick_hours, would_buy, forecast_metrics,
    compare_forecasts, kinds_asked_for and the TrainingRun
    a backtest is handed. Every full backtest run calls
    train_in_process (backtest._train_models, after the pair database's
    rebuild and before the sweep, unless --no-models) and hands the
    TrainingRun it returns, or its one-line failure reason, to the
    backtester; train is called by this module's command line (main),
    train_in_process's own training process and the tests. No live run
    calls either. The command line reads the manifest and checks pins through
    config's read_model_manifest and check_model_pin. The rerun of changed
    models only (new_models.py) calls train_in_process too, reads the saved
    run back with forecasts_belong_to and run_from_file, asks
    unfinished_change whether another program is changing a forecasts file,
    damaged whether SQLite can read all of one, and
    settings_changed_since which settings its forecasts were made with, and
    compares the two files' hours with same_hours_differ.

Notes:
    - Rows of the pair models (the single-contract models' are said below,
      under Single-contract models). Training, calibration, the test hours and
      the scores read only the hours in which a pair could be bought
      (buyable = 1): the model is only ever asked about pairs the bot could
      buy. A month's model learns from a sample of its pairs' buyable hours,
      and the same database always gives a month the same rows. With
      config.MODEL_ROW_WEIGHTS at
      "hour" the sample has one fixed rate: an hour is kept when
      row_draw(ticker A, ticker B, hour) is below min(1,
      config.MODEL_TRAIN_MAX_ROWS / the month's buyable hours), so a pair
      gives hours in proportion to its life. The other choices keep some
      hours more often than others (Row weights, below). Rows after contract
      A's stated deadline has passed, while A's market is still open, are
      kept: a live run sees the same rows for a pair the finder still lists.
    - Row weights. config.MODEL_ROW_WEIGHTS says how much each training row
      counts. "hour" (the default) counts every row the same and hands the
      models no weights at all, since even weights of 1 can change a
      model's forecasts. Every other choice starts from 1 / the pair's
      planned hours (_row_weights), keeps the rows that count more with a
      higher chance (_choose_rows, by the same draw), and passes the weights
      to the model, to its calibration and to the neural network's column
      importance. A last step in calibration's place (below) gives each pair
      about one vote instead, whatever the choice, and so does the check that
      stops the neural network. Filling empty values and scaling columns stay
      unweighted.
    - The neural network. Every one is a model_wrappers.EventStopNetwork: it
      keeps back whole event groups of the rows it is given to learn from, and
      stops when its forecasts for them no longer improve. An hour's result is
      its event's, so hours of an event it learned from would tell it to go on
      for too long. When the setting picked for it is a number of passes, it
      keeps none back and goes through its rows that many times.
    - Columns of the pair models (the single-contract models' are said below
      too). Each month's model reads the database's model input columns
      (its meta table's list, every value from candles at or before the
      hour), less each one-hot column (one Kalshi category or tag on one
      contract) that its pairs carry on fewer than
      config.MODEL_MIN_ONEHOT_EVENTS event groups. Each model keeps its own
      list. A column for a kind of event, or for who decides it, is also
      left out when fewer event groups than that have it. Values are read as
      32-bit floats; an empty value is NaN.
    - The monthly k. monthly_k is its one definition. It reads every hour a
      pair of the month's training could be bought in, before the sampling
      above and with the calibration pairs in, and weights each hour 1 / the
      pair's planned hours. It is a yardstick, and the price a model starts
      from when config.MODEL_PRICE_START is on (below).
    - Calibration on the newest events (config.MODEL_CALIBRATION at
      "newest_events"). The month's training groups are put in order of their
      newest later deadline, and the newest are kept back until they hold
      config.MODEL_CALIBRATION_SHARE of the pairs and
      config.MODEL_MIN_CALIBRATION_EVENTS groups. The model learns from the
      rest, then is calibrated on those (scikit-learn's
      CalibratedClassifierCV of the frozen fit, sigmoid), so no calibration
      group has a row the model learned from. With too few groups, or one
      outcome only on either side, the model learns from every group and is
      not calibrated.
    - Calibrating on every event (config.MODEL_CALIBRATION at "all_events",
      as shipped). No group is kept back: five models, each learning from
      four fifths of the groups, forecast the fifth they did not see, a last
      step (model_wrappers.EveryEvent, or PriceStart when models start from
      the price) is fitted on all of those forecasts, and the month's model
      learns from every group. A month whose groups cannot be dealt out so
      does as above.
    - Starting from the price (config.MODEL_PRICE_START, on as shipped).
      Each model is kept close to the chance the month's k gives a pair: a
      last step, model_wrappers.PriceStart, takes calibration's place and
      moves a forecast from that price toward the model's own only as far as
      events it did not learn from support (the kept-back groups, or every
      group when every event calibrates).
    - Events to pick settings on. A month's newest groups are also marked,
      until they hold config.MODEL_VALIDATION_SHARE of the pairs and
      config.MODEL_MIN_VALIDATION_EVENTS groups, so that a choice of settings
      can be fitted on the other groups and scored on these
      (_TrainingSet.validation). The month's model learns from the marked
      groups too. None is marked when a pick on them would not work, and
      _TrainingSet.why_untuned says why.
    - Reshaped inputs (config.MODEL_RESHAPED_INPUTS, on as shipped). Each
      model's first step, model_wrappers.ReshapedInputs, turns the columns
      above into config.MODEL_RESHAPED_COLUMNS and hands on those
      pair_features.KEPT_AS_STORED_COLUMNS lists (net buying, the pace of the
      question's other deadlines, how much the prices jump, the kind of event
      and who decides it) as they are stored. It learns its category and tag
      scores from the rows its model is given to learn from, never from those
      kept back to calibrate it. The training rows, the columns a model file
      lists and the outcome are the same as without it.
    - The average (config.MODEL_EQUAL_AVERAGE, off as shipped). It learns
      nothing itself: each month its forecast of a row is the average of the
      four pair models' just kept, its key a hash of their four keys, and its
      final file holds their four final models (model_wrappers.EqualAverage).
      It is scored, replayed and listed like a kind of its own. When one of the
      four is not trained, neither is it, and it says which.
    - Single-contract models. One training row is one contract at one hour it
      was quoted in, its outcome whether the contract settled YES. Up to
      config.MODEL_TRAIN_MAX_ROWS of a month's hours are kept, by the draw
      the database stores beside each. A month needs
      config.MODEL_MIN_TRAIN_CONTRACTS contracts on
      config.MODEL_MIN_TRAIN_EVENTS event groups, and a group also joins the
      events that ask one question by one deadline, or whose contracts of
      one question were planned to be open together for more than
      config.MODEL_CONTRACT_GROUP_OVERLAP_HOURS hours (_contract_groups).
      The columns are a contract's own, named own_..., the kinds of event and
      who decides it, and each category and tag that enough event groups
      carry and that a pair's row holds for both contracts. The rest is done
      as for the pair models, with three differences: a model starts from the
      contract's own middle price (model_wrappers.OwnPriceStart), so it needs
      no k; model_wrappers.ContractInputs reshapes its columns; and only hour
      weights are built for (with any other choice of
      config.MODEL_ROW_WEIGHTS these models are not trained). A final model's
      input effects and dot charts explain the single contract's chance. When
      one of these kinds cannot be trained for a tested month it has no
      results in the run, and the pair models stay as they would be alone.
    - Forecasts kept. Each month's model forecasts every buyable hour of
      the month of every test pair (one whose later deadline plus 14 days
      is on or before the last day of data), and every pair's hour at each
      day's 9am Pacific checkpoint (config.SCHEDULED_RUN's time of day, the
      hour the backtest buys at on Mondays), buyable or not. A
      forecast never comes from a model that learned from its pair: a pair
      teaches a month's model only when all its rows are before that month,
      and so does a contract. A single-contract model also forecasts single
      contracts, which its scores beside a contract's own price need: a
      sample of the month's quoted hours of every contract tested in it, and
      their Monday checkpoints (_contract_hours).
    - Picking settings. For a kind with values to try
      (config.MODEL_TUNING_GRIDS), _tune fits each choice on the rows of the
      events that are not marked and scores it on the marked ones: they are
      dealt into config.MODEL_TUNING_FOLDS parts, and each part's forecasts
      go through a last step fitted on the other parts
      (_held_back_losses). config.MODEL_TUNING_RULE says which
      choice is taken, and each month's model and final model then learns
      from every event with it. When nothing can be picked the shipped
      settings stand. What was picked (_Pick) is kept in the model's file, in
      the forecasts file and in TrainingRun.picked.
    - Reuse. A month model's key is a SHA-256 of its kind, month, settings,
      seed, columns, training rows and outcomes, calibration split, library
      versions and file format, and, unless every row counts the same, of
      how its rows were weighted. The neural network's also holds each row's
      event and vote, which decide where it stops. For a kind with settings
      to pick it also holds what decides the pick (_TUNING_VERSION, the values
      to try in their order, how many events are held back, scored in how many
      parts and picked by which rule, which rows are held back and the k of
      the pairs outside them), never the settings picked, so a model that is
      used again keeps the ones picked for it. A later run trains a
      month again only when its key changed (or its file is missing), and
      then scores all its hours again; otherwise it scores only the hours
      with no forecast yet, or whose values changed. A final model is reused
      the same way while its key, the last day of data and its kind's
      month-by-month scores (which its file holds) are unchanged, unless its
      file names another format of the pair database than today's
      (config.PAIR_DATA_FORMAT), which a live run would refuse. The
      forecasts file records both, so when it does not match its checksum
      every hour is scored again and every final model is trained again; the
      months' models are still reused. Old model files are never deleted.
    - Files are written whole: the forecasts file is built in a temporary
      file beside it and renamed over it only when complete, model files
      are written to a temporary name first, and the manifest is replaced
      in one step. The checksum is written in place, right after the
      forecasts file takes its name: half of one, or an older one, matches
      nothing, so the next run makes the forecasts again. A failure before
      that leaves the old files as they were, and the next run removes the
      temporary files a stopped run left (only those: a folder named by
      --out may hold other files). One run at a time
      writes a models folder: a run holds a lock on a file there (an
      flock) from its first write until it has written its manifest, and a
      second run refuses at once.
    - Pairs that settled A YES with B NO (impossible for nested deadlines,
      left out of the database's modelling view) are left out everywhere but
      in one place: such a pair still makes its two contracts one event for
      the single-contract models (_contract_groups).
"""
import argparse
import contextlib
import copy
import fcntl
import hashlib
import itertools
import json
import logging
import math
import multiprocessing
import os
import re
import shlex
import shutil
import sqlite3
import sys
import time
import traceback
import warnings
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, NamedTuple

import numpy as np

from . import config, input_effects, memory_use, model_live, pair_db, pair_features

logger = logging.getLogger(__name__)


class ModelLabError(Exception):
    """A pair database or forecasts file cannot be trained on or read."""


# ── Fixed facts ────────────────────────────────────────────────────────────────

# The four asks the forecasts file keeps beside each row, in this order: A's
# YES ask, A's NO ask, B's YES ask, B's NO ask
_ASK_COLUMNS = ("a_yes_ask", "a_no_ask", "b_yes_ask", "b_no_ask")
# The snapshot column a row's break-even price (cost plus fee of one pair at
# the asks) is in, and the one that says whether the pair could be bought
_BREAK_EVEN_COLUMN = "break_even"
# The snapshot column holding the gap the size rule reads: contract B's mid
# price less contract A's, on the NO asks as the candles store them
_GAP_COLUMN = "gate_mid_spread"
_BUYABLE_COLUMN = "buyable"
# The keyword each kind that learns what to add to the price takes the price by
_PRICE_KEYWORDS = {"xgboost": "base_margin", "logit": "offset"}
# In the key of every pair model that starts from the price (a single-contract
# model has _OWN_PRICE_START_VERSION instead): change it whenever the same
# settings would give another such model
_PRICE_START_VERSION = "price-start-1"
# The choice of config.MODEL_CALIBRATION that calibrates on every event, and
# its part of the key of every model, pair or single-contract: change it as above
_ALL_EVENTS = "all_events"
_ALL_EVENTS_VERSION = "all-events-1"
# The label a final model's key is made under, in place of a month
_FINAL_LABEL = "final"
# The one choice of config.MODEL_ROW_WEIGHT_CHOICES that weights nothing: every
# training row counts the same
_EVERY_ROW_ALIKE = config.MODEL_ROW_WEIGHT_CHOICES[0]
# The choice of config.MODEL_ROW_WEIGHTS that gives each pair about one vote,
# which models sized to events always learn with; its part of a model's key,
# changed as above; and the kinds whose limits count the total weight, so theirs
# must add up to the number of events
_ONE_VOTE_EACH = "pair_planned"
_SIZED_VERSION = "sized-to-events-2"
# In the key of every pair model while config.MODEL_RESHAPED_INPUTS is on (a
# single-contract model has _CONTRACT_RESHAPED_VERSION instead): change it
# whenever model_wrappers.ReshapedInputs would make other values from the same rows
_RESHAPED_VERSION = "reshaped-inputs-3"
# The first part of an average's key: change it whenever the same four models
# would give another average
_AVERAGE_VERSION = "equal-average-1"
# In the key of every model whose kind has settings to pick from
# (config.MODEL_TUNING_GRIDS): change it whenever the code that picks (_tune)
# could take others from the same rows
_TUNING_VERSION = "tuning-1"
# What one training row of a single-contract model is about (_TrainingSet.unit),
# where a pair model's is about one "pair"
_CONTRACT_UNIT = "contract"
# In the key of every single-contract model, one word for each part of its own
# (model_wrappers' OwnPriceStart, ContractInputs and PairFromContracts): change
# it whenever that part would give other values from the same rows
_OWN_PRICE_START_VERSION = "own-price-start-1"
_CONTRACT_RESHAPED_VERSION = "contract-reshaped-1"
_PAIR_FROM_CONTRACTS_VERSION = "pair-from-contracts-1"
_LIMITS_COUNT_WEIGHT = ("logit", "xgboost")
# The start of scikit-learn's warning that the frozen model takes no weights.
# It has already learned, so only the calibration needs them
_FROZEN_WEIGHTS_WARNING = "Since FrozenEstimator does not appear to accept sample_weight"
_HOUR = 3_600
# The row set of scored_rows that reads the scores' sample of every test
# hour: the first of config.MODEL_ROW_SETS ("all"); the other ("monday")
# reads the test hours at a Monday checkpoint
_ROW_SET_ALL = config.MODEL_ROW_SETS[0]
# The pair_facts columns the saved trading rules read, in the order _facts_from
# lays them out
_FACT_COLUMNS = ("ticker_a, ticker_b, deadline_a, deadline_b, gap_days, category_a, tags_a, "
                 "category_b, tags_b")
# The file in the models folder a training run holds an flock on while it
# writes there (_models_folder_lock)
_LOCK_NAME = ".model_lab.lock"
# A temporary file of a file written whole: ".<its name>.<process id>.tmp"
_TEMPORARY_NAME = re.compile(r"\.(?P<name>.+)\.(?P<pid>[0-9]+)\.tmp")
# How the forecasts file writes a tested month: YYYY-MM
_MONTH_FORMAT = "%Y-%m"
# The meta keys of the forecasts file
_PREDICTIONS_META_FORMAT = "format"
_PREDICTIONS_META_DATA_THROUGH = "data_through"
_PREDICTIONS_META_BUILT_AT = "pair_data_built_at"
_PREDICTIONS_META_TRAINED_AT = "trained_at"
# Three settings change more in the file than the models' forecasts: the least
# planned hours of a pair, which the monthly k uses whatever the models use, and
# the most test hours of a month the scores count, of pairs and of single
# contracts. The value of each is kept there under its config.py name (here
# beside its name in _Constants), so that a later run can tell that one changed
# (settings_changed_since)
_SAMPLE_SETTING = "MODEL_TEST_SAMPLE_ROWS"
_PREDICTIONS_META_SETTINGS = {"MODEL_WEIGHT_MIN_LIFE_HOURS": "weight_min_life_hours",
                              _SAMPLE_SETTING: "test_sample_rows",
                              "MODEL_TEST_SAMPLE_CONTRACT_ROWS": "test_sample_contract_rows"}

# The forecasts file's tables, each with what one row is. Tickers are stored
# as the pair database orders them (A, the earlier stated deadline, first)
_PREDICTIONS_TABLES = (
    # Facts about the whole file: its format, the pair database's last day
    # of data and when that database was built, when training last ran, and
    # the three settings of _PREDICTIONS_META_SETTINGS it ran with
    "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    # One row per kind and tested month: the month model's key and file,
    # when it was trained, what it learned from (pairs, or contracts for a
    # single-contract kind, event groups and hourly rows), how many of those
    # groups calibrated it (the ones kept
    # back, or all of them when every event calibrates; 0 when it was not
    # calibrated), whether it was, and its input columns (a JSON list)
    """CREATE TABLE months (
  kind TEXT NOT NULL,
  month TEXT NOT NULL,
  key TEXT NOT NULL,
  model_file TEXT NOT NULL,
  trained_at TEXT NOT NULL,
  training_pairs INTEGER NOT NULL,
  training_events INTEGER NOT NULL,
  calibration_events INTEGER NOT NULL,
  calibrated INTEGER NOT NULL CHECK (calibrated IN (0, 1)),
  training_rows INTEGER NOT NULL,
  columns TEXT NOT NULL,
  PRIMARY KEY (kind, month)
) WITHOUT ROWID""",
    # One row per kind and pair: the first test hour whose forecast beat the
    # pair's break-even (would_buy), the forecast then, and the key of the
    # month model that made it
    """CREATE TABLE first_buys (
  kind TEXT NOT NULL,
  ticker_a TEXT NOT NULL,
  ticker_b TEXT NOT NULL,
  ts INTEGER NOT NULL,
  p REAL NOT NULL,
  key TEXT NOT NULL,
  PRIMARY KEY (kind, ticker_a, ticker_b)
) WITHOUT ROWID""",
    # One row per kind and hourly row forecast: the chance the pair pays,
    # and the key of the month model that made it
    """CREATE TABLE forecasts (
  kind TEXT NOT NULL,
  ticker_a TEXT NOT NULL,
  ticker_b TEXT NOT NULL,
  ts INTEGER NOT NULL,
  p REAL NOT NULL,
  key TEXT NOT NULL,
  PRIMARY KEY (kind, ticker_a, ticker_b, ts)
) WITHOUT ROWID""",
    # One row per kind: its final model file (name, SHA-256 and when it was
    # trained), the key it was built under, the last day of data it learned
    # to and the month-by-month scores the file holds (JSON, _history_json),
    # so a later run can reuse it, and its heaviest columns (a JSON list of
    # [column, share] pairs)
    """CREATE TABLE finals (
  kind TEXT PRIMARY KEY,
  key TEXT NOT NULL,
  file TEXT NOT NULL,
  digest TEXT NOT NULL,
  trained_at TEXT NOT NULL,
  data_through TEXT NOT NULL,
  history TEXT NOT NULL,
  importance TEXT NOT NULL
) WITHOUT ROWID""",
)
# The rows forecasts are kept for, built again from the pair database on
# every run. One row per pair and hour: its tested month, its event group,
# what the pair paid, its break-even price (cost plus fee of one pair at the
# asks), whether it could be bought then, whether it is a daily checkpoint
# hour and a Monday one, whether it is a test hour (a buyable hour of a test
# pair) and in the scores' fixed-rate sample, the four asks as the database
# holds them (empty where it has none), and a fingerprint of every input
# value the row holds (row_digest), so a changed row is scored again
_TEST_ROWS_TABLE = """CREATE TABLE test_rows (
  ticker_a TEXT NOT NULL,
  ticker_b TEXT NOT NULL,
  ts INTEGER NOT NULL,
  month TEXT NOT NULL,
  event_group TEXT NOT NULL,
  pair_paid INTEGER NOT NULL CHECK (pair_paid IN (0, 1)),
  break_even REAL,
  buyable INTEGER NOT NULL CHECK (buyable IN (0, 1)),
  daily INTEGER NOT NULL CHECK (daily IN (0, 1)),
  monday INTEGER NOT NULL CHECK (monday IN (0, 1)),
  test INTEGER NOT NULL CHECK (test IN (0, 1)),
  sampled INTEGER NOT NULL CHECK (sampled IN (0, 1)),
  a_yes_ask REAL,
  a_no_ask REAL,
  b_yes_ask REAL,
  b_no_ask REAL,
  row_digest TEXT NOT NULL,
  PRIMARY KEY (ticker_a, ticker_b, ts)
) WITHOUT ROWID"""
# The hours the single-contract models are scored on, one contract at a time,
# built again on every run. One row per tested contract and hour kept
# (_contract_hours): its tested month, the middle of the contract's prices then,
# whether it is a Monday checkpoint hour, whether it is in the scores'
# fixed-rate sample, and a fingerprint of every value a model reads there, so a
# changed hour is scored again. Made where the file has none, for one an earlier
# version wrote has none; a run asked for no such model leaves it empty
_CONTRACT_TEST_ROWS_TABLE = """CREATE TABLE IF NOT EXISTS contract_test_rows (
  ticker TEXT NOT NULL,
  ts INTEGER NOT NULL,
  month TEXT NOT NULL,
  price REAL NOT NULL,
  monday INTEGER NOT NULL CHECK (monday IN (0, 1)),
  sampled INTEGER NOT NULL CHECK (sampled IN (0, 1)),
  row_digest TEXT NOT NULL,
  PRIMARY KEY (ticker, ts)
) WITHOUT ROWID"""
# The single-contract models' other tables, each made only where the file has none,
# as above. A run asked for no such model leaves them empty
_CONTRACT_TABLES = (
    # One row per single-contract kind and hour of a pair it forecast: the chance
    # it gives each of the two contracts of settling YES, which make the pair's
    # chance in forecasts, and the key of the month model that made it
    """CREATE TABLE IF NOT EXISTS leg_forecasts (
  kind TEXT NOT NULL,
  ticker_a TEXT NOT NULL,
  ticker_b TEXT NOT NULL,
  ts INTEGER NOT NULL,
  p_a REAL NOT NULL,
  p_b REAL NOT NULL,
  key TEXT NOT NULL,
  PRIMARY KEY (kind, ticker_a, ticker_b, ts)
) WITHOUT ROWID""",
    # One row per tested contract, one with a quoted hour in a tested month that
    # settled long enough ago (_contract_hours): whether it settled YES, and its
    # event group's name (_contract_groups)
    """CREATE TABLE IF NOT EXISTS tested_contracts (
  ticker TEXT PRIMARY KEY,
  settled_yes INTEGER NOT NULL CHECK (settled_yes IN (0, 1)),
  event_group TEXT NOT NULL
) WITHOUT ROWID""",
    # One row per single-contract kind and hour of contract_test_rows: the chance
    # the contract settles YES, and the key of the month model that made it
    """CREATE TABLE IF NOT EXISTS contract_forecasts (
  kind TEXT NOT NULL,
  ticker TEXT NOT NULL,
  ts INTEGER NOT NULL,
  p REAL NOT NULL,
  key TEXT NOT NULL,
  PRIMARY KEY (kind, ticker, ts)
) WITHOUT ROWID""",
)
# The tables the yardstick reads (backtester's comparison of every forecast
# with Kalshi's price), filled afresh on every run. Each is made only where the
# file has none, since a run can start from a copy of the last run's file
_YARDSTICK_TABLES = (
    # One row per tested month (YYYY-MM), and one under _FINAL_LABEL for the
    # final models: the single k its training pairs give (monthly_k) and what
    # it was worked out from. why_one says why k is 1, Kalshi's own price,
    # when the pairs could not give one
    """CREATE TABLE IF NOT EXISTS month_k (
  month TEXT PRIMARY KEY,
  k REAL NOT NULL,
  mean_gap REAL,
  share_lost REAL,
  pairs INTEGER NOT NULL,
  hours INTEGER NOT NULL,
  why_one TEXT
) WITHOUT ROWID""",
    # One row per test pair with a test hour: what a live run would need to
    # know to decide whether the saved settings allow it (both stated
    # deadlines, the days between them, each contract's Kalshi category and
    # tags as the pair database holds them), its event group, and when both
    # results were known
    """CREATE TABLE IF NOT EXISTS pair_facts (
  ticker_a TEXT NOT NULL,
  ticker_b TEXT NOT NULL,
  deadline_a TEXT NOT NULL,
  deadline_b TEXT NOT NULL,
  gap_days INTEGER NOT NULL,
  event_group TEXT NOT NULL,
  category_a TEXT,
  tags_a TEXT NOT NULL,
  category_b TEXT,
  tags_b TEXT NOT NULL,
  label_known_ts INTEGER NOT NULL,
  PRIMARY KEY (ticker_a, ticker_b)
) WITHOUT ROWID""",
)
# One row per month model (kind, tested month and key): how it scored on the
# hours it learned from beside the hours it was tested on, each with Kalshi's
# own price scored on the same hours (_scores_beside_price, as a JSON list), and
# what calibration did to its ranking (_ranking, empty for a model with none).
# learned and ranking are worked out once, when the model is trained or first
# read, and for a single-contract model again when the pairs it is scored on may
# have changed (_contract_month), which replaces the row only if more than
# rounding moved it (_store_month_check). new_month and new_events are worked
# out again on every run, from the forecasts. Made only where the file has none,
# since a run can start from a copy of the last run's file
_MONTH_CHECKS_TABLE = """CREATE TABLE IF NOT EXISTS month_checks (
  kind TEXT NOT NULL,
  month TEXT NOT NULL,
  key TEXT NOT NULL,
  learned TEXT NOT NULL,
  ranking TEXT,
  new_month TEXT,
  new_events TEXT,
  PRIMARY KEY (kind, month, key)
) WITHOUT ROWID"""
# One row per model, a tested month's or a final one (its month is then
# _FINAL_LABEL): which settings were picked for it and how every candidate
# scored, or why none was picked (a _Pick's fields, as a JSON object). Made only
# where the file has none, as above
_MONTH_PICKS_TABLE = """CREATE TABLE IF NOT EXISTS month_picks (
  kind TEXT NOT NULL,
  month TEXT NOT NULL,
  key TEXT NOT NULL,
  picked TEXT NOT NULL,
  PRIMARY KEY (kind, month, key)
) WITHOUT ROWID"""
# One row per kind: what each input column does to its final model's forecast
# (_input_effects' lists, as JSON: effects holds the average effects, and shap a
# list of two, the interventional SHAP values and the conditional ones), the key
# of that model and how the figures were worked out (_effects_method). They are
# worked out again when either has changed. Made only where the file has none,
# since an earlier version wrote none
_INPUT_EFFECTS_TABLE = """CREATE TABLE IF NOT EXISTS input_effects (
  kind TEXT PRIMARY KEY,
  key TEXT NOT NULL,
  method TEXT NOT NULL,
  effects TEXT NOT NULL,
  shap TEXT NOT NULL
) WITHOUT ROWID"""
# Change this with any change to how those figures are worked out or laid out
_INPUT_EFFECTS_VERSION = "input-effects-2"


# ── What a run returns ─────────────────────────────────────────────────────────

@dataclass
class TrainingRun:
    """
    What one training run did and found: the parts of the models' results training fills.

    The first ten fields have exactly the shapes of the backtester's
    ModelResults fields of the same names (its docstring gives each one),
    so the backtest can copy them in: the per-kind tables name trained kinds
    only, every count is a Python int and every figure a Python float. The
    rest say where the files are and what the run cost.

    Attributes:
        entry_check (dict[str, dict]): By trained kind, the hourly first-buy
            check: {"all", "monday_eligible", "short_lived"} -> {"pairs",
            "events", "bought", "bought_events", "paid", "mean_p"}. Its pairs
            are the test pairs with a test hour; "monday_eligible" those of
            them open at some Monday 9am Pacific checkpoint of the tested
            months (an hourly row there, buyable or not: the checkpoints the
            backtest's replays look at), and "short_lived" the rest. A pair
            is bought at its first test hour whose forecast beat its
            break-even; mean_p is the mean forecast at those hours (None
            when nothing was bought).
        calibration (dict[str, tuple]): By trained kind with test hours:
            ((mean forecast, share paid, hours, event groups), ...), the
            sampled test hours of every tested month in order of forecast,
            cut into config.MODEL_CALIBRATION_BINS slices (fewer only when
            there are fewer hours), lowest first.
        importance (dict[str, tuple]): By trained kind whose final model
            gives some column a weight above 0: ((column, share), ...), its
            config.MODEL_IMPORTANCE_TOP heaviest input columns with a weight
            above 0, heaviest first, each weight a share of the total.
        history (dict[str, tuple]): By trained kind, one entry per tested
            month in order: (month's first day, accuracy ratio, Brier score,
            sampled test hours, training pairs (contracts for a
            single-contract kind), training event groups, calibration event
            groups, calibrated).
        settle_dropped (dict[date, dict[str, int]]): Tested month -> outcome
            (each of config.MODEL_OUTCOMES) -> pairs left out of its
            training because a contract had not settled by the month's
            start, though their later deadline plus
            config.MODEL_LABEL_SETTLE_DAYS (14) days was before it; {} when
            no kind was trained.
        first_month (date | None): The first tested month; None when none
            was, or when no kind was trained (tested_months still lists the
            months tested).
        data_through (date | None): The pair database's last day of data.
        trained_at (datetime | None): When the run started, in UTC (tzinfo
            datetime.UTC), to the second.
        final_models (tuple): ((kind, file, digest, trained_at,
            data_through), ...) in config.MODEL_FILE_KINDS order, one per
            trained kind: its final model file's bare name and SHA-256, the
            moment the file was trained (an earlier run's when reused) and
            the last day of data.
        not_trained (dict[str, str]): Kind -> why it has no results, in
            plain words. Every kind is in exactly one of this and
            final_models.
        out_dir (Path): The models folder written to.
        predictions_file (Path | None): The forecasts file; None when no
            month was tested, and then nothing was written.
        tested_months (tuple[date, ...]): The tested months' first days, in order.
        months_trained (dict[str, tuple[date, ...]]): By kind, the tested
            months whose model this run trained (a new key, or a missing or
            unreadable file).
        months_reused (dict[str, tuple[date, ...]]): By kind, the tested
            months whose model was kept from an earlier run.
        rows_scored (dict[str, int]): By kind, how many hourly rows this run
            forecast, of pairs and, for a single-contract kind, of single
            contracts too (0 when every forecast was kept).
        finals_trained (tuple[str, ...]): The kinds whose final model this
            run trained; the other trained kinds reused an earlier file.
        seconds (float): How long the run took.
        peak_mib (float | None): The process's peak memory by the end, in
            MiB; None when the system does not report it.
        month_checks (dict[str, tuple]): By trained kind, one entry per
            tested month in order: (month's first day, learned, new month,
            new events, ranking). The middle three are each (hours, event
            groups, the model's scores, Kalshi's price's scores), the scores
            in YARDSTICK_SCORES' order, a score None where it cannot be
            worked out. "learned" is over the hours the month's model learned
            from (_learned_scores says which), "new month" over its sampled
            test hours, and "new events" over those of them on an event group
            with no pair in its training (no contract, for a single-contract
            kind).
            ranking is what calibration did to the model's ranking, one of
            config.MODEL_RANKINGS, or None for a model with no calibration.
            Shaped like the backtester's ModelResults.month_checks.
        changes (tuple[str, ...]): The changes to training that were switched
            on, by their names in config.MODEL_TRAINING_CHANGES; () for none.
        input_effects (dict[str, tuple]): By trained kind, what each input
            column does to the final model's forecast (_input_effects),
            shaped as the backtester's ModelResults.input_effects.
        shap (dict[str, tuple]): By trained kind, what pushed each sampled
            hour's forecast, shaped as ModelResults.shap.
        conditional_shap (dict[str, tuple]): As shap, for the same kinds and
            hours, with each column changed together with those that move with
            it (ModelResults.conditional_shap).
        picked (dict[str, tuple]): By trained kind, which settings were picked
            for its models: ((month's first day, _Pick), ...) for the tested
            months that have a row in the forecasts file, in order, then
            ("final", _Pick) for the final model. The average picks nothing, so
            it is not here. It is the one field whose shape differs from that
            of the saved results' field of the same name
            (backtester.ModelResults.picked, which holds ModelPicks): a _Pick
            is this module's own.
    """
    entry_check: dict[str, dict]
    calibration: dict[str, tuple]
    importance: dict[str, tuple]
    history: dict[str, tuple]
    settle_dropped: dict[date, dict[str, int]]
    first_month: date | None
    data_through: date | None
    trained_at: datetime | None
    final_models: tuple
    not_trained: dict[str, str]
    out_dir: Path
    predictions_file: Path | None
    tested_months: tuple[date, ...] = ()
    months_trained: dict[str, tuple[date, ...]] = field(default_factory=dict)
    months_reused: dict[str, tuple[date, ...]] = field(default_factory=dict)
    rows_scored: dict[str, int] = field(default_factory=dict)
    finals_trained: tuple[str, ...] = ()
    seconds: float = 0.0
    peak_mib: float | None = None
    month_checks: dict[str, tuple] = field(default_factory=dict)
    changes: tuple[str, ...] = ()
    input_effects: dict[str, tuple] = field(default_factory=dict)
    shap: dict[str, tuple] = field(default_factory=dict)
    conditional_shap: dict[str, tuple] = field(default_factory=dict)
    picked: dict[str, tuple] = field(default_factory=dict)


@dataclass(frozen=True)
class ScoredRows:
    """
    One kind's forecasts for a set of test hours, with the facts the scores read beside them.

    scored_rows returns it. Every array has one entry per row, in the
    order (ticker A, ticker B, hour).

    Attributes:
        tickers (tuple[tuple[str, str], ...]): Each pair's (ticker A,
            ticker B), as the pair database orders them; `pair` indexes it.
        groups (tuple[str, ...]): Each event group's name (its first event
            ticker in sorted order); `group` indexes it.
        pair (np.ndarray): int64: the row's pair.
        ts (np.ndarray): int64: the row's hour, in Unix seconds (UTC).
        p (np.ndarray): float64: the kind's forecast that the pair pays.
        paid (np.ndarray): int8: 1 when the pair paid $1, 0 when $0.
        break_even (np.ndarray): float64: cost plus fee of one pair at the
            asks, in dollars.
        group (np.ndarray): int64: the row's event group.
        asks (np.ndarray): float64, one row of four per hour: A's YES ask,
            A's NO ask, B's YES ask and B's NO ask in dollars, exactly as
            the pair database holds them; NaN where it has none.
    """
    tickers: tuple[tuple[str, str], ...]
    groups: tuple[str, ...]
    pair: np.ndarray
    ts: np.ndarray
    p: np.ndarray
    paid: np.ndarray
    break_even: np.ndarray
    group: np.ndarray
    asks: np.ndarray


@dataclass(frozen=True)
class ContractRows:
    """
    One single-contract kind's chances for some hours of contracts, with the facts the scores read.

    contract_scored_rows returns it for the contracts scored one at a time,
    and leg_rows for the contracts of pairs. Every array has one entry per
    hour of a contract.

    Attributes:
        tickers (tuple[str, ...]): Each contract's ticker; `contract` indexes
            it.
        groups (tuple[str, ...]): Each event group's name; `group` indexes it.
        contract (np.ndarray): int64: the entry's contract.
        ts (np.ndarray): int64: its hour, in Unix seconds (UTC).
        p (np.ndarray): float64: the chance the kind gives the contract of
            settling YES.
        settled_yes (np.ndarray): int8: 1 when it settled YES, 0 when NO, and
            -1 where the file holds no result of it (leg_rows alone).
        price (np.ndarray): float64: the middle of the contract's own prices
            then, in dollars: Kalshi's price for it.
        group (np.ndarray): int64: its event group; -1 where the file holds
            no result.
    """
    tickers: tuple[str, ...]
    groups: tuple[str, ...]
    contract: np.ndarray
    ts: np.ndarray
    p: np.ndarray
    settled_yes: np.ndarray
    price: np.ndarray
    group: np.ndarray


@dataclass(frozen=True)
class LegRows:
    """
    One single-contract kind's chances for a set of pairs' test hours: the pair's and both contracts'.

    leg_rows returns it. `pair`, `ts` and `p` have one entry per hour of a
    pair, the hours and the pairs' numbers being scored_rows' for the same
    kind and row set.

    Attributes:
        tickers (tuple[tuple[str, str], ...]): Each pair's (ticker A,
            ticker B); `pair` indexes it.
        pair (np.ndarray): int64: the row's pair.
        ts (np.ndarray): int64: its hour, in Unix seconds (UTC).
        p (np.ndarray): float64: the chance that the pair pays, worked out
            from its two contracts' (model_wrappers.pair_chance, which holds
            it within config.MODEL_PROBABILITY_BOUNDS).
        contracts (ContractRows): Both contracts of each row: contract A of
            every row in order, then contract B of every row. Row n's are the
            entries n and n + len(ts).
    """
    tickers: tuple[tuple[str, str], ...]
    pair: np.ndarray
    ts: np.ndarray
    p: np.ndarray
    contracts: ContractRows


@dataclass(frozen=True)
class PairFacts:
    """
    What the saved trading rules read about each test pair, beside its prices.

    pair_facts returns it. Every field has one entry per pair, in the order
    of the pairs' two contracts' names. YardstickHours has the same fields
    under the same names, so the backtest's rule checks
    (backtester._pair_rules_allow and _yardstick_pairs_kept) read either.

    Attributes:
        tickers (tuple[tuple[str, str], ...]): (ticker A, ticker B).
        deadline_a (np.ndarray): int64: contract A's stated deadline as a
            date ordinal (date.toordinal).
        deadline_b (np.ndarray): int64: contract B's.
        gap_days (np.ndarray): int64: the days between them.
        category_a (tuple[str | None, ...]): Contract A's Kalshi category;
            None where Kalshi lists none.
        tag_a (tuple[str, ...]): Contract A's first tag ("General" when it
            has none), the one the exclusions read.
        category_b (tuple[str | None, ...]): Contract B's category.
        tag_b (tuple[str, ...]): Contract B's first tag.
    """
    tickers: tuple[tuple[str, str], ...]
    deadline_a: np.ndarray
    deadline_b: np.ndarray
    gap_days: np.ndarray
    category_a: tuple[str | None, ...]
    tag_a: tuple[str, ...]
    category_b: tuple[str | None, ...]
    tag_b: tuple[str, ...]


@dataclass(frozen=True)
class MonthlyK:
    """
    The single k a set of training pairs gives, and what it was worked out from (monthly_k).

    k is the share of the gap between the two contracts' prices that is a
    real chance of losing: a pair with a gap g pays with a chance of
    1 - k x g. A k of 1 takes Kalshi's price as it is.

    Attributes:
        k (float): The k, 0 to 1.
        mean_gap (float | None): The pairs' weighted average gap, in dollars;
            None when no hour has a gap.
        share_lost (float | None): The weighted share of their hours whose
            pair lost; None when no hour has a gap.
        pairs (int): How many pairs have an hour with a gap.
        hours (int): How many such hours they have.
        why_one (str | None): Why k is 1 without having been measured, in
            plain words; None when it was measured.
    """
    k: float
    mean_gap: float | None
    share_lost: float | None
    pairs: int
    hours: int
    why_one: str | None = None


@dataclass(frozen=True)
class YardstickHours:
    """
    Every test hour of a training run, with each model's forecast and what the saved rules read.

    yardstick_hours returns it. The arrays named "by hour" have one entry per
    test hour (an hour in which a test pair could be bought), in the order
    (ticker A, ticker B, hour); those named "by pair" have one per pair, and
    `pair` says which pair an hour belongs to. Pairs are numbered in the order
    of their two contracts' names.

    Attributes:
        tickers (tuple[tuple[str, str], ...]): By pair: (ticker A, ticker B).
        groups (tuple[str, ...]): Each event group's name; `group` indexes it.
        months (tuple[date, ...]): The tested months' first days, in order,
            a month with no test hour included.
        month_k (tuple[MonthlyK, ...]): Each of those months' own k.
        final_k (MonthlyK | None): The final models' k; None when no final
            model could be built.
        deadline_a (np.ndarray): int64 by pair: contract A's stated deadline
            as a date ordinal (date.toordinal).
        deadline_b (np.ndarray): int64 by pair: contract B's.
        gap_days (np.ndarray): int64 by pair: the days between them.
        category_a (tuple[str | None, ...]): By pair: contract A's Kalshi
            category; None where Kalshi lists none.
        tag_a (tuple[str, ...]): By pair: contract A's first tag ("General"
            when it has none), the one the exclusions read.
        category_b (tuple[str | None, ...]): By pair: contract B's category.
        tag_b (tuple[str, ...]): By pair: contract B's first tag.
        label_known_ts (np.ndarray): int64 by pair: when both results were
            known, in Unix seconds.
        pair (np.ndarray): int64 by hour: the hour's pair.
        ts (np.ndarray): int64 by hour: the hour, in Unix seconds (UTC).
        month (np.ndarray): int64 by hour: its month, indexing months.
        group (np.ndarray): int64 by hour: its event group.
        live_run (np.ndarray): bool by hour: whether a scheduled live run
            starts then (config.SCHEDULER_RUN_TIMES, 1 AM to 11 PM Pacific).
        paid (np.ndarray): int8 by hour: 1 when the pair paid $1, 0 when $0.
        break_even (np.ndarray): float64 by hour: cost plus fee, in dollars.
        asks (np.ndarray): float64, one row of four per hour: A's YES ask,
            A's NO ask, B's YES ask and B's NO ask, in dollars.
        forecasts (dict[str, np.ndarray]): Kind -> float64 by hour: the
            forecast its month's model made; NaN where the file holds none.
    """
    tickers: tuple[tuple[str, str], ...]
    groups: tuple[str, ...]
    months: tuple[date, ...]
    month_k: tuple[MonthlyK, ...]
    final_k: MonthlyK | None
    deadline_a: np.ndarray
    deadline_b: np.ndarray
    gap_days: np.ndarray
    category_a: tuple[str | None, ...]
    tag_a: tuple[str, ...]
    category_b: tuple[str | None, ...]
    tag_b: tuple[str, ...]
    label_known_ts: np.ndarray
    pair: np.ndarray
    ts: np.ndarray
    month: np.ndarray
    group: np.ndarray
    live_run: np.ndarray
    paid: np.ndarray
    break_even: np.ndarray
    asks: np.ndarray
    forecasts: dict[str, np.ndarray]


# ── The constants a run trains with ────────────────────────────────────────────

@dataclass(frozen=True)
class _Constants:
    """
    The MODEL_* training constants, read from config once when a run starts.

    train_in_process reads them in the calling process and hands them to
    the training process, so a value patched in the caller (as a test
    does) is the one the training uses. Every other value the training
    reads from config (among them the schedule's checkpoint hour, the model
    kinds and names, the outcomes, the file names and formats, the library
    list, the bounds a chance is held within for a log loss or log-odds,
    PRICE_EPSILON and the pair database's format) the training process
    reads for itself, from config.py as it is on disk.

    Attributes:
        settle_days (int): config.MODEL_LABEL_SETTLE_DAYS.
        max_rows (int): config.MODEL_TRAIN_MAX_ROWS.
        min_pairs (int): config.MODEL_MIN_TRAIN_PAIRS.
        min_events (int): config.MODEL_MIN_TRAIN_EVENTS.
        min_onehot_events (int): config.MODEL_MIN_ONEHOT_EVENTS.
        calibration_share (float): config.MODEL_CALIBRATION_SHARE.
        min_calibration_events (int): config.MODEL_MIN_CALIBRATION_EVENTS.
        seed (int): config.MODEL_SEED.
        params (dict[str, dict]): A copy of config.MODEL_PARAMS.
        test_sample_rows (int): config.MODEL_TEST_SAMPLE_ROWS.
        calibration_bins (int): config.MODEL_CALIBRATION_BINS.
        importance_top (int): config.MODEL_IMPORTANCE_TOP.
        permutation_rows (int): config.MODEL_PERMUTATION_ROWS.
        permutation_repeats (int): config.MODEL_PERMUTATION_REPEATS.
        effect_rows (int): config.MODEL_EFFECT_ROWS.
        shap_rows (int): config.MODEL_SHAP_ROWS.
        shap_walks (int): config.MODEL_SHAP_WALKS.
        conditional_hours (int): config.MODEL_CONDITIONAL_HOURS.
        conditional_alike (int): config.MODEL_CONDITIONAL_ALIKE.
        conditional_walks (int): config.MODEL_CONDITIONAL_WALKS.
        conditional_group (int): config.MODEL_CONDITIONAL_GROUP.
        conditional_ridge (float): config.MODEL_CONDITIONAL_RIDGE.
        range_level (float): config.MODEL_RANGE_LEVEL.
        resamples (int): config.MODEL_BOOTSTRAP_RESAMPLES.
        metric_bins (int): config.MODEL_METRIC_BINS.
        row_weights (str): config.MODEL_ROW_WEIGHTS.
        weight_min_life_hours (int): config.MODEL_WEIGHT_MIN_LIFE_HOURS.
        pair_row_cap (int): config.MODEL_PAIR_ROW_CAP.
        price_start (bool): config.MODEL_PRICE_START.
        calibration (str): config.MODEL_CALIBRATION.
        calibration_folds (int): config.MODEL_CALIBRATION_FOLDS.
        sized_to_events (bool): config.MODEL_SIZED_TO_EVENTS. While it is
            True, params are sized_params and row_weights is "pair_planned",
            however these constants were made.
        sized_params (dict[str, dict]): A copy of config.MODEL_SIZED_PARAMS.
        equal_average (bool): config.MODEL_EQUAL_AVERAGE.
        reshaped_inputs (bool): config.MODEL_RESHAPED_INPUTS.
        training_versions (dict[str, int]): A copy of
            config.MODEL_TRAINING_VERSIONS.
        validation_share (float): config.MODEL_VALIDATION_SHARE.
        min_validation_events (int): config.MODEL_MIN_VALIDATION_EVENTS.
        tuning_folds (int): config.MODEL_TUNING_FOLDS.
        tuning_rule (str): config.MODEL_TUNING_RULE.
        tuning_grids (dict[str, dict]): A copy of config.MODEL_TUNING_GRIDS,
            each setting's values as a list.
        contract_kinds (tuple[str, ...]): config.MODEL_CONTRACT_KINDS: the
            single-contract kinds the run is asked for.
        min_contracts (int): config.MODEL_MIN_TRAIN_CONTRACTS.
        contract_overlap_hours (int):
            config.MODEL_CONTRACT_GROUP_OVERLAP_HOURS.
        test_sample_contract_rows (int):
            config.MODEL_TEST_SAMPLE_CONTRACT_ROWS.
    """
    settle_days: int
    max_rows: int
    min_pairs: int
    min_events: int
    min_onehot_events: int
    calibration_share: float
    min_calibration_events: int
    seed: int
    params: dict
    test_sample_rows: int
    calibration_bins: int
    importance_top: int
    permutation_rows: int
    permutation_repeats: int
    effect_rows: int
    shap_rows: int
    shap_walks: int
    conditional_hours: int
    conditional_alike: int
    conditional_walks: int
    conditional_group: int
    conditional_ridge: float
    range_level: float
    resamples: int
    metric_bins: int
    row_weights: str
    weight_min_life_hours: int
    pair_row_cap: int
    price_start: bool
    calibration: str
    calibration_folds: int
    sized_to_events: bool
    sized_params: dict
    equal_average: bool
    reshaped_inputs: bool
    training_versions: dict
    validation_share: float
    min_validation_events: int
    tuning_folds: int
    tuning_rule: str
    tuning_grids: dict
    contract_kinds: tuple
    min_contracts: int
    contract_overlap_hours: int
    test_sample_contract_rows: int

    def __post_init__(self) -> None:
        """Put the settings and the row weights sized_to_events stands for in place."""
        if self.sized_to_events is True:
            object.__setattr__(self, "params", self.sized_params)
            object.__setattr__(self, "row_weights", _ONE_VOTE_EACH)

    @property
    def changes(self) -> tuple[str, ...]:
        """
        List the changes to training that are switched on.

        Returns:
            tuple[str, ...]: Their names, from config.MODEL_TRAINING_CHANGES
                and in its order; empty when every change is off and every
                hour counts the same.
        """
        # The one definition, which the Models page compares today's settings by too
        return config.model_training_changes(
            price_start=self.price_start, calibration=self.calibration,
            sized_to_events=self.sized_to_events, equal_average=self.equal_average,
            reshaped_inputs=self.reshaped_inputs, row_weights=self.row_weights)


def kinds_asked_for() -> tuple[str, ...]:
    """
    List what a training run is asked for now: every kind, and the pair kinds' average when it is on.

    The backtester lists the reason under each when the whole training failed.

    Returns:
        tuple[str, ...]: config.MODEL_KINDS, then config.MODEL_AVERAGE_KIND
            while config.MODEL_EQUAL_AVERAGE is on, then
            config.MODEL_CONTRACT_KINDS.
    """
    average = (config.MODEL_AVERAGE_KIND,) if config.MODEL_EQUAL_AVERAGE else ()
    return (*config.MODEL_KINDS, *average, *config.MODEL_CONTRACT_KINDS)


def _constants_now() -> _Constants:
    """
    Read every training constant from config as it is now.

    Returns:
        _Constants: The values, with deep copies of config.MODEL_PARAMS,
            config.MODEL_SIZED_PARAMS and config.MODEL_TUNING_GRIDS (a JSON
            round trip, so each kind's settings are plain values).

    Raises:
        ValueError: If a count is not a whole number of at least 1 (the
            settle days, the hours two contracts of one question may share and
            still be two events, and the event, pair and contract gates may be
            0, and events are dealt into at least 2 parts), a share, level or
            ridge is not
            between 0 and 1, MODEL_PARAMS, MODEL_SIZED_PARAMS or
            MODEL_TUNING_GRIDS does not hold a dict for exactly the kinds of
            config.MODEL_KINDS, a setting in MODEL_TUNING_GRIDS does not hold
            a list of at least one value, MODEL_TRAINING_VERSIONS does not
            hold a whole number of at least 1 for exactly those kinds,
            MODEL_ROW_WEIGHTS is not one of config.MODEL_ROW_WEIGHT_CHOICES,
            it is "pair_leaf" while the random forest's smallest leaf is
            not a whole number of rows, MODEL_PRICE_START,
            MODEL_SIZED_TO_EVENTS, MODEL_EQUAL_AVERAGE or
            MODEL_RESHAPED_INPUTS is not True or False,
            MODEL_CALIBRATION or MODEL_TUNING_RULE is not one of its choices,
            or MODEL_CONTRACT_KINDS names a kind config.MODEL_CONTRACT_BASE
            does not have.
    """
    settings = {}
    for name in ("MODEL_PARAMS", "MODEL_SIZED_PARAMS", "MODEL_TUNING_GRIDS"):
        params = getattr(config, name)
        if not isinstance(params, Mapping) or set(params) != set(config.MODEL_KINDS) or not all(
                isinstance(params[kind], Mapping) for kind in config.MODEL_KINDS):
            raise ValueError(f"config.{name} must hold one dict of settings for each kind "
                             f"of {config.MODEL_KINDS}")
        settings[name] = {kind: json.loads(json.dumps(dict(params[kind])))
                          for kind in config.MODEL_KINDS}
    for kind, grid in settings["MODEL_TUNING_GRIDS"].items():
        for name, values in grid.items():
            # One value without its comma, (1.0) for (1.0,), is a number
            if not isinstance(values, list) or not values:
                raise ValueError("config.MODEL_TUNING_GRIDS must give each setting a list of at "
                                 f"least one value to try, got {values!r} for {kind}'s {name}")
    training_versions = config.MODEL_TRAINING_VERSIONS
    if (not isinstance(training_versions, Mapping)
            or set(training_versions) != set(config.MODEL_KINDS)
            or any(type(number) is not int or number < 1
                   for number in training_versions.values())):
        raise ValueError(f"config.MODEL_TRAINING_VERSIONS must hold one whole number of at least "
                         f"1 for each kind of {config.MODEL_KINDS}, got {training_versions!r}")
    constants = _Constants(
        settle_days=config.MODEL_LABEL_SETTLE_DAYS, max_rows=config.MODEL_TRAIN_MAX_ROWS,
        min_pairs=config.MODEL_MIN_TRAIN_PAIRS, min_events=config.MODEL_MIN_TRAIN_EVENTS,
        min_onehot_events=config.MODEL_MIN_ONEHOT_EVENTS,
        calibration_share=config.MODEL_CALIBRATION_SHARE,
        min_calibration_events=config.MODEL_MIN_CALIBRATION_EVENTS, seed=config.MODEL_SEED,
        params=settings["MODEL_PARAMS"],
        test_sample_rows=config.MODEL_TEST_SAMPLE_ROWS,
        calibration_bins=config.MODEL_CALIBRATION_BINS,
        importance_top=config.MODEL_IMPORTANCE_TOP,
        permutation_rows=config.MODEL_PERMUTATION_ROWS,
        permutation_repeats=config.MODEL_PERMUTATION_REPEATS,
        effect_rows=config.MODEL_EFFECT_ROWS, shap_rows=config.MODEL_SHAP_ROWS,
        shap_walks=config.MODEL_SHAP_WALKS,
        conditional_hours=config.MODEL_CONDITIONAL_HOURS,
        conditional_alike=config.MODEL_CONDITIONAL_ALIKE,
        conditional_walks=config.MODEL_CONDITIONAL_WALKS,
        conditional_group=config.MODEL_CONDITIONAL_GROUP,
        conditional_ridge=config.MODEL_CONDITIONAL_RIDGE,
        range_level=config.MODEL_RANGE_LEVEL, resamples=config.MODEL_BOOTSTRAP_RESAMPLES,
        metric_bins=config.MODEL_METRIC_BINS, row_weights=config.MODEL_ROW_WEIGHTS,
        weight_min_life_hours=config.MODEL_WEIGHT_MIN_LIFE_HOURS,
        pair_row_cap=config.MODEL_PAIR_ROW_CAP, price_start=config.MODEL_PRICE_START,
        calibration=config.MODEL_CALIBRATION, calibration_folds=config.MODEL_CALIBRATION_FOLDS,
        sized_to_events=config.MODEL_SIZED_TO_EVENTS, sized_params=settings["MODEL_SIZED_PARAMS"],
        equal_average=config.MODEL_EQUAL_AVERAGE, reshaped_inputs=config.MODEL_RESHAPED_INPUTS,
        training_versions=dict(training_versions),
        validation_share=config.MODEL_VALIDATION_SHARE,
        min_validation_events=config.MODEL_MIN_VALIDATION_EVENTS,
        tuning_folds=config.MODEL_TUNING_FOLDS, tuning_rule=config.MODEL_TUNING_RULE,
        tuning_grids=settings["MODEL_TUNING_GRIDS"],
        contract_kinds=tuple(config.MODEL_CONTRACT_KINDS),
        min_contracts=config.MODEL_MIN_TRAIN_CONTRACTS,
        contract_overlap_hours=config.MODEL_CONTRACT_GROUP_OVERLAP_HOURS,
        test_sample_contract_rows=config.MODEL_TEST_SAMPLE_CONTRACT_ROWS)
    for name in ("settle_days", "min_pairs", "min_contracts", "min_events", "min_onehot_events",
                 "min_calibration_events", "min_validation_events", "contract_overlap_hours",
                 "seed"):
        value = getattr(constants, name)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"the training constant {name} must be a whole number of at least "
                             f"0, got {value!r}")
    for name in ("max_rows", "test_sample_rows", "test_sample_contract_rows",
                 "calibration_bins", "importance_top",
                 "permutation_rows", "permutation_repeats", "effect_rows", "shap_rows",
                 "shap_walks", "conditional_hours", "conditional_alike",
                 "conditional_walks", "conditional_group", "resamples", "metric_bins",
                 "weight_min_life_hours", "pair_row_cap"):
        value = getattr(constants, name)
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError(f"the training constant {name} must be a whole number of at least "
                             f"1, got {value!r}")
    for name in ("calibration_share", "validation_share", "range_level", "conditional_ridge"):
        value = getattr(constants, name)
        if not (isinstance(value, int | float) and 0 < value < 1):
            raise ValueError(f"the training constant {name} must be between 0 and 1, "
                             f"got {value!r}")
    if config.MODEL_ROW_WEIGHTS not in config.MODEL_ROW_WEIGHT_CHOICES:
        raise ValueError(f"config.MODEL_ROW_WEIGHTS must be one of "
                         f"{', '.join(config.MODEL_ROW_WEIGHT_CHOICES)}, "
                         f"got {config.MODEL_ROW_WEIGHTS!r}")
    for name in ("price_start", "sized_to_events", "equal_average", "reshaped_inputs"):
        value = getattr(constants, name)
        if not isinstance(value, bool):
            raise ValueError(f"config.MODEL_{name.upper()} must be True or False, got {value!r}")
    if constants.calibration not in config.MODEL_CALIBRATION_CHOICES:
        raise ValueError(f"config.MODEL_CALIBRATION must be one of "
                         f"{', '.join(config.MODEL_CALIBRATION_CHOICES)}, got "
                         f"{constants.calibration!r}")
    if constants.calibration_folds < 2:
        raise ValueError(f"config.MODEL_CALIBRATION_FOLDS must be at least 2, got "
                         f"{constants.calibration_folds!r}")
    if type(constants.tuning_folds) is not int or constants.tuning_folds < 2:
        raise ValueError(f"config.MODEL_TUNING_FOLDS must be a whole number of at least 2, got "
                         f"{constants.tuning_folds!r}")
    if constants.tuning_rule not in config.MODEL_TUNING_RULES:
        raise ValueError(f"config.MODEL_TUNING_RULE must be one of "
                         f"{', '.join(config.MODEL_TUNING_RULES)}, got {constants.tuning_rule!r}")
    if not set(constants.contract_kinds) <= set(config.MODEL_CONTRACT_BASE):
        raise ValueError(f"config.MODEL_CONTRACT_KINDS may name only "
                         f"{', '.join(config.MODEL_CONTRACT_BASE)}, "
                         f"got {config.MODEL_CONTRACT_KINDS!r}")
    leaf = constants.params["random_forest"].get("min_samples_leaf")
    if constants.row_weights == "pair_leaf" and (type(leaf) is not int or leaf < 1):
        raise ValueError("pair_leaf needs the random forest's min_samples_leaf to be a whole "
                         f"number of rows of at least 1, got {leaf!r}")
    return constants


# ── The row draw and would-buy rule ───────────────────────────────────────────

def row_draw(ticker_a: str, ticker_b: str, ts: int) -> float:
    """
    Give one hourly row its fixed draw, a number from 0 up to (not including) 1.

    A row is kept in a month's training rows when its draw is below that
    month's rate, min(1, config.MODEL_TRAIN_MAX_ROWS / the month's buyable
    hours), or below the row's own chance when rows do not all count the
    same (_choose_rows), and in the scores' sample of a month's test hours when it is
    below min(1, config.MODEL_TEST_SAMPLE_ROWS / that month's test hours).
    The draw depends only on the row (its two tickers and its hour), never
    on its pair's other rows, so a pair gives rows in proportion to its
    hours, and the same database gives the same rows on every run. It is
    the 8-byte BLAKE2b hash of "<ticker A>\\0<ticker B>\\0<hour>" (UTF-8, the
    hour as whole Unix seconds), read as a big-endian whole number and
    divided by 2^64.

    Args:
        ticker_a (str): Contract A's ticker (the earlier stated deadline).
        ticker_b (str): Contract B's ticker.
        ts (int): The row's hour, in whole Unix seconds (UTC).

    Returns:
        float: The draw, at least 0 and below 1.
    """
    digest = hashlib.blake2b(f"{ticker_a}\x00{ticker_b}\x00{int(ts)}".encode(),
                             digest_size=8).digest()
    return int.from_bytes(digest, "big") / 2 ** 64


def _row_draws(ticker_a: str, ticker_b: str, ts: np.ndarray) -> np.ndarray:
    """
    Give each of one pair's rows its draw (row_draw).

    Args:
        ticker_a (str): Contract A's ticker.
        ticker_b (str): Contract B's ticker.
        ts (np.ndarray): The rows' hours, whole Unix seconds.

    Returns:
        np.ndarray: float64, one draw per row.
    """
    return np.fromiter((row_draw(ticker_a, ticker_b, int(t)) for t in ts), dtype=np.float64,
                       count=len(ts))


def would_buy(p: np.ndarray, break_even: np.ndarray) -> np.ndarray:
    """
    Say for each hour whether a forecast would buy the pair: it beats the pair's break-even.

    The break-even is the cost of one pair at the asks plus its fee, so a
    forecast above it is one at which Kelly sizing would put money on the
    pair. A forecast must beat it by more than config.PRICE_EPSILON, the
    bot's room for float noise on a price, so one equal to it to float
    rounding never counts. A missing break-even never buys.

    Args:
        p (np.ndarray): Forecasts that the pair pays (0 to 1).
        break_even (np.ndarray): Each hour's break-even price, in dollars;
            NaN for none.

    Returns:
        np.ndarray: bool, True where the forecast would buy.
    """
    p = np.asarray(p, dtype=np.float64)
    break_even = np.asarray(break_even, dtype=np.float64)
    with np.errstate(invalid="ignore"):
        return np.isfinite(break_even) & (p > break_even + config.PRICE_EPSILON)


# ── Forecast scores ────────────────────────────────────────────────────────────

# The scores that put precision and recall in one figure -> the beta each is
# worked out at, how many times as much recall counts as precision
F_SCORE_BETAS = {"f1": 1.0, "f0_5": 0.5}


def _bounds(metric: str) -> tuple[float, float]:
    """
    The least and most one forecast score can be.

    Args:
        metric (str): One of config.MODEL_METRICS.

    Returns:
        tuple[float, float]: (-1, 1) for the accuracy ratio, (0, inf) for
            the log loss and (0, 1) for every other score.
    """
    if metric == "accuracy_ratio":
        return -1.0, 1.0
    if metric == "log_loss":
        return 0.0, math.inf
    return 0.0, 1.0


def _auc(p: np.ndarray, paid: np.ndarray) -> float | None:
    """
    The chance a random paying row's forecast is above a random losing row's, ties counting half.

    Args:
        p (np.ndarray): float64 forecasts.
        paid (np.ndarray): bool, True for a row whose pair paid.

    Returns:
        float | None: The AUC (area under the curve), 0 to 1; None when the
            rows hold only one outcome (or none).
    """
    positives = int(paid.sum())
    negatives = len(paid) - positives
    if positives == 0 or negatives == 0:
        return None
    # Average ranks, 1-based: each run of equal forecasts shares the mean of its ranks
    _, inverse, counts = np.unique(p, return_inverse=True, return_counts=True)
    ends = np.cumsum(counts)
    average_rank = ends - (counts - 1) / 2.0
    ranks = average_rank[inverse]
    return float((ranks[paid].sum() - positives * (positives + 1) / 2.0)
                 / (positives * negatives))


def _f_score(bought_paid, bought, paid_rows, beta: float) -> np.ndarray:
    """
    Combine precision and recall into one F-score, from counts of rows.

    Args:
        bought_paid: Rows the forecast would buy whose pair paid.
        bought: Rows the forecast would buy.
        paid_rows: Rows whose pair paid.
        beta (float): How many times as much recall counts as precision: 1
            counts them alike, 0.5 counts precision for more.

    Returns:
        np.ndarray: (1 + beta^2) x bought_paid / (bought + beta^2 x
            paid_rows), 0 to 1: 0 when no row bought paid, a forecast that
            buys nothing included, and NaN with no row bought and none paid.
    """
    weight = beta * beta
    below = np.asarray(bought + weight * paid_rows, dtype=np.float64)
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(below > 0, (1.0 + weight) * bought_paid / below, np.nan)


def _point_scores(p: np.ndarray, paid: np.ndarray, buy: np.ndarray
                  ) -> dict[str, float | None]:
    """
    Work out each forecast score over a set of rows, exactly.

    Args:
        p (np.ndarray): float64 forecasts (0 to 1).
        paid (np.ndarray): bool, True for a row whose pair paid.
        buy (np.ndarray): bool, True for a row the forecast would buy.

    Returns:
        dict[str, float | None]: Each of config.MODEL_METRICS -> its value,
            or None where it cannot be worked out: every one with no rows,
            the accuracy ratio with one outcome only, precision with no row
            bought, recall with no row paid, and the F1 and F0.5 scores
            with neither.
    """
    if len(p) == 0:
        return dict.fromkeys(config.MODEL_METRICS)
    low, high = config.MODEL_PROBABILITY_BOUNDS
    clipped = np.clip(p, low, high)
    outcome = paid.astype(np.float64)
    auc = _auc(p, paid)
    counts = int((buy & paid).sum()), int(buy.sum()), int(paid.sum())
    f_scores = {name: float(_f_score(*counts, beta)) if counts[1] or counts[2] else None
                for name, beta in F_SCORE_BETAS.items()}
    scores = {
        **f_scores,
        "accuracy_ratio": None if auc is None else 2.0 * auc - 1.0,
        "precision": float(paid[buy].mean()) if buy.any() else None,
        "recall": float(buy[paid].mean()) if paid.any() else None,
        "brier_score": float(np.mean((p - outcome) ** 2)),
        "log_loss": float(-np.mean(outcome * np.log(clipped)
                                   + (1.0 - outcome) * np.log(1.0 - clipped))),
        "share_paid": float(outcome.mean()),
    }
    return {metric: scores[metric] for metric in config.MODEL_METRICS}


def _resampled_scores(p: np.ndarray, paid: np.ndarray, buy: np.ndarray, group: np.ndarray,
                      *, seed: int, resamples: int, bins: int) -> dict[str, np.ndarray]:
    """
    Work out each forecast score on resamples that draw whole event groups.

    Each resample draws as many groups as there are, with replacement, and
    counts every row of each group drawn (as often as it was drawn). Every
    score but the accuracy ratio is a sum over rows, so it is added up group
    by group exactly; the accuracy ratio reads each group's forecasts in
    `bins` equal bins of chance, ties within a bin counting half.

    Args:
        p (np.ndarray): float64 forecasts (0 to 1).
        paid (np.ndarray): bool, True for a row whose pair paid.
        buy (np.ndarray): bool, True for a row the forecast would buy.
        group (np.ndarray): int64, each row's group, numbered from 0 with
            none skipped.
        seed (int): The resamples' seed.
        resamples (int): How many resamples.
        bins (int): How many bins of chance.

    Returns:
        dict[str, np.ndarray]: Each of config.MODEL_METRICS -> float64, one
            value per resample, NaN where the resample leaves it undefined.
    """
    groups = int(group.max()) + 1
    low, high = config.MODEL_PROBABILITY_BOUNDS
    clipped = np.clip(p, low, high)
    outcome = paid.astype(np.float64)
    per_group = np.stack([
        np.bincount(group, minlength=groups).astype(np.float64),
        np.bincount(group, weights=outcome, minlength=groups),
        np.bincount(group, weights=buy.astype(np.float64), minlength=groups),
        np.bincount(group, weights=(buy & paid).astype(np.float64), minlength=groups),
        np.bincount(group, weights=(p - outcome) ** 2, minlength=groups),
        np.bincount(group, weights=-(outcome * np.log(clipped)
                                     + (1.0 - outcome) * np.log(1.0 - clipped)),
                    minlength=groups),
    ], axis=1)
    slot = np.clip((p * bins).astype(np.int64), 0, bins - 1)
    paid_hist = np.zeros((groups, bins))
    lost_hist = np.zeros((groups, bins))
    np.add.at(paid_hist, (group[paid], slot[paid]), 1.0)
    np.add.at(lost_hist, (group[~paid], slot[~paid]), 1.0)
    rng = np.random.default_rng(seed)
    weights = np.zeros((resamples, groups))
    for number in range(resamples):
        weights[number] = np.bincount(rng.integers(0, groups, size=groups), minlength=groups)
    rows, paid_rows, bought, bought_paid, squared, logs = (weights @ per_group).T
    paid_bins = weights @ paid_hist
    lost_bins = weights @ lost_hist
    lost_below = np.cumsum(lost_bins, axis=1) - lost_bins
    paid_total = paid_bins.sum(axis=1)
    lost_total = lost_bins.sum(axis=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        auc = (paid_bins * (lost_below + 0.5 * lost_bins)).sum(axis=1) / (paid_total * lost_total)
        values = {
            "accuracy_ratio": np.where((paid_total > 0) & (lost_total > 0), 2.0 * auc - 1.0,
                                       np.nan),
            "precision": np.where(bought > 0, bought_paid / bought, np.nan),
            "recall": np.where(paid_rows > 0, bought_paid / paid_rows, np.nan),
            **{name: _f_score(bought_paid, bought, paid_rows, beta)
               for name, beta in F_SCORE_BETAS.items()},
            "brier_score": np.where(rows > 0, squared / rows, np.nan),
            "log_loss": np.where(rows > 0, logs / rows, np.nan),
            "share_paid": np.where(rows > 0, paid_rows / rows, np.nan),
        }
    return values


def _forecast_metrics(p, paid, buy, groups, *, seed: int, level: float, resamples: int,
                      bins: int) -> dict[str, tuple[float | None, float | None, float | None]]:
    """
    forecast_metrics' body, with the range constants handed in.

    Args:
        p: Forecasts, one per row.
        paid: 1 (or True) for a row whose pair paid, else 0.
        buy: True for a row the forecast would buy.
        groups: Each row's event group (any values that compare equal within a group).
        seed (int): The resamples' seed.
        level (float): The range's level (0.90 for the middle 90%).
        resamples (int): How many resamples.
        bins (int): How many bins of chance the resampled accuracy ratio reads.

    Returns:
        dict: As forecast_metrics.

    Raises:
        ValueError: If the four inputs differ in length, or a forecast is
            not a number from 0 to 1.
    """
    p = np.asarray(p, dtype=np.float64).reshape(-1)
    paid = np.asarray(paid).astype(bool).reshape(-1)
    buy = np.asarray(buy).astype(bool).reshape(-1)
    groups = np.asarray(groups).reshape(-1)
    if not len(p) == len(paid) == len(buy) == len(groups):
        raise ValueError("forecast_metrics needs one forecast, outcome, would-buy and group "
                         "per row")
    if len(p) and not (np.all(np.isfinite(p)) and p.min() >= 0.0 and p.max() <= 1.0):
        raise ValueError("forecast_metrics needs forecasts from 0 to 1")
    values = _point_scores(p, paid, buy)
    result: dict[str, tuple[float | None, float | None, float | None]] = {}
    if len(p) == 0:
        return dict.fromkeys(config.MODEL_METRICS, (None, None, None))
    _, group = np.unique(groups, return_inverse=True)
    group = group.astype(np.int64)
    resampled = None
    if int(group.max()) + 1 >= 2:
        resampled = _resampled_scores(p, paid, buy, group, seed=seed, resamples=resamples,
                                      bins=bins)
    tail = (1.0 - level) / 2.0 * 100.0
    for metric in config.MODEL_METRICS:
        value = values[metric]
        least, most = _bounds(metric)
        if value is None or resampled is None:
            result[metric] = (value, None, None)
            continue
        draws = resampled[metric]
        draws = draws[np.isfinite(draws)]
        if len(draws) == 0:
            result[metric] = (value, None, None)
            continue
        low, high = np.percentile(draws, [tail, 100.0 - tail])
        # The range always holds the figure itself (a resample's binned
        # accuracy ratio can sit a little apart from the exact one) and stays
        # within the score's bounds
        low = float(min(max(low, least), value))
        high = float(max(min(high, most), value))
        result[metric] = (float(value), low, high)
    return result


def forecast_metrics(p, paid, would_buy, groups, *, seed: int
                     ) -> dict[str, tuple[float | None, float | None, float | None]]:
    """
    Score a set of forecasts against what happened, each score with its 90% range.

    The forecast rows of config.MODEL_METRICS:
    accuracy_ratio (2 x AUC - 1, the AUC being the chance a random paying
    row's forecast is above a random losing row's, ties counting half),
    precision (the share paid among the rows the forecast would buy),
    recall (the share of paying rows it would buy), f1 and f0_5 (precision
    and recall in one figure, counted alike and with precision counted for
    more), brier_score (the mean
    squared gap between forecast and outcome), log_loss (the mean of minus
    the natural log of the chance the forecast gave what happened, each
    forecast held within config.MODEL_PROBABILITY_BOUNDS first) and
    share_paid (the base rate). Every row counts the same. Each range is the
    middle config.MODEL_RANGE_LEVEL (90%) of the score over
    config.MODEL_BOOTSTRAP_RESAMPLES resamples that each draw whole event
    groups, since pairs on one event resolve together; for speed a
    resample's accuracy ratio reads each group's forecasts in
    config.MODEL_METRIC_BINS bins of chance. A range always holds its score.
    The training run does not call it: it scores each kind's months with the
    same exact scores and no ranges. The backtest's views of the results
    (backtester._model_views) score the models' and the saved settings'
    forecasts with it the same way, at config.MODEL_SEED. They also score the
    single-contract models' chances for one contract at a time with it
    (backtester._contract_view): p is then the chance that the contract
    settles YES, and paid whether it did. numpy only.

    Args:
        p: Forecasts that each row's pair pays (0 to 1), one per row.
        paid: 1 (or True) for a row whose pair paid $1, else 0.
        would_buy: True for a row the forecast would buy (for the models,
            would_buy(p, break_even)).
        groups: Each row's event group, any values that compare equal
            within a group.
        seed (int): The resamples' seed, so the same rows give the same ranges.

    Returns:
        dict[str, tuple[float | None, float | None, float | None]]: Each of
            config.MODEL_METRICS, in order -> (value, low, high), Python
            floats or None. The value is None where it cannot be worked out
            (no rows; one outcome only for the accuracy ratio; no row bought
            for precision; no row paid for recall; neither for f1 and
            f0_5), and low and high are
            both None then, and when there are fewer than 2 groups.

    Raises:
        ValueError: If the four inputs differ in length, or a forecast is
            not a number from 0 to 1.
    """
    return _forecast_metrics(p, paid, would_buy, groups, seed=seed,
                             level=config.MODEL_RANGE_LEVEL,
                             resamples=config.MODEL_BOOTSTRAP_RESAMPLES,
                             bins=config.MODEL_METRIC_BINS)


# The scores the yardstick compares forecasts by, the one that decides first
YARDSTICK_SCORES = ("log_loss", "brier_score", "accuracy_ratio")


def compare_forecasts(forecasts: Mapping[str, np.ndarray], against: str, paid, groups, *,
                      seed: int) -> dict[str, dict]:
    """
    Score several forecasts of the same rows, and each one's difference from one of them.

    Every forecast is scored on the same rows with the scores
    forecast_metrics uses (the log loss, the Brier score and the accuracy
    ratio), plus its average less the share that paid, which shows a forecast
    that is too hopeful (above 0) or too gloomy (below 0). Each score is then
    compared with the same score of the forecast named by `against`: for the
    log loss and the Brier score a difference below 0 is better, for the
    accuracy ratio one above 0.

    The range beside a difference is the middle config.MODEL_RANGE_LEVEL
    (90%) of it over config.MODEL_BOOTSTRAP_RESAMPLES resamples that each
    draw whole event groups, since pairs on one event settle together. Every
    forecast is resampled with the same draws, so a range is that of the
    difference itself.

    Args:
        forecasts (Mapping[str, np.ndarray]): Name -> its forecasts that each
            row's pair pays (0 to 1), one per row.
        against (str): The name in forecasts every other one is compared with.
        paid: 1 (or True) for a row whose pair paid $1, else 0.
        groups: Each row's event group, any values that compare equal within
            a group.
        seed (int): The resamples' seed, so the same rows give the same ranges.

    Returns:
        dict[str, dict]: Name -> {"log_loss", "brier_score",
            "accuracy_ratio" and "average_gap" (its average forecast less the
            share paid), each a float or None where it cannot be worked out,
            and "against": score -> (difference, low, high)}, the low and high
            None with fewer than two groups. The difference of `against` from
            itself is 0.

    Raises:
        KeyError: If `against` is not one of the forecasts.
        ValueError: If a forecast's length differs from paid's, or it is not
            a number from 0 to 1.
    """
    paid = np.asarray(paid).astype(bool).reshape(-1)
    groups = np.asarray(groups).reshape(-1)
    bought = np.zeros(len(paid), dtype=bool)
    several = len(np.unique(groups)) >= 2
    group = np.unique(groups, return_inverse=True)[1].astype(np.int64)
    points, draws = {}, {}
    for name in dict.fromkeys((against, *forecasts)):
        p = np.asarray(forecasts[name], dtype=np.float64).reshape(-1)
        if not len(p) == len(paid) == len(groups):
            raise ValueError("compare_forecasts needs one forecast, outcome and group per row")
        if len(p) and not (np.all(np.isfinite(p)) and p.min() >= 0.0 and p.max() <= 1.0):
            raise ValueError(f"the forecasts of {name!r} are not all numbers from 0 to 1")
        points[name] = _point_scores(p, paid, bought)
        points[name]["average_gap"] = float(p.mean() - paid.mean()) if len(p) else None
        if several:
            draws[name] = _resampled_scores(p, paid, bought, group, seed=seed,
                                            resamples=config.MODEL_BOOTSTRAP_RESAMPLES,
                                            bins=config.MODEL_METRIC_BINS)
    tail = (1.0 - config.MODEL_RANGE_LEVEL) / 2.0 * 100.0
    compared = {}
    for name in forecasts:
        differences = {}
        for score in YARDSTICK_SCORES:
            here, there = points[name][score], points[against][score]
            if here is None or there is None:
                differences[score] = (None, None, None)
                continue
            value = here - there
            low = high = None
            if several:
                drawn = draws[name][score] - draws[against][score]
                drawn = drawn[np.isfinite(drawn)]
                if len(drawn):
                    low, high = np.percentile(drawn, [tail, 100.0 - tail])
                    # The range always holds the figure itself, as forecast_metrics' do
                    low, high = float(min(low, value)), float(max(high, value))
            differences[score] = (value, low, high)
        compared[name] = {**{score: points[name][score]
                             for score in (*YARDSTICK_SCORES, "average_gap")},
                          "against": differences}
    return compared


def _price_chance(gap: np.ndarray) -> np.ndarray:
    """
    Kalshi's own price read as a forecast: the chance each pair pays is 1 less its gap.

    The same rule as config.time_series_profit_prob at a k of 1, for many
    rows at once: a gap at or below 0 counts as 0.

    Args:
        gap (np.ndarray): float: each row's mid spread, in dollars.

    Returns:
        np.ndarray: float64 chances, 0 to 1 (NaN where the gap is).
    """
    return np.clip(1.0 - np.maximum(np.asarray(gap, dtype=np.float64), 0.0), 0.0, 1.0)


def _scores_beside_price(p: np.ndarray, gap: np.ndarray, paid: np.ndarray, groups: np.ndarray
                         ) -> tuple:
    """
    Score a model's forecasts and Kalshi's own price on the same hours, each hour alike.

    An hour without a gap has no price to compare with, so it is left out of
    both.

    Args:
        p (np.ndarray): float64: the model's forecasts.
        gap (np.ndarray): float: each hour's mid spread, NaN where it has none.
        paid (np.ndarray): bool: whether each hour's pair paid.
        groups (np.ndarray): Each hour's event group.

    Returns:
        tuple: (hours, event groups, the model's scores, the price's scores),
            each scores a tuple in YARDSTICK_SCORES' order, a score None
            where it cannot be worked out.
    """
    scored = np.isfinite(gap)
    p, paid, groups = p[scored], paid[scored].astype(bool), groups[scored]
    bought = np.zeros(len(p), dtype=bool)
    model, price = (_point_scores(chances, paid, bought)
                    for chances in (p, _price_chance(gap[scored])))
    return (int(len(p)), int(len(np.unique(groups))),
            tuple(model[score] for score in YARDSTICK_SCORES),
            tuple(price[score] for score in YARDSTICK_SCORES))


# ── Reading the pair database ──────────────────────────────────────────────────

@dataclass
class _Database:
    """
    What a run reads once from the pair database: every modelled pair and its fixed facts.

    The pairs are those the modelling view holds (every pair but the
    impossible ones), sorted by (ticker A, ticker B), and every per-pair
    array is in that order.

    Attributes:
        data_through (date): The meta table's last day of data.
        built_at (str): When the database was built (its meta value).
        columns (tuple[str, ...]): The model input columns, in the meta
            table's order: the snapshot columns, each pair's own facts
            (pair_features.PAIR_INPUT_COLUMNS), then the one-hot columns.
        onehot_map (dict[str, tuple[str, str, str]]): One-hot column ->
            (kind, leg, label) from the onehot_columns table.
        pair_id (np.ndarray): int64 pair numbers.
        ticker_a (tuple[str, ...]): Each pair's contract A ticker.
        ticker_b (tuple[str, ...]): Each pair's contract B ticker.
        deadline_a (np.ndarray): int64: contract A's stated deadline (the
            earlier one) as a date ordinal (date.toordinal).
        deadline_b (np.ndarray): int64: contract B's, the same way.
        label_known_ts (np.ndarray): int64: when the later of the two
            contracts settled, Unix seconds.
        first_ts (np.ndarray): int64: the pair's first hourly row.
        last_ts (np.ndarray): int64: its last hourly row.
        paid (np.ndarray): int8: 1 when the pair paid $1, 0 when $0.
        outcome (tuple[str, ...]): Each pair's config.MODEL_OUTCOMES entry.
        group (np.ndarray): int64: each pair's event group, indexing groups.
        groups (tuple[str, ...]): Each group's name: its first event ticker
            in sorted order.
        pair_inputs (np.ndarray): float32, one row per pair: its own facts
            and every one-hot column, the input columns after the snapshot
            ones, in order.
        pair_signature (tuple[bytes, ...]): Each pair's part of its rows'
            fingerprint: its own facts, and the names of the one-hot columns
            it carries.
        buyable_rows (np.ndarray): int64: each pair's buyable hourly rows.
        gap_days (np.ndarray): int64: the days between the two stated deadlines.
        category_a (tuple[str | None, ...]): Contract A's Kalshi category;
            None where Kalshi lists none.
        tags_a (tuple[str, ...]): Contract A's tags, as the JSON list the
            pair database holds.
        category_b (tuple[str | None, ...]): Contract B's category.
        tags_b (tuple[str, ...]): Contract B's tags, the same way.
    """
    data_through: date
    built_at: str
    columns: tuple[str, ...]
    onehot_map: dict[str, tuple[str, str, str]]
    pair_id: np.ndarray
    ticker_a: tuple[str, ...]
    ticker_b: tuple[str, ...]
    deadline_a: np.ndarray
    deadline_b: np.ndarray
    label_known_ts: np.ndarray
    first_ts: np.ndarray
    last_ts: np.ndarray
    paid: np.ndarray
    outcome: tuple[str, ...]
    group: np.ndarray
    groups: tuple[str, ...]
    pair_inputs: np.ndarray
    pair_signature: tuple[bytes, ...]
    buyable_rows: np.ndarray
    gap_days: np.ndarray
    category_a: tuple[str | None, ...]
    tags_a: tuple[str, ...]
    category_b: tuple[str | None, ...]
    tags_b: tuple[str, ...]


@dataclass(frozen=True)
class _Contracts:
    """
    What a run reads once about the single contracts: every settled one the pair database holds.

    A contract is here whether or not it is in a pair. Every array has one
    entry per contract, in the order of their numbers, but the last two, which
    have one per pair of _Database, in its order.

    Attributes:
        columns (tuple[str, ...]): The input columns a single-contract model
            may read: the stored hourly columns under their own_ names, the
            event types and deciders, then the labels (one Kalshi category or
            tag each) a pair's row holds for both its contracts.
        contract_id (np.ndarray): int64: each contract's number.
        ticker (tuple[str, ...]): Its ticker.
        deadline (np.ndarray): int64: its stated deadline as a date ordinal
            (date.toordinal).
        settled_ts (np.ndarray): int64: when it settled, Unix seconds.
        settled_yes (np.ndarray): int8: 1 when it settled YES, 0 when NO.
        first_ts (np.ndarray): int64: its first quoted hour; 0 when it has none.
        quoted_hours (np.ndarray): int64: how many quoted hours it has.
        group (np.ndarray): int64: its event group (_contract_groups),
            indexing groups. These are not the pairs' groups in _Database.
        groups (tuple[str, ...]): Each group's name: its first event ticker
            in sorted order.
        marks (np.ndarray): int8, one row per contract: the input columns after
            the hourly ones, each 1 for what the contract carries and 0 for
            what it does not.
        signature (tuple[bytes, ...]): Its part of its hours' fingerprint: its
            event types, and the names of the labels it carries.
        pair_places (np.ndarray): int64, two a pair: where contract A and
            contract B are here; -1 for one that is not here.
        pair_group (np.ndarray): int64: the pair's event group here.
    """
    columns: tuple[str, ...]
    contract_id: np.ndarray
    ticker: tuple[str, ...]
    deadline: np.ndarray
    settled_ts: np.ndarray
    settled_yes: np.ndarray
    first_ts: np.ndarray
    quoted_hours: np.ndarray
    group: np.ndarray
    groups: tuple[str, ...]
    marks: np.ndarray
    signature: tuple[bytes, ...]
    pair_places: np.ndarray
    pair_group: np.ndarray


def _quoted(name: str) -> str:
    """
    Double-quote a column name for SQL (every name here is already a checked identifier).

    Args:
        name (str): The name.

    Returns:
        str: The name in double quotes, any double quote in it doubled.
    """
    return '"' + name.replace('"', '""') + '"'


def _event_groups(event_a: list[str], event_b: list[str]) -> tuple[np.ndarray, tuple[str, ...]]:
    """
    Join events that share a pair into event groups, and name each group.

    Two events are in one group when some pair has a contract on each, so
    every pair on one group's events can resolve together. Each group is
    named by its first event ticker in sorted order, and the groups are
    numbered in the order of their names.

    Args:
        event_a (list[str]): Each pair's contract A event ticker.
        event_b (list[str]): Each pair's contract B event ticker.

    Returns:
        tuple[np.ndarray, tuple[str, ...]]: Each pair's group number
            (int64), and each group's name by number.
    """
    parent: dict[str, str] = {}

    def root(event: str) -> str:
        """Follow an event to its group's root, shortening the path as it goes."""
        parent.setdefault(event, event)
        while parent[event] != event:
            parent[event] = parent[parent[event]]
            event = parent[event]
        return event

    for a, b in zip(event_a, event_b, strict=True):
        first, second = root(a), root(b)
        if first != second:
            parent[max(first, second)] = min(first, second)
    members: dict[str, list[str]] = {}
    for event in parent:
        members.setdefault(root(event), []).append(event)
    name_of_root = {top: min(events) for top, events in members.items()}
    names = tuple(sorted(name_of_root.values()))
    number = {name: index for index, name in enumerate(names)}
    group = np.array([number[name_of_root[root(a)]] for a in event_a], dtype=np.int64)
    return group, names


def _contract_groups(events: Sequence[str], questions: Sequence[str], deadlines: Sequence[int],
                     opened: Sequence[int | None], pairs: Sequence[tuple[str, str]],
                     overlap_hours: int) -> tuple[np.ndarray, np.ndarray, tuple[str, ...]]:
    """
    Join the events whose contracts can resolve together, for the single-contract models.

    Two events are in one group when they hold the two contracts of a stored
    pair; when each lists one question by the same stated deadline, as two
    series can; or when each lists one question and the two contracts were
    planned to be open together for more than overlap_hours. So a question that
    is asked again every week is usually a new event each week.

    A contract's planned life runs from its opening to the end of its stated
    deadline. Its real close would not do: a market closes early when its event
    happens. One pass over a question's contracts, in the order they opened,
    finds every overlap: a contract that overlaps any earlier one for that long
    overlaps the one planned to end last for as long.

    Args:
        events (Sequence[str]): Each contract's event ticker.
        questions (Sequence[str]): The question each asks, without its deadline.
        deadlines (Sequence[int]): Its stated deadline, as a day number
            (date.toordinal).
        opened (Sequence[int | None]): When it opened, Unix seconds; None for
            one with no planned life, which only the other two rules join.
        pairs (Sequence[tuple[str, str]]): The two event tickers of every
            stored pair, the ones that settled impossibly included.
        overlap_hours (int): The hours two contracts of one question may share
            and still be two events.

    Returns:
        tuple[np.ndarray, np.ndarray, tuple[str, ...]]: Each contract's group
            number and each pair's (int64), and each group's name by number, as
            _event_groups names them.
    """
    # The first event met with each (question, stated deadline)
    first_with: dict[tuple[str, int], str] = {}
    together: list[tuple[str, str]] = []
    lives: dict[str, list[tuple[int, int, str]]] = {}
    for event, question, deadline, start in zip(events, questions, deadlines, opened,
                                                strict=True):
        together.append((event, first_with.setdefault((question, deadline), event)))
        if start is not None:
            # The one rule for the moment a stated deadline ends
            end = pair_features.deadline_end_ts(date.fromordinal(deadline))
            lives.setdefault(question, []).append((start, end, event))
    overlaps = []
    for asked in lives.values():
        asked.sort()
        _, latest_end, longest = asked[0]
        for start, end, event in asked[1:]:
            if min(latest_end, end) - start > overlap_hours * _HOUR:
                overlaps.append((longest, event))
            if end > latest_end:
                latest_end, longest = end, event
    links = [*together, *pairs, *overlaps]
    group, names = _event_groups([one for one, _ in links], [other for _, other in links])
    count = len(together)
    return group[:count], group[count:count + len(pairs)], names


def _outcome_text(a_yes: int, b_yes: int) -> str:
    """
    Name how a pair settled, as config.MODEL_OUTCOMES writes it.

    Args:
        a_yes (int): 1 when contract A settled YES.
        b_yes (int): 1 when contract B settled YES.

    Returns:
        str: "yes/yes", "no/no" or "no/yes".

    Raises:
        ModelLabError: For A YES with B NO, which the modelling view leaves out.
    """
    text = f"{'yes' if a_yes else 'no'}/{'yes' if b_yes else 'no'}"
    if text not in config.MODEL_OUTCOMES:
        raise ModelLabError(f"a modelled pair settled {text}, which nested deadlines rule out")
    return text


def _read_database(conn: sqlite3.Connection, path: Path) -> _Database:
    """
    Read the pair database's meta values and every modelled pair's fixed facts.

    It checks that the meta table's list of model input columns is the
    snapshot columns, then each pair's own facts, then one-hot columns that
    pair_onehot holds, exactly as pair_features.model_input_columns lists
    them, and counts each pair's buyable rows (one pass over the hourly
    rows, pairs first).

    Args:
        conn (sqlite3.Connection): A read-only connection (pair_db.open_read_only).
        path (Path): The database file, for the messages.

    Returns:
        _Database: The facts.

    Raises:
        ModelLabError: If the meta table lacks its last day of data or its
            input columns, or the columns are not laid out as above.
    """
    meta = dict(conn.execute("SELECT key, value FROM meta").fetchall())
    try:
        data_through = date.fromisoformat(meta["data_through"])
        columns = tuple(json.loads(meta[pair_db.MODEL_INPUT_COLUMNS_KEY]))
    except (KeyError, ValueError, TypeError) as exc:
        raise ModelLabError(f"{path}: its meta table lacks a readable data_through or "
                            f"model_input_columns ({exc})") from exc
    fixed = pair_features.SNAPSHOT_COLUMNS + pair_features.PAIR_INPUT_COLUMNS
    if columns[:len(fixed)] != fixed:
        raise ModelLabError(f"{path}: its model input columns do not start with the snapshot "
                            "columns and the pairs' own facts")
    try:
        # The one check of a one-hot column's name, which goes into SQL here
        onehot_names = pair_features.checked_onehot_names(columns[len(fixed):])
    except ValueError as exc:
        raise ModelLabError(f"{path}: a one-hot input column is not a column name ({exc})") from exc
    # The one order of the input columns, which the database's writer stored
    if pair_features.model_input_columns(onehot_names) != columns:
        raise ModelLabError(f"{path}: its model input columns are not in "
                            "pair_features.model_input_columns' order")
    onehot_map = {name: (kind, leg, label) for name, kind, leg, label in conn.execute(
        "SELECT name, kind, leg, label FROM onehot_columns")}
    if set(onehot_map) != set(onehot_names):
        raise ModelLabError(f"{path}: its one-hot input columns are not the columns "
                            "onehot_columns lists")
    # Each pair's own facts, after the 19 columns read by their place below
    own_facts = ", ".join(f"p.{_quoted(name)}" for name in pair_features.PAIR_INPUT_COLUMNS)
    rows = conn.execute(
        f"""SELECT p.pair_id, p.ticker_a, p.ticker_b, p.ladder, p.gap_days, p.pair_paid,
  p.a_resolved_yes, p.b_resolved_yes, p.label_known_ts, p.first_ts, p.last_ts,
  ca.event_ticker, cb.event_ticker, cb.stated_deadline, ca.stated_deadline,
  ca.category, ca.tags, cb.category, cb.tags, {own_facts}
FROM pairs AS p
JOIN contracts AS ca ON ca.ticker = p.ticker_a
JOIN contracts AS cb ON cb.ticker = p.ticker_b
WHERE p.impossible = 0
ORDER BY p.ticker_a, p.ticker_b""").fetchall()
    onehot_rows: dict[int, tuple] = {}
    if onehot_names:
        select = ", ".join(_quoted(name) for name in onehot_names)
        onehot_rows = {row[0]: row[1:] for row in conn.execute(
            f"SELECT pair_id, {select} FROM pair_onehot")}
    # Each pair's buyable rows, read pairs first so SQLite walks each pair's
    # rows in key order rather than the time index
    buyable = dict(conn.execute(
        "SELECT p.pair_id, SUM(s.buyable) FROM pairs AS p "
        "CROSS JOIN snapshots AS s ON s.pair_id = p.pair_id "
        "WHERE p.impossible = 0 GROUP BY p.pair_id").fetchall())
    width = len(pair_features.PAIR_INPUT_COLUMNS)
    pair_inputs = np.zeros((len(rows), width + len(onehot_names)), dtype=np.float32)
    signatures = []
    for index, row in enumerate(rows):
        values = onehot_rows.get(row[0], (0,) * len(onehot_names))
        facts = row[-width:]
        pair_inputs[index, :width] = facts
        pair_inputs[index, width:] = values
        carried = [name for name, value in zip(onehot_names, values, strict=True) if value]
        signatures.append(np.array(facts, dtype=np.float64).tobytes()
                          + "\x00".join(carried).encode())
    group, groups = _event_groups([row[11] for row in rows], [row[12] for row in rows])
    return _Database(
        data_through=data_through, built_at=str(meta.get("built_at", "")), columns=columns,
        onehot_map=onehot_map,
        pair_id=np.array([row[0] for row in rows], dtype=np.int64),
        ticker_a=tuple(row[1] for row in rows), ticker_b=tuple(row[2] for row in rows),
        deadline_a=np.array([date.fromisoformat(row[14]).toordinal() for row in rows],
                            dtype=np.int64),
        deadline_b=np.array([date.fromisoformat(row[13]).toordinal() for row in rows],
                            dtype=np.int64),
        label_known_ts=np.array([row[8] for row in rows], dtype=np.int64),
        first_ts=np.array([row[9] for row in rows], dtype=np.int64),
        last_ts=np.array([row[10] for row in rows], dtype=np.int64),
        paid=np.array([row[5] for row in rows], dtype=np.int8),
        outcome=tuple(_outcome_text(row[6], row[7]) for row in rows),
        group=group, groups=groups, pair_inputs=pair_inputs,
        pair_signature=tuple(signatures),
        buyable_rows=np.array([int(buyable.get(row[0]) or 0) for row in rows], dtype=np.int64),
        gap_days=np.array([row[4] for row in rows], dtype=np.int64),
        category_a=tuple(row[15] for row in rows), tags_a=tuple(row[16] for row in rows),
        category_b=tuple(row[17] for row in rows), tags_b=tuple(row[18] for row in rows))


def _read_contracts(conn: sqlite3.Connection, db: _Database, constants: _Constants
                    ) -> _Contracts:
    """
    Read the single contracts' facts: which are one event, and which columns a model may read.

    A label (a Kalshi category or tag) is read only when a pair's row has a
    column for it on contract A and one on contract B, under the same name: a
    model asked about both contracts of a pair then finds it in the pair's row.

    Args:
        conn (sqlite3.Connection): The pair database, read-only.
        db (_Database): The database's facts about its pairs.
        constants (_Constants): The run's constants.

    Returns:
        _Contracts: The facts.
    """
    from . import model_wrappers
    # After the 12 columns read by their place below
    types = ", ".join(_quoted(name) for name in pair_features.EVENT_TYPE_COLUMNS)
    rows = conn.execute(
        f"""SELECT contract_id, ticker, event_ticker, question, stated_deadline, open_ts,
  first_quoted_ts, quoted_hours, settlement_ts, resolved_yes, category, tags, {types}
FROM single_contracts ORDER BY contract_id""").fetchall()
    # From the pairs table itself: the modelled pairs leave the impossible ones out
    stored = conn.execute(
        """SELECT p.ticker_a, p.ticker_b, ca.event_ticker, cb.event_ticker FROM pairs AS p
JOIN contracts AS ca ON ca.ticker = p.ticker_a
JOIN contracts AS cb ON cb.ticker = p.ticker_b""").fetchall()
    deadlines = [date.fromisoformat(row[4]).toordinal() for row in rows]
    group, stored_group, groups = _contract_groups(
        [row[2] for row in rows], [row[3] for row in rows], deadlines,
        [row[6] if row[5] is None else row[5] for row in rows], [row[2:] for row in stored],
        constants.contract_overlap_hours)
    labels = []
    for name in db.columns:
        kind, leg, label = db.onehot_map.get(name, (None, None, None))
        if leg == "a":
            own = model_wrappers.OWN_PREFIX + name.removeprefix("a_")
            # The wrapper's own rule for the column it takes for contract B
            if db.onehot_map.get(model_wrappers.leg_column(own, "b")) == (kind, "b", label):
                labels.append((own, kind, label))
    marks = np.zeros((len(rows), len(pair_features.EVENT_TYPE_COLUMNS) + len(labels)),
                     dtype=np.int8)
    signatures = []
    for place, row in enumerate(rows):
        carried = {("category", row[10]), *(("tag", tag) for tag in json.loads(row[11]))}
        held = [(kind, label) in carried for _, kind, label in labels]
        marks[place] = [*row[12:], *held]
        signatures.append(np.array(row[12:], dtype=np.float64).tobytes() + "\x00".join(
            own for (own, _, _), has in zip(labels, held, strict=True) if has).encode())
    place_of = {row[1]: place for place, row in enumerate(rows)}
    group_of = {row[:2]: int(number) for row, number in zip(stored, stored_group, strict=True)}
    tickers = list(zip(db.ticker_a, db.ticker_b, strict=True))
    return _Contracts(
        columns=(*(model_wrappers.OWN_PREFIX + name for name in pair_features.CONTRACT_COLUMNS),
                 *pair_features.EVENT_TYPE_COLUMNS, *(own for own, _, _ in labels)),
        contract_id=np.array([row[0] for row in rows], dtype=np.int64),
        ticker=tuple(row[1] for row in rows), deadline=np.array(deadlines, dtype=np.int64),
        settled_ts=np.array([row[8] for row in rows], dtype=np.int64),
        settled_yes=np.array([row[9] for row in rows], dtype=np.int8),
        first_ts=np.array([row[6] or 0 for row in rows], dtype=np.int64),
        quoted_hours=np.array([row[7] for row in rows], dtype=np.int64),
        group=group, groups=groups, marks=marks, signature=tuple(signatures),
        pair_places=np.array([[place_of.get(ticker, -1) for ticker in pair] for pair in tickers],
                             dtype=np.int64).reshape(-1, 2),
        pair_group=np.array([group_of[pair] for pair in tickers], dtype=np.int64))


def _snapshot_select() -> str:
    """
    The SQL list of every snapshot column, in pair_features.SNAPSHOT_COLUMNS order.

    Returns:
        str: The quoted names, comma separated.
    """
    return ", ".join(_quoted(name) for name in pair_features.SNAPSHOT_COLUMNS)


def _pair_rows(conn: sqlite3.Connection, pair_id: int, *, start_ts: int | None = None,
               end_ts: int | None = None) -> tuple[np.ndarray, np.ndarray]:
    """
    Read one pair's buyable hourly rows, oldest first, within a span of hours.

    The query names the pair, so SQLite reads its rows through the hourly
    table's own key (pair, hour), never the time index.

    Args:
        conn (sqlite3.Connection): The pair database, read-only.
        pair_id (int): The pair's number.
        start_ts (int | None): The first hour to read (Unix seconds); None for no limit.
        end_ts (int | None): Read hours strictly before this; None for no limit.

    Returns:
        tuple[np.ndarray, np.ndarray]: The rows' hours (int64) and their
            snapshot columns (float64, one row per hour, NaN where empty).
    """
    sql = (f"SELECT ts, {_snapshot_select()} FROM snapshots "
           f"WHERE pair_id = ? AND {_quoted(_BUYABLE_COLUMN)} = 1")
    params: list[int] = [int(pair_id)]
    if start_ts is not None:
        sql += " AND ts >= ?"
        params.append(int(start_ts))
    if end_ts is not None:
        sql += " AND ts < ?"
        params.append(int(end_ts))
    rows = conn.execute(sql + " ORDER BY ts", params).fetchall()
    if not rows:
        return (np.zeros(0, dtype=np.int64),
                np.zeros((0, len(pair_features.SNAPSHOT_COLUMNS)), dtype=np.float64))
    values = np.array(rows, dtype=np.float64)
    return values[:, 0].astype(np.int64), values[:, 1:]


def _pair_hours(conn: sqlite3.Connection, pair_id: int, end_ts: int) -> np.ndarray:
    """
    Read the hours one pair could be bought in, oldest first, without their columns.

    The same hours _pair_rows reads up to end_ts, for the weights, which
    need every hour of a month's pairs before any row is chosen.

    Args:
        conn (sqlite3.Connection): The pair database, read-only.
        pair_id (int): The pair's number.
        end_ts (int): Read hours strictly before this (Unix seconds).

    Returns:
        np.ndarray: int64, the hours in Unix seconds.
    """
    rows = conn.execute(
        f"SELECT ts FROM snapshots WHERE pair_id = ? AND {_quoted(_BUYABLE_COLUMN)} = 1 "
        "AND ts < ? ORDER BY ts", (int(pair_id), int(end_ts))).fetchall()
    return np.array([row[0] for row in rows], dtype=np.int64)


def _inputs(db: _Database, pair: np.ndarray, snapshots: np.ndarray) -> np.ndarray:
    """
    Lay out rows' full model input columns: their snapshot values, then their pairs' own.

    Args:
        db (_Database): The database's facts.
        pair (np.ndarray): int64, each row's pair.
        snapshots (np.ndarray): float64, each row's snapshot columns.

    Returns:
        np.ndarray: float32, one row per row, in db.columns' order.
    """
    width = len(pair_features.SNAPSHOT_COLUMNS)
    out = np.empty((len(pair), len(db.columns)), dtype=np.float32)
    out[:, :width] = snapshots
    out[:, width:] = db.pair_inputs[pair]
    return out


def _row_digests(signatures: Sequence[bytes], unit: np.ndarray, hourly: np.ndarray) -> list[str]:
    """
    Fingerprint each row's input values, so a later run can tell a changed row.

    The fingerprint covers the row's hourly values and its pair's (or single
    contract's) own facts and carried one-hot columns by name, so a one-hot
    column added to the database for other pairs leaves it unchanged.

    Args:
        signatures (Sequence[bytes]): Each pair's own part
            (_Database.pair_signature), or each contract's
            (_Contracts.signature).
        unit (np.ndarray): int64, each row's pair or contract.
        hourly (np.ndarray): float64, each row's hourly columns.

    Returns:
        list[str]: 32 hex digits per row.
    """
    values = np.ascontiguousarray(hourly, dtype=np.float64)
    return [hashlib.blake2b(signatures[int(index)] + row.tobytes(),
                            digest_size=16).hexdigest()
            for index, row in zip(unit, values, strict=True)]


# ── Months, gates and plans ────────────────────────────────────────────────────

def _utc_ts(day: date) -> int:
    """
    The moment a UTC day begins, in Unix seconds.

    Args:
        day (date): The day.

    Returns:
        int: 00:00 UTC on that day.
    """
    return int(datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp())


def _next_month(month: date) -> date:
    """
    The first day of the month after a month's first day.

    Args:
        month (date): A month's first day.

    Returns:
        date: The next month's first day.
    """
    return date(month.year + month.month // 12, month.month % 12 + 1, 1)


def _month_text(month: date) -> str:
    """
    Write a month as the forecasts file does.

    Args:
        month (date): The month's first day.

    Returns:
        str: YYYY-MM.
    """
    return month.strftime(_MONTH_FORMAT)


@dataclass(frozen=True)
class _Plan:
    """
    Which pairs a model with one cutoff learns from, its columns and its kept-back events.

    For a single-contract model (_contract_plan) every pair here is a single
    contract, and the columns are places in _Contracts'.

    Attributes:
        cutoff (date): The first day the model knows nothing of: a tested
            month's first day, or the day after the last day of data for a
            final model.
        pairs (np.ndarray): int64: the training pairs, in ticker order.
        dropped (dict[str, int]): Outcome -> pairs whose later deadline plus
            the settle days was before the cutoff but whose contracts had not
            both settled by then (each of config.MODEL_OUTCOMES, 0 included).
            Empty for single contracts: nothing reports those.
        events (int): The event groups the training pairs are on.
        column_index (np.ndarray): int64: the model's input columns, as
            places in the database's input columns.
        columns (tuple[str, ...]): Their names, in order.
        held_groups (np.ndarray): bool by group: the groups kept back to
            calibrate the model. _plan marks the newest ones, whatever
            config.MODEL_CALIBRATION says (none when the model cannot be
            calibrated); _calibrated_rows clears the marks in the copy it
            keeps when every group calibrates the model.
        calibration_events (int): How many groups calibrate it: the marked
            ones, or every group in the copy _calibrated_rows keeps when they
            all do.
        why_uncalibrated (str | None): Why no group calibrates it, in plain
            words; None when some do.
        validation_groups (np.ndarray): bool by group: the newest groups, held
            back to pick the model's settings on. _training_set settles
            whether a pick on them would work.
        validation_events (int): How many groups those are.
        why_untuned (str | None): Why no group is held back to pick settings
            on, in plain words; None when some are.
    """
    cutoff: date
    pairs: np.ndarray
    dropped: dict[str, int]
    events: int
    column_index: np.ndarray
    columns: tuple[str, ...]
    held_groups: np.ndarray
    calibration_events: int
    why_uncalibrated: str | None
    validation_groups: np.ndarray
    validation_events: int
    why_untuned: str | None


def _newest_groups(group: np.ndarray, deadline: np.ndarray, names: Sequence[str],
                   share: float, least: int, purpose: str) -> tuple[list[int], str | None]:
    """
    Choose the newest event groups that hold a share of the units and at least `least` groups.

    A unit is a pair (or, for a single-contract model, a contract): `group`
    gives each one's event group and `deadline` the day its result is fixed
    by. Groups are put in order of their newest deadline (ties by name, the
    later name first) and taken until both are reached. None is taken when
    that would take more groups than it leaves.

    Args:
        group (np.ndarray): int64: each unit's group. There must be a unit.
        deadline (np.ndarray): int64: each unit's stated deadline, as a day
            number (date.toordinal).
        names (Sequence[str]): Every group's name, by its number.
        share (float): The share of the units to hold, above 0 and below 1.
        least (int): The fewest groups to take.
        purpose (str): What the groups are kept back for, as the reason says
            it: "for calibration" or "to pick settings on".

    Returns:
        tuple[list[int], str | None]: The groups' numbers, newest first, and
            None; or ([], why) in plain words when none is taken.
    """
    present = np.unique(group)
    newest = {int(g): int(deadline[group == g].max()) for g in present}
    order = sorted(newest, key=lambda g: (newest[g], names[g]), reverse=True)
    needed = share * len(group)
    held = 0
    taken: list[int] = []
    for g in order:
        if held >= needed and len(taken) >= least:
            break
        taken.append(g)
        held += int((group == g).sum())
    if len(present) - len(taken) < len(taken):
        return [], (f"it had too few event groups ({len(present)}) to keep {len(taken)} back "
                    f"{purpose} and learn from at least as many")
    return taken, None


def _kept_back(group: np.ndarray, deadline: np.ndarray, names: Sequence[str],
               constants: _Constants, unit: str) -> dict:
    """
    Keep a plan's newest event groups back twice: to calibrate its model, and to pick its settings on.

    The groups are kept (_newest_groups) until they hold calibration_share of
    the units and min_calibration_events groups, and until they hold
    validation_share of them and min_validation_events groups. Both start from
    the newest group, so the two parts share groups.

    Args:
        group (np.ndarray): int64: each unit's event group (_newest_groups says
            what a unit is).
        deadline (np.ndarray): int64: each unit's stated deadline, as a day
            number (date.toordinal).
        names (Sequence[str]): Every group's name, by its number.
        constants (_Constants): The run's constants.
        unit (str): What the units are called: "pairs" or "single contracts".

    Returns:
        dict: _Plan's fields that say which groups those are, and why there are
            none.
    """
    held, validation = np.zeros(len(names), dtype=bool), np.zeros(len(names), dtype=bool)
    why = why_untuned = f"it had no {unit} to learn from"
    if len(group):
        taken, why = _newest_groups(group, deadline, names, constants.calibration_share,
                                    constants.min_calibration_events, "for calibration")
        held[taken] = True
        taken, why_untuned = _newest_groups(
            group, deadline, names, constants.validation_share,
            constants.min_validation_events, "to pick settings on")
        validation[taken] = True
    return {"held_groups": held, "calibration_events": int(held.sum()), "why_uncalibrated": why,
            "validation_groups": validation, "validation_events": int(validation.sum()),
            "why_untuned": why_untuned}


def _plan(db: _Database, cutoff: date, constants: _Constants) -> _Plan:
    """
    Choose the pairs, the columns and the kept-back events of a model with a given cutoff.

    A pair trains the model when its later stated deadline plus the settle
    days falls before the cutoff and both its contracts had settled before
    the cutoff's first moment (00:00 UTC). A one-hot column is kept when the
    training pairs carry it on at least min_onehot_events groups, and so is a
    column that says what kind of event it is or who decides it.

    The newest training groups, by their pairs' later deadlines, are kept back
    twice (_newest_groups): until they hold calibration_share of the training
    pairs and min_calibration_events groups, to calibrate the model, and until
    they hold validation_share of the pairs and min_validation_events groups,
    to pick its settings on. Both start from the newest group, so the two
    parts share groups; _training_set settles which of them the model uses.

    Args:
        db (_Database): The database's facts.
        cutoff (date): The first day the model may know nothing of.
        constants (_Constants): The run's constants.

    Returns:
        _Plan: The plan.
    """
    cutoff_ts = _utc_ts(cutoff)
    known = db.deadline_b + constants.settle_days < cutoff.toordinal()
    settled = db.label_known_ts < cutoff_ts
    pairs = np.flatnonzero(known & settled)
    late = np.flatnonzero(known & ~settled)
    dropped = dict.fromkeys(config.MODEL_OUTCOMES, 0)
    for index in late:
        dropped[db.outcome[index]] += 1
    groups = db.group[pairs]
    # The hourly columns, ladder and gap_days are always kept. An event's type or
    # decider is 0 or 1, as a one-hot column is: found on one event alone, either
    # would tell a model that event's result
    fixed_width = len(pair_features.SNAPSHOT_COLUMNS) + len(pair_features.PAIR_INPUT_COLUMNS)
    marks = set(pair_features.PAIR_INPUT_COLUMNS) & set(pair_features.KEPT_AS_STORED_COLUMNS)
    keep = []
    for place, name in enumerate(db.columns):
        if place < fixed_width and name not in marks:
            keep.append(place)
            continue
        carried = db.pair_inputs[pairs, place - len(pair_features.SNAPSHOT_COLUMNS)] > 0.5
        if len(np.unique(groups[carried])) >= constants.min_onehot_events:
            keep.append(place)
    column_index = np.array(keep, dtype=np.int64)
    return _Plan(cutoff=cutoff, pairs=pairs, dropped=dropped, events=len(np.unique(groups)),
                 column_index=column_index,
                 columns=tuple(db.columns[place] for place in column_index),
                 **_kept_back(groups, db.deadline_b[pairs], db.groups, constants, "pairs"))


def _contract_plan(contracts: _Contracts, cutoff: date, constants: _Constants) -> _Plan:
    """
    Choose the single contracts, the columns and the kept-back events of a model with a given cutoff.

    A contract teaches the model when its own stated deadline plus the settle
    days falls before the cutoff, it had settled before the cutoff's first
    moment (00:00 UTC) and it has a quoted hour. It has none from the cutoff
    on, so no contract the month is tested on teaches the month's model. The
    hourly columns are always kept; an event type, a decider or a label is kept
    when the contracts carry it on at least min_onehot_events groups. The
    newest groups are kept back as _plan's are, by their contracts' own
    deadlines.

    Args:
        contracts (_Contracts): The single contracts' facts.
        cutoff (date): The first day the model may know nothing of.
        constants (_Constants): The run's constants.

    Returns:
        _Plan: The plan, of contracts.
    """
    known = np.flatnonzero((contracts.deadline + constants.settle_days < cutoff.toordinal())
                           & (contracts.settled_ts < _utc_ts(cutoff))
                           & (contracts.quoted_hours > 0))
    groups = contracts.group[known]
    hourly = len(pair_features.CONTRACT_COLUMNS)
    carried = contracts.marks[known] == 1
    keep = [*range(hourly),
            *(hourly + place for place in range(carried.shape[1])
              if len(np.unique(groups[carried[:, place]])) >= constants.min_onehot_events)]
    return _Plan(cutoff=cutoff, pairs=known, dropped={}, events=len(np.unique(groups)),
                 column_index=np.array(keep, dtype=np.int64),
                 columns=tuple(contracts.columns[place] for place in keep),
                 **_kept_back(groups, contracts.deadline[known], contracts.groups, constants,
                              "single contracts"))


def _passes_gate(plan: _Plan, constants: _Constants) -> bool:
    """
    Whether a model would learn from enough pairs on enough event groups to be tested.

    Args:
        plan (_Plan): The model's plan.
        constants (_Constants): The run's constants.

    Returns:
        bool: True with at least min_pairs pairs on at least min_events groups.
    """
    return len(plan.pairs) >= constants.min_pairs and plan.events >= constants.min_events


def _tested_months(db: _Database, constants: _Constants) -> tuple[list[date], str | None]:
    """
    List the tested months: the first whose model passes the gate, and every month after it.

    Months run from the month of the database's first hourly row to the
    month of its last day of data.

    Args:
        db (_Database): The database's facts.
        constants (_Constants): The run's constants.

    Returns:
        tuple[list[date], str | None]: The tested months' first days, and,
            when there are none, why in plain words (None otherwise).
    """
    last = db.data_through.replace(day=1)
    if len(db.first_ts):
        month = datetime.fromtimestamp(int(db.first_ts.min()), UTC).date().replace(day=1)
    else:
        month = last
    best = (0, 0, month)
    while month <= last:
        plan = _plan(db, month, constants)
        if _passes_gate(plan, constants):
            tested = [month]
            while tested[-1] < last:
                tested.append(_next_month(tested[-1]))
            return tested, None
        if (plan.events, len(plan.pairs)) > best[:2]:
            best = (plan.events, len(plan.pairs), month)
        month = _next_month(month)
    events, pairs, at = best
    return [], (f"no month had enough pairs to learn from: a model is tested from the first "
                f"month whose pairs settled before it began number at least "
                f"{constants.min_pairs} on at least {constants.min_events} event groups, and "
                f"the most any month had was {pairs} pairs on {events} groups "
                f"({_month_text(at)})")


# ── The training rows ─────────────────────────────────────────────────────────

@dataclass
class _TrainingSet:
    """
    The hourly rows a model learns from, and which of them calibrate it or can pick its settings.

    A row is one pair in an hour it could be bought, or, for a single-contract
    model (unit), one contract in an hour it was quoted. Below, "pair" then
    means that contract, "paid" that it settled YES and "buyable" quoted.

    Attributes:
        plan (_Plan): The plan the rows follow.
        inputs (np.ndarray): float32, one row per training row, in
            plan.columns' order.
        paid (np.ndarray): int8: what each row's pair paid.
        pair (np.ndarray): int64: each row's pair.
        held (np.ndarray): bool: rows of a group kept back for calibration.
        rate (float): The share of buyable hours kept: with every row
            counting the same, the one rate each row's draw is below;
            otherwise the rows kept over the buyable hours.
        calibrated (bool): Whether the model is calibrated: on the held rows,
            or on every row when there are folds.
        why_uncalibrated (str | None): Why not, in plain words; None when it is.
        digest (str): SHA-256 hex of the column list, the rows' values and
            outcomes and the held flags, in row order.
        weights (np.ndarray | None): float64: how much each row counts,
            averaging 1 over the rows learned from and 1 over the rows kept
            back; None when every row counts the same ("hour").
        multiplier (float | None): What a row's raw weight is multiplied by
            to give its chance of being kept (_keep_multiplier); None with
            "hour", and infinite when that keeps every row. With
            "pair_capped" it decides only the rows kept back to calibrate.
        leaf_size (int | None): The random forest's smallest leaf for this
            model, with "pair_leaf" only.
        events (np.ndarray | None): int64: each row's event group. No event
            may be on both sides of a split.
        votes (np.ndarray | None): float64: how much each row counts when
            each pair has about one vote: 1 / its pair's planned hours / the
            chance the row had of being kept. The last step, the scores of
            reshaped inputs, the check that stops the neural network and the
            scores that settings are picked by read these whatever the rows'
            own weights are. Neither they nor the events are in the digest, so
            the keys that need them add them (_model_key): the neural
            network's always, the others' when a change to training is on.
        month_k (MonthlyK | None): The k of all the plan's pairs; None unless
            the model starts from the price. A single contract's price needs
            no k, so this and the two below hold None for contracts.
        folds (np.ndarray | None): int64: the part each row's event is dealt
            into, when every event calibrates the model; None otherwise, and
            held then says which rows do. With parts, no row is held.
        fold_k (tuple): By part, the k of the pairs outside it; None for each
            unless the model starts from the price. Empty without parts.
        validation (np.ndarray | None): bool: rows of the plan's
            validation_groups, held back to pick the model's settings on. The
            model itself learns from them too. None when no row is held back
            for that.
        validation_k (MonthlyK | None): The k of the pairs outside those
            groups; None when validation is.
        why_untuned (str | None): Why no row is held back to pick settings
            on, in plain words; None when some are.
        unit (str): What a row is about: "pair", or _CONTRACT_UNIT.
    """
    plan: _Plan
    inputs: np.ndarray
    paid: np.ndarray
    pair: np.ndarray
    held: np.ndarray
    rate: float
    calibrated: bool
    why_uncalibrated: str | None
    digest: str
    weights: np.ndarray | None = None
    multiplier: float | None = None
    leaf_size: int | None = None
    events: np.ndarray | None = None
    votes: np.ndarray | None = None
    month_k: MonthlyK | None = None
    folds: np.ndarray | None = None
    fold_k: tuple[MonthlyK | None, ...] = ()
    validation: np.ndarray | None = None
    validation_k: MonthlyK | None = None
    why_untuned: str | None = None
    unit: str = "pair"


class _Untrainable(Exception):
    """A model's training rows cannot be fitted (no rows, or one outcome only)."""


def _planned_hours(db: _Database | _Contracts, constants: _Constants) -> np.ndarray:
    """
    Give each pair, or contract, the hours it was planned to be open, as known on its first day.

    From the pair's first hourly row to the end of contract A's stated
    deadline (a contract's first quoted hour to the end of its own), and never
    fewer than weight_min_life_hours. Never the hours it
    really lasted: a market closes early when its event happens, and before
    contract A's deadline that means the pair paid, so the real length would
    give the result away.

    Args:
        db (_Database | _Contracts): The facts of the pairs or of the contracts.
        constants (_Constants): The run's constants.

    Returns:
        np.ndarray: float64, one number of hours per pair or contract.
    """
    deadlines = db.deadline if isinstance(db, _Contracts) else db.deadline_a
    # The one rule for the moment a stated deadline ends
    ends = np.array([pair_features.deadline_end_ts(date.fromordinal(int(day)))
                     for day in deadlines], dtype=np.int64)
    return np.maximum((ends - db.first_ts) / _HOUR, float(constants.weight_min_life_hours))


def _row_weights(db: _Database, pair: np.ndarray, ts: np.ndarray, constants: _Constants
                 ) -> np.ndarray:
    """
    Work out how much each buyable hour counts, before any row is chosen.

    Every choice but "hour" starts from one vote per pair spread over its
    planned life: 1 / the pair's planned hours (_planned_hours).
    "pair_event_root" and "pair_event" then share an event's say between its
    pairs, dividing by the square root of, or by, how many of the event
    group's pairs in this list could be bought at that hour.
    "pair_capped" and "pair_leaf" use the plain vote: they differ in which
    rows are kept and in the random forest's leaf (_choose_rows).

    A weight reads nothing that was not known at its hour: a pair's later
    rows and its result change none of its earlier weights.

    Args:
        db (_Database): The database's facts.
        pair (np.ndarray): int64: each hour's pair. Pass every buyable hour
            of every training pair, since two choices count pairs by the hour.
        ts (np.ndarray): int64: the hours, in Unix seconds.
        constants (_Constants): The run's constants (row_weights and
            weight_min_life_hours).

    Returns:
        np.ndarray: float64, one weight above 0 per hour (all 1 for "hour").
    """
    if constants.row_weights == _EVERY_ROW_ALIKE:
        return np.ones(len(pair), dtype=np.float64)
    weights = 1.0 / _planned_hours(db, constants)[pair]
    if constants.row_weights in ("pair_event_root", "pair_event") and len(pair):
        # One number for each (event group, hour), so equal ones can be counted
        group = db.group[pair]
        hour = (ts - ts.min()) // _HOUR
        _, place, count = np.unique(group * (int(hour.max()) + 1) + hour, return_inverse=True,
                                    return_counts=True)
        sharing = count[place].astype(np.float64)
        weights /= np.sqrt(sharing) if constants.row_weights == "pair_event_root" else sharing
    return weights


def monthly_k(planned_hours: np.ndarray, hours: np.ndarray, gap_sums: np.ndarray,
              lost: np.ndarray) -> MonthlyK:
    """
    Measure the single k a set of pairs gives: how much of the price gap was a real chance to lose.

    The gap between the two contracts' prices is the market's chance that a
    pair loses. k is the weighted share of the pairs' hours whose pair lost,
    over the weighted average gap in those hours, held between 0 and 1. Each
    hour counts 1 / its pair's planned hours, so each pair has about one vote.
    Never weight by the hours a pair really lasted: a market closes early when
    its event happens, which would give the result away.

    When no pair lost, or the average gap is not above 0, the pairs cannot
    give a k. It is then 1, which is Kalshi's own price: a k of 0 would call
    every pair a near-certain win.

    This is the one definition of the monthly k. Training stores one for each
    tested month and one for the final models, each measured on every hour of
    its training pairs before any row is left out.

    Args:
        planned_hours (np.ndarray): One per pair: its planned hours
            (_planned_hours), above 0.
        hours (np.ndarray): One per pair: its buyable hours that have a gap.
        gap_sums (np.ndarray): One per pair: those hours' gaps added up, in
            dollars.
        lost (np.ndarray): One per pair: True when it lost (paid $0).

    Returns:
        MonthlyK: The k, and what it was worked out from.
    """
    hours = np.asarray(hours, dtype=np.float64)
    votes = 1.0 / np.asarray(planned_hours, dtype=np.float64)
    pairs, total = int((hours > 0).sum()), float((votes * hours).sum())
    if not total > 0.0:
        return MonthlyK(1.0, None, None, 0, 0, "no training pair has an hour with a gap")
    share_lost = float((votes * hours)[np.asarray(lost, dtype=bool)].sum()) / total
    mean_gap = float((votes * np.asarray(gap_sums, dtype=np.float64)).sum()) / total
    why, k = None, 1.0
    if not mean_gap > 0.0:
        why = "the training pairs' average gap is not above 0"
    elif not share_lost > 0.0:
        why = "no training pair lost"
    else:
        k = min(1.0, share_lost / mean_gap)
    return MonthlyK(k, mean_gap, share_lost, pairs, int(hours.sum()), why)


def _gap_totals(conn: sqlite3.Connection, db: _Database, index: int, cutoff_ts: int,
                totals: dict[int, tuple[int, float]]) -> tuple[int, float]:
    """
    Count one pair's buyable hours that have a gap, and add those gaps up.

    The gap is the hour's gate_mid_spread, the one the backtest's own size
    rule reads. A pair's totals are read once in a run: every month that
    learns from a pair does so after its last hour.

    Args:
        conn (sqlite3.Connection): The pair database, read-only.
        db (_Database): The database's facts.
        index (int): The pair.
        cutoff_ts (int): Read hours strictly before this (Unix seconds).
        totals (dict): Pair -> its totals, read and added to.

    Returns:
        tuple[int, float]: (how many hours, their gaps' sum in dollars).
    """
    whole = int(db.last_ts[index]) < cutoff_ts
    if whole and index in totals:
        return totals[index]
    gaps = np.array([row[0] for row in conn.execute(
        f"SELECT {_quoted(_GAP_COLUMN)} FROM snapshots WHERE pair_id = ? "
        f"AND {_quoted(_BUYABLE_COLUMN)} = 1 AND {_quoted(_GAP_COLUMN)} IS NOT NULL AND ts < ? "
        "ORDER BY ts", (int(db.pair_id[index]), int(cutoff_ts)))], dtype=np.float64)
    found = (len(gaps), float(gaps.sum()))
    if whole:
        totals[index] = found
    return found


def _plan_k(conn: sqlite3.Connection, db: _Database, pairs: np.ndarray, cutoff: date,
            constants: _Constants, totals: dict[int, tuple[int, float]]) -> MonthlyK:
    """
    Measure the monthly k on some of a plan's training pairs (monthly_k).

    Args:
        conn (sqlite3.Connection): The pair database, read-only.
        db (_Database): The database's facts.
        pairs (np.ndarray): int64: the pairs, all known before the cutoff.
            A month's own k is measured on every one of its training pairs.
        cutoff (date): The first day the model knows nothing of.
        constants (_Constants): The run's constants (weight_min_life_hours).
        totals (dict): The run's kept hour totals (_gap_totals).

    Returns:
        MonthlyK: Their k.
    """
    cutoff_ts = _utc_ts(cutoff)
    found = [_gap_totals(conn, db, int(index), cutoff_ts, totals) for index in pairs]
    return monthly_k(_planned_hours(db, constants)[pairs],
                     np.array([hours for hours, _ in found], dtype=np.float64),
                     np.array([gaps for _, gaps in found], dtype=np.float64),
                     db.paid[pairs] == 0)


def _keep_multiplier(weights: np.ndarray, max_rows: int) -> float:
    """
    Find the number c that makes min(1, c x weight) add up to the most rows a model may read.

    Each row is then kept with a chance of min(1, c x its weight), so rows
    that count more are kept more often. Found by halving a range until it
    cannot be halved further, so the same weights always give the same c.

    Args:
        weights (np.ndarray): float64: every hour's raw weight, above 0.
        max_rows (int): The most rows to expect, at least 1.

    Returns:
        float: c; infinity when there are no more hours than max_rows, so
            every row is kept.
    """
    if len(weights) <= max_rows:
        return math.inf
    low, high = 0.0, 1.0 / float(weights.min())
    while True:
        middle = (low + high) / 2.0
        if not low < middle < high:
            return low
        if float(np.minimum(1.0, middle * weights).sum()) > max_rows:
            high = middle
        else:
            low = middle


def _leaf_size(constants: _Constants, votes_rows: int, capped_rows: int) -> int:
    """
    The random forest's smallest leaf for "pair_leaf", in rows.

    The usual smallest leaf times how many times more rows "pair_planned"
    learns from than "pair_capped" does. A leaf then holds about as many
    different pairs as it would with the capped rows, without dropping any.

    Args:
        constants (_Constants): The run's constants (the forest's
            min_samples_leaf).
        votes_rows (int): The rows pair_planned learns from this month.
        capped_rows (int): The rows pair_capped learns from; 0 counts as 1.

    Returns:
        int: The leaf size, at least 1.
    """
    usual = constants.params["random_forest"]["min_samples_leaf"]
    return max(1, round(usual * votes_rows / max(1, capped_rows)))


@dataclass
class _RowChoice:
    """
    Which buyable hours a model learns from, and how much each counts.

    Attributes:
        kept (dict[int, np.ndarray]): Pair -> bool, one per buyable hour of
            the pair before the cutoff, oldest first: True for a row kept.
        weights (np.ndarray): float64: each kept row's weight, pair by pair
            and oldest first, before it is scaled to average 1.
        multiplier (float): _keep_multiplier's number for the month, which
            "pair_capped" uses only for the rows kept back to calibrate.
        leaf_size (int | None): The random forest's smallest leaf, with
            "pair_leaf" only.
        votes (np.ndarray): float64: each kept row's 1 / its pair's planned
            hours / its chance of being kept (_TrainingSet.votes).
    """
    kept: dict[int, np.ndarray]
    weights: np.ndarray
    multiplier: float
    leaf_size: int | None
    votes: np.ndarray


def _draws_of(db: _Database, index: int, ts: np.ndarray,
              draws: dict[int, tuple[np.ndarray, np.ndarray]] | None) -> np.ndarray:
    """
    Give one pair's rows their draws, worked out once in a run.

    Args:
        db (_Database): The database's facts.
        index (int): The pair.
        ts (np.ndarray): int64: its rows' hours.
        draws (dict | None): Pair -> (its rows' hours, their draws), read and
            added to; None keeps nothing.

    Returns:
        np.ndarray: float64, one draw per row (row_draw).
    """
    held = None if draws is None else draws.get(index)
    if held is not None and np.array_equal(held[0], ts):
        return held[1]
    row_draws = _row_draws(db.ticker_a[index], db.ticker_b[index], ts)
    if draws is not None:
        draws[index] = (ts, row_draws)
    return row_draws


def _choose_rows(conn: sqlite3.Connection, db: _Database, plan: _Plan, constants: _Constants,
                 draws: dict[int, tuple[np.ndarray, np.ndarray]] | None) -> _RowChoice:
    """
    Choose a model's training rows when rows do not all count the same.

    Each buyable hour of the plan's pairs gets a raw weight (_row_weights)
    and a chance of being kept, min(1, c x its weight), where c makes the
    chances add up to max_rows (_keep_multiplier). It is kept when its draw
    is below its chance, and its weight is then divided by that chance, so a
    pair's expected total is the same whether or not rows were left out.

    "pair_capped" changes the rows the model learns from, never those kept
    back to calibrate it: each is kept with a chance of min(1, pair_row_cap
    / the pair's planned hours) and counts as 1. "pair_leaf" keeps
    pair_planned's rows and weights and works out a larger leaf from how many
    rows each of the two would learn from.

    Args:
        conn (sqlite3.Connection): The pair database, read-only.
        db (_Database): The database's facts.
        plan (_Plan): The plan (its pairs, cutoff and kept-back groups).
        constants (_Constants): The run's constants; row_weights is not "hour".
        draws (dict | None): The run's kept draws (_draws_of).

    Returns:
        _RowChoice: The rows and their weights.
    """
    cutoff_ts = _utc_ts(plan.cutoff)
    hours = [_pair_hours(conn, int(db.pair_id[index]), cutoff_ts) for index in plan.pairs]
    counts = [len(ts) for ts in hours]
    if not sum(counts):
        return _RowChoice(kept={}, weights=np.zeros(0), multiplier=math.inf, leaf_size=None,
                          votes=np.zeros(0))
    pair = np.repeat(plan.pairs, counts)
    row_draws = np.concatenate([_draws_of(db, int(index), ts, draws)
                                for index, ts in zip(plan.pairs, hours, strict=True)])
    weights = _row_weights(db, pair, np.concatenate(hours), constants)
    multiplier = _keep_multiplier(weights, constants.max_rows)
    chance = np.ones(len(pair)) if math.isinf(multiplier) else np.minimum(1.0,
                                                                          multiplier * weights)
    leaf_size = None
    if constants.row_weights in ("pair_capped", "pair_leaf"):
        learned = ~plan.held_groups[db.group[pair]]
        # weights is 1 / the pair's planned hours for both of these choices
        capped = np.minimum(1.0, constants.pair_row_cap * weights)
        if constants.row_weights == "pair_leaf":
            leaf_size = _leaf_size(constants, int((learned & (row_draws < chance)).sum()),
                                   int((learned & (row_draws < capped)).sum()))
        else:
            chance = np.where(learned, capped, chance)
            # Divided by its chance below, so each row learned from counts as 1
            weights = np.where(learned, capped, weights)
    kept = row_draws < chance
    ends = np.cumsum(counts)
    return _RowChoice(
        kept={int(index): kept[end - count:end]
              for index, count, end in zip(plan.pairs, counts, ends, strict=True)},
        weights=(weights / chance)[kept], multiplier=multiplier, leaf_size=leaf_size,
        votes=(1.0 / _planned_hours(db, constants)[pair] / chance)[kept])


def _deal_events(group: np.ndarray, deadline: np.ndarray, names: Sequence[str], parts: int
                 ) -> np.ndarray:
    """
    Deal event groups into parts, so each part spans the whole of their time.

    The groups are put in order of their newest deadline, then by name, and
    dealt out in turn: 1, 2, 3, 4, 5, 1, 2 and so on. A group is never split
    between two parts.

    Args:
        group (np.ndarray): int64: each unit's group (_newest_groups says what
            a unit is).
        deadline (np.ndarray): int64: each unit's stated deadline, as a day
            number (date.toordinal).
        names (Sequence[str]): Every group's name, by its number.
        parts (int): How many parts, at least 2.

    Returns:
        np.ndarray: int64 by group: its part, from 0; -1 for a group with no
            unit.
    """
    order = sorted(np.unique(group).tolist(),
                   key=lambda g: (int(deadline[group == g].max()), names[g]))
    dealt = np.full(len(names), -1, dtype=np.int64)
    dealt[order] = np.arange(len(order)) % parts
    return dealt


def _why_not_outside(part: int, folds: np.ndarray, paid: np.ndarray) -> str | None:
    """
    Say why no model can learn from the hours outside one part of a plan's events.

    Args:
        part (int): The part, from 0 (_deal_events).
        folds (np.ndarray): int64: each row's part.
        paid (np.ndarray): int8: each row's result.

    Returns:
        str | None: That those hours hold one outcome only; None when they hold both.
    """
    others = paid[folds != part]
    if len(others) and others.min() != others.max():
        return None
    return f"the hours outside part {part + 1} of its events hold one outcome only"


def _why_not_kept_back(plan: _Plan, held: np.ndarray, paid: np.ndarray, hour: str) -> str | None:
    """
    Say why the event groups a plan keeps back cannot calibrate its model.

    Args:
        plan (_Plan): The plan.
        held (np.ndarray): bool: the training rows of those groups.
        paid (np.ndarray): int8: each row's result.
        hour (str): What a row's hour is, to follow "have no": "hour in which
            a pair could be bought" or "quoted hour in the sample".

    Returns:
        str | None: Why, in plain words that call the model "it"; None when
            they can.
    """
    if plan.why_uncalibrated is not None:
        return plan.why_uncalibrated
    if not held.any():
        return f"the groups kept back to calibrate it have no {hour}"
    if held.all():
        return f"the groups it would learn from have no {hour}"
    if paid[held].min() == paid[held].max():
        return "the hours kept back to calibrate it hold one outcome only"
    if paid[~held].min() == paid[~held].max():
        return "the hours it would learn from hold one outcome only"
    return None


def _calibrated_rows(conn: sqlite3.Connection, db: _Database, plan: _Plan,
                     constants: _Constants,
                     draws: dict[int, tuple[np.ndarray, np.ndarray]] | None,
                     totals: dict[int, tuple[int, float]] | None) -> _TrainingSet:
    """
    Read a plan's training rows, and settle which events calibrate its model.

    With config.MODEL_CALIBRATION at "newest_events" those are the groups the
    plan keeps back. At "all_events" none is kept back: the groups are dealt
    into parts (_deal_events), each to be forecast by a model that learns
    from the others. That needs as many groups as keeping some back does,
    both outcomes among the hours outside each part and, for a model that
    starts from the price, a price gap there. Failing any, the month does as
    "newest_events" and the log says why.

    Args:
        conn (sqlite3.Connection): The pair database, read-only.
        db (_Database): The database's facts.
        plan (_Plan): The plan.
        constants (_Constants): The run's constants.
        draws (dict | None): The run's kept draws (_plan_rows).
        totals (dict | None): The run's kept hour totals (_plan_rows).

    Returns:
        _TrainingSet: The rows.

    Raises:
        _Untrainable: As _plan_rows.
    """
    if constants.calibration != _ALL_EVENTS:
        return _plan_rows(conn, db, plan, constants, draws, totals)
    why = plan.why_uncalibrated
    if why is None:
        none_held = replace(plan, held_groups=np.zeros_like(plan.held_groups),
                            calibration_events=plan.events)
        training = _plan_rows(conn, db, replace(none_held, why_uncalibrated="not settled yet"),
                              constants, draws, totals)
        # By the pairs' later deadlines, the day each one's result is fixed by
        dealt = _deal_events(db.group[plan.pairs], db.deadline_b[plan.pairs], db.groups,
                             constants.calibration_folds)
        folds, fold_k = dealt[training.events], []
        for part in range(constants.calibration_folds):
            why = _why_not_outside(part, folds, training.paid)
            if why is not None:
                break
            # The k is measured again without the part, on every hour of the other pairs
            fold_k.append(_plan_k(conn, db, plan.pairs[dealt[db.group[plan.pairs]] != part],
                                  plan.cutoff, constants, {} if totals is None else totals)
                          if constants.price_start else None)
            if constants.price_start and fold_k[-1].mean_gap is None:
                why = f"no pair outside part {part + 1} of its events has a price gap"
                break
        else:
            return replace(training, plan=none_held, calibrated=True, why_uncalibrated=None,
                           folds=folds, fold_k=tuple(fold_k))
    logger.info("Model training: the model that knows nothing from %s on is not calibrated on "
                "every event (%s), so it does as with only its newest events", plan.cutoff, why)
    return _plan_rows(conn, db, plan, constants, draws, totals)


def _why_untuned(training: _TrainingSet, constants: _Constants) -> str | None:
    """
    Say why a model's settings cannot be picked on the events its plan holds back for that.

    A pick fits each choice of settings on the hours outside those events. It
    then deals the events into tuning_folds parts, and scores the choice on
    each part with a last step fitted on the others.

    Args:
        training (_TrainingSet): The model's training rows, once it is settled
            which events calibrate it.
        constants (_Constants): The run's constants.

    Returns:
        str | None: Why not, in plain words that call the model "it"; None
            when nothing in the rows or the constants stands in the way.
    """
    if not constants.price_start:
        # Without the price, a last step fitted on so few events can give extreme
        # forecasts, and how far a choice moves from the price cannot be measured
        return "it does not start from Kalshi's price, which picking settings needs"
    if constants.sized_to_events:
        # That switch puts its own settings back in every copy of the constants
        # (_Constants), so any other choice would be undone
        return "it is sized to events, which fixes its settings"
    if training.plan.why_untuned is not None:
        return training.plan.why_untuned
    told = training.plan.validation_groups[training.events]
    others, scored = training.paid[~told], training.paid[told]
    if not len(others) or others.min() == others.max():
        return "the hours outside the events held back to pick settings on hold one outcome only"
    events = len(np.unique(training.events[told]))
    if events < constants.tuning_folds:
        return (f"the events held back to pick settings on include only {events} with training "
                f"hours, and {constants.tuning_folds} are needed")
    if scored.min() == scored.max():
        # No last step can be fitted on one outcome, so every choice would give the price
        return "the hours held back to pick settings on hold one outcome only"
    if not training.calibrated:
        # With no event to fit its last step on, every forecast is the price itself
        return "no event calibrates it, so any settings would give the price it starts from"
    if training.folds is None:
        # Only its newest events can fit its last step, and a pick would use the same ones
        return ("not every event calibrates it, and its newest ones cannot both calibrate it and "
                "pick its settings")
    return None


def _training_set(conn: sqlite3.Connection, db: _Database, plan: _Plan,
                  constants: _Constants,
                  draws: dict[int, tuple[np.ndarray, np.ndarray]] | None = None,
                  totals: dict[int, tuple[int, float]] | None = None) -> _TrainingSet:
    """
    Read a plan's training rows, and settle what its events are for.

    _calibrated_rows settles which of them calibrate the model. The rows of
    the plan's validation_groups are then marked, so that a choice of settings
    can be fitted on the other rows and scored on these. With them goes the k
    of the pairs outside those groups, for the price such a fit starts from:
    the month's own k is measured on the marked events' results too. The marks
    change nothing the model learns from or is calibrated on.

    No row is marked when a pick would not work (_why_untuned), or when no
    pair outside those groups has a price gap to start from. why_untuned then
    says why.

    Args:
        conn (sqlite3.Connection): The pair database, read-only.
        db (_Database): The database's facts.
        plan (_Plan): The plan.
        constants (_Constants): The run's constants.
        draws (dict | None): The run's kept draws (_plan_rows).
        totals (dict | None): The run's kept hour totals (_plan_rows).

    Returns:
        _TrainingSet: The rows.

    Raises:
        _Untrainable: As _plan_rows.
    """
    training = _calibrated_rows(conn, db, plan, constants, draws, totals)
    why = _why_untuned(training, constants)
    if why is None:
        outside = ~plan.validation_groups[db.group[plan.pairs]]
        k = _plan_k(conn, db, plan.pairs[outside], plan.cutoff, constants,
                    {} if totals is None else totals)
        if k.mean_gap is not None:
            return replace(training, validation=plan.validation_groups[training.events],
                           validation_k=k)
        why = "no pair outside the events held back to pick settings on has a price gap"
    return replace(training, why_untuned=why)


def _rows_digest(columns: Sequence[str], inputs: np.ndarray, paid: np.ndarray, held: np.ndarray
                 ) -> str:
    """
    Fingerprint the rows a model learns from, for its key (_TrainingSet.digest).

    Args:
        columns (Sequence[str]): The input columns, in order.
        inputs (np.ndarray): float32: the rows' inputs.
        paid (np.ndarray): int8: their results.
        held (np.ndarray): bool: the rows kept back to calibrate the model.

    Returns:
        str: SHA-256 hex.
    """
    digest = hashlib.sha256()
    digest.update(json.dumps(list(columns)).encode())
    digest.update(inputs.tobytes())
    digest.update(paid.tobytes())
    digest.update(held.tobytes())
    return digest.hexdigest()


def _plan_rows(conn: sqlite3.Connection, db: _Database, plan: _Plan, constants: _Constants,
               draws: dict[int, tuple[np.ndarray, np.ndarray]] | None = None,
               totals: dict[int, tuple[int, float]] | None = None) -> _TrainingSet:
    """
    Read a plan's training rows: a sample of its pairs' buyable hours.

    When every row counts the same ("hour"), the rate is min(1, max_rows /
    the training pairs' buyable hours), a row is kept when its row_draw is
    below it, and the rows carry no weights. With any other choice
    _choose_rows picks the rows and their weights, which are then scaled to
    average 1 over the rows learned from and, separately, over those kept
    back to calibrate the model. Rows are read pair by pair, in ticker order
    and then by hour, never past the cutoff.

    Args:
        conn (sqlite3.Connection): The pair database, read-only.
        db (_Database): The database's facts.
        plan (_Plan): The plan.
        constants (_Constants): The run's constants.
        draws (dict | None): Pair -> (its rows' hours, their draws), kept
            across a run's months so each row's draw is worked out once;
            None keeps nothing.
        totals (dict | None): The run's kept hour totals (_gap_totals), read
            when the model starts from the price; None keeps nothing.

    Returns:
        _TrainingSet: The rows.

    Raises:
        _Untrainable: If no row is kept, every row kept has one outcome, or
            the model starts from the price and no pair has a price gap.
    """
    qualifying = int(db.buyable_rows[plan.pairs].sum())
    rate = min(1.0, constants.max_rows / qualifying) if qualifying else 1.0
    cutoff_ts = _utc_ts(plan.cutoff)
    choice = None
    if constants.row_weights != _EVERY_ROW_ALIKE:
        choice = _choose_rows(conn, db, plan, constants, draws)
    parts, paid, pairs = [], [], []
    for index in plan.pairs:
        ts, snapshots = _pair_rows(conn, int(db.pair_id[index]), end_ts=cutoff_ts)
        if len(ts) == 0:
            continue
        if choice is None:
            kept = _draws_of(db, int(index), ts, draws) < rate
        else:
            kept = choice.kept[int(index)]
        if not kept.any():
            continue
        rows = np.full(int(kept.sum()), index, dtype=np.int64)
        parts.append(_inputs(db, rows, snapshots[kept])[:, plan.column_index])
        paid.append(np.full(len(rows), db.paid[index], dtype=np.int8))
        pairs.append(rows)
    if not parts:
        raise _Untrainable("its pairs had no hour in which they could be bought")
    inputs = np.ascontiguousarray(np.concatenate(parts))
    del parts
    outcome = np.concatenate(paid)
    pair = np.concatenate(pairs)
    if outcome.min() == outcome.max():
        raise _Untrainable(f"every one of its {len(outcome)} training rows is of a pair that "
                           f"{'paid' if outcome[0] else 'lost'}")
    held = plan.held_groups[db.group[pair]]
    why = _why_not_kept_back(plan, held, outcome, "hour in which a pair could be bought")
    calibrated = why is None
    if not calibrated:
        held = np.zeros(len(pair), dtype=bool)
        if choice is not None and plan.why_uncalibrated is None:
            # Which rows are kept, and the leaf size, can depend on the groups
            # kept back, so choose again now that none is
            return _plan_rows(conn, db, replace(
                plan, held_groups=np.zeros_like(plan.held_groups), calibration_events=0,
                why_uncalibrated=why), constants, draws, totals)
    month_k = None
    if constants.price_start:
        month_k = _plan_k(conn, db, plan.pairs, plan.cutoff, constants,
                          {} if totals is None else totals)
        if month_k.mean_gap is None:
            raise _Untrainable("none of its pairs has an hour with a price gap to start from")
    weights = None
    if choice is not None:
        weights = choice.weights.copy()
        rate = len(pair) / qualifying
        for part in (held, ~held):
            if part.any():
                weights[part] /= weights[part].mean()
    return _TrainingSet(plan=plan, inputs=inputs, paid=outcome, pair=pair, held=held, rate=rate,
                        calibrated=calibrated, why_uncalibrated=why,
                        digest=_rows_digest(plan.columns, inputs, outcome, held), weights=weights,
                        multiplier=None if choice is None else choice.multiplier,
                        leaf_size=None if choice is None else choice.leaf_size,
                        events=db.group[pair], month_k=month_k,
                        votes=(1.0 / _planned_hours(db, constants)[pair] / rate if choice is None
                               else choice.votes))


def _contract_training_set(conn: sqlite3.Connection, contracts: _Contracts, plan: _Plan,
                           constants: _Constants) -> _TrainingSet:
    """
    Read a contract plan's training rows, and settle what its events are for.

    The rows are a sample of the contracts' quoted hours. The rate is min(1,
    max_rows / those hours), and an hour is read when the draw the pair
    database keeps beside it (pair_features.contract_draw) is below it. Rows
    are read contract by contract and then by hour. Each counts the same, and
    each contract has about one vote.

    Which events calibrate the model, and which its settings are picked on, is
    settled as for a pair model (_calibrated_rows, _training_set), but with no
    k anywhere: a contract's own price needs none.

    Args:
        conn (sqlite3.Connection): The pair database, read-only.
        contracts (_Contracts): The single contracts' facts.
        plan (_Plan): The plan, of contracts (_contract_plan).
        constants (_Constants): The run's constants.

    Returns:
        _TrainingSet: The rows, their unit _CONTRACT_UNIT.

    Raises:
        _Untrainable: If the plan has too few contracts or event groups for a
            model, no row is kept, or every row kept has one outcome.
    """
    if len(plan.pairs) < constants.min_contracts or plan.events < constants.min_events:
        raise _Untrainable(
            f"its {len(plan.pairs)} single contracts on {plan.events} event groups are fewer than "
            f"the {constants.min_contracts} on {constants.min_events} a model needs")
    rate = min(1.0, constants.max_rows / int(contracts.quoted_hours[plan.pairs].sum()))
    columns = ", ".join(f"h.{_quoted(name)}" for name in pair_features.CONTRACT_COLUMNS)
    # Every draw is in one index, beside its hour's key. Reading that first finds the hours to
    # read; the table holds every quoted hour of every contract, millions of rows
    found = conn.execute(
        f"""SELECT h.contract_id, {columns}
FROM contract_hours AS d INDEXED BY contract_hours_draw
CROSS JOIN contract_hours AS h ON h.contract_id = d.contract_id AND h.ts = d.ts
WHERE d.draw < ? AND d.contract_id IN (SELECT value FROM json_each(?))
ORDER BY h.contract_id, h.ts""",
        (rate, json.dumps(contracts.contract_id[plan.pairs].tolist())))
    # Straight into one array, an empty value as NaN
    rows = np.fromiter(found, dtype=np.dtype(
        (np.float64, 1 + len(pair_features.CONTRACT_COLUMNS))))
    if len(rows) == 0:
        raise _Untrainable("none of its contracts' hours is in the sample it would learn from")
    place = np.searchsorted(contracts.contract_id, rows[:, 0].astype(np.int64))
    inputs = np.ascontiguousarray(np.concatenate(
        [rows[:, 1:].astype(np.float32), contracts.marks[place]], axis=1)[:, plan.column_index])
    del rows
    paid, events = contracts.settled_yes[place], contracts.group[place]
    if paid.min() == paid.max():
        raise _Untrainable(f"every one of its {len(paid)} training rows is of a contract that "
                           f"settled {'YES' if paid[0] else 'NO'}")
    held, folds, why = np.zeros(len(paid), dtype=bool), None, plan.why_uncalibrated
    if constants.calibration == _ALL_EVENTS:
        if why is None:
            # By the contracts' own deadlines, the day each one's result is fixed by
            folds = _deal_events(contracts.group[plan.pairs], contracts.deadline[plan.pairs],
                                 contracts.groups, constants.calibration_folds)[events]
            why = next(filter(None, (_why_not_outside(part, folds, paid)
                                     for part in range(constants.calibration_folds))), None)
        if why is None:
            plan = replace(plan, held_groups=np.zeros_like(plan.held_groups),
                           calibration_events=plan.events)
        else:
            folds = None
            logger.info("Model training: the single-contract model that knows nothing from %s on "
                        "is not calibrated on every event (%s), so it does as with only its "
                        "newest events", plan.cutoff, why)
    if folds is None:
        newest = plan.held_groups[events]
        why = _why_not_kept_back(plan, newest, paid, "quoted hour in the sample")
        if why is None:
            held = newest
    training = _TrainingSet(
        plan=plan, inputs=inputs, paid=paid, pair=place, held=held, rate=rate,
        calibrated=why is None, why_uncalibrated=why,
        digest=_rows_digest(plan.columns, inputs, paid, held), events=events,
        votes=1.0 / _planned_hours(contracts, constants)[place] / rate, folds=folds,
        fold_k=() if folds is None else (None,) * constants.calibration_folds,
        unit=_CONTRACT_UNIT)
    why = _why_untuned(training, constants)
    if why is not None:
        return replace(training, why_untuned=why)
    return replace(training, validation=plan.validation_groups[events])


def _weighting_facts(training: _TrainingSet, constants: _Constants) -> dict:
    """
    Name how a model's rows were weighted, for its key and its file.

    Args:
        training (_TrainingSet): Its training rows.
        constants (_Constants): The run's constants.

    Returns:
        dict: "choice", "min_life_hours", "pair_row_cap" and "leaf_size"
            (None unless the choice is "pair_leaf"), as plain values; empty
            when every row counted the same ("hour").
    """
    if training.weights is None:
        return {}
    return {"choice": constants.row_weights, "min_life_hours": constants.weight_min_life_hours,
            "pair_row_cap": constants.pair_row_cap, "leaf_size": training.leaf_size}


def _weighting_field(training: _TrainingSet, constants: _Constants) -> dict:
    """
    The one extra field a model file holds when its rows did not all count the same.

    Args:
        training (_TrainingSet): Its training rows.
        constants (_Constants): The run's constants.

    Returns:
        dict: {"row_weights": _weighting_facts' values}; empty with "hour",
            so such a file has no such field.
    """
    facts = _weighting_facts(training, constants)
    return {"row_weights": facts} if facts else {}


def _weighting_text(training: _TrainingSet, constants: _Constants) -> str:
    """
    Say how a model's rows were weighted, for its log line.

    Args:
        training (_TrainingSet): Its training rows.
        constants (_Constants): The run's constants.

    Returns:
        str: e.g. "row weights hour", "row weights pair_leaf (keep
            multiplier 812.5, smallest leaf 140)", or "row weights
            pair_capped (rows learned from kept with a chance of 16 /
            planned hours, rows calibrated on: keep multiplier 812.5)",
            which stops after "hours" when no row is kept back to calibrate.
    """
    text = f"row weights {constants.row_weights}"
    if training.weights is None:
        return text
    parts = ["every row kept" if math.isinf(training.multiplier)
             else f"keep multiplier {training.multiplier:.6g}"]
    if constants.row_weights == "pair_capped":
        # The cap alone decides the rows learned from; the multiplier those kept
        # back to calibrate, and none is when every event calibrates
        kept_back = training.calibrated and training.folds is None
        calibrated_on = [f"rows calibrated on: {parts[0]}"] if kept_back else []
        parts = [f"rows learned from kept with a chance of {constants.pair_row_cap} / planned "
                 "hours", *calibrated_on]
    if training.leaf_size is not None:
        parts.append(f"smallest leaf {training.leaf_size}")
    return f"{text} ({', '.join(parts)})"


def _change_facts(training: _TrainingSet, constants: _Constants) -> dict:
    """
    Name each change to training that is switched on, for a model's key and its file.

    Each name comes with a version word, changed whenever the same settings
    would give another model, and the numbers its rows' digest does not hold.
    The first three name the bounds a chance is held within before it becomes
    log-odds (model_wrappers.log_odds): the last step of the first two learns
    from log-odds, and the check that stops the neural network scores them.
    That check runs whatever the switches say, but with every one of the three
    off no key holds the bounds: changing them alone would then train no
    network again. As shipped a model starts from the price, whose entry holds
    them. The last, reshaped inputs, names the numbers its first step uses,
    the columns it makes and XGBoost's limits on them. The columns a model
    reads from the pair database need no entry: every key and file lists them.

    A single-contract model has its own version words, no k, and one entry
    more, always: the version of the rule that makes a pair's chance of its
    two contracts' chances, the bounds that chance is held within, and how
    long two contracts of one question may be open together and still be two
    events.

    Args:
        training (_TrainingSet): Its training rows.
        constants (_Constants): The run's constants.

    Returns:
        dict: Name -> plain values; empty for a pair model when every change
            is off.
    """
    facts = {}
    bounds = list(config.MODEL_PROBABILITY_BOUNDS)
    if training.unit == _CONTRACT_UNIT:
        facts["single_contract"] = {"version": _PAIR_FROM_CONTRACTS_VERSION, "bounds": bounds,
                                    "group_overlap_hours": constants.contract_overlap_hours}
        if constants.price_start:
            facts["price_start"] = {"version": _OWN_PRICE_START_VERSION,
                                    "pull": config.MODEL_LAST_STEP_PULL, "bounds": bounds}
    elif constants.price_start:
        facts["price_start"] = {"version": _PRICE_START_VERSION, "k": training.month_k.k,
                                "usual_gap": training.month_k.mean_gap,
                                "pull": config.MODEL_LAST_STEP_PULL, "bounds": bounds}
    if constants.calibration == _ALL_EVENTS:
        # 0 parts: this month's events could not be dealt out
        facts["all_events"] = {
            "version": _ALL_EVENTS_VERSION, "least_slope": config.MODEL_LEAST_SLOPE,
            "bounds": bounds, "parts": 0 if training.folds is None else constants.calibration_folds,
            "k": [None if k is None else [k.k, k.mean_gap] for k in training.fold_k]}
    if constants.sized_to_events:
        # The settings themselves are in every key; the rows' events, added to
        # it with any change, say how many a model counts
        facts["sized_to_events"] = {"version": _SIZED_VERSION, "bounds": bounds}
    if constants.reshaped_inputs:
        facts["reshaped_inputs"] = _reshape_facts(training.unit)
    return facts


def _reshape_facts(unit: str = "pair") -> dict:
    """
    Everything that decides how a model's inputs are reshaped, as plain values.

    A model's key and file hold it (_change_facts), and so does the accuracy
    test's record of what it has tried (scripts/model_accuracy_test.py).

    Args:
        unit (str): What a row of the model is about (_TrainingSet.unit).

    Returns:
        dict: The step's version word, the columns it makes, XGBoost's limits
            on them (a pair model's only) and the step's numbers.
    """
    if unit == _CONTRACT_UNIT:
        return {"version": _CONTRACT_RESHAPED_VERSION,
                "columns": list(config.MODEL_CONTRACT_RESHAPED_COLUMNS), **_reshape_numbers(unit)}
    return {"version": _RESHAPED_VERSION, "columns": list(config.MODEL_RESHAPED_COLUMNS),
            "limits": dict(config.MODEL_RESHAPED_LIMITS), **_reshape_numbers()}


def _reshape_numbers(unit: str = "pair") -> dict[str, float]:
    """
    The fixed numbers of the step that reshapes a model's inputs.

    Args:
        unit (str): What a row of the model is about (_TrainingSet.unit).

    Returns:
        dict[str, float]: The step's keyword (model_wrappers.ReshapedInputs, or
            ContractInputs for single contracts) -> its value, for each number
            that step reads.
    """
    numbers = {"least_price": config.MODEL_RESHAPE_LEAST_PRICE,
               "least_hours": config.MODEL_RESHAPE_LEAST_HOURS,
               "score_pull": config.MODEL_RESHAPE_SCORE_PULL,
               "score_parts": config.MODEL_RESHAPE_SCORE_PARTS}
    if unit == _CONTRACT_UNIT:
        # Only a pair has a steady pace to work out over its hours left
        del numbers["least_hours"]
    return numbers


def _change_field(training: _TrainingSet, constants: _Constants) -> dict:
    """
    The one extra field a model file holds when a change to training is switched on.

    Args:
        training (_TrainingSet): Its training rows.
        constants (_Constants): The run's constants.

    Returns:
        dict: {"changes": _change_facts' values}; empty when every change is off.
    """
    facts = _change_facts(training, constants)
    return {"changes": facts} if facts else {}


def _sized_text(kind: str, model: Any, training: _TrainingSet, constants: _Constants) -> str:
    """
    Say what sizing a model to its events came to, for its log line.

    Args:
        kind (str): Its kind.
        model (Any): A fitted model of _fit, or None for one that was not read.
        training (_TrainingSet): Its training rows.
        constants (_Constants): The run's constants.

    Returns:
        str: e.g. ", sized to events (the biggest event has 7% of the votes)"
            for a random forest, whose leaves must each hold 5% of them, or
            ", sized to events (learned from 340 events, 60 kept back to stop
            it, best after 900 of 1,400 steps)" for a neural network; empty
            when models are not sized to events.
    """
    if not constants.sized_to_events:
        return ""
    text = ", sized to events"
    if kind == "random_forest":
        rows = ~training.held
        _, place = np.unique(training.events[rows], return_inverse=True)
        votes = np.bincount(place, weights=training.weights[rows])
        return f"{text} (the biggest event has {votes.max() / votes.sum():.0%} of the votes)"
    if kind == "neural_network" and model is not None:
        network = _last_part(_base_model(model))
        return (f"{text} (learned from {network.learned_events_} events, {network.held_events_} "
                f"kept back to stop it, best after {network.best_step_:,} of {network.steps_:,} "
                "steps)")
    return text


def _change_text(model: Any) -> str:
    """
    Say what a model's first and last steps do, for its log line.

    Args:
        model (Any): A fitted model of _fit, or None for one that was not read.

    Returns:
        str: e.g. ", starts from the price (k 0.812, level -0.05, share 23%,
            fitted on 41 events)", ", starts from the contract's own price
            (level -0.05, share 23%, fitted on 41 events)" or ", on every
            event (level +0.10, slope 0.85, fitted on 205 events)", after ",
            reads 60 reshaped columns" for one whose inputs are reshaped;
            empty for a model with no such step.
    """
    from . import model_wrappers
    model = _single_contract_model(model)
    first = getattr(_base_model(model), "named_steps", {}).get("reshape")
    told = "" if first is None else f", reads {len(first.names)} reshaped columns"
    if not isinstance(model, model_wrappers.LastStepModel):
        return told
    fitted = f"fitted on {model.events_} events"
    if isinstance(model, model_wrappers.EveryEvent):
        # At its limit, the slope would have been lower without one
        limit = ", the least allowed" if model.share_ <= config.MODEL_LEAST_SLOPE else ""
        return (f"{told}, on every event (level {model.level_:+.2f}, slope {model.share_:.2f}{limit}, "
                f"{fitted})")
    correction = f"level {model.level_:+.2f}, share {model.share_:.0%}, {fitted}"
    if isinstance(model, model_wrappers.OwnPriceStart):
        # A contract's own price has no k
        return f"{told}, starts from the contract's own price ({correction})"
    return f"{told}, starts from the price (k {model.k:.3f}, {correction})"


def _model_key(kind: str, label: str, training: _TrainingSet, constants: _Constants,
               versions: dict[str, str]) -> str:
    """
    The key of one model: a SHA-256 of everything it learned from and how.

    The training code itself is not in it, so the kind's training version
    (config.MODEL_TRAINING_VERSIONS) stands for it, left out while it is 1.
    When rows do not all count the same it also covers the weighting's name,
    its two numbers, the month's leaf size and every row's weight. With a
    change to training switched on it covers the change's name, version and
    numbers (for reshaped inputs also the columns made and XGBoost's limits),
    and every row's vote and event (_change_facts). The neural network's
    covers its rows' votes and events with every change off too: it stops on
    whole events, each pair or contract of them counting about once. With "hour" and every
    change off nothing is added to the other three kinds' keys but what
    decides a pick (below).

    A single-contract kind has the settings and the training version of its
    family (config.model_family). Its key holds its own name, so it is never
    its pair model's, what one row is about, and its own changes, votes and
    events whatever the switches say.

    For a kind whose settings are picked (config.MODEL_TUNING_GRIDS lists
    some for it) it also covers what decides the pick: _TUNING_VERSION, the
    values to try in their order, how many events are held back, scored in how
    many parts and picked by which rule, which rows are held back, and the k
    of the pairs outside them. The settings picked are not in it: they follow
    from the rest, so a kept model is used again without picking them again.

    Args:
        kind (str): The model's kind.
        label (str): Its month (YYYY-MM), or "final <last day of data>".
        training (_TrainingSet): Its training rows (their digest covers the
            columns, values, outcomes and calibration split).
        constants (_Constants): The run's constants (the kind's settings and
            training version, and the seed).
        versions (dict[str, str]): The installed library versions.

    Returns:
        str: 64 lower-case hex digits.
    """
    family = config.model_family(kind)
    digest = hashlib.sha256()
    for part in (kind, label, json.dumps(constants.params[family], sort_keys=True),
                 str(constants.seed), training.digest, json.dumps(versions, sort_keys=True),
                 config.MODEL_FILE_FORMAT):
        digest.update(part.encode())
        digest.update(b"\x00")
    if constants.training_versions[family] != 1:
        digest.update(json.dumps(
            {"training_version": constants.training_versions[family]}).encode())
        digest.update(b"\x00")
    if training.unit == _CONTRACT_UNIT:
        digest.update(json.dumps({"unit": training.unit}).encode())
        digest.update(b"\x00")
    if training.weights is not None:
        digest.update(json.dumps(_weighting_facts(training, constants), sort_keys=True).encode())
        digest.update(b"\x00")
        digest.update(training.weights.tobytes())
    changes = _change_facts(training, constants)
    if changes or family == "neural_network":
        # The events numbered in the order the rows meet them: a new pair
        # elsewhere in the database can renumber the groups themselves
        _, first, place = np.unique(training.events, return_index=True, return_inverse=True)
        digest.update(json.dumps(changes, sort_keys=True).encode())
        digest.update(b"\x00")
        digest.update(training.votes.tobytes())
        digest.update(np.argsort(np.argsort(first))[place].astype(np.int64).tobytes())
        if training.folds is not None:
            digest.update(training.folds.tobytes())
    grid, k = constants.tuning_grids.get(family), training.validation_k
    if grid:
        digest.update(json.dumps({
            "version": _TUNING_VERSION,
            # A list, since the order of the settings and their values decides a tie
            "grid": [[name, list(values)] for name, values in grid.items()],
            "share": constants.validation_share, "least_events": constants.min_validation_events,
            "folds": constants.tuning_folds, "rule": constants.tuning_rule,
            "k": None if k is None else [k.k, k.mean_gap]}, sort_keys=True).encode())
        digest.update(b"\x00")
        if training.validation is not None:
            digest.update(training.validation.tobytes())
    return digest.hexdigest()


def _average_key(keys: Mapping[str, str]) -> str:
    """
    The key of an average of the four pair models: a SHA-256 of their keys.

    Args:
        keys (Mapping[str, str]): Each kind of config.MODEL_KINDS -> its model's key.

    Returns:
        str: 64 lower-case hex digits.
    """
    told = json.dumps([_AVERAGE_VERSION, *(keys[kind] for kind in config.MODEL_KINDS)])
    return hashlib.sha256(told.encode()).hexdigest()


# ── Building a model of each kind ──────────────────────────────────────────────

def _libraries_missing(kinds: Iterable[str]) -> dict[str, str]:
    """
    Try to import the libraries each kind needs, and say why any kind cannot train.

    Every kind needs scikit-learn (and joblib, which it brings) for its
    pipeline and calibration; XGBoost needs its own library too.

    Args:
        kinds (Iterable[str]): The kinds to check.

    Returns:
        dict[str, str]: Kind -> the import's error, for each kind that cannot train.
    """
    missing = {}
    for kind in kinds:
        try:
            import joblib  # noqa: F401
            import sklearn  # noqa: F401
            if config.model_family(kind) == "xgboost":
                import xgboost  # noqa: F401
        except Exception as exc:
            missing[kind] = _one_line(exc)
    return missing


def _estimator(kind: str, constants: _Constants) -> Any:
    """
    Build an untrained logit, random forest or XGBoost with its settings and the seed.

    The neural network is a class of the package's own, which _own_kind
    builds. Logit fills each empty value with its column's median, adds a
    "was empty" column for each column that had any, and scales every column;
    the random forest fills with the median only; XGBoost reads empty values
    itself. Every fill keeps a column that is empty throughout (as zeros), so
    the model always reads every column it is given.

    Args:
        kind (str): "logit", "random_forest" or "xgboost".
        constants (_Constants): The run's constants (its params hold each
            kind's settings, config.MODEL_PARAMS or MODEL_SIZED_PARAMS).

    Returns:
        Any: An unfitted scikit-learn pipeline, or an XGBoost classifier.

    Raises:
        ValueError: If kind is none of those three.
    """
    from sklearn.impute import SimpleImputer
    from sklearn.pipeline import Pipeline
    from sklearn.preprocessing import StandardScaler
    params = dict(constants.params[kind])
    seed = constants.seed
    if kind == "logit":
        from sklearn.linear_model import LogisticRegression
        return Pipeline([
            ("fill", SimpleImputer(strategy="median", add_indicator=True,
                                   keep_empty_features=True)),
            ("scale", StandardScaler()),
            ("model", LogisticRegression(random_state=seed, **params))])
    if kind == "random_forest":
        from sklearn.ensemble import RandomForestClassifier
        return Pipeline([
            ("fill", SimpleImputer(strategy="median", keep_empty_features=True)),
            ("model", RandomForestClassifier(random_state=seed, **params))])
    if kind == "xgboost":
        from xgboost import XGBClassifier
        return XGBClassifier(random_state=seed, **params)
    raise ValueError(f"not a model kind: {kind!r}")


def _reshaped_names(columns: tuple[str, ...], unit: str) -> tuple[str, ...]:
    """
    List the columns a model reads once its inputs are reshaped, in order.

    Args:
        columns (tuple[str, ...]): The columns its rows hold.
        unit (str): What one of its rows is about (_TrainingSet.unit).

    Returns:
        tuple[str, ...]: For pairs config.MODEL_RESHAPED_COLUMNS, then each of
            pair_features.KEPT_AS_STORED_COLUMNS that is among columns. For
            single contracts config.MODEL_CONTRACT_RESHAPED_COLUMNS, then those
            of a contract's columns that stay as they are stored, then each
            event type and decider that is among columns.
    """
    if unit == _CONTRACT_UNIT:
        from . import model_wrappers
        made = config.MODEL_CONTRACT_RESHAPED_COLUMNS
        kept = (*(model_wrappers.OWN_PREFIX + name
                  for name in pair_features.CONTRACT_KEPT_AS_STORED_COLUMNS),
                *pair_features.EVENT_TYPE_COLUMNS)
    else:
        made, kept = config.MODEL_RESHAPED_COLUMNS, pair_features.KEPT_AS_STORED_COLUMNS
    return (*made, *(name for name in kept if name in columns))


def _untrained(kind: str, columns: tuple[str, ...], constants: _Constants, unit: str) -> Any:
    """
    Build one kind's untrained model, reshaping its inputs first when that is switched on.

    With config.MODEL_RESHAPED_INPUTS on, the model becomes the rest of a
    pipeline whose first step, "reshape", is model_wrappers.ReshapedInputs (or
    ContractInputs, for rows of single contracts): it reads the plan's columns
    and hands on those of _reshaped_names. Being part of the model, it learns
    its category scores from the same rows the model is given to learn from,
    and is saved with it.

    Args:
        kind (str): One of config.MODEL_KINDS.
        columns (tuple[str, ...]): The columns it will read, in order.
        constants (_Constants): The run's constants.
        unit (str): What one of its rows is about (_TrainingSet.unit).

    Returns:
        Any: The unfitted model.
    """
    if not constants.reshaped_inputs:
        return _own_kind(kind, columns, constants)
    from sklearn.pipeline import Pipeline

    from . import model_wrappers
    names = _reshaped_names(columns, unit)
    model = _own_kind(kind, names, constants)
    steps = model.steps if isinstance(model, Pipeline) else [("model", model)]
    step = (model_wrappers.ContractInputs if unit == _CONTRACT_UNIT
            else model_wrappers.ReshapedInputs)
    # Turns the database's columns into the ones the rest of the model reads
    return Pipeline([("reshape", step(columns, names, **_reshape_numbers(unit))), *steps])


def _own_kind(kind: str, columns: tuple[str, ...], constants: _Constants) -> Any:
    """
    Build one kind's untrained model, for the columns it will read.

    The neural network is always model_wrappers.EventStopNetwork, which fills
    and scales for itself and picks when to stop by whole events it does not
    learn from, or goes through its rows a set number of times when it keeps
    none back. The other three are _estimator's. Sized to events, XGBoost is
    also told which way each price column may move its forecast, by the
    column's place. Nothing else about an untrained model differs then but its
    settings, which the constants already hold.

    Args:
        kind (str): One of config.MODEL_KINDS.
        columns (tuple[str, ...]): The columns it will read, in order.
        constants (_Constants): The run's constants.

    Returns:
        Any: The unfitted model.
    """
    params = dict(constants.params[kind])
    if kind == "neural_network":
        from . import model_wrappers
        params["hidden_layer_sizes"] = tuple(params["hidden_layer_sizes"])
        # Any stop is on whole events it did not learn from, not on some of its own rows
        return model_wrappers.EventStopNetwork(columns, seed=constants.seed, **params)
    if not constants.sized_to_events:
        return _estimator(kind, constants)
    estimator = _estimator(kind, constants)
    if kind == "xgboost":
        limits = (config.MODEL_RESHAPED_LIMITS if constants.reshaped_inputs
                  else params["monotone_constraints"])
        estimator.set_params(monotone_constraints=tuple(
            int(limits.get(column, 0)) for column in columns))
    return estimator


def _learn(kind: str, estimator: Any, training: _TrainingSet, rows: np.ndarray | slice,
           weights: np.ndarray | None, constants: _Constants, **given: np.ndarray) -> Any:
    """
    Fit one kind's own model on some rows, handing it each thing the way that kind takes it.

    The neural network is told each row's event and vote, so it can stop on
    whole events it does not learn from, each pair or contract of them
    counting about once.
    Sized to events, the weights of logit and XGBoost are scaled to add up to
    the number of events among the rows, so their penalties are set against
    events, not hours. With reshaped inputs, the step that scores categories
    by event is told each row's event and vote.

    Args:
        kind (str): One of config.MODEL_KINDS.
        estimator (Any): Its unfitted model (_untrained).
        training (_TrainingSet): The rows.
        rows (np.ndarray | slice): Which rows to learn from.
        weights (np.ndarray | None): How much each of those rows counts; None
            when every row counts the same.
        constants (_Constants): The run's constants.
        **given (np.ndarray): What else the model's own fit takes for these
            rows, by keyword.

    Returns:
        Any: The estimator, fitted.
    """
    # Logit and the random forest are the last step of a pipeline; the other two are
    # fitted directly
    step = "" if kind == "xgboost" else "model__"
    if kind == "neural_network":
        # Told each row's event, so it can stop on whole events it did not learn from,
        # and each row's vote, so every kept-back pair has the same say in the stop
        step, given = "", {**given, "events": training.events[rows],
                           "votes": training.votes[rows]}
    if constants.sized_to_events:
        events = training.events[rows]
        if kind in _LIMITS_COUNT_WEIGHT:
            weights = weights * (len(np.unique(events)) / weights.sum())
    if weights is not None:
        given = {**given, "sample_weight": weights}
    if constants.reshaped_inputs:
        # Every kind is then the last step of a pipeline (_untrained)
        step = "model__"
    given = {f"{step}{name}": value for name, value in given.items()}
    if constants.reshaped_inputs:
        given |= {"reshape__events": training.events[rows],
                  "reshape__votes": training.votes[rows]}
    return estimator.fit(training.inputs[rows], training.paid[rows], **given)


def _own_prices(inputs: np.ndarray, columns: Sequence[str]) -> np.ndarray:
    """
    Give the middle price of the contract each row of a single-contract model is about.

    Args:
        inputs (np.ndarray): The rows.
        columns (Sequence[str]): Their columns, in order.

    Returns:
        np.ndarray: float64 dollars.
    """
    from . import model_wrappers
    # The price such a model starts from, by the one rule for it
    return model_wrappers.middle_price(*(
        inputs[:, columns.index(model_wrappers.OWN_PREFIX + name)].astype(np.float64)
        for name in ("yes_ask", "no_ask")))


def _own_model(kind: str, training: _TrainingSet, rows: np.ndarray, k: MonthlyK | None,
               constants: _Constants) -> Any:
    """
    Fit one kind's own model on some rows, ready for the last step that corrects its forecasts.

    When models start from the price, XGBoost and logit are given each row's
    price and learn what to add to it; the random forest and the neural
    network learn as they always do. Logit's last part becomes
    model_wrappers.OffsetLogit, with the same rule and settings, since
    scikit-learn's own takes no starting value. A pair's price is its gap
    turned into a chance with a k; a single contract's is its own middle price.

    Args:
        kind (str): One of config.MODEL_KINDS.
        training (_TrainingSet): The rows.
        rows (np.ndarray): bool: the rows to learn from.
        k (MonthlyK | None): The k a pair's price is worked out with; None for
            single contracts, and when models do not start from the price.
        constants (_Constants): The run's constants.

    Returns:
        Any: A model_wrappers.PriceStart, an OwnPriceStart for single
            contracts, or an EveryEvent for a model that does not start from
            the price, whose last step is not fitted yet.
    """
    from . import model_wrappers
    columns = training.plan.columns
    estimator = _untrained(kind, columns, constants, training.unit)
    start = _PRICE_KEYWORDS.get(kind) if constants.price_start else None
    if not constants.price_start:
        model = model_wrappers.EveryEvent(estimator, columns)
    elif training.unit == _CONTRACT_UNIT:
        # Keeps the model with the price an hour without one is given: its own rows' average
        model = model_wrappers.OwnPriceStart(
            estimator, columns, start=start,
            usual_price=float(_own_prices(training.inputs[rows], columns).mean()))
    else:
        # Keeps the model with the k, and works out each row's price from its gap
        model = model_wrappers.PriceStart(estimator, columns, k=k.k, usual_gap=k.mean_gap,
                                          start=start)
    if start is not None and kind == "logit":
        estimator.set_params(model=model_wrappers.OffsetLogit(columns, **constants.params[kind]))
    weights = None
    if training.weights is not None:
        # Averaging 1 over the rows learned from, whichever part is left out
        weights = training.weights[rows]
        weights = weights / weights.mean()
    given = {} if start is None else {start: model.price_odds(training.inputs[rows])}
    _learn(kind, estimator, training, rows, weights, constants, **given)
    return model


def _fit_on_every_event(kind: str, training: _TrainingSet, constants: _Constants) -> Any:
    """
    Fit one kind's model on every row, its last step on forecasts of events not learned from.

    Each part of the events is forecast by a model of its own that learned
    from the other parts alone: its fill values, its scaling, the events that
    stop the neural network and, when models start from the price, its k all
    come from them. The last step is fitted on all those forecasts at once,
    with about one vote for each pair or contract, and the model handed back
    learns from every row.

    Args:
        kind (str): One of config.MODEL_KINDS.
        training (_TrainingSet): The rows, with their events' parts.
        constants (_Constants): The run's constants.

    Returns:
        Any: The fitted model (a model_wrappers.LastStepModel).
    """
    price, own = np.empty(len(training.paid)), np.empty(len(training.paid))
    for part, k in enumerate(training.fold_k):
        told = training.folds == part
        model = _own_model(kind, training, ~told, k, constants)
        price[told] = model.price_odds(training.inputs[told])
        own[told] = model.own_odds(training.inputs[told], price[told])
    model = _own_model(kind, training, np.ones(len(training.paid), dtype=bool),
                       training.month_k, constants)
    # Correct the final model by what the five got right and wrong on events new to them
    return model.fit_to(price, own, training.paid, training.votes, training.events)


# ── Picking a model's settings ────────────────────────────────────────────────

@dataclass(frozen=True)
class _Pick:
    """
    What picking chose for one model: the settings, their score and every candidate's.

    A candidate is one choice of the settings config.MODEL_TUNING_GRIDS lists
    for the model's kind.

    Attributes:
        settings (dict): The settings picked, by name; {} when nothing was
            picked, and the model then has its shipped ones.
        score (float | None): The picked candidate's log loss on the held-back
            events (_held_back_losses).
        events (int): How many held-back event groups it was scored on.
        tried (tuple): ((settings, score, error, moved), ...), every candidate
            in the grid's order. error is the standard error of its gap to the
            best score, and moved is how far its own forecasts sit from the
            price on average, in log-odds, before the last step. The three are
            None for a candidate that could not be scored.
        near (int): How many other candidates were not told apart from the
            best.
        other (dict | None): What the other rule of config.MODEL_TUNING_RULES
            would have picked.
        rule (str | None): The config.MODEL_TUNING_RULE these settings were
            picked by.
        worth (float | None): How many equal events the held-back votes are
            worth: fewer than `events` when one event has many of them.
        why_not (str | None): Why nothing was picked, in plain words that call
            the model "it"; None when something was.
    """
    settings: dict
    score: float | None
    events: int
    tried: tuple
    near: int = 0
    other: dict | None = None
    rule: str | None = None
    worth: float | None = None
    why_not: str | None = None


class _Fitted(NamedTuple):
    """
    A model fitted with the settings picked for it.

    Attributes:
        model (Any): The fitted model (its predict_proba gives the forecasts).
        warned (int): How many warnings the libraries raised, while fitting
            the candidates too.
        pick (_Pick): What was picked.
    """
    model: Any
    warned: int
    pick: _Pick


def _candidates(kind: str, constants: _Constants) -> list[dict]:
    """
    List every choice of settings to try for a kind: each combination of its grid's values.

    Args:
        kind (str): One of config.MODEL_KINDS.
        constants (_Constants): The run's constants.

    Returns:
        list[dict]: Setting -> value, the grid's first setting changing
            slowest; [] for a kind with no settings to pick.
    """
    grid = constants.tuning_grids.get(kind) or {}
    return [dict(zip(grid, values, strict=True))
            for values in itertools.product(*grid.values())] if grid else []


def _with_settings(constants: _Constants, kind: str, chosen: dict) -> _Constants:
    """
    Give one kind these settings, in a copy no other kind or month sees.

    The neural network's "passes" is a choice between two ways to stop. A
    number is how often it goes through its rows, all of which it then learns
    from. config.MODEL_TUNING_EVENT_STOP keeps the stop config.MODEL_PARAMS
    describes, on whole events it does not learn from.

    Args:
        constants (_Constants): The run's constants.
        kind (str): One of config.MODEL_KINDS.
        chosen (dict): Setting -> value, as _candidates gives them.

    Returns:
        _Constants: The copy; the kind's other settings are as they were.
    """
    params = dict(constants.params[kind])
    for name, value in chosen.items():
        if kind == "neural_network" and name == "passes":
            if value != config.MODEL_TUNING_EVENT_STOP:
                # A fixed number of passes: no event is kept back to stop on
                params |= {"held_share": 0.0, "most_passes": int(value)}
        else:
            params[name] = value
    return replace(constants, params={**constants.params, kind: params})


def _held_back_losses(model: Any, price: np.ndarray, own: np.ndarray, paid: np.ndarray,
                      votes: np.ndarray, events: np.ndarray, parts: int) -> np.ndarray:
    """
    Score one candidate on the held-back events: one figure for each event.

    The events are dealt into parts, in the order the rows meet them. Each
    part's forecasts get the last step fitted on the other parts, as the final
    model's last step is fitted on events it did not learn from. A row counts
    by its vote (one over its pair's or contract's planned hours), scaled as
    the last step scales it, so each pair or contract counts about once. It
    never counts by the hours an event really lasted: that would give the
    result away. The mean of the figures returned is the vote-weighted log
    loss. They come in the order of the events' sorted names, so two
    candidates can be compared event by event.

    Args:
        model (Any): The fitted candidate (a model_wrappers.LastStepModel).
        price (np.ndarray): Each held-back row's starting value, in log-odds.
        own (np.ndarray): Each row's own forecast by the candidate, in
            log-odds.
        paid (np.ndarray): 1 for a row that paid $1, else 0.
        votes (np.ndarray): How much each row counts.
        events (np.ndarray): Each row's event group.
        parts (int): How many parts, at least 2 and at most the events.

    Returns:
        np.ndarray: float64, one figure for each event; not a number where the
            candidate's forecasts are not.
    """
    from . import model_wrappers
    names, first, place = np.unique(events, return_index=True, return_inverse=True)
    # Dealt by first appearance, so the parts do not depend on how the groups are numbered
    dealt = np.empty(len(names), dtype=np.int64)
    dealt[np.argsort(first)] = np.arange(len(names)) % parts
    chance = np.empty(len(paid))
    for part in range(parts):
        told = dealt[place] == part
        # The last step a finished model would have, from the other parts alone
        level, share = model.last_step_for(price[~told], own[~told], paid[~told],
                                           votes[~told], events[~told])
        chance[told] = model_wrappers.chance_of(
            model_wrappers.last_step(price[told], own[told], level, share))
    chance = np.clip(chance, *config.MODEL_PROBABILITY_BOUNDS)
    loss = -(paid * np.log(chance) + (1 - paid) * np.log(1 - chance))
    # The last step's own weights (model_wrappers.fit_last_step scales them the same way)
    weight = votes * (len(names) / votes.sum())
    return np.bincount(place, weights=loss * weight, minlength=len(names))


def _tune(kind: str, training: _TrainingSet, constants: _Constants) -> _Pick:
    """
    Pick a model's settings: try each candidate on the events held back for that.

    A candidate learns from the rows of the other events alone, starting from
    the k of the other events' pairs, and is scored on the rows of the events
    held back (_held_back_losses). config.MODEL_TUNING_RULE says which one is
    taken:
    - "best": the one with the lowest score.
    - "one_standard_error": of those not clearly worse than the best, the one
      whose own forecasts sit closest to the price.
    Either way a tie goes to the one closest to the price, then to the
    earlier in the grid. A candidate is clearly worse when its gap to the best
    is more than one standard error of that gap. The error is worked out from
    the gap on each event, since two candidates mostly miss the same events:
    the gap between them is far surer than either score.

    Args:
        kind (str): One of config.MODEL_KINDS.
        training (_TrainingSet): The model's training rows.
        constants (_Constants): The run's constants.

    Returns:
        _Pick: What was picked, or why nothing was.
    """
    grid = _candidates(kind, constants)
    if not grid:
        return _Pick({}, None, 0, (), why_not="it has no settings to pick")
    if training.validation is None:
        return _Pick({}, None, 0, (), why_not=training.why_untuned)
    told = training.validation
    votes, events = training.votes[told], training.events[told]
    groups = len(np.unique(events))
    losses, moved = [], []
    for settings in grid:
        try:
            model = _own_model(kind, training, ~told, training.validation_k,
                               _with_settings(constants, kind, settings))
            price = model.price_odds(training.inputs[told])
            own = model.own_odds(training.inputs[told], price)
            found = _held_back_losses(model, price, own, training.paid[told], votes, events,
                                      constants.tuning_folds)
            # How far this candidate's own forecasts sit from the price, before the last step
            far = float(np.average(np.abs(own - price), weights=votes))
            if not np.isfinite(found).all():
                raise ValueError("its forecasts are not numbers")
        except Exception as error:
            # One candidate that cannot be fitted (a network whose weights blow up raises)
            # must not cost the kind its month; caught as _walk_forward catches a kind
            logger.warning("Model training: %s candidate %s of a %s model could not be scored: %s",
                           config.MODEL_NAMES[kind], settings, training.unit, _one_line(error))
            found, far = np.full(groups, np.nan), float("nan")
        losses.append(found)
        moved.append(far)
    losses = np.stack(losses)                       # candidates x events
    score = losses.mean(axis=1)
    # A candidate that could not be scored can never be chosen
    score = np.where(np.isfinite(score), score, np.inf)
    if not np.isfinite(score).any():
        return _Pick({}, None, 0, (), why_not="no setting gave usable forecasts")
    best = int(score.argmin())
    # How far each candidate is behind the best, event by event, and how sure that is.
    # The best is 0 behind itself with an error of 0, so both lists below always hold it
    behind = losses - losses[best]
    error = behind.std(axis=1, ddof=1) / math.sqrt(losses.shape[1])
    gap = score - score[best]
    distance = np.asarray(moved)

    def closest(candidates: np.ndarray) -> int:
        """
        Choose the candidate closest to the price; a tie goes to the earlier.

        Args:
            candidates (np.ndarray): Their places in the grid, in order.

        Returns:
            int: Its place.
        """
        return int(candidates[np.argmin(distance[candidates])])

    lowest = closest(np.flatnonzero(gap <= 0))      # the lowest score, and any exact tie with it
    near = np.flatnonzero(gap <= error)             # not clearly worse than the best
    cautious = closest(near)
    chosen, other = ((lowest, cautious) if constants.tuning_rule == "best"
                     else (cautious, lowest))
    # A candidate that failed keeps None for its three figures: infinity and NaN are not JSON
    tried = tuple((settings, *(float(x) if np.isfinite(x) else None
                               for x in (score[i], error[i], moved[i])))
                  for i, settings in enumerate(grid))
    # How many equal events the held-back votes are worth: one heavy ladder can hold
    # nearly half of them, and the pick then rests on far fewer events than are counted
    by_event = np.bincount(np.unique(events, return_inverse=True)[1], weights=votes)
    worth = float(by_event.sum() ** 2 / (by_event ** 2).sum())
    # The best is always in `near`, so one less: the count is of the OTHER candidates
    return _Pick(grid[chosen], float(score[chosen]), groups, tried,
                 near=len(near) - 1, other=grid[other], rule=constants.tuning_rule,
                 worth=worth)


def _settings_text(chosen: dict) -> str:
    """
    Write a candidate's settings out, for a log line.

    Args:
        chosen (dict): Setting -> value.

    Returns:
        str: e.g. "n_estimators=25, max_depth=2".
    """
    return ", ".join(f"{name}={value}" for name, value in chosen.items())


def _pick_text(pick: _Pick) -> str:
    """
    Say what was picked for a model, for its log line.

    Args:
        pick (_Pick): What was picked.

    Returns:
        str: e.g. "picked C=0.001 (log loss 0.4312 on 41 held-back events,
            worth 22 equal ones; 4 tried, 2 others not told apart from it; the
            cautious rule would take C=0.0001)", or "kept its shipped
            settings: <why>".
    """
    if not pick.settings:
        return f"kept its shipped settings: {pick.why_not}"
    # The others are told apart from the lowest score, which only "best" always picks
    than, rule = (("it", "the cautious rule") if pick.rule == "best"
                  else ("the best", "the lowest score"))
    return (f"picked {_settings_text(pick.settings)} (log loss {pick.score:.4f} on {pick.events} "
            f"held-back events, worth {pick.worth:.0f} equal ones; {len(pick.tried)} tried, "
            f"{pick.near} other{'' if pick.near == 1 else 's'} not told apart from {than}; "
            f"{rule} would take {_settings_text(pick.other)})")


# ── Fitting a model, and its forecasts ────────────────────────────────────────

def _fit_picked(kind: str, training: _TrainingSet, constants: _Constants) -> _Fitted:
    """
    Pick one kind's settings on the events held back for that, fit its model, and calibrate it.

    The settings come first (_tune). What follows is the same whether or not
    any were picked, and the events they were picked on teach the model too.

    With calibration, the model learns from the rows of the groups not kept
    back, and scikit-learn's CalibratedClassifierCV then fits a sigmoid from
    its frozen forecasts to the outcomes of the kept-back rows, read all at
    once (one split holding every kept-back row). Without, it learns from
    every row. The rows' weights, when they have any, go to both steps; the
    steps that fill empty values and scale columns read every row alike.

    When models start from the price, the last step of
    model_wrappers.PriceStart (OwnPriceStart for a single-contract model)
    takes calibration's place, fitted on the same kept-back rows with about
    one vote for each pair or contract. With none kept back,
    every forecast is the price. When every event calibrates the model,
    _fit_on_every_event does it all.

    Args:
        kind (str): One of config.MODEL_KINDS.
        training (_TrainingSet): The rows.
        constants (_Constants): The run's constants.

    Returns:
        _Fitted: The fitted model, how many warnings the libraries raised, and
            what was picked.
    """
    if kind == "random_forest" and training.leaf_size is not None:
        # This month's larger leaf, in a copy so no other kind or month sees it
        constants = replace(constants, params={**constants.params, kind: {
            **constants.params[kind], "min_samples_leaf": training.leaf_size}})
    weights = training.weights

    def plain(rows: np.ndarray | slice) -> Any:
        """
        Train this kind's own model on some of the rows and nothing else.

        Args:
            rows (np.ndarray | slice): Which of the training rows it learns
                from.

        Returns:
            Any: The fitted model.
        """
        return _learn(kind, _untrained(kind, training.plan.columns, constants, training.unit),
                      training, rows, None if weights is None else weights[rows], constants)

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        if weights is not None:
            # The frozen model needs no weights: it has already learned
            warnings.filterwarnings("ignore", message=_FROZEN_WEIGHTS_WARNING)
        pick = _tune(kind, training, constants)
        if pick.settings:
            constants = _with_settings(constants, kind, pick.settings)
        if training.folds is not None:
            return _Fitted(_fit_on_every_event(kind, training, constants), len(caught), pick)
        if constants.price_start:
            held = training.held
            model = _own_model(kind, training, ~held, training.month_k, constants)
            # How far past events say this model deserves to move from the price
            model.fit(training.inputs[held], training.paid[held], training.votes[held],
                      training.events[held])
            return _Fitted(model, len(caught), pick)
        if not training.calibrated:
            return _Fitted(plain(slice(None)), len(caught), pick)
        from sklearn.calibration import CalibratedClassifierCV
        from sklearn.frozen import FrozenEstimator
        from sklearn.model_selection import PredefinedSplit
        base = plain(~training.held)
        held_inputs = training.inputs[training.held]
        model = CalibratedClassifierCV(
            FrozenEstimator(base), method="sigmoid",
            cv=PredefinedSplit(np.zeros(len(held_inputs), dtype=np.int64))).fit(
                held_inputs, training.paid[training.held],
                **({} if weights is None else {"sample_weight": weights[training.held]}))
    return _Fitted(model, len(caught), pick)


def _fit(kind: str, training: _TrainingSet, constants: _Constants) -> tuple[Any, int]:
    """
    Pick a model's settings and fit it: _fit_picked's model and warnings, without the pick.

    The two scripts that test training choices use it.

    Args:
        kind (str): One of config.MODEL_KINDS.
        training (_TrainingSet): The rows.
        constants (_Constants): The run's constants.

    Returns:
        tuple[Any, int]: The fitted model (its predict_proba gives the
            forecasts), and how many warnings the libraries raised.
    """
    fitted = _fit_picked(kind, training, constants)
    return fitted.model, fitted.warned


def _file_columns(training: _TrainingSet, db: _Database) -> tuple[str, ...]:
    """
    List the columns of a pair's row that a model of these rows reads, in order, as its file does.

    Args:
        training (_TrainingSet): The model's training rows.
        db (_Database): The pair database's facts (its input columns).

    Returns:
        tuple[str, ...]: The rows' own columns; for rows of single contracts,
            the columns that hold the same for a pair's contract A and for its
            contract B, in the pair database's order.
    """
    if training.unit != _CONTRACT_UNIT:
        return training.plan.columns
    from . import model_wrappers
    # The wrapper's own rule for where in a pair's row it finds each contract's value
    both = {model_wrappers.leg_column(name, leg)
            for name in training.plan.columns for leg in ("a", "b")}
    return tuple(name for name in db.columns if name in both)


def _contract_model(kind: str, training: _TrainingSet, constants: _Constants, db: _Database
                    ) -> _Fitted:
    """
    Train one single-contract model, and wrap it so that it forecasts a pair from the pair's own row.

    The fitting code compares a kind with the four names of config.MODEL_KINDS,
    so it is handed the kind's family (config.model_family).

    Args:
        kind (str): One of config.MODEL_CONTRACT_KINDS.
        training (_TrainingSet): The single contracts' rows.
        constants (_Constants): The run's constants.
        db (_Database): The pair database's facts (its input columns).

    Returns:
        _Fitted: As _fit_picked gives it, with the model a
            model_wrappers.PairFromContracts.
    """
    from . import model_wrappers
    fitted = _fit_picked(config.model_family(kind), training, constants)
    # Asks the model about a pair's two contracts, and turns the answers into the pair's chance
    return fitted._replace(model=model_wrappers.PairFromContracts(
        fitted.model, _file_columns(training, db), training.plan.columns).fit())


def _fit_kind(kind: str, training: _TrainingSet, constants: _Constants, db: _Database) -> _Fitted:
    """
    Train one kind's model as its file holds it, on rows of the unit that kind learns from.

    Args:
        kind (str): One of config.MODEL_KINDS or config.MODEL_CONTRACT_KINDS.
        training (_TrainingSet): The rows.
        constants (_Constants): The run's constants.
        db (_Database): The pair database's facts.

    Returns:
        _Fitted: The fitted model, how many warnings the libraries raised, and
            what was picked.
    """
    if training.unit == _CONTRACT_UNIT:
        return _contract_model(kind, training, constants, db)
    return _fit_picked(kind, training, constants)


def _single_contract_model(model: Any) -> Any:
    """
    The single-contract model a pair's forecast is made with, or else the model itself.

    Args:
        model (Any): A fitted model of _fit or _contract_model, or None.

    Returns:
        Any: The model inside a model_wrappers.PairFromContracts; any other as it is.
    """
    from . import model_wrappers
    # Its weights, its ranking and its last step say what it learned; the wrapper learned nothing
    return model.contract_model if isinstance(model, model_wrappers.PairFromContracts) else model


def _forecast(model: Any, inputs: np.ndarray) -> np.ndarray:
    """
    Give a fitted model's forecast for each row: that its pair pays, or that its contract settles YES.

    The rule is model_live.forecast, which a live run in model mode reads
    its forecasts through too, so training and live read a model alike.

    Args:
        model (Any): A fitted model of _fit.
        inputs (np.ndarray): float32 rows in the model's column order.

    Returns:
        np.ndarray: float64 forecasts, 0 to 1, or NaN where the model gave
            no finite number.
    """
    # The one forecast rule, shared with live model scoring
    return model_live.forecast(model, inputs)


def _base_model(model: Any) -> Any:
    """
    The model inside a calibrated one or one with a last step, or else the model itself.

    Args:
        model (Any): A fitted model of _fit.

    Returns:
        Any: The fitted pipeline, XGBoost classifier or neural network inside.
    """
    from sklearn.calibration import CalibratedClassifierCV
    if isinstance(model, CalibratedClassifierCV):
        return model.estimator.estimator
    from . import model_wrappers
    # A model with a last step keeps the fitted one inside it
    return model.model if isinstance(model, model_wrappers.LastStepModel) else model


def _last_part(base: Any) -> Any:
    """
    The part of a fitted model that does the forecasting, without the steps that prepare its rows.

    Args:
        base (Any): What _base_model gives.

    Returns:
        Any: A pipeline's last step, or else the model itself.
    """
    from sklearn.pipeline import Pipeline
    return base.named_steps["model"] if isinstance(base, Pipeline) else base


def _ranking(model: Any) -> str | None:
    """
    Say what calibration did to the order a model ranks pairs in, or single contracts.

    Calibration turns the model's own chance f into 1 / (1 + exp(a x f + b)).
    With a below 0 a higher f still gives a higher chance. With a above 0 the
    order is turned around: the pairs the model ranked highest get the lowest
    chances, which happens when the model was wrong on the events kept back
    to calibrate it. The last step of a model that starts from the price, or
    that every event calibrates, cannot do that: what it multiplies the
    model's log-odds by is never below 0. For a pair forecaster made of a
    single-contract model, that model's calibration is the one meant.

    Args:
        model (Any): A fitted model of _fit or _contract_model.

    Returns:
        str | None: "reversed", "kept" or, for a last step fitted on at least
            one event, "fixed" (config.MODEL_RANKINGS). Returns None for a
            model that was not calibrated.
    """
    from sklearn.calibration import CalibratedClassifierCV

    from . import model_wrappers
    model = _single_contract_model(model)
    if isinstance(model, model_wrappers.LastStepModel):
        return "fixed" if model.events_ else None
    if not isinstance(model, CalibratedClassifierCV):
        return None
    # One split and two outcomes, so there is one sigmoid, and a_ is its slope
    slope = float(model.calibrated_classifiers_[0].calibrators[0].a_)
    return "reversed" if slope > 0.0 else "kept"


def _shares(kind: str, model: Any, training: _TrainingSet, constants: _Constants
            ) -> tuple[tuple[str, float], ...]:
    """
    Give every input column of a final model its weight, as a share of the total.

    Logit: each column's coefficient's size on its scaled input, its "was
    empty" column's added to it. Random forest and XGBoost: their own
    feature importances. Neural network: scikit-learn's permutation
    importance (how much the log loss worsens when one column is
    shuffled), on at most permutation_rows of the rows kept back to
    calibrate it (its training rows when no row was kept back), each
    counting by its weight when rows have weights, below 0 read as 0. For a
    model with a last step these are the columns of the model inside it. With
    reshaped inputs they are the columns its first step makes, and the neural
    network's are shuffled after that step, before any calibration. On its
    training rows the two scores then hold each row's own event too, so they
    can look somewhat heavier than they are.

    Args:
        kind (str): The model's kind, one of config.MODEL_KINDS (for a
            single-contract model, its family).
        model (Any): The fitted model (the single-contract one itself, not the
            pair forecaster around it).
        training (_TrainingSet): Its training rows.
        constants (_Constants): The run's constants.

    Returns:
        tuple[tuple[str, float], ...]: A (column, share) pair for each
            column the model reads, heaviest first (ties in column order);
            every share is 0 when no column has any weight.
    """
    columns = (_reshaped_names(training.plan.columns, training.unit) if constants.reshaped_inputs
               else training.plan.columns)
    base = _base_model(model)
    if kind == "logit":
        fill, logistic = base.named_steps["fill"], base.named_steps["model"]
        coefficients = np.abs(np.asarray(logistic.coef_[0], dtype=np.float64))
        weights = coefficients[:len(columns)].copy()
        if fill.indicator_ is not None:
            np.add.at(weights, np.asarray(fill.indicator_.features_, dtype=np.int64),
                      coefficients[len(columns):])
    elif kind == "random_forest":
        weights = np.asarray(base.named_steps["model"].feature_importances_, dtype=np.float64)
    elif kind == "xgboost":
        weights = np.asarray(_last_part(base).feature_importances_, dtype=np.float64)
    else:
        from sklearn.inspection import permutation_importance

        from . import model_wrappers
        # The last step can leave nothing of the model but the price, which says
        # nothing about the columns the model itself reads
        measured = base if isinstance(model, model_wrappers.LastStepModel) else model
        rows = training.held if training.held.any() else np.ones(len(training.paid), dtype=bool)
        places = np.flatnonzero(rows)
        if len(places) > constants.permutation_rows:
            rng = np.random.default_rng(constants.seed)
            places = np.sort(rng.choice(places, size=constants.permutation_rows, replace=False))
        inputs = training.inputs[places]
        if constants.reshaped_inputs:
            inputs, measured = base.named_steps["reshape"].transform(inputs), base[1:]
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            result = permutation_importance(
                measured, inputs, training.paid[places], scoring="neg_log_loss",
                n_repeats=constants.permutation_repeats, random_state=constants.seed, n_jobs=1,
                sample_weight=None if training.weights is None else training.weights[places])
        weights = np.clip(np.asarray(result.importances_mean, dtype=np.float64), 0.0, None)
    weights = np.where(np.isfinite(weights), weights, 0.0)
    shares = weights / (float(weights.sum()) or 1.0)
    order = sorted(range(len(columns)), key=lambda place: (-shares[place], place))
    return tuple((columns[place], float(shares[place])) for place in order)


def _importance(shares: tuple[tuple[str, float], ...], constants: _Constants
                ) -> tuple[tuple[str, float], ...]:
    """
    Keep a final model's heaviest input columns.

    Args:
        shares (tuple): Every column's weight, heaviest first (_shares).
        constants (_Constants): The run's constants.

    Returns:
        tuple[tuple[str, float], ...]: The first importance_top of them, less
            those with no weight; () when no column has any.
    """
    return tuple(entry for entry in shares[:constants.importance_top] if entry[1] > 0.0)


def _reads_its_columns(model: Any, training: _TrainingSet, constants: _Constants
                       ) -> tuple[np.ndarray, input_effects.Forecast]:
    """
    Give a final model's training rows in the columns the Models page names, and its forecast from them.

    A model that reshapes its inputs does so in its first step. That step is
    done here once and then left out, so that moving a column moves what the
    rest of the model reads. Calibration, or a last step, still follows. A
    model that starts from Kalshi's price reads that price from its column too
    (price_odds, or a single contract's own_price_odds), so moving the column
    moves where the forecast starts.

    Args:
        model (Any): The fitted model (of a single-contract kind, the model
            inside its pair forecaster).
        training (_TrainingSet): Its training rows.
        constants (_Constants): The run's constants.

    Returns:
        tuple[np.ndarray, input_effects.Forecast]: The rows, and the model's
            forecast for rows of those columns.
    """
    if not constants.reshaped_inputs:
        return training.inputs, lambda rows: _forecast(model, rows)
    from sklearn.calibration import CalibratedClassifierCV
    from sklearn.frozen import FrozenEstimator

    from . import model_wrappers
    base = _base_model(model)
    inputs, rest = base.named_steps["reshape"].transform(training.inputs), base[1:]
    if isinstance(model, model_wrappers.LastStepModel):
        inner = copy.copy(model)
        inner.model = rest
        names = _reshaped_names(training.plan.columns, training.unit)
        if isinstance(model, model_wrappers.OwnPriceStart):
            place = names.index("own_price_odds")

            def start(rows: np.ndarray) -> np.ndarray:
                """Read back the contract's own price that own_price_odds holds, in log-odds."""
                # One number a row: odds_of_price keeps the shape it is given, and a column of n
                # by 1 here would spread the last step's sum to n by n
                return inner.odds_of_price(model_wrappers.chance_of(rows[:, place]))
        elif isinstance(model, model_wrappers.PriceStart):
            # price_odds is all the first step leaves of the price gap: the starting price is
            # worked out from the gap it says
            inner.columns = (model_wrappers.GAP_COLUMN,)
            place = names.index("price_odds")

            def start(rows: np.ndarray) -> np.ndarray:
                """Work out the starting price from the gap that price_odds says, in log-odds."""
                return inner.price_odds(model_wrappers.chance_of(-rows[:, [place]]))
        else:
            # A model that does not start from the price: 0 for every row
            start = inner.price_odds

        def after_last_step(rows: np.ndarray) -> np.ndarray:
            """Forecast rows of the reshaped columns, the last step included."""
            price = start(rows)
            return model_wrappers.chance_of(model_wrappers.last_step(
                price, inner.own_odds(rows, price), inner.level_, inner.share_))
        return inputs, after_last_step
    inner = rest
    if isinstance(model, CalibratedClassifierCV):
        # The one fitted calibration, on the model without its first step
        inner = copy.copy(model.calibrated_classifiers_[0])
        inner.estimator = FrozenEstimator(rest)
    return inputs, lambda rows: _forecast(inner, rows)


def _effects_method(constants: _Constants) -> str:
    """
    Say how the input columns' effects are worked out, so a change to it is noticed.

    Args:
        constants (_Constants): The run's constants.

    Returns:
        str: The version of the code and every setting it reads.
    """
    return " ".join(map(str, (_INPUT_EFFECTS_VERSION, constants.effect_rows, constants.shap_rows,
                              constants.shap_walks, constants.conditional_hours,
                              constants.conditional_alike, constants.conditional_walks,
                              constants.conditional_group, constants.conditional_ridge,
                              constants.importance_top, constants.seed)))


def _dots(columns: tuple[str, ...], rows: np.ndarray, pushes: np.ndarray,
          constants: _Constants) -> tuple:
    """
    Lay out SHAP values as the results hold them: the heaviest columns, each with a dot per hour.

    Args:
        columns (tuple[str, ...]): The columns' names.
        rows (np.ndarray): The hours explained, in those columns; NaN is empty.
        pushes (np.ndarray): How far each column pushed each hour's forecast.
        constants (_Constants): The run's constants.

    Returns:
        tuple: (column, its (value or None, push) pairs), the largest average
            push first, at most importance_top columns.
    """
    size = np.abs(pushes).mean(axis=0)
    top = sorted(range(len(columns)), key=lambda place: (-size[place], place))
    return tuple(
        (columns[place], tuple(
            (float(f"{value:.4g}") if np.isfinite(value) else None, round(float(push), 5))
            for value, push in zip(rows[:, place], pushes[:, place], strict=True)))
        for place in top[:constants.importance_top])


def _conditional_pushes(forecast: input_effects.Forecast, rows: np.ndarray, told: np.ndarray,
                        events: np.ndarray, constants: _Constants, found: dict) -> np.ndarray:
    """
    Work out the conditional SHAP values of the hours the interventional ones explain.

    Args:
        forecast (input_effects.Forecast): The model.
        rows (np.ndarray): The rows the average effects are taken over.
        told (np.ndarray): The places in rows of the hours explained.
        events (np.ndarray): Each of rows' event group.
        constants (_Constants): The run's constants.
        found (dict): The look-alikes of the last hours searched, by a
            fingerprint of those hours: for each group of explained hours,
            their places in told and what was found for them. Filled here,
            and shared by the kinds that learn from the same rows.

    Returns:
        np.ndarray: float64, one row per explained hour, one column per input.

    Raises:
        ValueError: If an explained hour has fewer than conditional_alike
            hours of other events among those searched.
    """
    # Its own random numbers, so the figures drawn before it do not depend on it
    rng = np.random.default_rng([constants.seed, 1])
    some = np.sort(rng.choice(len(rows), min(constants.conditional_hours, len(rows)),
                              replace=False))
    others, explained = rows[some], rows[told]
    # Hours of the same event would nearly give the answer away
    apart = events[told][:, None] != events[some][None, :]
    # The four pair kinds read the same rows, and so do the four single-contract kinds: the
    # slow search is done for the first of each alone
    key = hashlib.sha256(explained.tobytes() + others.tobytes() + apart.tobytes()).hexdigest()
    if key not in found:
        found.clear()
        # Each group of hours gets random orders of its own: with one set for every hour, the
        # luck of those few orders would move a column's whole row of dots
        groups = np.array_split(rng.permutation(len(told)),
                                math.ceil(len(told) / constants.conditional_group))
        # The hours most like each one explained, for every set of columns shown
        found[key] = [(group, input_effects.look_alikes(
            explained[group], others, apart[group], constants.conditional_walks,
            constants.conditional_alike, constants.conditional_ridge, rng)) for group in groups]
    pushes = np.empty(explained.shape)
    for group, alike in found[key]:
        # What each column pushed the forecast by, with what it says about the columns not shown
        pushes[group] = input_effects.conditional_shap_values(
            forecast, explained[group], others, apart[group], alike)
    return pushes


def _input_effects(shares: tuple[tuple[str, float], ...], model: Any, training: _TrainingSet,
                   constants: _Constants, found: dict) -> tuple[tuple, tuple, tuple]:
    """
    Work out what each input column does to a final model's own forecast.

    That is the chance that a pair pays or, for a single-contract model, that
    the contract settles YES.
    The standard deviations and correlations come from every training row; the
    average effects from effect_rows of them, and both types of SHAP value
    from shap_rows of those, all picked with the run's seed.

    Args:
        shares (tuple): Every column's weight, heaviest first (_shares).
        model (Any): The fitted model (of a single-contract kind, the model
            inside its pair forecaster).
        training (_TrainingSet): Its training rows.
        constants (_Constants): The run's constants.
        found (dict): The look-alike hours found for an earlier kind
            (_conditional_pushes).

    Returns:
        tuple[tuple, tuple, tuple]: The backtester's ModelResults.input_effects,
            ModelResults.shap and ModelResults.conditional_shap entries for
            this model.

    Raises:
        ValueError: If the model gave a forecast that is not a number, which
            the results have no place for, or an hour has too few hours of
            other events to be compared with.
    """
    columns = (_reshaped_names(training.plan.columns, training.unit) if constants.reshaped_inputs
               else training.plan.columns)
    inputs, forecast = _reads_its_columns(model, training, constants)
    # How far each column usually strays from its average, and which move together
    spreads, correlations = input_effects.spreads_and_correlations(inputs)
    rng = np.random.default_rng(constants.seed)
    places = np.sort(rng.choice(len(inputs), min(constants.effect_rows, len(inputs)),
                                replace=False))
    rows = inputs[places]
    # Each column moved up by one standard deviation, alone and with the others
    moved = dict(zip(columns, input_effects.average_effects(
        forecast, rows, spreads, correlations), strict=True))
    told = np.sort(rng.choice(len(rows), min(constants.shap_rows, len(rows)), replace=False))
    # What each column pushed each of these rows' forecasts by
    pushes = input_effects.shap_values(forecast, rows[told], rows, constants.shap_walks, rng)
    together = _conditional_pushes(forecast, rows, told, training.events[places], constants, found)
    if not (np.isfinite(pushes).all() and np.isfinite(together).all()):
        raise ValueError("the model gave a forecast that is not a number")
    return (tuple((name, share, *moved[name]) for name, share in shares),
            _dots(columns, rows[told], pushes, constants),
            _dots(columns, rows[told], together, constants))


def _read_effects(pconn: sqlite3.Connection, kind: str
                  ) -> tuple[str, str, tuple, tuple, tuple] | None:
    """
    Read one kind's kept input effects from the forecasts file.

    Args:
        pconn (sqlite3.Connection): The forecasts file.
        kind (str): The kind.

    Returns:
        tuple | None: (the model's key, how they were worked out, the effects,
            the interventional SHAP values, the conditional ones), in the
            shapes of _input_effects. Returns None if the file holds none, or
            holds figures another _INPUT_EFFECTS_VERSION wrote, which may be
            laid out differently.
    """
    if pconn.execute("SELECT 1 FROM sqlite_master WHERE name = 'input_effects'").fetchone() is None:
        return None
    found = pconn.execute("SELECT key, method, effects, shap FROM input_effects WHERE kind = ?",
                          (kind,)).fetchone()
    # The method starts with the version (_effects_method), which says how the rest is laid out
    if found is None or not found[1].startswith(f"{_INPUT_EFFECTS_VERSION} "):
        return None
    key, method, effects, both = found
    shap, conditional = (
        tuple((name, tuple(tuple(dot) for dot in dots)) for name, dots in columns)
        for columns in json.loads(both))
    return (key, method, tuple(tuple(entry) for entry in json.loads(effects)), shap, conditional)


def _keep_effects(pconn: sqlite3.Connection, kind: str, key: str, given: tuple | None,
                  file: Path, training: _TrainingSet, constants: _Constants, found: dict
                  ) -> tuple[tuple, tuple, tuple]:
    """
    Give one final model's input effects, worked out only when the forecasts file has none for it.

    They only feed the Models page, so a failure is logged and leaves them
    out: the model itself is kept. A single-contract kind's explain the
    single-contract model itself, over its own training rows.

    Args:
        pconn (sqlite3.Connection): The forecasts file being built.
        kind (str): The kind.
        key (str): The final model's key.
        given (tuple | None): (the model, its _shares) when this run has just
            trained it, of a single-contract kind the model inside its pair
            forecaster; None reads a kept model back from its file.
        file (Path): The final model's file.
        training (_TrainingSet): Its training rows (single contracts' for a
            single-contract kind).
        constants (_Constants): The run's constants.
        found (dict): The look-alike hours found for an earlier kind
            (_conditional_pushes).

    Returns:
        tuple[tuple, tuple, tuple]: As _input_effects gives them; ((), (), ())
            when they could not be worked out.
    """
    try:
        method = _effects_method(constants)
        kept = _read_effects(pconn, kind)
        if kept is not None and kept[:2] == (key, method):
            return kept[2:]
        began = time.monotonic()
        if given is None:
            import joblib
            model = _single_contract_model(joblib.load(file)["model"])
            given = model, _shares(config.model_family(kind), model, training, constants)
        effects, shap, conditional = _input_effects(given[1], given[0], training, constants, found)
        pconn.execute("INSERT OR REPLACE INTO input_effects VALUES (?, ?, ?, ?, ?)",
                      (kind, key, method, json.dumps(effects),
                       json.dumps([shap, conditional])))
        logger.info("Model training: %s input effects worked out: %d columns, %.1f s",
                    config.MODEL_NAMES[kind], len(effects), time.monotonic() - began)
        return effects, shap, conditional
    except Exception as exc:
        logger.warning("Model training: %s input effects failed, so the Models page has none "
                       "for it: %s", config.MODEL_NAMES[kind], _one_line(exc))
        return (), (), ()


# ── Files ──────────────────────────────────────────────────────────────────────

def _process_has_ended(pid: int) -> bool:
    """
    Whether a process number belongs to no running process.

    Sends the process nothing (signal 0 only asks whether it exists).

    Args:
        pid (int): The process number.

    Returns:
        bool: True only when the system answers that no such process exists.
    """
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except (OSError, OverflowError):
        return False
    return False


def _remove_dead_temporaries(folder: Path) -> None:
    """
    Remove the temporary files of training runs that were stopped before they could.

    Every file a run writes whole (the forecasts file, a month model, the
    manifest) is first written as ".<its name>.<process id>.tmp" beside
    where it goes, and a final model as ".<kind>.joblib.<process id>.tmp"
    (its name waits on its SHA-256); a run stopped outright (a memory
    guard's kill, say) leaves it behind. Each such file in this folder
    whose process has ended is removed; one whose process may still run is
    left, and so is every file of any other name, since a folder named by
    --out may hold files of other programs.

    Args:
        folder (Path): The models folder, or its month models' folder.
    """
    # The names of the files a run writes whole: the forecasts file, the
    # manifest, a final model before its name is known, and a month model
    # (_month_file's "<kind>-<YYYY-MM>-<first 16 hex digits of its key>.joblib")
    own = {config.MODEL_PREDICTIONS_FILENAME, config.MODEL_MANIFEST_FILENAME,
           *(f"{kind}.joblib" for kind in config.MODEL_FILE_KINDS)}
    month_model = re.compile(
        "(?:" + "|".join(re.escape(kind) for kind in config.MODEL_FILE_KINDS
                         if kind != config.MODEL_AVERAGE_KIND) + ")"
        r"-[0-9]{4}-[0-9]{2}-[0-9a-f]{16}\.joblib")
    for path in folder.glob(".*.tmp"):
        match = _TEMPORARY_NAME.fullmatch(path.name)
        if (match is None or match["pid"].startswith("0") or not path.is_file()
                or (match["name"] not in own
                    and month_model.fullmatch(match["name"]) is None)):
            continue
        number = int(match["pid"])
        if number == os.getpid():
            continue
        if _process_has_ended(number):
            with contextlib.suppress(OSError):
                path.unlink()
                logger.info("Model training: removed %s, left by a run that was stopped",
                            path.name)


@contextlib.contextmanager
def _models_folder_lock(out_dir: Path):
    """
    Hold the models folder for one training run, or refuse at once if another run holds it.

    Two runs writing one folder at once would each replace the forecasts
    file and the manifest with their own, so one run's manifest entries
    could be lost. The lock is an flock on _LOCK_NAME in the folder, taken
    without waiting and given back when the block ends (or the process
    does).

    Args:
        out_dir (Path): The models folder (it must exist).

    Yields:
        None: While the lock is held.

    Raises:
        ModelLabError: If another training run holds the folder.
    """
    path = out_dir / _LOCK_NAME
    handle = path.open("ab")
    try:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ModelLabError(f"another training run is writing {out_dir} (it holds "
                                f"{path.name}); run again once it has finished") from None
        yield
    finally:
        handle.close()


def _sha256_of(path: Path) -> str:
    """
    The SHA-256 of a file's bytes, read in pieces.

    Args:
        path (Path): The file.

    Returns:
        str: 64 lower-case hex digits.
    """
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _fsync(path: Path) -> None:
    """
    Make sure a file's bytes are on the disk before it is renamed into place.

    Args:
        path (Path): The file.
    """
    with path.open("rb") as handle:
        os.fsync(handle.fileno())


def _month_file(out_dir: Path, kind: str, month: date, key: str) -> Path:
    """
    Where a month's model is kept.

    Args:
        out_dir (Path): The models folder.
        kind (str): The kind.
        month (date): The month's first day.
        key (str): The model's key.

    Returns:
        Path: out_dir / config.MODEL_WALK_FORWARD_DIRNAME /
            "<kind>-<YYYY-MM>-<first 16 hex digits of key>.joblib".
    """
    return (out_dir / config.MODEL_WALK_FORWARD_DIRNAME
            / f"{kind}-{_month_text(month)}-{key[:16]}.joblib")


def _dump(payload: dict, target: Path) -> str:
    """
    Write a model file whole: to a temporary name beside it, then renamed over it.

    Args:
        payload (dict): What the file holds.
        target (Path): Where it goes.

    Returns:
        str: The file's SHA-256.
    """
    import joblib
    temporary = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    try:
        joblib.dump(payload, temporary)
        _fsync(temporary)
        digest = _sha256_of(temporary)
        os.replace(temporary, target)
    except BaseException:
        with contextlib.suppress(OSError):
            temporary.unlink()
        raise
    return digest


def _load_month_model(path: Path, kind: str, key: str) -> dict | None:
    """
    Load a kept month model's file, when it is one of this format, kind and key.

    Args:
        path (Path): The month model's file.
        kind (str): The kind it must hold.
        key (str): The key it must hold.

    Returns:
        dict | None: What the file holds: "model" (the fitted model),
            "picked" (the settings picked for it) and "trained_at" among the
            rest. Returns None if the file is missing, cannot be read, or
            holds another format, kind or key.
    """
    import joblib
    try:
        payload = joblib.load(path)
    except Exception as exc:
        logger.info("Model training: cannot read %s (%s); training it again", path.name,
                    _one_line(exc))
        return None
    if not (isinstance(payload, dict) and payload.get("format") == config.MODEL_FILE_FORMAT
            and payload.get("kind") == kind and payload.get("key") == key
            and payload.get("model") is not None):
        return None
    return payload


def _final_file_name(kind: str, trained_at: datetime, digest: str) -> str:
    """
    Name a final model file by config.MODEL_FILE_PATTERN, and check the name.

    Args:
        kind (str): The kind.
        trained_at (datetime): When it was trained, in UTC.
        digest (str): The file's SHA-256.

    Returns:
        str: "<kind>-<YYYYMMDDTHHMMSSZ>-<first 8 hex digits of digest>.joblib".

    Raises:
        ModelLabError: If the name does not match config.MODEL_FILE_PATTERN
            with this kind and digest, or config.ModelPin refuses it.
    """
    name = f"{kind}-{trained_at.astimezone(UTC):%Y%m%dT%H%M%SZ}-{digest[:8]}.joblib"
    match = config.MODEL_FILE_PATTERN.fullmatch(name)
    if match is None or match["kind"] != kind or match["prefix"] != digest[:8]:
        raise ModelLabError(f"the final model file name {name!r} does not match "
                            "config.MODEL_FILE_PATTERN")
    try:
        # A live run names its model by a pin; every file written here must be one it can name
        config.ModelPin(kind=kind, file=name, digest=digest)
    except ValueError as exc:
        raise ModelLabError(f"a model pin cannot name {name!r} ({exc})") from exc
    return name


def _write_final_model(out_dir: Path, kind: str, payload: dict, trained_at: datetime
                       ) -> tuple[str, str]:
    """
    Write a kind's final model file, named by its moment and the SHA-256 of its bytes.

    The payload is written to a temporary name in the models folder, its
    bytes are hashed, and it is renamed to its final name in one step.

    Args:
        out_dir (Path): The models folder.
        kind (str): The kind.
        payload (dict): What the file holds.
        trained_at (datetime): When it was trained, in UTC.

    Returns:
        tuple[str, str]: The file's bare name and its SHA-256.
    """
    import joblib
    temporary = out_dir / f".{kind}.joblib.{os.getpid()}.tmp"
    try:
        joblib.dump(payload, temporary)
        _fsync(temporary)
        digest = _sha256_of(temporary)
        name = _final_file_name(kind, trained_at, digest)
        os.replace(temporary, out_dir / name)
    except BaseException:
        with contextlib.suppress(OSError):
            temporary.unlink()
        raise
    return name, digest


def _add_to_manifest(out_dir: Path, entries: list[config.ModelEntry]) -> Path:
    """
    Add final model files' entries to the models folder's manifest, keeping every entry it holds.

    The manifest (config.MODEL_MANIFEST_FILENAME) is a JSON object
    {"format": config.MODEL_MANIFEST_FORMAT, "models": [entry, ...]}, each
    entry config.model_entry_to_json's object, oldest first. An entry is
    added only when no entry names the same file and digest. It is written
    to a temporary file and renamed over the old one in one step. A
    manifest that cannot be read, or is not of this format, is first moved
    aside under a name no file has, "<name>.unreadable-<UTC time>-<process
    id>" (with "-2", "-3", ... after it when that is taken), so no earlier
    unreadable copy is ever written over, and a new
    one is started, with one WARNING; when it cannot be moved aside,
    nothing is written and the run fails, so its entries are never lost.

    Args:
        out_dir (Path): The models folder.
        entries (list[config.ModelEntry]): The entries to add.

    Returns:
        Path: The manifest's path.

    Raises:
        ModelLabError: If an unreadable manifest cannot be moved aside.
    """
    target = out_dir / config.MODEL_MANIFEST_FILENAME
    listed: list = []
    if target.exists():
        try:
            held = json.loads(target.read_text(encoding="utf-8"))
            if not (isinstance(held, dict) and held.get("format") == config.MODEL_MANIFEST_FORMAT
                    and isinstance(held.get("models"), list)):
                raise ValueError("it is not a model manifest of this format")
            listed = held["models"]
        except (OSError, ValueError, RecursionError) as exc:
            stamp = f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}-{os.getpid()}"
            aside = target.with_name(f"{target.name}.unreadable-{stamp}")
            number = 1
            # A name no earlier copy has (the folder's lock keeps other runs out)
            while aside.exists() or aside.is_symlink():
                number += 1
                aside = target.with_name(f"{target.name}.unreadable-{stamp}-{number}")
            try:
                os.replace(target, aside)
            except OSError as moved:
                raise ModelLabError(f"the manifest {target} cannot be read ({_one_line(exc)}) "
                                    f"and cannot be moved aside ({_one_line(moved)}), so no "
                                    "entry was added") from moved
            logger.warning("Model training: the manifest %s cannot be read (%s); it is kept as "
                           "%s and a new one is started", target, _one_line(exc), aside.name)
            listed = []
    present = {(entry.get("file"), entry.get("digest")) for entry in listed
               if isinstance(entry, dict)}
    added = False
    for entry in entries:
        if (entry.file, entry.digest) not in present:
            # The one form of a manifest entry
            listed.append(config.model_entry_to_json(entry))
            present.add((entry.file, entry.digest))
            added = True
    if added or not target.exists():
        temporary = target.with_name(f".{target.name}.{os.getpid()}.tmp")
        try:
            temporary.write_text(json.dumps({"format": config.MODEL_MANIFEST_FORMAT,
                                             "models": listed}, indent=1) + "\n",
                                 encoding="utf-8")
            _fsync(temporary)
            os.replace(temporary, target)
        except BaseException:
            with contextlib.suppress(OSError):
                temporary.unlink()
            raise
    return target


# ── The forecasts file ─────────────────────────────────────────────────────────

def _predictions_format(path: Path) -> str | None:
    """
    Read a forecasts file's format, without changing it.

    Args:
        path (Path): The file.

    Returns:
        str | None: Its meta table's format. Returns None if the file
            cannot be opened or read, or has no format row.
    """
    try:
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    except sqlite3.Error:
        return None
    try:
        row = conn.execute("SELECT value FROM meta WHERE key = ?",
                           (_PREDICTIONS_META_FORMAT,)).fetchone()
        return None if row is None else str(row[0])
    except sqlite3.Error:
        return None
    finally:
        conn.close()


def _saved_checksum(out_dir: Path) -> str | None:
    """
    Read the checksum the last training kept of its forecasts file.

    Args:
        out_dir (Path): The models folder.

    Returns:
        str | None: What the file says. Returns None if it is missing or
            cannot be read.
    """
    try:
        return (out_dir / config.MODEL_PREDICTIONS_CHECKSUM_FILENAME).read_text(
            encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        return None


def unfinished_change(forecasts: Path) -> bool:
    """
    Whether something SQLite would read as part of a forecasts file sits beside it.

    Another program leaves a journal or a log there while it changes the
    file, and for good when it is killed in the middle. SQLite reads it into
    any file of that name, so also into the new one a training puts there,
    where the file's checksum shows nothing. Training asks this itself, and
    new_models.py asks it of both files it may read the saved forecasts from.
    An empty one holds nothing: only reading a file that is in SQLite's
    write-ahead form leaves one.

    Args:
        forecasts (Path): The forecasts file; it need not exist.

    Returns:
        bool: True when there is one.
    """
    # Gone again since it was listed: the other program is done
    with contextlib.suppress(FileNotFoundError):
        # "-shm" is only an index to the log
        return any(side.stat().st_size for side in pair_db.files_beside(forecasts)
                   if not side.name.endswith("-shm"))
    return False


def damaged(path: Path) -> bool:
    """
    Whether some part of a SQLite file is damaged, though its first tables may still be read.

    It reads the whole file, a few seconds for the largest. A wrong number is
    no damage to SQLite: only the forecasts' checksum shows that.

    Args:
        path (Path): The file.

    Returns:
        bool: True when it is; False for a file that is missing or locked.
    """
    try:
        with contextlib.closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro",
                                                uri=True)) as conn:
            return conn.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok"
    except sqlite3.OperationalError:
        return False
    except (sqlite3.DatabaseError, UnicodeDecodeError):
        # The second is Python's, for damage in the name of a table or a column
        return True


def _refuse_unfinished_change(forecasts: Path) -> None:
    """
    Stop the training while another program's change sits beside the forecasts file.

    Asked before the training starts and right before its new file takes the
    old one's place.

    Args:
        forecasts (Path): The forecasts file; it need not exist.

    Raises:
        ModelLabError: If there is one, with what to do about it.
    """
    # Listed before the look: what is beside the file can be gone a moment later
    names = " and ".join(side.name for side in pair_db.files_beside(forecasts))
    if names and unfinished_change(forecasts):
        raise ModelLabError(
            f"Another program is changing {forecasts}, or was stopped in the middle of it, and "
            "its change would be read into the new forecasts. Close that program and train "
            f"again. If you still find {names} beside it, delete that first, and keep the "
            "forecasts file: the training checks it")


def _start_predictions(out_dir: Path) -> tuple[sqlite3.Connection, Path, bool]:
    """
    Start building the forecasts file: a temporary copy of the old one, or a new file.

    The old file is carried over when it is exactly as the last training left
    it (its checksum, kept beside it, still matches), whole and of this format:
    a number that changed on the disk would otherwise be kept by every later
    run, since nothing else checks a saved forecast against its model. Its kept
    forecasts and month records then carry over; its test_rows table is
    renamed old_test_rows, for comparing each row's fingerprint, and a new,
    empty test_rows is made. Otherwise the build starts from empty tables.
    Either way the yardstick's two tables are there and empty, and the tables
    of the month models' checks, of the settings picked and of the input
    columns' effects are there, with what a carried-over file held.

    So are the four tables the single-contract models fill, when a run trains
    any: their two of forecasts with what the old file held, the tested
    contracts' empty, and the tested contracts' hours renamed and made new as
    test_rows is. Each of these nine is added to a file that lacks it.
    SQLite's journal is off: on any failure the whole temporary file is
    thrown away.

    Args:
        out_dir (Path): The models folder.

    Returns:
        tuple[sqlite3.Connection, Path, bool]: The connection, the
            temporary file, and whether the old file was carried over.

    Raises:
        ModelLabError: If another program's change to the old file is unfinished.
    """
    target = out_dir / config.MODEL_PREDICTIONS_FILENAME
    _refuse_unfinished_change(target)
    temporary = out_dir / f".{target.name}.{os.getpid()}.tmp"
    with contextlib.suppress(FileNotFoundError):
        temporary.unlink()
    carried = False
    if target.is_file():
        try:
            shutil.copyfile(target, temporary)
        except OSError as exc:
            # The disk no longer gives the file back, say. If it was the copy that could not
            # be written, writing the new file fails too
            logger.warning("Model training: %s could not be copied (%s); every forecast is made "
                           "again from the months' models, and every final model is trained "
                           "again", target, exc)
        else:
            # The copy is what this run would use, so the copy is what is checked
            if _sha256_of(temporary) != _saved_checksum(out_dir):
                logger.warning("Model training: %s is not as the last training left it, or no "
                               "checksum of it was kept; every forecast is made again from the "
                               "months' models, and every final model is trained again", target)
            elif damaged(temporary):
                # The checksum of a file that was damaged before it was taken matches
                logger.warning("Model training: %s is damaged; every forecast is made again from "
                               "the months' models, and every final model is trained again",
                               target)
            elif _predictions_format(temporary) == config.MODEL_PREDICTIONS_FORMAT:
                carried = True
            else:
                logger.info("Model training: %s is not a forecasts file of format %s; it is "
                            "built again from nothing", target, config.MODEL_PREDICTIONS_FORMAT)
        if not carried:
            with contextlib.suppress(FileNotFoundError):
                temporary.unlink()
    conn = sqlite3.connect(temporary)
    conn.execute("PRAGMA journal_mode = OFF")
    conn.execute("PRAGMA synchronous = OFF")
    if carried:
        conn.execute("DROP TABLE IF EXISTS old_test_rows")
        conn.execute("ALTER TABLE test_rows RENAME TO old_test_rows")
    else:
        for statement in _PREDICTIONS_TABLES:
            conn.execute(statement)
        conn.execute(_TEST_ROWS_TABLE.replace("CREATE TABLE test_rows",
                                              "CREATE TABLE old_test_rows"))
    conn.execute(_TEST_ROWS_TABLE)
    for statement in (*_YARDSTICK_TABLES, _MONTH_CHECKS_TABLE, _MONTH_PICKS_TABLE,
                      _INPUT_EFFECTS_TABLE, *_CONTRACT_TABLES):
        conn.execute(statement)
    conn.execute("DROP TABLE IF EXISTS old_contract_test_rows")
    # Made first where the old file has none: a missing table cannot be renamed
    conn.execute(_CONTRACT_TEST_ROWS_TABLE)
    conn.execute("ALTER TABLE contract_test_rows RENAME TO old_contract_test_rows")
    conn.execute(_CONTRACT_TEST_ROWS_TABLE)
    # Filled afresh by every run, from the pair database
    for table in ("month_k", "pair_facts", "tested_contracts"):
        conn.execute(f"DELETE FROM {table}")
    conn.commit()
    return conn, temporary, carried


def _open_predictions(predictions_file: Path | str) -> sqlite3.Connection:
    """
    Open a forecasts file for reading only, after checking its format.

    Args:
        predictions_file (Path | str): The file.

    Returns:
        sqlite3.Connection: A read-only connection; the caller closes it.

    Raises:
        ModelLabError: If the file is missing or not a forecasts file of
            config.MODEL_PREDICTIONS_FORMAT, or SQLite cannot read it (its
            own error, which says whether the file is damaged or only
            locked, is then the cause).
    """
    path = Path(predictions_file)
    if not path.is_file():
        raise ModelLabError(f"no forecasts file at {path}")
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        row = conn.execute("SELECT value FROM meta WHERE key = ?",
                           (_PREDICTIONS_META_FORMAT,)).fetchone()
        found = None if row is None else str(row[0])
        if found != config.MODEL_PREDICTIONS_FORMAT:
            raise ModelLabError(f"{path} is not a forecasts file of format "
                                f"{config.MODEL_PREDICTIONS_FORMAT} (it holds {found!r})")
    except BaseException as exc:
        conn.close()
        if isinstance(exc, sqlite3.Error):
            raise ModelLabError(f"the forecasts file {path} cannot be read ({exc})") from exc
        raise
    return conn


def daily_forecasts(predictions_file: Path | str, kind: str) -> dict[tuple[str, str, int], float]:
    """
    Read one kind's forecasts at each day's checkpoint hour, for every modelled pair of the database.

    The rows are the hourly row (buyable or not) of every modelled pair
    (every pair but the impossible ones, A YES with B NO) at each day's
    9am Pacific checkpoint (config.SCHEDULED_RUN) from the first tested
    month to the last day of data, each forecast by the model of the month
    it falls in; the database's pairs include those whose later deadline is
    still too recent to be a test pair, which no tested model learned from.
    The backtest's model replays read it (backtester._forecast_lookups,
    read once for both the Models tab's replays and those kept for the
    Backtest tab), for a held or new pair's forecast on a day.

    Args:
        predictions_file (Path | str): The forecasts file a training run wrote.
        kind (str): One of config.MODEL_FILE_KINDS.

    Returns:
        dict[tuple[str, str, int], float]: (ticker A, ticker B, the hour in
            Unix seconds) -> the forecast, tickers as the pair database
            orders them (A the earlier stated deadline); {} for a kind with
            no forecasts.

    Raises:
        ModelLabError: If the file is missing or not a forecasts file of this format.
    """
    conn = _open_predictions(predictions_file)
    try:
        return {(a, b, int(ts)): float(p) for a, b, ts, p in conn.execute(
            "SELECT f.ticker_a, f.ticker_b, f.ts, f.p FROM forecasts AS f "
            "JOIN test_rows AS t ON t.ticker_a = f.ticker_a AND t.ticker_b = f.ticker_b "
            "AND t.ts = f.ts WHERE f.kind = ? AND t.daily = 1", (kind,))}
    finally:
        conn.close()


def _row_set_test(row_set: str) -> str:
    """
    Write the condition a row set puts on the hours of test_rows or contract_test_rows.

    Args:
        row_set (str): "all" (the scores' fixed-rate sample) or "monday"
            (every Monday 9am Pacific checkpoint hour).

    Returns:
        str: The condition, for a query that names the table t.

    Raises:
        ValueError: If row_set is not one of config.MODEL_ROW_SETS.
    """
    if row_set not in config.MODEL_ROW_SETS:
        raise ValueError(f"row_set must be one of {config.MODEL_ROW_SETS}, got {row_set!r}")
    return "t.sampled = 1" if row_set == _ROW_SET_ALL else "t.monday = 1"


def scored_rows(predictions_file: Path | str, kind: str, start_ts: int, row_set: str
                ) -> ScoredRows:
    """
    Read one kind's forecasts for the test hours from a moment on, with what the scores need.

    The rows are test hours only: buyable hours of test pairs (pairs whose
    later stated deadline plus config.MODEL_LABEL_SETTLE_DAYS is on or
    before the last day of data), in the tested months, each forecast by
    its own month's model. Row set "all" gives the scores' fixed-rate
    sample of them (every one unless a month has more than
    config.MODEL_TEST_SAMPLE_ROWS); "monday" gives every one at a Monday
    9am Pacific checkpoint hour. Each comes with its pair's outcome, its
    break-even, its event group and its four asks as the database holds
    them, so the saved settings' own forecast can be worked out on the same
    rows without reading the database again. The backtest's views of the
    results (backtester._model_views) read it, once per kind and row set
    from the first From month on.

    Args:
        predictions_file (Path | str): The forecasts file a training run wrote.
        kind (str): One of config.MODEL_FILE_KINDS.
        start_ts (int): The first hour to read, in Unix seconds (a From
            month's first moment).
        row_set (str): "all" or "monday" (config.MODEL_ROW_SETS).

    Returns:
        ScoredRows: The rows, in (ticker A, ticker B, hour) order; empty
            arrays when there are none.

    Raises:
        ValueError: If row_set is not one of config.MODEL_ROW_SETS.
        ModelLabError: If the file is missing or not a forecasts file of this format.
    """
    which = _row_set_test(row_set)
    conn = _open_predictions(predictions_file)
    try:
        rows = conn.execute(
            f"""SELECT f.ticker_a, f.ticker_b, f.ts, f.p, t.pair_paid, t.break_even,
  t.event_group, t.a_yes_ask, t.a_no_ask, t.b_yes_ask, t.b_no_ask
FROM forecasts AS f
JOIN test_rows AS t ON t.ticker_a = f.ticker_a AND t.ticker_b = f.ticker_b AND t.ts = f.ts
WHERE f.kind = ? AND t.test = 1 AND {which} AND f.ts >= ?
ORDER BY f.ticker_a, f.ticker_b, f.ts""", (kind, int(start_ts))).fetchall()
    finally:
        conn.close()
    pair_number: dict[tuple[str, str], int] = {}
    group_number: dict[str, int] = {}
    pair = np.array([pair_number.setdefault((row[0], row[1]), len(pair_number)) for row in rows],
                    dtype=np.int64)
    group = np.array([group_number.setdefault(row[6], len(group_number)) for row in rows],
                     dtype=np.int64)

    def column(place: int) -> np.ndarray:
        """One column of the rows as float64, NaN where empty."""
        return np.array([np.nan if row[place] is None else row[place] for row in rows],
                        dtype=np.float64)

    return ScoredRows(
        tickers=tuple(pair_number), groups=tuple(group_number), pair=pair,
        ts=np.array([row[2] for row in rows], dtype=np.int64), p=column(3),
        paid=np.array([row[4] for row in rows], dtype=np.int8), break_even=column(5),
        group=group,
        asks=(np.stack([column(place) for place in range(7, 11)], axis=1) if rows
              else np.zeros((0, 4), dtype=np.float64)))


def contract_scored_rows(predictions_file: Path | str, kind: str, start_ts: int, row_set: str
                         ) -> ContractRows:
    """
    Read a single-contract kind's forecasts of contracts one at a time, from a moment on.

    The hours are those training kept to score such a kind on
    (contract_test_rows): quoted hours, in the tested months, of contracts
    whose own stated deadline plus config.MODEL_LABEL_SETTLE_DAYS is on or
    before the last day of data, in a pair or not. The backtest's views of the
    results read it beside scored_rows (backtester._single_contract_hours, for
    _model_views).

    Args:
        predictions_file (Path | str): The forecasts file a training run wrote.
        kind (str): One of config.MODEL_CONTRACT_KINDS.
        start_ts (int): The first hour to read, in Unix seconds (a From
            month's first moment).
        row_set (str): "all" (a fixed-rate sample of at most about
            config.MODEL_TEST_SAMPLE_CONTRACT_ROWS a month) or "monday" (every
            Monday 9am Pacific checkpoint hour), as config.MODEL_ROW_SETS
            names them.

    Returns:
        ContractRows: The hours, in (ticker, hour) order; empty arrays when
            there are none.

    Raises:
        ValueError: If row_set is not one of config.MODEL_ROW_SETS.
        ModelLabError: If the file is missing or not a forecasts file of this format.
        sqlite3.Error: If its tables cannot be read. It looks for none of them first,
            since the training run that made the kind's forecasts made them all.
    """
    which = _row_set_test(row_set)
    tickers: dict[str, int] = {}
    groups: dict[str, int] = {}
    conn = _open_predictions(predictions_file)
    try:
        # Names are numbered as they come, so only numbers are held for every hour
        rows = np.fromiter(
            ((tickers.setdefault(ticker, len(tickers)), ts, p, settled_yes, price,
              groups.setdefault(group, len(groups)))
             for ticker, ts, p, settled_yes, price, group in conn.execute(
                 f"""SELECT f.ticker, f.ts, f.p, c.settled_yes, t.price, c.event_group
FROM contract_forecasts AS f
JOIN contract_test_rows AS t ON t.ticker = f.ticker AND t.ts = f.ts
JOIN tested_contracts AS c ON c.ticker = f.ticker
WHERE f.kind = ? AND {which} AND f.ts >= ?
ORDER BY f.ticker, f.ts""", (kind, int(start_ts)))),
            dtype=np.dtype((np.float64, 6)))
    finally:
        conn.close()
    return ContractRows(
        tickers=tuple(tickers), groups=tuple(groups), contract=rows[:, 0].astype(np.int64),
        ts=rows[:, 1].astype(np.int64), p=rows[:, 2].copy(),
        settled_yes=rows[:, 3].astype(np.int8), price=rows[:, 4].copy(),
        group=rows[:, 5].astype(np.int64))


def leg_rows(predictions_file: Path | str, kind: str, start_ts: int, row_set: str) -> LegRows:
    """
    Read what a single-contract kind says of both contracts of each pair, for scored_rows' hours.

    Each contract comes with its own result and event group, where the file
    holds them, and Kalshi's price for it, from the pair's asks. The backtest's
    views of the results read it (backtester._single_contract_hours, for
    _model_views), to say how often the chance of a pair is the most a forecast
    may be and to score the kind on the contracts of the hours the saved rules
    allow.

    Args:
        predictions_file (Path | str): The forecasts file a training run wrote.
        kind (str): One of config.MODEL_CONTRACT_KINDS.
        start_ts (int): The first hour to read, in Unix seconds (a From
            month's first moment).
        row_set (str): "all" or "monday" (config.MODEL_ROW_SETS).

    Returns:
        LegRows: The rows, in (ticker A, ticker B, hour) order; empty arrays
            when there are none.

    Raises:
        ValueError: If row_set is not one of config.MODEL_ROW_SETS.
        ModelLabError: If the file is missing or not a forecasts file of this format.
        sqlite3.Error: If its tables cannot be read. It looks for none of them first,
            since the training run that made the kind's forecasts made them all.
    """
    # Loads scikit-learn, which no other reader of the forecasts file needs
    from . import model_wrappers
    which = _row_set_test(row_set)
    pairs: dict[tuple[str, str], int] = {}
    tickers: dict[str, int] = {}
    # A contract the file holds no result of has no event group either
    groups: dict[str | None, int] = {None: -1}
    conn = _open_predictions(predictions_file)
    try:
        rows = np.fromiter(
            ((pairs.setdefault((a, b), len(pairs)), ts, p_a, p_b,
              tickers.setdefault(a, len(tickers)), tickers.setdefault(b, len(tickers)),
              -1 if yes_a is None else yes_a, -1 if yes_b is None else yes_b,
              groups.setdefault(group_a, len(groups) - 1),
              groups.setdefault(group_b, len(groups) - 1), *asks)
             for a, b, ts, p_a, p_b, yes_a, group_a, yes_b, group_b, *asks in conn.execute(
                 f"""SELECT f.ticker_a, f.ticker_b, f.ts, f.p_a, f.p_b, a.settled_yes,
  a.event_group, b.settled_yes, b.event_group, t.a_yes_ask, t.a_no_ask, t.b_yes_ask, t.b_no_ask
FROM leg_forecasts AS f
JOIN test_rows AS t ON t.ticker_a = f.ticker_a AND t.ticker_b = f.ticker_b AND t.ts = f.ts
LEFT JOIN tested_contracts AS a ON a.ticker = f.ticker_a
LEFT JOIN tested_contracts AS b ON b.ticker = f.ticker_b
WHERE f.kind = ? AND t.test = 1 AND {which} AND f.ts >= ?
ORDER BY f.ticker_a, f.ticker_b, f.ts""", (kind, int(start_ts)))),
            dtype=np.dtype((np.float64, 14)))
    finally:
        conn.close()

    def both(place: int) -> np.ndarray:
        """Contract A's figure in every row, then contract B's, which is the column after it."""
        return np.concatenate([rows[:, place], rows[:, place + 1]])

    ts = rows[:, 1].astype(np.int64)
    return LegRows(
        tickers=tuple(pairs), pair=rows[:, 0].astype(np.int64), ts=ts,
        # As the kind's saved model makes a pair's chance of its two contracts'
        p=model_wrappers.pair_chance(rows[:, 2], rows[:, 3]),
        contracts=ContractRows(
            tickers=tuple(tickers), groups=tuple(groups)[1:], contract=both(4).astype(np.int64),
            ts=np.tile(ts, 2), p=both(2), settled_yes=both(6).astype(np.int8),
            # The price those models read of a contract, and a pair's mid spread is made of
            price=np.concatenate([model_wrappers.middle_price(rows[:, place], rows[:, place + 1])
                                  for place in (10, 12)]),
            group=both(8).astype(np.int64)))


def _live_run_hours(first: date, last: date) -> np.ndarray:
    """
    List the moments scheduled live runs start, over whole days in the schedule's own time zone.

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


def _first_tag(tags: str) -> str:
    """
    Give the tag the saved exclusions read: a contract's first, or "General" when it has none.

    Args:
        tags (str): The contract's tags, as a JSON list.

    Returns:
        str: The tag.
    """
    return (json.loads(tags) or ["General"])[0]


def _facts_from(rows: list[tuple]) -> PairFacts:
    """
    Lay the pair_facts table's rows out as PairFacts.

    Args:
        rows (list[tuple]): The rows, in ticker order, each starting with the
            columns _FACT_COLUMNS names; anything after them is left alone.

    Returns:
        PairFacts: The facts, one entry per row.
    """
    return PairFacts(
        tickers=tuple((row[0], row[1]) for row in rows),
        deadline_a=np.array([date.fromisoformat(row[2]).toordinal() for row in rows],
                            dtype=np.int64),
        deadline_b=np.array([date.fromisoformat(row[3]).toordinal() for row in rows],
                            dtype=np.int64),
        gap_days=np.array([row[4] for row in rows], dtype=np.int64),
        category_a=tuple(row[5] for row in rows),
        tag_a=tuple(_first_tag(row[6]) for row in rows),
        category_b=tuple(row[7] for row in rows),
        tag_b=tuple(_first_tag(row[8]) for row in rows))


def pair_facts(predictions_file: Path | str) -> PairFacts:
    """
    Read what the saved trading rules need to know about every test pair.

    The backtest reads it to score the forecasts only on the hours those
    rules allow (backtester._rows_under_rules), beside scored_rows, whose
    rows hold the prices.

    Args:
        predictions_file (Path | str): The forecasts file a training run wrote.

    Returns:
        PairFacts: Every pair with a test hour.

    Raises:
        ModelLabError: If the file is missing or not a forecasts file of this
            format, or was written before training kept the pairs' facts.
    """
    conn = _open_predictions(predictions_file)
    try:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'pair_facts'").fetchone():
            raise ModelLabError(f"{predictions_file} was written before training kept each "
                                "pair's facts; train again to add them")
        return _facts_from(conn.execute(
            f"SELECT {_FACT_COLUMNS} FROM pair_facts ORDER BY ticker_a, ticker_b").fetchall())
    finally:
        conn.close()


def yardstick_hours(predictions_file: Path | str, kinds: Iterable[str]) -> YardstickHours:
    """
    Read every test hour with each kind's forecast, its pair's facts and its month's own k.

    Unlike scored_rows it reads every test hour rather than a sample, and it
    adds what the saved rules need to say whether a live run could have
    bought the pair then. The backtest's yardstick reads it
    (backtester._model_yardstick), and so does scripts/model_accuracy_test.py.
    Rows are read a part at a time, so a long test needs only the finished
    arrays' memory.

    Args:
        predictions_file (Path | str): The forecasts file a training run wrote.
        kinds (Iterable[str]): The kinds whose forecasts to read.

    Returns:
        YardstickHours: The hours; every array empty when there are none.

    Raises:
        ModelLabError: If the file is missing or not a forecasts file of this
            format, was written before its yardstick tables were added, or
            lacks a test pair's facts or a tested month's k.
    """
    conn = _open_predictions(predictions_file)
    try:
        held = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
        if not {"month_k", "pair_facts"} <= held:
            raise ModelLabError(f"{predictions_file} was written before training kept each "
                                "month's k and each pair's facts; train again to add them")
        ks = {month: MonthlyK(float(k), gap, share, int(pairs), int(hours), why)
              for month, k, gap, share, pairs, hours, why in conn.execute(
                  "SELECT month, k, mean_gap, share_lost, pairs, hours, why_one FROM month_k")}
        facts = conn.execute(
            f"SELECT {_FACT_COLUMNS}, event_group, label_known_ts FROM pair_facts "
            "ORDER BY ticker_a, ticker_b").fetchall()
        number = {(row[0], row[1]): index for index, row in enumerate(facts)}
        groups = tuple(sorted({row[9] for row in facts}))
        group_number = {name: index for index, name in enumerate(groups)}
        # The table holds a k for every tested month, one with no test hour
        # included (the last, when the data ends on its first day), and the
        # final models' k beside them
        months = sorted(text for text in ks if text != _FINAL_LABEL)
        month_number = {text: index for index, text in enumerate(months)}
        size = conn.execute("SELECT COUNT(*) FROM test_rows WHERE test = 1").fetchone()[0]
        pair, ts, month = (np.empty(size, dtype=np.int64) for _ in range(3))
        paid = np.empty(size, dtype=np.int8)
        prices = np.empty((size, 5), dtype=np.float64)
        rows = conn.execute(
            "SELECT ticker_a, ticker_b, ts, month, pair_paid, break_even, a_yes_ask, a_no_ask, "
            "b_yes_ask, b_no_ask FROM test_rows WHERE test = 1 "
            "ORDER BY ticker_a, ticker_b, ts")
        try:
            for place, row in enumerate(rows):
                pair[place] = number[(row[0], row[1])]
                ts[place], month[place], paid[place] = row[2], month_number[row[3]], row[4]
                prices[place] = [np.nan if value is None else value for value in row[5:]]
            month_k = tuple(ks[text] for text in months)
        except KeyError as exc:
            raise ModelLabError(f"{predictions_file} holds no facts for {exc.args[0]!r}, "
                                "though it holds its test hours") from exc
        forecasts = {
            kind: np.fromiter(
                (math.nan if p is None else p for (p,) in conn.execute(
                    "SELECT f.p FROM test_rows AS t LEFT JOIN forecasts AS f ON f.kind = ? "
                    "AND f.ticker_a = t.ticker_a AND f.ticker_b = t.ticker_b AND f.ts = t.ts "
                    "WHERE t.test = 1 ORDER BY t.ticker_a, t.ticker_b, t.ts", (kind,))),
                dtype=np.float64, count=size)
            for kind in kinds}
    finally:
        conn.close()
    first_days = tuple(datetime.strptime(text, _MONTH_FORMAT).date() for text in months)
    live = np.zeros(size, dtype=bool)
    if size:
        # A UTC month can begin on the Pacific day before it
        live = np.isin(ts, _live_run_hours(first_days[0] - timedelta(days=1),
                                           _next_month(first_days[-1])))
    group = np.array([group_number[row[9]] for row in facts], dtype=np.int64)
    # Each pair's facts, under the same names as the fields here
    return YardstickHours(
        **vars(_facts_from(facts)), groups=groups, months=first_days, month_k=month_k,
        final_k=ks.get(_FINAL_LABEL),
        label_known_ts=np.array([row[10] for row in facts], dtype=np.int64),
        pair=pair, ts=ts, month=month, group=group[pair], live_run=live, paid=paid,
        break_even=prices[:, 0].copy(), asks=prices[:, 1:].copy(), forecasts=forecasts)


# ── A finished training run, read back from its forecasts file ─────────────────

def forecasts_belong_to(predictions_file: Path | str) -> tuple[dict[str, tuple[str, str]], str]:
    """
    Read which final models, and which pair database, a forecasts file was written with.

    The rerun of changed models only (new_models.py) uses it to tell whether
    the forecasts file is still the saved backtest's. The time of the
    training is left out on purpose: a training run that found nothing to
    train writes a new time beside the same models.

    Args:
        predictions_file (Path | str): The forecasts file a training run wrote.

    Returns:
        tuple[dict[str, tuple[str, str]], str]: Each kind with a final model
            -> (its file's bare name, that file's SHA-256), and the moment
            the pair database was built ("" when the file does not say).

    Raises:
        ModelLabError: If the file is missing or not of this format.
        sqlite3.Error: If its tables cannot be read.
    """
    conn = _open_predictions(predictions_file)
    try:
        models = {kind: (file, digest) for kind, file, digest in conn.execute(
            "SELECT kind, file, digest FROM finals")}
        row = conn.execute("SELECT value FROM meta WHERE key = ?",
                           (_PREDICTIONS_META_BUILT_AT,)).fetchone()
        return models, "" if row is None else str(row[0])
    finally:
        conn.close()


def settings_changed_since(predictions_file: Path | str) -> dict[str, tuple[int, int]]:
    """
    Tell which of the settings a forecasts file keeps have changed since it was written.

    The rerun of changed models only (new_models.py) uses it before it trains
    anything: each of them (_PREDICTIONS_META_SETTINGS) can change the results
    of a model that learned nothing new.

    Args:
        predictions_file (Path | str): The forecasts file a training run wrote.

    Returns:
        dict[str, tuple[int, int]]: Each one's config.py name -> its value
            then and now. One the file does not say (older code wrote none)
            is left out, and so is the limit on the pairs' scored hours when no
            month of the file reaches it, then or now. The limit on single
            contracts' hours never is: the file holds only the hours it let in.

    Raises:
        ModelLabError: If the file is missing or not of this format.
        sqlite3.Error: If its tables cannot be read.
    """
    conn = _open_predictions(predictions_file)
    try:
        then = {name: int(value) for name, value in conn.execute("SELECT key, value FROM meta")
                if name in _PREDICTIONS_META_SETTINGS}
        changed = {name: (was, getattr(config, name)) for name, was in then.items()
                   if was != getattr(config, name)}
        if _SAMPLE_SETTING in changed:
            busiest = max((hours for (hours,) in conn.execute(
                "SELECT COUNT(*) FROM test_rows WHERE test = 1 GROUP BY month")), default=0)
            if busiest <= min(changed[_SAMPLE_SETTING]):
                del changed[_SAMPLE_SETTING]
        return changed
    finally:
        conn.close()


def same_hours_differ(before: Path | str, after: Path | str) -> bool:
    """
    Tell whether two forecasts files were made from different numbers for one same hour.

    The rerun of changed models only (new_models.py) uses it to find a number
    of the pair database that changed though the database was not built again.
    Each file holds a fingerprint of what the database said of every hour of a
    pair it forecasts, and of every hour of a single contract it scores, and no
    setting of the training changes one. Hours that only one of the files holds
    are left out.

    Args:
        before (Path | str): The older forecasts file.
        after (Path | str): The newer one.

    Returns:
        bool: True when at least one hour in both has two fingerprints.

    Raises:
        ModelLabError: If a file is missing or not of this format.
        sqlite3.Error: If their tables cannot be read.
    """
    _open_predictions(before).close()
    conn = _open_predictions(after)
    try:
        # Read-only too: the connection above allows addresses, so this one keeps its mode
        conn.execute("ATTACH ? AS saved", (f"{Path(before).resolve().as_uri()}?mode=ro",))
        return any(
            conn.execute(
                f"SELECT 1 FROM {table} AS new JOIN saved.{table} AS old USING ({hour}) "
                "WHERE new.row_digest != old.row_digest LIMIT 1").fetchone() is not None
            for table, hour in (("test_rows", "ticker_a, ticker_b, ts"),
                                ("contract_test_rows", "ticker, ts")))
    finally:
        conn.close()


def run_from_file(predictions_file: Path | str, kinds: Iterable[str], *,
                  settle_dropped: dict[date, dict[str, int]],
                  changes: tuple[str, ...]) -> TrainingRun:
    """
    Rebuild what a finished training run handed the backtest, for some of its kinds, training nothing.

    The rerun of changed models only (new_models.py) works one saved model's
    results out again before it trains anything, to be sure that today's code
    and files still give the saved figures. Every table is worked out from
    the forecasts file by the functions the run itself used. Two things are
    not in that file and are handed in: the pairs left out of each month's
    training, and the names of the changes to training that were on.

    Args:
        predictions_file (Path | str): The forecasts file the run wrote.
        kinds (Iterable[str]): The kinds to read back, from
            config.MODEL_FILE_KINDS.
        settle_dropped (dict[date, dict[str, int]]): Keyword-only. The run's
            TrainingRun.settle_dropped.
        changes (tuple[str, ...]): Keyword-only. The run's TrainingRun.changes.

    Returns:
        TrainingRun: The run with those kinds alone. Every other kind of
            config.MODEL_KINDS is listed as not trained, and with a
            single-contract kind among those asked for so is every other of
            config.MODEL_CONTRACT_KINDS, since the results' layout needs each
            of them in one list or the other. The fields that say what the run
            cost, and what it trained or reused, are left empty.

    Raises:
        ModelLabError: If the file is missing, is not of this format, or
            holds no final model of a kind asked for.
        sqlite3.Error: If its tables cannot be read.
        ValueError: If a value in it cannot be read, or one of config's
            training constants is out of range.
    """
    path = Path(predictions_file)
    kinds = set(kinds)
    asked = [kind for kind in config.MODEL_FILE_KINDS if kind in kinds]
    constants = _constants_now()
    conn = _open_predictions(path)
    try:
        meta = dict(conn.execute("SELECT key, value FROM meta"))
        finals = {row[0]: row[1:] for row in conn.execute(
            "SELECT kind, file, digest, trained_at, data_through, importance, key FROM finals")}
        parts: dict[str, dict] = {name: {} for name in (
            "entry_check", "calibration", "importance", "history", "month_checks",
            "input_effects", "shap", "conditional_shap", "picked")}
        final_models = []
        tested: tuple[date, ...] = ()
        for kind in asked:
            if kind not in finals:
                raise ModelLabError(f"{path} holds no {config.MODEL_NAMES[kind]} model")
            # What each month's model learned from, as the month's record holds it
            records = {datetime.strptime(month, _MONTH_FORMAT).date():
                       (int(pairs), int(events), int(calibration_events), bool(calibrated))
                       for month, pairs, events, calibration_events, calibrated in conn.execute(
                           "SELECT month, training_pairs, training_events, calibration_events, "
                           "calibrated FROM months WHERE kind = ? ORDER BY month", (kind,))}
            tested = tuple(records)
            history, slices, _pooled, _hours = _history_and_calibration(
                conn, kind, list(tested), records, constants)
            file, digest, stamp, through, importance, key = finals[kind]
            parts["history"][kind] = history
            if slices:
                parts["calibration"][kind] = slices
            columns = tuple((str(name), float(share)) for name, share in json.loads(importance))
            if columns:
                parts["importance"][kind] = columns
            kept = _read_effects(conn, kind)
            # The file still holds an older model's when measuring this one failed
            if kept is not None and kept[0] == key:
                (parts["input_effects"][kind], parts["shap"][kind],
                 parts["conditional_shap"][kind]) = kept[2:]
            parts["entry_check"][kind] = _entry_check(conn, kind)
            parts["month_checks"][kind] = _month_checks(conn, kind)
            picks = _month_picks(conn, kind)
            if picks:
                parts["picked"][kind] = picks
            final_models.append((
                kind, file, digest,
                datetime.strptime(stamp, config.MODEL_MOMENT_FORMAT).replace(tzinfo=UTC),
                date.fromisoformat(through)))
    finally:
        conn.close()
    # Results without a single-contract kind list none of the others either
    beside = (config.MODEL_CONTRACT_KINDS if any(map(config.is_contract_kind, asked)) else ())
    return TrainingRun(
        **parts, settle_dropped=settle_dropped, first_month=tested[0] if tested else None,
        data_through=date.fromisoformat(meta[_PREDICTIONS_META_DATA_THROUGH]),
        trained_at=datetime.strptime(meta[_PREDICTIONS_META_TRAINED_AT],
                                     config.MODEL_MOMENT_FORMAT).replace(tzinfo=UTC),
        final_models=tuple(final_models),
        not_trained={kind: f"{config.MODEL_NAMES[kind]} was not asked for"
                     for kind in (*config.MODEL_KINDS, *beside) if kind not in asked},
        out_dir=path.parent, predictions_file=path, tested_months=tested, changes=changes)


# ── One month's scored rows ────────────────────────────────────────────────────

@dataclass
class _MonthRows:
    """
    The rows a tested month's model forecasts: its test hours and its daily checkpoint hours.

    Every array has one entry per row, sorted by (pair, hour).

    Attributes:
        month (date): The month's first day.
        pair (np.ndarray): int64: the row's pair.
        ts (np.ndarray): int64: its hour.
        inputs (np.ndarray): float32: its full model input columns.
        break_even (np.ndarray): float64: its break-even price (NaN for none).
        buyable (np.ndarray): bool: whether the pair could be bought then.
        asks (np.ndarray): float64 (rows x 4): the four asks (_ASK_COLUMNS).
        test (np.ndarray): bool: a buyable hour of a test pair.
        daily (np.ndarray): bool: a daily checkpoint hour.
        monday (np.ndarray): bool: a Monday checkpoint hour.
        sampled (np.ndarray): bool: a test hour in the scores' sample.
        digest (list[str]): Each row's fingerprint.
    """
    month: date
    pair: np.ndarray
    ts: np.ndarray
    inputs: np.ndarray
    break_even: np.ndarray
    buyable: np.ndarray
    asks: np.ndarray
    test: np.ndarray
    daily: np.ndarray
    monday: np.ndarray
    sampled: np.ndarray
    digest: list[str]


def _checkpoints(first: date, last: date) -> list[tuple[int, bool]]:
    """
    Each day's checkpoint hour from one day to another: config.SCHEDULED_RUN's time, 9am Pacific.

    The hour is the scheduler's own clock rule (SCHEDULED_RUN.instant), so
    it follows the clock changes: 16:00 UTC in summer time and 17:00 UTC in
    winter time.

    Args:
        first (date): The first day.
        last (date): The last day, included.

    Returns:
        list[tuple[int, bool]]: (the hour in Unix seconds, whether the day
            is the schedule's weekday, Monday), one per day.
    """
    schedule = config.SCHEDULED_RUN
    out = []
    day = first
    while day <= last:
        # The scheduler's own rule for the day's run moment, so the hours match its clock
        out.append((int(schedule.instant(day).timestamp()), day.weekday() == schedule.weekday))
        day += timedelta(days=1)
    return out


def _month_rows(conn: sqlite3.Connection, db: _Database, month: date, test_pair: np.ndarray,
                constants: _Constants) -> _MonthRows:
    """
    Read a tested month's rows: every test hour, and every pair's daily checkpoint hours.

    Test hours are the buyable hours in the month of test pairs; checkpoint
    hours are each day's 9am Pacific hour in the month, up to the last day
    of data, of every modelled pair open then, buyable or not. A row that is
    both is held once with both flags. The scores' sample is the test hours
    whose row_draw is below min(1, test_sample_rows / the month's test hours).

    Args:
        conn (sqlite3.Connection): The pair database, read-only.
        db (_Database): The database's facts.
        month (date): The month's first day.
        test_pair (np.ndarray): bool by pair: whether it is a test pair.
        constants (_Constants): The run's constants.

    Returns:
        _MonthRows: The rows.
    """
    start_ts = _utc_ts(month)
    end_ts = _utc_ts(_next_month(month))
    pair_parts, ts_parts, snapshot_parts = [], [], []
    overlapping = np.flatnonzero(test_pair & (db.first_ts < end_ts) & (db.last_ts >= start_ts))
    for index in overlapping:
        ts, snapshots = _pair_rows(conn, int(db.pair_id[index]), start_ts=start_ts,
                                   end_ts=end_ts)
        if len(ts):
            pair_parts.append(np.full(len(ts), index, dtype=np.int64))
            ts_parts.append(ts)
            snapshot_parts.append(snapshots)
    test_count = sum(len(part) for part in ts_parts)
    last_day = min(_next_month(month) - timedelta(days=1), db.data_through)
    checkpoints = _checkpoints(month, last_day)
    monday_hours = {ts for ts, monday in checkpoints if monday}
    if checkpoints:
        hours = [ts for ts, _ in checkpoints]
        number = {int(pair_id): index for index, pair_id in enumerate(db.pair_id)}
        # Every pair's row at those hours, found through the time index
        found = conn.execute(
            f"SELECT pair_id, ts, {_snapshot_select()} FROM snapshots "
            f"WHERE ts IN ({', '.join('?' * len(hours))})", hours).fetchall()
        found = [row for row in found if int(row[0]) in number]
        if found:
            values = np.array([row[1:] for row in found], dtype=np.float64)
            pair_parts.append(np.array([number[int(row[0])] for row in found], dtype=np.int64))
            ts_parts.append(values[:, 0].astype(np.int64))
            snapshot_parts.append(values[:, 1:])
    width = len(pair_features.SNAPSHOT_COLUMNS)
    pair = np.concatenate(pair_parts) if pair_parts else np.zeros(0, dtype=np.int64)
    ts = np.concatenate(ts_parts) if ts_parts else np.zeros(0, dtype=np.int64)
    snapshots = (np.concatenate(snapshot_parts) if snapshot_parts
                 else np.zeros((0, width), dtype=np.float64))
    is_test = np.zeros(len(pair), dtype=bool)
    is_test[:test_count] = True
    # One row per (pair, hour): a checkpoint row that is also a test row is
    # kept once, as the test row, with the checkpoint flags set
    order = np.lexsort((~is_test, ts, pair))
    pair, ts, snapshots, is_test = pair[order], ts[order], snapshots[order], is_test[order]
    first = np.ones(len(pair), dtype=bool)
    if len(pair) > 1:
        first[1:] = (pair[1:] != pair[:-1]) | (ts[1:] != ts[:-1])
    pair, ts, snapshots, is_test = pair[first], ts[first], snapshots[first], is_test[first]
    checkpoint_hours = {hour for hour, _ in checkpoints}
    daily = np.array([int(hour) in checkpoint_hours for hour in ts], dtype=bool)
    monday = np.array([int(hour) in monday_hours for hour in ts], dtype=bool)
    rate = min(1.0, constants.test_sample_rows / test_count) if test_count else 1.0
    sampled = np.zeros(len(pair), dtype=bool)
    for place in np.flatnonzero(is_test):
        index = int(pair[place])
        sampled[place] = row_draw(db.ticker_a[index], db.ticker_b[index], int(ts[place])) < rate
    column = {name: place for place, name in enumerate(pair_features.SNAPSHOT_COLUMNS)}
    return _MonthRows(
        month=month, pair=pair, ts=ts, inputs=_inputs(db, pair, snapshots),
        break_even=snapshots[:, column[_BREAK_EVEN_COLUMN]].copy(),
        buyable=snapshots[:, column[_BUYABLE_COLUMN]] > 0.5,
        asks=snapshots[:, [column[name] for name in _ASK_COLUMNS]].copy(),
        test=is_test, daily=daily, monday=monday, sampled=sampled,
        digest=_row_digests(db.pair_signature, pair, snapshots))


@dataclass
class _ContractHours:
    """
    The hours of a tested month the single-contract models are scored on, one contract at a time.

    Every array but the first has one entry per row, sorted by (contract, hour).

    Attributes:
        month (date): The month's first day.
        tested (np.ndarray): int64: the month's tested contracts, as places in
            _Contracts, each once: one with no row here too.
        total (int): How many quoted hours of the month they have.
        contract (np.ndarray): int64: the row's contract.
        ts (np.ndarray): int64: its hour.
        inputs (np.ndarray): float32: its values, in _Contracts.columns' order.
        price (np.ndarray): float64: the middle of the contract's prices then.
        monday (np.ndarray): bool: a Monday checkpoint hour.
        sampled (np.ndarray): bool: an hour in the scores' sample.
        digest (list[str]): Each row's fingerprint.
    """
    month: date
    tested: np.ndarray
    total: int
    contract: np.ndarray
    ts: np.ndarray
    inputs: np.ndarray
    price: np.ndarray
    monday: np.ndarray
    sampled: np.ndarray
    digest: list[str]


def _contract_hours(conn: sqlite3.Connection, contracts: _Contracts, month: date,
                    data_through: date, constants: _Constants) -> _ContractHours:
    """
    Read the hours of a tested month that the single-contract models are scored on.

    A tested contract has a quoted hour in the month, and its own stated
    deadline plus the settle days is on or before the last day of data: the
    rule pairs are tested by. Without that wait, contracts that settled YES
    early would be scored before the ones that will settle NO.

    Two kinds of hour are kept: those in the scores' sample, whose stored draw
    is below min(1, test_sample_contract_rows / the month's quoted hours of
    those contracts), and those at a Monday checkpoint. The hours of the tested
    pairs need no row here: the forecasts file keeps both contracts' chances
    beside each pair's (leg_forecasts).

    Args:
        conn (sqlite3.Connection): The pair database, read-only.
        contracts (_Contracts): The single contracts' facts.
        month (date): The month's first day.
        data_through (date): The pair database's last day of data.
        constants (_Constants): The run's constants.

    Returns:
        _ContractHours: The hours.
    """
    start_ts, end_ts = _utc_ts(month), _utc_ts(_next_month(month))
    # Past the first, each condition only spares a search: a contract has no quoted hour
    # before its first one or after it settled
    asked = contracts.contract_id[
        (contracts.deadline + constants.settle_days <= data_through.toordinal())
        & (contracts.quoted_hours > 0) & (contracts.first_ts < end_ts)
        & (contracts.settled_ts > start_ts)]
    # Each contract's hours of the month, found through the table's own key
    where = ("FROM contract_hours WHERE contract_id IN (SELECT value FROM json_each(?)) "
             "AND ts >= ? AND ts < ?")
    given = (json.dumps(asked.tolist()), start_ts, end_ts)
    counts = conn.execute(f"SELECT contract_id, COUNT(*) {where} GROUP BY contract_id",
                          given).fetchall()
    total = sum(count for _, count in counts)
    rate = min(1.0, constants.test_sample_contract_rows / total) if total else 1.0
    last_day = min(_next_month(month) - timedelta(days=1), data_through)
    mondays = [ts for ts, monday in _checkpoints(month, last_day) if monday]
    columns = ", ".join(_quoted(name) for name in pair_features.CONTRACT_COLUMNS)
    rows = np.fromiter(conn.execute(
        f"SELECT contract_id, ts, draw, {columns} {where} "
        "AND (draw < ? OR ts IN (SELECT value FROM json_each(?))) ORDER BY contract_id, ts",
        (*given, rate, json.dumps(mondays))),
        dtype=np.dtype((np.float64, 3 + len(pair_features.CONTRACT_COLUMNS))))
    place = np.searchsorted(contracts.contract_id, rows[:, 0].astype(np.int64))
    ts, hourly = rows[:, 1].astype(np.int64), rows[:, 3:]
    return _ContractHours(
        month=month,
        tested=np.searchsorted(contracts.contract_id,
                               np.array([contract for contract, _ in counts], dtype=np.int64)),
        total=total, contract=place, ts=ts,
        inputs=np.concatenate([hourly.astype(np.float32), contracts.marks[place]], axis=1),
        price=_own_prices(hourly, contracts.columns), monday=np.isin(ts, mondays),
        sampled=rows[:, 2] < rate, digest=_row_digests(contracts.signature, place, hourly))


def _nullable(value: float) -> float | None:
    """
    A float as SQLite should store it: None (NULL) for NaN.

    Args:
        value (float): The value.

    Returns:
        float | None: The value, or None when it is not a number.
    """
    value = float(value)
    return None if math.isnan(value) else value


def _store_month_rows(pconn: sqlite3.Connection, db: _Database, rows: _MonthRows,
                      kinds: Iterable[str]) -> None:
    """
    Write a month's rows into test_rows, and drop every kept forecast of a row that changed.

    A row whose fingerprint differs from the one the old file held for the
    same pair and hour has its forecasts of every kind deleted, and its two
    contracts' with them, so it is forecast again.

    Args:
        pconn (sqlite3.Connection): The forecasts file being built.
        db (_Database): The database's facts.
        rows (_MonthRows): The month's rows.
        kinds (Iterable[str]): Every kind whose forecasts may be kept.
    """
    month = _month_text(rows.month)
    pconn.executemany(
        "INSERT INTO test_rows VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ((db.ticker_a[int(index)], db.ticker_b[int(index)], int(ts), month,
          db.groups[int(db.group[int(index)])], int(db.paid[int(index)]),
          _nullable(break_even), int(buyable), int(daily), int(monday), int(test), int(sampled),
          *(_nullable(ask) for ask in asks), digest)
         for index, ts, break_even, buyable, daily, monday, test, sampled, asks, digest in zip(
             rows.pair, rows.ts, rows.break_even, rows.buyable, rows.daily, rows.monday,
             rows.test, rows.sampled, rows.asks, rows.digest, strict=True)))
    old = {(a, b, int(ts)): digest for a, b, ts, digest in pconn.execute(
        "SELECT ticker_a, ticker_b, ts, row_digest FROM old_test_rows WHERE month = ?", (month,))}
    changed = [(db.ticker_a[int(index)], db.ticker_b[int(index)], int(ts))
               for index, ts, digest in zip(rows.pair, rows.ts, rows.digest, strict=True)
               if old.get((db.ticker_a[int(index)], db.ticker_b[int(index)], int(ts)),
                          digest) != digest]
    for kind in kinds:
        for table in ("forecasts", "leg_forecasts"):
            pconn.executemany(
                f"DELETE FROM {table} WHERE kind = ? AND ticker_a = ? AND ticker_b = ? "
                "AND ts = ?", ((kind, *key) for key in changed))


def _store_contract_hours(pconn: sqlite3.Connection, contracts: _Contracts,
                          hours: _ContractHours, kinds: Iterable[str]) -> None:
    """
    Write a month's tested contracts and hours, and drop each kept forecast of an hour that changed.

    _store_month_rows' rule for the single contracts' own hours.

    Args:
        pconn (sqlite3.Connection): The forecasts file being built.
        contracts (_Contracts): The single contracts' facts.
        hours (_ContractHours): The month's hours.
        kinds (Iterable[str]): Every kind whose forecasts of them may be kept.
    """
    month = _month_text(hours.month)
    pconn.executemany(
        "INSERT OR REPLACE INTO tested_contracts VALUES (?, ?, ?)",
        ((contracts.ticker[place], int(contracts.settled_yes[place]),
          contracts.groups[int(contracts.group[place])]) for place in hours.tested.tolist()))
    pconn.executemany(
        "INSERT INTO contract_test_rows VALUES (?, ?, ?, ?, ?, ?, ?)",
        ((contracts.ticker[int(place)], int(ts), month, float(price), int(monday), int(sampled),
          digest) for place, ts, price, monday, sampled, digest in zip(
              hours.contract, hours.ts, hours.price, hours.monday, hours.sampled, hours.digest,
              strict=True)))
    changed = pconn.execute(
        "SELECT t.ticker, t.ts FROM contract_test_rows AS t JOIN old_contract_test_rows AS o "
        "ON o.ticker = t.ticker AND o.ts = t.ts "
        "WHERE t.month = ? AND o.row_digest != t.row_digest", (month,)).fetchall()
    for kind in kinds:
        pconn.executemany(
            "DELETE FROM contract_forecasts WHERE kind = ? AND ticker = ? AND ts = ?",
            ((kind, *key) for key in changed))


def _store_month_k(pconn: sqlite3.Connection, label: str, found: MonthlyK) -> None:
    """
    Keep the k one set of training pairs gave, and say it in the log.

    Args:
        pconn (sqlite3.Connection): The forecasts file being built.
        label (str): The tested month (YYYY-MM), or _FINAL_LABEL.
        found (MonthlyK): Its k (_plan_k).
    """
    pconn.execute("INSERT OR REPLACE INTO month_k VALUES (?, ?, ?, ?, ?, ?, ?)",
                  (label, found.k, found.mean_gap, found.share_lost, found.pairs, found.hours,
                   found.why_one))
    logger.info("Model training: %s monthly k %.3f from %d pairs over %d hours%s", label,
                found.k, found.pairs, found.hours,
                f": {found.why_one}, so it is Kalshi's price" if found.why_one else
                f" (share lost {found.share_lost:.3f}, average gap {found.mean_gap:.3f})")


def _store_pair_facts(pconn: sqlite3.Connection, db: _Database, pairs: Iterable[int]) -> None:
    """
    Keep what the saved rules need to know of each pair with a test hour.

    Args:
        pconn (sqlite3.Connection): The forecasts file being built.
        db (_Database): The database's facts.
        pairs (Iterable[int]): The pairs, each once.
    """
    pconn.executemany(
        "INSERT INTO pair_facts VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ((db.ticker_a[index], db.ticker_b[index],
          date.fromordinal(int(db.deadline_a[index])).isoformat(),
          date.fromordinal(int(db.deadline_b[index])).isoformat(), int(db.gap_days[index]),
          db.groups[int(db.group[index])], db.category_a[index], db.tags_a[index],
          db.category_b[index], db.tags_b[index], int(db.label_known_ts[index]))
         for index in pairs))


def _unscored(pconn: sqlite3.Connection, db: _Database, rows: _MonthRows, kind: str, key: str
              ) -> np.ndarray:
    """
    Find a month's rows that hold no forecast of a kind made by the month model of a given key.

    A forecast made under another key (an earlier model of the month) does
    not count: the row is forecast again, and the old forecast replaced.

    Args:
        pconn (sqlite3.Connection): The forecasts file being built.
        db (_Database): The database's facts.
        rows (_MonthRows): The month's rows.
        kind (str): The kind.
        key (str): The month model's key.

    Returns:
        np.ndarray: int64 places in rows of the rows with no such forecast.
    """
    have = {(a, b, int(ts)) for a, b, ts in pconn.execute(
        "SELECT t.ticker_a, t.ticker_b, t.ts FROM test_rows AS t WHERE t.month = ? AND EXISTS "
        "(SELECT 1 FROM forecasts AS f WHERE f.kind = ? AND f.key = ? "
        "AND f.ticker_a = t.ticker_a AND f.ticker_b = t.ticker_b AND f.ts = t.ts)",
        (_month_text(rows.month), kind, key))}
    return np.array([place for place, (index, ts) in enumerate(zip(rows.pair, rows.ts,
                                                                    strict=True))
                     if (db.ticker_a[int(index)], db.ticker_b[int(index)], int(ts)) not in have],
                    dtype=np.int64)


def _unscored_hours(pconn: sqlite3.Connection, contracts: _Contracts, hours: _ContractHours,
                    kind: str, key: str) -> np.ndarray:
    """
    Find a month's single-contract hours with no forecast of a kind made under a given key.

    _unscored's rule for the single contracts' own hours.

    Args:
        pconn (sqlite3.Connection): The forecasts file being built.
        contracts (_Contracts): The single contracts' facts.
        hours (_ContractHours): The month's hours.
        kind (str): The kind.
        key (str): The month model's key.

    Returns:
        np.ndarray: int64 places in hours of the hours with no such forecast.
    """
    have = {(ticker, int(ts)) for ticker, ts in pconn.execute(
        "SELECT t.ticker, t.ts FROM contract_test_rows AS t WHERE t.month = ? AND EXISTS "
        "(SELECT 1 FROM contract_forecasts AS f WHERE f.kind = ? AND f.key = ? "
        "AND f.ticker = t.ticker AND f.ts = t.ts)", (_month_text(hours.month), kind, key))}
    return np.array([place for place, (contract, ts) in enumerate(zip(hours.contract, hours.ts,
                                                                      strict=True))
                     if (contracts.ticker[int(contract)], int(ts)) not in have], dtype=np.int64)


def _store_forecasts(pconn: sqlite3.Connection, db: _Database, rows: _MonthRows,
                     places: np.ndarray, kind: str, key: str, p: np.ndarray) -> None:
    """
    Keep forecasts of a month's rows, each with its kind and its month model's key.

    Args:
        pconn (sqlite3.Connection): The forecasts file being built.
        db (_Database): The database's facts.
        rows (_MonthRows): The month's rows.
        places (np.ndarray): int64 places in rows of the rows forecast.
        kind (str): The kind.
        key (str): The month model's key.
        p (np.ndarray): float64 forecasts, one per place.
    """
    pconn.executemany(
        "INSERT OR REPLACE INTO forecasts VALUES (?, ?, ?, ?, ?, ?)",
        ((kind, db.ticker_a[int(rows.pair[place])], db.ticker_b[int(rows.pair[place])],
          int(rows.ts[place]), float(value), key)
         for place, value in zip(places, p, strict=True)))


def _store_leg_forecasts(pconn: sqlite3.Connection, db: _Database, rows: _MonthRows,
                         places: np.ndarray, kind: str, key: str, p_a: np.ndarray,
                         p_b: np.ndarray) -> None:
    """
    Keep, beside a single-contract kind's forecasts of pairs, the two chances each is made of.

    Args:
        pconn (sqlite3.Connection): The forecasts file being built.
        db (_Database): The database's facts.
        rows (_MonthRows): The month's rows.
        places (np.ndarray): int64 places in rows of the rows forecast.
        kind (str): The kind.
        key (str): The month model's key.
        p_a (np.ndarray): float64: each row's chance that contract A settles YES.
        p_b (np.ndarray): float64: each row's chance that contract B does.
    """
    pconn.executemany(
        "INSERT OR REPLACE INTO leg_forecasts VALUES (?, ?, ?, ?, ?, ?, ?)",
        ((kind, db.ticker_a[int(rows.pair[place])], db.ticker_b[int(rows.pair[place])],
          int(rows.ts[place]), float(one), float(other), key)
         for place, one, other in zip(places, p_a, p_b, strict=True)))


def _kept_forecasts(pconn: sqlite3.Connection, db: _Database, rows: _MonthRows,
                    places: np.ndarray, kind: str, key: str) -> np.ndarray:
    """
    Read back the forecasts a month's model made of some of the month's rows.

    Args:
        pconn (sqlite3.Connection): The forecasts file being built.
        db (_Database): The database's facts.
        rows (_MonthRows): The month's rows.
        places (np.ndarray): int64 places in rows of the rows wanted.
        kind (str): The kind.
        key (str): The month model's key. Every row wanted must have a
            forecast under it.

    Returns:
        np.ndarray: float64 forecasts, one per place.
    """
    kept = {(a, b, int(ts)): p for a, b, ts, p in pconn.execute(
        "SELECT f.ticker_a, f.ticker_b, f.ts, f.p FROM test_rows AS t JOIN forecasts AS f "
        "ON f.ticker_a = t.ticker_a AND f.ticker_b = t.ticker_b AND f.ts = t.ts "
        "WHERE t.month = ? AND f.kind = ? AND f.key = ?", (_month_text(rows.month), kind, key))}
    return np.array([kept[(db.ticker_a[int(rows.pair[place])], db.ticker_b[int(rows.pair[place])],
                           int(rows.ts[place]))] for place in places], dtype=np.float64)


def _learned_scores(p: np.ndarray, training: _TrainingSet, db: _Database, learned: np.ndarray
                    ) -> tuple:
    """
    Score a month's model on the hours it learned from, beside Kalshi's price.

    The hours of the event groups kept back to calibrate it are left out:
    the model did not learn from them. The hours of the events the neural
    network keeps back to decide when to stop are counted in, though it did
    not learn from those either. A model that does much better here than on
    new events has memorized its events rather than found a rule.

    A single-contract kind is scored in pairs too, on the hours of the month's
    training pairs whose two contracts both taught it.

    Args:
        p (np.ndarray): Its forecast of each of those hours.
        training (_TrainingSet): The month's training rows, of pairs.
        db (_Database): The database's facts.
        learned (np.ndarray): bool: which of the rows it learned from.

    Returns:
        tuple: _scores_beside_price's figures.
    """
    return _scores_beside_price(
        p, training.inputs[learned, training.plan.columns.index(_GAP_COLUMN)],
        training.paid[learned], db.group[training.pair[learned]])


def _store_month_check(pconn: sqlite3.Connection, kind: str, month: str, key: str,
                       scores: tuple, ranking: str | None) -> None:
    """
    Keep a month model's scores on the hours it learned from, and what calibration did to its order.

    A single-contract model can be scored again under the key it had
    (_contract_month). Its earlier row is then replaced, unless rounding alone
    moved the figures. A random forest adds up its trees' answers in the order
    its threads finish, so the last digits of its scores can differ from one run
    to the next, while --new-models-only wants the figures of a model that did
    not change to be the saved run's exactly (new_models.first_difference).

    Args:
        pconn (sqlite3.Connection): The forecasts file being built.
        kind (str): The kind.
        month (str): The tested month (YYYY-MM).
        key (str): The month model's key.
        scores (tuple): _learned_scores' figures.
        ranking (str | None): _ranking's answer.
    """
    kept = _kept_learned_scores(pconn, kind, month, key)
    if kept is not None:
        was, now = ([*counts, *model, *price]
                    for *counts, model, price in (json.loads(kept), scores))
        # math.isclose allows one part in a billion, far less than one hour or event more
        if all(a == b or (None not in (a, b) and math.isclose(a, b))
               for a, b in zip(was, now, strict=True)):
            return
    pconn.execute("INSERT OR REPLACE INTO month_checks (kind, month, key, learned, ranking) "
                  "VALUES (?, ?, ?, ?, ?)", (kind, month, key, json.dumps(scores), ranking))


def _store_pick(pconn: sqlite3.Connection, kind: str, month: str, key: str, picked: dict
                ) -> None:
    """
    Keep what was picked for a model, in place of any earlier row of it.

    A model can be trained again under the key it had, as when its file is gone.

    Args:
        pconn (sqlite3.Connection): The forecasts file being built.
        kind (str): The kind.
        month (str): The tested month (YYYY-MM), or _FINAL_LABEL for a final
            model.
        key (str): The model's key.
        picked (dict): Its _Pick's fields, as the model's own file holds them.
    """
    pconn.execute("INSERT OR REPLACE INTO month_picks VALUES (?, ?, ?, ?)",
                  (kind, month, key, json.dumps(picked)))


def _has_pick(pconn: sqlite3.Connection, kind: str, month: str, key: str) -> bool:
    """
    Whether the forecasts file says what was picked for a model.

    Args:
        pconn (sqlite3.Connection): The forecasts file being built.
        kind (str): The kind.
        month (str): The tested month (YYYY-MM), or _FINAL_LABEL for a final
            model.
        key (str): The model's key.

    Returns:
        bool: False when the run started from empty tables, say, or from the
            file of an earlier version, which kept no picks.
    """
    return pconn.execute("SELECT 1 FROM month_picks WHERE kind = ? AND month = ? AND key = ?",
                         (kind, month, key)).fetchone() is not None


def _pick_in_file(path: Path) -> dict | None:
    """
    Read what was picked for a kept final model from its own file.

    It only says how the model was made, so a failure is logged and leaves it
    out: the model itself is kept.

    Args:
        path (Path): The final model's file.

    Returns:
        dict | None: Its _Pick's fields. Returns None if the file cannot be
            read or does not hold them.
    """
    import joblib
    try:
        return joblib.load(path).get("picked")
    except Exception as exc:
        logger.warning("Model training: what was picked for %s could not be read: %s", path.name,
                       _one_line(exc))
        return None


def _store_month_model(pconn: sqlite3.Connection, kind: str, month: str, key: str, file: str,
                       trained_at: str, record: tuple[int, int, int, bool],
                       training: _TrainingSet, columns: Sequence[str]) -> None:
    """
    List a month's model in the forecasts file, in place of any earlier one.

    Args:
        pconn (sqlite3.Connection): The forecasts file being built.
        kind (str): The kind.
        month (str): The tested month (YYYY-MM).
        key (str): Its key.
        file (str): Its file's name; for an average, its four models' names.
        trained_at (str): When it was trained (config.MODEL_MOMENT_FORMAT).
        record (tuple): (training pairs, or contracts, training events,
            calibration events, calibrated).
        training (_TrainingSet): Its training rows.
        columns (Sequence[str]): The columns of a pair's row it reads
            (_file_columns).
    """
    pairs, events, calibration_events, calibrated = record
    pconn.execute(
        "INSERT OR REPLACE INTO months VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (kind, month, key, file, trained_at, pairs, events, calibration_events, int(calibrated),
         int(len(training.paid)), json.dumps(list(columns))))


def _kept_learned_scores(pconn: sqlite3.Connection, kind: str, month: str, key: str
                         ) -> str | None:
    """
    Find a month model's scores on the hours it learned from, when a run has kept them.

    Args:
        pconn (sqlite3.Connection): The forecasts file being built.
        kind (str): The kind.
        month (str): The tested month (YYYY-MM).
        key (str): The month model's key.

    Returns:
        str | None: The scores as JSON (month_checks.learned). Returns None
            if this month's model has none, as when the run started from
            empty tables.
    """
    found = pconn.execute("SELECT learned FROM month_checks WHERE kind = ? AND month = ? "
                          "AND key = ?", (kind, month, key)).fetchone()
    return None if found is None else found[0]


def _check_new_months(pconn: sqlite3.Connection, kind: str, months: list[date],
                      seen: dict[date, set[str]]) -> None:
    """
    Score a kind's month models on the hours they were tested on, and keep it beside the rest.

    Each month is scored twice on its sampled test hours: on every event, and
    on the events with no pair in that model's training. An event can have
    one pair settled early enough to train the model and another in the
    month, and the model can look too good on the second.

    Args:
        pconn (sqlite3.Connection): The forecasts file being built.
        kind (str): The kind.
        months (list[date]): The tested months.
        seen (dict[date, set[str]]): Month -> the pairs' event groups with a
            pair in its training, those kept back to calibrate included; for a
            single-contract kind, those with an event that taught it, whether
            or not a pair of theirs did.
    """
    rows = pconn.execute(
        "SELECT t.month, f.p, t.pair_paid, t.event_group, t.a_yes_ask, t.a_no_ask, t.b_yes_ask, "
        "t.b_no_ask FROM forecasts AS f JOIN test_rows AS t ON t.ticker_a = f.ticker_a "
        "AND t.ticker_b = f.ticker_b AND t.ts = f.ts "
        "WHERE f.kind = ? AND t.test = 1 AND t.sampled = 1", (kind,)).fetchall()
    month = np.array([row[0] for row in rows], dtype=object)
    p = np.array([row[1] for row in rows], dtype=np.float64)
    paid = np.array([row[2] for row in rows], dtype=bool)
    group = np.array([row[3] for row in rows], dtype=object)
    yes_a, no_a, yes_b, no_b = np.array([row[4:] for row in rows],
                                        dtype=np.float64).reshape(-1, 4).T
    # The one rule for a pair's gap, from its four asks
    gap = config.time_series_mid_spread(yes_a, no_a, yes_b, no_b)
    for start in months:
        here = month == _month_text(start)
        unseen = here & np.array([name not in seen[start] for name in group], dtype=bool)
        found = [json.dumps(_scores_beside_price(p[part], gap[part], paid[part],
                                                 group[part].astype(str)))
                 for part in (here, unseen)]
        pconn.execute("UPDATE month_checks SET new_month = ?, new_events = ? "
                      "WHERE kind = ? AND month = ?", (*found, kind, _month_text(start)))


def _month_checks(pconn: sqlite3.Connection, kind: str) -> tuple:
    """
    Read a kind's month checks back, as TrainingRun.month_checks holds them.

    Args:
        pconn (sqlite3.Connection): The forecasts file, complete.
        kind (str): The kind.

    Returns:
        tuple: One entry per tested month that has a check, in month order.
    """
    def part(text: str) -> tuple:
        """
        Read one group of hours' figures from its JSON list.

        Args:
            text (str): The list, as the file holds it.

        Returns:
            tuple: (hours, events, the model's three scores, the price's
                three scores).
        """
        hours, events, model, price = json.loads(text)
        return hours, events, tuple(model), tuple(price)

    return tuple(
        (datetime.strptime(month, _MONTH_FORMAT).date(), part(learned), part(new), part(unseen),
         ranking)
        for month, learned, new, unseen, ranking in pconn.execute(
            "SELECT month, learned, new_month, new_events, ranking FROM month_checks "
            "WHERE kind = ? ORDER BY month", (kind,)))


def _month_picks(pconn: sqlite3.Connection, kind: str) -> tuple:
    """
    Read what was picked for a kind's models back, as TrainingRun.picked holds it.

    Args:
        pconn (sqlite3.Connection): The forecasts file, complete.
        kind (str): The kind.

    Returns:
        tuple: ((month's first day, _Pick), ...) for each tested month that
            has a row, in month order, then ("final", _Pick) for the final
            model. A kind with no settings to pick has rows too: they say so.
            () for the average, which has none, and for a file of an earlier
            version, which has no such table.
    """
    if pconn.execute("SELECT 1 FROM sqlite_master WHERE name = 'month_picks'").fetchone() is None:
        return ()
    found = []
    # "final" sorts after every month, whose name starts with a digit
    for month, text in pconn.execute(
            "SELECT month, picked FROM month_picks WHERE kind = ? ORDER BY month", (kind,)):
        picked = json.loads(text)
        picked["tried"] = tuple(tuple(candidate) for candidate in picked["tried"])
        found.append((month if month == _FINAL_LABEL
                      else datetime.strptime(month, _MONTH_FORMAT).date(), _Pick(**picked)))
    return tuple(found)


# ── The run ────────────────────────────────────────────────────────────────────

def _one_line(exc: BaseException) -> str:
    """
    Name an error in one line of plain text.

    Args:
        exc (BaseException): The error.

    Returns:
        str: "<its class>: <the first line of its message>", non-ASCII
            characters written as escapes.
    """
    text = str(exc).strip().splitlines()
    message = f"{type(exc).__name__}: {text[0]}" if text else type(exc).__name__
    return message.encode("ascii", "backslashreplace").decode("ascii")


@contextlib.contextmanager
def _logging_to(log_file: Path):
    """
    Send this module's log lines to a file (as well as wherever they already go) while a run lasts.

    Args:
        log_file (Path): The log file, added to.

    Yields:
        None.
    """
    handler = logging.FileHandler(log_file, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        yield
    finally:
        logger.removeHandler(handler)
        handler.close()
        logger.setLevel(level)


def _not_trained_reason(kind: str, why: str) -> str:
    """
    Say in plain words why a kind has no results.

    Args:
        kind (str): The kind.
        why (str): Why, starting in lower case.

    Returns:
        str: "The <name> model was not trained: <why>."
    """
    return f"The {config.MODEL_NAMES[kind]} model was not trained: {why.rstrip('.')}."


def _history_and_calibration(pconn: sqlite3.Connection, kind: str, months: list[date],
                             records: dict[date, tuple[int, int, int, bool]],
                             constants: _Constants
                             ) -> tuple[tuple, tuple, dict[str, float | None], int]:
    """
    Score a kind's tested months on their sampled test hours, and cut them into calibration slices.

    Args:
        pconn (sqlite3.Connection): The forecasts file being built.
        kind (str): The kind.
        months (list[date]): The tested months.
        records (dict[date, tuple[int, int, int, bool]]): Month ->
            (training pairs (or contracts), training events, calibration
            events, calibrated).
        constants (_Constants): The run's constants.

    Returns:
        tuple: (history entries, calibration slices, the scores over every
            month's hours together, how many hours those count).
    """
    rows = pconn.execute(
        "SELECT t.month, f.p, t.pair_paid, t.break_even, t.event_group FROM forecasts AS f "
        "JOIN test_rows AS t ON t.ticker_a = f.ticker_a AND t.ticker_b = f.ticker_b "
        "AND t.ts = f.ts WHERE f.kind = ? AND t.test = 1 AND t.sampled = 1", (kind,)).fetchall()
    month = np.array([row[0] for row in rows], dtype=object)
    p = np.array([row[1] for row in rows], dtype=np.float64)
    paid = np.array([row[2] for row in rows], dtype=bool)
    break_even = np.array([np.nan if row[3] is None else row[3] for row in rows],
                          dtype=np.float64)
    _, group = np.unique(np.array([row[4] for row in rows], dtype=object), return_inverse=True)
    group = group.astype(np.int64)
    buy = would_buy(p, break_even)
    history = []
    for start in months:
        here = month == _month_text(start)
        scores = _point_scores(p[here], paid[here], buy[here])
        training_pairs, training_events, calibration_events, calibrated = records[start]
        history.append((start, scores["accuracy_ratio"], scores["brier_score"],
                        int(here.sum()), training_pairs, training_events, calibration_events,
                        calibrated))
    slices = []
    if len(p):
        order = np.argsort(p, kind="stable")
        for part in np.array_split(order, min(constants.calibration_bins, len(p))):
            slices.append((float(p[part].mean()), float(paid[part].mean()), int(len(part)),
                           int(len(np.unique(group[part])))))
    return tuple(history), tuple(slices), _point_scores(p, paid, buy), int(len(p))


def _entry_check(pconn: sqlite3.Connection, kind: str) -> dict:
    """
    Work out a kind's hourly first-buy check from its first buys and the test rows.

    Its pairs are the test pairs with a test hour. "monday_eligible" are
    those with an hourly row, buyable or not, at some Monday 9am Pacific
    checkpoint of the tested months (the pairs open at a checkpoint the
    backtest's replays look at), and "short_lived" the rest.

    Args:
        pconn (sqlite3.Connection): The forecasts file being built.
        kind (str): The kind.

    Returns:
        dict: {"all", "monday_eligible", "short_lived"} -> {"pairs",
            "events", "bought", "bought_events", "paid", "mean_p"}.
    """
    # Each test pair with a test hour, and whether it has a row (buyable or
    # not) at some Monday checkpoint of the tested months: the pairs open
    # when the replays look for a trade
    pairs = pconn.execute(
        "SELECT ticker_a, ticker_b, MAX(event_group), MAX(pair_paid), MAX(monday) "
        "FROM test_rows GROUP BY ticker_a, ticker_b HAVING MAX(test) = 1").fetchall()
    bought = {(a, b): float(p) for a, b, p in pconn.execute(
        "SELECT ticker_a, ticker_b, p FROM first_buys WHERE kind = ?", (kind,))}
    parts = {}
    for name, keep in (("all", lambda monday: True),
                       ("monday_eligible", lambda monday: bool(monday)),
                       ("short_lived", lambda monday: not monday)):
        chosen = [row for row in pairs if keep(row[4])]
        bought_rows = [row for row in chosen if (row[0], row[1]) in bought]
        forecasts = [bought[(row[0], row[1])] for row in bought_rows]
        parts[name] = {
            "pairs": len(chosen), "events": len({row[2] for row in chosen}),
            "bought": len(bought_rows), "bought_events": len({row[2] for row in bought_rows}),
            "paid": sum(1 for row in bought_rows if row[3] == 1),
            "mean_p": float(np.mean(forecasts)) if forecasts else None}
    return parts


def _finish_predictions(pconn: sqlite3.Connection, months: list[date], db: _Database,
                        trained_at: datetime, kinds: Iterable[str],
                        constants: _Constants) -> None:
    """
    Make the forecasts file agree with this run: drop what no longer applies, and list first buys.

    It removes everything of a kind with no results this run (its month
    records and checks, what was picked for its models, forecasts and final
    model record), the month records of months no longer tested, every
    forecast, of a pair, of its two contracts or of a single contract, whose
    row is no longer listed or whose key is not its month
    model's key, every check of a month model no longer listed, what was
    picked for any model no longer listed, and the old rows; then lists each
    kind's first buys afresh from the forecasts, and writes the meta values.

    Args:
        pconn (sqlite3.Connection): The forecasts file being built.
        months (list[date]): The tested months.
        db (_Database): The database's facts.
        trained_at (datetime): When the run started.
        kinds (Iterable[str]): The kinds with results this run (a final model).
        constants (_Constants): The run's constants.
    """
    kept = list(kinds)
    for table in ("months", "month_checks", "month_picks", "forecasts", "finals",
                  "input_effects", "leg_forecasts", "contract_forecasts"):
        pconn.execute(f"DELETE FROM {table} WHERE kind NOT IN ({', '.join('?' * len(kept))})",
                      kept)
    tested = [_month_text(month) for month in months]
    pconn.execute(f"DELETE FROM months WHERE month NOT IN ({', '.join('?' * len(tested))})",
                  tested)
    for table in ("forecasts", "leg_forecasts"):
        pconn.execute(
            f"DELETE FROM {table} WHERE NOT EXISTS (SELECT 1 FROM test_rows AS t "
            f"JOIN months AS m ON m.month = t.month WHERE t.ticker_a = {table}.ticker_a "
            f"AND t.ticker_b = {table}.ticker_b AND t.ts = {table}.ts "
            f"AND m.kind = {table}.kind AND m.key = {table}.key)")
    pconn.execute(
        "DELETE FROM contract_forecasts WHERE NOT EXISTS (SELECT 1 FROM contract_test_rows AS t "
        "JOIN months AS m ON m.month = t.month WHERE t.ticker = contract_forecasts.ticker "
        "AND t.ts = contract_forecasts.ts AND m.kind = contract_forecasts.kind "
        "AND m.key = contract_forecasts.key)")
    pconn.execute(
        "DELETE FROM month_checks WHERE NOT EXISTS (SELECT 1 FROM months AS m "
        "WHERE m.kind = month_checks.kind AND m.month = month_checks.month "
        "AND m.key = month_checks.key)")
    pconn.execute(
        "DELETE FROM month_picks WHERE NOT EXISTS (SELECT 1 FROM months AS m "
        "WHERE m.kind = month_picks.kind AND m.month = month_picks.month "
        "AND m.key = month_picks.key) AND NOT EXISTS (SELECT 1 FROM finals AS f "
        "WHERE f.kind = month_picks.kind AND month_picks.month = ? "
        "AND f.key = month_picks.key)", (_FINAL_LABEL,))
    pconn.execute("DROP TABLE old_test_rows")
    pconn.execute("DROP TABLE old_contract_test_rows")
    pconn.execute("DELETE FROM first_buys")
    # SQLite gives a MIN() query's other columns from the row the minimum
    # came from: each pair's first test hour that would buy, its forecast
    # and its model's key
    pconn.execute(
        "INSERT INTO first_buys (kind, ticker_a, ticker_b, ts, p, key) "
        "SELECT f.kind, f.ticker_a, f.ticker_b, MIN(f.ts), f.p, f.key FROM forecasts AS f "
        "JOIN test_rows AS t ON t.ticker_a = f.ticker_a AND t.ticker_b = f.ticker_b "
        "AND t.ts = f.ts WHERE t.test = 1 AND t.break_even IS NOT NULL "
        "AND f.p > t.break_even + ? GROUP BY f.kind, f.ticker_a, f.ticker_b",
        (config.PRICE_EPSILON,))
    meta = {_PREDICTIONS_META_FORMAT: config.MODEL_PREDICTIONS_FORMAT,
            _PREDICTIONS_META_DATA_THROUGH: db.data_through.isoformat(),
            _PREDICTIONS_META_BUILT_AT: db.built_at,
            _PREDICTIONS_META_TRAINED_AT: trained_at.strftime(config.MODEL_MOMENT_FORMAT),
            **{name: str(getattr(constants, field))
               for name, field in _PREDICTIONS_META_SETTINGS.items()}}
    pconn.executemany("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", meta.items())


def _train(db_file: Path, out_dir: Path, *, log_file: Path, constants: _Constants
           ) -> TrainingRun:
    """
    train's body, with the constants handed in (see train).

    Args:
        db_file (Path): The pair database.
        out_dir (Path): The models folder.
        log_file (Path): The log file.
        constants (_Constants): The constants to train with.

    Returns:
        TrainingRun: What the run did and found.
    """
    started = time.monotonic()
    trained_at = datetime.now(UTC).replace(microsecond=0)
    with _logging_to(log_file):
        try:
            return _train_logged(db_file, out_dir, constants, started, trained_at)
        except BaseException as exc:
            logger.error("Model training failed after %.0f s: %s\n%s",
                         time.monotonic() - started, _one_line(exc), traceback.format_exc())
            raise


def _train_logged(db_file: Path, out_dir: Path, constants: _Constants, started: float,
                  trained_at: datetime) -> TrainingRun:
    """
    Run the training, logging as it goes (train's steps; see the module's docstring).

    Args:
        db_file (Path): The pair database.
        out_dir (Path): The models folder.
        constants (_Constants): The constants to train with.
        started (float): time.monotonic() when the run started.
        trained_at (datetime): When the run started, in UTC.

    Returns:
        TrainingRun: What the run did and found.
    """
    # The pair database, read-only: refused unless it is one of this format
    conn = pair_db.open_read_only(db_file)
    with contextlib.ExitStack() as held:
        held.callback(conn.close)
        db = _read_database(conn, Path(db_file))
        months, why_none = _tested_months(db, constants)
        logger.info("Model training: reading %s (data through %s, %d pairs on %d event "
                    "groups); %s", db_file, db.data_through.isoformat(), len(db.pair_id),
                    len(db.groups),
                    (f"testing {len(months)} months, {_month_text(months[0])} to "
                     f"{_month_text(months[-1])}") if months else f"nothing to test: {why_none}")
        if not months:
            average = (config.MODEL_AVERAGE_KIND,) if constants.equal_average else ()
            return _empty_run(db, out_dir, trained_at, started,
                              {kind: _not_trained_reason(kind, why_none)
                               for kind in (*config.MODEL_KINDS, *average,
                                            *constants.contract_kinds)})
        out_dir.mkdir(parents=True, exist_ok=True)
        # One training run at a time writes the folder, from here to the manifest
        held.enter_context(_models_folder_lock(out_dir))
        walk_forward = out_dir / config.MODEL_WALK_FORWARD_DIRNAME
        walk_forward.mkdir(exist_ok=True)
        for folder in (out_dir, walk_forward):
            _remove_dead_temporaries(folder)
        not_trained = {kind: _not_trained_reason(kind, f"its library could not be loaded "
                                                 f"({why})")
                       for kind, why in _libraries_missing(
                           (*config.MODEL_KINDS, *constants.contract_kinds)).items()}
        # The library versions every model's key and file record
        versions = config.installed_model_libraries()
        pconn, temporary, carried = _start_predictions(out_dir)
        try:
            run = _walk_forward(conn, pconn, db, months, out_dir, constants, versions,
                                not_trained)
            _finish_predictions(pconn, months, db, trained_at, run["finals"], constants)
            pconn.commit()
            parts = _results(pconn, db, months, run)
            pconn.close()
            _fsync(temporary)
            predictions = out_dir / config.MODEL_PREDICTIONS_FILENAME
            checksum = _sha256_of(temporary)
            _refuse_unfinished_change(predictions)
            os.replace(temporary, predictions)
            # Second: a run stopped between the two leaves a checksum that does not
            # match, so the next run starts again rather than trust the forecasts
            (out_dir / config.MODEL_PREDICTIONS_CHECKSUM_FILENAME).write_text(
                checksum + "\n", encoding="ascii")
        except BaseException:
            pconn.close()
            with contextlib.suppress(OSError):
                temporary.unlink()
            raise
        manifest = _add_to_manifest(out_dir, parts["entries"])
    # The process's peak memory, for the log and the results
    peak = memory_use.peak_rss_mib()
    seconds = time.monotonic() - started
    logger.info("Model training finished in %.0f s; peak memory %s; trained %s; manifest %s",
                seconds, "not reported" if peak is None else f"{peak:.0f} MiB",
                ", ".join(config.MODEL_NAMES[kind] for kind in parts["trained"]) or "nothing",
                manifest)
    # ModelResults ties its first month and its pairs left out to the views,
    # and has no view when no kind was trained: both are then empty
    any_trained = bool(parts["trained"])
    return TrainingRun(
        entry_check=parts["entry_check"], calibration=parts["calibration"],
        importance=parts["importance"], history=parts["history"],
        input_effects=parts["input_effects"], shap=parts["shap"],
        conditional_shap=parts["conditional_shap"], picked=parts["picked"],
        settle_dropped=run["settle_dropped"] if any_trained else {},
        first_month=months[0] if any_trained else None,
        data_through=db.data_through, trained_at=trained_at,
        final_models=parts["final_models"], not_trained=run["not_trained"], out_dir=out_dir,
        predictions_file=predictions, tested_months=tuple(months),
        months_trained={kind: tuple(value) for kind, value in run["trained"].items()},
        months_reused={kind: tuple(value) for kind, value in run["reused"].items()},
        rows_scored=dict(run["scored"]), finals_trained=tuple(run["finals_trained"]),
        seconds=seconds, peak_mib=peak, month_checks=parts["month_checks"],
        changes=constants.changes)


def _empty_run(db: _Database, out_dir: Path, trained_at: datetime, started: float,
               not_trained: dict[str, str]) -> TrainingRun:
    """
    The run's result when no month could be tested: every kind not trained, nothing written.

    Args:
        db (_Database): The database's facts.
        out_dir (Path): The models folder.
        trained_at (datetime): When the run started.
        started (float): time.monotonic() when it started.
        not_trained (dict[str, str]): Kind -> reason.

    Returns:
        TrainingRun: Empty tables, no final models.
    """
    # The process's peak memory, for the log and the results
    peak = memory_use.peak_rss_mib()
    seconds = time.monotonic() - started
    logger.info("Model training finished in %.0f s; nothing was trained", seconds)
    return TrainingRun(
        entry_check={}, calibration={}, importance={}, history={}, settle_dropped={},
        first_month=None, data_through=db.data_through, trained_at=trained_at,
        final_models=(), not_trained=dict(not_trained), out_dir=out_dir, predictions_file=None,
        seconds=seconds, peak_mib=peak)


def _unit_text(training: _TrainingSet) -> str:
    """
    Say how much a model learned from, for its log line.

    Args:
        training (_TrainingSet): Its training rows.

    Returns:
        str: e.g. "812 pairs on 401 event groups" or "2310 single contracts
            on 1204 event groups".
    """
    unit = "single contracts" if training.unit == _CONTRACT_UNIT else "pairs"
    return f"{len(training.plan.pairs)} {unit} on {training.plan.events} event groups"


def _record(training: _TrainingSet) -> tuple[int, int, int, bool]:
    """
    Give the four facts the months table, a model file and the results keep of what a model learned from.

    Args:
        training (_TrainingSet): Its training rows.

    Returns:
        tuple[int, int, int, bool]: (its training pairs, or single contracts,
            their event groups, how many groups calibrated it, whether any did).
    """
    return (int(len(training.plan.pairs)), training.plan.events,
            training.plan.calibration_events if training.calibrated else 0, training.calibrated)


class _MonthModel(NamedTuple):
    """
    One kind's model of one tested month: a kept one, or the one this run trained.

    Attributes:
        model (Any): The fitted model. None for a kept one that was not read,
            since there was nothing to ask it.
        trained (bool): Whether this run trained it.
        stamp (str): When it was trained (config.MODEL_MOMENT_FORMAT).
        warned (int): How many warnings the libraries raised in that training.
    """
    model: Any
    trained: bool
    stamp: str
    warned: int


def _month_model(pconn: sqlite3.Connection, db: _Database, path: Path, kind: str, month: str,
                 key: str, old: tuple[str | None, str | None], needed: bool,
                 training: _TrainingSet, constants: _Constants, versions: dict[str, str]
                 ) -> _MonthModel:
    """
    Take a month's kept model, or train it and keep it, and note what was picked for it.

    A kept model's file is read only when there is something to ask it, or when
    the forecasts file does not yet say when it was trained or which settings
    were picked for it.

    Args:
        pconn (sqlite3.Connection): The forecasts file being built.
        db (_Database): The pair database's facts.
        path (Path): Where the model's file is, or goes (_month_file).
        kind (str): The kind.
        month (str): The tested month (YYYY-MM).
        key (str): The model's key.
        old (tuple): (the key, when it was trained) of the month's model in the
            carried-over forecasts file; (None, None) for none.
        needed (bool): Whether the model is to forecast anything.
        training (_TrainingSet): The month's training rows, of the kind's unit.
        constants (_Constants): The run's constants.
        versions (dict[str, str]): The installed library versions.

    Returns:
        _MonthModel: The model.
    """
    old_key, old_stamp = old
    stamp = old_stamp if old_key == key else None
    model, picked, warned, trained = None, None, 0, not path.is_file()
    if not trained and (needed or stamp is None or not _has_pick(pconn, kind, month, key)):
        payload = _load_month_model(path, kind, key)
        if payload is None:
            trained = True
        else:
            model, picked = payload["model"], payload.get("picked")
            stamp = stamp or str(payload.get("trained_at") or "") or None
    if trained:
        model, warned, pick = _fit_kind(kind, training, constants, db)
        logger.info("Model training: %s %s %s", config.MODEL_NAMES[kind], month, _pick_text(pick))
        # In plain values: a file must open without this module
        picked = asdict(pick)
        stamp = datetime.now(UTC).strftime(config.MODEL_MOMENT_FORMAT)
        _dump({"format": config.MODEL_FILE_FORMAT, "kind": kind, "month": month, "key": key,
               "model": model, "columns": list(_file_columns(training, db)), "trained_at": stamp,
               "calibrated": training.calibrated, "picked": picked, "versions": versions,
               **_weighting_field(training, constants), **_change_field(training, constants)},
              path)
        if old_key is not None and old_key != key:
            for table in ("forecasts", "leg_forecasts", "contract_forecasts"):
                pconn.execute(f"DELETE FROM {table} WHERE kind = ? AND key = ?", (kind, old_key))
    if picked is not None:
        _store_pick(pconn, kind, month, key, picked)
    return _MonthModel(model, trained,
                       stamp or datetime.now(UTC).strftime(config.MODEL_MOMENT_FORMAT), warned)


def _log_month_model(kind: str, month: str, found: _MonthModel, training: _TrainingSet,
                     constants: _Constants, scored: str, began: float) -> None:
    """
    Write the one log line of a kind's month: what it learned from, how, and what it forecast.

    Args:
        kind (str): The kind.
        month (str): The tested month (YYYY-MM).
        found (_MonthModel): Its model.
        training (_TrainingSet): Its training rows.
        constants (_Constants): The run's constants.
        scored (str): What it forecast now, e.g. "1200 rows".
        began (float): time.monotonic() when the kind's month began.
    """
    logger.info("Model training: %s %s %s: %s, %d rows, "
                "%s, calibrated %s%s, %s forecast, %.1f s%s",
                config.MODEL_NAMES[kind], month, "trained" if found.trained else "reused",
                _unit_text(training), len(training.paid), _weighting_text(training, constants),
                "yes" if training.calibrated else f"no ({training.why_uncalibrated})",
                _change_text(found.model) + _sized_text(
                    config.model_family(kind), found.model, training, constants),
                scored, time.monotonic() - began,
                f"; {found.warned} warnings from the library" if found.warned else "")


def _log_contracts(label: str, contracts: _Contracts, training: _TrainingSet) -> None:
    """
    Log what a month's single-contract models learn from, and how much of a pick one event decides.

    Args:
        label (str): The tested month (YYYY-MM), or _FINAL_LABEL.
        contracts (_Contracts): The single contracts' facts.
        training (_TrainingSet): The single contracts' training rows.
    """
    if training.validation is None:
        biggest = f"no settings are picked: {training.why_untuned}"
    else:
        votes = np.bincount(training.events[training.validation],
                            weights=training.votes[training.validation])
        biggest = (f"the biggest group has {votes.max() / votes.sum():.0%} of the votes held "
                   "back to pick settings on")
    logger.info("Model training: %s, for the single-contract models: %s, %d of their %d quoted "
                "hours read; %s", label, _unit_text(training), len(training.paid),
                int(contracts.quoted_hours[training.plan.pairs].sum()), biggest)


def _taught_pairs(db: _Database, contracts: _Contracts, training: _TrainingSet,
                  taught: _TrainingSet, places: list[int]) -> tuple[np.ndarray, np.ndarray]:
    """
    Find a month's training rows of pairs whose two contracts both taught its single-contract models.

    Those rows hold only the columns the models of pairs read, while a
    single-contract model may read a label that too few pairs carry. So each
    row found is laid out again at its full width, as a tested one is.

    Args:
        db (_Database): The pair database's facts.
        contracts (_Contracts): The single contracts' facts.
        training (_TrainingSet): The month's training rows, of pairs.
        taught (_TrainingSet): Its training rows of single contracts.
        places (list[int]): The columns to give, as places in db.columns.

    Returns:
        tuple[np.ndarray, np.ndarray]: (bool, which of the rows of pairs they
            are; float32, their values in those columns).
    """
    known = np.zeros(len(contracts.ticker), dtype=bool)
    known[taught.pair[~taught.held]] = True
    legs = contracts.pair_places[training.pair]
    learned = (legs >= 0).all(axis=1) & known[legs].all(axis=1)
    return learned, _inputs(db, training.pair[learned], training.inputs[
        learned, :len(pair_features.SNAPSHOT_COLUMNS)])[:, places]


def _contract_month(conn: sqlite3.Connection, pconn: sqlite3.Connection, db: _Database,
                    contracts: _Contracts, rows: _MonthRows, training: _TrainingSet,
                    out_dir: Path, kinds: list[str], constants: _Constants,
                    versions: dict[str, str], old_months: dict[tuple[str, str], tuple[str, str]],
                    same_pairs: bool, not_trained: dict[str, str]
                    ) -> tuple[dict[str, tuple[bool, int, tuple[int, int, int, bool]]], set[str]]:
    """
    Train or reuse one tested month's single-contract models, and forecast with them.

    Each forecasts the very rows the pair kinds forecast: it is asked for the
    chance that contract A settles YES and that contract B does, and the pair's
    chance is made of the two (model_wrappers.pair_chance). All three are
    kept. It also forecasts single contracts one at a time (_contract_hours).

    How it scores on what it learned from is worked out in pairs, as for the
    pair kinds (_taught_pairs). Its key covers its contracts alone, so a kept
    model is scored again unless the month's training rows of pairs are known to
    be those it was scored on (same_pairs). That is not known once a setting of
    the pair models changed, even when the rows did not. Nor does the key say in
    which order the pair database lists its columns, so the model is given them
    in the order its own file lists.

    Args:
        conn (sqlite3.Connection): The pair database, read-only.
        pconn (sqlite3.Connection): The forecasts file being built.
        db (_Database): The pair database's facts.
        contracts (_Contracts): The single contracts' facts.
        rows (_MonthRows): The month's pair rows.
        training (_TrainingSet): The month's training rows, of pairs.
        out_dir (Path): The models folder.
        kinds (list[str]): The single-contract kinds still training.
        constants (_Constants): The run's constants.
        versions (dict[str, str]): The installed library versions.
        old_months (dict): (kind, month) -> (key, when it was trained) of the
            carried-over forecasts file.
        same_pairs (bool): Whether the month's training rows of pairs are known
            to be those that file's scores were worked out on.
        not_trained (dict[str, str]): Kind -> reason; kinds that fail are added.

    Returns:
        tuple: For each kind that did not fail, (whether it was trained now,
            how many hours it forecast now, of pairs and of single contracts,
            _record's four facts); and the names of the pairs' event groups with
            an event that taught the models.
    """
    from . import model_wrappers
    text = _month_text(rows.month)
    try:
        taught = _contract_training_set(
            conn, contracts, _contract_plan(contracts, rows.month, constants), constants)
    except _Untrainable as exc:
        for kind in kinds:
            not_trained[kind] = _not_trained_reason(kind, f"it cannot be trained for {text}: {exc}")
        return {}, set()
    _log_contracts(text, contracts, taught)
    hours = _contract_hours(conn, contracts, rows.month, db.data_through, constants)
    _store_contract_hours(pconn, contracts, hours, kinds)
    logger.info("Model training: %s, for the single-contract models: %d hours of %d tested "
                "contracts kept to score them on, %d in the sample of the month's %d and %d at a "
                "Monday checkpoint", text, len(hours.ts), len(hours.tested),
                int(hours.sampled.sum()), hours.total, int(hours.monday.sum()))
    known = np.isin(contracts.pair_group, contracts.group[taught.plan.pairs])
    seen = {db.groups[int(group)] for group in np.unique(db.group[known])}
    columns = _file_columns(taught, db)
    done = {}
    for kind in kinds:
        began = time.monotonic()
        key = _model_key(kind, text, taught, constants, versions)
        path = _month_file(out_dir, kind, rows.month, key)
        wanted = _unscored(pconn, db, rows, kind, key)
        asked = _unscored_hours(pconn, contracts, hours, kind, key)
        check = not same_pairs or _kept_learned_scores(pconn, kind, text, key) is None
        try:
            found = _month_model(pconn, db, path, kind, text, key,
                                 old_months.get((kind, text), (None, None)),
                                 bool(len(wanted) or len(asked)) or check, taught, constants,
                                 versions)
            if found.trained:
                wanted, asked = np.arange(len(rows.pair)), np.arange(len(hours.ts))
            if found.model is not None:
                # By its own file's list: a kept model's can be in another order than today's
                places = [db.columns.index(name) for name in found.model.columns]
            if len(wanted):
                # Each contract's chance, and the pair's made of them as the model's own file does
                p_a, p_b = found.model.leg_chances(rows.inputs[np.ix_(wanted, places)])
                _store_forecasts(pconn, db, rows, wanted, kind, key,
                                 model_wrappers.pair_chance(p_a, p_b))
                _store_leg_forecasts(pconn, db, rows, wanted, kind, key, p_a, p_b)
            if len(asked):
                p = _forecast(_single_contract_model(found.model),
                              hours.inputs[np.ix_(asked, taught.plan.column_index)])
                pconn.executemany(
                    "INSERT OR REPLACE INTO contract_forecasts VALUES (?, ?, ?, ?, ?)",
                    ((kind, contracts.ticker[int(hours.contract[place])], int(hours.ts[place]),
                      float(value), key) for place, value in zip(asked, p, strict=True)))
            if check:
                learned, told = _taught_pairs(db, contracts, training, taught, places)
                _store_month_check(pconn, kind, text, key, _learned_scores(
                    _forecast(found.model, told), training, db, learned), _ranking(found.model))
        except Exception as exc:
            not_trained[kind] = _not_trained_reason(
                kind, f"its training failed in {text} ({_one_line(exc)})")
            logger.warning("Model training: %s %s failed: %s", config.MODEL_NAMES[kind], text,
                           _one_line(exc))
            continue
        done[kind] = found.trained, int(len(wanted) + len(asked)), _record(taught)
        _store_month_model(pconn, kind, text, key, path.name, found.stamp, _record(taught), taught,
                           columns)
        _log_month_model(kind, text, found, taught, constants,
                         f"{len(wanted)} rows and {len(asked)} single contracts' hours", began)
    return done, seen


def _walk_forward(conn: sqlite3.Connection, pconn: sqlite3.Connection, db: _Database,
                  months: list[date], out_dir: Path, constants: _Constants,
                  versions: dict[str, str], not_trained: dict[str, str]) -> dict:
    """
    Train or reuse each tested month's model of each kind, forecast its rows, then the final models.

    Each month's model is also scored on the hours it learned from, once: a
    kept model whose scores this file does not hold yet is read for them,
    without being trained again. So is a kept single-contract model whenever
    the pairs it is scored on may have changed, which is when none of the
    month's pair models is a kept one. What was picked for a model is read from
    its own file in the same way.

    With config.MODEL_EQUAL_AVERAGE on, and as long as none of the four pair
    kinds has dropped out, each month also has their average, worked out from
    the four forecasts just kept.

    The single-contract kinds of the run (_Constants.contract_kinds) come after
    those in each month, on the same pair rows (_contract_month). A month they
    cannot be trained for leaves the pair kinds as they are.

    Args:
        conn (sqlite3.Connection): The pair database, read-only.
        pconn (sqlite3.Connection): The forecasts file being built.
        db (_Database): The database's facts.
        months (list[date]): The tested months.
        out_dir (Path): The models folder.
        constants (_Constants): The run's constants.
        versions (dict[str, str]): The installed library versions.
        not_trained (dict[str, str]): Kind -> reason, for kinds that cannot
            train; kinds that fail are added.

    Returns:
        dict: "not_trained", "settle_dropped", "records" (kind -> month ->
            (training pairs (or contracts), events, calibration events,
            calibrated)),
            "versions", "scores" (kind -> _history_and_calibration's four
            parts), "trained", "reused", "scored" (by kind with a final
            model), "finals" (_final_models' dict) and "finals_trained".
    """
    test_pair = db.deadline_b + constants.settle_days <= db.data_through.toordinal()
    average, four = config.MODEL_AVERAGE_KIND, list(config.MODEL_KINDS)
    active = [kind for kind in four if kind not in not_trained]
    singles = [kind for kind in constants.contract_kinds if kind not in not_trained]
    if constants.row_weights != _EVERY_ROW_ALIKE:
        # Models sized to events have weights of their own too (_Constants)
        for kind in singles:
            not_trained[kind] = _not_trained_reason(
                kind, "single-contract models are built for hour weights only")
        singles = []
    # Read once, and only by a run that trains such a model
    contracts = _read_contracts(conn, db, constants) if singles else None
    every = (*active, average, *singles)
    trained = {kind: [] for kind in every}
    reused = {kind: [] for kind in every}
    scored = dict.fromkeys(every, 0)
    records: dict[str, dict[date, tuple[int, int, int, bool]]] = {kind: {} for kind in every}
    settle_dropped: dict[date, dict[str, int]] = {}
    draws: dict[int, tuple[np.ndarray, np.ndarray]] = {}
    totals: dict[int, tuple[int, float]] = {}
    tested_pairs: set[int] = set()
    seen_groups: dict[date, set[str]] = {}
    seen_singly: dict[date, set[str]] = {}
    old_months = {(kind, month): (key, stamp) for kind, month, key, stamp in pconn.execute(
        "SELECT kind, month, key, trained_at FROM months")}
    for month in months:
        rows = _month_rows(conn, db, month, test_pair, constants)
        _store_month_rows(pconn, db, rows, config.MODEL_FILE_KINDS)
        tested_pairs.update(rows.pair[rows.test].tolist())
        plan = _plan(db, month, constants)
        settle_dropped[month] = dict(plan.dropped)
        seen_groups[month] = {db.groups[int(group)] for group in np.unique(db.group[plan.pairs])}
        # On every training pair, before any row is left out by the sampling
        _store_month_k(pconn, _month_text(month),
                       _plan_k(conn, db, plan.pairs, month, constants, totals))
        try:
            training = _training_set(conn, db, plan, constants, draws, totals)
        except _Untrainable as exc:
            for kind in (*active, *singles):
                not_trained[kind] = _not_trained_reason(
                    kind, f"the training rows of {_month_text(month)} cannot be fitted ({exc})")
            active, singles = [], []
            break
        record = _record(training)
        keys = {kind: _model_key(kind, _month_text(month), training, constants, versions)
                for kind in active}
        # The average's scores on the hours the four learned from need all four
        # models in hand, so they are only read when those scores are missing
        told: dict[str, np.ndarray] = {}
        ask_all = (constants.equal_average and active == four and _kept_learned_scores(
            pconn, average, _month_text(month), _average_key(keys)) is None)
        forecast_now = np.zeros(len(rows.pair), dtype=bool)
        files = []
        for kind in list(active):
            began = time.monotonic()
            key = keys[kind]
            path = _month_file(out_dir, kind, month, key)
            places = _unscored(pconn, db, rows, kind, key)
            learned = _kept_learned_scores(pconn, kind, _month_text(month), key)
            try:
                # A kept model is asked for the rows it has no forecast of, and for how it, or
                # the average, scored on the hours it learned from
                found = _month_model(pconn, db, path, kind, _month_text(month), key,
                                     old_months.get((kind, _month_text(month)), (None, None)),
                                     bool(len(places)) or learned is None or ask_all, training,
                                     constants, versions)
                if found.trained:
                    places = np.arange(len(rows.pair), dtype=np.int64)
                if len(places):
                    p = _forecast(found.model,
                                  rows.inputs[places][:, training.plan.column_index])
                    _store_forecasts(pconn, db, rows, places, kind, key, p)
                if learned is None or ask_all:
                    told[kind] = _forecast(found.model, training.inputs[~training.held])
                if learned is None:
                    _store_month_check(
                        pconn, kind, _month_text(month), key,
                        _learned_scores(told[kind], training, db, ~training.held),
                        _ranking(found.model))
            except Exception as exc:
                not_trained[kind] = _not_trained_reason(
                    kind, f"its training failed in {_month_text(month)} ({_one_line(exc)})")
                logger.warning("Model training: %s %s failed: %s", config.MODEL_NAMES[kind],
                               _month_text(month), _one_line(exc))
                active.remove(kind)
                continue
            scored[kind] += int(len(places))
            (trained if found.trained else reused)[kind].append(month)
            records[kind][month] = record
            forecast_now[places] = True
            files.append(path.name)
            _store_month_model(pconn, kind, _month_text(month), key, path.name, found.stamp,
                               record, training, training.plan.columns)
            _log_month_model(kind, _month_text(month), found, training, constants,
                             f"{len(places)} rows", began)
        if constants.equal_average and active == four:
            from . import model_wrappers
            key = _average_key(keys)
            old_key, old_stamp = old_months.get((average, _month_text(month)), (None, None))
            # The rows it has no forecast of, and those one of the four was just asked about
            forecast_now[_unscored(pconn, db, rows, average, key)] = True
            places = np.flatnonzero(forecast_now)
            if len(places):
                # The same average its final file gives a live run
                p = model_wrappers.plain_average([
                    _kept_forecasts(pconn, db, rows, places, kind, keys[kind]) for kind in four])
                _store_forecasts(pconn, db, rows, places, average, key, p)
            if ask_all:
                # It has no calibration of its own, so nothing to say of its order
                _store_month_check(pconn, average, _month_text(month), key, _learned_scores(
                    model_wrappers.plain_average([told[kind] for kind in four]), training, db,
                    ~training.held), None)
            scored[average] += int(len(places))
            (reused if old_key == key else trained)[average].append(month)
            records[average][month] = record
            _store_month_model(pconn, average, _month_text(month), key, ", ".join(files),
                               old_stamp if old_key == key
                               else datetime.now(UTC).strftime(config.MODEL_MOMENT_FORMAT),
                               record, training, training.plan.columns)
            logger.info("Model training: %s %s: the four averaged, %d rows forecast",
                        config.MODEL_NAMES[average], _month_text(month), len(places))
        if singles:
            # A pair model's key covers the month's training rows of pairs, so one the
            # carried-over file holds too says that these are the same. When it holds none,
            # they changed or only a setting of the pair models did, and nothing says which
            same_pairs = any(old_months.get((kind, _month_text(month)), (None, None))[0] == key
                             for kind, key in keys.items())
            # While the month's pair rows are still in hand: these kinds forecast them too
            done, seen_singly[month] = _contract_month(
                conn, pconn, db, contracts, rows, training, out_dir, singles, constants, versions,
                old_months, same_pairs, not_trained)
            for kind, (new, count, facts) in done.items():
                (trained if new else reused)[kind].append(month)
                scored[kind] += count
                records[kind][month] = facts
            singles = list(done)
        pconn.commit()
        del rows, training
    _store_pair_facts(pconn, db, sorted(tested_pairs))
    if constants.equal_average and active == four:
        active.append(average)
    # Each kind's months scored on their sampled test hours, before the final
    # models, whose files hold them
    scores = {kind: _history_and_calibration(pconn, kind, months, records[kind], constants)
              for kind in (*active, *singles)}
    for kind in (*active, *singles):
        _check_new_months(pconn, kind, months, seen_singly if kind in singles else seen_groups)
    finals, finals_trained = _final_models(
        conn, pconn, db, out_dir, active, constants, versions, not_trained, draws,
        {kind: scores[kind][0] for kind in active}, totals)
    if constants.equal_average and average not in finals:
        missing = " or ".join(config.MODEL_NAMES[kind] for kind in four if kind not in finals)
        not_trained.setdefault(average, _not_trained_reason(
            average, f"it needs all four pair models, and this run has no {missing} pair model"))
    if singles:
        single_finals, single_trained = _final_contract_models(
            conn, pconn, db, contracts, out_dir, singles, constants, versions, not_trained,
            {kind: scores[kind][0] for kind in singles})
        finals |= single_finals
        finals_trained += single_trained
    return {"not_trained": not_trained, "settle_dropped": settle_dropped, "records": records,
            "versions": versions, "scores": scores,
            "trained": {kind: trained[kind] for kind in trained if kind in finals},
            "reused": {kind: reused[kind] for kind in reused if kind in finals},
            "scored": {kind: scored[kind] for kind in scored if kind in finals},
            "finals": finals, "finals_trained": finals_trained}


def _history_json(history: tuple) -> str:
    """
    Write a kind's month-by-month scores as JSON, as its final model file and the finals table hold them.

    Args:
        history (tuple): The kind's history entries (TrainingRun.history).

    Returns:
        str: A JSON list of [month (YYYY-MM-DD), accuracy ratio, Brier
            score, rows, training pairs (or contracts), training events,
            calibration events, calibrated], one per tested month.
    """
    return json.dumps([[entry[0].isoformat(), *entry[1:]] for entry in history])


def _final_average(out_dir: Path, finals: dict, training: _TrainingSet) -> Any:
    """
    Put the four final pair models into one that gives their plain average.

    Args:
        out_dir (Path): The models folder.
        finals (dict): _final_models' entries, the four pair kinds' among them.
        training (_TrainingSet): The final models' training rows.

    Returns:
        Any: A model_wrappers.EqualAverage.
    """
    import joblib

    from . import model_wrappers
    # Read back from the files just written or checked, so it holds exactly those models
    return model_wrappers.EqualAverage(
        {kind: joblib.load(out_dir / finals[kind]["file"])["model"]
         for kind in config.MODEL_KINDS}, training.plan.columns).fit()


def _usable_again(path: Path, digest: str) -> bool:
    """
    Whether an earlier run's final model file can be handed on as it is.

    Its bytes must still match its SHA-256, and it must have learned from a pair
    database of today's format: a live run refuses a file that names another
    (model_live.load_pinned_model). Neither is in the model's key, so an older
    one's months are still used again.

    Args:
        path (Path): The final model's file.
        digest (str): Its SHA-256, as the forecasts file holds it.

    Returns:
        bool: False when the model is to be trained again.
    """
    if not path.is_file() or _sha256_of(path) != digest:
        return False
    import joblib
    try:
        learned_from = joblib.load(path)["pair_data_format"]
    except Exception as exc:
        logger.warning("Model training: %s cannot be read (%s), so its model is trained again",
                       path.name, _one_line(exc))
        return False
    if learned_from != config.PAIR_DATA_FORMAT:
        logger.info("Model training: %s learned from a pair database of format %s, not today's %s, "
                    "and a live run would refuse it, so its model is trained again", path.name,
                    learned_from, config.PAIR_DATA_FORMAT)
        return False
    return True


def _final_model(pconn: sqlite3.Connection, db: _Database, out_dir: Path, kind: str,
                 training: _TrainingSet, constants: _Constants, versions: dict[str, str],
                 not_trained: dict[str, str], history: tuple, finals: dict, found: dict) -> bool:
    """
    Build or reuse one kind's final model file, and add what it is to the run's final models.

    An earlier file is reused when its key, the last day of data and its
    kind's month-by-month scores are unchanged, the forecasts file that says so
    was carried over (_start_predictions) and the file can still be handed on
    (_usable_again). Otherwise a new file is written.

    A single-contract kind's file holds a pair forecaster around its model
    (_contract_model). Its columns are the ones that forecaster reads of a
    pair's row, while its heaviest columns and its input effects are those of
    the single-contract model itself.

    Args:
        pconn (sqlite3.Connection): The forecasts file being built.
        db (_Database): The pair database's facts.
        out_dir (Path): The models folder.
        kind (str): The kind. The average needs the four pair kinds in finals.
        training (_TrainingSet): The final models' training rows, of the
            kind's unit.
        constants (_Constants): The run's constants.
        versions (dict[str, str]): The installed library versions.
        not_trained (dict[str, str]): Kind -> reason; the kind is added when
            its training fails.
        history (tuple): Its history entries (TrainingRun.history), which its
            file holds.
        finals (dict): The final models so far (_final_models' first answer).
            The kind's is added, unless its training fails.
        found (dict): The look-alike hours behind the conditional SHAP values,
            which the kinds that learn from the same rows share.

    Returns:
        bool: Whether this run wrote the file.
    """
    average = kind == config.MODEL_AVERAGE_KIND
    began = time.monotonic()
    through = db.data_through.isoformat()
    key = (_average_key({one: finals[one]["key"] for one in config.MODEL_KINDS}) if average
           else _model_key(kind, f"{_FINAL_LABEL} {through}", training, constants, versions))
    facts, scores = _record(training), _history_json(history)
    held = pconn.execute("SELECT key, data_through, history, file, digest, trained_at, importance "
                         "FROM finals WHERE kind = ?", (kind,)).fetchone()
    if (held is not None and held[:3] == (key, through, scores)
            and _usable_again(out_dir / held[3], held[4])):
        finals[kind] = {"key": key, "file": held[3], "digest": held[4],
                        "trained_at": datetime.strptime(held[5], config.MODEL_MOMENT_FORMAT
                                                        ).replace(tzinfo=UTC),
                        "importance": tuple((str(name), float(weight))
                                            for name, weight in json.loads(held[6])),
                        "training": facts}
        logger.info("Model training: %s final model reused: %s", config.MODEL_NAMES[kind], held[3])
        if not average:
            if not _has_pick(pconn, kind, _FINAL_LABEL, key):
                picked = _pick_in_file(out_dir / held[3])
                if picked is not None:
                    _store_pick(pconn, kind, _FINAL_LABEL, key, picked)
            finals[kind]["effects"] = _keep_effects(pconn, kind, key, None, out_dir / held[3],
                                                    training, constants, found)
        return False
    try:
        if average:
            # It picks nothing itself, and its heaviest columns are those of the models in it,
            # listed under each
            model, warned, pick = _final_average(out_dir, finals, training), 0, None
            shares = ()
        else:
            model, warned, pick = _fit_kind(kind, training, constants, db)
            shares = _shares(config.model_family(kind), _single_contract_model(model), training,
                             constants)
        importance = _importance(shares, constants)
        columns = _file_columns(training, db)
        stamp = datetime.now(UTC).replace(microsecond=0)
        payload = {"format": config.MODEL_FILE_FORMAT, "kind": kind, "model": model,
                   "columns": list(columns),
                   "onehot": {name: db.onehot_map[name] for name in columns
                              if name in db.onehot_map},
                   "pair_data_format": config.PAIR_DATA_FORMAT,
                   "trained_at": stamp.strftime(config.MODEL_MOMENT_FORMAT),
                   "data_through": through, "versions": versions,
                   "key": key, "training_pairs": facts[0], "training_events": facts[1],
                   "calibration_events": facts[2], "calibrated": facts[3],
                   "history": json.loads(scores),
                   # In plain values: a live run opens the file without this module
                   **({} if pick is None else {"picked": asdict(pick)}),
                   **_weighting_field(training, constants), **_change_field(training, constants)}
        name, digest = _write_final_model(out_dir, kind, payload, stamp)
    except Exception as exc:
        not_trained[kind] = _not_trained_reason(
            kind, f"its final model's training failed ({_one_line(exc)})")
        logger.warning("Model training: %s final model failed: %s", config.MODEL_NAMES[kind],
                       _one_line(exc))
        return False
    pconn.execute("INSERT OR REPLACE INTO finals VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                  (kind, key, name, digest, stamp.strftime(config.MODEL_MOMENT_FORMAT), through,
                   scores, json.dumps([list(item) for item in importance])))
    finals[kind] = {"key": key, "file": name, "digest": digest, "trained_at": stamp,
                    "importance": importance, "training": facts}
    if not average:
        _store_pick(pconn, kind, _FINAL_LABEL, key, payload["picked"])
        logger.info("Model training: %s final model %s", config.MODEL_NAMES[kind],
                    _pick_text(pick))
        finals[kind]["effects"] = _keep_effects(
            pconn, kind, key, (_single_contract_model(model), shares), out_dir / name, training,
            constants, found)
    logger.info("Model training: %s final model trained: %s (%s, %d rows, %s, calibrated %s%s, "
                "%.1f s%s)", config.MODEL_NAMES[kind], name, _unit_text(training),
                len(training.paid), _weighting_text(training, constants),
                "yes" if facts[3] else "no",
                ", the four averaged" if average else
                _change_text(model) + _sized_text(
                    config.model_family(kind), model, training, constants),
                time.monotonic() - began,
                f"; {warned} warnings from the library" if warned else "")
    return True


def _final_models(conn: sqlite3.Connection, pconn: sqlite3.Connection, db: _Database,
                  out_dir: Path, kinds: list[str], constants: _Constants,
                  versions: dict[str, str], not_trained: dict[str, str],
                  draws: dict[int, tuple[np.ndarray, np.ndarray]],
                  histories: dict[str, tuple], totals: dict[int, tuple[int, float]]
                  ) -> tuple[dict, list[str]]:
    """
    Build or reuse each pair kind's final model: learned from every pair known by the day after the data.

    It is built exactly as a month's model, its settings picked on the newest
    events of all, with the cutoff the day after the last day of data, and its
    file also holds its kind's month-by-month scores (_final_model, which also
    says when an earlier file is reused). The average's file holds the four
    pair models of the other files, and is only built when all four exist.

    Args:
        conn (sqlite3.Connection): The pair database, read-only.
        pconn (sqlite3.Connection): The forecasts file being built.
        db (_Database): The database's facts.
        out_dir (Path): The models folder.
        kinds (list[str]): The pair kinds still training, the average last when
            there is one.
        constants (_Constants): The run's constants.
        versions (dict[str, str]): The installed library versions.
        not_trained (dict[str, str]): Kind -> reason; kinds that fail are added.
        draws (dict): The run's kept row draws (_training_set).
        histories (dict[str, tuple]): Each kind's history entries
            (TrainingRun.history), which its file holds.
        totals (dict): The run's kept hour totals (_gap_totals), for the
            final models' own k.

    Returns:
        tuple[dict, list[str]]: kind -> {"key", "file", "digest",
            "trained_at", "importance", "training": (pairs, events,
            calibration events, calibrated)}, and "effects" for every kind but
            the average; and the kinds whose file this run wrote.
    """
    if not kinds:
        return {}, []
    plan = _plan(db, db.data_through + timedelta(days=1), constants)
    if not _passes_gate(plan, constants):
        for kind in kinds:
            not_trained[kind] = _not_trained_reason(
                kind, f"its final model would learn from only {len(plan.pairs)} pairs on "
                      f"{plan.events} event groups")
        return {}, []
    _store_month_k(pconn, _FINAL_LABEL,
                   _plan_k(conn, db, plan.pairs, plan.cutoff, constants, totals))
    try:
        training = _training_set(conn, db, plan, constants, draws, totals)
    except _Untrainable as exc:
        for kind in kinds:
            not_trained[kind] = _not_trained_reason(kind, f"its final model cannot be fitted "
                                                    f"({exc})")
        return {}, []
    finals: dict = {}
    written: list[str] = []
    found: dict = {}
    for kind in kinds:
        if kind == config.MODEL_AVERAGE_KIND and not finals.keys() >= set(config.MODEL_KINDS):
            continue
        if _final_model(pconn, db, out_dir, kind, training, constants, versions, not_trained,
                        histories[kind], finals, found):
            written.append(kind)
    return finals, written


def _final_contract_models(conn: sqlite3.Connection, pconn: sqlite3.Connection, db: _Database,
                           contracts: _Contracts, out_dir: Path, kinds: list[str],
                           constants: _Constants, versions: dict[str, str],
                           not_trained: dict[str, str], histories: dict[str, tuple]
                           ) -> tuple[dict, list[str]]:
    """
    Build or reuse each single-contract kind's final model, on every contract known by the day after the data.

    _final_models' rule for these kinds: a month's model, with the cutoff the
    day after the last day of data.

    Args:
        conn (sqlite3.Connection): The pair database, read-only.
        pconn (sqlite3.Connection): The forecasts file being built.
        db (_Database): The pair database's facts.
        contracts (_Contracts): The single contracts' facts.
        out_dir (Path): The models folder.
        kinds (list[str]): The single-contract kinds still training.
        constants (_Constants): The run's constants.
        versions (dict[str, str]): The installed library versions.
        not_trained (dict[str, str]): Kind -> reason; kinds that fail are added.
        histories (dict[str, tuple]): Each kind's history entries
            (TrainingRun.history), which its file holds.

    Returns:
        tuple[dict, list[str]]: As _final_models gives them, "training"
            counting contracts.
    """
    try:
        training = _contract_training_set(
            conn, contracts,
            _contract_plan(contracts, db.data_through + timedelta(days=1), constants), constants)
    except _Untrainable as exc:
        for kind in kinds:
            not_trained[kind] = _not_trained_reason(kind, f"its final model cannot be fitted "
                                                    f"({exc})")
        return {}, []
    _log_contracts(_FINAL_LABEL, contracts, training)
    finals: dict = {}
    found: dict = {}
    written = [kind for kind in kinds
               if _final_model(pconn, db, out_dir, kind, training, constants, versions,
                               not_trained, histories[kind], finals, found)]
    return finals, written


def _results(pconn: sqlite3.Connection, db: _Database, months: list[date], run: dict) -> dict:
    """
    Work out the per-kind tables, the final model tuples and the manifest entries of a run.

    A kind has results only when its final model exists; its walk-forward
    scores are the history of its months.

    Args:
        pconn (sqlite3.Connection): The forecasts file, complete.
        db (_Database): The database's facts.
        months (list[date]): The tested months.
        run (dict): What _walk_forward returned.

    Returns:
        dict: "entry_check", "calibration", "importance", "history",
            "month_checks", "input_effects", "shap", "conditional_shap",
            "picked", "final_models", "entries" (manifest entries) and
            "trained" (the trained kinds, in config.MODEL_FILE_KINDS order).
    """
    finals = run["finals"]
    trained = [kind for kind in config.MODEL_FILE_KINDS if kind in finals]
    out = {"entry_check": {}, "calibration": {}, "importance": {}, "history": {},
           "month_checks": {}, "input_effects": {}, "shap": {}, "conditional_shap": {},
           "picked": {}, "final_models": (), "entries": [], "trained": trained}
    final_models = []
    for kind in trained:
        history, slices, pooled, hours = run["scores"][kind]
        out["history"][kind] = history
        if slices:
            out["calibration"][kind] = slices
        if finals[kind]["importance"]:
            out["importance"][kind] = finals[kind]["importance"]
        effects, shap, conditional = finals[kind].get("effects", ((), (), ()))
        if effects:
            out["input_effects"][kind], out["shap"][kind] = effects, shap
            out["conditional_shap"][kind] = conditional
        out["entry_check"][kind] = _entry_check(pconn, kind)
        out["month_checks"][kind] = _month_checks(pconn, kind)
        picks = _month_picks(pconn, kind)
        if picks:
            out["picked"][kind] = picks
        final = finals[kind]
        final_models.append((kind, final["file"], final["digest"], final["trained_at"],
                             db.data_through))
        pairs, events, calibration_events, calibrated = final["training"]
        # The file's entry in the manifest, in config's one form of it
        out["entries"].append(config.ModelEntry(
            kind=kind, file=final["file"], digest=final["digest"],
            trained_at=final["trained_at"], data_through=db.data_through,
            versions=tuple(run["versions"].items()),
            tested_months=len(months), first_month=months[0],
            accuracy_ratio=pooled["accuracy_ratio"], brier_score=pooled["brier_score"],
            test_hours=hours, training_pairs=pairs, training_events=events,
            calibration_events=calibration_events, calibrated=calibrated))
    out["final_models"] = tuple(final_models)
    return out


def train(db_file: Path | str, out_dir: Path | str, *, log_file: Path | str) -> TrainingRun:
    """
    Train and test every model on a pair database, and the pair kinds' average when it is on.

    Reads the database read-only (pair_db.open_read_only), works out the
    tested months, then for each month and kind trains the month's model (or
    reuses the one an earlier run kept, while its key is unchanged) and
    forecasts the month's test hours and daily checkpoint hours; then builds
    or reuses each kind's final model and adds new final files to the
    manifest. It writes into out_dir (made when missing): the month models
    (config.MODEL_WALK_FORWARD_DIRNAME), the final model files, the
    manifest, and the forecasts file with its checksum. When no month passes the gate it
    writes nothing and every kind goes to not_trained. Before its first
    write it takes the folder's lock (an flock, so a second run writing
    the same folder refuses at once) and removes the temporary files a
    stopped run left there. A kind whose library
    cannot be loaded, or whose fit fails, goes to not_trained with the
    reason, and so does a single-contract kind that a tested month holds too
    few contracts for; the others go on. The constants are config's MODEL_*
    values as they are when it is called.

    Its log lines (logger "kalshi_betting.model_lab", plain text) go to
    log_file too while it runs: the start (the database, its last day of
    data and the tested months), one line for each tested month and kind
    (trained or reused, its pairs or contracts, event groups and rows, how
    the rows were weighted, whether it was calibrated, the rows forecast and
    the seconds), each final model, how many event groups the single contracts
    of each month form, for each model trained one more line with the
    settings picked for it or why none was, and the finish (seconds, peak
    memory and the manifest's path) or the failure with its traceback.

    Args:
        db_file (Path | str): The pair database (config.PAIR_DATA_FILE for a real run).
        out_dir (Path | str): The models folder (config.MODELS_DIR for a real run).
        log_file (Path | str): The log file (config.MODEL_LAB_LOG_FILE for
            a real run), added to.

    Returns:
        TrainingRun: What the run did and found.

    Raises:
        pair_db.PairDataError: If the database cannot be opened or is not a
            pair database of this format.
        ModelLabError: If its input columns are not laid out as
            pair_features lists them, another training run is writing
            out_dir, another program's change to its forecasts file is
            unfinished, or an unreadable manifest cannot be moved aside.
        ValueError: If a training constant in config is out of its range.
        OSError, sqlite3.Error: If a file cannot be read or written; the old
            forecasts file and manifest are then left as they were, unless
            it was the checksum or the manifest, which are written after
            the new forecasts file is in place.
    """
    return _train(Path(db_file), Path(out_dir), log_file=Path(log_file),
                  constants=_constants_now())


def _train_child(sender: Any, db_file: str, out_dir: str, log_file: str,
                 constants: _Constants) -> None:
    """
    Run one training in the training process, and send back its result or why it failed.

    Args:
        sender (Any): The pipe end the result goes back on.
        db_file (str): The pair database.
        out_dir (str): The models folder.
        log_file (str): The log file.
        constants (_Constants): The calling process's constants.
    """
    try:
        outcome = ("run", _train(Path(db_file), Path(out_dir), log_file=Path(log_file),
                                 constants=constants))
    except BaseException as exc:
        outcome = ("failed", _one_line(exc))
    try:
        sender.send(outcome)
    finally:
        sender.close()


def train_in_process(db_file: Path | str, out_dir: Path | str, *, log_file: Path | str
                     ) -> TrainingRun | str:
    """
    Run train() in a fresh process and wait for it, so its memory is given back when it ends.

    The training process is started with the "spawn" method (a new Python
    interpreter, sharing nothing with this one). It trains with the MODEL_*
    training constants this process reads from config now (_Constants),
    handed over whole; every other config value it reads for itself, from
    config.py as it is on disk, so a value patched only in this process
    does not reach it. Its result comes back through a pipe. Every full
    backtest run calls it (backtest._train_models), on the pair database on
    disk, into config.MODELS_DIR; a returned reason, such as another
    training run holding the models folder's lock, is one WARNING there and
    the backtest goes on.

    Args:
        db_file (Path | str): The pair database.
        out_dir (Path | str): The models folder.
        log_file (Path | str): The log file, added to.

    Returns:
        TrainingRun | str: The run, or one line saying why there is none
            (the error train raised, or how the process ended without
            sending a result, such as a kill).
    """
    constants = _constants_now()
    context = multiprocessing.get_context("spawn")
    receiver, sender = context.Pipe(duplex=False)
    process = context.Process(target=_train_child, name="model-lab",
                              args=(sender, str(db_file), str(out_dir), str(log_file),
                                    constants))
    process.start()
    sender.close()
    try:
        outcome = receiver.recv()
    except EOFError:
        outcome = None
    finally:
        receiver.close()
    process.join()
    if outcome is None:
        return (f"the training process ended (exit code {process.exitcode}) before it sent "
                f"its result")
    status, value = outcome
    if status == "run":
        return value
    return f"the training failed: {value}"


# ── The command line ───────────────────────────────────────────────────────────

def _show_pins() -> int:
    """
    Print, for each kind, the newest final model file that passes the model check, as a --model argument.

    Reads the manifest of the folder a live run in model mode would read
    (config.read_model_manifest, config.MODELS_DIR as it is now) and checks
    each kind's files, newest first, with config.check_model_pin until one
    passes. That one is printed as a ready main.py argument,
    --model='<config.model_pin_to_json's object as JSON>'. A kind with no
    file that passes is named, with what is wrong with its newest file, but
    for the average and the single-contract kinds when the manifest lists no
    file of theirs: not every run makes one. A last line says that such an
    argument trades real money in a production run, and how to try it with
    no orders.

    Returns:
        int: 0 when at least one kind has a file that passes, else 1.
    """
    # The manifest read into entries: newest first, damaged entries skipped
    entries = config.read_model_manifest()
    print(f"The newest model file of each kind that passes the model check, in "
          f"{config.MODELS_DIR}:")
    found = 0
    for kind in config.MODEL_FILE_KINDS:
        name = config.MODEL_NAMES[kind]
        listed = [entry for entry in entries if entry.kind == kind]
        if not listed and (kind == config.MODEL_AVERAGE_KIND or config.is_contract_kind(kind)):
            # Not every run is asked for one, so none is nothing to report
            continue
        if not listed:
            print(f"{name}: none (the manifest lists no {name} model file)")
            continue
        newest_problem = None
        for entry in listed:
            pin = config.ModelPin(kind=entry.kind, file=entry.file, digest=entry.digest)
            # The model check: the file's bytes, its manifest entry and the library versions
            problem = config.check_model_pin(pin)
            if problem is None:
                print(f"{name}, trained {entry.trained_at:%Y-%m-%d %H:%M:%S} UTC on data "
                      f"through {entry.data_through.isoformat()}:")
                # The pin's one JSON form, quoted for a shell
                print("--model=" + shlex.quote(json.dumps(config.model_pin_to_json(pin))))
                found += 1
                break
            if newest_problem is None:
                newest_problem = problem
        else:
            print(f"{name}: none passes the model check (the newest: {newest_problem})")
    print("Model mode trades real money: main.py --mode prod with one of these --model "
          "arguments sends real orders sized at that model's forecasts. Add --dry-run to "
          "try one with no orders.")
    return 0 if found else 1


def _print_run(run: TrainingRun, log_file: Path, *, show_pins_hint: bool) -> None:
    """
    Print what a training run did: its tested months, each kind's final model, and its files.

    Args:
        run (TrainingRun): The run.
        log_file (Path): Its log file.
        show_pins_hint (bool): Whether to say how to print the --model
            arguments (only when the run wrote to config.MODELS_DIR, the
            folder --show-pins reads).
    """
    months = run.tested_months
    if months:
        print(f"Tested months: {_month_text(months[0])} to {_month_text(months[-1])} "
              f"({len(months)} months)")
    else:
        print("Tested months: none")
    files = {kind: file for kind, file, *_ in run.final_models}
    for kind in config.MODEL_FILE_KINDS:
        if kind in files:
            how = "trained" if kind in run.finals_trained else "kept from an earlier run"
            print(f"{config.MODEL_NAMES[kind]}: {run.out_dir / files[kind]} ({how})")
        elif kind in config.MODEL_KINDS or kind in run.not_trained:
            # The average and the single-contract kinds are only missed by a run asked for them
            print(run.not_trained.get(kind, f"The {config.MODEL_NAMES[kind]} model was not "
                                            "trained."))
    if run.predictions_file is not None:
        print(f"Forecasts: {run.predictions_file}")
    manifest = run.out_dir / config.MODEL_MANIFEST_FILENAME
    if manifest.exists():
        print(f"Manifest: {manifest}")
    print(f"Log: {log_file}")
    memory = f", peak memory {run.peak_mib:,.0f} MiB" if run.peak_mib is not None else ""
    print(f"Finished in {run.seconds:,.0f} s{memory}")
    if show_pins_hint and run.final_models:
        print("python3 -m kalshi_betting.model_lab --show-pins prints each kind's newest model "
              "file that passes the model check as a --model argument")


def main(argv: list[str] | None = None) -> int:
    """
    Train the models from the pair database already on disk, or print the model pins: the command line.

    python3 -m kalshi_betting.model_lab [--db PATH] [--out DIR] trains in
    this process (train) from the pair database (--db, default
    config.PAIR_DATA_FILE) into the models folder (--out, default
    config.MODELS_DIR), sends no request to Kalshi, logs to
    config.MODEL_LAB_LOG_FILE (read when it runs; added to) and to the
    terminal (stderr), and prints what it did. --out may name a folder
    anywhere, as the caller chooses. --show-pins trains nothing: it prints
    each kind's newest final model in config.MODELS_DIR that passes
    config.check_model_pin, as a ready --model argument, and names the
    kinds with none; it takes neither --db nor --out, since it checks the
    folder a live run in model mode would read (config.MODELS_DIR). Options
    must be spelled in full.

    Args:
        argv (list[str] | None): The arguments; None reads sys.argv.

    Returns:
        int: 0 when the training left at least one kind's final model (or,
            with --show-pins, when at least one kind has a file that
            passes); 1 when it left none, or failed (one line on stderr;
            the log has the details). A usage error exits 2 (argparse).
    """
    parser = argparse.ArgumentParser(
        prog="python3 -m kalshi_betting.model_lab", allow_abbrev=False,
        description="Train and test the models on the pair database already on "
                    "disk, month by month, and build each kind's final model. Sends no "
                    "request to Kalshi.")
    parser.add_argument("--db", type=Path, default=None,
                        help="the pair database to train on (default: pair_data.sqlite in "
                             "the repository root)")
    parser.add_argument("--out", type=Path, default=None,
                        help="the models folder to write (default: models/ in the "
                             "repository root)")
    parser.add_argument("--show-pins", action="store_true",
                        help="train nothing; print each kind's newest model file in models/ "
                             "that passes the model check, as a --model argument")
    args = parser.parse_args(argv)
    if args.show_pins:
        if args.db is not None or args.out is not None:
            parser.error("--show-pins checks the models folder a live run in model mode would "
                         "read (models/ in the repository root), so it takes neither --db nor "
                         "--out")
        return _show_pins()
    db_file = args.db if args.db is not None else config.PAIR_DATA_FILE
    out_dir = args.out if args.out is not None else config.MODELS_DIR
    log_file = Path(config.MODEL_LAB_LOG_FILE)
    console = logging.StreamHandler(sys.stderr)
    console.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(console)
    try:
        run = train(db_file, out_dir, log_file=log_file)
    except Exception as exc:
        print(f"model_lab: the training failed: {_one_line(exc)} ({log_file} has the details)",
              file=sys.stderr)
        return 1
    finally:
        logger.removeHandler(console)
    _print_run(run, log_file, show_pins_hint=args.out is None)
    return 0 if run.final_models else 1


if __name__ == "__main__":
    raise SystemExit(main())
