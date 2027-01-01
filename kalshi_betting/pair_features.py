"""
File: pair_features.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    The names of the pair database's columns, and what each one means in
    plain words. The pair database (pair_db.py, the file config.PAIR_DATA_FILE)
    holds settled potential time-series pairs: one question at two deadlines,
    where the pair is YES on contract A, the one whose wording states the
    earlier deadline, and NO on contract B, the later one. It has one row for
    each pair for each whole UTC hour both contracts were open. It also holds
    single contracts, each with one row for each whole UTC hour at which it
    had a quoted price.

    This module lists the columns of that hourly table (SNAPSHOT_COLUMNS),
    gives one plain meaning for every column of every table and view
    (COLUMN_MEANINGS), and says which columns a model may read
    (model_input_columns): the hourly columns, the facts about the pair (one
    event's ladder or not, the days between its deadlines, what kind of event
    it is about and who decides it) and its one-hot columns (1 when the
    pair's contract carries a given Kalshi category or tag, 0 when not).
    Never an outcome, a ticker, a time or how long the pair lasted, since any
    of those could give the outcome away.

    It also computes every one of those columns, as the one definition of
    each: leg_history turns one contract's candles (Kalshi's hourly or
    one-minute price records) into arrays and trade_history its trades,
    contract_hours lists the hours of one contract and pair_hours those a pair
    has rows for, contract_columns works out one contract's own hourly
    columns (CONTRACT_COLUMNS) for many hours at once, and snapshot_columns
    every hourly column of a pair: its two contracts' own, from
    contract_columns, and the ones that compare the two (LaterContract is the
    same question at a later deadline, which one of those reads),
    minutes_complete says whether a contract's one-minute prices cover an
    hour, pair_columns gives the pair facts and contract_event_types one
    contract's event types, onehot_row the one-hot values,
    contract_labels the Kalshi category and tags a contract is filed under,
    pair_paid what the pair paid, stated_order which of two stated deadlines
    comes first and deadline_end_ts the instant a stated deadline ends.
    pair_db.write_pair_data builds the pair database with them, model_live
    builds a live pair's row for a trained model with the same functions, and
    the tests call them too. contract_draw gives each hour of a contract a
    fixed number, by which a share of all contracts' hours can be chosen.

Dependencies:
    Imports config (the movement windows, PAIR_FEATURE_WINDOWS; the windows
    the two volumes are compared over, PAIR_VOLUME_DIFF_WINDOWS; the volatility
    windows, the share of their moves that must be known and the minutes a
    one-minute candle covers, PAIR_VOLATILITY_WINDOWS,
    PAIR_VOLATILITY_MIN_SHARE and MINUTE_CANDLE_PERIOD_MINUTES; the windows
    whose volatilities are compared, PAIR_VOLATILITY_RATIOS; the quote age
    limit, PAIR_FEATURE_MAX_CARRY_HOURS; the range of a buyable quote,
    PAIR_FEATURE_QUOTE_RANGE; the net buying window and its fewest trades,
    PAIR_NET_BUYING_WINDOW and PAIR_NET_BUYING_MIN_TRADES; the fewest days a
    pace is read over, PAIR_PACE_MIN_DAYS; the settle days its meanings name,
    MODEL_LABEL_SETTLE_DAYS; the candles' highest NO ask,
    CANDLE_NO_ASK_CEILING; PRICE_EPSILON; and the two formulas it shares with
    the bot, time_series_mid_spread and fee_per_pair_approx), event_types
    (the event type columns, their meanings and rules), historical (its
    rule for a usable YES ask, usable_candle_ask), scanner (the order of two
    stated deadlines, same_event_ladder and SAME_DAY), numpy and the standard
    library. pair_db.py imports it for the column names, the list of columns
    a model may read and the one-hot name check, and its writer
    (write_pair_data) for every column's computation, one contract's event
    types (contract_event_types) and the filing rule (contract_labels);
    model_lab.py imports
    it for the column names (SNAPSHOT_COLUMNS, PAIR_INPUT_COLUMNS,
    CONTRACT_COLUMNS and EVENT_TYPE_COLUMNS, and KEPT_AS_STORED_COLUMNS and
    CONTRACT_KEPT_AS_STORED_COLUMNS, those reshaping hands on unchanged), the
    list of columns a model may read, the one-hot name check and the moment
    the stated deadline of contract A, or of a single contract, ends
    (deadline_end_ts), for how much each training row counts and for which
    single contracts are one event;
    model_live.py imports it to build a live pair's model row (every
    hourly column, the pair facts, the one-hot values and the filing
    rule, contract_labels), and to check a model file's columns;
    tests/pair_data_fixture.py, tests/model_lab_fixture.py and the tests
    import it too.

Notes:
    SNAPSHOT_COLUMNS, CONTRACT_COLUMNS and COLUMN_MEANINGS are built once,
    when the module is imported, from config.PAIR_FEATURE_WINDOWS,
    config.PAIR_VOLUME_DIFF_WINDOWS, config.PAIR_NET_BUYING_WINDOW,
    config.PAIR_VOLATILITY_WINDOWS and config.PAIR_VOLATILITY_RATIOS: patching
    the windows in a test afterwards changes none of them, and
    snapshot_columns and contract_columns refuse to run on windows changed
    since import (a new name or a new length). A meaning says what the column
    holds, including how it is measured, which is part of what the column is;
    a change to either needs a new config.PAIR_DATA_FORMAT.
    One-hot column names are checked here (checked_onehot_names) before
    anything uses them, including before pair_db builds any SQL from them.
    Nothing here imports the backtest, the depth model or the dashboards, so
    the live trading path may import it. A missing value is NaN (not a
    number) in the arrays this module returns, which SQLite stores as empty
    (NULL).
"""
import hashlib
import math
import numbers
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, fields
from datetime import UTC, date, datetime, timedelta
from typing import Any

import numpy as np

from . import config, event_types, historical, scanner

# The two prices each contract has at an hour, from its latest hourly candle,
# and the NO ask the backtest reads beside them
_QUOTE_FIELDS = ("yes_ask", "yes_bid", "no_ask")

# The measures whose movement over each window is a column (a_mid_chg_1h,
# mid_spread_chg_1d, ...), in table order
_MOVEMENT_MEASURES = ("a_mid", "b_mid", "mid_spread", "ask_spread", "bid_spread")

# What kind of event a question is about and who decides it, each 0 or 1, in
# table order (contract_event_types)
EVENT_TYPE_COLUMNS: tuple[str, ...] = event_types.EVENT_TYPE_COLUMNS

# The facts about a whole pair, from the pairs table, that a model may read:
# whether it is one event's ladder, the days between its deadlines, and what
# kind of event it is about and who decides it (each 0 or 1)
PAIR_INPUT_COLUMNS = ("ladder", "gap_days", *EVENT_TYPE_COLUMNS)

# The hourly columns read from contracts' trades: each contract's net buying,
# then contract B's less contract A's
TRADE_COLUMNS = tuple(f"{name}_{config.PAIR_NET_BUYING_WINDOW}"
                      for name in ("a_net_buying", "b_net_buying", "net_buying_diff"))

# The hourly column read from a third contract, the same question at the next
# deadline after contract B's
NEIGHBOUR_COLUMN = "gap_over_neighbour_pace"

# The hourly columns that say how much a price jumps: contract A's, contract
# B's and the gap between the two, each over every window of
# config.PAIR_VOLATILITY_WINDOWS
VOLATILITY_COLUMNS = tuple(f"{name}_volatility_{suffix}" for name in ("a", "b", "spread")
                           for suffix in config.PAIR_VOLATILITY_WINDOWS)

# The hourly columns that set two of those windows against each other: the
# shorter one's volatility in percent of the longer one's, for every pair of
# windows of config.PAIR_VOLATILITY_RATIOS
VOLATILITY_RATIO_COLUMNS = tuple(f"{name}_volatility_pct_{shorter}_of_{longer}"
                                 for name in ("a", "b", "spread")
                                 for shorter, longer in config.PAIR_VOLATILITY_RATIOS)

# The columns a model reads as they are stored even when its other inputs are
# reshaped (config.MODEL_RESHAPED_INPUTS): each is one fact, and none is ever huge
KEPT_AS_STORED_COLUMNS = (*TRADE_COLUMNS, NEIGHBOUR_COLUMN, *VOLATILITY_COLUMNS,
                          *VOLATILITY_RATIO_COLUMNS, *event_types.EVENT_TYPE_COLUMNS)
# Those of them that are facts about contract A, without their a_: what a
# single-contract model reads as stored for the one contract it forecasts, where
# each has an own_ in front (model_wrappers.OWN_PREFIX)
CONTRACT_KEPT_AS_STORED_COLUMNS = tuple(
    name.removeprefix("a_") for name in KEPT_AS_STORED_COLUMNS if name.startswith("a_"))

# The shape every one-hot column name takes: lower-case letters, digits and
# underscores, starting with a letter. It keeps a name safe to put in SQL
# and the same however a reader spells it
_ONEHOT_NAME = re.compile(r"[a-z][a-z0-9_]*")

# Names SQLite gives a row's own number in any table with one (pair_onehot
# has one): a column of either name would hide it, so neither is a one-hot name
_SQLITE_ROW_NUMBER_NAMES = frozenset({"rowid", "oid"})

# Kalshi trades contracts in hundredths, the unit a trade's size is added up in
_TRADE_UNITS_PER_CONTRACT = 100
# Milliseconds in a second: a trade's time is kept in milliseconds
_MS_PER_SECOND = 1_000

# Seconds in an hour and in a day, to say a window's length in words
_SECONDS_PER_HOUR = 3_600
_SECONDS_PER_DAY = 86_400

# Seconds from one of the prices volatility is measured on to the next, and how
# many moves between them an hour holds
_MINUTE_STEP_SECONDS = 60 * config.MINUTE_CANDLE_PERIOD_MINUTES
_MINUTE_MOVES = _SECONDS_PER_HOUR // _MINUTE_STEP_SECONDS

# Prices are held in units of $0.00005, as whole numbers, to add up their moves:
# the sums are then exact, so a price that never moves reads exactly 0. Kalshi
# prices are whole multiples of $0.0001, and a price here is halfway between two
# of them. A finer unit could overflow: the 43,200 one-minute moves of 30 days,
# each at most $2, need just under 2**62 (_volatilities)
_VOLATILITY_UNITS_PER_DOLLAR = 20_000


def _snapshot_columns() -> tuple[str, ...]:
    """
    Build the snapshots table's column names after (pair_id, ts), in table order.

    The order is: each contract's three quotes (A's, then B's), the two
    quote ages, the three spreads and the Kelly gate's mid spread, the cost,
    fee and break-even price, the two book widths, the movements (by measure,
    then by window), the volumes (contract A's windows, then B's), the two
    open interests, how far apart the two contracts' volumes are in percent
    (with its sign for each window, then without) and their open interests the
    same way, the two contracts' net buying and how far apart they are, the
    price gap against the neighbouring deadlines' pace, the volatilities
    (contract A's windows, contract B's, then the gap's), each shorter window's
    volatility in percent of a longer one's in the same order, the two times to
    deadline, and whether the pair could be bought.
    The movement and volume names end in the window suffixes of
    config.PAIR_FEATURE_WINDOWS, in that tuple's order, and the volume
    differences in those of config.PAIR_VOLUME_DIFF_WINDOWS. Called once, at
    import, for SNAPSHOT_COLUMNS.

    Returns:
        tuple[str, ...]: The column names.
    """
    suffixes = [suffix for suffix, _ in config.PAIR_FEATURE_WINDOWS]
    quotes = [f"{leg}_{field}" for leg in ("a", "b") for field in _QUOTE_FIELDS]
    movements = [f"{measure}_chg_{suffix}" for measure in _MOVEMENT_MEASURES
                 for suffix in suffixes]
    volumes = [f"{leg}_volume_{suffix}" for leg in ("a", "b") for suffix in suffixes]
    volume_differences = [f"volume_{size}diff_pct_{suffix}" for size in ("", "abs_")
                          for suffix in config.PAIR_VOLUME_DIFF_WINDOWS]
    return (*quotes,
            "a_quote_age_h", "b_quote_age_h",
            "ask_spread", "bid_spread", "mid_spread", "gate_mid_spread",
            "cost", "fee", "break_even",
            "a_width", "b_width",
            *movements,
            *volumes,
            "a_open_interest", "b_open_interest",
            *volume_differences,
            "open_interest_diff_pct", "open_interest_abs_diff_pct",
            *TRADE_COLUMNS, NEIGHBOUR_COLUMN, *VOLATILITY_COLUMNS, *VOLATILITY_RATIO_COLUMNS,
            "a_hours_to_deadline", "b_hours_to_deadline",
            "buyable")


# The movement and volume windows, and the windows the two volumes are compared,
# net buying is added up and volatility is measured and compared over, as config.py
# gives them when this module is imported:
# SNAPSHOT_COLUMNS' names and COLUMN_MEANINGS' window lengths are built from
# them, so no column is worked out once config's windows differ
# (_refuse_changed_windows)
_IMPORT_WINDOWS: tuple[tuple[str, int], ...] = tuple(config.PAIR_FEATURE_WINDOWS)
_IMPORT_VOLUME_DIFF_WINDOWS: tuple[str, ...] = tuple(config.PAIR_VOLUME_DIFF_WINDOWS)
_IMPORT_NET_BUYING_WINDOW: str = config.PAIR_NET_BUYING_WINDOW
_IMPORT_VOLATILITY_WINDOWS: tuple[str, ...] = tuple(config.PAIR_VOLATILITY_WINDOWS)
_IMPORT_VOLATILITY_RATIOS: tuple[tuple[str, str], ...] = tuple(config.PAIR_VOLATILITY_RATIOS)

# The snapshots table's columns after its key (pair_id, the pair, and ts, the
# hour), in table order. Every one is a REAL, a number that may be missing,
# except buyable, a 0 or 1 that is always there
SNAPSHOT_COLUMNS: tuple[str, ...] = _snapshot_columns()

# The hourly columns one contract has on its own ("yes_ask", "width", ...), in
# the same order: every one is in SNAPSHOT_COLUMNS twice, as a_ for contract A
# and b_ for contract B, and is worked out from that contract alone
# (contract_columns)
CONTRACT_COLUMNS: tuple[str, ...] = tuple(
    name[2:] for name in SNAPSHOT_COLUMNS if name.startswith("a_"))


def _window_words(seconds: int) -> str:
    """
    Say a movement or volume window's length in words, for the meanings.

    Args:
        seconds (int): The window's length in seconds, from
            config.PAIR_FEATURE_WINDOWS.

    Returns:
        str: "hour" or "day" for one of either, else "<n> hours" or
            "<n> days" (a whole number of days is said in days), or
            "<n> seconds" for a length that is neither.
    """
    days, left = divmod(seconds, _SECONDS_PER_DAY)
    if left == 0:
        return "day" if days == 1 else f"{days} days"
    hours, left = divmod(seconds, _SECONDS_PER_HOUR)
    if left == 0:
        return "hour" if hours == 1 else f"{hours} hours"
    return f"{seconds} seconds"


def _leg_words(leg: str) -> str:
    """
    Say which contract of a pair a column is about, for the meanings.

    Args:
        leg (str): "a" for contract A (the earlier stated deadline) or "b"
            for contract B (the later one).

    Returns:
        str: e.g. "contract A (the earlier stated deadline)".
    """
    name = "A" if leg == "a" else "B"
    which = "the earlier" if leg == "a" else "the later"
    return f"contract {name} ({which} stated deadline)"


def _quote_meanings(who: str) -> dict[str, str]:
    """
    Give the meanings of one contract's quotes, their age, width and open
    interest, and its hours to its deadline, each under its column's name with
    no a_ or b_ before it. _leg_meanings words a pair's two contracts with them
    and _single_contract_meanings a contract on its own.

    Args:
        who (str): What the meanings call the contract: a pair's contract
            (_leg_words) or "the market".

    Returns:
        dict[str, str]: Column name to meaning.
    """
    ceiling = f"${config.CANDLE_NO_ASK_CEILING:.2f}"
    low, high = (f"${price:.2f}" for price in config.PAIR_FEATURE_QUOTE_RANGE)
    carry = config.PAIR_FEATURE_MAX_CARRY_HOURS
    return {
        "yes_ask": (
            f"The best YES ask of {who} at this hour, in dollars per contract "
            "(0.45 is 45 cents): the price to buy YES, from its latest hourly "
            "candle (Kalshi's hourly price record) that ended at or before this "
            "hour, the one candle all its quotes and its open interest at this "
            "hour come from. Empty (NULL) when the contract has no quote at this "
            "hour, or when that candle's YES ask is missing or is not a price "
            "above $0 and below $1 (an ask of $1 means nobody sells YES)."),
        "yes_bid": (
            f"The best YES bid of {who} at this hour, in dollars per contract, "
            "from the same candle's own bid, so a real bid of 1 cent is kept. "
            "Empty (NULL) when nobody bids YES (the candle's bid is $0), when "
            "the candle's bid is missing or is not a price above $0 and below "
            "$1, or when the contract has no quote at this hour."),
        "no_ask": (
            f"The NO ask of {who} at this hour, in dollars per contract, exactly "
            "as the backtest reads it from the same candle: 1 minus the YES bid, "
            f"held to at least {low} and at most {ceiling}, and {ceiling} when "
            "nobody bids YES. Empty (NULL) when the contract has no quote at this "
            f"hour, or when the candle's NO ask is missing or outside {low} to "
            f"{high} (the candle fetch always stores one inside)."),
        "quote_age_h": (
            f"Hours from the end of the latest candle of {who} at or before this "
            "hour to this hour: how old its quotes are. Empty (NULL) when it has "
            f"no candle at or before this hour. A candle more than {carry} hours "
            f"({_window_words(carry * _SECONDS_PER_HOUR)}) old counts as missing: "
            "the contract then has no quote at this hour, so its quotes, its "
            "open interest and everything built from them are empty (NULL), "
            "while this column still holds the candle's age."),
        "width": (
            f"How wide the book of {who} is at this hour: its YES ask minus its "
            "YES bid, in dollars. Empty (NULL) when either is missing, as when "
            "nobody bids YES."),
        "open_interest": (
            f"How many contracts of {who} were held open at the end of the "
            "candle its quotes at this hour come from. Empty (NULL) when the "
            "contract has no quote at this hour, or the candle does not give a "
            "number of at least 0."),
        "hours_to_deadline": (
            f"Hours from this hour to the end of the deadline the wording of {who} "
            "states: 00:00 UTC on the day after the last day the deadline "
            "includes. Read from the wording, never from the market's recorded "
            "close, which can give the outcome away. Below 0 once that moment "
            "has passed."),
    }


def _leg_meanings(leg: str) -> dict[str, str]:
    """
    Give the meanings of one contract of a pair: its quotes, age, width, open
    interest, time to deadline, resolution and the views' text columns.

    Args:
        leg (str): "a" for contract A (the earlier stated deadline) or "b"
            for contract B (the later one).

    Returns:
        dict[str, str]: Column name to meaning, for that contract's columns.
    """
    who = _leg_words(leg)
    meanings = {f"{leg}_{name}": text for name, text in _quote_meanings(who).items()}
    meanings.update({
        f"{leg}_resolved_yes": f"1 when {who} settled YES, 0 when it settled NO.",
        f"{leg}_title": f"The title of {who} on Kalshi: the question it asks.",
        f"{leg}_category": (
            f"The Kalshi category of the series of {who}. Empty (NULL) when "
            "Kalshi's list of series does not list its series."),
        f"{leg}_tags": (
            f"The Kalshi tags of the series of {who}, as a JSON list of tag "
            "names; an empty list when it has none."),
    })
    return meanings


def _earlier_words(words: str) -> str:
    """
    Say a window's length as the time before an hour, for the meanings.

    Args:
        words (str): The window's length in words (_window_words).

    Returns:
        str: "one hour" or "one day" for one of either, else the words as they are.
    """
    return f"one {words}" if " " not in words else words


def _moved_words(seconds: int) -> str:
    """
    Say how a movement column reads its window: what is taken from what, how
    each value is read and when the column is empty.

    Args:
        seconds (int): The window's length in seconds.

    Returns:
        str: The end of a movement's meaning, from "over the last".
    """
    words = _window_words(seconds)
    carry = config.PAIR_FEATURE_MAX_CARRY_HOURS
    return (f"over the last {words}: its value at this hour minus its value "
            f"{_earlier_words(words)} earlier, in dollars, each read by the same rules at its "
            "own moment (from the latest candles at or before that moment, "
            f"none more than {carry} hours old). Empty (NULL) when either "
            "value is missing.")


def _mid_chg_meaning(who: str, seconds: int) -> str:
    """
    Give the meaning of one contract's mid movement over one window.

    Args:
        who (str): What the meanings call the contract.
        seconds (int): The window's length in seconds.

    Returns:
        str: The meaning.
    """
    return (f"How much the mid of {who}, halfway between its YES bid and YES ask, "
            f"moved {_moved_words(seconds)}")


def _volume_meaning(who: str, seconds: int) -> str:
    """
    Give the meaning of one contract's volume over one window.

    Args:
        who (str): What the meanings call the contract.
        seconds (int): The window's length in seconds.

    Returns:
        str: The meaning.
    """
    words = _window_words(seconds)
    return (f"How many contracts of {who} traded over the last "
            f"{words}: the sum of the volumes of its hourly candles that ended "
            f"after the moment {_earlier_words(words)} earlier and up to and including this "
            "hour, skipping a candle whose volume is missing or not a finite "
            "number. 0 when it has earlier candles but none in the window; "
            "empty (NULL) when it has no candle at or before this hour, or when "
            "candles ended in the window but every one of them was skipped.")


def _window_meanings(suffix: str, seconds: int) -> dict[str, str]:
    """
    Give the meanings of a pair's movement and volume columns of one window.

    Args:
        suffix (str): The window's column-name suffix ("1h", "1d", ...).
        seconds (int): The window's length in seconds.

    Returns:
        dict[str, str]: Column name to meaning, for that window's columns.
    """
    moved = _moved_words(seconds)
    meanings = {
        f"a_mid_chg_{suffix}": _mid_chg_meaning(_leg_words("a"), seconds),
        f"b_mid_chg_{suffix}": _mid_chg_meaning(_leg_words("b"), seconds),
        f"mid_spread_chg_{suffix}": f"How much mid_spread moved {moved}",
        f"ask_spread_chg_{suffix}": f"How much ask_spread moved {moved}",
        f"bid_spread_chg_{suffix}": f"How much bid_spread moved {moved}",
    }
    for leg in ("a", "b"):
        meanings[f"{leg}_volume_{suffix}"] = _volume_meaning(_leg_words(leg), seconds)
    return meanings


def _difference_meanings() -> dict[str, str]:
    """
    Give the meanings of the columns that compare the two contracts' volumes and open interests.

    Returns:
        dict[str, str]: Column name to meaning: for each window of
            config.PAIR_VOLUME_DIFF_WINDOWS, then for the open interests, the
            difference with its sign and without.
    """
    lengths = dict(config.PAIR_FEATURE_WINDOWS)
    compared = [("volume", f"_{suffix}",
                 f"how many contracts traded over the last {_window_words(lengths[suffix])}",
                 f"a_volume_{suffix} and b_volume_{suffix}")
                for suffix in config.PAIR_VOLUME_DIFF_WINDOWS]
    compared.append(("open_interest", "", "how many contracts are held open",
                     "a_open_interest and b_open_interest"))
    meanings = {}
    for what, ending, counted, columns in compared:
        signed = f"{what}_diff_pct{ending}"
        meanings[signed] = (
            f"The percent difference between the two contracts in {counted}: contract "
            "B's number (the later stated deadline) minus contract A's (the earlier), "
            "divided by the average of the two, times 100. Above 0 when B's is the "
            "larger, below 0 when A's is. It runs from -200 (only A has any) to 200 "
            "(only B has any), and is 0 when the two are equal, two zeros included. "
            f"Empty (NULL) when either of {columns} is.")
        meanings[f"{what}_abs_diff_pct{ending}"] = (
            f"{signed} without its sign: how far apart the two contracts are in "
            f"{counted}, whichever is the larger, from 0 (equal) to 200 (only one of "
            "them has any). Empty (NULL) when that is.")
    return meanings


def _net_buying_meaning(who: str) -> str:
    """
    Give the meaning of one contract's net buying column.

    Args:
        who (str): What the meanings call the contract.

    Returns:
        str: The meaning.
    """
    words = _window_words(dict(config.PAIR_FEATURE_WINDOWS)[config.PAIR_NET_BUYING_WINDOW])
    fewest = config.PAIR_NET_BUYING_MIN_TRADES
    return (
        f"Which side of {who} was being bought "
        f"over the last {words}: the contracts traded by someone who paid the asking "
        "price for YES, minus those traded by someone who paid it for NO, divided by "
        "the two together. 1 when every such trade bought YES, -1 when every one "
        "bought NO, 0 when they were equal. Read from the contract's own trades up to "
        "and including this hour, each counted by its size. Empty (NULL) when it had "
        f"fewer than {fewest} trades in that time, or its trades are not known in full.")


def _trade_and_neighbour_meanings() -> dict[str, str]:
    """
    Give the meanings of the net buying columns and of the gap against the neighbours' pace.

    Returns:
        dict[str, str]: Column name to meaning, for TRADE_COLUMNS and
            NEIGHBOUR_COLUMN.
    """
    low, high = (f"${price:.2f}" for price in config.PAIR_FEATURE_QUOTE_RANGE)
    column_a, column_b, column_diff = TRADE_COLUMNS
    meanings = {column_a: _net_buying_meaning(_leg_words("a")),
                column_b: _net_buying_meaning(_leg_words("b"))}
    meanings[column_diff] = (
        f"{column_b} minus {column_a}: above 0 when buyers leaned toward YES more on contract "
        "B than on contract A, from -2 to 2. Empty (NULL) when either is.")
    meanings[NEIGHBOUR_COLUMN] = (
        "How much wider the gap between the two contracts' prices is than the prices around "
        "it suggest, in dollars. Prices say how likely the event is on each day: from this "
        "hour to contract A's deadline by contract A's price, and from contract B's deadline "
        "to the next one by the price of contract C, the same question at the next later "
        "deadline. The average of those two daily chances, over the days between A's and B's "
        "deadlines, gives a gap; this column is gate_mid_spread minus it. Above 0 when the "
        "days between A and B are priced as likelier than the days before and after. Every "
        "price is halfway between the YES ask and 1 minus the NO ask the candle stores. C is "
        f"the nearest later deadline with a current YES ask from {low} to {high} at this "
        "hour, whose market is still open. Empty (NULL) with no such contract, when a price "
        f"is missing, or with less than {config.PAIR_PACE_MIN_DAYS:g} day left to contract "
        f"A's deadline. In the pair database C counts only when its deadline was at least "
        f"{config.MODEL_LABEL_SETTLE_DAYS} days before the data was gathered: the database "
        "holds settled contracts alone, and one with a later deadline is there only if its "
        "event had already happened, which would give the outcome away.")
    return meanings


def _volatility_meaning(what: str, suffix: str) -> str:
    """
    Give the meaning of one volatility column: a price or gap over one window.

    Args:
        what (str): What moved, such as "the price of the market".
        suffix (str): The window's column-name suffix.

    Returns:
        str: The meaning.
    """
    lengths = dict(config.PAIR_FEATURE_WINDOWS)
    cent = f"${config.PAIR_FEATURE_QUOTE_RANGE[0]:.2f}"
    return (
        f"How much {what} jumped from one minute to the next over the last "
        f"{_window_words(lengths[suffix])}, in dollars: the standard deviation of its "
        "one-minute moves. 0 when every move counted was the same, as when the price stood "
        "still. A price is halfway between the YES ask and 1 minus the NO ask Kalshi's price "
        f"record stores, as in gate_mid_spread, so nobody bidding YES counts as a bid of {cent}, "
        "and an offer that appears, goes or shifts counts as a move even when nobody "
        "trades. In a contract few people trade that can be most of it. A minute in which "
        "nobody offers YES has no price, so a move into it, out of it or across it is not "
        "counted. Kalshi makes a one-minute record only for a minute in which something "
        "changed, so a minute without one keeps the last price, for up to "
        f"{config.PAIR_FEATURE_MAX_CARRY_HOURS} hours, and each hour starts at the price of "
        "the hourly record before it. The moves of an hour whose one-minute records do not "
        "end at the price its hourly record gives, or that has an hourly record and no "
        "one-minute one, are not known, because some are missing. "
        f"Empty (NULL) when fewer than {config.PAIR_VOLATILITY_MIN_SHARE:.0%} of the window's "
        "moves are known, as when the contract was listed only lately, and when a contract's "
        "one-minute records could not be read.")


def _volatility_ratio_meaning(what: str, prefix: str, shorter: str, longer: str) -> str:
    """
    Give the meaning of one volatility percent column: a price's or gap's
    volatility over a shorter window in percent of that over a longer one.

    Args:
        what (str): What moved.
        prefix (str): What its column names begin with: "a_", "b_", "spread_",
            or "" for a contract on its own.
        shorter (str): The shorter window's suffix.
        longer (str): The longer window's suffix.

    Returns:
        str: The meaning.
    """
    lengths = dict(config.PAIR_FEATURE_WINDOWS)
    return (
        f"How much {what} jumped lately next to how much it usually does, in percent: "
        f"100 times {prefix}volatility_{shorter} divided by {prefix}volatility_{longer}. 100 "
        f"means its usual one-minute move was as big in the last "
        f"{_window_words(lengths[shorter])} as over the last {_window_words(lengths[longer])}; "
        "above 100, bigger; 0, no jumps in the shorter time. Empty (NULL) when either figure "
        f"is, and when {prefix}volatility_{longer} is 0, as when the price stood still all "
        "that time, because there is then nothing to compare with.")


def _volatility_meanings() -> dict[str, str]:
    """
    Give the meanings of a pair's volatility columns.

    Returns:
        dict[str, str]: Column name to meaning, for VOLATILITY_COLUMNS, then
            for VOLATILITY_RATIO_COLUMNS.
    """
    measured = {
        "a": f"the price of {_leg_words('a')}",
        "b": f"the price of {_leg_words('b')}",
        "spread": "the gap between the two contracts' prices (contract B's minus contract A's)"}
    meanings = {
        f"{name}_volatility_{suffix}": _volatility_meaning(what, suffix)
        for name, what in measured.items() for suffix in config.PAIR_VOLATILITY_WINDOWS}
    meanings.update({
        f"{name}_volatility_pct_{shorter}_of_{longer}":
            _volatility_ratio_meaning(what, f"{name}_", shorter, longer)
        for name, what in measured.items() for shorter, longer in config.PAIR_VOLATILITY_RATIOS})
    return meanings


def _single_contract_meanings() -> dict[str, str]:
    """
    Give the meanings of the columns only the single contracts' two tables
    have: their own facts, then one contract's hourly columns
    (CONTRACT_COLUMNS), worded by the functions that word the a_ and b_ columns.

    Returns:
        dict[str, str]: Column name to meaning.
    """
    who = "the market"
    low, high = (f"${price:.2f}" for price in config.PAIR_FEATURE_QUOTE_RANGE)
    meanings = {
        "contract_id": (
            "The contract's number in the single_contracts table, counting from 1 in the "
            "order of the tickers. It links the contract to its hourly rows in the "
            "contract_hours table. Never a model input."),
        "question": (
            "The question the contract asks, with its dates taken out, in the form two "
            "listings of one question share. Never a model input."),
        "first_quoted_ts": (
            "The first hour the contract has a row in the contract_hours table, in Unix "
            "seconds (UTC). Empty (NULL) when it has none. Never a model input: like "
            "quoted_hours, it describes the contract's whole life, which can depend on the "
            "outcome."),
        "quoted_hours": (
            "How many hourly rows the contract has in the contract_hours table: the hours "
            f"at which it had a quoted price (a YES ask from {low} to {high} and a NO ask, "
            "the two together not below $1). Never a model input: a contract whose event "
            "happens early closes early and has fewer."),
        "draw": (
            "A number from 0 up to 1 fixed for the contract and the hour, worked out from "
            "its ticker and the hour by a set formula (the BLAKE2b hash). Keeping the rows "
            "whose draw is below a share chooses that share of all contracts' hours, the "
            "same ones every time. Never a model input."),
    }
    meanings.update(_quote_meanings(who))
    for suffix, seconds in config.PAIR_FEATURE_WINDOWS:
        meanings[f"mid_chg_{suffix}"] = _mid_chg_meaning(who, seconds)
        meanings[f"volume_{suffix}"] = _volume_meaning(who, seconds)
    meanings[f"net_buying_{config.PAIR_NET_BUYING_WINDOW}"] = _net_buying_meaning(who)
    what = f"the price of {who}"
    for suffix in config.PAIR_VOLATILITY_WINDOWS:
        meanings[f"volatility_{suffix}"] = _volatility_meaning(what, suffix)
    for shorter, longer in config.PAIR_VOLATILITY_RATIOS:
        meanings[f"volatility_pct_{shorter}_of_{longer}"] = _volatility_ratio_meaning(
            what, "", shorter, longer)
    return meanings


def _column_meanings() -> dict[str, str]:
    """
    Build one plain meaning for every column of every table and view of the
    pair database, the one-hot columns aside.

    The one-hot columns (one for each Kalshi category or tag a pair's
    contract carries, named when a database is built) are described by the
    database's own onehot_columns table instead. A name that appears in two
    tables or views (pair_id, ticker_a, pair_paid, ...) has one meaning, true
    in each. Called once, at import, for COLUMN_MEANINGS.

    Returns:
        dict[str, str]: Column name to meaning.
    """
    ceiling = f"${config.CANDLE_NO_ASK_CEILING:.2f}"
    low, high = (f"${price:.2f}" for price in config.PAIR_FEATURE_QUOTE_RANGE)
    meanings = {
        # The meta table: facts about the whole database
        "key": ("The name of one fact about the whole database, in the meta "
                "table, such as format or built_at; each fact has a plain "
                "meaning of its own."),
        "value": ("That fact's value, stored as text: a name (such as the "
                  f"format, {config.PAIR_DATA_FORMAT}), a whole number written out, "
                  "a date or time in ISO form, or a JSON list; empty only where "
                  "that fact's own meaning says it may be."),
        # The contracts table: one row per contract
        "ticker": "The contract's Kalshi ticker: its unique market name on Kalshi.",
        "event_ticker": (
            "The ticker of the Kalshi event the contract is listed under. Two "
            "contracts of one event at two deadlines are rungs of one ladder."),
        "series": "The ticker of the Kalshi series the contract's event belongs to.",
        "event_title": "The title of the Kalshi event the contract is listed under.",
        "title": "The contract's own title on Kalshi: the question it asks.",
        "subtitle": (
            "The contract's outcome label on Kalshi (its subtitle, or its YES "
            "subtitle when the subtitle is empty), which tells apart contracts "
            "that share a title, such as two price levels."),
        "category": (
            "The Kalshi category of the contract's series; in the pairs table, "
            "contract A's, the category the bot files a pair under. Empty (NULL) "
            "when Kalshi's list of series does not list the series."),
        "tags": ("The Kalshi tags of the contract's series, as a JSON list of tag "
                 "names; an empty list when it has none."),
        "stated_deadline": (
            "The deadline the contract's wording states, as an ISO date "
            "(YYYY-MM-DD): the last day it includes, read from its wording (its "
            "event title, title and outcome label)."),
        "open_ts": (
            "When the contract's market opened, in Unix seconds (UTC). For a "
            "contract stored on its own, training uses it to tell which contracts "
            "are one event. Never a model input."),
        "close_ts": (
            "When the contract's market closed, in Unix seconds (UTC). A \"by "
            "<date>\" market closes early once its event happens, so this can "
            "give the outcome away: never a model input."),
        "settlement_ts": ("When the contract settled (was decided and paid out), "
                          "in Unix seconds (UTC). Never a model input."),
        "result": ("How the contract settled: 'yes' (YES paid $1) or 'no' "
                   "(NO paid $1)."),
        "resolved_yes": "1 when the contract settled YES, 0 when it settled NO.",
        "fee_multiplier": (
            "The share of Kalshi's standard taker fee charged on this "
            "contract's trades, as the bot counts it: 1.0 is the full fee."),
        # The pairs table: one row per pair
        "pair_id": ("The pair's number in this database. It links the pair's row "
                    "in the pairs table to its hourly rows and its one-hot row."),
        "ticker_a": (
            "The Kalshi ticker of contract A: the contract whose wording states "
            "the earlier deadline (never chosen by which market closed first). "
            "The pair buys YES on it."),
        "ticker_b": (
            "The Kalshi ticker of contract B: the contract whose wording states "
            "the later deadline. The pair buys NO on it."),
        "group_key": (
            "The question the two contracts share, as the pair finder groups "
            "them: their event title and title, then their outcome label, each "
            "with its dates taken out and in lower case."),
        "ladder": (
            "1 when both contracts are rungs of one event's deadline ladder (one "
            "Kalshi event listing the question at several deadlines), 0 when "
            "they come from two different events."),
        "gap_days": "Days between the two deadlines the contracts' wording states.",
        "pair_paid": (
            "What the pair (YES on contract A, NO on contract B) paid per pair "
            "of contracts: 1 when it paid $1 (both contracts settled YES, or "
            "both NO), 0 when it paid $0 (A settled NO and B YES: the event "
            "happened between the two deadlines), and empty (NULL) for A YES "
            "with B NO, which nested deadlines rule out."),
        "impossible": (
            "1 when contract A settled YES but contract B settled NO, which "
            "nested deadlines rule out (an event that happened by the earlier "
            "deadline has also happened by the later one). Such a pair stays in "
            "the pairs table and is left out of the modelling view. 0 otherwise."),
        "label_known_ts": (
            "When the pair's outcome was known: the later of the two contracts' "
            "settlement times, in Unix seconds (UTC). Never a model input."),
        "first_ts": (
            "The first hour the pair has a row in the snapshots table, in Unix "
            "seconds (UTC). Never a model input: like last_ts and hours, it "
            "describes the pair's whole life, which can depend on the outcome."),
        "last_ts": (
            "The last hour the pair has a row in the snapshots table, in Unix "
            "seconds (UTC): before the first of the two contracts' recorded "
            "closes and settlement times, which comes early when the event "
            "happens before a deadline. Never a model input, since it can give "
            "the outcome away."),
        "hours": (
            "How many hourly rows the pair has in the snapshots table. Never a "
            "model input: a pair whose event happens early closes early and "
            "has fewer."),
        # The snapshots table: one row per pair per hour
        "ts": (
            "The whole UTC hour the row describes, in Unix seconds. Nothing in the "
            "row reads a candle (Kalshi's price record of an hour or a minute) "
            "that ended, or a trade made, after this hour. A pair's rows run from "
            "the first whole hour by which both contracts have a candle and stop "
            "before the first of the two contracts' recorded closes and settlement "
            "times. A row of the contract_hours table is one contract's hour at "
            "which it has a quoted price, from its first candle up to the first of "
            "its recorded close and settlement time."),
        "ask_spread": (
            "Contract B's YES ask minus contract A's, in dollars: the gap the "
            "bot's entry rule reads. Empty (NULL) when either YES ask is "
            "missing."),
        "bid_spread": (
            "Contract B's YES bid minus contract A's, in dollars. Empty (NULL) "
            "when either YES bid is missing, as when nobody bids YES."),
        "mid_spread": (
            "Contract B's mid minus contract A's, in dollars, where a contract's "
            "mid is halfway between its YES bid and YES ask: the market's chance, "
            "read at the mids, that the event first happens between the two "
            "deadlines. Read on the real YES bids, so empty (NULL) when either "
            "contract has no YES bid (or no YES ask)."),
        "gate_mid_spread": (
            "The mid spread as the backtest's Kelly gate (its sizing rule's "
            "check) reads it: from the YES asks and the NO asks as the candles "
            f"store them, where no YES bid reads as a NO ask of {ceiling}. "
            "Empty (NULL) when either contract's YES ask or NO ask is missing, "
            "as when it has no quote at this hour."),
        "cost": (
            "What one pair costs at the asks, in dollars: YES on contract A at "
            "its YES ask plus NO on contract B at its NO ask. Empty (NULL) when "
            "either of those asks is missing."),
        "fee": (
            "Kalshi's approximate taker fee for one pair, in dollars, with each "
            "contract charged at its own fee multiplier: the fee formula the bot "
            "uses to filter and size trades. Empty (NULL) when the cost is."),
        "break_even": (
            "The cost plus the fee, in dollars: what one pair needs to pay to "
            "break even. A pair pays $1 or $0, so below $1 leaves room for a "
            "profit. Empty (NULL) when the cost is."),
        "buyable": (
            "1 when the pair could be bought at this hour by these rules: both "
            "contracts have a YES ask and a NO ask, both YES asks lie between "
            f"{low} and {high} (the backtest's entry step skips a quote outside "
            "them as settled or illiquid), neither contract's quote is crossed "
            "(its YES ask plus its NO ask is not below $1), gate_mid_spread is "
            "above 0, and cost plus fee is below $1. 0 otherwise, including when "
            "a contract has no quote."),
        # The onehot_columns table: what each one-hot column stands for
        "name": (
            "The name of a one-hot column in the pair_onehot table and the "
            "modelling view. A one-hot column holds 1 when the pair's contract "
            "carries the category or tag it stands for, and 0 when it does not."),
        "kind": ("What a one-hot column stands for: 'category' (a Kalshi category) "
                 "or 'tag' (a Kalshi tag)."),
        "leg": ("Which contract of the pair a one-hot column describes: 'a' "
                "(the earlier stated deadline) or 'b' (the later)."),
        "label": ("Kalshi's own words for what a one-hot column stands for: the "
                  "category or tag name, spelled as Kalshi spells it."),
    }
    for leg in ("a", "b"):
        meanings.update(_leg_meanings(leg))
    for suffix, seconds in config.PAIR_FEATURE_WINDOWS:
        meanings.update(_window_meanings(suffix, seconds))
    meanings.update(_difference_meanings())
    meanings.update(_trade_and_neighbour_meanings())
    meanings.update(_volatility_meanings())
    meanings.update(_single_contract_meanings())
    meanings.update(event_types.EVENT_TYPE_MEANINGS)
    return meanings


# One plain meaning for every column of every table and view of the pair
# database, one-hot columns aside (the database's onehot_columns table maps
# each of those to Kalshi's words)
COLUMN_MEANINGS: dict[str, str] = _column_meanings()


def checked_onehot_names(names: Iterable[str]) -> tuple[str, ...]:
    """
    Check one-hot column names and return them as a tuple, in the order given.

    A one-hot column holds 1 when a pair's contract carries a given Kalshi
    category or tag and 0 when it does not; its name goes into SQL
    (pair_db.finish_layout) and into the list of columns a model may read
    (model_input_columns), so each is checked here first. Quoting a name in
    SQL is no substitute for this check.

    Args:
        names (Iterable[str]): The one-hot column names, e.g. "a_cat_sports".

    Returns:
        tuple[str, ...]: The same names, in the same order.

    Raises:
        ValueError: If names is a single string rather than a collection of
            names, or a name is not a string of lower-case letters, digits and
            underscores starting with a letter, is the name of another column
            of the database (a key of COLUMN_MEANINGS, such as pair_id, ts or
            ladder), is a name SQLite gives a row's own number (rowid, oid),
            or appears twice.
    """
    if isinstance(names, str):
        raise ValueError(f"one-hot names must be a collection of names, not the string {names!r}")
    checked = tuple(names)
    seen: set[str] = set()
    for name in checked:
        if not isinstance(name, str) or _ONEHOT_NAME.fullmatch(name) is None:
            raise ValueError(
                f"one-hot column name {name!r} is not lower-case letters, digits and "
                "underscores starting with a letter")
        if name in COLUMN_MEANINGS or name in _SQLITE_ROW_NUMBER_NAMES:
            raise ValueError(f"one-hot column name {name!r} is already the name of another column")
        if name in seen:
            raise ValueError(f"one-hot column name {name!r} appears twice")
        seen.add(name)
    return checked


def model_input_columns(onehot_names: Iterable[str]) -> tuple[str, ...]:
    """
    List the columns a model may read, in order: the hourly columns, the
    pair facts, then the one-hot columns.

    None of them can give the outcome away: the list never holds the pair's
    number or hour, a ticker, an outcome (a_resolved_yes, b_resolved_yes,
    pair_paid, impossible), a time (label_known_ts, a contract's open, close
    or settlement time) or how long the pair lasted (first_ts, last_ts,
    hours). pair_db.finish_layout lists the modelling view's columns in its
    order, and pair_db.write_pair_data stores it in the meta table; the tests
    (tests/test_pair_features.py) and the test database's meta table
    (tests/pair_data_fixture.py) use it too.

    Args:
        onehot_names (Iterable[str]): The database's one-hot column names, in
            the order they are to be listed.

    Returns:
        tuple[str, ...]: SNAPSHOT_COLUMNS, then PAIR_INPUT_COLUMNS (ladder,
            gap_days and the event types), then the one-hot names in the
            order given.

    Raises:
        ValueError: If a one-hot name fails checked_onehot_names.
    """
    return SNAPSHOT_COLUMNS + PAIR_INPUT_COLUMNS + checked_onehot_names(onehot_names)


@dataclass(frozen=True, eq=False)
class LegHistory:
    """
    One contract's hourly candles, or its one-minute candles, as arrays, ready
    for contract_hours, contract_columns, pair_hours and snapshot_columns.

    Each array has one entry per candle, oldest first, and no two candles
    share an end time. A value a candle does not give, or gives in a form
    that is not a usable number, is NaN (not a number). leg_history builds
    it from candles. Building one any other way gets the same checks: the
    order is what keeps every hourly row from reading a candle that ended
    after its hour, so a LegHistory whose end times are out of order, or
    whose arrays differ in length or number type, is refused (ValueError).
    Each array is kept as a read-only copy, so nothing can change it
    afterwards. Two LegHistory objects are equal only when they are the
    same object (arrays have no single true-or-false answer to "equal"),
    and either can be a dictionary key.

    Attributes:
        ts (np.ndarray): When each candle's hour (or minute) ended, in Unix
            seconds (UTC), as 64-bit whole numbers, ascending.
        yes_ask (np.ndarray): The YES ask at the hour's end, in dollars; NaN
            unless it is a price above $0 and below $1.
        yes_bid (np.ndarray): The YES bid at the hour's end, in dollars; NaN
            unless it is a price above $0 and below $1 (a bid of $0 means
            nobody bids YES).
        no_ask (np.ndarray): The NO ask as the candle stores it, in dollars;
            NaN unless it lies within config.PAIR_FEATURE_QUOTE_RANGE.
        volume (np.ndarray): Contracts traded in the hour; NaN unless the
            candle gives a finite number.
        open_interest (np.ndarray): Contracts held open at the hour's end;
            NaN unless the candle gives a finite number of at least 0.
    """
    ts: np.ndarray
    yes_ask: np.ndarray
    yes_bid: np.ndarray
    no_ask: np.ndarray
    volume: np.ndarray
    open_interest: np.ndarray

    def __post_init__(self) -> None:
        """
        Check the arrays, then keep a read-only copy of each.

        Raises:
            ValueError: If a field is not a one-dimensional numpy array of
                its number type (64-bit whole numbers for ts, 64-bit floats
                for the rest), the arrays differ in length, or ts is not in
                strictly ascending order.
        """
        length = self.ts.size if isinstance(self.ts, np.ndarray) else None
        for field in fields(self):
            value = getattr(self, field.name)
            dtype = np.dtype(np.int64 if field.name == "ts" else np.float64)
            if not isinstance(value, np.ndarray) or value.ndim != 1 or value.dtype != dtype:
                raise ValueError(f"LegHistory.{field.name} must be a one-dimensional numpy "
                                 f"array of {dtype}, not {value!r}")
            if value.size != length:
                raise ValueError("LegHistory's arrays must hold one entry per candle, "
                                 "so all the same length")
            copy = value.copy()
            copy.flags.writeable = False
            # A frozen dataclass sets its own fields this way, here only
            object.__setattr__(self, field.name, copy)
        # Compared pairwise rather than by differences, which could overflow
        if not bool(np.all(self.ts[1:] > self.ts[:-1])):
            raise ValueError("LegHistory.ts must be strictly ascending: oldest candle "
                             "first, no two ending at one moment")


def _candle_ts(raw: Any) -> int | None:
    """
    Read a candle's end time as a whole number of Unix seconds.

    Args:
        raw (Any): The candle's "ts" value, normally an int.

    Returns:
        int | None: The time; None for anything that is not a whole number
            a 64-bit integer can hold (True and False included), so the
            candle is dropped.
    """
    if isinstance(raw, bool) or not isinstance(raw, numbers.Real):
        return None
    try:
        whole = int(raw)
    except (OverflowError, ValueError):
        # Infinity or NaN
        return None
    if whole != raw or not -2**63 <= whole < 2**63:
        return None
    return whole


def _price(raw: Any) -> float:
    """
    Read a candle's price field as a finite number of dollars, or NaN.

    Read with float(), as the backtest's entry step reads a candle's asks
    (backtester._find_entry), so a number written as text reads too.

    Args:
        raw (Any): The field's value.

    Returns:
        float: The number; NaN when it is missing, True or False, not a
            number, or infinite.
    """
    if isinstance(raw, bool):
        return math.nan
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError):
        return math.nan
    return value if math.isfinite(value) else math.nan


def _count(raw: Any) -> float:
    """
    Read a candle's volume or open interest as a finite number, or NaN.

    A count must be a real number (an int or a float; never True, False or
    text) and finite: the rule depth_model.volume_24h reads a candle's
    volume with, written again here because a module on the live path may
    not import the backtest-only depth model.

    Args:
        raw (Any): The field's value.

    Returns:
        float: The number; NaN for anything else.
    """
    if isinstance(raw, bool) or not isinstance(raw, numbers.Real):
        return math.nan
    try:
        value = float(raw)
    except OverflowError:
        # An integer too large to hold as a float
        return math.nan
    return value if math.isfinite(value) else math.nan


def _candle_values(candle: Mapping) -> tuple[float, float, float, float, float]:
    """
    Read one candle's quotes, volume and open interest by this module's rules.

    Args:
        candle (Mapping): One candle as historical.fetch_candlesticks stores
            it ("yes_ask_close", "yes_bid_close", "no_ask_close", "volume",
            "open_interest"; any may be missing).

    Returns:
        tuple[float, float, float, float, float]: The YES ask, YES bid, NO
            ask, volume and open interest, each NaN where unusable.
    """
    epsilon = config.PRICE_EPSILON
    low, high = config.PAIR_FEATURE_QUOTE_RANGE
    # The shared rule for a usable candle YES ask (above $0 and below $1),
    # handed the field as a finite number or NaN, so a value float() cannot
    # hold (a huge whole number) reads as NaN rather than raising
    yes_ask = historical.usable_candle_ask(_price(candle.get("yes_ask_close")), "yes")
    yes_bid = _price(candle.get("yes_bid_close"))
    if not epsilon < yes_bid < 1.0 - epsilon:
        yes_bid = math.nan
    no_ask = _price(candle.get("no_ask_close"))
    if not low - epsilon <= no_ask <= high + epsilon:
        no_ask = math.nan
    open_interest = _count(candle.get("open_interest"))
    if not open_interest >= 0.0:
        open_interest = math.nan
    return yes_ask, yes_bid, no_ask, _count(candle.get("volume")), open_interest


def leg_history(candles: Iterable[Mapping]) -> LegHistory:
    """
    Turn one contract's hourly candles, or its one-minute candles, into a LegHistory.

    A candle is one hour (or one minute) of a market's price record, as
    historical.fetch_candlesticks stores it: a dict whose "ts" is when it
    ended (Unix seconds). Each field is read here by the rules the
    pair database's meanings (COLUMN_MEANINGS) give: the YES ask by
    historical.usable_candle_ask, the rule the backtest shares for a usable
    candle ask (a price above $0 and below $1); the YES bid from the
    candle's own "yes_bid_close", kept when above $0 and below $1, so a
    real 1-cent bid is kept and a bid of $0 (nobody bids) is NaN; the NO ask
    exactly as stored in "no_ask_close", as the backtest's entry step and
    Kelly gate read it (the candle fetch stores 1 minus the YES bid, held
    within $0.01-$0.99, so a candle with no YES bid reads
    config.CANDLE_NO_ASK_CEILING), NaN outside config.PAIR_FEATURE_QUOTE_RANGE;
    the volume and open interest when they are finite numbers, the open
    interest also at least 0. Every price is compared with
    config.PRICE_EPSILON of room. Older cached candles may lack
    "yes_bid_close" or "open_interest": those read as NaN.

    A candle that is not a dict, or whose "ts" is not a whole number, is
    dropped. When two candles end at the same moment, the one later in the
    list is kept, as the backtest's latest-candle lookup
    (backtester._candles_at_or_before) reads the later of two such candles.

    Args:
        candles (Iterable[Mapping]): The contract's candles, in any order.

    Returns:
        LegHistory: The candles as arrays, oldest first; every array empty
            when no candle has a readable end time.
    """
    kept: dict[int, tuple[float, float, float, float, float]] = {}
    for candle in candles:
        if not isinstance(candle, Mapping):
            continue
        ts = _candle_ts(candle.get("ts"))
        if ts is None:
            continue
        # A later candle with the same end time replaces an earlier one
        kept[ts] = _candle_values(candle)
    order = sorted(kept)
    yes_ask, yes_bid, no_ask, volume, open_interest = (
        zip(*(kept[ts] for ts in order), strict=True) if order else ((),) * 5)
    # LegHistory checks the arrays and keeps read-only copies
    return LegHistory(ts=np.array(order, dtype=np.int64),
                      yes_ask=np.array(yes_ask, dtype=np.float64),
                      yes_bid=np.array(yes_bid, dtype=np.float64),
                      no_ask=np.array(no_ask, dtype=np.float64),
                      volume=np.array(volume, dtype=np.float64),
                      open_interest=np.array(open_interest, dtype=np.float64))


@dataclass(frozen=True, eq=False)
class TradeHistory:
    """
    One contract's trades as arrays, oldest first, ready for contract_columns
    and snapshot_columns.

    trade_history builds it. The contracts traded are held as whole
    hundredths, the smallest size Kalshi trades, so adding them up is exact
    however many trades came before the ones added. Equal only to itself, as
    LegHistory is.

    Attributes:
        ts_ms (np.ndarray): When each trade happened, in Unix milliseconds,
            as 64-bit whole numbers, never going back in time.
        yes_bought (np.ndarray): Hundredths of a contract traded by someone
            who paid the asking price for YES; 0 for a trade the other way.
        no_bought (np.ndarray): The same for someone who paid it for NO.
    """
    ts_ms: np.ndarray
    yes_bought: np.ndarray
    no_bought: np.ndarray

    def __post_init__(self) -> None:
        """
        Check the arrays, then keep a read-only copy of each.

        Raises:
            ValueError: If a field is not a one-dimensional numpy array of
                64-bit whole numbers, the arrays differ in length, or a trade
                is earlier than the one before it.
        """
        for field in fields(self):
            value = getattr(self, field.name)
            if (not isinstance(value, np.ndarray) or value.ndim != 1
                    or value.dtype != np.dtype(np.int64)):
                raise ValueError(f"TradeHistory.{field.name} must be a one-dimensional numpy "
                                 f"array of int64, not {value!r}")
            if value.size != self.ts_ms.size:
                raise ValueError("TradeHistory's arrays must hold one entry per trade, "
                                 "so all the same length")
            copy = value.copy()
            copy.flags.writeable = False
            # A frozen dataclass sets its own fields this way, here only
            object.__setattr__(self, field.name, copy)
        if not bool(np.all(self.ts_ms[1:] >= self.ts_ms[:-1])):
            raise ValueError("TradeHistory.ts_ms must be oldest trade first")


def trade_history(trades: Iterable[tuple]) -> TradeHistory:
    """
    Turn one contract's trades into a TradeHistory.

    The one reading of a trade's fields for the net buying columns, used by
    the pair database's writer (on the trades market_details caches) and by a
    live run (on historical.recent_trades), which both give a trade as (time
    in Unix milliseconds, YES price, contracts, side). The side is the one
    whose asking price was paid: "yes" when someone bought YES at the ask,
    "no" when someone bought NO. A trade with another side or a size that is
    not a number above 0 is left out.

    Args:
        trades (Iterable[tuple]): The contract's trades, in any order.

    Returns:
        TradeHistory: The trades as arrays, oldest first.
    """
    kept = []
    for when, _price_paid, contracts, side in trades:
        size = _count(contracts)
        if side in ("yes", "no") and size > 0:
            kept.append((when, round(size * _TRADE_UNITS_PER_CONTRACT), side == "yes"))
    kept.sort(key=lambda trade: trade[0])
    return TradeHistory(
        ts_ms=np.array([when for when, _, _ in kept], dtype=np.int64),
        yes_bought=np.array([size if yes else 0 for _, size, yes in kept], dtype=np.int64),
        no_bought=np.array([0 if yes else size for _, size, yes in kept], dtype=np.int64))


@dataclass(frozen=True, eq=False)
class LaterContract:
    """
    A contract asking a pair's question at a deadline after contract B's.

    snapshot_columns reads the pace of the days after contract B's deadline
    from it. Equal only to itself, as LegHistory is.

    Attributes:
        history (LegHistory): Its candles.
        deadline_ts (int): The moment its stated deadline ends, in Unix
            seconds (deadline_end_ts).
        closed_ts (int | None): When its market closed, in Unix seconds: from
            then on it is not read, as a live run no longer sees it. None
            while it is open.
    """
    history: LegHistory
    deadline_ts: int
    closed_ts: int | None = None


def _whole_number(value: Any) -> bool:
    """
    Whether a value is a whole number (an int or a numpy integer, not True or False).

    Args:
        value (Any): The value.

    Returns:
        bool: True for a whole number.
    """
    return isinstance(value, numbers.Integral) and not isinstance(value, bool)


def deadline_end_ts(deadline: date) -> int:
    """
    The moment a stated deadline ends: 00:00 UTC on the day after it.

    A contract's stated deadline is the last calendar day its wording
    includes ("by Mar 14, 2025" includes Mar 14). Each contract's hours to
    deadline (contract_columns) are measured to this moment, and this one
    helper is the only place it is worked out, so every reader measures to
    the same moment: the pair database's writer and the live model row
    (model_live.build_row) alike. It is a fixed UTC moment, so a daylight-saving change
    anywhere moves nothing. Never the market's recorded close, which can
    give the outcome away.

    Args:
        deadline (date): The stated deadline: exactly a date, never a
            datetime.

    Returns:
        int: The moment, in Unix seconds.

    Raises:
        ValueError: If deadline is not exactly a date.
    """
    # Exactly a date: a datetime passes isinstance(x, date) but names a moment
    if type(deadline) is not date:
        raise ValueError(f"a stated deadline must be a date, not {deadline!r}")
    after = deadline + timedelta(days=1)
    return int(datetime(after.year, after.month, after.day, tzinfo=UTC).timestamp())


def stated_order(deadline_1: date | None, deadline_2: date | None) -> tuple[int, int] | None:
    """
    Say which of two contracts' stated deadlines comes first.

    It only reshapes the answer of scanner.same_event_ladder, the one
    definition of that order which the live pair finder and the backtest
    share, so the pair database orders a pair exactly as they do. The
    deadlines are the last days the two contracts' wording includes, as
    the bot's readers read them (scanner.stated_deadline). pair_db's writer
    orders every potential pair with it (pair_db._ordered_pairs, on each
    PotentialLeg's stated_deadline, which backtester.potential_pairs reads
    with the backtest's own reader, backtester._stated_deadline_dict).
    Live model scoring checks with it that a pair's A is the earlier
    (model_live._checked_pair, on deadlines read with the live finder's
    own reader, scanner._stated), so a live pair is scored only in the
    order the database stores it.

    Args:
        deadline_1 (date | None): The first contract's stated deadline;
            None, or anything that is not exactly a date, when unread.
        deadline_2 (date | None): The second contract's.

    Returns:
        tuple[int, int] | None: (0, 1) when the first contract's deadline is
            the earlier, so it is contract A; (1, 0) when the second's is;
            None when either cannot be read or both name the same day.
    """
    # (swap, gap in days) for two different days, where swap means the second
    # is the earlier; SAME_DAY for one day; None when either is unread
    ladder = scanner.same_event_ladder(deadline_1, deadline_2)
    if ladder is None or ladder is scanner.SAME_DAY:
        return None
    swap, _gap_days = ladder
    return (1, 0) if swap else (0, 1)


def pair_columns(deadline_a: date, deadline_b: date, *, same_event: bool,
                 event_title: str | None, title: str | None) -> dict[str, int]:
    """
    Work out the facts about a whole pair that a model may read.

    Args:
        deadline_a (date): Contract A's stated deadline, exactly a date.
        deadline_b (date): Contract B's, exactly a date and later than A's.
        same_event (bool): True when both contracts are listed under one
            Kalshi event (rungs of one deadline ladder).
        event_title (str | None): Contract A's event title on Kalshi; None
            when it has none.
        title (str | None): Contract A's own title.

    Returns:
        dict[str, int]: The keys of PAIR_INPUT_COLUMNS, in order: "ladder" (1
            for two rungs of one event's ladder, 0 for two events),
            "gap_days" (calendar days from A's stated deadline to B's, above
            0), then the event types and who decides, each 0 or 1.

    Raises:
        ValueError: If a deadline is not exactly a date, A's deadline is not
            earlier than B's, same_event is not True or False, or a title is
            neither text nor None.
    """
    # The pair's order must be the one the bot's shared rule gives
    if stated_order(deadline_a, deadline_b) != (0, 1):
        raise ValueError(
            f"contract A's stated deadline must be a date earlier than contract B's: "
            f"{deadline_a!r}, {deadline_b!r}")
    if not isinstance(same_event, bool):
        raise ValueError(f"same_event must be True or False, not {same_event!r}")
    return {"ladder": int(same_event), "gap_days": (deadline_b - deadline_a).days,
            **contract_event_types(event_title, title)}


def contract_event_types(event_title: str | None, title: str | None) -> dict[str, int]:
    """
    Say what kind of event one contract's question is about and who decides it.

    The one definition of the event type columns: pair_columns gives a pair's,
    from contract A's titles, and pair_db's writer a single contract's, from
    its own.

    Args:
        event_title (str | None): The contract's event title on Kalshi; None
            when it has none.
        title (str | None): The contract's own title.

    Returns:
        dict[str, int]: Every name of EVENT_TYPE_COLUMNS, in order, each 0 or 1.

    Raises:
        ValueError: If a title is neither text nor None.
    """
    # Fixed rules on the words of Kalshi's titles
    return event_types.event_type_columns(event_title, title)


def contract_hours(leg: LegHistory, *, end_ts: int) -> np.ndarray:
    """
    Every whole UTC hour from the contract's first candle up to, not including, end_ts.

    The first is the first whole hour (a multiple of 3,600 seconds) at or
    after the end of that candle. An hour at which the contract has no price
    is listed too.

    Args:
        leg (LegHistory): The contract's candles.
        end_ts (int): Unix seconds; the caller passes a moment no later than
            the contract's recorded close and settlement time, so nothing is
            read from the moment its market closed or settled onward.
            pair_hours passes its pair's end, which comes sooner when the
            other contract closed or settled first.

    Returns:
        np.ndarray: The hours, in Unix seconds, ascending, as 64-bit whole
            numbers; empty when the contract has no candle or no whole hour
            falls before end_ts.

    Raises:
        ValueError: If end_ts is not a whole number.
    """
    if not _whole_number(end_ts):
        raise ValueError(f"end_ts must be a whole number of seconds, not {end_ts!r}")
    if leg.ts.size == 0:
        return np.empty(0, dtype=np.int64)
    # Rounded up to a whole hour
    first = -(-int(leg.ts[0]) // _SECONDS_PER_HOUR) * _SECONDS_PER_HOUR
    return np.arange(first, int(end_ts), _SECONDS_PER_HOUR, dtype=np.int64)


def contract_draw(ticker: str, ts: int) -> float:
    """
    One contract-hour's fixed draw, 0 up to 1: BLAKE2b of "<ticker>\\0<hour>", as
    model_lab.row_draw.

    A share of all contracts' hours can be chosen by keeping those whose draw
    is below the share. The draw depends only on the contract and the hour, so
    the same hours are chosen every time, and a contract gives hours in
    proportion to how many it has. model_lab.row_draw is the same rule for the
    hours of a pair. The draw is the 8-byte BLAKE2b hash of that text (UTF-8,
    the hour as whole Unix seconds), read as a big-endian whole number and
    divided by 2^64. BLAKE2b gives another hash for each length it is asked
    for, so these are not the first 8 bytes of its usual 64.

    Args:
        ticker (str): The contract's Kalshi ticker.
        ts (int): The hour, in whole Unix seconds (UTC).

    Returns:
        float: The draw, from 0 up to 1.
    """
    digest = hashlib.blake2b(f"{ticker}\x00{int(ts)}".encode(), digest_size=8).digest()
    return int.from_bytes(digest, "big") / 2 ** 64


def pair_hours(a: LegHistory, b: LegHistory, *, end_ts: int) -> np.ndarray:
    """
    List the hours a pair has rows for: the hours of contract_hours that its
    two contracts share.

    Every whole UTC hour from the first whole hour at or after the moment
    both contracts have a candle (the later of the two first candles' end
    times), up to but not including end_ts.

    Args:
        a (LegHistory): Contract A's candles.
        b (LegHistory): Contract B's candles.
        end_ts (int): Unix seconds; the caller passes the first of the two
            contracts' recorded closes and settlement times, so no row reads
            anything from the moment either market closed or settled onward
            (on a pair of two events that can be B's close).

    Returns:
        np.ndarray: The hours, in Unix seconds, ascending, as 64-bit whole
            numbers; empty when either contract has no candle or no whole
            hour falls before end_ts.

    Raises:
        ValueError: If end_ts is not a whole number.
    """
    # Both contracts' lists stop at end_ts, so the shorter one is the one that
    # starts later, or the empty one of a contract with no candle
    return min(contract_hours(a, end_ts=end_ts), contract_hours(b, end_ts=end_ts), key=len)


@dataclass(frozen=True, eq=False)
class _Quotes:
    """
    One contract's quotes at many moments, each read from its latest candle
    at or before that moment. Equal only to itself, as LegHistory is.

    Attributes:
        yes_ask (np.ndarray): The YES ask, in dollars; NaN when missing.
        yes_bid (np.ndarray): The YES bid, in dollars; NaN when missing.
        no_ask (np.ndarray): The NO ask, in dollars; NaN when missing.
        open_interest (np.ndarray): Contracts held open; NaN when missing.
        age_h (np.ndarray): Hours from that candle's end to the moment, past
            the age limit too; NaN when no candle ended at or before it.
    """
    yes_ask: np.ndarray
    yes_bid: np.ndarray
    no_ask: np.ndarray
    open_interest: np.ndarray
    age_h: np.ndarray

    @property
    def mid(self) -> np.ndarray:
        """
        The contract's price: halfway between its YES ask and YES bid.

        Returns:
            np.ndarray: The mid, in dollars; NaN without a bid or an ask.
        """
        return (self.yes_ask + self.yes_bid) / 2.0

    @property
    def gate_mid(self) -> np.ndarray:
        """
        The contract's price as gate_mid_spread reads it, on the stored NO ask.

        Returns:
            np.ndarray: Halfway between the YES ask and 1 minus the NO ask, in
                dollars; NaN when either is missing. With nobody bidding YES
                the candle stores the highest NO ask, so it still has a price.
        """
        return (self.yes_ask + 1.0 - self.no_ask) / 2.0


def _quotes_at(leg: LegHistory, moments: np.ndarray) -> _Quotes:
    """
    Read one contract's quotes at many moments.

    At each moment every quote comes from ONE candle: the latest that ended
    at or before the moment, as the backtest's entry step reads a Monday
    (backtester._find_entry, through _candles_at_or_before). When that
    candle is more than config.PAIR_FEATURE_MAX_CARRY_HOURS old, the
    contract has no quote then: its YES ask, YES bid, NO ask and open
    interest are all NaN, while the age still says how old the candle is.

    Args:
        leg (LegHistory): The contract's candles.
        moments (np.ndarray): The moments, in Unix seconds (64-bit whole
            numbers).

    Returns:
        _Quotes: The quotes at each moment.
    """
    if leg.ts.size == 0:
        # No candle at all: every value missing at every moment, each in an
        # array of its own
        return _Quotes(*(np.full(moments.shape, np.nan) for _ in range(5)))
    # The position of each moment's latest candle: one less than how many
    # candles ended at or before it (-1 when none did)
    latest = np.searchsorted(leg.ts, moments, side="right") - 1
    found = latest >= 0
    position = np.where(found, latest, 0)
    age_seconds = np.where(found, moments - leg.ts[position], 0)
    limit_seconds = config.PAIR_FEATURE_MAX_CARRY_HOURS * _SECONDS_PER_HOUR
    fresh = found & (age_seconds <= limit_seconds)

    def pick(values: np.ndarray) -> np.ndarray:
        """
        Take one field from each moment's candle, NaN where there is no fresh one.

        Args:
            values (np.ndarray): The field, one value per candle.

        Returns:
            np.ndarray: The field at each moment.
        """
        return np.where(fresh, values[position], np.nan)

    return _Quotes(yes_ask=pick(leg.yes_ask), yes_bid=pick(leg.yes_bid),
                   no_ask=pick(leg.no_ask), open_interest=pick(leg.open_interest),
                   age_h=np.where(found, age_seconds / _SECONDS_PER_HOUR, np.nan))


def _pair_spreads(qa: _Quotes, qb: _Quotes) -> dict[str, np.ndarray]:
    """
    Work out the pair's three spreads (contract B minus contract A) at many moments.

    Args:
        qa (_Quotes): Contract A's quotes.
        qb (_Quotes): Contract B's quotes, at the same moments.

    Returns:
        dict[str, np.ndarray]: "ask_spread" (at the YES asks), "bid_spread"
            (at the YES bids) and "mid_spread" (at the mids, from the real
            YES bids: a NO ask of 1 minus each YES bid), each NaN where a
            quote it needs is missing.
    """
    return {
        "ask_spread": qb.yes_ask - qa.yes_ask,
        "bid_spread": qb.yes_bid - qa.yes_bid,
        # The bot's one definition of the mid spread, the time-series
        # forecast's input, on the real bids
        "mid_spread": config.time_series_mid_spread(qa.yes_ask, 1.0 - qa.yes_bid,
                                                    qb.yes_ask, 1.0 - qb.yes_bid),
    }


def _volumes(leg: LegHistory, moments: np.ndarray, seconds: int) -> np.ndarray:
    """
    Sum one contract's traded volume over a window ending at each of many moments.

    The window holds the candles that ended after (moment - seconds) and at
    or before the moment; a candle with no readable volume is skipped. The
    result is NaN when no candle ended at or before the moment, or when
    every candle in the window lacks a volume, and 0.0 when the contract has
    earlier candles but none in the window. This is depth_model.volume_24h's
    rule, written again here because a module on the live path may not
    import the backtest-only depth model (tests/test_pair_features.py checks
    that the two agree). Each window's volumes are added up on their own, so
    a sum is exact for whole numbers of contracts and, for fractions, as
    close as adding just that window's volumes, however large the volumes
    before the window were.

    Args:
        leg (LegHistory): The contract's candles.
        moments (np.ndarray): The windows' ends, in Unix seconds.
        seconds (int): The window's length, in seconds.

    Returns:
        np.ndarray: Contracts traded in each window, as described above.
    """
    # Each window is the candles at positions [starts, ends)
    ends = np.searchsorted(leg.ts, moments, side="right")
    starts = np.searchsorted(leg.ts, moments - seconds, side="right")
    readable = ~np.isnan(leg.volume)
    # A running count of readable volumes, with a leading 0, gives how many
    # each window holds (whole numbers, so exact)
    counts = np.concatenate(([0], np.cumsum(readable, dtype=np.int64)))
    held = counts[ends] - counts[starts]
    sums = np.zeros(moments.shape)
    if moments.size:
        # np.add.reduceat over the positions (start, end, start, end, ...)
        # adds up each window by itself at the even places. A 0 appended
        # after the last candle lets an end point just past it; a window
        # with no candle gets one candle's volume there instead, replaced
        # below. A sum past the largest float reads as infinity, as adding
        # the volumes one by one would give
        values = np.append(np.where(readable, leg.volume, 0.0), 0.0)
        with np.errstate(over="ignore"):
            sums = np.add.reduceat(values, np.stack((starts, ends), axis=1).ravel())[::2]
    sums = np.where(held > 0, sums, np.nan)
    sums = np.where(starts >= ends, 0.0, sums)
    return np.where(ends == 0, np.nan, sums)


def _percent_difference(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """
    Say how much larger contract B's count is than contract A's, in percent of their average.

    Dividing by the average of the two, rather than by contract A's count,
    gives an answer when A has none, and the same size whichever contract is
    the larger. In many hours only one contract trades, so A's count is often 0.

    Args:
        a (np.ndarray): Contract A's counts (trades or contracts held open);
            NaN where unknown.
        b (np.ndarray): Contract B's, the same length.

    Returns:
        np.ndarray: float64 from -200 (only A has any) to 200 (only B has
            any); 0 where the two are equal, two zeros included; NaN where
            either is unknown.
    """
    total = a + b
    # A count is never below 0, so a total of 0 is two zeros (answered below)
    with np.errstate(divide="ignore", invalid="ignore"):
        apart = (b - a) / total * 200.0
    return np.where(total == 0, 0.0, apart)


def _net_buying(trades: TradeHistory | None, moments: np.ndarray, seconds: int) -> np.ndarray:
    """
    Say which side of a contract was being bought over a window ending at each moment.

    Args:
        trades (TradeHistory | None): The contract's trades; None when they
            are not known in full.
        moments (np.ndarray): The windows' ends, in Unix seconds.
        seconds (int): The window's length, in seconds. It holds the trades
            after (moment - seconds) and up to and including the moment.

    Returns:
        np.ndarray: Contracts bought as YES less those bought as NO, divided
            by the two together: -1 to 1. NaN with fewer than
            config.PAIR_NET_BUYING_MIN_TRADES trades in the window, or when
            the trades are not known.
    """
    if trades is None:
        return np.full(moments.shape, np.nan)
    # Each window is the trades at positions [starts, ends)
    ends = np.searchsorted(trades.ts_ms, moments * _MS_PER_SECOND, side="right")
    starts = np.searchsorted(trades.ts_ms, (moments - seconds) * _MS_PER_SECOND, side="right")

    def total(sizes: np.ndarray) -> np.ndarray:
        """
        Add up one side's trades in each window, exactly (whole hundredths).

        Args:
            sizes (np.ndarray): That side's size of every trade.

        Returns:
            np.ndarray: The sum in each window.
        """
        running = np.concatenate(([0], np.cumsum(sizes, dtype=np.int64)))
        return running[ends] - running[starts]

    yes, no = total(trades.yes_bought), total(trades.no_bought)
    enough = ends - starts >= config.PAIR_NET_BUYING_MIN_TRADES
    # Every trade kept has a size above 0, so a window with enough has a total above 0
    return np.where(enough, (yes - no) / np.maximum(yes + no, 1), np.nan)


def _gap_over_neighbour_pace(qa: _Quotes, qb: _Quotes, gap: np.ndarray,
                             later: Sequence[LaterContract], moments: np.ndarray, *,
                             deadline_a_ts: int, deadline_b_ts: int) -> np.ndarray:
    """
    Say how much wider the pair's price gap is than the deadlines around it suggest.

    A contract's price is the chance the event has happened by its deadline.
    If the event is equally likely on every day between two moments, the
    chance that it has not happened falls by the same share each day, and that
    daily share is the pace: the log of how much the chance of "not yet"
    fell, over the days it took. Two paces are read from prices, the one from
    now to contract A's deadline and the one from contract B's deadline to
    the next contract's, and their average, run over the days between A's
    deadline and B's, gives the gap those two would have.

    Args:
        qa (_Quotes): Contract A's quotes.
        qb (_Quotes): Contract B's, at the same moments.
        gap (np.ndarray): The pair's real price gap (gate_mid_spread).
        later (Sequence[LaterContract]): The contracts with later deadlines,
            nearest first.
        moments (np.ndarray): The moments, in Unix seconds.
        deadline_a_ts (int): When contract A's stated deadline ends.
        deadline_b_ts (int): When contract B's does.

    Returns:
        np.ndarray: The real gap less the one the paces give, in dollars; NaN
            where a price is missing, no later contract has a usable quote, or
            less than config.PAIR_PACE_MIN_DAYS days are left to A's deadline.
    """
    epsilon = config.PRICE_EPSILON
    low, high = config.PAIR_FEATURE_QUOTE_RANGE
    price_c = np.full(moments.shape, np.nan)
    days_c = np.full(moments.shape, np.nan)
    with np.errstate(invalid="ignore"):
        for contract in later:
            quotes = _quotes_at(contract.history, moments)
            # A YES ask outside this range is no price to compare with, and a
            # market that has closed is not in a live run's list of markets
            usable = (np.isnan(price_c) & ~np.isnan(quotes.gate_mid)
                      & (quotes.yes_ask >= low - epsilon) & (quotes.yes_ask <= high + epsilon))
            if contract.closed_ts is not None:
                usable &= moments < contract.closed_ts
            price_c = np.where(usable, quotes.gate_mid, price_c)
            days_c = np.where(usable, (contract.deadline_ts - deadline_b_ts) / _SECONDS_PER_DAY,
                              days_c)
        days_a = (deadline_a_ts - moments) / _SECONDS_PER_DAY
        days_a = np.where(days_a >= config.PAIR_PACE_MIN_DAYS, days_a, np.nan)
        # The log of the chance the event has not happened by each deadline;
        # a price is always below $1, so each is a number
        not_by_a, not_by_b = np.log1p(-qa.gate_mid), np.log1p(-qb.gate_mid)
        before = -not_by_a / days_a
        # A later deadline can never be less likely, so a price that says so
        # reads as no chance at all on the days between
        after = np.maximum(not_by_b - np.log1p(-price_c), 0.0) / days_c
        days = (deadline_b_ts - deadline_a_ts) / _SECONDS_PER_DAY
        expected = (1.0 - qa.gate_mid) * -np.expm1(-(before + after) / 2.0 * days)
    return gap - expected


def _volatility(prices: np.ndarray, places: np.ndarray, hours: int) -> np.ndarray:
    """
    Work out how much a price jumped from minute to minute, in windows ending at many hours.

    Args:
        prices (np.ndarray): One row for each hour, one hour after another,
            holding the price at the hour's start and after each of its
            minutes, in dollars; NaN where it is not known.
        places (np.ndarray): Each window's last hour, as its row in prices; at
            least hours - 1.
        hours (int): How many hours a window holds.

    Returns:
        np.ndarray: For each window, the standard deviation of its known
            one-minute moves, in dollars; NaN when fewer than
            config.PAIR_VOLATILITY_MIN_SHARE of its moves are known. A move is
            known when both its prices are.
    """
    moves = np.diff(np.round(prices * _VOLATILITY_UNITS_PER_DOLLAR), axis=1)
    known = ~np.isnan(moves)
    whole = np.where(known, moves, 0.0).astype(np.int64)
    # Each hour's sums, as running totals with a leading 0: what a window holds
    # is the total after its last hour less the total before its first
    count, total, squares = (
        running[places + 1] - running[places + 1 - hours]
        for running in (np.concatenate(([0], np.cumsum(values.sum(axis=1, dtype=np.int64))))
                        for values in (known, whole, whole * whole)))
    # The number of moves squared times their variance: exact in whole numbers,
    # and never below 0
    spread = np.sqrt((count * squares - total * total).astype(np.float64))
    return np.where(count >= config.PAIR_VOLATILITY_MIN_SHARE * hours * _MINUTE_MOVES,
                    spread / np.maximum(count, 1) / _VOLATILITY_UNITS_PER_DOLLAR, np.nan)


def _opening_price(hourly: LegHistory, starts: np.ndarray) -> np.ndarray:
    """
    Give the price an hour opens with, which stands until its first one-minute candle.

    Args:
        hourly (LegHistory): The contract's hourly candles.
        starts (np.ndarray): The starts of the hours, in Unix seconds (64-bit
            whole numbers, each on the hour).

    Returns:
        np.ndarray: Each hour's opening price, in dollars; NaN where there is
            none, or where its quote grows too old to use before the hour is
            out (config.PAIR_FEATURE_MAX_CARRY_HOURS), as it does at the end.
    """
    quotes = _quotes_at(hourly, starts)
    with np.errstate(invalid="ignore"):
        lasts = quotes.age_h + 1 <= config.PAIR_FEATURE_MAX_CARRY_HOURS
    return np.where(lasts, quotes.gate_mid, np.nan)


def minutes_complete(hourly: LegHistory, minutes: LegHistory, moments: np.ndarray
                     ) -> np.ndarray:
    """
    Say for which hours a contract's one-minute candles agree with its hourly ones.

    Kalshi makes a one-minute candle only for a minute in which something
    changed, so candles that went missing look the same as minutes in which
    nothing happened. The hourly candles tell the two apart, in two ways. The
    price after the hour's last one-minute candle must be the price at the
    hour's end. And an hour with an hourly candle must have a one-minute one:
    without this, an empty answer from Kalshi would read as an hour of calm
    whenever the price ended where it began. When either fails, some are
    missing, and the hour's moves are not known. The database's writer counts
    such hours, and a live run gives the pair no forecast. Candles missing
    before the last one received still go unnoticed, so the readers in
    historical.py give no candles at all when a request fails or one of them
    cannot be read.

    Args:
        hourly (LegHistory): The contract's hourly candles.
        minutes (LegHistory): Its one-minute candles, over those hours at least.
        moments (np.ndarray): The ends of the hours, in Unix seconds (64-bit
            whole numbers, each on the hour).

    Returns:
        np.ndarray: For each hour, True when the two agree: a one-minute candle
            if there is an hourly one, and the same price at the end, or no
            price in either (nobody offering YES, or no quote fresh enough to
            use).
    """
    end = _quotes_at(hourly, moments)
    start = _opening_price(hourly, moments - _SECONDS_PER_HOUR)
    last = _quotes_at(minutes, moments)
    with np.errstate(invalid="ignore"):
        # Whether a candle of each kind ended inside the hour; an age is NaN,
        # which compares as False, before a contract's first candle
        hourly_inside, minute_inside = end.age_h < 1.0, last.age_h < 1.0
        price = np.where(minute_inside, last.gate_mid, start)
        same = np.abs(price - end.gate_mid) <= config.PRICE_EPSILON
    return ((minute_inside | ~hourly_inside)
            & (same | (np.isnan(price) & np.isnan(end.gate_mid))))


def _minute_prices(hourly: LegHistory, minutes: LegHistory | None, ends: np.ndarray
                   ) -> np.ndarray:
    """
    Give a contract's price at each minute of many hours that follow one another.

    A minute's price is the one of the hour's latest one-minute candle by then.
    Before the hour's first one it is the price at the hour's start, from the
    hourly candles. Each hour therefore stands on its own: one whose one-minute
    candles are not complete leaves the hours after it as they are, and a live
    run needs only the hours of its longest window to get the very prices the
    database does.

    Args:
        hourly (LegHistory): The contract's hourly candles.
        minutes (LegHistory | None): Its one-minute candles; None when they
            are not known.
        ends (np.ndarray): The hours' ends, in Unix seconds (64-bit whole
            numbers, each one hour after the one before it).

    Returns:
        np.ndarray: One row for each hour, holding the price at its start and
            after each of its minutes, in dollars; NaN where there is none, and
            through every hour whose one-minute candles are not known or not
            complete (minutes_complete).
    """
    prices = np.full((ends.size, _MINUTE_MOVES + 1), np.nan)
    if minutes is None:
        return prices
    first = ends[0] - _SECONDS_PER_HOUR
    prices[:, 0] = _opening_price(hourly, ends - _SECONDS_PER_HOUR)
    # Which of the run's minutes each candle ended in, counted from 0; a candle
    # that ended as an hour began belongs to the hour before
    minute = -((first - minutes.ts) // _MINUTE_STEP_SECONDS) - 1
    inside = (minute >= 0) & (minute < ends.size * _MINUTE_MOVES)
    row, column = np.divmod(minute[inside], _MINUTE_MOVES)
    prices[row, column + 1] = _quotes_at(minutes, minutes.ts).gate_mid[inside]
    # Each minute reads the latest column by then that a price was put in: the
    # hour's start, or a candle's own, which has no price when nobody offers YES
    filled = np.zeros(prices.shape, dtype=np.int64)
    filled[row, column + 1] = column + 1
    prices = np.take_along_axis(prices, np.maximum.accumulate(filled, axis=1), axis=1)
    return np.where(minutes_complete(hourly, minutes, ends)[:, None], prices, np.nan)


@dataclass(frozen=True, eq=False)
class _MinuteRun:
    """
    A price at every minute of many hours that follow one another, and which
    of the moments asked for are read from it.

    Attributes:
        at (np.ndarray): The places of those moments among all the ones
            asked for.
        places (np.ndarray): For each of them, the row of prices that ends at
            it.
        prices (np.ndarray): One row for each hour, as _minute_prices gives
            them: the price at the hour's start and after each of its
            minutes, in dollars; NaN where it is not known.
    """
    at: np.ndarray
    places: np.ndarray
    prices: np.ndarray


def _minute_runs(hourly: LegHistory, minutes: LegHistory | None, moments: np.ndarray
                 ) -> list[_MinuteRun]:
    """
    Work out the one-minute prices a contract's volatilities at many moments are read from.

    Moments equally far past a whole hour share one run of hours, which
    reaches back over the longest of config.PAIR_VOLATILITY_WINDOWS before the
    first of them. The hours a pair has rows for are all whole ones, so they
    make one run. snapshot_columns calls this once for each contract, and both
    the contract's own volatilities and the gap's are read from what it gives.

    Args:
        hourly (LegHistory): The contract's hourly candles.
        minutes (LegHistory | None): Its one-minute candles; None when they
            are not known.
        moments (np.ndarray): The moments, in Unix seconds (64-bit whole
            numbers).

    Returns:
        list[_MinuteRun]: The runs, which share the moments out between them.
            Two contracts asked for at the same moments get runs over the same
            hours, in the same order.
    """
    lengths = dict(config.PAIR_FEATURE_WINDOWS)
    longest = max(lengths[suffix] for suffix in config.PAIR_VOLATILITY_WINDOWS)
    past_the_hour = moments % _SECONDS_PER_HOUR
    runs = []
    for past in np.unique(past_the_hour):
        at = np.flatnonzero(past_the_hour == past)
        # The end of the first hour of the first moment's longest window
        first = moments[at].min() - longest + _SECONDS_PER_HOUR
        ends = np.arange(first, moments[at].max() + 1, _SECONDS_PER_HOUR)
        runs.append(_MinuteRun(at, (moments[at] - first) // _SECONDS_PER_HOUR,
                               _minute_prices(hourly, minutes, ends)))
    return runs


def _volatilities(runs: Sequence[_MinuteRun], moments: np.ndarray) -> dict[str, np.ndarray]:
    """
    Work out every volatility column of one price, or of the gap between two, at many moments.

    Every window is measured from one minute to the next, on the one-minute
    candles (_minute_prices), so the windows can be held against one another.
    Nothing after the moment is read. The prices are those gate_mid_spread
    compares (_Quotes.gate_mid): they exist when nobody bids YES, where a price
    that needs a real bid would leave many more windows empty.

    Args:
        runs (Sequence[_MinuteRun]): The price minute by minute, as
            _minute_runs gives it for these moments.
        moments (np.ndarray): The windows' ends, in Unix seconds (64-bit whole
            numbers).

    Returns:
        dict[str, np.ndarray]: "volatility_<window>" for each window of
            config.PAIR_VOLATILITY_WINDOWS, with one value for every moment, in
            dollars; NaN where too few of a window's moves are known. Then
            "volatility_pct_<shorter>_of_<longer>" for each pair of windows of
            config.PAIR_VOLATILITY_RATIOS, in percent; NaN where either window
            has no figure, or the longer one's is 0.
    """
    lengths = dict(config.PAIR_FEATURE_WINDOWS)
    columns: dict[str, np.ndarray] = {}
    for suffix in config.PAIR_VOLATILITY_WINDOWS:
        figures = np.full(moments.shape, np.nan)
        for run in runs:
            figures[run.at] = _volatility(run.prices, run.places,
                                          lengths[suffix] // _SECONDS_PER_HOUR)
        columns[f"volatility_{suffix}"] = figures
    for shorter, longer in config.PAIR_VOLATILITY_RATIOS:
        usual = columns[f"volatility_{longer}"]
        # A price that stood still all through the longer window gives nothing to divide by
        columns[f"volatility_pct_{shorter}_of_{longer}"] = (
            100.0 * columns[f"volatility_{shorter}"] / np.where(usual > 0, usual, np.nan))
    return columns


def _refuse_changed_windows() -> None:
    """
    Refuse to work out a column once config's windows have changed since import.

    SNAPSHOT_COLUMNS, CONTRACT_COLUMNS and COLUMN_MEANINGS describe the
    windows config.py gave when this module was imported: a column worked out
    on others would not be what its name and meaning say.

    Raises:
        ValueError: If config.PAIR_FEATURE_WINDOWS,
            config.PAIR_VOLUME_DIFF_WINDOWS, config.PAIR_NET_BUYING_WINDOW,
            config.PAIR_VOLATILITY_WINDOWS or config.PAIR_VOLATILITY_RATIOS
            differs from what it was then.
    """
    for name, imported in (("PAIR_FEATURE_WINDOWS", _IMPORT_WINDOWS),
                           ("PAIR_VOLUME_DIFF_WINDOWS", _IMPORT_VOLUME_DIFF_WINDOWS),
                           ("PAIR_NET_BUYING_WINDOW", _IMPORT_NET_BUYING_WINDOW),
                           ("PAIR_VOLATILITY_WINDOWS", _IMPORT_VOLATILITY_WINDOWS),
                           ("PAIR_VOLATILITY_RATIOS", _IMPORT_VOLATILITY_RATIOS)):
        if tuple(getattr(config, name)) != tuple(imported):
            raise ValueError(f"config.{name} has changed since import, so "
                             "SNAPSHOT_COLUMNS and COLUMN_MEANINGS no longer describe it")


def _whole_moments(hours: Any) -> np.ndarray:
    """
    Read a list of hours as 64-bit whole numbers of seconds.

    Args:
        hours (Any): The hours, in Unix seconds.

    Returns:
        np.ndarray: The same hours, in the same order.

    Raises:
        ValueError: If hours is not a flat list of whole numbers.
    """
    moments = np.asarray(hours)
    if moments.ndim != 1 or not (moments.size == 0 or np.issubdtype(moments.dtype, np.integer)):
        raise ValueError("hours must be a flat list of whole numbers of seconds")
    return moments.astype(np.int64)


def _check_contract(leg: Any, deadline_ts: Any, trades: Any, minutes: Any, *, whose: str
                    ) -> None:
    """
    Check what one contract's columns are worked out from.

    Args:
        leg (Any): Its hourly candles.
        deadline_ts (Any): The moment its stated deadline ends.
        trades (Any): Its trades.
        minutes (Any): Its one-minute candles.
        whose (str): Which contract it is, as the error says it.

    Raises:
        ValueError: If leg is not a LegHistory, deadline_ts is not a whole
            number, the trades are neither a TradeHistory nor None, or the
            one-minute candles neither a LegHistory nor None.
    """
    if not isinstance(leg, LegHistory):
        raise ValueError(f"{whose}'s hourly candles must be a LegHistory (leg_history builds one)")
    if not _whole_number(deadline_ts):
        raise ValueError(f"the moment {whose}'s deadline ends must be a whole number of "
                         f"seconds, not {deadline_ts!r}")
    if trades is not None and not isinstance(trades, TradeHistory):
        raise ValueError(f"{whose}'s trades must be a TradeHistory (trade_history builds one) "
                         "or None")
    if minutes is not None and not isinstance(minutes, LegHistory):
        raise ValueError(f"{whose}'s one-minute candles must be a LegHistory (leg_history "
                         "builds one) or None")


def contract_columns(leg: LegHistory, hours: np.ndarray, *, deadline_ts: int,
                     trades: TradeHistory | None, minutes: LegHistory | None,
                     minute_prices: Any = None) -> dict[str, np.ndarray]:
    """
    Work out every hourly column of one contract: CONTRACT_COLUMNS, then "quoted".

    The one definition of each of them. A pair's rows hold them for both of
    its contracts (snapshot_columns, which puts a_ or b_ before each name),
    and COLUMN_MEANINGS gives their meanings under those names. At each hour:

    - The contract's quotes (YES ask, YES bid, NO ask) and open interest come
      from one candle, its latest at or before the hour, carried forward at
      most config.PAIR_FEATURE_MAX_CARRY_HOURS; past that they are NaN, and
      the quote age still holds the candle's age.
    - The width is the YES ask minus the YES bid. The mid is
      (YES ask + YES bid) / 2, NaN without a bid, and its movement over a
      window of config.PAIR_FEATURE_WINDOWS is the mid at the hour minus the
      mid one window earlier, read by the same rules at that earlier moment
      (its own candle, its own age limit), NaN when either is.
    - A volume sums the candles that ended in the window (hour - window,
      hour] (_volumes).
    - The net buying (_net_buying) reads the trades in the window
      config.PAIR_NET_BUYING_WINDOW up to the hour.
    - A volatility over a window of config.PAIR_VOLATILITY_WINDOWS is the
      standard deviation of the price's minute-to-minute moves up to the hour
      (_volatilities), on the prices gate_mid_spread compares and the
      one-minute candles; NaN when fewer than
      config.PAIR_VOLATILITY_MIN_SHARE of the moves are known. A volatility
      percent is the shorter window's figure of a pair of
      config.PAIR_VOLATILITY_RATIOS in percent of the longer one's; NaN when
      either is, or when the longer one's is 0.
    - Hours to deadline run to deadline_ts.

    quoted is 1 when the YES ask and the NO ask are there, the YES ask lies within
    config.PAIR_FEATURE_QUOTE_RANGE and the book is not crossed: the tests "buyable"
    makes of each contract of a pair. minute_prices is the contract's one-minute prices,
    one series for each run of hours, when the caller has already worked them out.

    Nothing reads a candle that ended, or a trade made, after the hour. An
    hour's values are the same whichever other hours are asked for with it,
    so a contract's own hours and its pair's, which may start later, give the
    same ones where they meet.

    Args:
        leg (LegHistory): The contract's hourly candles.
        hours (np.ndarray): The hours, in Unix seconds, as whole numbers
            (contract_hours lists a contract's).
        deadline_ts (int): The moment its stated deadline ends, in Unix
            seconds (deadline_end_ts).
        trades (TradeHistory | None): Its trades (trade_history); None when
            they are not known in full, which leaves its net buying empty.
        minutes (LegHistory | None): Its one-minute candles, over the longest
            of config.PAIR_VOLATILITY_WINDOWS up to each of the hours at
            least; None when they are not known, which leaves its
            volatilities empty.
        minute_prices (Any): What _minute_runs gives for this contract at
            these hours, read in place of minutes; None to work it out here.
            It is not checked: prices made for another contract or for other
            hours give wrong volatilities and no error.

    Returns:
        dict[str, np.ndarray]: The names of CONTRACT_COLUMNS, in that order,
            each an array of 64-bit floats as long as hours with NaN for a
            missing value; then "quoted", 0 or 1 as 64-bit whole numbers.

    Raises:
        ValueError: If leg is not a LegHistory, hours is not a list of whole
            numbers, deadline_ts is not a whole number, the trades are
            neither a TradeHistory nor None, the one-minute candles neither a
            LegHistory nor None, or config's windows have changed since this
            module was imported (_refuse_changed_windows).
    """
    _refuse_changed_windows()
    moments = _whole_moments(hours)
    _check_contract(leg, deadline_ts, trades, minutes, whose="the contract")
    epsilon = config.PRICE_EPSILON
    low, high = config.PAIR_FEATURE_QUOTE_RANGE

    quotes = _quotes_at(leg, moments)
    columns: dict[str, np.ndarray] = {
        "yes_ask": quotes.yes_ask,
        "yes_bid": quotes.yes_bid,
        "no_ask": quotes.no_ask,
        "quote_age_h": quotes.age_h,
        "width": quotes.yes_ask - quotes.yes_bid,
        "open_interest": quotes.open_interest,
        "hours_to_deadline": (int(deadline_ts) - moments) / _SECONDS_PER_HOUR,
    }
    for suffix, seconds in config.PAIR_FEATURE_WINDOWS:
        columns[f"mid_chg_{suffix}"] = quotes.mid - _quotes_at(leg, moments - seconds).mid
        columns[f"volume_{suffix}"] = _volumes(leg, moments, seconds)
    window = dict(config.PAIR_FEATURE_WINDOWS)[config.PAIR_NET_BUYING_WINDOW]
    columns[f"net_buying_{config.PAIR_NET_BUYING_WINDOW}"] = _net_buying(trades, moments, window)
    columns.update(_volatilities(
        _minute_runs(leg, minutes, moments) if minute_prices is None else minute_prices, moments))
    # Each test is written so that NaN fails it (every comparison with NaN
    # is False), so a missing value never reads as quoted
    with np.errstate(invalid="ignore"):
        quoted = ~np.isnan(quotes.yes_ask) & ~np.isnan(quotes.no_ask)
        quoted &= (quotes.yes_ask >= low - epsilon) & (quotes.yes_ask <= high + epsilon)
        # Not crossed: a YES ask plus NO ask below $1 is a crossed book
        quoted &= quotes.yes_ask + quotes.no_ask >= 1.0 - epsilon
    columns["quoted"] = quoted.astype(np.int64)
    return {name: columns[name] for name in (*CONTRACT_COLUMNS, "quoted")}


def snapshot_columns(a: LegHistory, b: LegHistory, hours: np.ndarray, *,
                     deadline_a_ts: int, deadline_b_ts: int,
                     fee_multiplier_a: float, fee_multiplier_b: float,
                     trades_a: TradeHistory | None, trades_b: TradeHistory | None,
                     minutes_a: LegHistory | None, minutes_b: LegHistory | None,
                     later_contracts: Sequence[LaterContract]) -> dict[str, np.ndarray]:
    """
    Work out every hourly column of a pair, for all of its hours at once.

    The one definition of each column of the pair database's hourly table,
    by the meanings COLUMN_MEANINGS gives. Contract A is YES (the earlier
    stated deadline) and contract B is NO (the later one). The columns that
    start with a_ and b_ are each contract's own, as contract_columns works
    them out: its quotes, their age and width, how its price moved and how
    much it jumps, its volumes, open interest and net buying, and the hours
    to its deadline. The others compare the two contracts at each hour:

    - ask_spread and bid_spread are B minus A at the YES asks and at the YES
      bids. mid_spread comes from config.time_series_mid_spread on the real
      bids (a NO ask of 1 minus each YES bid); gate_mid_spread from the same
      formula on the NO asks as the candles store them, as the backtest's
      Kelly gate reads them.
    - cost is A's YES ask plus B's NO ask; fee is config.fee_per_pair_approx
      of those two prices, each contract charged its own fee multiplier;
      break_even is cost plus fee.
    - The movement of a spread over a window of config.PAIR_FEATURE_WINDOWS
      is its value at the hour minus its value one window earlier, that one
      from the two contracts' quotes read by the same rules at that earlier
      moment (their own candles, their own age limit), NaN when either is.
    - The two volumes over each window of config.PAIR_VOLUME_DIFF_WINDOWS,
      and the two open interests, are compared in percent of their average
      (_percent_difference), with the sign and without.
    - net_buying_diff is contract B's net buying less contract A's.
    - gap_over_neighbour_pace (_gap_over_neighbour_pace) compares
      gate_mid_spread with the gap the prices of the days before contract A's
      deadline and after contract B's suggest.
    - The volatilities of the gap between the two prices, contract B's minus
      contract A's at each minute, are measured as each contract's own are
      (_volatilities), and so are their percents.
    - buyable is 1 exactly when both contracts are quoted (contract_columns:
      both asks there, the YES ask within config.PAIR_FEATURE_QUOTE_RANGE,
      since the backtest's entry step skips a quote outside it, and a book
      that is not crossed, as the backtest's Kelly gate tests it),
      gate_mid_spread is above 0 and break_even is below $1; every
      comparison has config.PRICE_EPSILON of room, and a missing value never
      passes one.

    Nothing reads a candle that ended, or a trade made, after the hour.

    Args:
        a (LegHistory): Contract A's hourly candles.
        b (LegHistory): Contract B's hourly candles.
        hours (np.ndarray): The hours, in Unix seconds, as whole numbers
            (pair_hours lists a pair's).
        deadline_a_ts (int): The moment contract A's stated deadline ends,
            in Unix seconds (deadline_end_ts).
        deadline_b_ts (int): The same for contract B.
        fee_multiplier_a (float): The share of Kalshi's standard taker fee
            charged on contract A's trades (1.0 is the full fee, 0 none); at
            least 0.
        fee_multiplier_b (float): The same for contract B.
        trades_a (TradeHistory | None): Contract A's trades (trade_history);
            None when they are not known in full, which leaves its net buying
            empty.
        trades_b (TradeHistory | None): The same for contract B.
        minutes_a (LegHistory | None): Contract A's one-minute candles, over
            the longest of config.PAIR_VOLATILITY_WINDOWS up to each of the
            hours at least; None when they are not known, which leaves its
            volatilities and the gap's empty.
        minutes_b (LegHistory | None): The same for contract B.
        later_contracts (Sequence[LaterContract]): The contracts asking the same
            question at deadlines after contract B's, nearest deadline first;
            empty when there are none, which leaves gap_over_neighbour_pace
            empty.

    Returns:
        dict[str, np.ndarray]: Exactly the names of SNAPSHOT_COLUMNS, in
            that order, each an array as long as hours: 64-bit floats with
            NaN for a missing value, but buyable, 0 or 1 as 64-bit whole
            numbers.

    Raises:
        ValueError: If a or b is not a LegHistory, hours is not a list of
            whole numbers, a deadline moment is not a whole number, a fee
            multiplier is not a finite number of at least 0, the trades are
            neither a TradeHistory nor None, the one-minute candles neither a
            LegHistory nor None, a later contract is not a
            LaterContract, has a deadline not after contract B's or is out of
            order, or config.PAIR_FEATURE_WINDOWS,
            config.PAIR_VOLUME_DIFF_WINDOWS, config.PAIR_NET_BUYING_WINDOW,
            config.PAIR_VOLATILITY_WINDOWS or
            config.PAIR_VOLATILITY_RATIOS has changed since this module was
            imported (SNAPSHOT_COLUMNS and COLUMN_MEANINGS describe the windows
            they had then).
    """
    _refuse_changed_windows()
    moments = _whole_moments(hours)
    _check_contract(a, deadline_a_ts, trades_a, minutes_a, whose="contract A")
    _check_contract(b, deadline_b_ts, trades_b, minutes_b, whose="contract B")
    for name, value in (("fee_multiplier_a", fee_multiplier_a),
                        ("fee_multiplier_b", fee_multiplier_b)):
        # A negative multiplier would give a negative fee and could mark a
        # pair buyable that Kalshi's fee would not leave room for
        if (isinstance(value, bool) or not isinstance(value, numbers.Real)
                or not math.isfinite(value) or value < 0):
            raise ValueError(f"{name} must be a finite number of at least 0, not {value!r}")
    after = deadline_b_ts
    for contract in later_contracts:
        if (not isinstance(contract, LaterContract) or not _whole_number(contract.deadline_ts)
                or contract.deadline_ts <= deadline_b_ts or contract.deadline_ts < after):
            raise ValueError("later_contracts must hold LaterContract records whose deadlines "
                             "are after contract B's, nearest first")
        after = contract.deadline_ts
    epsilon = config.PRICE_EPSILON

    # Each contract's one-minute prices are worked out once: its own
    # volatilities and the gap's are both read from them
    runs_a, runs_b = _minute_runs(a, minutes_a, moments), _minute_runs(b, minutes_b, moments)
    own_a = contract_columns(a, moments, deadline_ts=deadline_a_ts, trades=trades_a,
                             minutes=minutes_a, minute_prices=runs_a)
    own_b = contract_columns(b, moments, deadline_ts=deadline_b_ts, trades=trades_b,
                             minutes=minutes_b, minute_prices=runs_b)
    columns = {f"{leg}_{name}": own[name] for leg, own in (("a", own_a), ("b", own_b))
               for name in CONTRACT_COLUMNS}

    qa, qb = _quotes_at(a, moments), _quotes_at(b, moments)
    spreads = _pair_spreads(qa, qb)
    columns.update(spreads)
    # The mid spread as the backtest's Kelly gate reads it: on the NO asks as
    # the candles store them, where no YES bid reads as the ceiling
    gate = config.time_series_mid_spread(qa.yes_ask, qa.no_ask, qb.yes_ask, qb.no_ask)
    columns["gate_mid_spread"] = gate
    cost = qa.yes_ask + qb.no_ask
    # The bot's approximate fee for one pair, each contract at its own multiplier
    fee = config.fee_per_pair_approx(qa.yes_ask, qb.no_ask, multiplier_a=fee_multiplier_a,
                                     multiplier_b=fee_multiplier_b)
    columns["cost"], columns["fee"], columns["break_even"] = cost, fee, cost + fee
    for suffix, seconds in config.PAIR_FEATURE_WINDOWS:
        earlier = moments - seconds
        then = _pair_spreads(_quotes_at(a, earlier), _quotes_at(b, earlier))
        for spread in ("mid_spread", "ask_spread", "bid_spread"):
            columns[f"{spread}_chg_{suffix}"] = spreads[spread] - then[spread]
    for what, endings in (
            ("volume", [f"_{suffix}" for suffix in config.PAIR_VOLUME_DIFF_WINDOWS]),
            ("open_interest", [""])):
        for ending in endings:
            apart = _percent_difference(columns[f"a_{what}{ending}"], columns[f"b_{what}{ending}"])
            columns[f"{what}_diff_pct{ending}"] = apart
            columns[f"{what}_abs_diff_pct{ending}"] = np.abs(apart)
    buying_a, buying_b, buying_diff = TRADE_COLUMNS
    columns[buying_diff] = columns[buying_b] - columns[buying_a]
    columns[NEIGHBOUR_COLUMN] = _gap_over_neighbour_pace(
        qa, qb, gate, later_contracts, moments,
        deadline_a_ts=int(deadline_a_ts), deadline_b_ts=int(deadline_b_ts))
    # The gap between the two prices minute by minute: both contracts' runs
    # cover the same hours, since both were asked for at the same moments
    gap_runs = [_MinuteRun(run_a.at, run_a.places, run_b.prices - run_a.prices)
                for run_a, run_b in zip(runs_a, runs_b, strict=True)]
    columns.update((f"spread_{name}", figures)
                   for name, figures in _volatilities(gap_runs, moments).items())
    # Each test is written so that NaN fails it (every comparison with NaN
    # is False), so a missing value never reads as buyable
    with np.errstate(invalid="ignore"):
        buyable = ((own_a["quoted"] == 1) & (own_b["quoted"] == 1)
                   & (gate > epsilon) & (cost + fee < 1.0 - epsilon))
    columns["buyable"] = buyable.astype(np.int64)
    return {name: columns[name] for name in SNAPSHOT_COLUMNS}


def onehot_row(onehot: Iterable[Any],
               leg_labels: Mapping[str, tuple[str | None, tuple[str, ...]]]) -> np.ndarray:
    """
    Give one pair's 0 or 1 for each one-hot column.

    A one-hot column stands for one Kalshi category or tag on one contract
    of the pair; it holds 1 when that contract's series carries it, matched
    exactly in Kalshi's own words, and 0 when not.

    Args:
        onehot (Iterable[Any]): The database's one-hot columns, in table
            order: the same pair_db.OnehotColumn list pair_db.finish_layout
            takes, each with .name, .kind ("category" or "tag"), .leg ("a" or
            "b") and .label (Kalshi's words).
        leg_labels (Mapping[str, tuple[str | None, tuple[str, ...]]]): For
            exactly "a" and "b", the contract's (category, tags), a tuple of
            two: its series' Kalshi category, None when Kalshi's list of
            series lacks it, and its tags as a tuple, list, set or frozenset
            of text.

    Returns:
        np.ndarray: One 0 or 1 per one-hot column, in onehot's order, as
            64-bit whole numbers.

    Raises:
        ValueError: If leg_labels does not hold exactly "a" and "b", a
            leg's labels are not a tuple of two, a category is neither text
            nor None, the tags are not a tuple, list, set or frozenset (a
            single string, None or a generator included) or hold anything
            but text, or a column has a kind other than "category" or "tag"
            or a leg other than "a" or "b".
    """
    if set(leg_labels) != {"a", "b"}:
        raise ValueError(f"leg_labels must hold exactly 'a' and 'b', not {sorted(leg_labels)}")
    carried: dict[str, tuple[str | None, frozenset[str]]] = {}
    for leg, labels in leg_labels.items():
        if not isinstance(labels, tuple) or len(labels) != 2:
            raise ValueError(f"leg {leg}'s labels must be (category, tags), not {labels!r}")
        category, tags = labels
        if category is not None and not isinstance(category, str):
            raise ValueError(f"leg {leg}'s category must be text or None, not {category!r}")
        # Only a finished collection: a single string would be matched letter
        # by letter, and a generator would be used up by the check below and
        # leave no tag to match
        if (not isinstance(tags, (tuple, list, set, frozenset))
                or not all(isinstance(tag, str) for tag in tags)):
            raise ValueError(f"leg {leg}'s tags must be a tuple, list, set or frozenset "
                             f"of text, not {tags!r}")
        carried[leg] = (category, frozenset(tags))
    values = []
    for column in onehot:
        if column.leg not in carried:
            raise ValueError(f"one-hot column {column.name!r} has leg {column.leg!r}")
        category, tags = carried[column.leg]
        if column.kind == "category":
            values.append(int(category is not None and column.label == category))
        elif column.kind == "tag":
            values.append(int(column.label in tags))
        else:
            raise ValueError(f"one-hot column {column.name!r} has kind {column.kind!r}")
    return np.array(values, dtype=np.int64)


def contract_labels(series: str, series_categories: Mapping[str, object]
                    ) -> tuple[str | None, tuple[str, ...]]:
    """
    Read a contract's Kalshi category and tags from Kalshi's list of series.

    The one rule for filing a contract under its labels, which onehot_row
    then matches the one-hot columns against: the pair database's writer
    files every stored contract with it (pair_db._contract_labels, which
    turns its ValueError into the writer's PairDataError), and a live run
    scoring a pair with a trained model (model_live) files each of the
    pair's two contracts with it, so live reads a contract's one-hot values
    exactly as the database stored them.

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
        ValueError: If the series' entry is not (category text, a tuple
            or list of tag texts).
    """
    entry = series_categories.get(series)
    if entry is None:
        return None, ()
    if not isinstance(entry, (tuple, list)) or len(entry) != 2:
        raise ValueError(f"series_categories[{series!r}] must be (category, tags), "
                         f"not {entry!r}")
    category, tags = entry
    if (not isinstance(category, str) or not isinstance(tags, (tuple, list))
            or not all(isinstance(tag, str) for tag in tags)):
        raise ValueError(f"series_categories[{series!r}] must be (category text, tag "
                         f"texts), not {entry!r}")
    return category or None, tuple(tag for tag in dict.fromkeys(tags) if tag)


def pair_paid(result_a: str, result_b: str) -> int | None:
    """
    What the pair (YES on contract A, NO on contract B) paid per pair of contracts.

    Args:
        result_a (str): How contract A settled: "yes" or "no".
        result_b (str): How contract B settled: "yes" or "no".

    Returns:
        int | None: 1 when the pair pays $1 (both settled YES, or both NO),
            0 when it pays $0 (A NO and B YES: the event happened between
            the two deadlines); None for A YES with B NO, which nested
            deadlines rule out.

    Raises:
        ValueError: If a result is not "yes" or "no".
    """
    for result in (result_a, result_b):
        if not isinstance(result, str) or result not in ("yes", "no"):
            raise ValueError(f"a contract's result must be 'yes' or 'no', not {result!r}")
    a, b = result_a == "yes", result_b == "yes"
    if a and not b:
        return None
    return 0 if (b and not a) else 1
