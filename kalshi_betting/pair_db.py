"""
File: pair_db.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    The pair database's tables, its writer and its read-only reader. The
    pair database is one SQLite file (config.PAIR_DATA_FILE, pair_data.sqlite
    in PROJECT_ROOT) of settled potential time-series pairs: one question at
    two deadlines, where the pair is YES on contract A, the one whose wording
    states the earlier deadline, and NO on contract B, the later one. A pair
    pays $1 unless the event happens between the two deadlines.

    Its tables: meta (facts about the whole database, META_KEYS), contracts
    (one row per contract), pairs (one row per pair, with its outcome),
    snapshots (one row per pair per whole UTC hour both contracts were open,
    with the columns pair_features.SNAPSHOT_COLUMNS lists), onehot_columns
    (what each one-hot column stands for, in Kalshi's words), pair_onehot
    (one row per pair: 1 or 0 for each Kalshi category and tag its contracts
    carry), single_contracts (one row per contract stored on its own, with
    its question, result, event types and how many hours it was quoted) and
    contract_hours (one row per such contract per whole UTC hour at which it
    had a quoted price, with the columns pair_features.CONTRACT_COLUMNS lists
    and a draw by which a share of the hours can be chosen). Its two views:
    pair_hours (each hourly row with both contracts' titles, categories, tags
    and outcomes, for reading) and modelling (each hourly row of every pair
    but the impossible ones, with the columns a pair model may read, no
    category or tag text, and the pair's outcome; the pair models learn only
    from its rows with buyable = 1, the hours in which the pair could be
    bought).

    The layout is made in two steps, create_tables (the tables whose columns
    are fixed) and then finish_layout (the one-hot table, the two indexes and
    both views). open_read_only opens a database for reading, refusing
    (PairDataError) a file that is not a pair database of this format. The
    test database
    (tests/pair_data_fixture.py) is built through the two steps, and the
    tests open it with open_read_only. write_pair_data writes a whole
    database from a list of potential pairs (PotentialPair, two PotentialLeg
    records each), a list of single contracts (PotentialContract, a
    PotentialLeg with its question) and ways to read each contract's cached
    candles (hourly and one-minute) and trades, through the same two steps,
    into a temporary file that takes the old database's
    place only once it is complete, and only when it keeps the fewest pairs
    its caller asks for (min_pairs; a build under it raises
    TooFewPairsError). stored_pair_count counts the pairs a database holds,
    through open_read_only.

Dependencies:
    Imports config (PAIR_DATA_FILE, PAIR_DATA_FORMAT, PAIR_DATA_START_DATE
    and the writer's two sizes, PAIR_DATA_LEG_CACHE_SIZE and
    PAIR_DATA_INSERT_BATCH_ROWS), pair_features (the snapshot and contract
    column names, the event types, the list of columns a model may read, the
    one-hot name check, every column's computation and the rule that files a
    contract under its category and tags, contract_labels), memory_use (the
    writer's peak memory), numpy and
    the standard library. It never imports the backtester. Imported by
    backtester (PotentialLeg, PotentialPair and PotentialContract, which
    potential_pairs builds its list of), backtest (whose _refresh_pair_data hands that list
    to write_pair_data on every full backtest run, the one place the two
    meet, with the fewest pairs to keep, worked out from stored_pair_count
    on the old file), pair_page (which opens a database with open_read_only),
    model_lab (which opens one with open_read_only to train the models, reads
    the meta key of the model input columns, MODEL_INPUT_COLUMNS_KEY, and
    uses files_beside for the models' forecasts), new_models (which opens one with
    open_read_only to read when it was built, and uses files_beside for this
    database and for the models' forecasts), tests/pair_data_fixture.py,
    tests/model_lab_fixture.py and the tests.

Notes:
    Every pair has exactly one row in pair_onehot, the impossible pairs
    included, holding 0 or 1 in every one-hot column. Whoever writes a
    database writes that row for every pair: the modelling view joins it, so
    a pair without one would be missing from the view. open_read_only
    refuses a database with such a pair, so no reader ever sees a pair
    silently left out. It also refuses a pair that disagrees with its two
    contracts' rows (a missing contract, a resolution, the ladder flag or the
    category that differs, or a gap in days that is not the days between
    the stated deadlines). Those checks read the small tables only: whoever
    writes a database must also make sure every hourly row belongs to a
    stored pair and that each pair's first_ts, last_ts and hours match its
    hourly rows, since checking the large hourly table on every open would
    be slow.

    A single contract is never a reason to refuse the build: one that cannot
    be stored is counted in the meta table (_write_contracts). The writer's
    refusals of a time after the day the data was gathered, and of two
    different records of one ticker, read the pairs' contracts only.

    The tables' CHECK constraints refuse the self-contradicting rows that
    _layout_statements lists, including a number of the wrong kind: a numpy
    number other than a 64-bit float, handed to SQLite directly, would
    otherwise be stored as bytes.

    One-hot names are checked (pair_features.checked_onehot_names) before
    any SQL is built from them, and every name that goes into SQL here is
    also double-quoted.

    write_pair_data never leaves a half-written database behind: on any
    failure it removes its temporary file and leaves the old database as it
    was. A build stopped so hard that it could not clean up (a process
    killed outright) leaves its temporary file behind; the next build
    removes it once that process has ended, never while it still runs. It
    writes in SQLite's ordinary mode with the journal off, never in
    write-ahead-log mode, and refuses to swap while a journal, write-ahead
    log or shared-memory file sits beside the old database, since SQLite
    would read such a file as part of the new one. It binds only plain
    Python numbers, and a missing value as None (NULL).
"""
import contextlib
import functools
import itertools
import json
import logging
import math
import numbers
import os
import re
import sqlite3
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np

from . import config, memory_use, pair_features


class PairDataError(Exception):
    """A pair database cannot be used: missing, damaged, or not of this format."""


class TooFewPairsError(PairDataError):
    """
    A build was refused because it would store fewer pairs than its caller's floor (min_pairs).

    A PairDataError like the others, so a caller that catches those catches
    this too; its own class lets a backtest run say how the floor was set
    and how to get past it.
    """


# The meta table's key for the database's format, which open_read_only reads
FORMAT_KEY = "format"
# ... and for the JSON list of the columns a model may read
MODEL_INPUT_COLUMNS_KEY = "model_input_columns"
# The meta keys that count pairs the build set aside: "impossible" pairs are
# kept in the pairs table but left out of the modelling view; the pairs the
# other counts name are left out of the database, each under the first of
# these reasons it fails, in the order write_pair_data tests them
LEFT_OUT_KEYS = ("impossible", "deadline_unread", "same_day_deadlines", "duplicate",
                 "no_close_time", "no_settlement_time", "bad_result", "no_candles",
                 "never_open_together")
# The meta keys whose values write_pair_data's caller hands it (its
# provenance argument): facts about the market data the pairs were found in,
# which the writer itself never sees. backtester.potential_pairs works out
# every one of them (PotentialPairList.provenance)
PROVENANCE_KEYS = ("grouped_records", "corpus_file", "corpus_assembled_at",
                   "archive_cutoff", "corpus_records", "eligible_records", "groups",
                   "potential_pairs", "candle_fill_failures", "minute_fill_failures")

# Every key of the meta table, with its plain meaning. Each value is stored
# as text, in the form its meaning gives: a name (the format, or a file
# name), a whole number written out, a date or time in ISO form, or a JSON
# list (the peak memory, the corpus file's name and its two times are empty
# text when not known)
META_KEYS: dict[str, str] = {
    FORMAT_KEY: ("The database's format, config.PAIR_DATA_FORMAT when it was "
                 "built; a reader refuses any other."),
    "built_at": "When the database was built: a UTC time, YYYY-MM-DDTHH:MM:SSZ.",
    "start_date": ("The first day the database covers (config.PAIR_DATA_START_DATE), "
                   "YYYY-MM-DD."),
    "data_through": ("The UTC day the market data read for the database was "
                     "gathered, YYYY-MM-DD: nothing from after that day was read."),
    MODEL_INPUT_COLUMNS_KEY: ("The columns a model may read, as a JSON list in "
                              "order (pair_features.model_input_columns)."),
    "impossible": ("How many pairs settled A YES with B NO, which nested deadlines "
                   "rule out: kept in the pairs table, left out of the modelling view."),
    "deadline_unread": ("How many pairs were left out because a contract's stated "
                        "deadline could not be read from its wording."),
    "same_day_deadlines": ("How many pairs were left out because both contracts' "
                           "wording states the same day."),
    "duplicate": ("How many pairs were left out because the same two contracts "
                  "came earlier in the list of potential pairs, in either order "
                  "(the first is kept)."),
    "no_close_time": ("How many pairs were left out because a contract's market "
                      "has no recorded close time."),
    "no_settlement_time": ("How many pairs were left out because a contract has no "
                           "recorded settlement time."),
    "bad_result": ("How many pairs were left out because a contract's result is "
                   "neither 'yes' nor 'no'."),
    "no_candles": ("How many pairs were left out because a contract's hourly "
                   "candles could not be read, or it has none."),
    "never_open_together": ("How many pairs were left out because there was no "
                            "whole hour, before the first of the two closes and "
                            "the two settlements, in which both contracts had a "
                            "candle."),
    "reordered_from_raw_list": (
        "How many pairs are stored in the opposite order from the backtest's raw "
        "list of pairs, which orders a pair on two events by their actual closes; "
        "this database orders every pair by its stated deadlines."),
    "single_contracts": ("How many contracts the single_contracts table holds: each "
                         "contract handed to the build on its own, in a pair or not, "
                         "that it could store."),
    "contract_hours": "How many hourly rows the contract_hours table holds.",
    "contracts_without_candles": ("How many single contracts were left out because their "
                                  "hourly candles could not be read, or they have none."),
    "contracts_without_minutes": ("How many stored single contracts have no one-minute "
                                  "candles, so their volatilities are empty."),
    "contracts_without_trades": ("How many stored single contracts' trades are not known "
                                 "in full, so their net buying is empty."),
    "contracts_left_out": ("How many single contracts were left out for their own "
                           "record: no question, no stated deadline read from their "
                           "wording or one of 31 December 9999 (the last day a date can "
                           "hold), a result that is neither 'yes' nor 'no', no close "
                           "time, no settlement time, or a time after the day the data "
                           "was gathered."),
    "pairs_with_other_event_types": ("How many stored pairs' two contracts differ in "
                                     "their own event types: the kind of event their "
                                     "titles are about, or who decides it."),
    "grouped_records": ("How many settled contracts were in a group of two or more "
                        "that share one question and outcome label, the groups pairs "
                        "are looked for in (every one of them passed the wording test "
                        "eligible_records counts)."),
    "corpus_file": ("The name of the file of settled contracts the pairs were found "
                    "in, in the backtest's cache folder (backtest_cache); empty when "
                    "they were not read from a file."),
    "corpus_assembled_at": ("When that file was put together or last brought up to "
                            "date: a UTC time, YYYY-MM-DDTHH:MM:SSZ; empty when the "
                            "file does not record it. It holds no contract that "
                            "settled after this time."),
    "archive_cutoff": ("Kalshi's archive cutoff when that file was put together or "
                       "last brought up to date (contracts that settled before it come "
                       "from Kalshi's archive, later ones from its live listing): a UTC "
                       "time, YYYY-MM-DDTHH:MM:SSZ; empty when the file does not record "
                       "it."),
    "corpus_records": ("How many settled contracts the pairs were looked for in (that "
                       "file's, or a list's when no file was read): every contract with "
                       "a yes or no result that settled from the start date on, one "
                       "record per ticker, combo markets left out, less those whose own title "
                       "or outcome label already rules out every pair."),
    "eligible_records": ("How many of those contracts are worded as a cumulative "
                         "deadline that names a date ('by <date>'), the wording test: "
                         "only such contracts can make a time-series pair."),
    "groups": ("How many groups there are of two or more contracts that passed the "
               "wording test and share one question and outcome label."),
    "potential_pairs": ("How many potential pairs the list the database was built from "
                        "held, before the writer left any out."),
    "candle_fill_failures": ("How many of those pairs' contracts got no hourly candles "
                             "when the candle cache was filled: none were served, or "
                             "the contract has no close time to end a request at."),
    "minute_fill_failures": ("How many of those pairs' contracts with hourly candles got no "
                             "one-minute candles, so their volatilities are empty."),
    "peak_memory_mib": (
        "The most memory the process that built the database had held in RAM "
        "by the end of the build (its peak resident set size, which counts "
        "whatever ran before the build in the same process), in MiB "
        "(mebibytes), as a whole number; empty when the system does not report it."),
}

# What a one-hot column can stand for, and which contract it can describe
ONEHOT_KINDS = ("category", "tag")
ONEHOT_LEGS = ("a", "b")

# The columns both views start each row with: the pair's number and hour,
# then its two tickers
_VIEW_KEYS = ("s.pair_id", "s.ts", "p.ticker_a", "p.ticker_b")

# The pair facts the pair_hours view adds to each hourly row, after the
# pair's two tickers: both contracts' titles, categories and tags, then both
# outcomes and what the pair paid
_PAIR_HOURS_FACTS = (
    ("ca.title", "a_title"), ("cb.title", "b_title"),
    ("ca.category", "a_category"), ("ca.tags", "a_tags"),
    ("cb.category", "b_category"), ("cb.tags", "b_tags"),
    ("p.a_resolved_yes", "a_resolved_yes"), ("p.b_resolved_yes", "b_resolved_yes"),
    ("p.pair_paid", "pair_paid"))

# The outcome columns the modelling view ends each row with, from the pairs
# table: never on the list of columns a model may read
_MODELLING_OUTCOMES = ("pair_paid", "a_resolved_yes", "b_resolved_yes", "label_known_ts")

# The reader's check of every pair against its two contracts' rows: it counts
# the pairs where a contract's row is missing, a resolution or the ladder flag
# (1 for two rungs of one event) differs from what the contracts' rows say,
# the category is not contract A's, or gap_days is not the days between the
# two stated deadlines (so A's deadline is the earlier one, since gap_days is
# above 0)
_PAIRS_AGAINST_CONTRACTS = """SELECT COUNT(*) FROM pairs AS p
LEFT JOIN contracts AS ca ON ca.ticker = p.ticker_a
LEFT JOIN contracts AS cb ON cb.ticker = p.ticker_b
WHERE ca.ticker IS NULL OR cb.ticker IS NULL
  OR p.a_resolved_yes IS NOT ca.resolved_yes
  OR p.b_resolved_yes IS NOT cb.resolved_yes
  OR p.ladder IS NOT (ca.event_ticker = cb.event_ticker)
  OR p.category IS NOT ca.category
  OR p.gap_days IS NOT (julianday(cb.stated_deadline) - julianday(ca.stated_deadline))"""

# Every SQLite database file starts with these 16 bytes, in a 100-byte
# header whose bytes 18 and 19 say how the file is written: 1 for SQLite's
# ordinary mode (a rollback journal), 2 for write-ahead-log mode
_SQLITE_HEADER_START = b"SQLite format 3\x00"
_SQLITE_HEADER_BYTES = 100
_WAL_VERSION_BYTES = slice(18, 20)
_WAL_MODE_VERSION = 2
# The files SQLite can leave beside a database: its rollback journal and its
# write-ahead log
_SIDE_FILE_SUFFIXES = ("-journal", "-wal")
# The files beside the database that stop write_pair_data swapping a new one
# in: the two the reader refuses, and the shared-memory file SQLite keeps
# beside a database in write-ahead-log mode while it is open
_SWAP_BLOCKING_SUFFIXES = (*_SIDE_FILE_SUFFIXES, "-shm")
# The suffix of the rollback journal SQLite can leave beside any database file,
# the writer's temporary file included
_JOURNAL_SUFFIX = "-journal"

# The word each one-hot kind takes in a column's name: "a_cat_sports" for a
# category, "a_tag_basketball" for a tag
_ONEHOT_NAME_KINDS = {"category": "cat", "tag": "tag"}
# Every run of characters other than the letters a to z and the digits 0 to 9
# (in a label already lower-cased), which a one-hot column's name turns into
# one underscore; an accented letter such as "é" is one of those characters
_NOT_NAME_CHARACTERS = re.compile(r"[^a-z0-9]+")
# The word a one-hot column's name uses for a label with no letter or digit
_EMPTY_LABEL_WORD = "x"
# The two results a settled contract can have
_RESULTS = ("yes", "no")
# The format of the meta table's built_at: a UTC time to the second
_BUILT_AT_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
# Bytes in a MiB (mebibyte), for the log
_BYTES_PER_MIB = 1024 * 1024
# The columns the writer fills in the contracts table and the pairs table, in
# table order
_CONTRACT_COLUMNS = ("ticker", "event_ticker", "series", "event_title", "title", "subtitle",
                     "category", "tags", "stated_deadline", "open_ts", "close_ts",
                     "settlement_ts", "result", "resolved_yes", "fee_multiplier")
_PAIR_COLUMNS = ("pair_id", "ticker_a", "ticker_b", "group_key",
                 *pair_features.PAIR_INPUT_COLUMNS, "category", "a_resolved_yes",
                 "b_resolved_yes", "pair_paid", "impossible", "label_known_ts", "first_ts",
                 "last_ts", "hours")
# Those of the single contracts' two tables, likewise
_SINGLE_CONTRACT_COLUMNS = ("contract_id", "ticker", "event_ticker", "series", "event_title",
                            "title", "subtitle", "category", "tags", "question",
                            "stated_deadline", "open_ts", "close_ts", "settlement_ts",
                            "resolved_yes", "first_quoted_ts", "quoted_hours",
                            *pair_features.EVENT_TYPE_COLUMNS)
_CONTRACT_HOUR_COLUMNS = ("contract_id", "ts", "draw", *pair_features.CONTRACT_COLUMNS)


@dataclass(frozen=True)
class OnehotColumn:
    """
    One one-hot column of a pair database: 1 when the pair's contract carries
    a given Kalshi category or tag, 0 when not.

    Attributes:
        name (str): The column's name in pair_onehot and the modelling view,
            e.g. "a_cat_sports"; it must pass pair_features.checked_onehot_names.
        kind (str): "category" or "tag" (ONEHOT_KINDS).
        leg (str): "a" for contract A (the earlier stated deadline) or "b"
            for contract B (ONEHOT_LEGS).
        label (str): Kalshi's own words for the category or tag, e.g. "Sports".
    """
    name: str
    kind: str
    leg: str
    label: str


def _quoted(name: str) -> str:
    """
    Quote a column name for SQL.

    Args:
        name (str): The name, already checked (a fixed column name or one
            that passed pair_features.checked_onehot_names).

    Returns:
        str: The name inside double quotes, any double quote in it doubled.
    """
    return '"' + name.replace('"', '""') + '"'


def _sql_list(words: tuple[str, ...]) -> str:
    """
    Write fixed words as an SQL list of text values, for a CHECK (... IN ...).

    Args:
        words (tuple[str, ...]): Fixed lower-case words from this module's
            constants (ONEHOT_KINDS, ONEHOT_LEGS), never outside input.

    Returns:
        str: e.g. "('category', 'tag')", any single quote in a word doubled.
    """
    return "(" + ", ".join("'" + word.replace("'", "''") + "'" for word in words) + ")"


def _number_check(name: str, *, kind: str, may_be_empty: bool) -> str:
    """
    Write a CHECK that a column holds a number of one SQLite kind.

    SQLite keeps a value of any kind in any column, so without this check a
    value of the wrong kind (bytes, which is what a numpy number other than
    a 64-bit float becomes when handed to SQLite directly) would be stored
    and handed to every reader. Before the check runs, the column's declared
    type turns a whole number into a REAL in a REAL column and a whole REAL
    into an INTEGER in an INTEGER column, so those pass; Python's
    float("nan") is stored as empty (NULL), so it passes only where the
    column may be empty.

    Args:
        name (str): The column, a fixed name.
        kind (str): "real" or "integer", as SQLite's typeof() names them.
        may_be_empty (bool): Whether the column may hold NULL.

    Returns:
        str: The CHECK clause.
    """
    kinds = (kind, "null") if may_be_empty else (kind,)
    return f"CHECK (typeof({_quoted(name)}) IN {_sql_list(kinds)})"


def _checked_onehot(onehot: Iterable[OnehotColumn]) -> tuple[OnehotColumn, ...]:
    """
    Check the one-hot columns finish_layout is to make, before any SQL is built.

    Args:
        onehot (Iterable[OnehotColumn]): The one-hot columns, in table order.

    Returns:
        tuple[OnehotColumn, ...]: The same columns, in the same order.

    Raises:
        ValueError: If an entry is not an OnehotColumn, a name fails
            pair_features.checked_onehot_names, a kind is not in ONEHOT_KINDS,
            a leg is not in ONEHOT_LEGS, a label is not a non-empty string, or
            two columns stand for the same kind, leg and label.
    """
    columns = tuple(onehot)
    for column in columns:
        if not isinstance(column, OnehotColumn):
            raise ValueError(f"a one-hot column must be an OnehotColumn, not {column!r}")
    # The names go into SQL below: checked first, whatever quoting follows
    pair_features.checked_onehot_names(column.name for column in columns)
    seen: set[tuple[str, str, str]] = set()
    for column in columns:
        if column.kind not in ONEHOT_KINDS:
            raise ValueError(f"one-hot column {column.name!r} has kind {column.kind!r}, "
                             f"not one of {ONEHOT_KINDS}")
        if column.leg not in ONEHOT_LEGS:
            raise ValueError(f"one-hot column {column.name!r} has leg {column.leg!r}, "
                             f"not one of {ONEHOT_LEGS}")
        if not isinstance(column.label, str) or not column.label:
            raise ValueError(f"one-hot column {column.name!r} has no label")
        stands_for = (column.kind, column.leg, column.label)
        if stands_for in seen:
            raise ValueError(f"one-hot column {column.name!r} repeats {stands_for}")
        seen.add(stands_for)
    return columns


def _view_widths(onehot_names: tuple[str, ...]) -> tuple[int, int, int]:
    """
    Count the columns of the two views and of pair_onehot, from the same
    names _layout_statements builds them from.

    Args:
        onehot_names (tuple[str, ...]): The one-hot column names, already
            checked by pair_features.checked_onehot_names.

    Returns:
        tuple[int, int, int]: The columns of pair_hours, of modelling and of
            pair_onehot.
    """
    pair_hours = len(_VIEW_KEYS) + len(_PAIR_HOURS_FACTS) + len(pair_features.SNAPSHOT_COLUMNS)
    # The modelling view lists every column a model may read, by that list's
    # one definition, between its keys and its outcomes
    modelling = (len(_VIEW_KEYS) + len(pair_features.model_input_columns(onehot_names))
                 + len(_MODELLING_OUTCOMES))
    return pair_hours, modelling, 1 + len(onehot_names)


def _refuse_too_many_columns(conn: sqlite3.Connection, onehot_names: tuple[str, ...]) -> None:
    """
    Refuse, before any SQL runs, one-hot columns that would make a table or
    view wider than SQLite allows.

    SQLite allows each table and view at most so many columns (2,000 unless
    it was built otherwise, read here from the connection). The modelling view is
    the widest: its fixed columns plus every one-hot column. Refused here, a
    database with too many Kalshi categories and tags fails with a message
    that says so, before anything is made, rather than with SQLite's own
    error part way through.

    Args:
        conn (sqlite3.Connection): The connection the layout is to be made on.
        onehot_names (tuple[str, ...]): The one-hot column names, already
            checked by pair_features.checked_onehot_names.

    Raises:
        PairDataError: If a view or pair_onehot would have more columns than
            the connection allows.
    """
    limit = conn.getlimit(sqlite3.SQLITE_LIMIT_COLUMN)
    widest = max(_view_widths(onehot_names))
    if widest > limit:
        raise PairDataError(
            f"{len(onehot_names)} one-hot columns would give a table or view of the pair "
            f"database {widest} columns, more than the {limit} SQLite allows")


def _layout_statements(onehot_names: tuple[str, ...]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """
    Write the SQL that makes every table, both indexes and both views, in two steps.

    The first step makes the tables whose columns are fixed (create_tables
    runs it); the second makes pair_onehot, whose columns are the one-hot
    columns, the snapshots_ts and contract_hours_draw indexes and both views
    (finish_layout runs it), so a writer can learn the one-hot columns from
    the pairs it stored and build the indexes after the hourly rows are in.

    Beyond the keys, the tables' CHECK constraints refuse these rows: a
    contract's result other than 'yes' or 'no', a resolved_yes that
    disagrees with it, or a stated deadline that is not an ISO date
    (YYYY-MM-DD); a pair of one ticker with itself, a gap of 0 days or
    fewer, a flag other than 0 or 1, an impossible flag that disagrees with
    the resolutions, or a pair_paid that does not follow from them (empty
    exactly when impossible, else 1 unless A settled NO and B YES); a
    one-hot or buyable value other than 0 or 1; a one-hot kind or leg
    outside ONEHOT_KINDS or ONEHOT_LEGS; a single contract's resolved_yes or
    event type other than 0 or 1, its stated deadline not an ISO date, or a
    second contract of one ticker; a second row of one contract and hour;
    and a number of the wrong kind (_number_check) in any other numeric
    column.

    Args:
        onehot_names (tuple[str, ...]): The one-hot column names, already
            checked by pair_features.checked_onehot_names, in table order.

    Returns:
        tuple[tuple[str, ...], tuple[str, ...]]: The first step's CREATE
            statements (meta, contracts, pairs, snapshots, onehot_columns,
            single_contracts and contract_hours), then the second step's
            (pair_onehot, the snapshots_ts and contract_hours_draw indexes,
            pair_hours and modelling), each in the order they must run.
    """
    snapshot_columns = ",\n  ".join(
        f"{_quoted(name)} INTEGER NOT NULL CHECK ({_quoted(name)} IN (0, 1))"
        if name == "buyable"
        else f"{_quoted(name)} REAL {_number_check(name, kind='real', may_be_empty=True)}"
        for name in pair_features.SNAPSHOT_COLUMNS)
    # The kind of number each other numeric column holds: whole numbers that
    # must be there (pair and contract numbers, times in Unix seconds, days,
    # counts), the contracts' times and first quoted hours, which may be empty,
    # and the fee multiplier and the draw, each a REAL
    number = {name: _number_check(name, kind="integer", may_be_empty=False)
              for name in ("pair_id", "contract_id", "ts", "gap_days", "label_known_ts",
                           "first_ts", "last_ts", "hours", "quoted_hours")}
    number.update({name: _number_check(name, kind="integer", may_be_empty=True)
                   for name in ("open_ts", "close_ts", "settlement_ts", "first_quoted_ts")})
    number.update({name: _number_check(name, kind="real", may_be_empty=False)
                   for name in ("fee_multiplier", "draw")})
    # A single contract's 0 or 1 for each event type, and each hourly column of
    # its hours, a REAL that may be empty
    event_type_columns = ",\n  ".join(
        f"{_quoted(name)} INTEGER NOT NULL CHECK ({_quoted(name)} IN (0, 1))"
        for name in pair_features.EVENT_TYPE_COLUMNS)
    contract_columns = ",\n  ".join(
        f"{_quoted(name)} REAL {_number_check(name, kind='real', may_be_empty=True)}"
        for name in pair_features.CONTRACT_COLUMNS)
    onehot_columns = "".join(
        f",\n  {_quoted(name)} INTEGER NOT NULL CHECK ({_quoted(name)} IN (0, 1))"
        for name in onehot_names)
    snapshot_select = ", ".join(f"s.{_quoted(name)}" for name in pair_features.SNAPSHOT_COLUMNS)
    pair_hours_facts = ", ".join(f"{source} AS {_quoted(alias)}"
                                 for source, alias in _PAIR_HOURS_FACTS)
    # The pair facts a model may read: the days between the deadlines, and a
    # 0 or 1 for each of the others (the ladder flag and the event types)
    pair_facts = ",\n  ".join(
        f"gap_days INTEGER NOT NULL {number['gap_days']} CHECK (gap_days > 0)"
        if name == "gap_days"
        else f"{_quoted(name)} INTEGER NOT NULL CHECK ({_quoted(name)} IN (0, 1))"
        for name in pair_features.PAIR_INPUT_COLUMNS)
    # The modelling view lists the columns a model may read in that list's
    # order: the hourly columns, the pair facts, then the one-hot columns
    model_inputs = []
    for name in pair_features.model_input_columns(onehot_names):
        table = ("p" if name in pair_features.PAIR_INPUT_COLUMNS
                 else "o" if name in onehot_names else "s")
        model_inputs.append(f"{table}.{_quoted(name)}")
    outcomes = ", ".join(f"p.{_quoted(name)}" for name in _MODELLING_OUTCOMES)
    view_keys = ", ".join(_VIEW_KEYS)
    tables = (
        "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
        f"""CREATE TABLE contracts (
  ticker TEXT PRIMARY KEY,
  event_ticker TEXT NOT NULL,
  series TEXT NOT NULL,
  event_title TEXT,
  title TEXT,
  subtitle TEXT,
  category TEXT,
  tags TEXT NOT NULL,
  stated_deadline TEXT NOT NULL CHECK (date(stated_deadline) IS stated_deadline),
  open_ts INTEGER {number['open_ts']},
  close_ts INTEGER {number['close_ts']},
  settlement_ts INTEGER {number['settlement_ts']},
  result TEXT NOT NULL CHECK (result IN ('yes', 'no')),
  resolved_yes INTEGER NOT NULL CHECK (resolved_yes = (result = 'yes')),
  fee_multiplier REAL NOT NULL {number['fee_multiplier']}
) WITHOUT ROWID""",
        # A pair pays $1 when both contracts settled alike, $0 when A settled
        # NO and B YES, and nothing is recorded for A YES with B NO (impossible)
        f"""CREATE TABLE pairs (
  pair_id INTEGER PRIMARY KEY,
  ticker_a TEXT NOT NULL,
  ticker_b TEXT NOT NULL,
  group_key TEXT NOT NULL,
  {pair_facts},
  category TEXT,
  a_resolved_yes INTEGER NOT NULL CHECK (a_resolved_yes IN (0, 1)),
  b_resolved_yes INTEGER NOT NULL CHECK (b_resolved_yes IN (0, 1)),
  pair_paid INTEGER CHECK (pair_paid IN (0, 1)),
  impossible INTEGER NOT NULL
    CHECK (impossible = (a_resolved_yes = 1 AND b_resolved_yes = 0)),
  label_known_ts INTEGER NOT NULL {number['label_known_ts']},
  first_ts INTEGER NOT NULL {number['first_ts']},
  last_ts INTEGER NOT NULL {number['last_ts']},
  hours INTEGER NOT NULL {number['hours']},
  UNIQUE (ticker_a, ticker_b),
  CHECK (ticker_a <> ticker_b),
  CHECK ((pair_paid IS NULL) = (impossible = 1)),
  CHECK (pair_paid IS NULL OR pair_paid = (a_resolved_yes = 1 OR b_resolved_yes = 0))
)""",
        f"""CREATE TABLE snapshots (
  pair_id INTEGER NOT NULL {number['pair_id']},
  ts INTEGER NOT NULL {number['ts']},
  {snapshot_columns},
  PRIMARY KEY (pair_id, ts)
) WITHOUT ROWID""",
        f"""CREATE TABLE onehot_columns (
  name TEXT PRIMARY KEY,
  kind TEXT NOT NULL CHECK (kind IN {_sql_list(ONEHOT_KINDS)}),
  leg TEXT NOT NULL CHECK (leg IN {_sql_list(ONEHOT_LEGS)}),
  label TEXT NOT NULL,
  UNIQUE (kind, leg, label)
)""",
        f"""CREATE TABLE single_contracts (
  contract_id INTEGER PRIMARY KEY,
  ticker TEXT NOT NULL UNIQUE,
  event_ticker TEXT NOT NULL,
  series TEXT NOT NULL,
  event_title TEXT,
  title TEXT,
  subtitle TEXT,
  category TEXT,
  tags TEXT NOT NULL,
  question TEXT NOT NULL,
  stated_deadline TEXT NOT NULL CHECK (date(stated_deadline) IS stated_deadline),
  open_ts INTEGER {number['open_ts']},
  close_ts INTEGER NOT NULL {number['close_ts']},
  settlement_ts INTEGER NOT NULL {number['settlement_ts']},
  resolved_yes INTEGER NOT NULL CHECK (resolved_yes IN (0, 1)),
  first_quoted_ts INTEGER {number['first_quoted_ts']},
  quoted_hours INTEGER NOT NULL {number['quoted_hours']},
  {event_type_columns}
)""",
        f"""CREATE TABLE contract_hours (
  contract_id INTEGER NOT NULL {number['contract_id']},
  ts INTEGER NOT NULL {number['ts']},
  draw REAL NOT NULL {number['draw']},
  {contract_columns},
  PRIMARY KEY (contract_id, ts)
) WITHOUT ROWID""",
    )
    finish = (
        f"CREATE TABLE pair_onehot (\n  pair_id INTEGER PRIMARY KEY{onehot_columns}\n)",
        "CREATE INDEX snapshots_ts ON snapshots (ts)",
        "CREATE INDEX contract_hours_draw ON contract_hours (draw)",
        # Every hourly row, with both contracts' words and both outcomes. The
        # contracts are joined LEFT, so a row would stay even if a contract's
        # own row were missing (its words then read empty); open_read_only
        # refuses a database with such a pair
        f"""CREATE VIEW pair_hours AS
SELECT {view_keys}, {pair_hours_facts},
  {snapshot_select}
FROM snapshots AS s
JOIN pairs AS p ON p.pair_id = s.pair_id
LEFT JOIN contracts AS ca ON ca.ticker = p.ticker_a
LEFT JOIN contracts AS cb ON cb.ticker = p.ticker_b""",
        # The rows for a pair model, which learns only from those with buyable = 1:
        # no category or tag text (the one-hot columns stand for them), and no
        # impossible pair
        f"""CREATE VIEW modelling AS
SELECT {view_keys},
  {", ".join(model_inputs)},
  {outcomes}
FROM snapshots AS s
JOIN pairs AS p ON p.pair_id = s.pair_id
JOIN pair_onehot AS o ON o.pair_id = s.pair_id
WHERE p.impossible = 0""",
    )
    return tables, finish


def _run_layout(conn: sqlite3.Connection, statements: tuple[str, ...],
                columns: tuple[OnehotColumn, ...], caller: str) -> None:
    """
    Run layout statements, then list the one-hot columns in onehot_columns,
    as one transaction committed at the end.

    A failure is rolled back, which leaves the database as it was on an
    ordinary connection. On a connection with SQLite's journal off, as
    write_pair_data's is, SQLite cannot undo a failed step, so the file may
    be left unusable; the writer then throws the whole file away.

    Args:
        conn (sqlite3.Connection): A writable connection with no transaction open.
        statements (tuple[str, ...]): CREATE statements from _layout_statements.
        columns (tuple[OnehotColumn, ...]): The one-hot columns to list, already
            checked; empty to list none.
        caller (str): The public function running them, for the message.

    Raises:
        ValueError: If a transaction is already open on conn.
        sqlite3.Error: If SQLite refuses a statement; the transaction is
            rolled back first.
    """
    if conn.in_transaction:
        raise ValueError(f"{caller} needs a connection with no transaction open")
    conn.execute("BEGIN")
    try:
        for statement in statements:
            conn.execute(statement)
        conn.executemany(
            "INSERT INTO onehot_columns (name, kind, leg, label) VALUES (?, ?, ?, ?)",
            [(c.name, c.kind, c.leg, c.label) for c in columns])
    except BaseException:
        conn.rollback()
        raise
    conn.commit()


def create_tables(conn: sqlite3.Connection) -> None:
    """
    Make the pair database's tables whose columns are fixed: meta, contracts,
    pairs, snapshots, onehot_columns, single_contracts and contract_hours (the
    layout's first step).

    write_pair_data runs it on its empty temporary file, fills those tables,
    and then runs finish_layout once it knows the one-hot columns; the test
    database (tests/pair_data_fixture.py) is built through the same two
    steps. It runs as one transaction, committed at the end (on a connection
    with the journal off, a failure can leave the file unusable: see
    _run_layout).

    Args:
        conn (sqlite3.Connection): A writable connection to an empty
            database, with no transaction open.

    Raises:
        ValueError: If a transaction is already open on conn.
        sqlite3.Error: If SQLite refuses a statement, for example because a
            table already exists.
    """
    tables, _finish = _layout_statements(())
    _run_layout(conn, tables, (), "create_tables")


def finish_layout(conn: sqlite3.Connection, onehot: Iterable[OnehotColumn]) -> None:
    """
    Make pair_onehot, the snapshots_ts and contract_hours_draw indexes and
    both views, and list the one-hot columns in onehot_columns (the layout's
    second step).

    Run after create_tables. write_pair_data runs it once every pair and
    single contract is stored, since the one-hot columns are the categories
    and tags of the stored pairs' contracts, and building the indexes after
    the hourly rows are in is quicker than keeping them up to date row by
    row. It runs as one transaction, committed at the end (on a connection
    with the journal off, as the writer's is, a failure can leave the file
    unusable: see _run_layout).

    Args:
        conn (sqlite3.Connection): A writable connection to a database
            create_tables made, with no transaction open.
        onehot (Iterable[OnehotColumn]): The one-hot columns, in the order
            pair_onehot and the modelling view list them; empty for none.

    Raises:
        ValueError: If a one-hot column fails the checks of _checked_onehot
            (its name, kind, leg or label), checked before any SQL runs, or a
            transaction is already open on conn.
        PairDataError: If the one-hot columns would make a view wider than
            SQLite allows (_refuse_too_many_columns), checked before any SQL runs.
        sqlite3.Error: If SQLite refuses a statement, for example because
            pair_onehot already exists.
    """
    columns = _checked_onehot(onehot)
    names = tuple(column.name for column in columns)
    _refuse_too_many_columns(conn, names)
    _tables, finish = _layout_statements(names)
    _run_layout(conn, finish, columns, "finish_layout")


def _refuse_unsafe_file(target: Path, resolved: Path) -> None:
    """
    Refuse, before SQLite opens it, a database file that reading would change or misread.

    SQLite may treat a rollback journal ("-journal") or a write-ahead log
    ("-wal") that sits beside a database as part of it, even one left by an
    earlier file at the same path: it reads a log's changes as part of the
    file, and before reading a file whose journal an unfinished write left
    it must first write that journal back into the file, which a read-only
    connection refuses to do. And opening a file in write-ahead-log mode
    creates "-wal" and "-shm" files beside it, even read-only. A pair
    database is written in SQLite's ordinary mode (a rollback journal) with
    nothing beside it, so either is refused.

    Args:
        target (Path): The file as the caller named it, for the messages.
        resolved (Path): The same file with its full path resolved, the
            path SQLite opens.

    Raises:
        PairDataError: If a journal or write-ahead log sits beside the file,
            the file cannot be read, or its header says it is in
            write-ahead-log mode.
    """
    for suffix in _SIDE_FILE_SUFFIXES:
        side = resolved.with_name(resolved.name + suffix)
        if os.path.lexists(side):
            raise PairDataError(
                f"{target} has {side.name} beside it, left by a write that did not "
                "finish or by an earlier database at this path; SQLite may treat it as "
                "part of the database, so the database is refused")
    try:
        with resolved.open("rb") as handle:
            header = handle.read(_SQLITE_HEADER_BYTES)
    except OSError as exc:
        raise PairDataError(f"cannot read the pair database {target} ({exc})") from exc
    if (len(header) == _SQLITE_HEADER_BYTES and header.startswith(_SQLITE_HEADER_START)
            and _WAL_MODE_VERSION in header[_WAL_VERSION_BYTES]):
        raise PairDataError(
            f"{target} is in SQLite's write-ahead-log mode, which a pair database never "
            "uses: opening it would create files beside it, so it is refused")


def _refuse_unless_pair_database(conn: sqlite3.Connection, target: Path) -> None:
    """
    Check that an open database is a pair database of this format that every reader can use.

    Every check reads only the small tables (meta, pairs, contracts and
    pair_onehot), never the hourly rows, so opening stays quick however
    large the database is.

    Args:
        conn (sqlite3.Connection): The read-only connection open_read_only made.
        target (Path): The file, for the messages.

    Raises:
        PairDataError: If the file is not a SQLite database or cannot be
            read, has no meta table, no format row, a format other than
            config.PAIR_DATA_FORMAT, a pair with no pair_onehot row, or a pair
            that does not agree with its two contracts' rows.
    """
    try:
        has_meta = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'meta'").fetchone()
    except sqlite3.DatabaseError as exc:
        if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_NOTADB:
            raise PairDataError(f"{target} is not a SQLite database ({exc})") from exc
        raise PairDataError(f"cannot read the pair database {target} ({exc})") from exc
    if has_meta is None:
        raise PairDataError(f"{target} has no meta table, so it is not a pair database")
    try:
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (FORMAT_KEY,)).fetchone()
    except sqlite3.DatabaseError as exc:
        raise PairDataError(f"cannot read the meta table of {target} ({exc})") from exc
    if row is None:
        raise PairDataError(f"{target} has no format row in its meta table")
    if row[0] != config.PAIR_DATA_FORMAT:
        raise PairDataError(f"{target} is a pair database of format {row[0]!r}; this "
                            f"code reads only {config.PAIR_DATA_FORMAT!r}")
    try:
        # The modelling view joins each pair's one-hot row: a pair without one
        # would be missing from it, unseen, so such a database is refused
        without_onehot = conn.execute(
            "SELECT COUNT(*) FROM pairs AS p WHERE NOT EXISTS "
            "(SELECT 1 FROM pair_onehot AS o WHERE o.pair_id = p.pair_id)").fetchone()[0]
        disagreeing = conn.execute(_PAIRS_AGAINST_CONTRACTS).fetchone()[0]
    except sqlite3.DatabaseError as exc:
        raise PairDataError(f"cannot check the pairs of {target} ({exc})") from exc
    if without_onehot:
        raise PairDataError(f"{target} has {without_onehot} pair(s) with no row in "
                            "pair_onehot, which the modelling view would leave out")
    if disagreeing:
        raise PairDataError(
            f"{target} has {disagreeing} pair(s) that do not agree with their contracts' "
            "rows: a contract missing, a resolution, the ladder flag or the category "
            "different from the contracts', or a gap that is not the days between "
            "the two stated deadlines")


def open_read_only(path: Path | str | None = None) -> sqlite3.Connection:
    """
    Open a pair database for reading only, after checking it is one of this format.

    It opens the file through a SQLite file URI ending in "?mode=ro", built
    by pathlib (Path.as_uri), so a path holding spaces, "#", "?" or "%" opens
    the file it names. In that mode SQLite never creates the file and refuses
    every change to it. The connection is also held to that one database: it
    cannot attach (open alongside) a second database file, through which a
    write could reach another file. Before SQLite opens the file, a journal
    or write-ahead log left beside it, or a file in write-ahead-log mode, is
    refused (_refuse_unsafe_file): SQLite may treat a file left beside it as
    part of the database, and opening a file in write-ahead-log mode
    creates files beside it. The Pairs page (pair_page.build_pair_page) and
    model training (model_lab) open the database with it, and the tests
    (tests/test_pair_db.py and tests/test_model_lab.py among them) open
    test databases with it.

    Args:
        path (Path | str | None): The database file. None (the default)
            reads config.PAIR_DATA_FILE when called, so tests can point it
            elsewhere.

    Returns:
        sqlite3.Connection: An open connection that cannot change the file
            or attach another. The caller closes it.

    Raises:
        PairDataError: If the file is missing or not a regular file, has a
            journal or write-ahead log beside it, is in write-ahead-log mode,
            cannot be opened or read, is not a SQLite database, has no meta
            table or no format row, holds a format other than
            config.PAIR_DATA_FORMAT, has a pair with no pair_onehot row, or
            has a pair that does not agree with its contracts' rows. The
            message names the file, and the connection is closed first.
    """
    target = Path(config.PAIR_DATA_FILE if path is None else path)
    try:
        is_file = target.is_file()
        resolved = target.resolve()
    except OSError as exc:
        raise PairDataError(f"cannot look at the pair database {target} ({exc})") from exc
    if not is_file:
        raise PairDataError(f"no pair database at {target}: the file is missing "
                            "or is not a regular file")
    _refuse_unsafe_file(target, resolved)
    uri = f"{resolved.as_uri()}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True)
    except sqlite3.Error as exc:
        raise PairDataError(f"cannot open the pair database {target} ({exc})") from exc
    try:
        # No second database may be attached to this connection
        conn.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
        _refuse_unless_pair_database(conn, target)
    except BaseException:
        conn.close()
        raise
    return conn


def stored_pair_count(path: Path | str) -> int | None:
    """
    Count the pairs a pair database holds, the impossible ones included.

    A backtest run's rebuild calls it on the old file before it writes the
    new one, to work out the fewest pairs the new file must keep
    (config.PAIR_DATA_MIN_KEPT_SHARE of these). It opens the file with
    open_read_only, so it never changes the file, and counts the rows of its
    pairs table.

    Args:
        path (Path | str): The database file.

    Returns:
        int | None: How many pairs it holds. Returns None if there is no
            file there, or it cannot be opened or read as a pair database of
            this format (open_read_only's refusals, or a failed count).
    """
    try:
        conn = open_read_only(path)
    except PairDataError:
        return None
    try:
        return int(conn.execute("SELECT COUNT(*) FROM pairs").fetchone()[0])
    except sqlite3.Error:
        return None
    finally:
        conn.close()


def _whole_seconds(value: object) -> bool:
    """
    Whether a value is a whole number of seconds a 64-bit integer can hold.

    Args:
        value (object): The value.

    Returns:
        bool: True for an int or numpy integer (never True or False) in range.
    """
    return (isinstance(value, numbers.Integral) and not isinstance(value, bool)
            and -2**63 <= int(value) < 2**63)


@dataclass(frozen=True)
class PotentialLeg:
    """
    One settled contract of a potential time-series pair, as write_pair_data takes it.

    Everything is already read: its times as Unix seconds and its stated
    deadline from its wording, so pair_db reads no market record and parses
    no date. Two fields may hold anything, since write_pair_data judges them
    itself: the stated deadline (a pair is left out when it is not exactly a
    date) and the result (left out when it is neither "yes" nor "no").
    Every other field is checked when the record is made: the times as None
    or a whole number of seconds held as an integer (write_pair_data leaves
    a pair out for a missing close or settlement time, and refuses the whole
    build for a time after the UTC day the data was gathered, which a
    settled contract never has).

    Attributes:
        ticker (str): Its Kalshi ticker.
        event_ticker (str): The ticker of its Kalshi event.
        series (str): The ticker of its Kalshi series.
        event_title (str | None): Its event's title.
        title (str | None): Its own title: the question it asks.
        subtitle (str | None): Its outcome label: Kalshi's subtitle, or its
            YES subtitle when the subtitle is empty.
        result (str): How it settled, "yes" or "no".
        stated_deadline (date | None): The last day its wording includes,
            or None when its wording could not be read (the writer counts
            any value that is not exactly a date as unread).
        open_ts (int | None): When its market opened, in Unix seconds.
        close_ts (int | None): When its market actually closed (its recorded
            close), in Unix seconds.
        settlement_ts (int | None): When it settled, in Unix seconds.
        fee_multiplier (float): The share of Kalshi's standard taker fee its
            trades are charged, as the bot counts it (1.0 is the full fee);
            a finite number of at least 0.
    """
    ticker: str
    event_ticker: str
    series: str
    event_title: str | None
    title: str | None
    subtitle: str | None
    result: str
    stated_deadline: date | None
    open_ts: int | None
    close_ts: int | None
    settlement_ts: int | None
    fee_multiplier: float

    def __post_init__(self) -> None:
        """
        Check every field but the stated deadline and the result, which
        write_pair_data judges itself.

        Raises:
            ValueError: If the ticker, event ticker or series is not non-empty
                text, a title or the outcome label is neither text nor None, a
                time is neither None nor a whole number held as an integer (a
                float such as 1.5e9 is refused), or the fee multiplier is not
                a finite number of at least 0.
        """
        for name in ("ticker", "event_ticker", "series"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value:
                raise ValueError(f"PotentialLeg.{name} must be non-empty text, not {value!r}")
        for name in ("event_title", "title", "subtitle"):
            value = getattr(self, name)
            if value is not None and not isinstance(value, str):
                raise ValueError(f"PotentialLeg.{name} of {self.ticker} must be text or None, "
                                 f"not {value!r}")
        for name in ("open_ts", "close_ts", "settlement_ts"):
            value = getattr(self, name)
            if value is not None and not _whole_seconds(value):
                raise ValueError(f"PotentialLeg.{name} of {self.ticker} must be a whole number "
                                 f"of seconds or None, not {value!r}")
        fee = self.fee_multiplier
        if (isinstance(fee, bool) or not isinstance(fee, numbers.Real)
                or not math.isfinite(fee) or fee < 0):
            raise ValueError(f"PotentialLeg.fee_multiplier of {self.ticker} must be a finite "
                             f"number of at least 0, not {fee!r}")


@dataclass(frozen=True)
class PotentialContract(PotentialLeg):
    """
    One settled contract as write_pair_data takes it to store on its own: a
    PotentialLeg and the question it asks.

    write_pair_data judges the question and the rest of the record itself (a
    contract it cannot store is counted, never refused). Its fee multiplier
    means nothing for a contract in no pair: the pair search writes the listed
    multiplier only on the pair markets' records, and the single contracts'
    tables store no fee.

    Attributes:
        question (str): The question the contract asks, with its dates taken
            out, in the form two listings of one question share; "" when it
            has none.
    """
    question: str

    def __post_init__(self) -> None:
        """
        Check the record as a PotentialLeg is, and that the question is text.

        Raises:
            ValueError: As PotentialLeg.__post_init__ raises it, or if the
                question is not text.
        """
        super().__post_init__()
        if not isinstance(self.question, str):
            raise ValueError(f"PotentialContract.question of {self.ticker} must be text, "
                             f"not {self.question!r}")


@dataclass(frozen=True)
class PotentialPair:
    """
    Two settled contracts that may form a time-series pair, as the backtest's
    raw list of pairs gives them.

    write_pair_data orders the two by their stated deadlines itself, so the
    raw list's order (a pair on two events ordered by its actual closes) is
    only counted, never trusted.

    Attributes:
        leg_1 (PotentialLeg): The contract the raw list names first, its
            market A.
        leg_2 (PotentialLeg): The other contract.
        group_key (str): The question the two share, as the pair finder
            groups them (scanner.time_series_group_key).
    """
    leg_1: PotentialLeg
    leg_2: PotentialLeg
    group_key: str

    def __post_init__(self) -> None:
        """
        Check the two legs and the group key.

        Raises:
            ValueError: If a leg is not a PotentialLeg or the group key is not
                non-empty text.
        """
        for name in ("leg_1", "leg_2"):
            if not isinstance(getattr(self, name), PotentialLeg):
                raise ValueError(f"PotentialPair.{name} must be a PotentialLeg")
        if not isinstance(self.group_key, str) or not self.group_key:
            raise ValueError(f"PotentialPair.group_key must be non-empty text, "
                             f"not {self.group_key!r}")


@dataclass(frozen=True)
class PairDataSummary:
    """
    What write_pair_data wrote.

    Attributes:
        path (Path): The database file, now in place.
        pairs (int): How many pairs it holds, the impossible ones included.
        contracts (int): How many pairs' contracts it holds (the contracts
            table).
        rows (int): How many hourly rows of pairs it holds (the snapshots
            table).
        size_bytes (int): The file's size, in bytes.
        left_out (dict[str, int]): For every key of LEFT_OUT_KEYS, the count
            the meta table stores under it: the impossible pairs (kept, but
            left out of the modelling view) and the pairs left out of the
            database under each reason.
        reordered (int): How many stored pairs are in the opposite order
            from the raw list's (meta's reordered_from_raw_list).
        seconds (float): How long the build took, in seconds.
        peak_mib (float | None): The process's peak memory at the end of the
            build, in MiB; None when the system does not report it.
        single_contracts (int): How many contracts the single_contracts table
            holds. This and the six counts after it are the meta table's, of
            the same names (META_KEYS).
        contract_hours (int): How many hourly rows contract_hours holds.
        contracts_without_candles (int): Single contracts left out for want
            of hourly candles.
        contracts_without_minutes (int): Stored single contracts with no
            one-minute candles.
        contracts_without_trades (int): Stored single contracts whose trades
            are not known in full.
        contracts_left_out (int): Single contracts left out for their own
            record.
        pairs_with_other_event_types (int): Stored pairs whose two contracts'
            own event types differ.
    """
    path: Path
    pairs: int
    contracts: int
    rows: int
    size_bytes: int
    left_out: dict[str, int]
    reordered: int
    seconds: float
    peak_mib: float | None
    single_contracts: int
    contract_hours: int
    contracts_without_candles: int
    contracts_without_minutes: int
    contracts_without_trades: int
    contracts_left_out: int
    pairs_with_other_event_types: int


@dataclass(frozen=True)
class _OrderedPair:
    """
    A potential pair that passed every check that needs no candles, with its
    contracts in the database's order.

    Attributes:
        a (PotentialLeg): Contract A, whose stated deadline is the earlier.
        b (PotentialLeg): Contract B.
        group_key (str): The question the two share.
        reordered (bool): True when the raw list named contract B first.
    """
    a: PotentialLeg
    b: PotentialLeg
    group_key: str
    reordered: bool


@dataclass
class _Stored:
    """
    What the writer has stored so far, kept small: no candle and no hourly row.

    Attributes:
        pairs (list[tuple[int, str, str]]): Each stored pair's (pair_id,
            ticker_a, ticker_b), in pair_id order.
        labels (dict[str, tuple[str | None, tuple[str, ...]]]): Each stored
            contract's Kalshi category (None when unlisted) and tags.
        rows (int): How many hourly rows are stored.
        reordered (int): How many stored pairs the raw list named B-first.
        without_trades (set[str]): The stored contracts whose trades are not
            known in full, so whose net buying is empty.
        without_minutes (set[str]): The stored contracts with no one-minute
            candles, so whose volatilities are empty.
        incomplete_minutes (int): How many stored hourly rows have a contract
            whose one-minute candles are not complete
            (pair_features.minutes_complete), so whose moves in that hour
            count as not known.
        with_later (int): How many stored pairs had at least one contract at
            a later deadline to read gap_over_neighbour_pace from.
        other_event_types (int): How many stored pairs' two contracts differ
            in their own event types.
    """
    pairs: list[tuple[int, str, str]]
    labels: dict[str, tuple[str | None, tuple[str, ...]]]
    rows: int = 0
    reordered: int = 0
    without_trades: set[str] = field(default_factory=set)
    without_minutes: set[str] = field(default_factory=set)
    incomplete_minutes: int = 0
    with_later: int = 0
    other_event_types: int = 0


@dataclass
class _Singles:
    """
    What the writer has made of the single contracts, as counts. Every
    contract handed over is counted once, under stored, without_candles or
    left_out.

    Attributes:
        stored (int): How many are in single_contracts.
        hours (int): How many rows contract_hours holds.
        without_candles (int): How many were left out for want of hourly candles.
        left_out (int): How many were left out for their own record
            (_left_out_for_its_record).
        without_trades (int): How many stored ones' trades are not known in full.
        without_minutes (int): How many stored ones have no one-minute candles.
    """
    stored: int = 0
    hours: int = 0
    without_candles: int = 0
    left_out: int = 0
    without_trades: int = 0
    without_minutes: int = 0


class _RecentlyRead:
    """
    What was read about the last few contracts, so a contract is not read twice in a row.

    It holds at most config.PAIR_DATA_LEG_CACHE_SIZE contracts, dropping the
    one used longest ago, so the writer never holds every market's candles
    or trades. Each contract is read once while it stays held: the pairs are
    sorted by ticker, so a ladder's rungs, which share contracts, usually
    come one after another (a ladder of 4 rungs makes 6 pairs and 4 reads),
    though a pair with a contract from elsewhere sorted among them can push
    a rung out, to be read again. A contract that cannot be read is held
    like any other, so it is not asked for again while it is held.
    """

    def __init__(self, read: Callable[[str], Any], size: int) -> None:
        """
        Start with nothing held.

        Args:
            read (Callable[[str], Any]): Reads one contract by ticker.
            size (int): The most contracts held at once, at least 1.
        """
        self._read = read
        self._size = size
        self._held: OrderedDict[str, Any] = OrderedDict()

    def get(self, ticker: str) -> Any:
        """
        Give what was read about one contract, reading it if not held.

        Args:
            ticker (str): The contract's ticker.

        Returns:
            Any: What read gave for it.
        """
        if ticker in self._held:
            self._held.move_to_end(ticker)
            return self._held[ticker]
        value = self._read(ticker)
        self._held[ticker] = value
        if len(self._held) > self._size:
            self._held.popitem(last=False)
        return value


def _read_candles(name: str, read: Callable[[str], list[dict] | None], ticker: str
                  ) -> pair_features.LegHistory | None:
    """
    Read one contract's candles, hourly or one-minute, as a LegHistory.

    Args:
        name (str): The reader's name in write_pair_data ("candles_for" or
            "minutes_for"), for the message when it gives the wrong thing.
        read (Callable[[str], list[dict] | None]): Reads one contract's
            cached candles by ticker; None when they cannot be read.
        ticker (str): The contract's ticker.

    Returns:
        LegHistory | None: Its candles. Returns None if the reader gave
            None, an empty list, or a list in which no candle has a
            readable end time (so the contract has no candle to use).

    Raises:
        PairDataError: If the reader gives something other than a list
            or tuple of candles, or None.
    """
    candles = read(ticker)
    if candles is not None and not isinstance(candles, (list, tuple)):
        raise PairDataError(f"{name}({ticker!r}) must give a list of candles or None, "
                            f"not {type(candles).__name__}")
    # The one reading of a candle's fields, the pair database's
    # meanings: the cached candles turned into arrays
    leg = pair_features.leg_history(candles) if candles else None
    return None if leg is not None and leg.ts.size == 0 else leg


def _read_trades(trades_for: Callable[[str], list[tuple] | None], ticker: str
                 ) -> pair_features.TradeHistory | None:
    """
    Read one contract's trades through trades_for, as a TradeHistory.

    Args:
        trades_for (Callable[[str], list[tuple] | None]): Reads one
            contract's cached trades by ticker; None when they are not known
            in full.
        ticker (str): The contract's ticker.

    Returns:
        TradeHistory | None: Its trades, none at all included. Returns None
            if trades_for gave None.

    Raises:
        PairDataError: If trades_for gives something other than a list or
            tuple of trades, or None.
    """
    trades = trades_for(ticker)
    if trades is None:
        return None
    if not isinstance(trades, (list, tuple)):
        raise PairDataError(f"trades_for({ticker!r}) must give a list of trades or None, "
                            f"not {type(trades).__name__}")
    # The one reading of a trade's fields: a live run's trades go through it too
    return pair_features.trade_history(trades)


def _later_deadlines(ordered: list[_OrderedPair], data_through: date
                     ) -> dict[str, list[PotentialLeg]]:
    """
    List, for each contract B, the contracts asking its question at later deadlines.

    They are the contracts B itself makes a pair with as the earlier one, so
    the pairing rules are the ones a live run applies when it looks for the
    same contracts (scanner.same_question_later).

    Only contracts whose stated deadline was at least
    config.MODEL_LABEL_SETTLE_DAYS days before the data was gathered are
    listed. This database holds settled contracts alone. One with a more
    recent or a future deadline is among them only if its event had already
    happened, so whether it was listed would tell a model how the pair ended.

    Args:
        ordered (list[_OrderedPair]): The pairs to be stored (_ordered_pairs).
        data_through (date): The UTC day the market data was gathered.

    Returns:
        dict[str, list[PotentialLeg]]: Contract B's ticker to those
            contracts, nearest deadline first, then by ticker. A contract
            with none is not a key.
    """
    settled_by = data_through - timedelta(days=config.MODEL_LABEL_SETTLE_DAYS)
    later: dict[str, list[PotentialLeg]] = {}
    for pair in ordered:
        if pair.b.stated_deadline <= settled_by:
            later.setdefault(pair.a.ticker, []).append(pair.b)
    for contracts in later.values():
        contracts.sort(key=lambda leg: (leg.stated_deadline, leg.ticker))
    return later


def _checked_provenance(provenance: Mapping[str, object]) -> dict[str, str]:
    """
    Check write_pair_data's provenance and write each value as meta text.

    Args:
        provenance (Mapping[str, object]): The caller's facts, keyed by
            exactly PROVENANCE_KEYS.

    Returns:
        dict[str, str]: Each value as text, in PROVENANCE_KEYS' order.

    Raises:
        ValueError: If provenance is not a mapping, its keys are not exactly
            PROVENANCE_KEYS, or a value is neither text nor a whole number
            (True and False refused).
    """
    if not isinstance(provenance, Mapping):
        raise ValueError(f"provenance must be a mapping, not {type(provenance).__name__}")
    if set(provenance) != set(PROVENANCE_KEYS):
        raise ValueError(f"provenance must hold exactly {sorted(PROVENANCE_KEYS)}, "
                         f"not {sorted(map(str, provenance))}")
    written = {}
    for key in PROVENANCE_KEYS:
        value = provenance[key]
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            raise ValueError(f"provenance[{key!r}] must be text or a whole number, "
                             f"not {value!r}")
        written[key] = str(value)
    return written


def _as_judged(leg: PotentialLeg) -> PotentialLeg:
    """
    Give a contract's record as the writer judges it, for comparing two records.

    The two fields the writer judges itself are reduced to what it decides
    from them: a stated deadline that is not exactly a date becomes None
    (unread), and a result other than "yes" or "no" becomes None (unusable).
    Two records that differ only in how a deadline went unread, or in which
    unusable result they hold, lead to the same decision, and a value that
    is not equal to itself (a float NaN) cannot make two copies of one
    record look different.

    Args:
        leg (PotentialLeg): The record.

    Returns:
        PotentialLeg: The same record with those two fields reduced.
    """
    deadline = leg.stated_deadline if type(leg.stated_deadline) is date else None
    result = leg.result if isinstance(leg.result, str) and leg.result in _RESULTS else None
    return replace(leg, stated_deadline=deadline, result=result)


def _day_after(data_through: date) -> int:
    """
    The first second after the UTC day the market data was gathered. A
    settled contract's open, close and settlement times normally come before
    it, but a market that settled early can keep a later recorded close.

    Args:
        data_through (date): The UTC day.

    Returns:
        int: Unix seconds.
    """
    day_start = datetime(data_through.year, data_through.month, data_through.day, tzinfo=UTC)
    return int((day_start + timedelta(days=1)).timestamp())


def _refuse_unsound_records(pairs: list[PotentialPair], data_through: date) -> None:
    """
    Refuse contract records that cannot make a sound database, before
    anything is written.

    A contract has one row in the contracts table, so every pair that names
    it must carry the same record of it (compared as the writer judges it,
    _as_judged). And a settled contract's market opened, closed and settled
    before its data was gathered, so a time after the end of data_through's
    UTC day is a mistake upstream, such as a time in milliseconds rather
    than seconds; refused here, it can never stretch a pair's list of hours
    to hundreds of millions of hours and the memory that would take.

    Args:
        pairs (list[PotentialPair]): The potential pairs.
        data_through (date): The UTC day the market data was gathered.

    Raises:
        PairDataError: If two records of one ticker differ, or a contract's
            open, close or settlement time is after the end of data_through's
            UTC day.
    """
    day_after = _day_after(data_through)
    seen: dict[str, PotentialLeg] = {}
    for pair in pairs:
        for leg in (pair.leg_1, pair.leg_2):
            judged = _as_judged(leg)
            known = seen.get(leg.ticker)
            if known is not None:
                if known != judged:
                    raise PairDataError(f"two different records of contract {leg.ticker}: "
                                        f"{known!r} and {judged!r}")
                continue
            for name in ("open_ts", "close_ts", "settlement_ts"):
                value = getattr(leg, name)
                if value is not None and int(value) >= day_after:
                    raise PairDataError(
                        f"contract {leg.ticker}'s {name} is {value}, after the end of "
                        f"{data_through.isoformat()} (UTC), the day the data was gathered: a "
                        "settled contract's times are never later (is it in milliseconds?)")
            seen[leg.ticker] = judged


def _closes_after_settlement(pairs: list[PotentialPair]) -> int:
    """
    Count the contracts whose recorded close is later than their settlement.

    A contract normally closes and then settles, so its close, not its
    settlement, is what can end its pair's rows. Kalshi's record can still
    hold a close after the settlement; the rows then end no later than the
    settlement (_rows_end_ts: the first of both contracts' closes and
    settlements), and the writer's last log line says how many such
    contracts the list it was handed holds, counting those of pairs it then
    leaves out.

    Args:
        pairs (list[PotentialPair]): The potential pairs; each contract is
            counted once, however many pairs name it.

    Returns:
        int: How many distinct contracts have both times recorded and a
            close strictly later than the settlement.
    """
    later: set[str] = set()
    for pair in pairs:
        for leg in (pair.leg_1, pair.leg_2):
            if (leg.close_ts is not None and leg.settlement_ts is not None
                    and int(leg.close_ts) > int(leg.settlement_ts)):
                later.add(leg.ticker)
    return len(later)


def _ordered_pairs(pairs: list[PotentialPair], left_out: dict[str, int]) -> list[_OrderedPair]:
    """
    Order each potential pair's contracts and refuse those any check that
    needs no candles refuses, counting each refusal.

    Each pair is counted under the first reason it fails, in this order: a
    stated deadline that is not exactly a date ("deadline_unread"), both
    deadlines on one day ("same_day_deadlines"), the same two contracts
    earlier in the list in either order ("duplicate", the first kept), a
    contract with no recorded close time ("no_close_time") or no recorded
    settlement time ("no_settlement_time"), and a result other than "yes" or
    "no" ("bad_result").

    Args:
        pairs (list[PotentialPair]): The potential pairs, in the raw list's order.
        left_out (dict[str, int]): The counts by reason, added to here.

    Returns:
        list[_OrderedPair]: The pairs left, contract A first, sorted by
            (ticker_a, ticker_b): the order their pair_ids count in.
    """
    seen: set[tuple[str, str]] = set()
    kept = []
    for pair in pairs:
        first, second = pair.leg_1.stated_deadline, pair.leg_2.stated_deadline
        # Told apart before the shared order is asked, which gives None for both
        if type(first) is not date or type(second) is not date:
            left_out["deadline_unread"] += 1
            continue
        # The order the live pair finder and the backtest share: which
        # contract's stated deadline is the earlier, so it is contract A
        order = pair_features.stated_order(first, second)
        if order is None:
            left_out["same_day_deadlines"] += 1
            continue
        legs = (pair.leg_1, pair.leg_2)
        a, b = legs[order[0]], legs[order[1]]
        both = (min(a.ticker, b.ticker), max(a.ticker, b.ticker))
        if both in seen:
            left_out["duplicate"] += 1
            continue
        seen.add(both)
        if a.close_ts is None or b.close_ts is None:
            left_out["no_close_time"] += 1
        elif a.settlement_ts is None or b.settlement_ts is None:
            left_out["no_settlement_time"] += 1
        elif a.result not in _RESULTS or b.result not in _RESULTS:
            left_out["bad_result"] += 1
        else:
            kept.append(_OrderedPair(a, b, pair.group_key, reordered=order == (1, 0)))
    kept.sort(key=lambda pair: (pair.a.ticker, pair.b.ticker))
    return kept


def _contract_labels(series: str, series_categories: Mapping[str, object]
                     ) -> tuple[str | None, tuple[str, ...]]:
    """
    Read a contract's Kalshi category and tags from Kalshi's list of series.

    The rule itself is pair_features.contract_labels, which a live run
    scoring a pair with a trained model also files each contract with, so
    both read a contract's labels alike; this wrapper only turns its refusal
    into the writer's own error.

    Args:
        series (str): The contract's series ticker.
        series_categories (Mapping[str, object]): historical.load_series_categories'
            mapping, series ticker to (category, tags); "" for no category.

    Returns:
        tuple[str | None, tuple[str, ...]]: The category, None when the
            series is not listed or its category is ""; and its tags in
            Kalshi's order, () when the series is not listed. A tag of ""
            names no tag and is dropped, and a repeated tag is kept once.

    Raises:
        PairDataError: If the series' entry is not (category text, a tuple
            or list of tag texts).
    """
    try:
        # The one filing rule, shared with live model scoring
        return pair_features.contract_labels(series, series_categories)
    except ValueError as exc:
        raise PairDataError(str(exc)) from exc


def _onehot_columns(stored: _Stored) -> tuple[OnehotColumn, ...]:
    """
    Name one one-hot column for every category and tag the stored pairs'
    contracts carry, on contract A and on contract B.

    A column's name is its leg ("a" or "b"), "cat" or "tag", and Kalshi's
    label lower-cased with every run of characters other than the letters a
    to z and the digits 0 to 9 turned into one underscore (an accented
    letter included: "Café" gives "caf"), leading and trailing ones dropped
    ("x" when nothing is left): "a_cat_science_and_technology". Two labels
    that give one name are told apart in sorted order: the first keeps it,
    the next gets "_2", then "_3", and so on, skipping any name already
    given. The onehot_columns table maps every name back to Kalshi's words.

    Args:
        stored (_Stored): The stored pairs and their contracts' labels.

    Returns:
        tuple[OnehotColumn, ...]: The columns, sorted by leg, kind and label.
    """
    found: set[tuple[str, str, str]] = set()
    for _pair_id, ticker_a, ticker_b in stored.pairs:
        for leg, ticker in (("a", ticker_a), ("b", ticker_b)):
            category, tags = stored.labels[ticker]
            if category is not None:
                found.add((leg, "category", category))
            found.update((leg, "tag", tag) for tag in tags)
    taken: set[str] = set()
    columns = []
    for leg, kind, label in sorted(found):
        word = _NOT_NAME_CHARACTERS.sub("_", label.lower()).strip("_") or _EMPTY_LABEL_WORD
        base = f"{leg}_{_ONEHOT_NAME_KINDS[kind]}_{word}"
        name, count = base, 2
        while name in taken:
            name, count = f"{base}_{count}", count + 1
        taken.add(name)
        columns.append(OnehotColumn(name, kind, leg, label))
    return tuple(columns)


def _bindable(values: np.ndarray) -> list:
    """
    Turn one column's numbers into plain Python values SQLite stores as they are.

    A missing value (NaN) becomes None, which SQLite stores as empty (NULL),
    so nothing rests on how SQLite itself treats NaN. Every other value
    becomes a Python float or int, never a numpy number, which SQLite would
    refuse or store as bytes.

    Args:
        values (np.ndarray): One column from pair_features.snapshot_columns
            or contract_columns: 64-bit floats, or 64-bit whole numbers for
            buyable.

    Returns:
        list: The values, in order.
    """
    if values.dtype.kind in "iu":
        return values.tolist()
    held = values.astype(object)
    held[np.isnan(values)] = None
    return held.tolist()


def _insert_sql(table: str, columns: tuple[str, ...]) -> str:
    """
    Write an INSERT of one row into named columns.

    Args:
        table (str): A table of the layout, a fixed name.
        columns (tuple[str, ...]): Its columns to fill, fixed names or
            checked one-hot names.

    Returns:
        str: The statement, with one "?" per column.
    """
    names = ", ".join(_quoted(name) for name in columns)
    return f"INSERT INTO {table} ({names}) VALUES ({', '.join('?' * len(columns))})"


def _contract_row(leg: PotentialLeg, labels: tuple[str | None, tuple[str, ...]]) -> tuple:
    """
    Write one contract's row of the contracts table, in _CONTRACT_COLUMNS' order.

    Args:
        leg (PotentialLeg): The contract, of a pair that is stored: its
            stated deadline is a date, its close and settlement times are
            there and its result is "yes" or "no".
        labels (tuple[str | None, tuple[str, ...]]): Its category and tags
            (_contract_labels).

    Returns:
        tuple: The row, every number a plain Python int or float.
    """
    category, tags = labels
    return (leg.ticker, leg.event_ticker, leg.series, leg.event_title, leg.title,
            leg.subtitle, category, json.dumps(list(tags)), leg.stated_deadline.isoformat(),
            None if leg.open_ts is None else int(leg.open_ts), int(leg.close_ts),
            int(leg.settlement_ts), leg.result, int(leg.result == "yes"),
            float(leg.fee_multiplier))


def _rows_end_ts(a: PotentialLeg, b: PotentialLeg) -> int:
    """
    The moment a pair's hourly rows stop: the first of its two contracts'
    recorded closes and their two settlement times.

    No row is from that moment on, so no row reads a candle from after either
    market closed or settled. A contract normally settles after it closes, so
    this is the earlier close; a record whose close is later than its
    settlement ends the rows at the settlement instead.

    Args:
        a (PotentialLeg): Contract A, of a pair _ordered_pairs kept (both
            times recorded).
        b (PotentialLeg): Contract B, likewise.

    Returns:
        int: Unix seconds; pair_features.pair_hours lists the whole hours
            before it.
    """
    return min(int(a.close_ts), int(b.close_ts), int(a.settlement_ts), int(b.settlement_ts))


def _later_contracts(contracts: list[PotentialLeg], legs: _RecentlyRead
                     ) -> list[pair_features.LaterContract]:
    """
    Read the candles of the contracts at later deadlines than a pair's contract B.

    Args:
        contracts (list[PotentialLeg]): Those contracts, nearest deadline
            first (_later_deadlines).
        legs (_RecentlyRead): Reads each contract's candles.

    Returns:
        list[LaterContract]: One for each contract with candles, in the same
            order. One Kalshi gave no candles for never had a quote, so it is
            passed over for the next, as a live run passes over a contract
            with no quote. Leaving the column empty because of it would say,
            in hours before that contract was even listed, how short its life
            would be.
    """
    later = []
    for leg in contracts:
        candles = legs.get(leg.ticker)
        if candles is None:
            continue
        later.append(pair_features.LaterContract(
            history=candles,
            deadline_ts=pair_features.deadline_end_ts(leg.stated_deadline),
            # Not read once its market has closed or settled, as a live run
            # then no longer finds it
            closed_ts=min(int(leg.close_ts), int(leg.settlement_ts))))
    return later


def _write_pairs(conn: sqlite3.Connection, ordered: list[_OrderedPair], legs: _RecentlyRead,
                 trades: _RecentlyRead, minutes: _RecentlyRead,
                 later: Mapping[str, list[PotentialLeg]],
                 series_categories: Mapping[str, object], left_out: dict[str, int]) -> _Stored:
    """
    Store every ordered pair both of whose contracts' candles can be read and
    that has an hour both were open, with its contracts and its hourly rows.

    Pair by pair, in the order given: the two contracts' candles (legs), the
    hours (pair_features.pair_hours, ending at the first of the two recorded
    closes and the two settlement times, _rows_end_ts), every hourly column
    (pair_features.snapshot_columns, which is also handed both contracts'
    trades, their one-minute candles and the contracts at later deadlines),
    the pair facts
    (pair_features.pair_columns), whether the two contracts' own event types
    differ (pair_features.contract_event_types) and what the pair paid
    (pair_features.pair_paid). Each column comes from pair_features alone;
    nothing here changes a value. A pair whose candles cannot be read is
    counted under "no_candles", one with no hour under
    "never_open_together", and an impossible pair (A YES with B NO) is
    stored and counted under "impossible". Hourly rows are inserted
    config.PAIR_DATA_INSERT_BATCH_ROWS at a time, each after its pair's row.

    Args:
        conn (sqlite3.Connection): The temporary database, its tables made.
        ordered (list[_OrderedPair]): The pairs, sorted (_ordered_pairs).
        legs (_RecentlyRead): Reads each contract's candles (_read_candles).
        trades (_RecentlyRead): Reads each contract's trades (_read_trades).
        minutes (_RecentlyRead): Reads each contract's one-minute candles
            (_read_candles).
        later (Mapping[str, list[PotentialLeg]]): The contracts at later
            deadlines than each contract B's (_later_deadlines).
        series_categories (Mapping[str, object]): Kalshi's list of series,
            for each contract's category and tags.
        left_out (dict[str, int]): The counts by reason, added to here.

    Returns:
        _Stored: The stored pairs and their contracts' labels.
    """
    stored = _Stored(pairs=[], labels={})
    insert_contract = _insert_sql("contracts", _CONTRACT_COLUMNS)
    insert_pair = _insert_sql("pairs", _PAIR_COLUMNS)
    insert_snapshot = _insert_sql("snapshots", ("pair_id", "ts", *pair_features.SNAPSHOT_COLUMNS))
    batch_rows = config.PAIR_DATA_INSERT_BATCH_ROWS
    batch: list[tuple] = []
    for pair in ordered:
        a, b = pair.a, pair.b
        candles_a = legs.get(a.ticker)
        candles_b = None if candles_a is None else legs.get(b.ticker)
        if candles_a is None or candles_b is None:
            left_out["no_candles"] += 1
            continue
        # The whole hours both were open, stopping before the first of the
        # two recorded closes and the two settlements, so no row reads a
        # candle from after either market closed or settled
        hours = pair_features.pair_hours(candles_a, candles_b, end_ts=_rows_end_ts(a, b))
        if hours.size == 0:
            left_out["never_open_together"] += 1
            continue
        trades_a, trades_b = trades.get(a.ticker), trades.get(b.ticker)
        minutes_a, minutes_b = minutes.get(a.ticker), minutes.get(b.ticker)
        later_contracts = _later_contracts(later.get(b.ticker, []), legs)
        # Every hourly column, by its one definition; hours to deadline run
        # to each contract's stated deadline, never its recorded close, and
        # each contract is charged its own fee multiplier
        columns = pair_features.snapshot_columns(
            candles_a, candles_b, hours,
            deadline_a_ts=pair_features.deadline_end_ts(a.stated_deadline),
            deadline_b_ts=pair_features.deadline_end_ts(b.stated_deadline),
            fee_multiplier_a=float(a.fee_multiplier), fee_multiplier_b=float(b.fee_multiplier),
            trades_a=trades_a, trades_b=trades_b,
            minutes_a=minutes_a, minutes_b=minutes_b,
            later_contracts=later_contracts)
        # The pair facts a model may read: one event's ladder or not, the
        # days between the stated deadlines (it refuses any other order), and
        # what kind of event contract A's titles are about
        facts = pair_features.pair_columns(a.stated_deadline, b.stated_deadline,
                                           same_event=a.event_ticker == b.event_ticker,
                                           event_title=a.event_title, title=a.title)
        # 1 paid $1, 0 paid $0, None for A YES with B NO (impossible)
        paid = pair_features.pair_paid(a.result, b.result)
        for leg in (a, b):
            if leg.ticker not in stored.labels:
                stored.labels[leg.ticker] = _contract_labels(leg.series, series_categories)
                conn.execute(insert_contract, _contract_row(leg, stored.labels[leg.ticker]))
        pair_id = len(stored.pairs) + 1
        hour_list = hours.tolist()
        conn.execute(insert_pair, (
            pair_id, a.ticker, b.ticker, pair.group_key,
            *(facts[name] for name in pair_features.PAIR_INPUT_COLUMNS),
            stored.labels[a.ticker][0], int(a.result == "yes"), int(b.result == "yes"), paid,
            int(paid is None), max(int(a.settlement_ts), int(b.settlement_ts)),
            hour_list[0], hour_list[-1], len(hour_list)))
        # A long-lived pair's rows are turned into Python values one batch at
        # a time, so fewer than two batches of rows ever wait to go in
        for start in range(0, len(hour_list), batch_rows):
            stop = start + batch_rows
            values = [_bindable(columns[name][start:stop])
                      for name in pair_features.SNAPSHOT_COLUMNS]
            batch.extend(zip(itertools.repeat(pair_id), hour_list[start:stop], *values,
                             strict=False))
            if len(batch) >= batch_rows:
                conn.executemany(insert_snapshot, batch[:batch_rows])
                del batch[:batch_rows]
        stored.pairs.append((pair_id, a.ticker, b.ticker))
        stored.rows += len(hour_list)
        stored.reordered += int(pair.reordered)
        stored.with_later += int(bool(later_contracts))
        # Whether the two contracts' own titles read as different kinds of event
        stored.other_event_types += int(
            pair_features.contract_event_types(a.event_title, a.title)
            != pair_features.contract_event_types(b.event_title, b.title))
        stored.without_trades.update(
            leg.ticker for leg, read in ((a, trades_a), (b, trades_b)) if read is None)
        stored.without_minutes.update(
            leg.ticker for leg, read in ((a, minutes_a), (b, minutes_b)) if read is None)
        # Hours in which a contract's one-minute candles stop short of its
        # hourly price: some are missing, so snapshot_columns counted none of
        # the hour's moves
        incomplete = np.zeros(hours.shape, dtype=bool)
        for candles, read in ((candles_a, minutes_a), (candles_b, minutes_b)):
            if read is not None:
                incomplete |= ~pair_features.minutes_complete(candles, read, hours)
        stored.incomplete_minutes += int(np.count_nonzero(incomplete))
        left_out["impossible"] += int(paid is None)
    if batch:
        conn.executemany(insert_snapshot, batch)
    return stored


def _left_out_for_its_record(contract: PotentialContract, day_after: int) -> bool:
    """
    Whether a single contract's own record keeps it out of the single
    contracts' tables: it has no question, no stated deadline read from its
    wording or one of 31 December 9999 (the last day a date can hold), a
    result that is neither "yes" nor "no", no close time, no settlement
    time, or a time after the UTC day the data was gathered.

    Args:
        contract (PotentialContract): The contract.
        day_after (int): The first second after that day (_day_after).

    Returns:
        bool: True when it is left out.
    """
    if not contract.question or type(contract.stated_deadline) is not date:
        return True
    # Its hours to deadline would run to the day after it
    # (pair_features.deadline_end_ts), which no date can hold
    if contract.stated_deadline == date.max:
        return True
    if contract.result not in _RESULTS:
        return True
    if contract.close_ts is None or contract.settlement_ts is None:
        return True
    return any(value is not None and int(value) >= day_after
               for value in (contract.open_ts, contract.close_ts, contract.settlement_ts))


def _write_contracts(conn: sqlite3.Connection, contracts: list[PotentialContract],
                     legs: _RecentlyRead, trades: _RecentlyRead, minutes: _RecentlyRead,
                     series_categories: Mapping[str, object], *, day_after: int) -> _Singles:
    """
    Store each single contract in single_contracts, with its quoted hours in
    contract_hours, or count it; none of them refuses the build.

    The contracts are taken in ticker order and those stored numbered from 1,
    so the same input gives the same numbers; a ticker handed over twice is one
    contract, its first record. A contract is left out when its own record
    rules it out (_left_out_for_its_record), or when its hourly candles cannot
    be read. A stored contract's hours are the whole hours from its first
    candle up to the first of its close and its settlement
    (pair_features.contract_hours), so no row reads anything from that moment
    on, and only those at which it is quoted are written (contract_columns'
    "quoted"), each with its draw (contract_draw) and every column of
    CONTRACT_COLUMNS. A contract with candles but no quoted hour is stored,
    with quoted_hours 0. Hourly rows are inserted
    config.PAIR_DATA_INSERT_BATCH_ROWS at a time.

    Args:
        conn (sqlite3.Connection): The temporary database, its tables made.
        contracts (list[PotentialContract]): The contracts.
        legs (_RecentlyRead): Reads each contract's candles (_read_candles).
        trades (_RecentlyRead): Reads each contract's trades (_read_trades).
        minutes (_RecentlyRead): Reads each contract's one-minute candles
            (_read_candles).
        series_categories (Mapping[str, object]): Kalshi's list of series,
            for each contract's category and tags.
        day_after (int): The first second after the day the data was gathered.

    Returns:
        _Singles: The counts.

    Raises:
        PairDataError: If a reader gives something of the wrong kind, or a
            series' entry in series_categories is not (category, tags).
    """
    counted = _Singles()
    insert_contract = _insert_sql("single_contracts", _SINGLE_CONTRACT_COLUMNS)
    insert_hour = _insert_sql("contract_hours", _CONTRACT_HOUR_COLUMNS)
    batch_rows = config.PAIR_DATA_INSERT_BATCH_ROWS
    batch: list[tuple] = []
    records: dict[str, PotentialContract] = {}
    for contract in contracts:
        records.setdefault(contract.ticker, contract)
    for ticker in sorted(records):
        contract = records[ticker]
        if _left_out_for_its_record(contract, day_after):
            counted.left_out += 1
            continue
        candles = legs.get(ticker)
        if candles is None:
            counted.without_candles += 1
            continue
        # The whole hours before the first of its close and its settlement
        hours = pair_features.contract_hours(
            candles, end_ts=min(int(contract.close_ts), int(contract.settlement_ts)))
        trades_read, minutes_read = trades.get(ticker), minutes.get(ticker)
        # The one definition of a contract's hourly columns; hours to deadline
        # run to its stated deadline, never its recorded close
        columns = pair_features.contract_columns(
            candles, hours, deadline_ts=pair_features.deadline_end_ts(contract.stated_deadline),
            trades=trades_read, minutes=minutes_read)
        quoted = columns["quoted"] == 1
        hour_list = hours[quoted].tolist()
        counted.stored += 1
        counted.hours += len(hour_list)
        counted.without_trades += int(trades_read is None)
        counted.without_minutes += int(minutes_read is None)
        category, tags = _contract_labels(contract.series, series_categories)
        # What kind of event its own titles are about and who decides it
        event_type = pair_features.contract_event_types(contract.event_title, contract.title)
        conn.execute(insert_contract, (
            counted.stored, ticker, contract.event_ticker, contract.series,
            contract.event_title, contract.title, contract.subtitle, category,
            json.dumps(list(tags)), contract.question, contract.stated_deadline.isoformat(),
            None if contract.open_ts is None else int(contract.open_ts),
            int(contract.close_ts), int(contract.settlement_ts), int(contract.result == "yes"),
            hour_list[0] if hour_list else None, len(hour_list),
            *(event_type[name] for name in pair_features.EVENT_TYPE_COLUMNS)))
        kept = [columns[name][quoted] for name in pair_features.CONTRACT_COLUMNS]
        for start in range(0, len(hour_list), batch_rows):
            stop = start + batch_rows
            part = hour_list[start:stop]
            # Each hour's draw, by which a share of all hours can be chosen
            draws = [pair_features.contract_draw(ticker, ts) for ts in part]
            batch.extend(zip(itertools.repeat(counted.stored), part, draws,
                             *(_bindable(values[start:stop]) for values in kept),
                             strict=False))
            if len(batch) >= batch_rows:
                conn.executemany(insert_hour, batch[:batch_rows])
                del batch[:batch_rows]
    if batch:
        conn.executemany(insert_hour, batch)
    return counted


def _write_onehot_rows(conn: sqlite3.Connection, onehot: tuple[OnehotColumn, ...],
                       stored: _Stored) -> None:
    """
    Write every stored pair's one row of pair_onehot, the impossible pairs' included.

    The rows go in config.PAIR_DATA_INSERT_BATCH_ROWS at a time, the same
    batch size as the hourly rows; each row holds one value per one-hot
    column, so with the roughly 870 columns Kalshi's categories and tags can
    give, a batch of 5,000 rows is about 35 MB of Python values.

    Args:
        conn (sqlite3.Connection): The temporary database, its layout finished.
        onehot (tuple[OnehotColumn, ...]): The one-hot columns, in table order.
        stored (_Stored): The stored pairs and their contracts' labels.
    """
    insert = _insert_sql("pair_onehot", ("pair_id", *(column.name for column in onehot)))
    batch_rows = config.PAIR_DATA_INSERT_BATCH_ROWS
    for start in range(0, len(stored.pairs), batch_rows):
        # Each pair's 0 or 1 per column, matched to its contracts' labels
        # in Kalshi's own words
        conn.executemany(insert, [
            (pair_id, *pair_features.onehot_row(onehot, {"a": stored.labels[ticker_a],
                                                         "b": stored.labels[ticker_b]}).tolist())
            for pair_id, ticker_a, ticker_b in stored.pairs[start:start + batch_rows]])


def files_beside(target: Path) -> list[Path]:
    """
    List the files SQLite left beside a database that stop a new one from taking its place.

    The writer refuses to swap while there is one (_refuse_side_files).
    model_lab.py and new_models.py ask about the models' forecasts too, a
    SQLite file like this one: nothing is trained or published while another
    program's change to them is unfinished, and their messages name these
    files.

    Args:
        target (Path): The database, or another SQLite file; it need not exist.

    Returns:
        list[Path]: Those that are there; usually none.
    """
    sides = (target.with_name(target.name + suffix) for suffix in _SWAP_BLOCKING_SUFFIXES)
    return [side for side in sides if os.path.lexists(side)]


def _refuse_side_files(target: Path) -> None:
    """
    Refuse to put a new database at target while a file SQLite left sits beside it.

    SQLite reads a write-ahead log ("-wal") or a rollback journal
    ("-journal") beside a database as part of it, even one an earlier
    database at the same path left, so a new file swapped in beside one
    could be read wrongly; and a "-shm" file means a database there is, or
    was, open in write-ahead-log mode. Only whoever knows that no process has
    the old database open can safely delete such a file, so the writer
    refuses and names it instead.

    Args:
        target (Path): Where the database goes.

    Raises:
        PairDataError: If a "-journal", "-wal" or "-shm" file sits beside target.
    """
    for side in files_beside(target):
        raise PairDataError(
            f"{side} sits beside {target}, and SQLite could read it as part of a new "
            f"database there, so the pair database is not replaced: delete {side.name} "
            "once nothing has the database open, then build it again")


def _temporary_for(target: Path, pid: int) -> Path:
    """
    Name the temporary file one build process writes a database into.

    Args:
        target (Path): Where the database goes.
        pid (int): The building process's id.

    Returns:
        Path: ".<target's name>.<pid>.tmp", in target's folder.
    """
    return target.with_name(f".{target.name}.{pid}.tmp")


def _remove_temporary(temporary: Path) -> None:
    """
    Remove the writer's temporary file and any journal beside it, if there.

    Args:
        temporary (Path): The temporary file.
    """
    for path in (temporary, temporary.with_name(temporary.name + _JOURNAL_SUFFIX)):
        with contextlib.suppress(FileNotFoundError):
            path.unlink()


def _process_has_ended(pid: int) -> bool:
    """
    Whether no process with this id runs on this machine now.

    Asks the system with signal 0, which checks a process exists and sends
    it nothing.

    Args:
        pid (int): A process id above 0.

    Returns:
        bool: True only when the system says no such process exists. A
            process this one may not signal (another user's, or one outside
            a sandbox's reach) counts as running, and so does any other
            answer, a number too large to be a process id included.
    """
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except (OSError, OverflowError):
        return False
    return False


def _remove_dead_temporaries(target: Path) -> None:
    """
    Remove the temporary files that ended builds left beside target.

    A build removes its own temporary file on any failure it can see, but a
    process killed outright (an out-of-memory kill, or a memory guard's)
    cannot, and leaves ".<name>.<pid>.tmp" behind, which can be gigabytes.
    Each such file (and any journal beside it) whose process has ended is
    removed, with one line saying so. A file whose process still runs is
    left, with one line saying so: two backtests can build at once, each
    into its own file. This process's own file is left to the caller, and a
    name whose middle is not a process id above 0 written as the writer
    writes one (digits only, no leading zero) is not the writer's and is
    never touched.

    Args:
        target (Path): Where the database goes.
    """
    prefix = f".{target.name}."
    try:
        names = [path.name for path in target.parent.iterdir()]
    except OSError:
        return
    # The build processes named by a temporary file or a journal beside one
    pids: set[int] = set()
    for name in names:
        for suffix in (".tmp", ".tmp" + _JOURNAL_SUFFIX):
            middle = name[len(prefix):-len(suffix)]
            # Digits exactly as the writer spells a process id: "054393"
            # names no file the writer makes, so it is never read as 54393
            if (name.startswith(prefix) and name.endswith(suffix)
                    and re.fullmatch(r"[0-9]+", middle) and str(int(middle)) == middle):
                pids.add(int(middle))
    for pid in sorted(pids):
        if pid < 1 or pid == os.getpid():
            continue
        temporary = _temporary_for(target, pid)
        if not _process_has_ended(pid):
            logging.info("Pair database: left %s in place: process %d, which may be "
                         "building it, still runs", temporary, pid)
            continue
        files = [path for path in (temporary,
                                   temporary.with_name(temporary.name + _JOURNAL_SUFFIX))
                 if os.path.lexists(path)]
        if not files:
            # Gone since the folder was listed: nothing to remove or report
            continue
        try:
            size = sum(path.lstat().st_size for path in files)
            _remove_temporary(temporary)
        except OSError as e:
            logging.warning("Pair database: could not remove %s, left by build process %d, "
                            "which has ended (%s)", temporary, pid, e)
            continue
        logging.info("Pair database: removed %s (%.1f MiB), left by build process %d, which "
                     "has ended", temporary, size / _BYTES_PER_MIB, pid)


def _checked_size(name: str) -> int:
    """
    Read one of the writer's sizes from config.py, as a whole number of at least 1.

    Args:
        name (str): PAIR_DATA_LEG_CACHE_SIZE or PAIR_DATA_INSERT_BATCH_ROWS.

    Returns:
        int: Its value.

    Raises:
        ValueError: If it is not a whole number of at least 1.
    """
    value = getattr(config, name)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"config.{name} must be a whole number of at least 1, not {value!r}")
    return value


def write_pair_data(pairs: Iterable[PotentialPair],
                    candles_for: Callable[[str], list[dict] | None], *,
                    trades_for: Callable[[str], list[tuple] | None],
                    minutes_for: Callable[[str], list[dict] | None],
                    contracts: Iterable[PotentialContract],
                    series_categories: Mapping[str, tuple[str, tuple[str, ...]]],
                    data_through: date, out: Path,
                    provenance: Mapping[str, str | int],
                    min_pairs: int | None = None) -> PairDataSummary:
    """
    Write a whole pair database from a list of potential pairs and a list of
    single contracts, and put it in place of the old one only once it is
    complete.

    Each pair's contracts are ordered by their stated deadlines
    (pair_features.stated_order: contract A states the earlier one), and a
    pair is left out, and counted in the meta table, when a deadline is
    unread or both fall on one day, when it repeats an earlier pair, when a
    contract has no recorded close or settlement time or a result other than
    "yes" or "no" (_ordered_pairs), when either contract's candles cannot be
    read, or when the two were never open in one whole hour (_write_pairs).
    A pair's hourly rows stop before the first of its two contracts'
    recorded closes and their two settlement times (_rows_end_ts), so no
    row is from after either contract closed or settled.
    The pairs left are sorted by (ticker_a, ticker_b), and pair_id counts
    from 1 in that order, so the same input always gives the same tables.
    Every column is worked out by pair_features alone. A contract's category
    and tags come from series_categories: its series' category (empty, NULL,
    when the series is unlisted or its category is "") and its tags as a
    JSON list ("[]" when unlisted). A pair's category is contract A's.

    Each single contract is stored in single_contracts, with its quoted hours
    in contract_hours, or counted: none of them refuses the build
    (_write_contracts).

    It writes into ".<out's name>.<process id>.tmp" in out's folder (removing
    a file of that name an earlier process with the same number left, and
    first every such file whose build process has ended,
    _remove_dead_temporaries), with SQLite's journal and its waits for the
    disk off, since a failed build is thrown away whole: the plain tables
    first (create_tables), then every
    pair, then every single contract, then the one-hot columns of the
    categories and tags the stored pairs' contracts carry, pair_onehot, both
    indexes and both views (finish_layout), then every pair's one-hot row and
    the meta table, every key of META_KEYS. The finished file is flushed to the disk and
    renamed over out (os.replace). Only the most recently used contracts'
    candles, one-minute candles and trades are held (config.PAIR_DATA_LEG_CACHE_SIZE), and hourly rows are
    inserted config.PAIR_DATA_INSERT_BATCH_ROWS at a time. It logs one line
    when it starts, one with the peak memory (memory_use.log_peak_rss), one
    with the single contracts' counts and one when it ends, which also says
    how many contracts of the list it was handed have a recorded close later
    than their settlement
    (_closes_after_settlement; no row of their pairs is from after it).

    With min_pairs given, a build that stores fewer pairs than that is
    refused as soon as every pair is written, before the rest of the file is
    built and so before the swap: the temporary file is removed and the old
    database is left as it was. A backtest run hands it
    config.PAIR_DATA_MIN_KEPT_SHARE of the old file's pairs, so a rebuild
    that lost many of them (Kalshi failing part of the candle fill, say)
    never replaces a good database.

    Args:
        pairs (Iterable[PotentialPair]): The potential pairs, in the raw
            list's order; the first of two that name the same contracts is kept.
        candles_for (Callable[[str], list[dict] | None]): Reads one
            contract's cached hourly candles by ticker, the dicts
            historical.fetch_candlesticks stores; None when they cannot be read.
        trades_for (Callable[[str], list[tuple] | None]): Keyword-only.
            Reads one contract's cached trades by ticker, the tuples
            market_details.load_market_trades gives; None when they are not
            known in full, which leaves that contract's net buying empty.
        minutes_for (Callable[[str], list[dict] | None]): Keyword-only.
            Reads one contract's cached one-minute candles by ticker, the
            dicts historical.fetch_candlesticks stores for them; None when
            they are not known, which leaves its volatilities empty.
        contracts (Iterable[PotentialContract]): Keyword-only. The contracts
            to store on their own, in a pair or not; candles_for, trades_for
            and minutes_for read each one. A ticker given twice is one
            contract, its first record.
        series_categories (Mapping[str, tuple[str, tuple[str, ...]]]):
            historical.load_series_categories' mapping, series ticker to
            (category, tags), "" for no category.
        data_through (date): The UTC day the market data was gathered.
        out (Path): Where the database goes, normally config.PAIR_DATA_FILE.
        provenance (Mapping[str, str | int]): The meta values the writer
            cannot work out, keyed by exactly PROVENANCE_KEYS: text or whole
            numbers.
        min_pairs (int | None): Keyword-only. The fewest pairs the new
            database must hold (the impossible ones count), 0 or more; None
            (the default) sets no floor.

    Returns:
        PairDataSummary: What was written.

    Raises:
        ValueError: Before anything is written, if an argument is not of
            its kind, a mistake in the call itself: a pair that is not a
            PotentialPair, a contract that is not a PotentialContract,
            provenance with other keys or values, a
            data_through that is not exactly a date, a series_categories
            that is not a mapping, a min_pairs that is not None or a whole
            number of 0 or more, or a size in config.py below 1.
        PairDataError: If the build is refused because the data cannot make
            a sound database: before anything is written, two different
            records of one pair's contract, or a pair's contract with an
            open, close or settlement time after the end of data_through's
            UTC day (a single contract with such a time is only counted); during
            the build, candles_for, trades_for or minutes_for giving something
            other than a list or None, a series' entry in series_categories that is
            not (category, tags), or fewer pairs stored than min_pairs
            (TooFewPairsError, a PairDataError); or
            if a "-journal", "-wal" or "-shm" file
            sits beside out (checked before the build and again just before
            the swap), SQLite will not turn the temporary file's journal
            off, or the one-hot columns would make a view wider than SQLite
            allows.
        Exception: Whatever else goes wrong (a reader raising, a full
            disk, the rename failing, an interrupt) is raised as it is.
            Whatever the failure, the temporary file and any journal beside
            it are removed first, and the old database is left untouched.
    """
    started = time.monotonic()
    target = Path(out)
    listed = list(pairs)
    for pair in listed:
        if not isinstance(pair, PotentialPair):
            raise ValueError(f"every pair must be a PotentialPair, not {type(pair).__name__}")
    singles = list(contracts)
    for contract in singles:
        if not isinstance(contract, PotentialContract):
            raise ValueError(f"every contract must be a PotentialContract, not "
                             f"{type(contract).__name__}")
    if type(data_through) is not date:
        raise ValueError(f"data_through must be a date, not {data_through!r}")
    if not isinstance(series_categories, Mapping):
        raise ValueError("series_categories must be a mapping of series to (category, tags)")
    if min_pairs is not None and not (isinstance(min_pairs, int)
                                      and not isinstance(min_pairs, bool) and min_pairs >= 0):
        raise ValueError(f"min_pairs must be None or a whole number of 0 or more, not "
                         f"{min_pairs!r}")
    provenance_text = _checked_provenance(provenance)
    _refuse_unsound_records(listed, data_through)
    cache_size = _checked_size("PAIR_DATA_LEG_CACHE_SIZE")
    _checked_size("PAIR_DATA_INSERT_BATCH_ROWS")
    logging.info("Pair database: building %s from %d potential pairs", target, len(listed))

    left_out = dict.fromkeys(LEFT_OUT_KEYS, 0)
    ordered = _ordered_pairs(listed, left_out)
    # Reported in the last line: no row of such a contract's pairs is from
    # after its settlement (_rows_end_ts)
    late_closes = _closes_after_settlement(listed)
    # Checked now so a long build is not wasted, and again before the swap
    _refuse_side_files(target)
    # What builds killed too hard to clean up left behind, then this
    # process's own name, which an earlier process with its number may have left
    _remove_dead_temporaries(target)
    temporary = _temporary_for(target, os.getpid())
    _remove_temporary(temporary)
    conn = None
    try:
        conn = sqlite3.connect(temporary)
        # No rollback journal (the file is thrown away whole on a failure) and
        # never write-ahead-log mode, which the reader refuses
        mode = conn.execute("PRAGMA journal_mode = OFF").fetchone()
        if mode is None or str(mode[0]).lower() != "off":
            raise PairDataError(f"SQLite would not turn the journal of {temporary} off "
                                f"(it reports {mode!r})")
        conn.execute("PRAGMA synchronous = OFF")
        create_tables(conn)
        legs = _RecentlyRead(functools.partial(_read_candles, "candles_for", candles_for),
                             cache_size)
        trades = _RecentlyRead(functools.partial(_read_trades, trades_for), cache_size)
        minutes = _RecentlyRead(functools.partial(_read_candles, "minutes_for", minutes_for),
                                cache_size)
        stored = _write_pairs(conn, ordered, legs, trades, minutes,
                              _later_deadlines(ordered, data_through), series_categories,
                              left_out)
        conn.commit()
        # Every pair is written, so the count is final: a build that lost
        # too many of the old file's pairs stops here, and the handler below
        # removes the temporary file
        if min_pairs is not None and len(stored.pairs) < min_pairs:
            kept = len(stored.pairs)
            raise TooFewPairsError(
                f"the new database would hold {kept:,} {'pair' if kept == 1 else 'pairs'}, "
                f"fewer than the {min_pairs:,} it must keep")
        counted = _write_contracts(conn, singles, legs, trades, minutes, series_categories,
                                   day_after=_day_after(data_through))
        conn.commit()
        onehot = _onehot_columns(stored)
        finish_layout(conn, onehot)
        _write_onehot_rows(conn, onehot, stored)
        # The build's peak memory, logged and kept in the meta table
        peak = memory_use.log_peak_rss(
            "after writing the pair database",
            f"{len(stored.pairs)} pairs, {stored.rows} hourly rows")
        meta = {
            FORMAT_KEY: config.PAIR_DATA_FORMAT,
            "built_at": datetime.now(UTC).strftime(_BUILT_AT_FORMAT),
            "start_date": config.PAIR_DATA_START_DATE.isoformat(),
            "data_through": data_through.isoformat(),
            # The columns a model may read, in the modelling view's order
            MODEL_INPUT_COLUMNS_KEY: json.dumps(list(pair_features.model_input_columns(
                column.name for column in onehot))),
            **{key: str(left_out[key]) for key in LEFT_OUT_KEYS},
            "reordered_from_raw_list": str(stored.reordered),
            "single_contracts": str(counted.stored),
            "contract_hours": str(counted.hours),
            "contracts_without_candles": str(counted.without_candles),
            "contracts_without_minutes": str(counted.without_minutes),
            "contracts_without_trades": str(counted.without_trades),
            "contracts_left_out": str(counted.left_out),
            "pairs_with_other_event_types": str(stored.other_event_types),
            "peak_memory_mib": "" if peak is None else f"{peak:.0f}",
            **provenance_text,
        }
        if set(meta) != set(META_KEYS):
            raise PairDataError(f"the writer's meta keys {sorted(meta)} are not META_KEYS "
                                f"{sorted(META_KEYS)}")
        conn.executemany(_insert_sql("meta", ("key", "value")),
                         [(key, meta[key]) for key in META_KEYS])
        conn.commit()
        conn.close()
        conn = None
        # SQLite never waited for the disk, so the finished file is flushed
        # once, before it takes the old one's place
        with temporary.open("rb") as handle:
            os.fsync(handle.fileno())
        size_bytes = temporary.stat().st_size
        _refuse_side_files(target)
        os.replace(temporary, target)
    except BaseException:
        if conn is not None:
            with contextlib.suppress(sqlite3.Error):
                conn.close()
        with contextlib.suppress(OSError):
            _remove_temporary(temporary)
        raise
    seconds = time.monotonic() - started
    summary = PairDataSummary(
        path=target, pairs=len(stored.pairs), contracts=len(stored.labels), rows=stored.rows,
        size_bytes=size_bytes, left_out=dict(left_out), reordered=stored.reordered,
        seconds=seconds, peak_mib=peak, single_contracts=counted.stored,
        contract_hours=counted.hours, contracts_without_candles=counted.without_candles,
        contracts_without_minutes=counted.without_minutes,
        contracts_without_trades=counted.without_trades, contracts_left_out=counted.left_out,
        pairs_with_other_event_types=stored.other_event_types)
    # The number handed over is the list's own length, not the counts added up, so
    # a contract lost without being counted would show in this line
    logging.info(
        "Pair database: single contracts: %d stored of %d handed over, with %d quoted hours; "
        "%d had no hourly prices and %d were left out for their own record; of the stored, %d "
        "had no full trades and %d no one-minute prices; stored pairs whose two contracts' "
        "event types differ: %d", counted.stored, len(singles), counted.hours,
        counted.without_candles, counted.left_out, counted.without_trades,
        counted.without_minutes, stored.other_event_types)
    logging.info(
        "Pair database: wrote %s: %d pairs of %d contracts, %d hourly rows, %.1f MiB, in "
        "%.1f s, peak memory %s; %d stored in the other order from the raw list; set "
        "aside: %s; contracts of the list whose recorded close is later than their "
        "settlement (no row of their pairs is from after it): %d; contracts whose trades "
        "are not known in full (their net buying is empty): %d; contracts with no one-minute "
        "prices (their volatilities are empty): %d; hourly rows whose one-minute prices "
        "are incomplete (that hour's moves are not known): %d; pairs with a contract at a "
        "later deadline to compare with: %d", target, summary.pairs,
        summary.contracts, summary.rows, size_bytes / _BYTES_PER_MIB, seconds,
        "not reported" if peak is None else f"{peak:.0f} MiB", summary.reordered,
        ", ".join(f"{key.replace('_', ' ')} {count}" for key, count in left_out.items()),
        late_closes, len(stored.without_trades), len(stored.without_minutes),
        stored.incomplete_minutes, stored.with_later)
    return summary
