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
    wrong kind; create_layout refuses a bad one-hot column, and one-hot
    columns that would make a view wider than SQLite allows, before any SQL
    runs, and its two steps (create_tables, then finish_layout) make the
    same layout; and class-scoped fixtures, which set up before any
    per-test fixture, see conftest's session folder, never the checkout's
    file.

    The writer, write_pair_data: given the test database's own contracts
    and candles it writes the test database again, statement for
    statement, row for row and value for value (so it adds nothing of its
    own to a column), and one pair's rows equal pair_features'
    snapshot_columns; a missing bid reads back as NULL, every number is
    stored as its column's kind, every hourly row has its pair and each
    pair's first and last hours and count match its rows; the views and
    the reader read what it wrote; a pair's rows stop before contract B's
    close when B's market closes first, and before either contract's
    settlement when Kalshi's record has it settle before its close (a
    settlement after the close changes no row, and every test-database
    contract settles after it closes), each contract is charged its own
    fee multiplier, and a missing value is bound as None; contract A is
    the earlier stated deadline whatever the raw list's order, and only
    the stored pairs given B-first are counted as reordered; each reason a
    pair is left out is counted once, under the first it fails, the stored
    pairs are numbered from 1, and an impossible pair is stored and
    counted; one-hot names, their clash suffixes and the mapping back to
    Kalshi's words; the same input gives the same tables, in any order and
    at any batch size; each contract's candles are read once while held,
    and a cache of two drops the contract used longest ago; a failure part
    way (an error or an interrupt), the rename failing, a journal,
    write-ahead log or shared-memory file beside the database, too many
    one-hot columns, candles or a series entry of the wrong kind, and a
    build that would keep fewer pairs than its min_pairs (a build keeping
    exactly that many is swapped in), leave the old database untouched and
    nothing else behind, no journal is
    written during the build, and the new file is in SQLite's ordinary
    mode; a temporary file (and journal) that a build process which has
    ended left behind is removed, one whose process still runs is kept,
    and a file not named as the writer names its own is never touched;
    bad input, two different records of one contract and a time
    after the day the data was gathered are refused before anything is
    written; and it logs one line at the start, one with its peak memory
    and one at the end, which counts the contracts settled before their
    recorded close, each once.

Dependencies:
    Imports kalshi_betting.config, pair_db, pair_features and scanner (the
    pair finder's grouping key), tests/pair_data_fixture.py (the test
    database's contents) and tests/test_pair_features.py (the columns a
    model must never read, and the test database's candles as the candle
    fetch stores them). The pair_data_db fixture (tests/conftest.py) writes
    the test database at config.PAIR_DATA_FILE, which conftest's autouse
    guard points at each test's tmp_path. Two tests start a short Python
    process (subprocess) that ends at once, for a process id no process
    holds.

Notes:
    A test that changes a database works on its own copy, written with
    pair_data_fixture.write_pair_data_fixture into tmp_path, through an
    ordinary writable connection; the reader under test is always
    pair_db.open_read_only. The writer's tests write into tmp_path too,
    never at config.PAIR_DATA_FILE itself (which conftest points at
    tmp_path / "pair_data.sqlite"): a test whose file is named
    pair_data.sqlite puts it in a subfolder of its own.
"""
import ast
import dataclasses
import inspect
import json
import logging
import math
import os
import re
import sqlite3
import subprocess
import sys
from datetime import UTC, date, datetime
from pathlib import Path

import numpy as np
import pytest

from kalshi_betting import config, pair_db, pair_features, scanner

from . import pair_data_fixture as fx
from .test_pair_features import NEVER_MODEL_INPUTS, _fixture_candles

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
            # The rows stop before the first of the two recorded closes and
            # the two settlements
            assert pair["last_ts"] < min(a.close_ts, b.close_ts, a.settlement_ts,
                                         b.settlement_ts)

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
    """
    pair_db imports config, memory_use, pair_features, numpy and the standard
    library only, never the backtester.
    """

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
        assert package == {"config", "memory_use", "pair_features"}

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


# ---------------------------------------------------------------------------
# The writer, pair_db.write_pair_data
# ---------------------------------------------------------------------------

# The day every test build says its data was gathered on
_DATA_THROUGH = date(2025, 7, 1)
# Every test build's provenance: the caller's facts the writer stores in meta,
# one for each of pair_db.PROVENANCE_KEYS
_PROVENANCE = {"grouped_records": 21,
               "corpus_file": "settled_markets_2024-01-01_pair-data-v1_nomve.jsonl.gz",
               "corpus_assembled_at": "2025-07-01T11:40:00Z", "archive_cutoff": "",
               "corpus_records": 180, "eligible_records": 40, "groups": 6,
               "potential_pairs": 4, "candle_fill_failures": 0}
# Kalshi's list of series for the test database's contracts: every series but
# pair 2's contract B's, which the list lacks
_FIXTURE_SERIES = {c.series: (c.category, c.tags) for c in fx.CONTRACTS
                   if c.category is not None}
# 2025-03-01 00:00 UTC, in Unix seconds: the start of the hand-made contracts
_T = 1_740_787_200
_HOUR = 3_600


class TestStoredPairCount:
    """stored_pair_count counts a database's pairs through the read-only
    reader, and gives None for no file or one the reader refuses."""

    def test_it_counts_the_test_database_s_pairs(self, pair_data_db):
        # Its four pairs, the impossible one among them
        assert pair_db.stored_pair_count(pair_data_db) == len(fx.PAIRS) == 4

    def test_no_file_is_none(self, tmp_path):
        assert pair_db.stored_pair_count(tmp_path / "missing.sqlite") is None
        assert list(tmp_path.iterdir()) == []

    def test_a_file_that_is_not_a_pair_database_is_none(self, tmp_path):
        path = tmp_path / "db.sqlite"
        path.write_bytes(b"not a database")
        assert pair_db.stored_pair_count(path) is None
        assert path.read_bytes() == b"not a database"

    def test_it_never_changes_the_file(self, pair_data_db):
        before, folder = pair_data_db.read_bytes(), _folder(pair_data_db)
        pair_db.stored_pair_count(pair_data_db)
        # The same bytes, and nothing written beside it
        assert pair_data_db.read_bytes() == before
        assert _folder(pair_data_db) == folder


def _leg_of(contract: fx.Contract) -> pair_db.PotentialLeg:
    """
    Make a test-database contract into the record the writer takes.

    Args:
        contract (fx.Contract): The contract.

    Returns:
        pair_db.PotentialLeg: The same contract.
    """
    return pair_db.PotentialLeg(
        contract.ticker, contract.event_ticker, contract.series, contract.event_title,
        contract.title, contract.subtitle, contract.result, contract.stated_deadline,
        contract.open_ts, contract.close_ts, contract.settlement_ts, contract.fee_multiplier)


def _fixture_pairs(flip: tuple[int, ...] = ()) -> list[pair_db.PotentialPair]:
    """
    The test database's four pairs as potential pairs, contract A first
    unless flipped.

    Args:
        flip (tuple[int, ...]): Positions (0 to 3) of the pairs given with
            contract B first, as the raw list gives a pair on two events
            whose later deadline closed first.

    Returns:
        list[pair_db.PotentialPair]: The pairs, in the test database's order.
    """
    pairs = []
    for position, (a, b) in enumerate(fx.PAIRS):
        legs = (_leg_of(b), _leg_of(a)) if position in flip else (_leg_of(a), _leg_of(b))
        # The key the pair finder groups the two on, as the test database stores it
        key = scanner.time_series_group_key(f"{a.event_title} | {a.title}", a.subtitle)
        pairs.append(pair_db.PotentialPair(*legs, key))
    return pairs


def _fixture_candles_for(calls: list[str] | None = None):
    """
    Read the test database's contracts' candles, as candles_for.

    Args:
        calls (list[str] | None): When given, every ticker asked for is
            appended to it.

    Returns:
        Callable[[str], list[dict] | None]: The reader; None for a ticker
            the test database lacks.
    """
    by_ticker = {c.ticker: _fixture_candles(c) for c in fx.CONTRACTS}

    def candles_for(ticker: str) -> list[dict] | None:
        """
        Give one contract's candles.

        Args:
            ticker (str): The contract.

        Returns:
            list[dict] | None: Its candles, or None.
        """
        if calls is not None:
            calls.append(ticker)
        return by_ticker.get(ticker)

    return candles_for


def _write(path: Path, pairs, candles_for, *, series=None,
           provenance=None) -> pair_db.PairDataSummary:
    """
    Run the writer with this file's defaults.

    Args:
        path (Path): Where the database goes.
        pairs: The potential pairs.
        candles_for: The candle reader.
        series: Kalshi's list of series; the test database's by default.
        provenance: The caller's facts; _PROVENANCE by default.

    Returns:
        pair_db.PairDataSummary: What was written.
    """
    return pair_db.write_pair_data(
        pairs, candles_for, series_categories=_FIXTURE_SERIES if series is None else series,
        data_through=_DATA_THROUGH, out=path,
        provenance=_PROVENANCE if provenance is None else provenance)


def _hand_candles(start: int, count: int, *, ask: float = 0.30, bid: float = 0.28) -> list[dict]:
    """
    Make hourly candles as historical.fetch_candlesticks stores them.

    Args:
        start (int): The first candle's end, Unix seconds.
        count (int): How many, one an hour.
        ask (float): Every candle's YES ask, in dollars.
        bid (float): Every candle's YES bid, in dollars.

    Returns:
        list[dict]: The candles.
    """
    return [{"ts": start + i * _HOUR, "yes_ask_close": ask, "yes_bid_close": bid,
             "no_ask_close": round(1 - bid, 2), "volume": 10, "open_interest": 100}
            for i in range(count)]


def _hand_leg(ticker: str, deadline, *, event: str | None = None, series: str = "KXHAND",
              result: str = "no", close: int | None = _T + 30 * _HOUR,
              settlement: int | None = _T + 31 * _HOUR, fee: float = 1.0
              ) -> pair_db.PotentialLeg:
    """
    Make one hand-made contract.

    Args:
        ticker (str): Its ticker.
        deadline: Its stated deadline (a date, or None when unread).
        event (str | None): Its event's ticker; its own ticker by default.
        series (str): Its series' ticker.
        result (str): How it settled.
        close (int | None): Its recorded close, Unix seconds.
        settlement (int | None): Its settlement, Unix seconds.
        fee (float): The share of Kalshi's standard fee it is charged.

    Returns:
        pair_db.PotentialLeg: The contract.
    """
    return pair_db.PotentialLeg(
        ticker, event or ticker, series, "Will it happen?", f"Will it happen by {deadline}?",
        f"By {deadline}", result, deadline, _T - 10 * 24 * _HOUR, close, settlement, fee)


def _hand_pair(leg_1: pair_db.PotentialLeg, leg_2: pair_db.PotentialLeg) -> pair_db.PotentialPair:
    """
    Pair two hand-made contracts under one group key.

    Args:
        leg_1 (pair_db.PotentialLeg): The raw list's first contract.
        leg_2 (pair_db.PotentialLeg): The other.

    Returns:
        pair_db.PotentialPair: The pair.
    """
    return pair_db.PotentialPair(leg_1, leg_2, "will it happen? | will it happen?")


def _dump(path: Path) -> dict:
    """
    Read every table of a pair database, for comparing two builds.

    Args:
        path (Path): The database.

    Returns:
        dict: Table name to its rows in key order; meta as a dict without
            built_at and peak_memory_mib, which differ between builds.
    """
    conn = pair_db.open_read_only(path)
    try:
        order = {"contracts": "ticker", "pairs": "pair_id", "snapshots": "pair_id, ts",
                 "onehot_columns": "rowid", "pair_onehot": "pair_id"}
        dumped = {table: conn.execute(f"SELECT * FROM {table} ORDER BY {key}").fetchall()
                  for table, key in order.items()}
        meta = dict(conn.execute("SELECT key, value FROM meta").fetchall())
    finally:
        conn.close()
    dumped["meta"] = {k: v for k, v in meta.items() if k not in ("built_at", "peak_memory_mib")}
    return dumped


def _folder(path: Path) -> list[str]:
    """
    List the names of the files in a database's folder.

    Args:
        path (Path): The database file.

    Returns:
        list[str]: The names, sorted.
    """
    return sorted(p.name for p in path.parent.iterdir())


class TestWriterAgainstTheTestDatabase:
    """
    The writer, given the test database's contracts and candles, writes the
    test database: the same layout, contracts, pairs, hourly rows and one-hot
    columns, so it adds nothing of its own to any value.
    """

    @pytest.fixture
    def both(self, tmp_path):
        """
        Write the test database and the writer's database from the same contracts.

        Args:
            tmp_path (Path): The test's folder.

        Returns:
            tuple[Path, Path, pair_db.PairDataSummary]: The test database,
                the written one and the writer's summary.
        """
        fixture = fx.write_pair_data_fixture(tmp_path / "fixture.sqlite")
        written = tmp_path / "written" / "pair_data.sqlite"
        written.parent.mkdir()
        summary = _write(written, _fixture_pairs(), _fixture_candles_for())
        return fixture, written, summary

    def test_the_same_layout_statement_for_statement(self, both):
        fixture, written, _ = both
        layouts = []
        for path in (fixture, written):
            conn = pair_db.open_read_only(path)
            try:
                layouts.append((
                    conn.execute("SELECT type, name, tbl_name, sql FROM sqlite_master "
                                 "ORDER BY rowid").fetchall(),
                    {name: _columns(conn, name) for name in (*_TABLES, *_VIEWS)}))
            finally:
                conn.close()
        assert layouts[0] == layouts[1]

    def test_the_same_contracts_pairs_rows_and_one_hot_columns(self, both):
        fixture, written, summary = both
        got, want = pair_db.open_read_only(written), pair_db.open_read_only(fixture)
        try:
            assert _rows(got, "SELECT * FROM contracts ORDER BY ticker") == _rows(
                want, "SELECT * FROM contracts ORDER BY ticker")
            assert _rows(got, "SELECT * FROM onehot_columns ORDER BY rowid") == _rows(
                want, "SELECT * FROM onehot_columns ORDER BY rowid")
            # The pairs, their hourly rows and their one-hot rows, matched by
            # tickers, since the two number their pairs in different orders
            for table, sql in (
                    ("pairs", "SELECT * FROM pairs ORDER BY ticker_a"),
                    ("snapshots", "SELECT p.ticker_a AS _a, s.* FROM snapshots AS s JOIN pairs "
                                  "AS p USING (pair_id) ORDER BY p.ticker_a, s.ts"),
                    ("pair_onehot", "SELECT p.ticker_a AS _a, o.* FROM pair_onehot AS o JOIN "
                                    "pairs AS p USING (pair_id) ORDER BY p.ticker_a")):
                mine, theirs = _rows(got, sql), _rows(want, sql)
                for row in (*mine, *theirs):
                    row.pop("pair_id")
                # Equal values, exactly: both come from the same formulas
                assert mine == theirs, table
            # pair_id counts from 1 in (ticker_a, ticker_b) order
            assert [tuple(row) for row in got.execute(
                "SELECT pair_id, ticker_a FROM pairs ORDER BY pair_id")] == [
                (1, "KXBTCREACH-25-MAR14"), (2, "KXETHREACH-25MAY09"),
                (3, "KXGOVSHUT-25FEB14"), (4, "KXSTARSHIP-25-JUN01")]
        finally:
            got.close()
            want.close()
        assert (summary.pairs, summary.contracts, summary.rows) == (4, 8, 52)

    def test_the_meta_table(self, both):
        fixture, written, summary = both
        conn = pair_db.open_read_only(written)
        try:
            meta = dict(conn.execute("SELECT key, value FROM meta ORDER BY rowid").fetchall())
            # One-hot columns read from the database, in its order
            names = _onehot_names(conn)
        finally:
            conn.close()
        assert list(meta) == list(pair_db.META_KEYS)
        assert meta["format"] == config.PAIR_DATA_FORMAT
        assert meta["start_date"] == config.PAIR_DATA_START_DATE.isoformat()
        assert meta["data_through"] == "2025-07-01"
        assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", meta["built_at"])
        assert json.loads(meta["model_input_columns"]) == list(
            pair_features.model_input_columns(names))
        # The caller's facts, each written out as text (an empty time stays empty)
        assert {key: meta[key] for key in pair_db.PROVENANCE_KEYS} == {
            key: str(value) for key, value in _PROVENANCE.items()}
        assert meta["grouped_records"] == "21" and meta["archive_cutoff"] == ""
        # Only the impossible pair is set aside, and nothing was reordered
        assert {key: meta[key] for key in pair_db.LEFT_OUT_KEYS} == {
            **dict.fromkeys(pair_db.LEFT_OUT_KEYS, "0"), "impossible": "1"}
        assert meta["reordered_from_raw_list"] == "0"
        assert summary.left_out == {key: int(meta[key]) for key in pair_db.LEFT_OUT_KEYS}
        if summary.peak_mib is None:
            assert meta["peak_memory_mib"] == ""
        else:
            assert meta["peak_memory_mib"] == f"{summary.peak_mib:.0f}"

    def test_the_summary(self, both):
        _, written, summary = both
        assert summary.path == written
        assert summary.size_bytes == written.stat().st_size
        assert summary.reordered == 0 and summary.seconds >= 0

    def test_one_written_pair_s_rows_are_snapshot_columns(self, both):
        # The government shutdown pair, whose contract A loses its YES bid
        _, written, _ = both
        a, b = fx.PAIRS[1]
        leg_a = pair_features.leg_history(_fixture_candles(a))
        leg_b = pair_features.leg_history(_fixture_candles(b))
        hours = pair_features.pair_hours(leg_a, leg_b, end_ts=min(a.close_ts, b.close_ts))
        columns = pair_features.snapshot_columns(
            leg_a, leg_b, hours, deadline_a_ts=pair_features.deadline_end_ts(a.stated_deadline),
            deadline_b_ts=pair_features.deadline_end_ts(b.stated_deadline),
            fee_multiplier_a=a.fee_multiplier, fee_multiplier_b=b.fee_multiplier)
        conn = pair_db.open_read_only(written)
        try:
            rows = _rows(conn, "SELECT s.* FROM snapshots AS s JOIN pairs AS p USING (pair_id) "
                               "WHERE p.ticker_a = ? ORDER BY ts", a.ticker)
        finally:
            conn.close()
        assert [row["ts"] for row in rows] == hours.tolist()
        for i, row in enumerate(rows):
            for name in pair_features.SNAPSHOT_COLUMNS:
                value = columns[name][i]
                assert row[name] == (None if np.isnan(value) else value), (row["ts"], name)

    def test_a_missing_bid_reads_back_as_null(self, both):
        _, written, _ = both
        conn = pair_db.open_read_only(written)
        try:
            kinds = conn.execute(
                "SELECT typeof(a_yes_bid), typeof(a_width), typeof(mid_spread) FROM snapshots "
                "AS s JOIN pairs AS p USING (pair_id) WHERE p.ticker_a = 'KXGOVSHUT-25FEB14' "
                "ORDER BY ts DESC LIMIT 6").fetchall()
        finally:
            conn.close()
        assert kinds == [("null", "null", "null")] * 6

    def test_every_number_is_stored_as_a_number_of_its_column_s_kind(self, both):
        _, written, _ = both
        conn = pair_db.open_read_only(written)
        try:
            for table in _TABLES:
                for _, name, declared, *_rest in conn.execute(f'PRAGMA table_info("{table}")'):
                    if declared not in ("REAL", "INTEGER"):
                        continue
                    kinds = {row[0] for row in conn.execute(
                        f'SELECT DISTINCT typeof("{name}") FROM {table}')}
                    assert kinds <= {declared.lower(), "null"}, (table, name, kinds)
        finally:
            conn.close()

    def test_every_hourly_row_has_its_pair_and_the_pair_s_hours_match(self, both):
        _, written, _ = both
        conn = pair_db.open_read_only(written)
        try:
            assert conn.execute("SELECT COUNT(*) FROM snapshots WHERE pair_id NOT IN "
                                "(SELECT pair_id FROM pairs)").fetchone() == (0,)
            for pair_id, first, last, hours in conn.execute(
                    "SELECT pair_id, first_ts, last_ts, hours FROM pairs").fetchall():
                assert conn.execute("SELECT MIN(ts), MAX(ts), COUNT(*) FROM snapshots "
                                    "WHERE pair_id = ?", (pair_id,)).fetchone() == (
                    first, last, hours)
        finally:
            conn.close()

    def test_the_views_read_the_written_pairs(self, both):
        _, written, _ = both
        conn = pair_db.open_read_only(written)
        try:
            # The impossible pair (Ethereum, pair_id 2 here) is kept in pairs
            # and left out of modelling, which holds no category or tag text
            assert conn.execute("SELECT pair_id FROM pairs WHERE impossible = 1").fetchall() == [
                (2,)]
            assert {row[0] for row in conn.execute("SELECT DISTINCT pair_id FROM modelling")} == {
                1, 3, 4}
            for text in ("category", "tags", "a_category", "b_category", "a_tags", "b_tags",
                         "title", "a_title", "b_title", "label", "kind"):
                assert text not in _columns(conn, "modelling"), text
            # pair_hours joins both titles, categories, tags and outcomes
            rows = _rows(conn, "SELECT DISTINCT pair_id, ticker_a, a_title, b_title, a_category, "
                               "a_tags, b_category, b_tags, a_resolved_yes, b_resolved_yes, "
                               "pair_paid FROM pair_hours ORDER BY pair_id")
        finally:
            conn.close()
        by_a = {a.ticker: (a, b) for a, b in fx.PAIRS}
        for row in rows:
            a, b = by_a[row["ticker_a"]]
            assert (row["a_title"], row["b_title"]) == (a.title, b.title)
            assert (row["a_category"], row["b_category"]) == (a.category, b.category)
            assert (json.loads(row["a_tags"]), json.loads(row["b_tags"])) == (
                list(a.tags), list(b.tags))
            assert (row["a_resolved_yes"], row["b_resolved_yes"]) == (
                int(a.result == "yes"), int(b.result == "yes"))
        assert [row["pair_paid"] for row in rows] == [1, None, 1, 0]


class TestWriterHandsEachContractItsOwnFacts:
    """
    The writer hands pair_features each contract's own close and fee
    multiplier, and binds every value as a plain Python value.
    """

    def test_rows_stop_before_contract_b_s_close_when_b_closes_first(self, tmp_path):
        # Two events: B's market closes 10 hours in, A's 30 hours in, and both
        # have candles for 40 hours, past both closes
        a = _hand_leg("EARLY-A", date(2025, 3, 5), close=_T + 30 * _HOUR)
        b = _hand_leg("LATE-B", date(2025, 3, 12), close=_T + 10 * _HOUR)
        path = tmp_path / "db.sqlite"
        summary = _write(path, [_hand_pair(a, b)], lambda ticker: _hand_candles(_T, 40))
        conn = pair_db.open_read_only(path)
        try:
            pair = conn.execute("SELECT ticker_a, last_ts, hours FROM pairs").fetchone()
            latest = conn.execute("SELECT MAX(ts) FROM snapshots").fetchone()[0]
        finally:
            conn.close()
        # One row an hour from the first candle, stopping before B's close:
        # no row reads a quote from after the first of the two closes
        assert pair == ("EARLY-A", _T + 9 * _HOUR, 10)
        assert latest < b.close_ts and summary.rows == 10

    @pytest.mark.parametrize("which", ["A", "B"])
    def test_rows_stop_before_a_settlement_that_comes_before_the_close(self, tmp_path,
                                                                      which):
        # Kalshi's record says one contract settled 12 hours in but closed
        # 30 hours in: the rows stop before the settlement, whichever
        # contract it is, so no row reads a quote from after the market
        # was decided
        settled_early = {"settlement": _T + 12 * _HOUR}
        a = _hand_leg("EARLY-A", date(2025, 3, 5), **(settled_early if which == "A" else {}))
        b = _hand_leg("LATE-B", date(2025, 3, 12), **(settled_early if which == "B" else {}))
        path = tmp_path / "db.sqlite"
        summary = _write(path, [_hand_pair(a, b)], lambda ticker: _hand_candles(_T, 40))
        conn = pair_db.open_read_only(path)
        try:
            pair = conn.execute("SELECT last_ts, hours FROM pairs").fetchone()
            latest = conn.execute("SELECT MAX(ts) FROM snapshots").fetchone()[0]
        finally:
            conn.close()
        assert tuple(pair) == (_T + 11 * _HOUR, 12)
        assert latest < _T + 12 * _HOUR and summary.rows == 12

    def test_a_settlement_after_the_close_changes_no_row(self, tmp_path):
        # The usual order (closed, then settled): the close ends the rows,
        # however long after it the contract settled
        dumps = []
        for settlement in (_T + 31 * _HOUR, _T + 500 * _HOUR):
            a = _hand_leg("EARLY-A", date(2025, 3, 5), settlement=settlement)
            b = _hand_leg("LATE-B", date(2025, 3, 12), settlement=settlement)
            path = tmp_path / f"db-{settlement}.sqlite"
            _write(path, [_hand_pair(a, b)], lambda ticker: _hand_candles(_T, 40))
            dumps.append(_dump(path)["snapshots"])
        assert dumps[0] == dumps[1] and len(dumps[0]) == 30

    def test_every_test_database_contract_settles_after_it_closes(self):
        # So ending the rows at the first close or settlement leaves the
        # test database as it is, value for value
        # (TestWriterAgainstTheTestDatabase compares the two)
        assert all(c.settlement_ts > c.close_ts for c in fx.CONTRACTS)

    def test_each_contract_is_charged_its_own_fee_multiplier(self, tmp_path):
        a = _hand_leg("FEE-A", date(2025, 3, 5), event="FEE", fee=1.0)
        b = _hand_leg("FEE-B", date(2025, 3, 12), event="FEE", fee=0.5)
        path = tmp_path / "db.sqlite"
        _write(path, [_hand_pair(a, b)], lambda ticker: _hand_candles(_T, 3))
        leg = pair_features.leg_history(_hand_candles(_T, 3))
        hours = pair_features.pair_hours(leg, leg, end_ts=_T + 30 * _HOUR)

        def columns(multiplier_a: float, multiplier_b: float) -> dict[str, np.ndarray]:
            """
            Work out the pair's hourly columns with the given fee multipliers.

            Args:
                multiplier_a (float): Contract A's fee multiplier.
                multiplier_b (float): Contract B's fee multiplier.

            Returns:
                dict[str, np.ndarray]: pair_features.snapshot_columns' columns.
            """
            return pair_features.snapshot_columns(
                leg, leg, hours, deadline_a_ts=pair_features.deadline_end_ts(a.stated_deadline),
                deadline_b_ts=pair_features.deadline_end_ts(b.stated_deadline),
                fee_multiplier_a=multiplier_a, fee_multiplier_b=multiplier_b)

        conn = pair_db.open_read_only(path)
        try:
            stored = [row[0] for row in conn.execute("SELECT fee FROM snapshots ORDER BY ts")]
            multipliers = dict(conn.execute("SELECT ticker, fee_multiplier FROM contracts"))
        finally:
            conn.close()
        assert multipliers == {"FEE-A": 1.0, "FEE-B": 0.5}
        own, swapped = columns(1.0, 0.5)["fee"].tolist(), columns(0.5, 1.0)["fee"].tolist()
        assert stored == own and own != swapped

    def test_a_missing_value_is_bound_as_none_and_numbers_as_plain_python(self):
        floats = pair_db._bindable(np.array([0.25, np.nan, 1.0]))
        assert floats == [0.25, None, 1.0]
        assert [type(value) for value in floats] == [float, type(None), float]
        whole = pair_db._bindable(np.array([0, 1, 1], dtype=np.int64))
        assert whole == [0, 1, 1] and all(type(value) is int for value in whole)


class TestWriterOrder:
    """Contract A is the earlier stated deadline, whatever the raw list's order."""

    def test_a_cross_event_pair_in_either_raw_order(self, tmp_path):
        # The government shutdown pair is on two events: given B-first, it is
        # still stored A-first, and counted as reordered
        straight = _write(tmp_path / "straight.sqlite", _fixture_pairs(), _fixture_candles_for())
        flipped = _write(tmp_path / "flipped.sqlite", _fixture_pairs(flip=(1,)),
                         _fixture_candles_for())
        assert (straight.reordered, flipped.reordered) == (0, 1)
        first, second = _dump(tmp_path / "straight.sqlite"), _dump(tmp_path / "flipped.sqlite")
        assert first.pop("meta")["reordered_from_raw_list"] == "0"
        assert second.pop("meta")["reordered_from_raw_list"] == "1"
        assert first == second
        conn = pair_db.open_read_only(tmp_path / "flipped.sqlite")
        try:
            assert conn.execute("SELECT ticker_b FROM pairs WHERE ticker_a = "
                                "'KXGOVSHUT-25FEB14'").fetchone() == ("KXGOVSHUTLATE-25FEB28",)
        finally:
            conn.close()

    def test_both_raw_orders_in_one_list_store_the_pair_once(self, tmp_path):
        flipped, straight = _fixture_pairs(flip=(1,))[1], _fixture_pairs()[1]
        summary = _write(tmp_path / "db.sqlite", [flipped, straight], _fixture_candles_for())
        # The first is kept, B-first in the raw list; the second is a duplicate
        assert (summary.pairs, summary.reordered, summary.left_out["duplicate"]) == (1, 1, 1)

    def test_only_stored_pairs_count_as_reordered(self, tmp_path):
        # Two pairs given B-first: one is stored, the other has no candles
        stored_a, stored_b = _hand_leg("KEPT-A", date(2025, 3, 5)), _hand_leg(
            "KEPT-B", date(2025, 3, 12))
        lost_a, lost_b = _hand_leg("LOST-A", date(2025, 3, 5)), _hand_leg(
            "LOST-B", date(2025, 3, 12))
        summary = _write(tmp_path / "db.sqlite",
                         [_hand_pair(stored_b, stored_a), _hand_pair(lost_b, lost_a)],
                         lambda ticker: None if ticker == "LOST-A" else _hand_candles(_T, 3))
        assert (summary.pairs, summary.left_out["no_candles"], summary.reordered) == (1, 1, 1)

    def test_the_input_order_changes_nothing(self, tmp_path):
        _write(tmp_path / "one.sqlite", _fixture_pairs(), _fixture_candles_for())
        _write(tmp_path / "two.sqlite", _fixture_pairs()[::-1], _fixture_candles_for())
        assert _dump(tmp_path / "one.sqlite") == _dump(tmp_path / "two.sqlite")


class TestWriterLeftOut:
    """Each reason a pair is left out, counted once under the first it fails."""

    def test_each_reason(self, tmp_path):
        mar5, mar12 = date(2025, 3, 5), date(2025, 3, 12)
        good_a, good_b = _hand_leg("GOOD-A", mar5, event="GOOD"), _hand_leg("GOOD-B", mar12,
                                                                            event="GOOD")
        pairs = [
            _hand_pair(good_a, good_b),
            # The same two contracts again, in the other order
            _hand_pair(good_b, good_a),
            _hand_pair(_hand_leg("UNREAD-A", None), _hand_leg("UNREAD-B", mar12)),
            # An unread deadline AND no close time: counted under the first only
            _hand_pair(_hand_leg("BOTH-A", None, close=None), _hand_leg("BOTH-B", mar12)),
            _hand_pair(_hand_leg("SAME-A", mar5), _hand_leg("SAME-B", mar5)),
            _hand_pair(_hand_leg("CLOSE-A", mar5, close=None), _hand_leg("CLOSE-B", mar12)),
            _hand_pair(_hand_leg("SETTLE-A", mar5), _hand_leg("SETTLE-B", mar12, settlement=None)),
            _hand_pair(_hand_leg("VOID-A", mar5), _hand_leg("VOID-B", mar12, result="void")),
            _hand_pair(_hand_leg("NONE-A", mar5), _hand_leg("NONE-B", mar12)),
            _hand_pair(_hand_leg("EMPTY-A", mar5), _hand_leg("EMPTY-B", mar12)),
            # B's only candle has no end time, so B has no candle to use
            _hand_pair(_hand_leg("NOTS-A", mar5), _hand_leg("NOTS-B", mar12)),
            # B's candles start after both markets closed
            _hand_pair(_hand_leg("APART-A", mar5), _hand_leg("APART-B", mar12)),
            # A settled YES and B NO: stored, and counted as impossible
            _hand_pair(_hand_leg("IMP-A", mar5, event="IMP", result="yes"),
                       _hand_leg("IMP-B", mar12, event="IMP")),
        ]
        candles = {"NONE-A": None, "EMPTY-B": [], "NOTS-B": [{"yes_ask_close": 0.30}],
                   "APART-B": _hand_candles(_T + 40 * _HOUR, 5)}

        def candles_for(ticker):
            """
            Give a hand-made contract's candles.

            Args:
                ticker (str): The contract.

            Returns:
                list[dict] | None: A day of hourly candles, unless set otherwise above.
            """
            return candles.get(ticker, _hand_candles(_T, 24))

        path = tmp_path / "db.sqlite"
        summary = _write(path, pairs, candles_for)
        assert summary.left_out == {
            "impossible": 1, "deadline_unread": 2, "same_day_deadlines": 1, "duplicate": 1,
            "no_close_time": 1, "no_settlement_time": 1, "bad_result": 1, "no_candles": 3,
            "never_open_together": 1}
        # Every pair is stored or counted under one reason; the impossible
        # pair is stored, so its count is not one of the reasons
        reasons = {key: count for key, count in summary.left_out.items() if key != "impossible"}
        assert summary.pairs + sum(reasons.values()) == len(pairs)
        # One row an hour from the first candle until the close, 30 hours
        # later, for each of the two stored pairs
        assert (summary.pairs, summary.contracts, summary.rows) == (2, 4, 60)
        conn = pair_db.open_read_only(path)
        try:
            meta = dict(conn.execute("SELECT key, value FROM meta").fetchall())
            # Numbered from 1 among the stored pairs, though pairs that sort
            # before them (APART-A, EMPTY-A) were left out for their candles
            assert conn.execute("SELECT pair_id, ticker_a, ticker_b, ladder, gap_days, impossible "
                                "FROM pairs ORDER BY pair_id").fetchall() == [
                (1, "GOOD-A", "GOOD-B", 1, 7, 0), (2, "IMP-A", "IMP-B", 1, 7, 1)]
            assert sorted(row[0] for row in conn.execute("SELECT ticker FROM contracts")) == [
                "GOOD-A", "GOOD-B", "IMP-A", "IMP-B"]
        finally:
            conn.close()
        assert {key: int(meta[key]) for key in pair_db.LEFT_OUT_KEYS} == summary.left_out

    @pytest.mark.parametrize("case", [
        "no close and no settlement time", "no settlement time and a bad result",
        "no close time and a bad result", "same-day deadlines listed twice",
        "an unread deadline listed twice", "a repeat of a pair with no close time",
        "a bad result and no candles"])
    def test_a_pair_failing_two_reasons_counts_under_the_first(self, tmp_path, case):
        mar5, mar12 = date(2025, 3, 5), date(2025, 3, 12)
        no_close = _hand_leg("X-A", mar5, close=None)
        unread = _hand_leg("X-A", None)
        same_day = _hand_leg("X-A", mar5)
        later = _hand_leg("X-B", mar12)
        cases = {
            "no close and no settlement time": (
                [_hand_pair(no_close, _hand_leg("X-B", mar12, settlement=None))],
                {"no_close_time": 1}),
            "no settlement time and a bad result": (
                [_hand_pair(_hand_leg("X-A", mar5, settlement=None),
                            _hand_leg("X-B", mar12, result="void"))],
                {"no_settlement_time": 1}),
            "no close time and a bad result": (
                [_hand_pair(no_close, _hand_leg("X-B", mar12, result="void"))],
                {"no_close_time": 1}),
            # A pair left out before the repeat test is left out again on
            # its second listing, never counted as a repeat
            "same-day deadlines listed twice": (
                [_hand_pair(same_day, _hand_leg("X-B", mar5)),
                 _hand_pair(_hand_leg("X-B", mar5), same_day)],
                {"same_day_deadlines": 2}),
            "an unread deadline listed twice": (
                [_hand_pair(unread, later), _hand_pair(later, unread)],
                {"deadline_unread": 2}),
            # A pair left out after the repeat test: its first listing counts
            # under its own reason, its second as a repeat
            "a repeat of a pair with no close time": (
                [_hand_pair(no_close, later), _hand_pair(later, no_close)],
                {"no_close_time": 1, "duplicate": 1}),
            "a bad result and no candles": (
                [_hand_pair(_hand_leg("X-A", mar5), _hand_leg("X-B", mar12, result="void"))],
                {"bad_result": 1}),
        }
        pairs, counted = cases[case]
        summary = _write(tmp_path / "db.sqlite", pairs,
                         lambda ticker: None if case.endswith("no candles") else
                         _hand_candles(_T, 24))
        assert summary.left_out == {**dict.fromkeys(pair_db.LEFT_OUT_KEYS, 0), **counted}
        assert summary.pairs == 0

    def test_no_pair_left_still_writes_a_database(self, tmp_path):
        path = tmp_path / "db.sqlite"
        summary = _write(path, [], _fixture_candles_for())
        assert (summary.pairs, summary.rows) == (0, 0)
        conn = pair_db.open_read_only(path)
        try:
            assert conn.execute("SELECT COUNT(*) FROM pairs").fetchone() == (0,)
            assert _columns(conn, "pair_onehot") == ["pair_id"]
        finally:
            conn.close()


class TestWriterOneHot:
    """One-hot names, their clash suffixes and the mapping back to Kalshi's words."""

    def test_names_clashes_and_the_mapping_back(self, tmp_path):
        a = _hand_leg("OIL-A", date(2025, 3, 5), event="OIL", series="KXOILA")
        b = _hand_leg("OIL-B", date(2025, 3, 12), event="OIL", series="KXOILB")
        series = {
            "KXOILA": ("Climate and Weather", ("Oil/Gas", "Oil & Gas", "Oil Gas 2", "!!!", "Café")),
            # No category (""), an empty tag name and a repeated tag
            "KXOILB": ("", ("Oil & Gas", "", "Oil & Gas")),
        }
        path = tmp_path / "db.sqlite"
        _write(path, [_hand_pair(a, b)], lambda ticker: _hand_candles(_T, 3), series=series)
        conn = pair_db.open_read_only(path)
        try:
            listed = conn.execute("SELECT name, kind, leg, label FROM onehot_columns "
                                  "ORDER BY rowid").fetchall()
            row = _rows(conn, "SELECT * FROM pair_onehot")
            contracts = dict(conn.execute("SELECT ticker, tags FROM contracts").fetchall())
            categories = dict(conn.execute("SELECT ticker, category FROM contracts").fetchall())
            pair_category = conn.execute("SELECT category FROM pairs").fetchone()[0]
            assert _columns(conn, "pair_onehot")[1:] == [name for name, *_ in listed]
        finally:
            conn.close()
        # Sorted by leg, kind and label; "Oil & Gas" keeps its name, "Oil Gas 2"
        # gets its own, and "Oil/Gas" skips "_2", already given, for "_3"
        assert listed == [
            ("a_cat_climate_and_weather", "category", "a", "Climate and Weather"),
            ("a_tag_x", "tag", "a", "!!!"),
            ("a_tag_caf", "tag", "a", "Café"),
            ("a_tag_oil_gas", "tag", "a", "Oil & Gas"),
            ("a_tag_oil_gas_2", "tag", "a", "Oil Gas 2"),
            ("a_tag_oil_gas_3", "tag", "a", "Oil/Gas"),
            ("b_tag_oil_gas", "tag", "b", "Oil & Gas"),
        ]
        assert row == [{"pair_id": 1, **{name: 1 for name, *_ in listed}}]
        assert json.loads(contracts["OIL-A"]) == ["Oil/Gas", "Oil & Gas", "Oil Gas 2", "!!!",
                                                  "Café"]
        assert json.loads(contracts["OIL-B"]) == ["Oil & Gas"]
        assert categories == {"OIL-A": "Climate and Weather", "OIL-B": None}
        assert pair_category == "Climate and Weather"

    def test_a_writer_built_layout_matches_the_fixture_s_one_hot_columns_aside(self, tmp_path):
        a = _hand_leg("OIL-A", date(2025, 3, 5), event="OIL", series="KXOILA")
        b = _hand_leg("OIL-B", date(2025, 3, 12), event="OIL", series="KXOILA")
        written = tmp_path / "db.sqlite"
        _write(written, [_hand_pair(a, b)], lambda ticker: _hand_candles(_T, 3),
               series={"KXOILA": ("Energy", ("Oil",))})
        fixture = fx.write_pair_data_fixture(tmp_path / "fixture.sqlite")
        layouts = []
        for path in (written, fixture):
            conn = pair_db.open_read_only(path)
            try:
                onehot = set(_onehot_names(conn))
                sql = dict(conn.execute("SELECT name, sql FROM sqlite_master").fetchall())
                layouts.append((
                    {name: text for name, text in sql.items()
                     if name not in ("pair_onehot", "modelling")},
                    {name: [c for c in _columns(conn, name) if c not in onehot]
                     for name in (*_TABLES, *_VIEWS)}))
            finally:
                conn.close()
        assert layouts[0] == layouts[1]


class TestWriterDeterminism:
    """The same input gives the same tables, whatever the batch size."""

    def test_two_builds_give_the_same_tables(self, tmp_path):
        _write(tmp_path / "one.sqlite", _fixture_pairs(), _fixture_candles_for())
        _write(tmp_path / "two.sqlite", _fixture_pairs(), _fixture_candles_for())
        assert _dump(tmp_path / "one.sqlite") == _dump(tmp_path / "two.sqlite")

    @pytest.mark.parametrize("batch", [1, 3])
    def test_the_batch_size_changes_nothing(self, tmp_path, monkeypatch, batch):
        _write(tmp_path / "one.sqlite", _fixture_pairs(), _fixture_candles_for())
        monkeypatch.setattr(config, "PAIR_DATA_INSERT_BATCH_ROWS", batch)
        _write(tmp_path / "two.sqlite", _fixture_pairs(), _fixture_candles_for())
        assert _dump(tmp_path / "one.sqlite") == _dump(tmp_path / "two.sqlite")


class TestWriterCandleCache:
    """Each contract's candles are read once while held, and no more are held than allowed."""

    @staticmethod
    def _ladder() -> list[pair_db.PotentialPair]:
        """
        A ladder of four rungs of one event: its six pairs, in a shuffled order.

        Returns:
            list[pair_db.PotentialPair]: The pairs.
        """
        rungs = [_hand_leg(f"LAD-R{n}", date(2025, 3, n), event="LAD") for n in range(1, 5)]
        pairs = [_hand_pair(rungs[i], rungs[j]) for i in range(4) for j in range(i + 1, 4)]
        return [pairs[k] for k in (4, 0, 5, 2, 1, 3)]

    def test_each_rung_is_read_once(self, tmp_path):
        calls = []
        summary = _write(tmp_path / "db.sqlite", self._ladder(),
                         lambda ticker: calls.append(ticker) or _hand_candles(_T, 3))
        assert summary.pairs == 6
        assert sorted(calls) == ["LAD-R1", "LAD-R2", "LAD-R3", "LAD-R4"]

    def test_a_cache_of_two_drops_the_contract_used_longest_ago(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "PAIR_DATA_LEG_CACHE_SIZE", 2)
        calls = []
        summary = _write(tmp_path / "db.sqlite", self._ladder(),
                         lambda ticker: calls.append(ticker) or _hand_candles(_T, 3))
        assert summary.pairs == 6
        # The pairs in ticker order (R1-R2, R1-R3, R1-R4, R2-R3, R2-R4, R3-R4),
        # each contract read again only once it was dropped
        assert calls == ["LAD-R1", "LAD-R2", "LAD-R3", "LAD-R4", "LAD-R2", "LAD-R3", "LAD-R4",
                         "LAD-R3"]

    def test_unreadable_candles_are_not_read_again(self, tmp_path):
        calls = []
        summary = _write(tmp_path / "db.sqlite", self._ladder(),
                         lambda ticker: calls.append(ticker) or (
                             None if ticker == "LAD-R1" else _hand_candles(_T, 3)))
        assert calls.count("LAD-R1") == 1
        assert (summary.pairs, summary.left_out["no_candles"]) == (3, 3)


class TestWriterSafeSwap:
    """A failure leaves the old database untouched and nothing else behind."""

    @pytest.fixture
    def old(self, tmp_path):
        """
        Put an old database where the tests write, in a folder of its own.

        Args:
            tmp_path (Path): The test's folder.

        Returns:
            tuple[Path, bytes]: The file and its bytes.
        """
        folder = tmp_path / "root"
        folder.mkdir()
        path = fx.write_pair_data_fixture(folder / "pair_data.sqlite")
        return path, path.read_bytes()

    def test_candles_for_raising_part_way(self, old):
        path, before = old
        read = []

        def candles_for(ticker):
            """
            Fail on the third contract read.

            Args:
                ticker (str): The contract.

            Returns:
                list[dict]: Its candles, for the first two.

            Raises:
                RuntimeError: On the third.
            """
            read.append(ticker)
            if len(read) == 3:
                raise RuntimeError("the candle cache could not be read")
            return _fixture_candles_for()(ticker)

        with pytest.raises(RuntimeError, match="candle cache"):
            _write(path, _fixture_pairs(), candles_for)
        assert path.read_bytes() == before
        assert _folder(path) == [path.name]

    def test_an_interrupt_part_way(self, old):
        path, before = old

        def candles_for(ticker):
            """
            Stop the build as Ctrl-C would.

            Args:
                ticker (str): The contract.

            Raises:
                KeyboardInterrupt: Always.
            """
            raise KeyboardInterrupt

        with pytest.raises(KeyboardInterrupt):
            _write(path, _fixture_pairs(), candles_for)
        assert path.read_bytes() == before
        assert _folder(path) == [path.name]

    def test_no_journal_is_written_beside_the_temporary_file(self, old):
        path, _ = old
        reader = _fixture_candles_for()
        seen = []

        def candles_for(ticker):
            """
            Give the candles, noting what is in the database's folder at that moment.

            Args:
                ticker (str): The contract.

            Returns:
                list[dict] | None: Its candles.
            """
            seen.append(_folder(path))
            return reader(ticker)

        _write(path, _fixture_pairs(), candles_for)
        # Read while earlier pairs' rows were written but not yet committed:
        # only the old database and the temporary file, never a journal
        temporary = f".{path.name}.{os.getpid()}.tmp"
        assert len(seen) == 8
        assert all(names == sorted([path.name, temporary]) for names in seen), seen

    def test_the_rename_failing(self, old, monkeypatch):
        path, before = old

        def refuse(source, destination):
            """
            Fail as a full or read-only disk would.

            Args:
                source: The temporary file.
                destination: The database.

            Raises:
                OSError: Always.
            """
            raise OSError("no space left on device")

        monkeypatch.setattr(pair_db.os, "replace", refuse)
        with pytest.raises(OSError, match="no space"):
            _write(path, _fixture_pairs(), _fixture_candles_for())
        assert path.read_bytes() == before
        assert _folder(path) == [path.name]

    def test_a_build_that_keeps_too_few_pairs_is_refused(self, old):
        # The test database's contracts make its 4 pairs again: one short of
        # a floor of 5, so the old file stays and the temporary one goes
        path, before = old
        with pytest.raises(pair_db.TooFewPairsError,
                           match="would hold 4 pairs, fewer than the 5 it must keep"):
            pair_db.write_pair_data(_fixture_pairs(), _fixture_candles_for(),
                                    series_categories=_FIXTURE_SERIES,
                                    data_through=_DATA_THROUGH, out=path,
                                    provenance=_PROVENANCE, min_pairs=5)
        assert path.read_bytes() == before
        assert _folder(path) == [path.name]
        # A PairDataError like the writer's other refusals, so a caller that
        # catches those catches this one too
        assert issubclass(pair_db.TooFewPairsError, pair_db.PairDataError)

    def test_the_floor_refusal_writes_its_counts_with_thousands_separators(self, old):
        path, before = old
        with pytest.raises(pair_db.TooFewPairsError,
                           match="would hold 4 pairs, fewer than the 2,889 it must keep"):
            pair_db.write_pair_data(_fixture_pairs(), _fixture_candles_for(),
                                    series_categories=_FIXTURE_SERIES,
                                    data_through=_DATA_THROUGH, out=path,
                                    provenance=_PROVENANCE, min_pairs=2_889)
        assert path.read_bytes() == before

    @pytest.mark.parametrize("floor", [4, 0, None])
    def test_a_build_that_keeps_enough_pairs_is_swapped_in(self, old, floor):
        # Exactly the floor, a floor of 0 and no floor all swap the new file in
        path, before = old
        summary = pair_db.write_pair_data(_fixture_pairs(), _fixture_candles_for(),
                                          series_categories=_FIXTURE_SERIES,
                                          data_through=_DATA_THROUGH, out=path,
                                          provenance=_PROVENANCE, min_pairs=floor)
        assert summary.pairs == 4
        assert pair_db.stored_pair_count(path) == 4
        assert _folder(path) == [path.name]

    @pytest.mark.parametrize("suffix", ["-journal", "-wal", "-shm"])
    def test_a_file_sqlite_left_beside_the_database_stops_the_build(self, old, suffix):
        path, before = old
        side = path.with_name(path.name + suffix)
        side.write_bytes(b"left by an earlier database")
        with pytest.raises(pair_db.PairDataError, match=re.escape(side.name)):
            _write(path, _fixture_pairs(), _fixture_candles_for())
        assert path.read_bytes() == before
        assert _folder(path) == sorted([path.name, side.name])

    def test_a_log_appearing_during_the_build_stops_the_swap(self, old):
        path, before = old
        side = path.with_name(path.name + "-wal")
        reader = _fixture_candles_for()

        def candles_for(ticker):
            """
            Give the candles, after a write-ahead log appears beside the database.

            Args:
                ticker (str): The contract.

            Returns:
                list[dict] | None: Its candles.
            """
            side.write_bytes(b"another process opened the old database")
            return reader(ticker)

        with pytest.raises(pair_db.PairDataError, match=re.escape(side.name)):
            _write(path, _fixture_pairs(), candles_for)
        assert path.read_bytes() == before
        assert _folder(path) == sorted([path.name, side.name])

    def test_the_new_database_replaces_the_old_in_rollback_mode(self, old):
        path, _ = old
        temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        # A temporary file and journal an earlier process with this number left
        temporary.write_bytes(b"left by an earlier build")
        temporary.with_name(temporary.name + "-journal").write_bytes(b"and its journal")
        summary = _write(path, _fixture_pairs(), _fixture_candles_for())
        assert _folder(path) == [path.name]
        assert summary.pairs == 4
        # SQLite's ordinary mode (1), never write-ahead-log mode (2)
        assert path.read_bytes()[18:20] == b"\x01\x01"
        conn = pair_db.open_read_only(path)
        try:
            assert conn.execute("SELECT COUNT(*) FROM snapshots").fetchone() == (52,)
        finally:
            conn.close()

    def test_a_first_build_with_no_old_database(self, tmp_path):
        path = tmp_path / "fresh" / "pair_data.sqlite"
        path.parent.mkdir()
        _write(path, _fixture_pairs(), _fixture_candles_for())
        assert _folder(path) == [path.name]

    def test_a_temporary_file_a_killed_build_left_is_removed(self, old, caplog):
        # A build process killed outright (as by an out-of-memory kill)
        # leaves its temporary file and journal behind; the next build
        # removes them once that process has ended
        path, _ = old
        finished = subprocess.Popen([sys.executable, "-c", "pass"])
        finished.wait()
        left = path.with_name(f".{path.name}.{finished.pid}.tmp")
        left.write_bytes(b"x" * 2048)
        left.with_name(left.name + "-journal").write_bytes(b"its journal")
        caplog.set_level(logging.INFO)
        _write(path, _fixture_pairs(), _fixture_candles_for())
        assert _folder(path) == [path.name]
        assert any(r.getMessage().startswith(f"Pair database: removed {left} (0.0 MiB), left "
                                             f"by build process {finished.pid}, which has ended")
                   for r in caplog.records)

    def test_a_running_build_s_temporary_file_is_kept(self, old, monkeypatch, caplog):
        # Two backtests can build at once, each into its own file: one whose
        # process still runs is never touched
        path, before = old
        running = path.with_name(f".{path.name}.4242.tmp")
        running.write_bytes(b"another build, still writing")
        monkeypatch.setattr(pair_db, "_process_has_ended", lambda pid: pid != 4242)
        caplog.set_level(logging.INFO)
        _write(path, _fixture_pairs(), _fixture_candles_for())
        assert running.read_bytes() == b"another build, still writing"
        assert _folder(path) == sorted([path.name, running.name])
        assert path.read_bytes() != before
        assert any(r.getMessage() == (f"Pair database: left {running} in place: process "
                                      "4242, which may be building it, still runs")
                   for r in caplog.records)

    def test_files_not_named_as_the_writer_names_them_are_left(self, old, monkeypatch,
                                                               caplog):
        path, _ = old
        # The writer never spells a process id with a leading zero, so
        # ".054393.tmp" is not the file of process 54393
        names = [f".{path.name}.abc.tmp", f".{path.name}.0.tmp", f".{path.name}.-7.tmp",
                 f".{path.name}.12.34.tmp", f".other.sqlite.{os.getpid() + 1}.tmp",
                 f"{path.name}.55.tmp", f".{path.name}.0{os.getpid() + 1}.tmp",
                 f".{path.name}.0{os.getpid() + 1}.tmp-journal"]
        for name in names:
            path.with_name(name).write_bytes(b"not the writer's")
        # Every process counts as ended, so only the name protects a file
        monkeypatch.setattr(pair_db, "_process_has_ended", lambda pid: True)
        caplog.set_level(logging.INFO)
        _write(path, _fixture_pairs(), _fixture_candles_for())
        assert _folder(path) == sorted([path.name] + names)
        # ... and no line reports a removal that did not happen
        assert not any(r.getMessage().startswith("Pair database: removed")
                       for r in caplog.records)

    def test_a_number_too_large_for_a_process_id_is_left(self, old):
        # No process has that id, but the system cannot say so: kept
        path, _ = old
        name = f".{path.name}.{10 ** 30}.tmp"
        path.with_name(name).write_bytes(b"not the writer's")
        _write(path, _fixture_pairs(), _fixture_candles_for())
        assert _folder(path) == sorted([path.name, name])

    def test_whether_a_process_has_ended(self, monkeypatch):
        finished = subprocess.Popen([sys.executable, "-c", "pass"])
        finished.wait()
        assert pair_db._process_has_ended(finished.pid) is True
        assert pair_db._process_has_ended(os.getpid()) is False
        # A number too large for a process id is never taken for an ended one
        assert pair_db._process_has_ended(10 ** 30) is False

        def not_permitted(pid, signal):
            """
            Answer as the system does for a process this one may not signal.

            Args:
                pid (int): The process.
                signal (int): The signal.

            Raises:
                PermissionError: Always.
            """
            raise PermissionError("not permitted")

        monkeypatch.setattr(pair_db.os, "kill", not_permitted)
        assert pair_db._process_has_ended(finished.pid) is False

    def test_too_many_one_hot_columns_for_sqlite(self, old, monkeypatch):
        # The test database's contracts give 14 one-hot columns: the modelling
        # view would have 74 columns, over a limit lowered to 64
        path, before = old
        real_connect = sqlite3.connect

        def narrow_connect(*args, **kwargs):
            """
            Open a connection as sqlite3.connect does, allowing at most 64 columns.

            Args:
                *args: sqlite3.connect's arguments.
                **kwargs: Its keyword arguments.

            Returns:
                sqlite3.Connection: The connection.
            """
            conn = real_connect(*args, **kwargs)
            conn.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, 64)
            return conn

        monkeypatch.setattr(pair_db.sqlite3, "connect", narrow_connect)
        with pytest.raises(pair_db.PairDataError, match="14 one-hot columns"):
            _write(path, _fixture_pairs(), _fixture_candles_for())
        monkeypatch.undo()
        assert path.read_bytes() == before
        assert _folder(path) == [path.name]

    def test_candles_for_giving_something_else(self, old):
        path, before = old
        with pytest.raises(pair_db.PairDataError, match="list of candles"):
            _write(path, _fixture_pairs(), lambda ticker: "candles")
        assert path.read_bytes() == before
        assert _folder(path) == [path.name]

    def test_a_series_entry_that_is_not_a_category_and_tags(self, old):
        path, before = old
        series = {**_FIXTURE_SERIES, "KXBTCREACH": "Crypto"}
        with pytest.raises(pair_db.PairDataError, match="KXBTCREACH"):
            _write(path, _fixture_pairs(), _fixture_candles_for(), series=series)
        assert path.read_bytes() == before
        assert _folder(path) == [path.name]


class TestWriterRefusesBadInput:
    """Bad input is refused before anything is written."""

    @pytest.mark.parametrize("change", [
        {"pairs": ["not a pair"]},
        {"data_through": datetime(2025, 7, 1, tzinfo=UTC)},
        {"provenance": {}},
        {"provenance": {"grouped_records": 21}},
        {"provenance": {**_PROVENANCE, "extra": 1}},
        {"provenance": {key: value for key, value in _PROVENANCE.items()
                        if key != "candle_fill_failures"}},
        {"provenance": {**_PROVENANCE, "grouped_records": True}},
        {"provenance": {**_PROVENANCE, "grouped_records": 2.5}},
        {"provenance": {**_PROVENANCE, "corpus_assembled_at": None}},
        {"series_categories": [("KXBTCREACH", ("Crypto", ()))]},
        {"min_pairs": -1}, {"min_pairs": True}, {"min_pairs": 2.0}, {"min_pairs": "4"},
    ])
    def test_an_argument_of_the_wrong_kind(self, tmp_path, change):
        arguments = {"pairs": _fixture_pairs(), "series_categories": _FIXTURE_SERIES,
                     "data_through": _DATA_THROUGH, "provenance": _PROVENANCE, **change}
        path = tmp_path / "db.sqlite"
        with pytest.raises(ValueError):
            pair_db.write_pair_data(arguments.pop("pairs"), _fixture_candles_for(),
                                    out=path, **arguments)
        assert list(tmp_path.iterdir()) == []

    def test_two_different_records_of_one_contract(self, tmp_path):
        pairs = _fixture_pairs()
        a = pairs[0].leg_1
        changed = dataclasses.replace(a, settlement_ts=a.settlement_ts + 1)
        pairs.append(pair_db.PotentialPair(changed, pairs[0].leg_2, pairs[0].group_key))
        with pytest.raises(pair_db.PairDataError, match="two different records"):
            _write(tmp_path / "db.sqlite", pairs, _fixture_candles_for())
        assert list(tmp_path.iterdir()) == []

    def test_two_copies_of_a_record_whose_deadline_is_unreadable_are_one_record(self,
                                                                                 tmp_path):
        # Two separately made copies of one contract whose deadline is NaN
        # (never equal to itself) and whose result is not yes or no: both of
        # its pairs are counted out, and the build goes on
        later = _hand_leg("NAN-B", date(2025, 3, 12))
        first, second = (dataclasses.replace(_hand_leg("NAN-A", None), result="void",
                                             stated_deadline=float("nan")) for _ in range(2))
        other = _hand_leg("NAN-C", date(2025, 3, 19))
        summary = _write(tmp_path / "db.sqlite",
                         [_hand_pair(first, later), _hand_pair(second, other)],
                         lambda ticker: _hand_candles(_T, 3))
        assert (summary.pairs, summary.left_out["deadline_unread"]) == (0, 2)

    def test_a_record_with_another_deadline_is_another_record(self, tmp_path):
        a, b = _hand_leg("DIFF-A", date(2025, 3, 5)), _hand_leg("DIFF-B", date(2025, 3, 12))
        unread = dataclasses.replace(a, stated_deadline=None)
        with pytest.raises(pair_db.PairDataError, match="two different records of contract DIFF-A"):
            _write(tmp_path / "db.sqlite", [_hand_pair(a, b), _hand_pair(unread, b)],
                   lambda ticker: _hand_candles(_T, 3))
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.parametrize("field, value", [
        # A close in milliseconds rather than seconds, and a settlement on the
        # day after the data was gathered (2025-07-02 00:00 UTC)
        ("close_ts", (_T + 30 * _HOUR) * 1000), ("settlement_ts", 1_751_414_400),
        ("open_ts", 1_751_414_400)])
    def test_a_time_after_the_day_the_data_was_gathered(self, tmp_path, field, value):
        a = dataclasses.replace(_hand_leg("LATE-A", date(2025, 3, 5)), **{field: value})
        with pytest.raises(pair_db.PairDataError, match=f"LATE-A's {field}"):
            _write(tmp_path / "db.sqlite", [_hand_pair(a, _hand_leg("LATE-B", date(2025, 3, 12)))],
                   lambda ticker: _hand_candles(_T, 3))
        assert list(tmp_path.iterdir()) == []

    def test_a_time_on_the_last_second_of_that_day_is_kept(self, tmp_path):
        # A settlement at 2025-07-01 23:59:59 UTC, the last second of the day
        # the data was gathered
        a = dataclasses.replace(_hand_leg("EDGE-A", date(2025, 3, 5)),
                                settlement_ts=1_751_414_399)
        summary = _write(tmp_path / "db.sqlite",
                         [_hand_pair(a, _hand_leg("EDGE-B", date(2025, 3, 12)))],
                         lambda ticker: _hand_candles(_T, 3))
        assert summary.pairs == 1

    @pytest.mark.parametrize("name", ["PAIR_DATA_LEG_CACHE_SIZE", "PAIR_DATA_INSERT_BATCH_ROWS"])
    def test_a_size_below_one(self, tmp_path, monkeypatch, name):
        monkeypatch.setattr(config, name, 0)
        with pytest.raises(ValueError, match=name):
            _write(tmp_path / "db.sqlite", _fixture_pairs(), _fixture_candles_for())

    @pytest.mark.parametrize("field, value", [
        ("ticker", ""), ("series", None), ("title", 7), ("close_ts", 1.5e9),
        ("open_ts", True), ("settlement_ts", "soon"), ("fee_multiplier", -0.5),
        ("fee_multiplier", math.nan), ("fee_multiplier", True),
    ])
    def test_a_potential_leg_is_checked(self, field, value):
        fields = {"ticker": "T", "event_ticker": "E", "series": "S", "event_title": None,
                  "title": None, "subtitle": None, "result": "yes",
                  "stated_deadline": date(2025, 1, 1), "open_ts": None, "close_ts": 1,
                  "settlement_ts": 2, "fee_multiplier": 1.0}
        pair_db.PotentialLeg(**fields)
        with pytest.raises(ValueError, match=field):
            pair_db.PotentialLeg(**{**fields, field: value})

    def test_a_potential_pair_is_checked(self):
        leg = _hand_leg("X", date(2025, 3, 5))
        with pytest.raises(ValueError, match="leg_2"):
            pair_db.PotentialPair(leg, "not a leg", "key")
        with pytest.raises(ValueError, match="group_key"):
            pair_db.PotentialPair(leg, leg, "")


class TestWriterLog:
    """One line when the build starts, one with its peak memory and one when it ends."""

    def test_the_lines(self, tmp_path, caplog):
        caplog.set_level(logging.INFO)
        summary = _write(tmp_path / "db.sqlite", _fixture_pairs(), _fixture_candles_for())
        messages = [record.getMessage() for record in caplog.records]
        [start] = [m for m in messages if m.startswith("Pair database: building")]
        [end] = [m for m in messages if m.startswith("Pair database: wrote")]
        assert "4 potential pairs" in start
        assert "4 pairs of 8 contracts, 52 hourly rows" in end
        assert "impossible 1" in end and "never open together 0" in end
        assert end.endswith("contracts of the list whose recorded close is later than "
                            "their settlement (no row of their pairs is from after it): 0")
        assert all(m.isascii() for m in (start, end))
        # memory_use's line, whenever this system reports memory
        if summary.peak_mib is not None:
            [peak] = [m for m in messages if m.startswith("Peak RSS after writing the pair "
                                                         "database")]
            assert "4 pairs, 52 hourly rows" in peak
            assert f"peak memory {summary.peak_mib:.0f} MiB" in end

    def test_a_contract_settled_before_its_close_is_counted_once(self, tmp_path, caplog):
        # SHARED settled 12 hours in but closed 30 hours in, and is in two
        # pairs of the list: one contract, counted once
        caplog.set_level(logging.INFO)
        shared = _hand_leg("SHARED", date(2025, 3, 5), settlement=_T + 12 * _HOUR)
        pairs = [_hand_pair(shared, _hand_leg("LATER-1", date(2025, 3, 12))),
                 _hand_pair(shared, _hand_leg("LATER-2", date(2025, 3, 19)))]
        _write(tmp_path / "db.sqlite", pairs, lambda ticker: _hand_candles(_T, 40))
        [end] = [r.getMessage() for r in caplog.records
                 if r.getMessage().startswith("Pair database: wrote")]
        assert end.endswith("(no row of their pairs is from after it): 1")


class TestLayoutSteps:
    """create_tables and finish_layout, the layout's two steps."""

    def test_the_two_steps_make_what_create_layout_makes(self, tmp_path):
        columns = fx.onehot_columns()
        made = []
        for name, build in (("whole", lambda c: pair_db.create_layout(c, columns)),
                            ("steps", lambda c: (pair_db.create_tables(c),
                                                 pair_db.finish_layout(c, columns)))):
            conn = sqlite3.connect(tmp_path / f"{name}.sqlite")
            try:
                build(conn)
                made.append((conn.execute("SELECT type, name, sql FROM sqlite_master "
                                          "ORDER BY rowid").fetchall(),
                             conn.execute("SELECT * FROM onehot_columns ORDER BY rowid").fetchall()))
            finally:
                conn.close()
        assert made[0] == made[1]

    def test_the_first_step_makes_only_the_plain_tables(self, tmp_path):
        conn = sqlite3.connect(tmp_path / "plain.sqlite")
        try:
            pair_db.create_tables(conn)
            assert sorted(row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'")) == sorted(
                ["meta", "contracts", "pairs", "snapshots", "onehot_columns"])
        finally:
            conn.close()

    def test_too_many_one_hot_columns_are_refused_before_any_sql(self, tmp_path):
        def names(count):
            """
            Make one-hot columns for count made-up tags.

            Args:
                count (int): How many.

            Returns:
                list[pair_db.OnehotColumn]: The columns.
            """
            return [pair_db.OnehotColumn(f"a_tag_t{i}", "tag", "a", f"T{i}") for i in range(count)]

        # The modelling view's columns with 3 one-hot columns: the keys, the
        # model inputs and the outcomes
        limit = 4 + len(pair_features.model_input_columns([c.name for c in names(3)])) + 4
        for count, refused in ((3, False), (4, True)):
            conn = sqlite3.connect(tmp_path / f"limit{count}.sqlite")
            try:
                conn.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, limit)
                if refused:
                    with pytest.raises(pair_db.PairDataError, match="4 one-hot columns"):
                        pair_db.create_layout(conn, names(count))
                    assert conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone() == (0,)
                else:
                    pair_db.create_layout(conn, names(count))
                    assert len(_columns(conn, "modelling")) == limit
            finally:
                conn.close()

    def test_the_meta_keys_the_writer_and_its_caller_fill(self):
        # The caller's keys are meta keys, and every left-out count has one
        assert set(pair_db.PROVENANCE_KEYS) <= set(pair_db.META_KEYS)
        assert not set(pair_db.PROVENANCE_KEYS) & set(pair_db.LEFT_OUT_KEYS)
        assert len(pair_db.META_KEYS) == 25
        assert pair_db.PROVENANCE_KEYS == (
            "grouped_records", "corpus_file", "corpus_assembled_at", "archive_cutoff",
            "corpus_records", "eligible_records", "groups", "potential_pairs",
            "candle_fill_failures")
