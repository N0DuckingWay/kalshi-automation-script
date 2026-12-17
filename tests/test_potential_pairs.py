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
    candles for; the log lines each say they are the pair database's list;
    and importing pair_db, which the backtester imports, loads no package
    module the backtester does not load anyway but pair_db and
    pair_features. Offline: the settled-market fetch, the event fee reads
    and the candle reads are stubbed.

Dependencies:
    Imports backtester, config, historical and pair_db from the package,
    and pytest; one test starts a fresh Python process to see what an
    import loads.

Notes:
    backtester.PAIR_DATA_START_DATE is the module's own copy of
    config.PAIR_DATA_START_DATE (bound at import), so the tests patch it
    there. The conftest guards keep the event caches and the pair database
    file under each test's tmp_path, but nothing there redirects the candle
    cache (historical._CANDLES_DIR) or the folder the settled-market files
    are written to (historical.CACHE_DIR). So every test here either stubs
    backtester.fetch_all_settled_markets and backtester.fetch_candlesticks
    (through _Served or its own stub) or points historical._CANDLES_DIR at
    its tmp_path itself, and _Served writes a settled-market file only into
    the folder a test hands it.
"""
import ast
import copy
import gc
import json
import logging
import random
import subprocess
import sys
import weakref
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from kalshi_betting import backtester, config, historical, pair_db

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
              prefilter_tag):
        """
        Serve the records the download filter keeps, as fresh copies.

        Args:
            hist_client: Unused.
            live_client: Unused.
            start_date (date): Recorded.
            use_cache (bool): Unused.
            prefilter: The download filter, applied to each record.
            prefilter_tag (str): Recorded.

        Returns:
            list[dict] | historical.SettledCorpus: The kept records.
        """
        self.fetches.append({"start_date": start_date, "tag": prefilter_tag,
                             "prefilter": prefilter})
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
    Build a pair database from a list through pair_db.write_pair_data, with the list's four fields.

    Args:
        listed (backtester.PotentialPairList): The list.
        out (Path): Where the database goes.

    Returns:
        pair_db.PairDataSummary: What was written.
    """
    return pair_db.write_pair_data(
        listed.pairs, listed.candles_for,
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

    def test_the_corpus_order_reaches_the_writer_both_ways(self, monkeypatch, db_start):
        # The premise of the test above: with equal closes the pair finder
        # keeps the corpus's order, so one of the two runs hands B first
        firsts = set()
        for records in (_rain_pair(), _rain_pair()[::-1]):
            _Served(monkeypatch, records)
            [pair] = backtester.potential_pairs(MagicMock(), MagicMock(),
                                                use_cache=True).pairs
            firsts.add(pair.leg_1.ticker)
        assert firsts == {"RAIN10", "RAIN20"}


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

    def test_a_record_timed_on_the_next_day_is_refused(self, monkeypatch, tmp_path, db_start):
        records = _rain_pair()
        records[1]["settlement_ts"] = "2026-03-11T00:00:00Z"
        _Served(monkeypatch, records, corpus_dir=tmp_path,
                provenance=self._provenance("2026-03-10T23:59:59+00:00"),
                candles={m["ticker"]: _candles(m) for m in records})
        listed = backtester.potential_pairs(MagicMock(), MagicMock(), use_cache=True)
        out = tmp_path / "pairs.sqlite"
        with pytest.raises(pair_db.PairDataError):
            _write(listed, out)
        assert not out.exists()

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

    def test_one_object_per_contract(self, monkeypatch, db_start):
        # Three rungs on three events: each contract is in two pairs
        records = [_record(f"R{d}", f"KXR{d}-1", f"Rain falls by March {d}, 2026",
                           event_title="RAIN", close_time=f"2026-03-{d:02d}T00:00:00Z")
                   for d in (1, 10, 20)]
        _Served(monkeypatch, records)
        listed = backtester.potential_pairs(MagicMock(), MagicMock(), use_cache=True)
        assert len(listed.pairs) == 3
        by_ticker: dict[str, set[int]] = {}
        for pair in listed.pairs:
            for leg in (pair.leg_1, pair.leg_2):
                by_ticker.setdefault(leg.ticker, set()).add(id(leg))
        assert by_ticker.keys() == {"R1", "R10", "R20"}
        assert all(len(ids) == 1 for ids in by_ticker.values())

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

    def test_a_contract_with_no_event_ticker_leaves_its_pairs_out(self, monkeypatch,
                                                                  caplog, db_start):
        # The pair finder refuses such a pair itself (it reads a missing event
        # ticker as one series with the other leg), so it is handed one here
        records = [_record(f"R{d}", f"KXR{d}-1", f"Rain falls by March {d}, 2026",
                           event_title="RAIN", close_time=f"2026-03-{d:02d}T00:00:00Z")
                   for d in (1, 10, 20)]
        _Served(monkeypatch, records)

        def extract(groups, *, same_event_ladders=None):
            by_ticker = {m["ticker"]: m for members in groups.values() for m in members}
            by_ticker["R1"]["event_ticker"] = None
            return [(by_ticker[a], by_ticker[b], "rain", "rain | rain falls by")
                    for a, b in (("R1", "R10"), ("R10", "R20"), ("R1", "R20"))]

        monkeypatch.setattr(backtester, "_extract_pairs", extract)
        with caplog.at_level(logging.WARNING):
            listed = backtester.potential_pairs(MagicMock(), MagicMock(), use_cache=True)
        assert _pair_tickers(listed.pairs) == [frozenset({"R10", "R20"})]
        assert listed.provenance["potential_pairs"] == 1
        assert ("Pair database list: 2 potential pairs left out because a contract has no "
                "ticker or no event ticker") in caplog.messages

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

    def test_a_list_held_in_memory_leaves_the_file_facts_empty(self, monkeypatch, db_start):
        _Served(monkeypatch, _rain_pair())
        provenance = backtester.potential_pairs(MagicMock(), MagicMock(),
                                                use_cache=True).provenance
        assert {k: provenance[k] for k in ("corpus_file", "corpus_assembled_at",
                                           "archive_cutoff")} == dict.fromkeys(
            ("corpus_file", "corpus_assembled_at", "archive_cutoff"), "")
        assert all(isinstance(v, (str, int)) and not isinstance(v, bool)
                   for v in provenance.values())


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


# ─── The import chain ────────────────────────────────────────────────────────

def _package_modules_loaded_by(*names: str) -> set[str]:
    """
    The package modules importing some modules loads, in a fresh Python process.

    Args:
        *names (str): The modules' names inside the package, such as
            "pair_db"; all are imported in the one process.

    Returns:
        set[str]: Every kalshi_betting module the imports left loaded, the
            package itself included.
    """
    root = str(Path(backtester.__file__).parent.parent)
    imports = "; ".join(f"import kalshi_betting.{name}" for name in names)
    code = (f"import sys, json; sys.path.insert(0, {root!r}); {imports}; "
            "print(json.dumps(sorted(m for m in sys.modules "
            "if m == 'kalshi_betting' or m.startswith('kalshi_betting.'))))")
    done = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True,
                          text=True, check=True)
    return set(json.loads(done.stdout.strip().splitlines()[-1]))


def _backtester_own_imports() -> set[str]:
    """
    The package modules backtester.py imports itself, read from its source.

    Returns:
        set[str]: The names, inside the package, of every module its
            top-level relative imports name (from .x import ... and
            from . import x).
    """
    tree = ast.parse(Path(backtester.__file__).read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.level == 1:
            names |= {node.module} if node.module else {a.name for a in node.names}
    return names


class TestTheImportChain:
    """The backtester's import of pair_db brings in pair_db and pair_features, and nothing else."""

    def test_importing_pair_db_loads_only_what_the_backtester_loads_anyway(self):
        loaded = _package_modules_loaded_by("pair_db")
        # pair_db's whole chain, exactly: a new import anywhere in it changes
        # this set and fails here, so it is made on purpose
        assert loaded == {
            "kalshi_betting", "kalshi_betting._http", "kalshi_betting.auth",
            "kalshi_betting.config", "kalshi_betting.historical",
            "kalshi_betting.memory_use", "kalshi_betting.pair_db",
            "kalshi_betting.pair_features", "kalshi_betting.scanner"}
        # Every module of that chain but pair_db and pair_features is loaded
        # by the backtester's other imports (historical, with scanner, auth
        # and _http behind it, config and memory_use among them), so those
        # two are all its import of pair_db adds
        own = _backtester_own_imports()
        assert "pair_db" in own and {"historical", "config", "memory_use"} <= own
        without_pair_db = _package_modules_loaded_by(*sorted(own - {"pair_db"}))
        assert loaded - {"kalshi_betting.pair_db", "kalshi_betting.pair_features"} \
            <= without_pair_db
        assert "kalshi_betting.backtester" not in loaded
