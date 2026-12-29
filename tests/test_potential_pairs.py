"""
File: test_potential_pairs.py
Author: Zachary Hoffman
Last edited by: Zachary Hoffman

Purpose:
    Tests for backtester.potential_pairs, the pair database's list of every
    potential time-series pair, and the pieces it shares with the backtest.
    The download filter (_could_ever_pair) never drops a market the exact
    test (_could_pair_exactly) keeps once its event title is known, over
    every one-line string in tests/test_scanner.py;
    every pair the backtest finds is in the database's list, which also
    holds the short-lived pairs the backtest's Monday filter drops; two
    contracts on two events that settle YES on one day are stored with A =
    the earlier stated deadline whichever order the corpus gives them, end
    to end through pair_db.write_pair_data; _prepare_candidates still
    finds exactly the pairs, in the order and with the counts, that
    grouping and pairing its eligible markets directly gives; the two lists
    ask for two cache files (two download-filter names), and the candle
    fill holds no candle list and names the markets it got none for; the
    backtest's own candle request for a
    market still reads the cache after the database's fill; data_through
    lets a contract settled late on that UTC day build and refuses one
    timed on the next day, and is read only after the fetch has returned;
    each contract is one PotentialLeg object, read with the backtest's own
    readers; the provenance holds exactly pair_db.PROVENANCE_KEYS in the
    meta table's forms; candles_for reads the cache back, trimmed to the
    request's window, and never asks again for a market the fill got no
    candles for; the trades cache is filled from the endpoint the trades
    cutoff says, a market with cached trades is not asked for again, and
    trades_for only reads the cache; a live run's search for contracts at
    later deadlines (scanner.same_question_later) finds exactly those the
    database's writer compares a pair with; and the log lines each say they are the pair database's
    list. And the download filter's name (config.PAIR_DATA_PREFILTER_TAG)
    is pinned beside one SHA-256 of the code it stands for:
    _could_ever_pair, _deadline_profile_dict and every scanner function and
    table they reach, comments and docstrings left out; a name the filter
    reaches in another package module is reported, and so is a top-level
    statement the pin cannot follow. Offline: the settled-market fetch, the
    event fee reads and the candle reads are stubbed.

Dependencies:
    Imports backtester, config, historical, market_details and pair_db from
    the package
    (and scanner, whose source the pin reads and whose live search for
    later deadlines is checked against the writer's), and pytest.
    tests/test_backtest.py imports _Served, _rain_pair, _candles and
    _START, to run the pair database's rebuild for real.

Notes:
    backtester.PAIR_DATA_START_DATE is the module's own copy of
    config.PAIR_DATA_START_DATE (bound at import), so the tests patch it
    there. The conftest guards keep the event caches, the pair database
    file, the candle cache (historical._CANDLES_DIR) and the folder the
    settled-market files are written to (historical.CACHE_DIR) under each
    test's tmp_path. Every test here also either stubs
    backtester.fetch_all_settled_markets and backtester.fetch_candlesticks
    (through _Served or its own stub) or points historical._CANDLES_DIR at
    its tmp_path itself, so none reaches Kalshi, and _Served writes a
    settled-market file only into the folder a test hands it.
"""
import ast
import copy
import dataclasses
import gc
import hashlib
import io
import json
import logging
import random
import tokenize
import weakref
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from kalshi_betting import backtest, backtester, config, historical, market_details, pair_db, scanner

# A Thursday: the first entry checkpoint after it is Monday 5 January 2026
_START = date(2026, 1, 1)
_HOUR = 3_600


def _ts(text: str) -> int:
    """
    Unix seconds of an ISO time.

    Args:
        text (str): The time, with its offset.

    Returns:
        int: Unix seconds.
    """
    return int(datetime.fromisoformat(text).timestamp())


def _record(ticker: str, event_ticker: str, title: str, *, subtitle: str = "",
            event_title: str = "", open_time: str = "2026-01-01T00:00:00Z",
            close_time: str = "2026-02-20T00:00:00Z", settlement: str | None = None,
            result: str = "yes") -> dict:
    """
    Make one settled-market record in the cached shape.

    Args:
        ticker (str): Its ticker.
        event_ticker (str): Its event's ticker.
        title (str): Its question.
        subtitle (str): Its outcome label.
        event_title (str): Its event's title.
        open_time (str): When it opened.
        close_time (str): Its recorded close.
        settlement (str | None): When it settled; its close by default.
        result (str): How it settled.

    Returns:
        dict: The record.
    """
    return {"ticker": ticker, "event_ticker": event_ticker, "event_title": event_title,
            "title": title, "subtitle": subtitle, "result": result,
            "open_time": open_time, "close_time": close_time,
            "settlement_ts": settlement or close_time}


def _short(ticker: str, event_ticker: str, title: str, close_day: int, **kwargs) -> dict:
    """
    A record open only from Tuesday 13 January 2026 to a day that week.

    No Monday entry checkpoint falls in its life, so the backtest's filter
    (_can_ever_enter) drops it; the pair database keeps it.

    Args:
        ticker (str): Its ticker.
        event_ticker (str): Its event's ticker.
        title (str): Its question.
        close_day (int): The January 2026 day it closes on (14 to 17).
        **kwargs: Anything else _record takes.

    Returns:
        dict: The record.
    """
    return _record(ticker, event_ticker, title, open_time="2026-01-13T00:00:00Z",
                   close_time=f"2026-01-{close_day:02d}T00:00:00Z", **kwargs)


def _corpus(seed: int) -> list[dict]:
    """
    Hand-placed cases plus a seeded random fill.

    The cases: a pair on two events both lists find; two pairs of
    short-lived markets only the pair database finds (both legs short-lived,
    and one short-lived leg beside a long-lived one); a same-event ladder; a
    snapshot family and an identically worded pair on one series, which no
    list pairs; and a record with no wording. The fill draws from small
    pools of titles, events and series, so keys often collide.

    Args:
        seed (int): The random fill's seed.

    Returns:
        list[dict]: The records.
    """
    anchors = [
        _record("RA", "KXRAINA-1", "Rain falls by March 1, 2026", event_title="RAIN",
                close_time="2026-03-01T00:00:00Z"),
        _record("RB", "KXRAINB-1", "Rain falls by March 20, 2026", event_title="RAIN",
                close_time="2026-03-20T00:00:00Z"),
        _short("BA", "KXBOBA-1", "Will Bob resign by January 14, 2026?", 14,
               event_title="BOB"),
        _short("BB", "KXBOBB-1", "Will Bob resign by January 16, 2026?", 16,
               event_title="BOB"),
        _short("SA", "KXSNOWA-1", "Snow falls by January 15, 2026", 15, event_title="SNOW"),
        _record("SB", "KXSNOWB-1", "Snow falls by February 1, 2026", event_title="SNOW",
                close_time="2026-02-01T00:00:00Z"),
        _record("L2", "KXSTAR-14", "Will SpaceX launch another Starship by March 20, 2026?",
                close_time="2026-03-20T00:00:00Z"),
        _record("L1", "KXSTAR-14", "Will SpaceX launch another Starship by March 1, 2026?",
                close_time="2026-03-20T00:00:00Z"),
        _record("P1", "KXBTCD-1", "Bitcoin price on Mar 1, 2026?", subtitle="$80,000 or above",
                close_time="2026-03-01T00:00:00Z"),
        _record("P2", "KXBTCD-2", "Bitcoin price on Mar 9, 2026?", subtitle="$80,000 or above",
                close_time="2026-03-09T00:00:00Z"),
        _record("IA", "KXSAME-1", "Q by March 5, 2026", event_title="SAME"),
        _record("IB", "KXSAME-2", "Q by March 5, 2026", event_title="SAME"),
        _record("NW", "KXNOWORD-1", ""),
    ]
    rng = random.Random(seed)
    titles = ["Rain falls by March 1, 2026", "Rain falls by March 20, 2026",
              "Snow falls by February 1, 2026", "Snow falls by February 10, 2026",
              "Will X happen by March 5, 2026?", "Will X happen by March 12, 2026?",
              "Bitcoin price on Sep 15, 2026?", "Q", "March 1, 2026"]
    fill = []
    for i in range(240):
        title = (f"Unique question {seed}-{i}" if rng.random() < 0.3
                 else rng.choice(titles))
        kwargs = {"subtitle": rng.choice(["", "Yes", "$80,000 or above"]),
                  "event_title": rng.choice(["", "RAIN", "SNOW", "X"])}
        event = f"KX{rng.choice('ABCDE')}SER-{rng.randint(1, 4)}"
        if rng.random() < 0.25:
            fill.append(_short(f"F{seed}-{i}", event, title, rng.randint(14, 17), **kwargs))
        else:
            close = date(2026, 2, 1) + timedelta(days=rng.randint(0, 50))
            fill.append(_record(f"F{seed}-{i}", event, title,
                                close_time=f"{close.isoformat()}T00:00:00Z", **kwargs))
    return anchors + fill


def _candles(m: dict, *, step: int = 1) -> list[dict]:
    """
    Hourly candles for a record, as historical.fetch_candlesticks stores them.

    Args:
        m (dict): The record; one candle ends every `step` hours from the
            first whole hour after it opened to its recorded close.
        step (int): Hours between candles.

    Returns:
        list[dict]: The candles, with the YES bid and open interest.
    """
    first = _ts(m["open_time"]) - _ts(m["open_time"]) % _HOUR + _HOUR
    return [{"ts": t, "yes_ask_close": 0.42, "yes_bid_close": 0.40, "no_ask_close": 0.60,
             "volume": 5, "open_interest": 50}
            for t in range(first, _ts(m["close_time"]) + 1, step * _HOUR)]


class _Served:
    """
    The stubbed settled-market fetch, candle reader and event fee reads.

    Attributes:
        fetches (list[dict]): One entry per fetch: its start date, the
            download filter's name and the filter itself.
        candle_calls (list[tuple]): (ticker, open_ts, close_ts, use_cache,
            endpoint keywords) for every candle read.
    """

    def __init__(self, monkeypatch, records: list[dict], *, corpus_dir: Path | None = None,
                 provenance: historical.CorpusProvenance | None = None,
                 candles: dict | None = None, after_fetch=None):
        """
        Patch the three reads.

        Args:
            monkeypatch: pytest's patcher.
            records (list[dict]): What every fetch serves, before its filter.
            corpus_dir (Path | None): When given, each fetch writes the
                records its filter keeps to a real cache file here and
                serves it as a historical.SettledCorpus; else a plain list.
            provenance (historical.CorpusProvenance | None): The SettledCorpus's
                provenance.
            candles (dict | None): Ticker -> candle list; a ticker missing
                gets none.
            after_fetch: Called with no arguments as each fetch returns.
        """
        self.fetches: list[dict] = []
        self.candle_calls: list[tuple] = []
        self._records = records
        self._dir = corpus_dir
        self._provenance = provenance
        self._candles = candles or {}
        self._after = after_fetch
        monkeypatch.setattr(backtester, "fetch_all_settled_markets", self.fetch)
        monkeypatch.setattr(backtester, "fetch_candlesticks", self.candles_of)
        monkeypatch.setattr(historical, "_fetch_event_fee_override", lambda client, ticker: None)

    def fetch(self, hist_client, live_client, start_date, use_cache, *, prefilter,
              prefilter_tag, latest):
        """
        Serve the records the download filter keeps, as fresh copies.

        Args:
            hist_client: Unused.
            live_client: Unused.
            start_date (date): Recorded.
            use_cache (bool): Unused.
            prefilter: The download filter, applied to each record.
            prefilter_tag (str): Recorded.
            latest (bool): Recorded.

        Returns:
            list[dict] | historical.SettledCorpus: The kept records.
        """
        self.fetches.append({"start_date": start_date, "tag": prefilter_tag,
                             "prefilter": prefilter, "latest": latest})
        kept = [copy.deepcopy(m) for m in self._records if prefilter(m)]
        if self._after is not None:
            self._after()
        if self._dir is None:
            return kept
        path = self._dir / f"settled_markets_{start_date.isoformat()}_{prefilter_tag}.jsonl.gz"
        meta = historical._assembled_cache_meta(start_date, prefilter_tag)
        with historical._DayStreamWriter(path, meta) as writer:
            for m in kept:
                writer.write_record(m)
            count = writer.commit()
        return historical.SettledCorpus(path, meta, count, provenance=self._provenance)

    def candles_of(self, hist_client, ticker, open_ts, close_ts, use_cache=True, *args,
                   **endpoint):
        """
        Give a ticker's candles inside the window asked for.

        Args:
            hist_client: Unused.
            ticker (str): The market.
            open_ts (int): The window's start, Unix seconds.
            close_ts (int): The window's end, Unix seconds.
            use_cache (bool): Recorded.
            *args: Unused.
            **endpoint: Recorded.

        Returns:
            list[dict]: The candles from open_ts to close_ts, both included.
        """
        self.candle_calls.append((ticker, open_ts, close_ts, use_cache, endpoint))
        return [c for c in self._candles.get(ticker, []) if open_ts <= c["ts"] <= close_ts]


def _pair_tickers(pairs) -> list[frozenset]:
    """
    Each pair as the set of its two tickers.

    Args:
        pairs: _Candidates.all_pairs entries or pair_db.PotentialPair objects.

    Returns:
        list[frozenset]: One set per pair, in order.
    """
    out = []
    for p in pairs:
        if isinstance(p, pair_db.PotentialPair):
            out.append(frozenset((p.leg_1.ticker, p.leg_2.ticker)))
        else:
            (mA, mB, _c, _k), _kind = p
            out.append(frozenset((mA["ticker"], mB["ticker"])))
    return out


@pytest.fixture
def db_start(monkeypatch):
    """
    Point the pair database's start day at _START for one test.

    Args:
        monkeypatch: pytest's patcher.

    Returns:
        date: The start day.
    """
    monkeypatch.setattr(backtester, "PAIR_DATA_START_DATE", _START)
    return _START


# ─── The two filters ─────────────────────────────────────────────────────────

def _scanner_wordings() -> tuple[set[str], set[tuple[str, str, str]]]:
    """
    Every one-line string in tests/test_scanner.py, and its three-field cases.

    Read from that file's syntax tree: every string in it whose text holds
    no line break (a one-line docstring included; text of more than one
    line left out). That takes in every wording its tests write out whole,
    whether they hand it to the deadline classifier itself or to the pair
    finder; a wording an f-string builds comes in only as its written
    pieces. Plus each call of deadline_profile or deadline_phrasing with
    three written strings, as one (event title, title, subtitle) case.

    Returns:
        tuple[set[str], set[tuple[str, str, str]]]: The strings, and the
            three-field cases.
    """
    tree = ast.parse((Path(__file__).parent / "test_scanner.py").read_text())

    def called(node: ast.AST) -> str | None:
        """
        The name a call node calls, by itself or as an attribute.

        Args:
            node (ast.AST): Any node of the tree.

        Returns:
            str | None: The called name (deadline_profile for both
                deadline_profile(...) and scanner.deadline_profile(...));
                None when the node is not a call, or calls something unnamed.
        """
        if not isinstance(node, ast.Call):
            return None
        fn = node.func
        return fn.id if isinstance(fn, ast.Name) else getattr(fn, "attr", None)

    strings: set[str] = set()
    triples: set[tuple[str, str, str]] = set()
    for node in ast.walk(tree):
        if (isinstance(node, ast.Constant) and isinstance(node.value, str)
                and "\n" not in node.value):
            strings.add(node.value)
        if (called(node) in ("deadline_profile", "deadline_phrasing")
                and len(node.args) == 3
                and all(isinstance(a, ast.Constant) and isinstance(a.value, str)
                        for a in node.args)):
            triples.add(tuple(a.value for a in node.args))
    return strings, triples


class TestTheTwoFilters:
    """_could_ever_pair keeps every market _could_pair_exactly could keep."""

    def test_the_download_filter_never_drops_what_the_exact_test_keeps(self):
        strings, triples = _scanner_wordings()
        # Every string as a title or as an outcome label, and every
        # three-field case, under every event title those cases use
        fields = {(s, "") for s in strings} | {("", s) for s in strings}
        fields |= {(title, subtitle) for _e, title, subtitle in triples}
        event_titles = strings | {""}
        dropped = kept_by_event_title = 0
        for title, subtitle in fields:
            record = {"ticker": "T", "event_ticker": "E-1", "title": title,
                      "subtitle": subtitle, "event_title": ""}
            if backtester._could_ever_pair(record):
                if not backtester._could_pair_exactly(record) and backtester._could_pair_exactly(
                        dict(record, event_title="Will X happen by March 1, 2026?")):
                    kept_by_event_title += 1
                continue
            dropped += 1
            for event_title in event_titles:
                full = dict(record, event_title=event_title)
                assert not backtester._could_pair_exactly(full), (event_title, title, subtitle)
            # The filter reads the record with its event title blanked, so
            # an event title in the record changes nothing
            assert not backtester._could_ever_pair(dict(record, event_title="by May 1, 2026"))
        # Not vacuous: many wordings, the ones the pair finder's tests use
        # included, many of them dropped, and a record whose own fields name
        # no deadline kept for its event title to decide
        assert len(strings) > 1500 and len(triples) > 10
        assert {"$80,000 by July 31", "Before Mar 20, 2026", "Fog by June?",
                "BTC price on Sep 15, 2026 at 5pm EDT?"} <= strings
        assert dropped > 100
        assert kept_by_event_title > 0

    @pytest.mark.parametrize(("title", "subtitle", "ever", "exactly"), [
        ("Will X happen by March 1, 2026?", "", True, True),
        ("Bitcoin price on Mar 1, 2026?", "", False, False),
        ("Will X happen within 30 days?", "", False, False),
        ("Unlabelled question", "", True, False),
        ("Bitcoin price by March 1, 2026?", "$80,000 or above", True, True),
        ("Who will win?", "By June 30, 2026", True, True),
    ])
    def test_each_filter_on_its_own(self, title, subtitle, ever, exactly):
        record = _record("T", "E-1", title, subtitle=subtitle)
        assert backtester._could_ever_pair(record) is ever
        assert backtester._could_pair_exactly(record) is exactly

    def test_an_unreadable_record_is_kept_by_the_download_filter(self):
        assert backtester._could_ever_pair(None) is True
        assert backtester._could_ever_pair({"title": 5, "subtitle": object()}) is True

    def test_the_event_title_decides_only_when_the_market_s_own_fields_cannot(self):
        # No deadline in the title or label: kept for download, and the
        # exact test then follows the event title
        record = _record("T", "E-1", "Unlabelled question")
        assert backtester._could_ever_pair(dict(record, event_title="Bitcoin on Mar 1"))
        assert backtester._could_pair_exactly(dict(record, event_title="Rain by March 1, 2026"))
        assert not backtester._could_pair_exactly(dict(record, event_title="Bitcoin on Mar 1"))


# ─── The download filter's name ──────────────────────────────────────────────

# The modules whose code the pin reads: the download filter lives in the
# backtester and reads each market's wording through the scanner's deadline
# rules. A name either module takes from another package module stops the
# test (TestTheDownloadFilterName), so the pin never misses code silently
_FILTER_MODULES = ("backtester", "scanner")
# Where the closure starts: the download filter, and the function that reads
# a market's wording for it
_FILTER_ROOTS = ("_could_ever_pair", "_deadline_profile_dict")
# The download filter's name as config.py gives it, and one SHA-256 of the
# code the name stands for (_filter_code_digest), pinned together. A change
# to that code fails TestTheDownloadFilterName until both are looked at
_PINNED_FILTER_TAG = "pair-data-v1"
_PINNED_FILTER_SHA256 = "1e7cc36a43dd9f646186e1848ab80a7814df3bcbd5ba3813fcb99c678aec289d"


def _without_comments_and_docstrings(source: str) -> list[str]:
    """
    A module's lines with every comment and docstring blanked out.

    Comments are found with the tokenize module, which tells a "#" inside a
    string from one that starts a comment; docstrings are the first
    statement of a module, class or function when that statement is a
    string on its own, found by their positions in the syntax tree. Each is
    replaced by blanks (a docstring spanning lines keeps its line breaks),
    so every line keeps its number and the syntax tree's line numbers still
    point at the right lines. Never ast.unparse or ast.dump: those rewrite
    the code, so a change of spelling the interpreter reads alike could
    pass unseen or two Python versions could disagree.

    Args:
        source (str): The module's text.

    Returns:
        list[str]: Its lines, line breaks kept, with comments and
            docstrings blanked.
    """
    lines = [list(line) for line in source.splitlines(keepends=True)]

    def blank(start: tuple[int, int], end: tuple[int, int]) -> None:
        """
        Blank the characters from start up to end, keeping line breaks.

        Args:
            start (tuple[int, int]): (line number from 1, character column).
            end (tuple[int, int]): The same, one past the last character.
        """
        (row, col), (end_row, end_col) = start, end
        while (row, col) < (end_row, end_col):
            line = lines[row - 1]
            stop = end_col if row == end_row else len(line)
            for i in range(col, stop):
                if line[i] not in "\r\n":
                    line[i] = " "
            row, col = row + 1, 0

    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type == tokenize.COMMENT:
            blank(token.start, token.end)
    encoded = [line.encode() for line in source.splitlines(keepends=True)]

    def column(row: int, byte_offset: int) -> int:
        """
        Turn the syntax tree's column (a count of UTF-8 bytes) into characters.

        Args:
            row (int): The line number, from 1.
            byte_offset (int): The column in bytes.

        Returns:
            int: The column in characters.
        """
        return len(encoded[row - 1][:byte_offset].decode())

    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            first = node.body[0] if node.body else None
            if (isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
                    and isinstance(first.value.value, str)):
                blank((first.lineno, column(first.lineno, first.col_offset)),
                      (first.end_lineno, column(first.end_lineno, first.end_col_offset)))
    return ["".join(line) for line in lines]


def _module_names(tree: ast.Module) -> dict[str, ast.stmt]:
    """
    Every name a module binds at its top level, and the statement that binds it.

    A function, class or assignment binds its own names; an if, try, for or
    with statement at the top level binds whatever its body binds there
    (outside any function), and the whole statement is what binds it.
    Imports are left to _module_imports.

    Args:
        tree (ast.Module): The module's syntax tree.

    Returns:
        dict[str, ast.stmt]: Name to the top-level statement that binds it.
    """
    names: dict[str, ast.stmt] = {}

    def bound(node: ast.AST) -> set[str]:
        """
        The names one statement binds, outside any function or class body.

        Args:
            node (ast.AST): A statement.

        Returns:
            set[str]: The names it binds.
        """
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            return {node.name}
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            return set()
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.For)):
            targets = (node.targets if isinstance(node, ast.Assign) else [node.target])
            out = {n.id for t in targets for n in ast.walk(t) if isinstance(n, ast.Name)}
        else:
            out = set()
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.stmt) or isinstance(child, ast.excepthandler):
                out |= bound(child)
        return out

    for statement in tree.body:
        for name in bound(statement):
            names.setdefault(name, statement)
    return names


def _statements_the_pin_cannot_follow(tree: ast.Module) -> list[str]:
    """
    The top-level statements of a module whose effect the pin could miss.

    _module_names takes each name from the first top-level statement that
    binds it, so the hash covers that statement alone. That is exact only
    while every top-level statement is an import, a function or class, an
    assignment to plain names, or a bare string (a docstring, or the text
    under a constant), and no name is bound twice: a second binding, an
    augmented assignment (TABLE += ...), an assignment into a table
    (TABLE[0] = ...) or a call such as TABLE.append(...) at the top level
    could change a table the filter reads without changing the hash.

    Args:
        tree (ast.Module): The module's syntax tree.

    Returns:
        list[str]: One plain line for each such statement, naming its line;
            empty when the pin can follow every statement.
    """
    problems: list[str] = []
    first_line: dict[str, int] = {}
    for statement in tree.body:
        if isinstance(statement, (ast.Import, ast.ImportFrom)):
            continue
        if (isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Constant)
                and isinstance(statement.value.value, str)):
            continue
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names = [statement.name]
        elif isinstance(statement, (ast.Assign, ast.AnnAssign)):
            targets = (statement.targets if isinstance(statement, ast.Assign)
                       else [statement.target])
            if any(isinstance(node, (ast.Attribute, ast.Subscript))
                   for target in targets for node in ast.walk(target)):
                problems.append(f"line {statement.lineno}: an assignment into a table "
                                "or an attribute")
                continue
            names = [node.id for target in targets for node in ast.walk(target)
                     if isinstance(node, ast.Name)]
        else:
            problems.append(f"line {statement.lineno}: a top-level "
                            f"{type(statement).__name__} statement")
            continue
        for name in names:
            if name in first_line:
                problems.append(f"line {statement.lineno}: binds {name} again (first "
                                f"bound on line {first_line[name]})")
            else:
                first_line[name] = statement.lineno
    return problems


def _module_imports(tree: ast.Module) -> dict[str, tuple[str, str | None]]:
    """
    Every name a module imports from the package, and where it comes from.

    Args:
        tree (ast.Module): The module's syntax tree.

    Returns:
        dict[str, tuple[str, str | None]]: The name the module uses to
            (package module, the name there), with None for a whole module
            (from . import scanner). Imports from outside the package (the
            standard library, numpy) are left out: their code is not the
            project's to pin.
    """
    imports: dict[str, tuple[str, str | None]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level >= 1:
            for alias in node.names:
                if node.module is None:
                    imports[alias.asname or alias.name] = (alias.name, None)
                else:
                    imports[alias.asname or alias.name] = (node.module.split(".")[-1],
                                                           alias.name)
    return imports


def _filter_code_digest(sources: dict[str, str]) -> tuple[str, list[str], list[str]]:
    """
    One SHA-256 of the code the download filter's name stands for.

    Starts at backtester's _could_ever_pair and _deadline_profile_dict and
    follows every name their code reads to the top-level statement that
    binds it, in the backtester or, through its imports, in the scanner,
    and on from there, until nothing new is reached: every function, table
    and constant the filter can reach. The hash covers the text of each
    statement reached, comments and docstrings left out
    (_without_comments_and_docstrings), blank lines dropped and line ends
    trimmed, in the order the statements stand in their modules. A name a
    function binds for itself that shares its spelling with a top-level
    name brings that statement in too, which can only make the hash
    stricter.

    Args:
        sources (dict[str, str]): The text of each module of
            _FILTER_MODULES, by name.

    Returns:
        tuple[str, list[str], list[str]]: The digest in hexadecimal; every
            statement reached, as "module.name"; and every name reached that
            another package module defines, as "module.name" (the pin does
            not cover it).
    """
    trees = {name: ast.parse(text) for name, text in sources.items()}
    cleaned = {name: _without_comments_and_docstrings(text) for name, text in sources.items()}
    defined = {name: _module_names(tree) for name, tree in trees.items()}
    imported = {name: _module_imports(tree) for name, tree in trees.items()}
    reached: dict[tuple[str, int], tuple[str, ast.stmt]] = {}
    labels: set[str] = set()
    outside: set[str] = set()
    todo = [("backtester", root) for root in _FILTER_ROOTS]
    while todo:
        module, name = todo.pop()
        if name in defined[module]:
            statement = defined[module][name]
            labels.add(f"{module}.{name}")
            key = (module, statement.lineno)
            if key in reached:
                continue
            reached[key] = (module, statement)
            for node in ast.walk(statement):
                if isinstance(node, ast.Name):
                    todo.append((module, node.id))
                elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                    # module.name, where module is a whole package module imported
                    source = imported[module].get(node.value.id)
                    if source is not None and source[1] is None:
                        if source[0] in defined:
                            todo.append((source[0], node.attr))
                        else:
                            outside.add(f"{source[0]}.{node.attr}")
        elif name in imported[module]:
            target, original = imported[module][name]
            if original is None:
                continue
            if target in defined:
                todo.append((target, original))
            else:
                outside.add(f"{target}.{original}")
    digest = hashlib.sha256()
    for (module, _line), (_m, statement) in sorted(reached.items()):
        first = min([statement.lineno] + [d.lineno for d in getattr(
            statement, "decorator_list", [])])
        text = "\n".join(line.rstrip() for line in
                         cleaned[module][first - 1:statement.end_lineno] if line.strip())
        digest.update(f"{module}\n{text}\n".encode())
    return digest.hexdigest(), sorted(labels), sorted(outside)


def _filter_sources() -> dict[str, str]:
    """
    The text of each module the pin reads, from the package as installed here.

    Returns:
        dict[str, str]: Module name to its source text.
    """
    from kalshi_betting import scanner

    modules = {"backtester": backtester, "scanner": scanner}
    return {name: Path(modules[name].__file__).read_text(encoding="utf-8")
            for name in _FILTER_MODULES}


class TestTheDownloadFilterName:
    """
    The download filter's name (config.PAIR_DATA_PREFILTER_TAG) is pinned
    beside one SHA-256 of the filter's code and of every scanner function and
    table it reaches, so a change to that code cannot pass unseen.
    """

    def test_the_filter_s_code_is_the_code_its_name_was_pinned_with(self):
        digest, _reached, outside = _filter_code_digest(_filter_sources())
        assert outside == [], (
            f"The download filter now reaches {outside}, code in a module this pin "
            "does not read: add that module to _FILTER_MODULES, then update the pinned hash")
        assert (config.PAIR_DATA_PREFILTER_TAG, digest) == (
            _PINNED_FILTER_TAG, _PINNED_FILTER_SHA256), (
            "The pair database's download filter changed: the code of "
            "backtester._could_ever_pair, backtester._deadline_profile_dict or a scanner "
            "function or table they reach (scanner.deadline_profile's wording rules) is not "
            "the code the filter's name was pinned with. If the change can make the filter "
            "keep a market it used to drop, give config.PAIR_DATA_PREFILTER_TAG a new name: "
            "the settled markets are cached under that name, so the next backtest then "
            "puts them together again in full from the cached day files (about 33 minutes "
            "the first time, on 17 December 2026) "
            "instead of reading a cached list that lacks the markets the filter now keeps. If it cannot (it only drops more, "
            "or keeps exactly what it kept), leave the name as it is. Either way, set "
            "_PINNED_FILTER_TAG to the name and _PINNED_FILTER_SHA256 to "
            f"{digest} in tests/test_potential_pairs.py.")

    def test_every_top_level_statement_is_one_the_pin_can_follow(self):
        problems = {name: _statements_the_pin_cannot_follow(ast.parse(text))
                    for name, text in _filter_sources().items()}
        assert problems == {name: [] for name in _FILTER_MODULES}, (
            f"{problems}: the pin reads each name from the one top-level statement that "
            "binds it, so a statement like these could change a table the download filter "
            "reads without changing the hash. Fold it into the statement that binds the "
            "name (or into a function), then run this test again.")


# ─── The list against the backtest's ─────────────────────────────────────────

class TestTheListHoldsEveryBacktestPair:
    """Every pair _prepare_candidates finds is among potential_pairs' pairs."""

    @pytest.mark.parametrize("seed", [0, 1, 2])
    def test_the_backtest_s_pairs_are_a_subset(self, monkeypatch, db_start, seed):
        records = _corpus(seed)
        served = _Served(monkeypatch, records)
        candidates = backtester._prepare_candidates(MagicMock(), MagicMock(), _START, True,
                                                    None)
        listed = backtester.potential_pairs(MagicMock(), MagicMock(), use_cache=True)
        backtest = set(_pair_tickers(candidates.all_pairs))
        database = set(_pair_tickers(listed.pairs))
        assert backtest <= database
        # The short-lived pairs are the database's alone: both legs
        # short-lived, and one short-lived leg beside a long-lived one
        for short in (frozenset({"BA", "BB"}), frozenset({"SA", "SB"})):
            assert short in database and short not in backtest
        # Not vacuous: real pairs on both sides, the ladder included
        assert len(backtest) >= 5 and frozenset({"L1", "L2"}) in backtest
        assert frozenset({"RA", "RB"}) in backtest
        # Neither list pairs a snapshot family or one series' identical wording
        assert not {frozenset({"P1", "P2"}), frozenset({"IA", "IB"})} & database
        # The same start date, each list under its own download filter
        assert [f["start_date"] for f in served.fetches] == [_START, _START]
        assert served.fetches[1]["prefilter"] is backtester._could_ever_pair

    def test_the_list_follows_the_pair_finder_s_order_with_a_on_the_left(
            self, monkeypatch, db_start):
        records = _corpus(0)
        _Served(monkeypatch, records)
        listed = backtester.potential_pairs(MagicMock(), MagicMock(), use_cache=True)
        # The pair finder over the database's own filter, run directly
        eligible = [copy.deepcopy(m) for m in records if backtester._could_ever_pair(m)
                    and backtester._could_pair_exactly(m)]
        expected = backtester._extract_pairs(backtester._group_by_normalized_title(eligible))
        assert [(p.leg_1.ticker, p.leg_2.ticker, p.group_key) for p in listed.pairs] == [
            (mA["ticker"], mB["ticker"], key) for mA, mB, _canon, key in expected]


class TestTheBacktestIsUnchanged:
    """_prepare_candidates finds what grouping and pairing its eligible markets directly finds."""

    @pytest.mark.parametrize("seed", [0, 1])
    def test_the_same_pairs_order_and_counts(self, monkeypatch, caplog, seed):
        records = _corpus(seed)
        served = _Served(monkeypatch, records)
        with caplog.at_level(logging.INFO):
            candidates = backtester._prepare_candidates(MagicMock(), MagicMock(), _START,
                                                        True, None)
        eligible = [copy.deepcopy(m) for m in records
                    if backtester._can_ever_enter(m, _START)]
        groups = backtester._group_by_normalized_title(eligible)
        expected = backtester._extract_pairs(groups)
        assert [(mA["ticker"], mB["ticker"], canon, key)
                for (mA, mB, canon, key), _kind in candidates.all_pairs] == [
            (mA["ticker"], mB["ticker"], canon, key) for mA, mB, canon, key in expected]
        assert {kind for _p, kind in candidates.all_pairs} == {"time_series"}
        assert candidates.label_coverage == backtester._log_outcome_label_coverage(eligible)
        messages = caplog.messages
        grouped = sum(len(v) for v in groups.values())
        assert (f"Groups of two or more markets: {len(groups)} time-series ({grouped} "
                "markets) — pairs form only inside a group") in messages
        assert f"Potential pairs: {len(expected)} time-series" in messages
        # The stubbed fetch applied the Monday filter, so the corpus is the
        # eligible markets and the re-check skips none
        assert any(m.startswith(f"Markets to analyze: {len(eligible)}") for m in messages)
        assert any(m.startswith(f"Eligibility prefilter: skipping 0/{len(eligible)}")
                   for m in messages)
        # Its own download filter and cache file name, and none of the
        # database's lines
        [fetch] = served.fetches
        assert fetch["tag"] == backtester._prefilter_cache_tag()
        assert not any(m.startswith("Pair database list") for m in messages)
        # The scheduled-close rules are read after the pairs are found
        rules = next(i for i, m in enumerate(messages) if m.startswith("Scheduled close: rules"))
        found = messages.index(f"Potential pairs: {len(expected)} time-series")
        assert found < rules


# ─── Contract A on a same-day settlement, end to end ─────────────────────────

def _rain_pair() -> list[dict]:
    """
    Two markets on two events that both settle YES on 5 March 2026.

    Their wording states 10 and 20 March 2026, and both closed at the same
    moment, so only the wording says which is contract A.

    Returns:
        list[dict]: The two records, the 10 March one first.
    """
    common = {"event_title": "Rain in Paris", "open_time": "2026-03-01T00:00:00Z",
              "close_time": "2026-03-05T12:00:00Z", "settlement": "2026-03-05T13:00:00Z"}
    return [_record("RAIN10", "KXRAINA-26MAR10", "Will it rain by March 10, 2026?", **common),
            _record("RAIN20", "KXRAINB-26MAR20", "Will it rain by March 20, 2026?", **common)]


def _write(listed: backtester.PotentialPairList, out: Path) -> pair_db.PairDataSummary:
    """
    Build a pair database from a list through pair_db.write_pair_data, with the list's six fields.

    Args:
        listed (backtester.PotentialPairList): The list.
        out (Path): Where the database goes.

    Returns:
        pair_db.PairDataSummary: What was written.
    """
    return pair_db.write_pair_data(
        listed.pairs, listed.candles_for, trades_for=listed.trades_for,
        later_links=listed.later_links,
        series_categories={"KXRAINA": ("Climate and Weather", ("Rain",)),
                           "KXRAINB": ("Climate and Weather", ("Rain",))},
        data_through=listed.data_through, out=out, provenance=listed.provenance)


class TestContractAOnASameDaySettlement:
    """A is the earlier stated deadline, whichever order the corpus gives the two."""

    @pytest.mark.parametrize("flip", [False, True])
    def test_a_is_the_earlier_stated_deadline(self, monkeypatch, tmp_path, db_start, flip):
        records = _rain_pair()[::-1] if flip else _rain_pair()
        _Served(monkeypatch, records, candles={m["ticker"]: _candles(m) for m in records})
        listed = backtester.potential_pairs(MagicMock(), MagicMock(), use_cache=True)
        [pair] = listed.pairs
        out = tmp_path / "pairs.sqlite"
        summary = _write(listed, out)
        assert summary.pairs == 1
        # The list hands the pair finder's order on unchanged, and only a
        # pair given B-first is counted as reordered
        assert summary.reordered == (pair.leg_1.ticker == "RAIN20")
        conn = pair_db.open_read_only(out)
        try:
            row = conn.execute("SELECT ticker_a, ticker_b, pair_paid FROM pairs").fetchone()
        finally:
            conn.close()
        assert tuple(row) == ("RAIN10", "RAIN20", 1)


# ─── Two cache files, and no candle list held ────────────────────────────────

class TestCacheFilesAndTheFill:
    """The two lists use two cache files, and the candle fill keeps no candles."""

    def test_the_two_download_filters_have_two_names(self, monkeypatch, db_start):
        served = _Served(monkeypatch, _corpus(0))
        backtester._prepare_candidates(MagicMock(), MagicMock(), _START, True, None)
        backtester.potential_pairs(MagicMock(), MagicMock(), use_cache=True)
        backtest_tag, database_tag = (f["tag"] for f in served.fetches)
        # The fetch names its cache file after the tag
        # (settled_markets_<start>_<tag>[_nomve].jsonl.gz), so two tags are
        # two files
        assert database_tag == config.PAIR_DATA_PREFILTER_TAG == "pair-data-v1"
        assert backtest_tag == backtester._prefilter_cache_tag()
        assert backtest_tag != database_tag

    def test_the_fill_holds_no_candle_list(self, monkeypatch):
        class _Candles(list):
            """A list that can be watched with a weak reference."""

        made: list[weakref.ref] = []

        def fetch(hist_client, ticker, open_ts, close_ts, use_cache=True, **endpoint):
            candles = _Candles([{"ts": open_ts}] if ticker != "EMPTY" else [])
            made.append(weakref.ref(candles))
            return candles

        monkeypatch.setattr(backtester, "fetch_candlesticks", fetch)
        requests = [backtester._CandleRequest(t, 0, 10, "", False)
                    for t in ("A", "B", "EMPTY", "C")]
        unserved = backtester._fill_candle_cache(MagicMock(), requests, True)
        gc.collect()
        # Only the names of the markets that got nothing are kept
        assert unserved == frozenset({"EMPTY"})
        assert len(made) == 4
        assert [ref() for ref in made] == [None] * 4

    def test_only_candles_inside_the_request_s_window_count(self, monkeypatch):
        # A saved file wider than the request is served whole; a market whose
        # file holds candles only outside the window counts as unserved, as a
        # file saved for just that window would (backtester._candles_in_window,
        # both ends inside)
        open_ts, close_ts = 100 * 3600, 200 * 3600
        served = {"START": [{"ts": open_ts - 3600}, {"ts": open_ts}],
                  "END": [{"ts": close_ts}, {"ts": close_ts + 3600}],
                  "BEFORE": [{"ts": open_ts - 7200}, {"ts": open_ts - 1}],
                  "AFTER": [{"ts": close_ts + 1}],
                  "NONE": []}

        def fetch(hist_client, ticker, open_, close, use_cache=True, **endpoint):
            assert (open_, close) == (open_ts, close_ts)
            return served[ticker]

        monkeypatch.setattr(backtester, "fetch_candlesticks", fetch)
        requests = [backtester._CandleRequest(t, open_ts, close_ts, "", False)
                    for t in served]
        assert backtester._fill_candle_cache(MagicMock(), requests, True) == frozenset(
            {"BEFORE", "AFTER", "NONE"})

    def test_a_worker_s_exception_reaches_the_caller(self, monkeypatch):
        def fetch(*_a, **_k):
            raise KeyError("a defect")

        monkeypatch.setattr(backtester, "fetch_candlesticks", fetch)
        with pytest.raises(KeyError):
            backtester._fill_candle_cache(
                MagicMock(), [backtester._CandleRequest("A", 0, 10, "", False)], True)

    def test_no_requests_ask_nothing(self, monkeypatch):
        monkeypatch.setattr(backtester, "fetch_candlesticks",
                            lambda *a, **k: pytest.fail("asked"))
        assert backtester._fill_candle_cache(MagicMock(), [], True) == frozenset()


class TestTheBacktestStillReadsTheCache:
    """The backtest's own candle request for a market still hits the cache after the fill."""

    def test_no_request_after_the_database_s_fill(self, monkeypatch, tmp_path):
        market = {"ticker": "LONG", "event_ticker": "KXLONG-1",
                  "open_time": "2025-11-01T00:00:00Z", "close_time": "2026-02-01T00:00:00Z",
                  "settlement_ts": "2026-02-01T00:00:00Z"}
        hours = range(_ts("2025-11-01T01:00:00Z"), _ts("2026-02-01T00:00:00Z") + 1, _HOUR)
        calls: list[tuple[int, int]] = []

        def endpoint(_client, path, **params):
            start, end = params["start_ts"], params["end_ts"]
            calls.append((start, end))
            body = {"candlesticks": [
                {"end_period_ts": t, "yes_ask": {"close": "0.40"},
                 "yes_bid": {"close": "0.38"}} for t in hours if start <= t <= end]}
            return SimpleNamespace(status=200, data=json.dumps(body).encode())

        monkeypatch.setattr(historical, "_CANDLES_DIR", tmp_path / "candles")
        monkeypatch.setattr(historical, "_signed_raw_get", endpoint)
        monkeypatch.setattr(historical.time, "sleep", lambda _s: None)
        # The database's request opens at its start day (2025-12-01 here),
        # the backtest's at its own later start day
        request = backtester._candle_request(
            "LONG", market, backtester._day_start_ts(date(2025, 12, 1)), None)
        assert backtester._fill_candle_cache(MagicMock(), [request], True) == frozenset()
        asked = len(calls)
        assert asked >= 1
        candles = backtester._fetch_candles_parallel(
            MagicMock(), {"LONG": market}, date(2026, 1, 1), True)
        assert len(calls) == asked
        assert candles["LONG"]


# ─── data_through ────────────────────────────────────────────────────────────

class TestDataThrough:
    """data_through is the corpus's own day, and the writer refuses anything after it."""

    @staticmethod
    def _provenance(assembled: str) -> historical.CorpusProvenance:
        """
        What a corpus file put together at one moment says about itself.

        Args:
            assembled (str): When it was put together, an ISO time with its
                offset.

        Returns:
            historical.CorpusProvenance: Freshly assembled at that time,
                under an archive cutoff of 1 February 2026.
        """
        return historical.CorpusProvenance(
            from_cache=False, assembled_at=datetime.fromisoformat(assembled),
            archive_cutoff=datetime(2026, 2, 1, tzinfo=UTC))

    def test_a_settlement_late_on_that_day_builds(self, monkeypatch, tmp_path, db_start):
        records = _rain_pair()
        records[1]["settlement_ts"] = "2026-03-10T23:59:59Z"
        _Served(monkeypatch, records, corpus_dir=tmp_path,
                provenance=self._provenance("2026-03-10T23:59:59+00:00"),
                candles={m["ticker"]: _candles(m) for m in records})
        listed = backtester.potential_pairs(MagicMock(), MagicMock(), use_cache=True)
        assert listed.data_through == date(2026, 3, 10)
        assert _write(listed, tmp_path / "pairs.sqlite").pairs == 1

    def test_with_no_record_of_it_the_day_is_read_after_the_fetch(self, monkeypatch,
                                                                 db_start):
        moments = [datetime(2026, 3, 10, 23, 59, tzinfo=UTC)]

        class _Clock(datetime):
            """backtester's clock, moved past midnight UTC by the fetch."""

            @classmethod
            def now(cls, tz=None):
                return moments[-1]

        monkeypatch.setattr(backtester, "datetime", _Clock)
        _Served(monkeypatch, _rain_pair(),
                after_fetch=lambda: moments.append(datetime(2026, 3, 11, 0, 1, tzinfo=UTC)))
        listed = backtester.potential_pairs(MagicMock(), MagicMock(), use_cache=True)
        assert listed.data_through == date(2026, 3, 11)


# ─── The contracts, the provenance and the candle reader ─────────────────────

class TestTheContracts:
    """Each contract is one PotentialLeg, read with the backtest's own readers."""

    def test_every_field_comes_from_the_backtest_s_readers(self, monkeypatch, db_start):
        historical._SERIES_CATEGORIES_CACHE.write_text(json.dumps({
            "fetched_at": "2020-01-01T00:00:00+00:00", "series": {},
            "fees": {"KXRAINA": ["quadratic_with_maker_fees", 0.5]}}))
        monkeypatch.setattr(config, "CONFIRMED_FEE_MULTIPLIERS", frozenset({1.0, 0.5}))
        records = _rain_pair()
        records[0]["subtitle"] = None
        records[0]["open_time"] = "2026-03-01T00:00:00.500000"   # no offset: read as UTC
        _Served(monkeypatch, records)
        [pair] = backtester.potential_pairs(MagicMock(), MagicMock(), use_cache=True).pairs
        legs = {leg.ticker: leg for leg in (pair.leg_1, pair.leg_2)}
        ten, twenty = legs["RAIN10"], legs["RAIN20"]
        assert (ten.event_ticker, ten.series, ten.event_title) == (
            "KXRAINA-26MAR10", "KXRAINA", "Rain in Paris")
        assert ten.subtitle is None and twenty.subtitle == ""
        assert (ten.stated_deadline, twenty.stated_deadline) == (
            date(2026, 3, 10), date(2026, 3, 20))
        assert ten.open_ts == _ts("2026-03-01T00:00:00+00:00")
        assert ten.close_ts == _ts("2026-03-05T12:00:00+00:00")
        assert ten.settlement_ts == _ts("2026-03-05T13:00:00+00:00")
        assert all(type(t) is int for t in (ten.open_ts, ten.close_ts, ten.settlement_ts))
        assert (ten.result, ten.fee_multiplier, twenty.fee_multiplier) == ("yes", 0.5, 1.0)

    def test_a_second_different_record_of_a_contract_reaches_the_writer(self, monkeypatch,
                                                                        db_start):
        # A corpus holding one ticker twice, worded differently: each record
        # gets its own leg, so the writer sees the two differ and refuses
        records = [_record(f"R{d}", f"KXR{d}-1", f"Rain falls by March {d}, 2026",
                           event_title="RAIN", close_time=f"2026-03-{d:02d}T00:00:00Z")
                   for d in (1, 10, 20)]
        _Served(monkeypatch, records)

        def extract(groups, *, same_event_ladders=None):
            by_ticker = {m["ticker"]: m for members in groups.values() for m in members}
            twin = dict(by_ticker["R1"], result="no")
            same = dict(by_ticker["R1"])
            return [(by_ticker["R1"], by_ticker["R10"], "rain", "key"),
                    (same, by_ticker["R20"], "rain", "key"),
                    (twin, by_ticker["R20"], "rain", "key")]

        monkeypatch.setattr(backtester, "_extract_pairs", extract)
        listed = backtester.potential_pairs(MagicMock(), MagicMock(), use_cache=True)
        first, equal, differing = (pair.leg_1 for pair in listed.pairs)
        assert equal is first
        assert differing is not first and differing.result == "no"


class TestTheProvenance:
    """The provenance holds exactly pair_db.PROVENANCE_KEYS, in the meta table's forms."""

    def test_every_fact_and_its_form(self, monkeypatch, tmp_path, db_start):
        records = _corpus(0)
        prov = historical.CorpusProvenance(
            from_cache=True, assembled_at=datetime(2026, 3, 30, 8, 15, 30, 250, tzinfo=UTC),
            archive_cutoff=datetime(2026, 2, 1, tzinfo=UTC))
        candles = {m["ticker"]: _candles(m, step=24) for m in records if m["ticker"] != "RA"}
        _Served(monkeypatch, records, corpus_dir=tmp_path, provenance=prov, candles=candles)
        listed = backtester.potential_pairs(MagicMock(), MagicMock(), use_cache=True)
        provenance = listed.provenance
        assert tuple(provenance) == pair_db.PROVENANCE_KEYS
        kept = [m for m in records if backtester._could_ever_pair(m)]
        eligible = [m for m in kept if backtester._could_pair_exactly(m)]
        groups = backtester._group_by_normalized_title(copy.deepcopy(eligible))
        tickers = {leg.ticker for p in listed.pairs for leg in (p.leg_1, p.leg_2)}
        assert provenance == {
            "grouped_records": sum(len(v) for v in groups.values()),
            "corpus_file": f"settled_markets_{_START.isoformat()}_pair-data-v1.jsonl.gz",
            "corpus_assembled_at": "2026-03-30T08:15:30Z",
            "archive_cutoff": "2026-02-01T00:00:00Z",
            "corpus_records": len(kept),
            "eligible_records": len(eligible),
            "groups": len(groups),
            "potential_pairs": len(listed.pairs),
            "candle_fill_failures": 1 if "RA" in tickers else 0,
        }
        assert "RA" in tickers
        assert listed.data_through == date(2026, 3, 30)
        # Not vacuous, and every count a distinct fact
        assert len(kept) < len(records) and len(eligible) < len(kept)
        assert provenance["grouped_records"] < len(eligible)


class TestTheCandleReader:
    """candles_for reads the cache back with the fill's own request."""

    def _listed(self, monkeypatch, candles):
        records = _rain_pair()
        served = _Served(monkeypatch, records, candles=candles)
        listed = backtester.potential_pairs(MagicMock(), MagicMock(), use_cache=False)
        return served, listed

    def test_the_same_request_as_the_fill_and_the_raw_candles(self, monkeypatch, db_start):
        candles = {m["ticker"]: _candles(m) for m in _rain_pair()}
        served, listed = self._listed(monkeypatch, candles)
        fill = {call[0]: call for call in served.candle_calls}
        assert {call[3] for call in served.candle_calls} == {False}
        served.candle_calls.clear()
        read = listed.candles_for("RAIN10")
        [call] = served.candle_calls
        # Same window and endpoint, reading the cache the fill wrote
        assert call[:3] == fill["RAIN10"][:3] and call[4] == fill["RAIN10"][4]
        assert call[3] is True
        assert read == candles["RAIN10"] and "yes_bid_close" in read[0]
        window_open = backtester._day_start_ts(_START)
        assert call[1] == max(window_open, _ts("2026-03-01T00:00:00+00:00"))
        assert call[2] == _ts("2026-03-05T12:00:00+00:00") + 86_400
        assert call[4] == {"series": "KXRAINA", "live_first": False}

    def test_a_wider_cached_file_is_trimmed_to_the_window(self, monkeypatch, db_start):
        records = _rain_pair()
        candles = {m["ticker"]: _candles(m) for m in records}
        _served, listed = self._listed(monkeypatch, candles)
        early = {"ts": _ts("2025-12-31T23:00:00+00:00"), "yes_ask_close": 0.5}
        monkeypatch.setattr(backtester, "fetch_candlesticks",
                            lambda *a, **k: [early, *candles["RAIN10"]])
        assert listed.candles_for("RAIN10") == candles["RAIN10"]

    def test_none_for_no_candles_an_error_or_an_unknown_contract(self, monkeypatch, db_start):
        _served, listed = self._listed(monkeypatch, {})
        assert listed.candles_for("RAIN10") is None
        assert listed.candles_for("NOT-LISTED") is None
        candles = {m["ticker"]: _candles(m) for m in _rain_pair()}
        _served, listed = self._listed(monkeypatch, candles)
        # A cache read that comes back empty, or raises
        monkeypatch.setattr(backtester, "fetch_candlesticks", lambda *a, **k: [])
        assert listed.candles_for("RAIN10") is None
        monkeypatch.setattr(backtester, "fetch_candlesticks",
                            lambda *a, **k: (_ for _ in ()).throw(OSError("disk")))
        assert listed.candles_for("RAIN10") is None

    def test_a_contract_the_fill_got_nothing_for_is_never_asked_for_again(
            self, monkeypatch, db_start):
        # Only RAIN20 is served: the fill asks once for each contract, and
        # the writer's reads of RAIN10, however many, ask Kalshi nothing
        records = _rain_pair()
        served, listed = self._listed(monkeypatch, {"RAIN20": _candles(records[1])})
        assert sorted(call[0] for call in served.candle_calls) == ["RAIN10", "RAIN20"]
        assert listed.provenance["candle_fill_failures"] == 1
        served.candle_calls.clear()
        for _ in range(3):
            assert listed.candles_for("RAIN10") is None
        assert served.candle_calls == []
        # A contract the fill did serve is read back from the cache as usual
        assert listed.candles_for("RAIN20") == _candles(records[1])
        assert [call[0] for call in served.candle_calls] == ["RAIN20"]


class TestTheTradeReader:
    """The trades cache is filled before the writer reads, and trades_for only reads it."""

    @staticmethod
    def _kalshi(monkeypatch, trades: dict[str, list[tuple]], volumes: dict[str, str],
                cutoff: str = "2026-01-01T00:00:00Z") -> list[tuple]:
        """
        Answer the market records, the trades and the trades cutoff.

        Args:
            monkeypatch: pytest's patcher.
            trades (dict[str, list[tuple]]): Each market's trades as (time,
                contracts, side), in the order given.
            volumes (dict[str, str]): Each market's own total volume.
            cutoff (str): When Kalshi's trades archive ends.

        Returns:
            list[tuple]: Filled with (path, tickers) for every request.
        """
        asked: list[tuple] = []

        def get(client, path, **params):
            asked.append((path.rsplit("/v2", 1)[-1], params.get("tickers") or params.get("ticker")))
            if path.endswith("/historical/cutoff"):
                return {"trades_created_ts": cutoff}
            if path.endswith("/trades"):
                ticker = params["ticker"]
                return {"cursor": "", "trades": [
                    {"trade_id": f"{ticker}-{i}", "created_time": when, "count_fp": size,
                     "yes_price_dollars": "0.3000", "no_price_dollars": "0.7000",
                     "taker_outcome_side": side}
                    for i, (when, size, side) in enumerate(trades.get(ticker, []))]}
            return {"cursor": "", "markets": [
                {"ticker": ticker, "status": "finalized", "volume_fp": volume}
                for ticker, volume in volumes.items() if ticker in params["tickers"]]}

        monkeypatch.setattr(market_details, "_get", get)
        monkeypatch.setattr(market_details, "_pause", lambda: None)
        return asked

    _TRADES = {"RAIN10": [("2026-03-02T10:00:00Z", "3.00", "yes"),
                          ("2026-03-02T09:00:00Z", "2.50", "no")]}

    def _listed(self, monkeypatch):
        """
        Build the list for the two rain markets.

        Args:
            monkeypatch: pytest's patcher.

        Returns:
            backtester.PotentialPairList: The list.
        """
        records = _rain_pair()
        _Served(monkeypatch, records, candles={m["ticker"]: _candles(m) for m in records})
        return backtester.potential_pairs(MagicMock(), MagicMock(), use_cache=True)

    def test_trades_that_add_up_are_cached_and_read_back(self, monkeypatch, db_start, caplog):
        caplog.set_level(logging.INFO)
        asked = self._kalshi(monkeypatch, self._TRADES, {"RAIN10": "5.50", "RAIN20": "9.00"})
        listed = self._listed(monkeypatch)
        asked.clear()
        assert listed.trades_for("RAIN10") == [
            (_ts("2026-03-02T09:00:00+00:00") * 1_000, 0.3, 2.5, "no"),
            (_ts("2026-03-02T10:00:00+00:00") * 1_000, 0.3, 3.0, "yes")]
        # RAIN20's trades (none) do not add up to its 9 contracts: not known in full
        assert listed.trades_for("RAIN20") is None
        assert listed.trades_for("NOT-LISTED") is None
        # Reading back asks Kalshi nothing
        assert asked == []
        [warning] = [r for r in caplog.records if r.levelno == logging.WARNING
                     and r.getMessage().startswith("Pair database list: the trades of")]
        assert "the trades of 1 of 2 markets are not known in full (first: RAIN20)" in (
            warning.getMessage())
        assert any(m.startswith("Pair database list: trades cached for 1 of 2 markets, in ")
                   for m in caplog.messages)

    def test_a_cached_market_is_not_asked_for_again(self, monkeypatch, db_start):
        volumes = {"RAIN10": "5.50", "RAIN20": "0.00"}
        asked = self._kalshi(monkeypatch, self._TRADES, volumes)
        assert self._listed(monkeypatch).trades_for("RAIN20") == []
        assert any(path.endswith("/trades") for path, _ in asked)
        asked.clear()
        listed = self._listed(monkeypatch)
        assert asked == []
        assert len(listed.trades_for("RAIN10")) == 2

    def test_a_damaged_trades_file_is_read_from_kalshi_again(self, monkeypatch, db_start):
        asked = self._kalshi(monkeypatch, self._TRADES, {"RAIN10": "5.50", "RAIN20": "0.00"})
        before = self._listed(monkeypatch).trades_for("RAIN10")
        backtester.market_details._trades_path("RAIN10").write_bytes(b"not a gzip file")
        asked.clear()
        assert self._listed(monkeypatch).trades_for("RAIN10") == before
        assert {ticker for path, ticker in asked if path.endswith("/trades")} == {"RAIN10"}

    @pytest.mark.parametrize(("cutoff", "first"), [
        ("2026-04-01T00:00:00Z", "/historical/trades"), ("2026-03-01T00:00:00Z", "/markets/trades")])
    def test_the_endpoint_asked_first_follows_the_trades_cutoff(self, monkeypatch, db_start,
                                                                cutoff, first):
        # Both markets settled on 5 March 2026
        asked = self._kalshi(monkeypatch, self._TRADES, {"RAIN10": "5.50", "RAIN20": "0.00"},
                             cutoff)
        self._listed(monkeypatch)
        assert {path for path, _ in asked if path.endswith("/trades")} == {first}

    def test_the_trades_reach_the_database(self, monkeypatch, db_start, tmp_path):
        trades = {"RAIN10": [(f"2026-03-02T0{h}:00:00Z", "1.00", "yes") for h in range(5)],
                  "RAIN20": [(f"2026-03-02T0{h}:00:00Z", "1.00", "no") for h in range(5)]}
        self._kalshi(monkeypatch, trades, {"RAIN10": "5.00", "RAIN20": "5.00"})
        path = tmp_path / "db.sqlite"
        _write(self._listed(monkeypatch), path)
        conn = pair_db.open_read_only(path)
        try:
            [row] = conn.execute("SELECT DISTINCT a_net_buying_1w, b_net_buying_1w, "
                                 "net_buying_diff_1w FROM snapshots "
                                 "WHERE a_net_buying_1w IS NOT NULL").fetchall()
        finally:
            conn.close()
        assert row == (1.0, -1.0, -2.0)


class TestLaterDeadlinesLiveAndStored:
    """A live run finds the contracts at later deadlines the pair database compares with."""

    @staticmethod
    def _stored(records: list[dict]) -> dict[str, list[tuple[str, date]]]:
        """
        Say which later contracts the database's writer uses for each contract.

        Args:
            records (list[dict]): The settled markets.

        Returns:
            dict[str, list[tuple[str, date]]]: Contract to the later ones
                with their stated deadlines, nearest first.
        """
        listed = backtester.potential_pairs(MagicMock(), MagicMock(), use_cache=True)
        left_out = dict.fromkeys(pair_db.LEFT_OUT_KEYS, 0)
        ordered = pair_db._ordered_pairs([*listed.pairs, *listed.later_links], left_out)
        # Gathered long after every deadline, so none is left out as too recent
        later = pair_db._later_deadlines(ordered, date(2027, 6, 1))
        return {ticker: [(leg.ticker, leg.stated_deadline) for leg in legs]
                for ticker, legs in later.items()}

    @staticmethod
    def _live(records: list[dict]) -> dict[str, list[tuple[str, date]]]:
        """
        Say which later contracts a live run finds for each of the same markets.

        Args:
            records (list[dict]): The settled markets, read as open ones.

        Returns:
            dict[str, list[tuple[str, date]]]: The same shape as _stored's.
        """
        markets = [SimpleNamespace(ticker=m["ticker"], event_ticker=m["event_ticker"],
                                   title=m["title"], subtitle=m["subtitle"],
                                   _event_title=m["event_title"]) for m in records]
        groups = scanner.markets_by_question(markets)
        found = {m.ticker: scanner.same_question_later(m, groups) for m in markets}
        return {ticker: [(other.ticker, day) for other, day in later]
                for ticker, later in found.items() if later}

    @pytest.mark.parametrize("seed", range(4))
    @pytest.mark.parametrize("ladders", [True, False])
    def test_both_find_the_same_contracts(self, monkeypatch, db_start, seed, ladders):
        monkeypatch.setattr(backtester, "TIME_SERIES_SAME_EVENT_LADDERS", ladders)
        monkeypatch.setattr(scanner, "TIME_SERIES_SAME_EVENT_LADDERS", ladders)
        # Every close within a few days, as the backtest pairs two events only
        # when their recorded closes are within a month of each other too
        records = [{**m, "close_time": f"2026-03-{1 + i % 9:02d}T00:00:00Z",
                    "settlement_ts": f"2026-03-{1 + i % 9:02d}T00:00:00Z"}
                   for i, m in enumerate(_corpus(seed)) if m["title"]]
        _Served(monkeypatch, records)
        stored = self._stored(records)
        assert self._live(records) == stored
        # Enough of them, on two events and (switched on) on one
        pairs = [(a, b) for a, later in stored.items() for b, _day in later]
        events = {m["ticker"]: m["event_ticker"] for m in records}
        one_event = sum(events[a] == events[b] for a, b in pairs)
        assert len(pairs) - one_event > 20 and (one_event > 0) is ladders

    @pytest.mark.parametrize("seed", range(4))
    @pytest.mark.parametrize("ladders", [True, False])
    def test_both_find_the_same_contracts_a_month_apart(self, monkeypatch, db_start, seed,
                                                        ladders):
        # Deadlines on the last day of each month and beside it, so many are
        # 30, 31 or 32 days apart, on one event, on two events of one series
        # and on two series
        monkeypatch.setattr(backtester, "TIME_SERIES_SAME_EVENT_LADDERS", ladders)
        monkeypatch.setattr(scanner, "TIME_SERIES_SAME_EVENT_LADDERS", ladders)
        rng = random.Random(seed)
        days = [date(2026, 1, 30), date(2026, 1, 31), date(2026, 3, 1), date(2026, 3, 2),
                date(2026, 3, 31), date(2026, 4, 1), date(2026, 4, 30), date(2026, 5, 1),
                date(2026, 5, 31), date(2026, 6, 1)]
        records = []
        for i in range(60):
            day = rng.choice(days)
            records.append(_record(
                f"M{seed}-{i}", f"KX{rng.choice('AB')}SER-{rng.randint(1, 3)}",
                f"Will X happen by {day:%B} {day.day}, 2026?",
                event_title=rng.choice(["X", "X in 2026"]),
                close_time=f"{day.isoformat()}T12:00:00Z"))
        _Served(monkeypatch, records)
        stored = self._stored(records)
        live = self._live(records)
        # The database compares with a later contract only for one that is
        # contract B or A of some pair, the only ones it ever looks up
        listed = backtester.potential_pairs(MagicMock(), MagicMock(), use_cache=True)
        paired = {leg.ticker for pair in listed.pairs for leg in (pair.leg_1, pair.leg_2)}
        assert {t: found for t, found in live.items() if t in paired} == stored
        stated = {leg.ticker: leg.stated_deadline
                  for pair in (*listed.pairs, *listed.later_links)
                  for leg in (pair.leg_1, pair.leg_2)}
        gaps = {(day - stated[ticker]).days for ticker, later in stored.items()
                for _other, day in later}
        assert {30, 31} <= gaps and max(gaps) == config.LATER_DEADLINE_MAX_GAP_DAYS == 31

    def test_the_order_and_the_thirty_one_day_limit(self):
        def market(ticker, day, event=None):
            """A market of the Alice question at one deadline."""
            return SimpleNamespace(ticker=ticker, event_ticker=event or f"KX{ticker}-1",
                                   title=f"Will Alice resign by {day}, 2026?", subtitle="",
                                   _event_title="ALICE")

        first = market("A", "March 1")
        others = [market("TOOFAR", "April 2"), market("N31", "April 1"),
                  market("Z", "March 20"), market("M", "March 31"),
                  market("Y", "March 20"), market("SAME", "March 1"),
                  market("EARLIER", "February 20")]
        unread = SimpleNamespace(ticker="N", event_ticker="KXN-1", subtitle="",
                                 title="Will Alice resign soon?", _event_title="ALICE")
        groups = scanner.markets_by_question([*others, unread, first])
        assert [(m.ticker, day) for m, day in scanner.same_question_later(first, groups)] == [
            ("Y", date(2026, 3, 20)), ("Z", date(2026, 3, 20)), ("M", date(2026, 3, 31)),
            ("N31", date(2026, 4, 1))]
        assert scanner.same_question_later(unread, groups) == []
        assert scanner.same_question_later(first, {}) == []


class TestALaterDeadlineThirtyOneDaysOn:
    """A contract 31 days after contract B is compared with, and is never a pair of its own."""

    @staticmethod
    def _records(third: str = "2026-05-01", closes: str | None = None) -> list[dict]:
        """
        Three rain markets on three series: 1 March, 31 March and a third day.

        Args:
            third (str): The third one's stated deadline, as YYYY-MM-DD.
            closes (str | None): The day it closes on; its deadline by default.

        Returns:
            list[dict]: The records, all open from 1 February 2026.
        """
        def rain(ticker, series, day, closed):
            """One rain market by its ticker, series, deadline and closing day."""
            return _record(ticker, f"{series}-1", f"Will it rain by {day:%B} {day.day}, 2026?",
                           open_time="2026-02-01T00:00:00Z",
                           close_time=f"{closed}T12:00:00Z")

        last = date.fromisoformat(third)
        return [rain("RA", "KXRAINA", date(2026, 3, 1), "2026-03-01"),
                rain("RB", "KXRAINB", date(2026, 3, 31), "2026-03-31"),
                rain("RC", "KXRAINC", last, closes or third)]

    def _listed(self, monkeypatch, records):
        """
        Build the pair database's list for some records, recording what is read.

        Args:
            monkeypatch: pytest's patcher.
            records (list[dict]): The settled markets.

        Returns:
            tuple: The list, the stubbed reads, and the tickers whose trades
                were asked for.
        """
        served = _Served(monkeypatch, records, candles={m["ticker"]: _candles(m)
                                                        for m in records})
        asked: list[str] = []
        monkeypatch.setattr(backtester, "_fill_trades_cache",
                            lambda client, settled: asked.extend(settled) or 0)
        return (backtester.potential_pairs(MagicMock(), MagicMock(), use_cache=True),
                served, sorted(asked))

    def test_it_reaches_the_database_and_is_no_pair(self, monkeypatch, tmp_path, db_start):
        listed, served, asked = self._listed(monkeypatch, self._records())
        assert _pair_tickers(listed.pairs) == [frozenset({"RA", "RB"})]
        assert [(link.leg_1.ticker, link.leg_2.ticker) for link in listed.later_links] == [
            ("RB", "RC")]
        # Its prices are read, and its trades are not: nothing reads those
        assert {ticker for ticker, *_ in served.candle_calls} == {"RA", "RB", "RC"}
        assert asked == ["RA", "RB"]
        # Gathered 14 days or more after the third deadline, so it counts
        path = tmp_path / "db.sqlite"
        _write(dataclasses.replace(listed, data_through=date(2026, 5, 20)), path)
        conn = pair_db.open_read_only(path)
        try:
            assert conn.execute("SELECT ticker_a, ticker_b, gap_days FROM pairs").fetchall() == [
                ("RA", "RB", 30)]
            assert conn.execute("SELECT ticker FROM contracts ORDER BY ticker").fetchall() == [
                ("RA",), ("RB",)]
            filled, = conn.execute("SELECT COUNT(gap_over_neighbour_pace) "
                                   "FROM snapshots").fetchone()
        finally:
            conn.close()
        assert filled > 0

    def test_it_waits_for_its_own_deadline_like_any_other(self, monkeypatch, tmp_path, db_start):
        # 13 days after the third deadline is a day too soon: a contract in the
        # database that early may be there only because its event happened
        listed, _served, _asked = self._listed(monkeypatch, self._records())
        path = tmp_path / "db.sqlite"
        _write(dataclasses.replace(listed, data_through=date(2026, 5, 14)), path)
        conn = pair_db.open_read_only(path)
        try:
            filled, = conn.execute("SELECT COUNT(gap_over_neighbour_pace) "
                                   "FROM snapshots").fetchone()
        finally:
            conn.close()
        assert filled == 0

    @pytest.mark.parametrize(("third", "closes", "links"), [
        ("2026-04-30", None, 0),          # 30 days on: a pair of its own already
        ("2026-05-01", None, 1),          # 31 days
        ("2026-05-02", None, 0),          # 32 days: too far
        ("2026-05-01", "2026-05-02", 1),  # closed 32 days after contract B
        ("2026-05-01", "2026-05-03", 0),  # closed 33 days after it
    ])
    def test_the_limit(self, monkeypatch, db_start, third, closes, links):
        listed, _served, _asked = self._listed(monkeypatch, self._records(third, closes))
        assert len(listed.later_links) == links
        assert len(listed.pairs) == (2 if third == "2026-04-30" else 1)

    def test_a_contract_in_no_pair_is_given_none(self, monkeypatch, db_start):
        # Without the 1 March market nothing is a pair, so nothing is compared
        listed, served, _asked = self._listed(monkeypatch, self._records()[1:])
        assert (listed.pairs, listed.later_links) == ((), ())
        assert served.candle_calls == []

    def test_a_contract_in_no_pair_is_given_none_beside_one_that_is(self, monkeypatch, db_start):
        # RX shares the question and is 31 days before RY, but closed so much
        # earlier than every other market that it is in no pair
        def rain(ticker, day, closed):
            """One rain market on a series of its own, by its deadline and closing day."""
            return _record(ticker, f"KX{ticker}-1", f"Will it rain by {day:%B} {day.day}, 2026?",
                           open_time="2026-01-02T00:00:00Z", close_time=f"{closed}T12:00:00Z")

        records = [rain("RX", date(2026, 3, 31), "2026-03-30"),
                   rain("RY", date(2026, 5, 1), "2026-05-01"),
                   rain("RZ", date(2026, 5, 20), "2026-05-20")]
        listed, _served, _asked = self._listed(monkeypatch, records)
        assert _pair_tickers(listed.pairs) == [frozenset({"RY", "RZ"})]
        assert listed.later_links == ()

    def test_missing_candles_of_a_compared_contract_never_stop_a_rebuild(self, monkeypatch,
                                                                         db_start):
        # RC is in no pair, so a rebuild that got no candles for it loses no
        # pair: only the pairs' own contracts count as failures
        records = self._records()
        _Served(monkeypatch, records, candles={m["ticker"]: _candles(m) for m in records[:2]})
        monkeypatch.setattr(backtester, "_fill_trades_cache", lambda client, settled: 0)
        listed = backtester.potential_pairs(MagicMock(), MagicMock(), use_cache=True)
        assert [link.leg_2.ticker for link in listed.later_links] == ["RC"]
        assert listed.candles_for("RC") is None
        assert listed.provenance["candle_fill_failures"] == 0
        assert backtest._unbuildable_reason(listed) is None

    def test_a_compared_contract_is_checked_like_any_other(self, monkeypatch, tmp_path,
                                                           db_start):
        listed, _served, _asked = self._listed(monkeypatch, self._records())
        [link] = listed.later_links
        ready = dataclasses.replace(listed, data_through=date(2026, 5, 20))
        # Settled after the data was gathered: a broken record, so no database
        broken = dataclasses.replace(link, leg_2=dataclasses.replace(
            link.leg_2, settlement_ts=_ts("2026-06-01T00:00:00Z")))
        with pytest.raises(pair_db.PairDataError, match="RC's settlement_ts"):
            _write(dataclasses.replace(ready, later_links=(broken,)), tmp_path / "a.sqlite")
        # One the writer cannot use is passed over, and is no pair left out
        unusable = dataclasses.replace(link, leg_2=dataclasses.replace(link.leg_2, result=""))
        summary = _write(dataclasses.replace(ready, later_links=(unusable,)),
                         tmp_path / "b.sqlite")
        assert summary.pairs == 1 and set(summary.left_out.values()) == {0}

    def test_the_pair_limit_is_still_thirty_days(self):
        # The wider limit is for one model input; what may be bought is not wider
        assert config.MAX_DEADLINE_GAP_DAYS == 30
        assert config.LATER_DEADLINE_MAX_GAP_DAYS == config.MAX_DEADLINE_GAP_DAYS + 1
        assert scanner.cross_event_deadline_check(
            date(2026, 3, 31), date(2026, 5, 1), True) == scanner.REFUSED_STATED_GAP


class TestTheLogLines:
    """Each of the list's own lines says it is the pair database's list."""

    def test_the_lines(self, monkeypatch, caplog, db_start):
        records = _corpus(0)
        _Served(monkeypatch, records)
        with caplog.at_level(logging.INFO):
            listed = backtester.potential_pairs(MagicMock(), MagicMock(), use_cache=True)
        messages = caplog.messages
        own = [m for m in messages if m.startswith("Pair database list")]
        assert own[0].startswith(f"Pair database list: reading every market settled since "
                                 f"{_START}, through the download filter pair-data-v1")
        provenance = listed.provenance
        assert (f"Pair database list: {provenance['corpus_records']} settled markets read "
                f"from a list held in memory; {provenance['eligible_records']} of them") in (
            own[1])
        assert (f"Pair database list: {provenance['groups']} groups of two or more markets "
                f"({provenance['grouped_records']} markets) — pairs form only inside a "
                "group") in own
        assert f"Pair database list: {len(listed.pairs)} potential time-series pairs" in own
        assert any(m.startswith(f"Pair database list: candle cache filled for "
                                f"{len({leg.ticker for p in listed.pairs for leg in (p.leg_1, p.leg_2)})} markets in ")
                   for m in own)
        # The fill's progress line, indented like the backtest's own
        # progress lines
        assert any(m.startswith("  Pair database list: candle cache progress: ")
                   for m in messages)
        # None of the backtest's own lines
        for backtest_line in ("Potential pairs:", "Groups of two or more markets:",
                              "Groupable subset:", "Markets to analyze:",
                              "Eligibility prefilter:"):
            assert not any(m.startswith(backtest_line) for m in messages), backtest_line
