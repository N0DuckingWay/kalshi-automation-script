"""
File: pair_features.py
Author: Zachary Hoffman
Last edited by: Zachary Hoffman

Purpose:
    The names of the pair database's columns, and what each one means in
    plain words. The pair database (pair_db.py, the file config.PAIR_DATA_FILE)
    holds settled potential time-series pairs: one question at two deadlines,
    where the pair is YES on contract A, the one whose wording states the
    earlier deadline, and NO on contract B, the later one. It has one row for
    each pair for each whole UTC hour both contracts were open.

    This module lists the columns of that hourly table (SNAPSHOT_COLUMNS),
    gives one plain meaning for every column of every table and view
    (COLUMN_MEANINGS), and says which columns a model may read
    (model_input_columns): the hourly columns, two facts about the pair and
    its one-hot columns (1 when the pair's contract carries a given Kalshi
    category or tag, 0 when not). Never an outcome, a ticker, a time or how
    long the pair lasted, since any of those could give the outcome away.

Dependencies:
    Imports config (the movement windows, PAIR_FEATURE_WINDOWS; the quote age
    limit, PAIR_FEATURE_MAX_CARRY_HOURS; and the candles' highest NO ask,
    CANDLE_NO_ASK_CEILING, which the meanings name) and the standard library.
    pair_db.py imports it for the column names, the list of columns a model
    may read and the one-hot name check; tests/pair_data_fixture.py and the
    tests import it too.

Notes:
    SNAPSHOT_COLUMNS and COLUMN_MEANINGS are built once, when the module is
    imported, from config.PAIR_FEATURE_WINDOWS: patching the windows in a
    test afterwards changes neither. A meaning says what the column holds,
    including how it is measured, which is part of what the column is; a
    change to either needs a new config.PAIR_DATA_FORMAT. One-hot column names
    are checked here (checked_onehot_names) before anything uses them,
    including before pair_db builds any SQL from them. Nothing here imports
    the backtest or the dashboards, so the live trading path may import it.
"""
import re
from collections.abc import Iterable

from . import config

# The two prices each contract has at an hour, from its latest hourly candle,
# and the NO ask the backtest reads beside them
_QUOTE_FIELDS = ("yes_ask", "yes_bid", "no_ask")

# The measures whose movement over each window is a column (a_mid_chg_1h,
# mid_spread_chg_1d, ...), in table order
_MOVEMENT_MEASURES = ("a_mid", "b_mid", "mid_spread", "ask_spread", "bid_spread")

# The two facts about a whole pair, from the pairs table, that a model may read
PAIR_INPUT_COLUMNS = ("ladder", "gap_days")

# The shape every one-hot column name takes: lower-case letters, digits and
# underscores, starting with a letter. It keeps a name safe to put in SQL
# and the same however a reader spells it
_ONEHOT_NAME = re.compile(r"[a-z][a-z0-9_]*")

# Names SQLite gives a row's own number in any table with one (pair_onehot
# has one): a column of either name would hide it, so neither is a one-hot name
_SQLITE_ROW_NUMBER_NAMES = frozenset({"rowid", "oid"})

# Seconds in an hour and in a day, to say a window's length in words
_SECONDS_PER_HOUR = 3_600
_SECONDS_PER_DAY = 86_400


def _snapshot_columns() -> tuple[str, ...]:
    """
    Build the snapshots table's column names after (pair_id, ts), in table order.

    The order is: each contract's three quotes (A's, then B's), the two
    quote ages, the three spreads and the Kelly gate's mid spread, the cost,
    fee and break-even price, the two book widths, the movements (by measure,
    then by window), the volumes (contract A's windows, then B's), the two
    open interests, the two times to deadline, and whether the pair could be
    bought. The movement and volume names end in the window suffixes of
    config.PAIR_FEATURE_WINDOWS, in that tuple's order. Called once, at import,
    for SNAPSHOT_COLUMNS.

    Returns:
        tuple[str, ...]: The column names.
    """
    suffixes = [suffix for suffix, _ in config.PAIR_FEATURE_WINDOWS]
    quotes = [f"{leg}_{field}" for leg in ("a", "b") for field in _QUOTE_FIELDS]
    movements = [f"{measure}_chg_{suffix}" for measure in _MOVEMENT_MEASURES
                 for suffix in suffixes]
    volumes = [f"{leg}_volume_{suffix}" for leg in ("a", "b") for suffix in suffixes]
    return (*quotes,
            "a_quote_age_h", "b_quote_age_h",
            "ask_spread", "bid_spread", "mid_spread", "gate_mid_spread",
            "cost", "fee", "break_even",
            "a_width", "b_width",
            *movements,
            *volumes,
            "a_open_interest", "b_open_interest",
            "a_hours_to_deadline", "b_hours_to_deadline",
            "buyable")


# The snapshots table's columns after its key (pair_id, the pair, and ts, the
# hour), in table order. Every one is a REAL, a number that may be missing,
# except buyable, a 0 or 1 that is always there
SNAPSHOT_COLUMNS: tuple[str, ...] = _snapshot_columns()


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


def _leg_meanings(leg: str) -> dict[str, str]:
    """
    Give the meanings of one contract's columns: its quotes, age, width,
    open interest, time to deadline, resolution and the views' text columns.

    Args:
        leg (str): "a" for contract A (the earlier stated deadline) or "b"
            for contract B (the later one).

    Returns:
        dict[str, str]: Column name to meaning, for that contract's columns.
    """
    name = "A" if leg == "a" else "B"
    which = "the earlier" if leg == "a" else "the later"
    who = f"contract {name} ({which} stated deadline)"
    ceiling = f"${config.CANDLE_NO_ASK_CEILING:.2f}"
    carry = config.PAIR_FEATURE_MAX_CARRY_HOURS
    return {
        f"{leg}_yes_ask": (
            f"The best YES ask of {who} at this hour, in dollars per contract "
            "(0.45 is 45 cents): the price to buy YES, from its latest hourly "
            "candle (Kalshi's hourly price record). Empty (NULL) when the "
            "contract has no quote at this hour."),
        f"{leg}_yes_bid": (
            f"The best YES bid of {who} at this hour, in dollars per contract, "
            "from the candle's own bid, so a real bid of 1 cent is kept. Empty "
            "(NULL) when nobody bids YES, or when the contract has no quote at "
            "this hour."),
        f"{leg}_no_ask": (
            f"The NO ask of {who} at this hour, in dollars per contract, exactly "
            "as the backtest reads it from the candle: 1 minus the YES bid, held "
            f"to at least 1 cent and at most {ceiling}, and {ceiling} when nobody "
            "bids YES. Empty (NULL) when the contract has no quote at this hour."),
        f"{leg}_quote_age_h": (
            f"Hours from the latest candle of {who} at or before this hour to "
            "this hour: how old its quotes are. Empty (NULL) when it has no "
            f"candle at or before this hour. A candle more than {carry} hours "
            f"({_window_words(carry * _SECONDS_PER_HOUR)}) old counts as missing: "
            "the contract then has no quote at this hour, so its quotes, its "
            "open interest and everything built from them are empty (NULL), "
            "while this column still holds the candle's age."),
        f"{leg}_width": (
            f"How wide the book of {who} is at this hour: its YES ask minus its "
            "YES bid, in dollars. Empty (NULL) when either is missing, as when "
            "nobody bids YES."),
        f"{leg}_open_interest": (
            f"How many contracts of {who} were held open at this hour, from its "
            "latest candle. Empty (NULL) when the contract has no quote at this "
            "hour or the candle does not say."),
        f"{leg}_hours_to_deadline": (
            f"Hours from this hour to the deadline the wording of {who} states. "
            "Read from the wording, never from the market's recorded close, "
            "which can give the outcome away."),
        f"{leg}_resolved_yes": f"1 when {who} settled YES, 0 when it settled NO.",
        f"{leg}_title": f"The title of {who} on Kalshi: the question it asks.",
        f"{leg}_category": (
            f"The Kalshi category of the series of {who}. Empty (NULL) when "
            "Kalshi's list of series does not list its series."),
        f"{leg}_tags": (
            f"The Kalshi tags of the series of {who}, as a JSON list of tag "
            "names; an empty list when it has none."),
    }


def _window_meanings(suffix: str, seconds: int) -> dict[str, str]:
    """
    Give the meanings of the movement and volume columns of one window.

    Args:
        suffix (str): The window's column-name suffix ("1h", "1d", ...).
        seconds (int): The window's length in seconds.

    Returns:
        dict[str, str]: Column name to meaning, for that window's columns.
    """
    words = _window_words(seconds)
    earlier = f"one {words}" if " " not in words else words
    moved = (f"over the last {words}: its value at this hour minus its value "
             f"{earlier} earlier, in dollars. Empty (NULL) when either value "
             "is missing.")
    meanings = {
        f"a_mid_chg_{suffix}": (
            "How much the mid of contract A (the earlier stated deadline), "
            f"halfway between its YES bid and YES ask, moved {moved}"),
        f"b_mid_chg_{suffix}": (
            "How much the mid of contract B (the later stated deadline), "
            f"halfway between its YES bid and YES ask, moved {moved}"),
        f"mid_spread_chg_{suffix}": f"How much mid_spread moved {moved}",
        f"ask_spread_chg_{suffix}": f"How much ask_spread moved {moved}",
        f"bid_spread_chg_{suffix}": f"How much bid_spread moved {moved}",
    }
    for leg, name in (("a", "A (the earlier stated deadline)"),
                      ("b", "B (the later stated deadline)")):
        meanings[f"{leg}_volume_{suffix}"] = (
            f"How many contracts of contract {name} traded over the last "
            f"{words}: the sum of its hourly candles' volumes in that window, "
            "up to and including this hour. 0 when it has earlier candles but "
            "none in the window; empty (NULL) when it has no candle at or before "
            "this hour, or no candle in the window says its volume.")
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
    meanings = {
        # The meta table: facts about the whole database
        "key": ("The name of one fact about the whole database, in the meta "
                "table, such as format or built_at; each fact has a plain "
                "meaning of its own."),
        "value": ("That fact's value, stored as text: a name (such as the "
                  "format, pair-data-v1), a whole number written out, a date or "
                  "time in ISO form, or a JSON list."),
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
        "open_ts": ("When the contract's market opened, in Unix seconds (UTC). "
                    "For reference only: never a model input."),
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
            "closes, which comes early when the event happens before a "
            "deadline. Never a model input, since it can give the outcome away."),
        "hours": (
            "How many hourly rows the pair has in the snapshots table. Never a "
            "model input: a pair whose event happens early closes early and "
            "has fewer."),
        # The snapshots table: one row per pair per hour
        "ts": (
            "The whole UTC hour the row describes, in Unix seconds. Every value "
            "in the row is read from candles (Kalshi's hourly price records) at "
            "or before this hour. A pair's rows run from the first hour both "
            "contracts have a candle and stop before the first of the two "
            "contracts' recorded closes."),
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
            "1 when the pair could be bought at this hour by these rules: "
            "neither contract's quote is crossed (its YES ask plus its NO ask "
            "is not below $1), gate_mid_spread is above 0, and cost plus fee is "
            "below $1. 0 otherwise, including when a contract has no quote."),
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
    (pair_db.create_layout) and into the list of columns a model may read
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
    List the columns a model may read, in order: the hourly columns, the two
    pair facts, then the one-hot columns.

    None of them can give the outcome away: the list never holds the pair's
    number or hour, a ticker, an outcome (a_resolved_yes, b_resolved_yes,
    pair_paid, impossible), a time (label_known_ts, a contract's open, close
    or settlement time) or how long the pair lasted (first_ts, last_ts,
    hours). pair_db.create_layout lists the modelling view's columns in its
    order; the tests (tests/test_pair_features.py) and the test database's
    meta table (tests/pair_data_fixture.py) use it too.

    Args:
        onehot_names (Iterable[str]): The database's one-hot column names, in
            the order they are to be listed.

    Returns:
        tuple[str, ...]: SNAPSHOT_COLUMNS, then PAIR_INPUT_COLUMNS (ladder and
            gap_days), then the one-hot names in the order given.

    Raises:
        ValueError: If a one-hot name fails checked_onehot_names.
    """
    return SNAPSHOT_COLUMNS + PAIR_INPUT_COLUMNS + checked_onehot_names(onehot_names)
