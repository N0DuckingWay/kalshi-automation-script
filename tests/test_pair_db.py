"""
File: test_pair_db.py
Author: Zachary Hoffman
Last edited by: Zachary Hoffman

Purpose:
    Tests for pair_db.py, the pair database's tables and its read-only
    reader, on the test database (tests/pair_data_fixture.py): the reader
    opens it, every table and both views read back what was written, and
    the connection refuses every change to the file and every attempt to
    attach a second database; the reader refuses a missing file, a folder, a
    file with a journal or write-ahead log beside it, a file in
    write-ahead-log mode (creating nothing beside either), a file that is
    not a SQLite database, a damaged one (with its own message), one with
    no meta table, no format row or another format, one with a pair that
    has no one-hot row, and one with a pair that disagrees with its
    contracts' rows, each time naming the file and closing the connection,
    and it never creates a file; a path holding spaces, "#", "?" and "%"
    opens the file it names. The modelling view leaves out the impossible
    pair and holds no category or tag text; pair_hours carries both
    outcomes and what the pair paid; every one-hot column maps back to
    Kalshi's words; the meta table's list of model inputs is
    pair_features' and holds nothing that could give the outcome away;
    pair_features.COLUMN_MEANINGS gives one meaning for
    every column SQLite reports and none for a column that does not exist;
    the tables' checks refuse an inconsistent row, including a number of the
    wrong kind; create_layout refuses a bad one-hot column before any SQL
    runs; and class-scoped fixtures, which set up before any per-test
    fixture, see conftest's session folder, never the checkout's file.

Dependencies:
    Imports kalshi_betting.config, pair_db and pair_features, and
    tests/pair_data_fixture.py (the test database's contents). The
    pair_data_db fixture (tests/conftest.py) writes the test database at
    config.PAIR_DATA_FILE, which conftest's autouse guard points at each
    test's tmp_path.

Notes:
    A test that changes a database works on its own copy, written with
    pair_data_fixture.write_pair_data_fixture into tmp_path, through an
    ordinary writable connection; the reader under test is always
    pair_db.open_read_only.
"""
import ast
import inspect
import json
import os
import re
import sqlite3
from pathlib import Path

import pytest

from kalshi_betting import config, pair_db, pair_features

from . import pair_data_fixture as fx
from .test_pair_features import NEVER_MODEL_INPUTS

_TABLES = ("meta", "contracts", "pairs", "snapshots", "onehot_columns", "pair_onehot")
_VIEWS = ("pair_hours", "modelling")


def _rows(conn: sqlite3.Connection, sql: str, *args) -> list[dict]:
    """
    Run a query and return its rows as dicts.

    Args:
        conn (sqlite3.Connection): The connection.
        sql (str): The query.
        *args: Its parameters.

    Returns:
        list[dict]: One dict per row, column name to value.
    """
    cursor = conn.execute(sql, args)
    names = [d[0] for d in cursor.description]
    return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]


def _columns(conn: sqlite3.Connection, table: str) -> list[str]:
    """
    List a table's or view's columns, as SQLite reports them.

    Args:
        conn (sqlite3.Connection): The connection.
        table (str): The table or view.

    Returns:
        list[str]: Its column names, in order.
    """
    return [row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')]


def _onehot_names(conn: sqlite3.Connection) -> list[str]:
    """
    List the database's one-hot column names, in onehot_columns' order of insertion.

    Args:
        conn (sqlite3.Connection): The connection.

    Returns:
        list[str]: The names.
    """
    return [row[0] for row in conn.execute("SELECT name FROM onehot_columns ORDER BY rowid")]


@pytest.fixture
def db(pair_data_db):
    """
    Open the test database read-only for one test, and close it afterwards.

    Args:
        pair_data_db (Path): The test database, written at config.PAIR_DATA_FILE.

    Yields:
        sqlite3.Connection: The read-only connection.
    """
    conn = pair_db.open_read_only()
    yield conn
    conn.close()


def _copy(tmp_path: Path, name: str = "copy.sqlite") -> Path:
    """
    Write a fresh copy of the test database, for a test that changes it.

    Args:
        tmp_path (Path): The test's folder.
        name (str): The file name.

    Returns:
        Path: The copy.
    """
    return fx.write_pair_data_fixture(tmp_path / name)


def _change(path: Path, *statements: str) -> None:
    """
    Run statements on a database through an ordinary writable connection.

    Args:
        path (Path): The database.
        *statements (str): The SQL to run, in order.
    """
    conn = sqlite3.connect(path)
    try:
        with conn:
            for statement in statements:
                conn.execute(statement)
    finally:
        conn.close()


class TestReader:
    """open_read_only on the test database: it opens, reads and refuses writes."""

    def test_it_opens_the_file_config_names_when_called(self, pair_data_db, tmp_path,
                                                        monkeypatch):
        assert pair_data_db == config.PAIR_DATA_FILE
        conn = pair_db.open_read_only()
        try:
            assert conn.execute("SELECT value FROM meta WHERE key = 'format'").fetchone() == (
                config.PAIR_DATA_FORMAT,)
        finally:
            conn.close()
        # Read when called: pointing config elsewhere opens the other file
        other = _copy(tmp_path)
        _change(other, "DELETE FROM snapshots WHERE pair_id = 2")
        monkeypatch.setattr(config, "PAIR_DATA_FILE", other)
        conn = pair_db.open_read_only()
        try:
            assert conn.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0] == 52 - 31
        finally:
            conn.close()

    def test_every_table_and_view_reads_back(self, db):
        counts = {name: db.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
                  for name in (*_TABLES, *_VIEWS)}
        rows = sum(len(fx.snapshot_rows(a, b)) for a, b in fx.PAIRS)
        assert rows == 7 + 31 + 8 + 6
        assert counts == {
            "meta": len(pair_db.META_KEYS), "contracts": 8, "pairs": 4, "snapshots": rows,
            "onehot_columns": len(fx.onehot_columns()), "pair_onehot": 4,
            # Every hourly row, and every one but the impossible pair's six
            "pair_hours": rows, "modelling": rows - 6}
        kinds = dict(db.execute("SELECT name, type FROM sqlite_master WHERE name NOT LIKE "
                                "'sqlite_%'").fetchall())
        assert kinds == {**dict.fromkeys(_TABLES, "table"), **dict.fromkeys(_VIEWS, "view"),
                         "snapshots_ts": "index"}

    def test_the_contracts_and_pairs_are_the_ones_written(self, db):
        contracts = {row["ticker"]: row for row in _rows(db, "SELECT * FROM contracts")}
        for contract in fx.CONTRACTS:
            row = contracts[contract.ticker]
            assert row["stated_deadline"] == contract.stated_deadline.isoformat()
            assert json.loads(row["tags"]) == list(contract.tags)
            assert row["category"] == contract.category
            assert (row["result"], row["resolved_yes"]) == (
                contract.result, int(contract.result == "yes"))
            assert row["fee_multiplier"] == 1.0
        pairs = _rows(db, "SELECT * FROM pairs ORDER BY pair_id")
        assert [(p["ticker_a"], p["ticker_b"]) for p in pairs] == [
            (a.ticker, b.ticker) for a, b in fx.PAIRS]
        # Two ladders (rungs of one event) and two pairs on two events
        assert [p["ladder"] for p in pairs] == [1, 0, 1, 0]
        assert [p["gap_days"] for p in pairs] == [14, 14, 14, 14]
        # Paid $1 with both YES, $1 with both NO, $0 (A NO, B YES), impossible
        assert [(p["a_resolved_yes"], p["b_resolved_yes"], p["pair_paid"], p["impossible"])
                for p in pairs] == [(1, 1, 1, 0), (0, 0, 1, 0), (0, 1, 0, 0), (1, 0, None, 1)]
        # A pair's category is contract A's
        assert [p["category"] for p in pairs] == [a.category for a, _ in fx.PAIRS]
        for pair, (a, b) in zip(pairs, fx.PAIRS, strict=True):
            hours = db.execute("SELECT MIN(ts), MAX(ts), COUNT(*) FROM snapshots "
                               "WHERE pair_id = ?", (pair["pair_id"],)).fetchone()
            assert (pair["first_ts"], pair["last_ts"], pair["hours"]) == hours
            assert pair["label_known_ts"] == max(a.settlement_ts, b.settlement_ts)
            # The rows stop before the first of the two recorded closes
            assert pair["last_ts"] < min(a.close_ts, b.close_ts)

    def test_the_connection_refuses_every_write(self, db, pair_data_db):
        before = pair_data_db.read_bytes()
        for statement in ("INSERT INTO meta VALUES ('x', 'y')",
                          "UPDATE pairs SET pair_paid = 0",
                          "DELETE FROM snapshots",
                          "CREATE TABLE extra (x)",
                          "DROP VIEW modelling"):
            with pytest.raises(sqlite3.OperationalError, match="readonly"):
                db.execute(statement)
        assert pair_data_db.read_bytes() == before

    def test_the_connection_cannot_attach_another_database(self, db, tmp_path):
        # An attached database would be writable through the same connection
        other = tmp_path / "other.sqlite"
        with pytest.raises(sqlite3.OperationalError, match="attached"):
            db.execute("ATTACH DATABASE ? AS other", (str(other),))
        assert not other.exists()


class TestRefusals:
    """open_read_only refuses anything that is not a pair database of this format."""

    def test_a_missing_file_is_refused_and_never_made(self, tmp_path):
        missing = tmp_path / "no folder" / "pair_data.sqlite"
        with pytest.raises(pair_db.PairDataError, match="no pair database at") as raised:
            pair_db.open_read_only(missing)
        assert str(missing) in str(raised.value)
        assert not missing.exists() and not missing.parent.exists()
        # ... and so is the default file, which the per-test guard points at
        # an empty tmp_path
        with pytest.raises(pair_db.PairDataError):
            pair_db.open_read_only()
        assert not config.PAIR_DATA_FILE.exists()

    def test_a_folder_is_refused(self, tmp_path):
        folder = tmp_path / "pair_data.sqlite"
        folder.mkdir()
        with pytest.raises(pair_db.PairDataError, match="not a regular file"):
            pair_db.open_read_only(folder)

    def test_a_file_that_is_not_a_database_is_refused(self, tmp_path):
        junk = tmp_path / "junk.sqlite"
        junk.write_bytes(b"this is not a SQLite database, only some text " * 40)
        with pytest.raises(pair_db.PairDataError, match="not a SQLite database") as raised:
            pair_db.open_read_only(junk)
        assert str(junk) in str(raised.value)

    def test_a_damaged_database_is_refused_as_unreadable(self, tmp_path):
        # Byte 100 opens the first page's table of contents; 0xFF there is no
        # page kind SQLite knows, so the file is a SQLite database it cannot read
        path = _copy(tmp_path)
        damaged = bytearray(path.read_bytes())
        damaged[100] = 0xFF
        path.write_bytes(bytes(damaged))
        with pytest.raises(pair_db.PairDataError,
                           match="cannot read the pair database") as raised:
            pair_db.open_read_only(path)
        assert "not a SQLite database" not in str(raised.value)
        assert str(path) in str(raised.value)

    @pytest.mark.parametrize("suffix", ["-journal", "-wal"])
    def test_a_journal_or_log_left_beside_it_is_refused(self, tmp_path, suffix):
        # SQLite may treat such a file as part of the database, even one an
        # earlier database at the same path left behind
        path = _copy(tmp_path)
        side = path.with_name(path.name + suffix)
        side.write_bytes(b"left by an earlier write")
        with pytest.raises(pair_db.PairDataError, match=re.escape(side.name)) as raised:
            pair_db.open_read_only(path)
        assert str(path) in str(raised.value)
        assert sorted(p.name for p in tmp_path.iterdir()) == sorted([path.name, side.name])

    def test_a_database_in_write_ahead_log_mode_is_refused(self, tmp_path):
        path = _copy(tmp_path)
        conn = sqlite3.connect(path)
        try:
            assert conn.execute("PRAGMA journal_mode = WAL").fetchone() == ("wal",)
        finally:
            conn.close()
        # Closing the last connection takes the log files away; the file
        # stays in write-ahead-log mode
        assert sorted(p.name for p in tmp_path.iterdir()) == [path.name]
        with pytest.raises(pair_db.PairDataError, match="write-ahead-log mode") as raised:
            pair_db.open_read_only(path)
        assert str(path) in str(raised.value)
        # Refused before SQLite opened it, so no log file was made beside it
        assert sorted(p.name for p in tmp_path.iterdir()) == [path.name]

    def test_a_database_with_no_meta_table_is_refused(self, tmp_path):
        # An empty file is an empty SQLite database: no meta table
        empty = tmp_path / "empty.sqlite"
        empty.write_bytes(b"")
        with pytest.raises(pair_db.PairDataError, match="no meta table"):
            pair_db.open_read_only(empty)
        other = tmp_path / "other.sqlite"
        _change(other, "CREATE TABLE something (x)")
        with pytest.raises(pair_db.PairDataError, match="no meta table"):
            pair_db.open_read_only(other)

    def test_a_meta_table_with_no_format_row_is_refused(self, tmp_path):
        path = _copy(tmp_path)
        _change(path, "DELETE FROM meta WHERE key = 'format'")
        with pytest.raises(pair_db.PairDataError, match="no format row"):
            pair_db.open_read_only(path)

    @pytest.mark.parametrize("stored", ["pair-data-v0", "pair-data-v2", "", "PAIR-DATA-V1"])
    def test_another_format_is_refused(self, tmp_path, stored):
        path = _copy(tmp_path)
        _change(path, f"UPDATE meta SET value = '{stored}' WHERE key = 'format'")
        with pytest.raises(pair_db.PairDataError, match="format") as raised:
            pair_db.open_read_only(path)
        assert str(path) in str(raised.value)
        assert repr(stored) in str(raised.value)

    def test_a_pair_with_no_one_hot_row_is_refused(self, tmp_path):
        path = _copy(tmp_path)
        _change(path, "DELETE FROM pair_onehot WHERE pair_id = 2")
        # The modelling view would leave that pair out without a word ...
        conn = sqlite3.connect(path)
        try:
            assert conn.execute("SELECT COUNT(*) FROM modelling WHERE pair_id = 2").fetchone() == (
                0,)
        finally:
            conn.close()
        # ... so the reader refuses the database
        with pytest.raises(pair_db.PairDataError, match="1 pair"):
            pair_db.open_read_only(path)

    @pytest.mark.parametrize("statement", [
        # A contract's row missing
        "DELETE FROM contracts WHERE ticker = 'KXBTCREACH-25-MAR28'",
        # Resolutions that pass the pairs table's own checks but differ from
        # the contracts' (pair 1's contracts both settled YES)
        "UPDATE pairs SET a_resolved_yes = 0, b_resolved_yes = 0 WHERE pair_id = 1",
        # The later deadline stored as contract A
        "UPDATE pairs SET ticker_a = ticker_b, ticker_b = ticker_a WHERE pair_id = 1",
        # A gap that is not the 14 days between the stated deadlines
        "UPDATE pairs SET gap_days = 13 WHERE pair_id = 1",
        # A ladder flag for two rungs of one event set to 0, and set to 1 for
        # two events
        "UPDATE pairs SET ladder = 0 WHERE pair_id = 1",
        "UPDATE pairs SET ladder = 1 WHERE pair_id = 2",
        # A category that is not contract A's
        "UPDATE pairs SET category = 'Sports' WHERE pair_id = 1",
    ])
    def test_a_pair_that_disagrees_with_its_contracts_is_refused(self, tmp_path, statement):
        path = _copy(tmp_path)
        _change(path, statement)
        with pytest.raises(pair_db.PairDataError,
                           match="do not agree with their contracts") as raised:
            pair_db.open_read_only(path)
        assert str(path) in str(raised.value)

    def test_the_connection_is_closed_after_a_refusal(self, tmp_path, monkeypatch):
        opened = []
        real_connect = sqlite3.connect

        def recording_connect(*args, **kwargs):
            """
            Open a connection as sqlite3.connect does, and keep it.

            Args:
                *args: sqlite3.connect's arguments.
                **kwargs: Its keyword arguments.

            Returns:
                sqlite3.Connection: The connection.
            """
            conn = real_connect(*args, **kwargs)
            opened.append(conn)
            return conn

        path = _copy(tmp_path)
        _change(path, "UPDATE meta SET value = 'pair-data-v0' WHERE key = 'format'")
        monkeypatch.setattr(pair_db.sqlite3, "connect", recording_connect)
        with pytest.raises(pair_db.PairDataError):
            pair_db.open_read_only(path)
        [conn] = opened
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            conn.execute("SELECT 1")

    def test_a_path_with_spaces_hashes_question_marks_and_percents(self, tmp_path):
        # Each character would cut or change a file URI if it were not encoded
        folder = tmp_path / "my pairs #1? 100%"
        folder.mkdir()
        path = fx.write_pair_data_fixture(folder / "pair data #2?.sqlite")
        conn = pair_db.open_read_only(path)
        try:
            assert conn.execute("SELECT COUNT(*) FROM pairs").fetchone()[0] == 4
        finally:
            conn.close()
        assert sorted(p.name for p in folder.iterdir()) == ["pair data #2?.sqlite"]
        # A string path is read the same way
        conn = pair_db.open_read_only(str(path))
        conn.close()


class TestViews:
    """pair_hours for reading, modelling for a model."""

    def test_modelling_leaves_out_the_impossible_pair(self, db):
        impossible = [row[0] for row in db.execute(
            "SELECT pair_id FROM pairs WHERE impossible = 1")]
        assert impossible == [4]
        in_modelling = {row[0] for row in db.execute("SELECT DISTINCT pair_id FROM modelling")}
        assert in_modelling == {1, 2, 3}
        assert db.execute("SELECT COUNT(*) FROM modelling WHERE pair_paid IS NULL").fetchone() == (
            0,)

    def test_modelling_s_columns_and_no_category_or_tag_text(self, db):
        names = _onehot_names(db)
        assert tuple(_columns(db, "modelling")) == (
            ("pair_id", "ts", "ticker_a", "ticker_b")
            + pair_features.model_input_columns(names)
            + ("pair_paid", "a_resolved_yes", "b_resolved_yes", "label_known_ts"))
        for text in ("category", "tags", "a_category", "b_category", "a_tags", "b_tags",
                     "title", "a_title", "b_title", "label", "kind"):
            assert text not in _columns(db, "modelling"), text
        # The tickers are its only text: every other value is a number or empty
        for row in _rows(db, "SELECT * FROM modelling"):
            text = {name for name, value in row.items() if isinstance(value, str)}
            assert text == {"ticker_a", "ticker_b"}

    def test_modelling_rows_match_the_hourly_rows(self, db):
        for pair_id, (a, b) in enumerate(fx.PAIRS[:3], start=1):
            got = _rows(db, "SELECT * FROM modelling WHERE pair_id = ? ORDER BY ts", pair_id)
            want = fx.snapshot_rows(a, b)
            assert [row["ts"] for row in got] == [row["ts"] for row in want]
            for row, expected in zip(got, want, strict=True):
                for name in pair_features.SNAPSHOT_COLUMNS:
                    assert row[name] == expected[name], (pair_id, row["ts"], name)
                assert row["ladder"] == int(a.event_ticker == b.event_ticker)

    def test_pair_hours_carries_both_outcomes_and_what_the_pair_paid(self, db):
        rows = _rows(db, "SELECT DISTINCT pair_id, ticker_a, ticker_b, a_title, b_title, "
                         "a_category, b_category, a_tags, b_tags, a_resolved_yes, "
                         "b_resolved_yes, pair_paid FROM pair_hours ORDER BY pair_id")
        assert [(r["a_resolved_yes"], r["b_resolved_yes"], r["pair_paid"]) for r in rows] == [
            (1, 1, 1), (0, 0, 1), (0, 1, 0), (1, 0, None)]
        for row, (a, b) in zip(rows, fx.PAIRS, strict=True):
            assert (row["ticker_a"], row["ticker_b"]) == (a.ticker, b.ticker)
            assert (row["a_title"], row["b_title"]) == (a.title, b.title)
            assert (row["a_category"], row["b_category"]) == (a.category, b.category)
            assert (json.loads(row["a_tags"]), json.loads(row["b_tags"])) == (
                list(a.tags), list(b.tags))
        # Pair 2's contract B is on no listed series: no category, no tags
        assert (rows[1]["b_category"], rows[1]["b_tags"]) == (None, "[]")
        # Its columns: the keys, the pair's words and outcomes, then every hourly column
        assert tuple(_columns(db, "pair_hours")) == (
            "pair_id", "ts", "ticker_a", "ticker_b", "a_title", "b_title", "a_category",
            "a_tags", "b_category", "b_tags", "a_resolved_yes", "b_resolved_yes",
            "pair_paid", *pair_features.SNAPSHOT_COLUMNS)


class TestOneHot:
    """Every one-hot column maps back to Kalshi's words, and every pair has its row."""

    def test_every_column_maps_back_to_kalshi_s_words(self, db):
        listed = _rows(db, "SELECT name, kind, leg, label FROM onehot_columns ORDER BY rowid")
        assert [row["name"] for row in listed] == _columns(db, "pair_onehot")[1:]
        assert {(r["leg"], r["kind"], r["label"]) for r in listed} == {
            ("a", "category", "Crypto"), ("a", "category", "Politics"),
            ("a", "category", "Science and Technology"), ("a", "tag", "BTC"),
            ("a", "tag", "Congress"), ("a", "tag", "ETH"), ("a", "tag", "Space"),
            ("a", "tag", "SpaceX"), ("b", "category", "Crypto"),
            ("b", "category", "Science and Technology"), ("b", "tag", "BTC"),
            ("b", "tag", "ETH"), ("b", "tag", "Space"), ("b", "tag", "SpaceX")}
        by_name = {row["name"]: row for row in listed}
        for row in _rows(db, "SELECT * FROM pair_onehot ORDER BY pair_id"):
            a, b = fx.PAIRS[row.pop("pair_id") - 1]
            for name, value in row.items():
                column = by_name[name]
                contract = a if column["leg"] == "a" else b
                carried = ({contract.category} if column["kind"] == "category"
                           else set(contract.tags))
                assert value == int(column["label"] in carried), name

    def test_every_pair_has_its_one_hot_row(self, db):
        assert [row[0] for row in db.execute("SELECT pair_id FROM pair_onehot ORDER BY 1")] == [
            row[0] for row in db.execute("SELECT pair_id FROM pairs ORDER BY 1")]


class TestMeta:
    """The meta table: every key, the format and the list of model inputs."""

    def test_every_key_is_there(self, db):
        meta = dict(db.execute("SELECT key, value FROM meta").fetchall())
        assert set(meta) == set(pair_db.META_KEYS)
        assert meta["format"] == config.PAIR_DATA_FORMAT
        assert meta["start_date"] == config.PAIR_DATA_START_DATE.isoformat()
        # The impossible count is the impossible pairs kept in the pairs table
        assert int(meta["impossible"]) == db.execute(
            "SELECT COUNT(*) FROM pairs WHERE impossible = 1").fetchone()[0] == 1
        for key in pair_db.LEFT_OUT_KEYS:
            assert int(meta[key]) >= 0

    def test_the_model_inputs_are_pair_features_list(self, db):
        meta = dict(db.execute("SELECT key, value FROM meta").fetchall())
        listed = json.loads(meta[pair_db.MODEL_INPUT_COLUMNS_KEY])
        assert listed == list(pair_features.model_input_columns(_onehot_names(db)))
        assert not NEVER_MODEL_INPUTS & set(listed)
        # ... and every one is a column of the modelling view
        assert set(listed) <= set(_columns(db, "modelling"))

    def test_every_key_has_a_plain_meaning(self):
        for key, meaning in pair_db.META_KEYS.items():
            assert meaning[0].isupper() and meaning.endswith("."), key
        assert set(pair_db.LEFT_OUT_KEYS) <= set(pair_db.META_KEYS)


class TestColumnMeanings:
    """pair_features.COLUMN_MEANINGS against the columns SQLite reports."""

    def test_one_meaning_for_every_column_and_none_for_another(self, db):
        onehot = set(_onehot_names(db))
        found = set()
        for name in (*_TABLES, *_VIEWS):
            found |= set(_columns(db, name)) - onehot
        assert found == set(pair_features.COLUMN_MEANINGS)
        # And the one-hot columns are exactly those onehot_columns lists
        assert set(_columns(db, "pair_onehot")) - {"pair_id"} == onehot


class TestLayout:
    """The tables' keys, types and checks, and create_layout's own refusals."""

    def test_keys_types_and_the_index(self, db):
        schema = dict(db.execute("SELECT name, sql FROM sqlite_master").fetchall())
        assert schema["contracts"].endswith("WITHOUT ROWID")
        assert schema["snapshots"].endswith("WITHOUT ROWID")
        info = {row[1]: row for row in db.execute('PRAGMA table_info("snapshots")')}
        # (pair_id, ts) is the primary key, in that order
        assert (info["pair_id"][5], info["ts"][5]) == (1, 2)
        for name in pair_features.SNAPSHOT_COLUMNS:
            expected = ("INTEGER", 1) if name == "buyable" else ("REAL", 0)
            assert (info[name][2], info[name][3]) == expected, name
        assert [row[2] for row in db.execute("PRAGMA index_info(snapshots_ts)")] == ["ts"]
        onehot = {row[1]: row for row in db.execute('PRAGMA table_info("pair_onehot")')}
        assert onehot.pop("pair_id")[5] == 1
        assert {(row[2], row[3]) for row in onehot.values()} == {("INTEGER", 1)}

    @pytest.mark.parametrize("statement", [
        # The same two tickers twice
        "INSERT INTO pairs SELECT 99, ticker_a, ticker_b, group_key, ladder, gap_days, "
        "category, a_resolved_yes, b_resolved_yes, pair_paid, impossible, label_known_ts, "
        "first_ts, last_ts, hours FROM pairs WHERE pair_id = 1",
        # A result other than yes or no, and a resolution that disagrees with it
        "UPDATE contracts SET result = 'void' WHERE ticker = 'KXBTCREACH-25-MAR14'",
        "UPDATE contracts SET resolved_yes = 0 WHERE ticker = 'KXBTCREACH-25-MAR14'",
        # An impossible flag that disagrees with the resolutions, and a payout
        # on the impossible pair
        "UPDATE pairs SET impossible = 1 WHERE pair_id = 1",
        "UPDATE pairs SET pair_paid = 1 WHERE pair_id = 4",
        # A payout that does not follow from the resolutions: the $0 pair (A
        # NO, B YES) marked paid, and a pair both of whose contracts settled
        # YES marked unpaid
        "UPDATE pairs SET pair_paid = 1 WHERE pair_id = 3",
        "UPDATE pairs SET pair_paid = 0 WHERE pair_id = 1",
        # A gap of no days or fewer, and one ticker paired with itself
        "UPDATE pairs SET gap_days = 0 WHERE pair_id = 1",
        "UPDATE pairs SET gap_days = -14 WHERE pair_id = 1",
        "UPDATE pairs SET ticker_b = ticker_a WHERE pair_id = 1",
        # A stated deadline that is not an ISO date
        "UPDATE contracts SET stated_deadline = '2025-3-14' "
        "WHERE ticker = 'KXBTCREACH-25-MAR14'",
        "UPDATE contracts SET stated_deadline = 'Mar 14' WHERE ticker = 'KXBTCREACH-25-MAR14'",
        # Numbers of the wrong kind: bytes (what a numpy number other than a
        # 64-bit float becomes when handed to SQLite directly) or text in an
        # hourly price, an hour, a pair number, a count, a time or the fee
        # multiplier, and a fraction where a whole number belongs
        "UPDATE snapshots SET a_yes_ask = x'00' WHERE pair_id = 1",
        "UPDATE snapshots SET a_yes_ask = 'cheap' WHERE pair_id = 1",
        "UPDATE snapshots SET ts = x'00' WHERE pair_id = 1",
        "UPDATE snapshots SET pair_id = x'01' WHERE pair_id = 1",
        "UPDATE pairs SET hours = 7.5 WHERE pair_id = 1",
        "UPDATE pairs SET label_known_ts = x'00' WHERE pair_id = 1",
        "UPDATE contracts SET close_ts = 'soon' WHERE ticker = 'KXBTCREACH-25-MAR14'",
        "UPDATE contracts SET fee_multiplier = x'00' "
        "WHERE ticker = 'KXBTCREACH-25-MAR14'",
        # A one-hot value other than 0 or 1, and a missing one
        "UPDATE pair_onehot SET a_cat_crypto = 2 WHERE pair_id = 1",
        "UPDATE pair_onehot SET a_cat_crypto = NULL WHERE pair_id = 1",
        # A buyable flag other than 0 or 1
        "UPDATE snapshots SET buyable = 3 WHERE pair_id = 1",
    ])
    def test_the_checks_refuse_an_inconsistent_row(self, tmp_path, statement):
        path = _copy(tmp_path)
        with pytest.raises(sqlite3.IntegrityError):
            _change(path, statement)

    @pytest.mark.parametrize("name", [
        "A_cat_x", "a cat", 'a_cat_"x', "a_cat_x;drop table pairs", "", "pair_id", "ts",
        "ladder", "rowid"])
    def test_a_bad_one_hot_name_is_refused_before_any_sql(self, tmp_path, name):
        path = tmp_path / "new.sqlite"
        conn = sqlite3.connect(path)
        try:
            with pytest.raises(ValueError):
                pair_db.create_layout(conn, [pair_db.OnehotColumn("a_cat_crypto", "category",
                                                                  "a", "Crypto"),
                                             pair_db.OnehotColumn(name, "tag", "a", "X")])
            assert conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone() == (0,)
        finally:
            conn.close()

    @pytest.mark.parametrize("columns", [
        # A repeated name, kind or leg outside its list, an empty label, the
        # same category twice under two names, and not an OnehotColumn
        [("a_cat_x", "category", "a", "X"), ("a_cat_x", "tag", "a", "Y")],
        [("a_cat_x", "sport", "a", "X")],
        [("a_cat_x", "category", "c", "X")],
        [("a_cat_x", "category", "a", "")],
        [("a_cat_x", "category", "a", "X"), ("a_cat_x2", "category", "a", "X")],
        None,
    ])
    def test_a_bad_one_hot_column_is_refused_before_any_sql(self, tmp_path, columns):
        onehot = (["a_cat_x"] if columns is None
                  else [pair_db.OnehotColumn(*column) for column in columns])
        conn = sqlite3.connect(tmp_path / "new.sqlite")
        try:
            with pytest.raises(ValueError):
                pair_db.create_layout(conn, onehot)
            assert conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone() == (0,)
        finally:
            conn.close()

    def test_no_one_hot_columns(self, tmp_path):
        conn = sqlite3.connect(tmp_path / "plain.sqlite")
        try:
            pair_db.create_layout(conn, [])
            assert _columns(conn, "pair_onehot") == ["pair_id"]
            assert tuple(_columns(conn, "modelling")) == (
                ("pair_id", "ts", "ticker_a", "ticker_b")
                + pair_features.model_input_columns(())
                + ("pair_paid", "a_resolved_yes", "b_resolved_yes", "label_known_ts"))
        finally:
            conn.close()

    def test_a_failure_leaves_the_database_as_it_was(self, tmp_path):
        # A meta table already there: the layout's first statement fails, and
        # nothing else it would have made is left behind
        conn = sqlite3.connect(tmp_path / "half.sqlite")
        try:
            conn.execute("CREATE TABLE meta (key TEXT)")
            with pytest.raises(sqlite3.OperationalError, match="already exists"):
                pair_db.create_layout(conn, [])
            assert [row[0] for row in conn.execute("SELECT name FROM sqlite_master")] == [
                "meta"]
            # A transaction already open is refused, not committed under the caller
            conn.execute("INSERT INTO meta VALUES ('x')")
            assert conn.in_transaction
            with pytest.raises(ValueError, match="transaction"):
                pair_db.create_layout(conn, [])
            conn.rollback()
        finally:
            conn.close()


class TestFixtureValues:
    """
    The test database's hourly rows agree with one another, so a page or
    model built on it reads consistent figures.
    """

    def test_the_derived_columns_follow_from_the_quotes(self, db):
        fees = dict(db.execute("SELECT ticker, fee_multiplier FROM contracts").fetchall())
        for row in _rows(db, "SELECT * FROM pair_hours"):
            if row["a_yes_ask"] is None or row["b_yes_ask"] is None:
                continue
            assert row["ask_spread"] == pytest.approx(row["b_yes_ask"] - row["a_yes_ask"])
            assert row["cost"] == pytest.approx(row["a_yes_ask"] + row["b_no_ask"])
            assert row["fee"] == pytest.approx(config.fee_per_pair_approx(
                row["a_yes_ask"], row["b_no_ask"], multiplier_a=fees[row["ticker_a"]],
                multiplier_b=fees[row["ticker_b"]]))
            assert row["break_even"] == pytest.approx(row["cost"] + row["fee"])
            assert row["gate_mid_spread"] == pytest.approx(config.time_series_mid_spread(
                row["a_yes_ask"], row["a_no_ask"], row["b_yes_ask"], row["b_no_ask"]))
            if row["a_yes_bid"] is None or row["b_yes_bid"] is None:
                assert row["mid_spread"] is None and row["bid_spread"] is None
            else:
                assert row["bid_spread"] == pytest.approx(row["b_yes_bid"] - row["a_yes_bid"])
                assert row["mid_spread"] == pytest.approx(
                    (row["b_yes_ask"] + row["b_yes_bid"]) / 2
                    - (row["a_yes_ask"] + row["a_yes_bid"]) / 2)
            for leg in ("a", "b"):
                if row[f"{leg}_yes_bid"] is not None:
                    assert row[f"{leg}_width"] == pytest.approx(
                        row[f"{leg}_yes_ask"] - row[f"{leg}_yes_bid"])
                    assert row[f"{leg}_no_ask"] == pytest.approx(1 - row[f"{leg}_yes_bid"])

    def test_a_row_where_contract_a_has_no_bid(self, db):
        rows = _rows(db, "SELECT * FROM pair_hours WHERE a_yes_bid IS NULL "
                         "AND a_yes_ask IS NOT NULL")
        assert len(rows) == 6 and {row["pair_id"] for row in rows} == {2}
        for row in rows:
            assert row["a_no_ask"] == config.CANDLE_NO_ASK_CEILING
            assert row["mid_spread"] is None and row["a_width"] is None
            assert row["gate_mid_spread"] == pytest.approx(config.time_series_mid_spread(
                row["a_yes_ask"], config.CANDLE_NO_ASK_CEILING, row["b_yes_ask"],
                row["b_no_ask"]))

    def test_a_quote_past_the_age_limit_counts_as_missing(self, db):
        rows = _rows(db, "SELECT * FROM snapshots WHERE pair_id = 4 ORDER BY ts")
        # The age is there in every row, past the limit too
        assert [row["b_quote_age_h"] for row in rows] == [
            164, 165, 166, 167, config.PAIR_FEATURE_MAX_CARRY_HOURS,
            config.PAIR_FEATURE_MAX_CARRY_HOURS + 1]
        # Up to the limit the quote is read; past it, B's quotes, its open
        # interest and everything built from them are empty
        assert all(row["b_yes_ask"] is not None for row in rows[:-1])
        last = rows[-1]
        for name in ("b_yes_ask", "b_yes_bid", "b_no_ask", "b_open_interest", "b_width",
                     "ask_spread", "bid_spread", "mid_spread", "gate_mid_spread", "cost",
                     "fee", "break_even"):
            assert last[name] is None, name
        assert last["buyable"] == 0 and last["a_yes_ask"] is not None

    def test_some_rows_are_buyable_and_some_are_not(self, db):
        assert {row[0] for row in db.execute("SELECT DISTINCT buyable FROM snapshots")} == {0, 1}

    def test_the_movement_and_volume_columns_hold_values(self, db):
        # Each column holds a value in some row, but the spread movements over
        # a week and a month, which need a pair older than the test's pairs
        for name in pair_features.SNAPSHOT_COLUMNS:
            filled = db.execute(f'SELECT COUNT("{name}") FROM snapshots').fetchone()[0]
            if name.endswith(("spread_chg_1w", "spread_chg_1m")):
                assert filled == 0, name
            else:
                assert filled > 0, name


class TestImports:
    """pair_db imports config, pair_features and the standard library only, never the backtester."""

    def test_its_package_imports(self):
        tree = ast.parse(inspect.getsource(pair_db))
        package = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level:
                package |= {alias.name for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and (node.module or "").startswith(
                    "kalshi_betting"):
                package.add(node.module)
            elif isinstance(node, ast.Import):
                package |= {alias.name for alias in node.names
                            if alias.name.startswith("kalshi_betting")}
        assert package == {"config", "pair_features"}

    def test_the_guard_keeps_the_checkout_s_file_out_of_reach(self):
        assert config.PAIR_DATA_FILE.parent != config.PROJECT_ROOT
        assert not os.path.samefile(config.PAIR_DATA_FILE.parent, config.PROJECT_ROOT)


@pytest.fixture(scope="class")
def file_at_class_setup():
    """
    Read config.PAIR_DATA_FILE while a class's fixtures are set up.

    A class-scoped fixture is set up before any function-scoped one, so the
    per-test redirect is not yet in force here: only conftest's session
    redirect stands between it and the checkout's file.

    Returns:
        Path: The pair database file as class setup sees it.
    """
    return config.PAIR_DATA_FILE


class TestSessionGuard:
    """Class setup, which runs before any per-test fixture, never sees the checkout's file."""

    def test_class_setup_sees_the_session_folder(self, file_at_class_setup,
                                                 tmp_path_factory, tmp_path):
        assert file_at_class_setup != config.PROJECT_ROOT / config.PAIR_DATA_FILENAME
        assert file_at_class_setup.name == config.PAIR_DATA_FILENAME
        # conftest's session folder, made with tmp_path_factory.mktemp("pair-data")
        # directly under the session's base temporary folder
        assert file_at_class_setup.parent.parent == tmp_path_factory.getbasetemp()
        assert file_at_class_setup.parent.name.startswith("pair-data")
        # ... and the test body sees its own folder instead
        assert config.PAIR_DATA_FILE == tmp_path / config.PAIR_DATA_FILENAME
