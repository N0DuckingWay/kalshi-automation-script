"""
File: pair_db.py
Author: Zachary Hoffman
Last edited by: Zachary Hoffman

Purpose:
    The pair database's tables and its read-only reader. The pair database is
    one SQLite file (config.PAIR_DATA_FILE, pair_data.sqlite in PROJECT_ROOT)
    of settled potential time-series pairs: one question at two deadlines,
    where the pair is YES on contract A, the one whose wording states the
    earlier deadline, and NO on contract B, the later one. A pair pays $1
    unless the event happens between the two deadlines.

    Its tables: meta (facts about the whole database, META_KEYS), contracts
    (one row per contract), pairs (one row per pair, with its outcome),
    snapshots (one row per pair per whole UTC hour both contracts were open,
    with the columns pair_features.SNAPSHOT_COLUMNS lists), onehot_columns
    (what each one-hot column stands for, in Kalshi's words) and pair_onehot
    (one row per pair: 1 or 0 for each Kalshi category and tag its contracts
    carry). Its two views: pair_hours (each hourly row with both contracts'
    titles, categories, tags and outcomes, for reading) and modelling (each
    hourly row a model may learn from, with the pair's outcome, its one-hot
    columns and no category or tag text, the impossible pairs left out).

    create_layout makes those tables and views in an empty database, and
    open_read_only opens a database for reading, refusing (PairDataError) a
    file that is not a pair database of this format. The test database
    (tests/pair_data_fixture.py) is built with create_layout, and the tests
    open it with open_read_only.

Dependencies:
    Imports config (PAIR_DATA_FILE and PAIR_DATA_FORMAT), pair_features (the
    snapshot column names, the list of columns a model may read and the
    one-hot name check) and the standard library. It never imports the
    backtester. Imported by pair_page.py (which opens a database with
    open_read_only), tests/pair_data_fixture.py and the tests.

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

    The tables' CHECK constraints refuse the self-contradicting rows that
    _layout_statements lists, including a number of the wrong kind: a numpy
    number other than a 64-bit float, handed to SQLite directly, would
    otherwise be stored as bytes.

    One-hot names are checked (pair_features.checked_onehot_names) before
    any SQL is built from them, and every name that goes into SQL here is
    also double-quoted.
"""
import os
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from . import config, pair_features


class PairDataError(Exception):
    """A pair database cannot be used: missing, damaged, or not of this format."""


# The meta table's key for the database's format, which open_read_only reads
FORMAT_KEY = "format"
# ... and for the JSON list of the columns a model may read
MODEL_INPUT_COLUMNS_KEY = "model_input_columns"
# The meta keys that count pairs the build set aside: "impossible" pairs are
# kept in the pairs table but left out of the modelling view; the pairs the
# other counts name are left out of the database
LEFT_OUT_KEYS = ("impossible", "deadline_unread", "same_day_deadlines",
                 "never_open_together", "no_candles")

# Every key of the meta table, with its plain meaning. Each value is stored
# as text, in the form its meaning gives: a name (the format), a whole number
# written out, a date or time in ISO form, or a JSON list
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
    "never_open_together": ("How many pairs were left out because there was no "
                            "whole hour, before the first of the two closes, in "
                            "which both contracts had a candle."),
    "no_candles": ("How many pairs were left out because a contract's hourly "
                   "candles could not be read."),
    "reordered_from_raw_list": (
        "How many pairs are stored in the opposite order from the backtest's raw "
        "list of pairs, which orders a pair on two events by their actual closes; "
        "this database orders every pair by its stated deadlines."),
    "grouped_records": ("How many settled contracts passed the wording test and "
                        "were grouped to look for pairs."),
    "peak_memory_mib": "The most memory the build used, in MiB (mebibytes).",
}

# What a one-hot column can stand for, and which contract it can describe
ONEHOT_KINDS = ("category", "tag")
ONEHOT_LEGS = ("a", "b")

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
    Check the one-hot columns create_layout is to make, before any SQL is built.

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


def _layout_statements(onehot_names: tuple[str, ...]) -> tuple[str, ...]:
    """
    Write the SQL that makes every table, the index and both views.

    Beyond the keys, the tables' CHECK constraints refuse these rows: a
    contract's result other than 'yes' or 'no', a resolved_yes that
    disagrees with it, or a stated deadline that is not an ISO date
    (YYYY-MM-DD); a pair of one ticker with itself, a gap of 0 days or
    fewer, a flag other than 0 or 1, an impossible flag that disagrees with
    the resolutions, or a pair_paid that does not follow from them (empty
    exactly when impossible, else 1 unless A settled NO and B YES); a
    one-hot or buyable value other than 0 or 1; a one-hot kind or leg
    outside ONEHOT_KINDS or ONEHOT_LEGS; and a number of the wrong kind
    (_number_check) in any other numeric column.

    Args:
        onehot_names (tuple[str, ...]): The one-hot column names, already
            checked by pair_features.checked_onehot_names, in table order.

    Returns:
        tuple[str, ...]: The CREATE statements, in the order they must run.
    """
    snapshot_columns = ",\n  ".join(
        f"{_quoted(name)} INTEGER NOT NULL CHECK ({_quoted(name)} IN (0, 1))"
        if name == "buyable"
        else f"{_quoted(name)} REAL {_number_check(name, kind='real', may_be_empty=True)}"
        for name in pair_features.SNAPSHOT_COLUMNS)
    # The kind of number each other numeric column holds: whole numbers that
    # must be there (pair numbers, times in Unix seconds, days, counts), the
    # contracts' times, which may be empty, and the fee multiplier, a REAL
    number = {name: _number_check(name, kind="integer", may_be_empty=False)
              for name in ("pair_id", "ts", "gap_days", "label_known_ts", "first_ts",
                           "last_ts", "hours")}
    number.update({name: _number_check(name, kind="integer", may_be_empty=True)
                   for name in ("open_ts", "close_ts", "settlement_ts")})
    number["fee_multiplier"] = _number_check("fee_multiplier", kind="real", may_be_empty=False)
    onehot_columns = "".join(
        f",\n  {_quoted(name)} INTEGER NOT NULL CHECK ({_quoted(name)} IN (0, 1))"
        for name in onehot_names)
    snapshot_select = ", ".join(f"s.{_quoted(name)}" for name in pair_features.SNAPSHOT_COLUMNS)
    pair_hours_facts = ", ".join(f"{source} AS {_quoted(alias)}"
                                 for source, alias in _PAIR_HOURS_FACTS)
    # The modelling view lists the columns a model may read in that list's
    # order: the hourly columns, ladder and gap_days, then the one-hot columns
    model_inputs = []
    for name in pair_features.model_input_columns(onehot_names):
        table = ("p" if name in pair_features.PAIR_INPUT_COLUMNS
                 else "o" if name in onehot_names else "s")
        model_inputs.append(f"{table}.{_quoted(name)}")
    outcomes = ", ".join(f"p.{_quoted(name)}" for name in _MODELLING_OUTCOMES)
    return (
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
  ladder INTEGER NOT NULL CHECK (ladder IN (0, 1)),
  gap_days INTEGER NOT NULL {number['gap_days']} CHECK (gap_days > 0),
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
        "CREATE INDEX snapshots_ts ON snapshots (ts)",
        f"""CREATE TABLE onehot_columns (
  name TEXT PRIMARY KEY,
  kind TEXT NOT NULL CHECK (kind IN {_sql_list(ONEHOT_KINDS)}),
  leg TEXT NOT NULL CHECK (leg IN {_sql_list(ONEHOT_LEGS)}),
  label TEXT NOT NULL,
  UNIQUE (kind, leg, label)
)""",
        f"CREATE TABLE pair_onehot (\n  pair_id INTEGER PRIMARY KEY{onehot_columns}\n)",
        # Every hourly row, with both contracts' words and both outcomes. The
        # contracts are joined LEFT, so a row would stay even if a contract's
        # own row were missing (its words then read empty); open_read_only
        # refuses a database with such a pair
        f"""CREATE VIEW pair_hours AS
SELECT s.pair_id, s.ts, p.ticker_a, p.ticker_b, {pair_hours_facts},
  {snapshot_select}
FROM snapshots AS s
JOIN pairs AS p ON p.pair_id = s.pair_id
LEFT JOIN contracts AS ca ON ca.ticker = p.ticker_a
LEFT JOIN contracts AS cb ON cb.ticker = p.ticker_b""",
        # The rows a model may learn from: no category or tag text (the one-hot
        # columns stand for them), and no impossible pair
        f"""CREATE VIEW modelling AS
SELECT s.pair_id, s.ts, p.ticker_a, p.ticker_b,
  {", ".join(model_inputs)},
  {outcomes}
FROM snapshots AS s
JOIN pairs AS p ON p.pair_id = s.pair_id
JOIN pair_onehot AS o ON o.pair_id = s.pair_id
WHERE p.impossible = 0""",
    )


def create_layout(conn: sqlite3.Connection, onehot: Iterable[OnehotColumn]) -> None:
    """
    Make every table, the index and both views of a pair database, and list
    the one-hot columns in onehot_columns.

    The one place the pair database's layout is defined: the test database
    (tests/pair_data_fixture.py) is built with it. It writes no meta row and
    no pair; the caller writes those, and must write one pair_onehot row for
    every pair (see the module's Notes). It runs as one transaction,
    committed at the end, so a failure leaves the database as it was.

    Args:
        conn (sqlite3.Connection): A writable connection to an empty
            database, with no transaction open.
        onehot (Iterable[OnehotColumn]): The one-hot columns, in the order
            pair_onehot and the modelling view list them; empty for none.

    Raises:
        ValueError: If a one-hot column fails the checks of _checked_onehot
            (its name, kind, leg or label), checked before any SQL runs, or a
            transaction is already open on conn.
        sqlite3.Error: If SQLite refuses a statement, for example because a
            table already exists.
    """
    columns = _checked_onehot(onehot)
    if conn.in_transaction:
        raise ValueError("create_layout needs a connection with no transaction open")
    statements = _layout_statements(tuple(column.name for column in columns))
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
    creates files beside it. The Pairs page (pair_page.build_pair_page) opens
    the database with it, and the tests (tests/test_pair_db.py) open the test
    database with it.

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
