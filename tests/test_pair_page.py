"""
File: test_pair_page.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Tests for pair_page.py, the Pairs page, on the test pair database
    (tests/pair_data_fixture.py) and on small databases written here for the
    cases it does not hold. The build: the page's head, title, Terms link and
    sections in order, Plotly from the CDN with its pinned hash and no script
    of the page's own, nothing a Plotly older than the page's own copy cannot
    read, the default paths read when called, the forecast line drawn only
    for a usable k and equal to the bot's own forecast, a page path that
    is the pair database refused, and a second build replacing the first.
    Each section against numbers worked out here from the test database's own
    contracts, pairs and hourly rows (never read back from the page): the
    Overview's opening paragraph, facts and count tables, who pays by
    category, deadline gap, mid spread and hours to the deadline, the four
    spread charts and the width chart, the categories and tags, and the
    months. The sample of hourly rows (TestSample): K, the rule that picks a
    row, the same sample every time, NULL as NaN, one pass over the hourly
    table, and each section that reads it saying how many rows it read and K.
    The sections that read the sample: the boxes of Movement and of Volume
    and open interest against numpy.percentile, the Columns table's exact and
    sampled figures, and the Correlations heatmap against numpy.corrcoef;
    TestWholePage holds every chart id and section on the page to the plan,
    and every chart's x axis to making room for its labels.
    Failures: no pair at all, only impossible pairs, hostile category, tag
    and file names, a missing file, a file of another format or of no format,
    a section that raises, a chart library that cannot load, a page that
    cannot be written. Isolation: the module's imports, that it writes no SQL
    change, that importing it loads no chart library, and that only the
    backtest may import it. Files: the config constants and what git ignores.
    Read-only use: the database's bytes and modification time are the same
    after a build, nothing but the page is written beside it, and the
    connection is closed.

Dependencies:
    Imports kalshi_betting.config, glossary, pair_db, pair_features and
    pair_page, and tests/pair_data_fixture.py (the test database's
    contents). The pair_data_db fixture (tests/conftest.py) writes the test
    database at config.PAIR_DATA_FILE, which conftest's autouse guard points
    at each test's tmp_path.

Notes:
    Every build here writes its page into the test's own folder: a test that
    called build_pair_page() with no out_path would write into the checkout.
    A synthetic database is written with pair_db.create_layout and plain
    INSERTs by _write_db, from a list of _Spec; pair_db.open_read_only checks
    it as it checks a real one, so a spec must agree with itself.
"""
import ast
import html
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path

import numpy as np
import pytest

from kalshi_betting import config, glossary, pair_db, pair_features, pair_page

from . import pair_data_fixture as fx

# The page's sections in the order the plan gives them
_ALL_HEADINGS = ["Overview", "Who pays", "Spreads", "Movement", "Volume and open interest",
                 "Categories and tags", "Over time", "Columns", "Correlations"]
# The bins each chart files its values in, typed out here from the plan: a
# value goes in the first bin whose upper edge is above it
GAP_EDGES = [8, 15, 31, 61, 91, 181]
MID_EDGES = [tenth / 10 for tenth in range(10)]
HOURS_EDGES = [0, 24, 72, 168, 336, 720, 2160]
SPREAD_EDGES = [cents / 100 for cents in range(-20, 101, 5)]
WIDTH_EDGES = [cents / 100 for cents in range(2, 31, 2)]
_HOUR = 3_600


# ─── What the tests read the page with ────────────────────────────────────────

class _Dom(HTMLParser):
    """Every element with an id, the h2 headings, the script tags and every table's rows."""

    def __init__(self, text):
        super().__init__()
        self.ids = {}
        self.order = []
        self.headings = []
        self.scripts = []
        self.tables = []
        self.title = ""
        self._row = None
        self._cell = None
        self._in = None
        self._buffer = ""
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if "id" in attrs:
            self.ids[attrs["id"]] = (tag, attrs)
            self.order.append(attrs["id"])
        if tag in ("h2", "title", "script"):
            self._in, self._buffer = tag, ""
            if tag == "script":
                self.scripts.append([attrs, ""])
        if tag == "table":
            self.tables.append([])
        elif tag == "tr":
            self._row = []
        elif tag in ("td", "th"):
            self._cell = ""

    def handle_data(self, data):
        if self._cell is not None:
            self._cell += data
        if self._in:
            self._buffer += data

    def handle_endtag(self, tag):
        if tag == self._in:
            if tag == "h2":
                self.headings.append(self._buffer)
            elif tag == "title":
                self.title = self._buffer
            else:
                self.scripts[-1][1] = self._buffer
            self._in = None
        if tag in ("td", "th") and self._cell is not None:
            self._row.append(self._cell)
            self._cell = None
        elif tag == "tr" and self._row is not None:
            self.tables[-1].append(self._row)
            self._row = None


def _capture_charts(monkeypatch):
    """Record each chart the page builds as chart id -> (traces, keyword arguments)."""
    seen = {}
    real = pair_page._chart

    def spy(go, title, note, traces, chart_id, **kwargs):
        seen[chart_id] = (traces, dict(kwargs, title=title, note=note))
        return real(go, title, note, traces, chart_id, **kwargs)

    monkeypatch.setattr(pair_page, "_chart", spy)
    return seen


def _build(tmp_path, monkeypatch, db_file, **kwargs):
    """Build the page into the test's folder; return (its text, the charts by id)."""
    out = tmp_path / "out" / "pair_data_page.html"
    seen = _capture_charts(monkeypatch)
    path = pair_page.build_pair_page(db_file=db_file, out_path=out, **kwargs)
    assert path == out
    return out.read_text(encoding="utf-8"), seen


@pytest.fixture
def fixture_page(tmp_path, monkeypatch, pair_data_db):
    """Build the page from the test database; return (text, charts by id, dom)."""
    text, seen = _build(tmp_path, monkeypatch, pair_data_db, k_reference=0.8)
    return text, seen, _Dom(text)


def _table_after(dom, header):
    """The first table whose first header cell is `header`, as rows of cell text."""
    for table in dom.tables:
        if table and table[0] and table[0][0] == header:
            return table
    raise AssertionError(f"no table starting with {header!r}")


# ─── What the fixture's own data says ─────────────────────────────────────────

ROWS = [fx.snapshot_rows(a, b) for a, b in fx.PAIRS]


def _paid(a, b):
    """1 when the pair paid, 0 when it lost, None when impossible, from the two results."""
    a_yes, b_yes = a.result == "yes", b.result == "yes"
    if a_yes and not b_yes:
        return None
    return 0 if (b_yes and not a_yes) else 1


OUTCOMES = [_paid(a, b) for a, b in fx.PAIRS]


def _first_with(rows, column):
    """The column's value in the first row that has one, or None."""
    return next((row[column] for row in rows if row[column] is not None), None)


def _bin_counts(items, edges):
    """
    File (outcome, value) items in the bins of edges; return (paid, lost, pair sets by bin).

    An item with no outcome (an impossible pair) or no value is in no bin.
    """
    size = len(edges) + 1
    paid, lost = [0] * size, [0] * size
    for outcome, value, *_ in items:
        if outcome is None or value is None:
            continue
        index = bisect_right(edges, value)
        if outcome == 1:
            paid[index] += 1
        else:
            lost[index] += 1
    return paid, lost


def _month(ts):
    """The UTC month of Unix seconds, as YYYY-MM."""
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m")


# ─── Small databases for what the test database does not hold ─────────────────

@dataclass
class _Spec:
    """
    One pair of a small test database.

    Attributes:
        paid (int | None): 1 (paid), 0 (lost) or None (impossible).
        category (str | None): Contract A's category, which is the pair's.
        tags_a (tuple[str, ...]): Contract A's tags.
        tags_b (tuple[str, ...]): Contract B's tags.
        gap (int): Days between the two stated deadlines.
        ladder (bool): Whether the two contracts share an event.
        first (str): The first hourly row's hour, "YYYY-MM-DD HH:MM" UTC.
        rows (list[dict]): Each hourly row's values by column name; a column
            left out is empty, and buyable is 0.
    """
    paid: int | None
    category: str | None = "Crypto"
    tags_a: tuple[str, ...] = ()
    tags_b: tuple[str, ...] = ()
    gap: int = 14
    ladder: bool = True
    first: str = "2025-03-01 00:00"
    rows: list[dict] = field(default_factory=lambda: [{}, {}, {}])


def _write_db(path: Path, specs: list[_Spec]) -> Path:
    """
    Write a small pair database holding the given pairs, in the real layout.

    Args:
        path (Path): Where to write it; the file must not exist.
        specs (list[_Spec]): The pairs, numbered from 1.

    Returns:
        Path: path.
    """
    conn = sqlite3.connect(path)
    try:
        pair_db.create_layout(conn, [])
        with conn:
            for number, spec in enumerate(specs, start=1):
                a_yes = spec.paid is None
                b_yes = spec.paid == 0
                deadline = date(2025, 6, 1)
                start = int(datetime.strptime(spec.first, "%Y-%m-%d %H:%M")
                            .replace(tzinfo=UTC).timestamp())
                contracts = []
                for leg, event, tags, yes, offset in (
                        ("A", f"EV{number}A", spec.tags_a, a_yes, 0),
                        ("B", f"EV{number}" + ("A" if spec.ladder else "B"), spec.tags_b,
                         b_yes, spec.gap)):
                    contracts.append((
                        f"{leg}{number}", event, f"SER{number}{leg}", f"Event {number}",
                        f"Title {number}{leg}", "", spec.category if leg == "A" else "Other",
                        json.dumps(list(tags)), (deadline + timedelta(days=offset)).isoformat(),
                        1, 2, 3, "yes" if yes else "no", int(yes), 1.0))
                conn.executemany(
                    "INSERT INTO contracts VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    contracts)
                hours = len(spec.rows)
                conn.execute(
                    "INSERT INTO pairs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (number, f"A{number}", f"B{number}", f"key {number}", int(spec.ladder),
                     spec.gap, spec.category, int(a_yes), int(b_yes), spec.paid,
                     int(spec.paid is None), 10, start, start + _HOUR * max(hours - 1, 0),
                     hours))
                names = ("pair_id", "ts", *pair_features.SNAPSHOT_COLUMNS)
                for i, values in enumerate(spec.rows):
                    row = dict.fromkeys(names)
                    row.update(pair_id=number, ts=start + i * _HOUR, buyable=0, **values)
                    conn.execute(f"INSERT INTO snapshots ({', '.join(names)}) "
                                 f"VALUES ({', '.join('?' * len(names))})",
                                 [row[name] for name in names])
                conn.execute("INSERT INTO pair_onehot (pair_id) VALUES (?)", (number,))
            meta = {pair_db.FORMAT_KEY: config.PAIR_DATA_FORMAT,
                    pair_db.MODEL_INPUT_COLUMNS_KEY: json.dumps(
                        list(pair_features.model_input_columns(()))),
                    **fx.META_VALUES}
            conn.executemany("INSERT INTO meta (key, value) VALUES (?, ?)", meta.items())
    finally:
        conn.close()
    return path


def _small(tmp_path, specs, name="small.sqlite"):
    """Write a small database and return its path."""
    return _write_db(tmp_path / name, specs)


# ─── The build ────────────────────────────────────────────────────────────────

class TestBuild:
    def test_it_writes_the_page_and_returns_its_path(self, tmp_path, monkeypatch, pair_data_db):
        out = tmp_path / "somewhere" / "page.html"
        assert pair_page.build_pair_page(db_file=pair_data_db, out_path=out) == out
        assert out.is_file() and out.read_text(encoding="utf-8").startswith("<!DOCTYPE html>")

    def test_the_head_names_the_page_the_glossary_and_plotly(self, fixture_page):
        text, _, dom = fixture_page
        assert dom.title == "Pairs" and "<h1>Pairs</h1>" in text
        assert glossary.terms_link_html(glossary.PAGE_PAIRS) in text
        assert f'src="{config.LIVE_DASHBOARD_PLOTLY_URL}"' in text
        assert f'integrity="{config.LIVE_DASHBOARD_PLOTLY_SRI}" crossorigin="anonymous"' in text
        built = re.search(r'<p class="note" id="built">(.*?)</p>', text).group(1)
        assert re.match(r"Built \d{4}-\d\d-\d\d \d\d:\d\d UTC\. All times on this page are UTC",
                        built)

    def test_the_sections_come_in_the_plans_order_and_end_with_the_terms(self, fixture_page):
        _, _, dom = fixture_page
        # Every section, in the plan's order, and no other
        assert dom.headings == _ALL_HEADINGS
        sections = [i for i in dom.order if i.startswith("sec-")]
        assert [dom.ids[i][0] for i in sections] == ["section"] * len(sections)
        assert sections == ["sec-overview", "sec-who-pays", "sec-spreads", "sec-movement",
                            "sec-volume", "sec-categories", "sec-over-time", "sec-columns",
                            "sec-correlations"]
        # The Terms section comes after every other one
        assert dom.order.index(glossary.TERMS_ANCHOR) > max(
            dom.order.index(i) for i in sections)

    def test_every_chart_is_drawn_with_its_id(self, fixture_page):
        _, charts, dom = fixture_page
        wanted = ["who-category", "who-gap", "who-mid", "who-hours", "spreads-ask",
                  "spreads-bid", "spreads-mid", "spreads-width", "move-a-mid", "move-b-mid",
                  "move-mid-spread", "move-ask-spread", "move-bid-spread", "vol-volume",
                  "vol-oi", "cat-pairs", "cat-tags", "time-new", "time-rows", "time-paid",
                  "corr-heatmap"]
        assert [c for c in charts if c in wanted] == wanted
        for chart_id in wanted:
            assert chart_id in dom.ids

    def test_the_terms_are_the_pairs_pages_own(self, fixture_page):
        text, _, _ = fixture_page
        terms = text[text.index(f'id="{glossary.TERMS_ANCHOR}"'):]
        for term, _meaning, _reason in glossary.terms_for(glossary.PAGE_PAIRS):
            assert f">{term}<" in terms or f">{term.replace('&', '&amp;')}<" in terms
        # None of the other pages' own terms
        assert ">Sharpe ratio<" not in terms and ">Share settled Yes<" not in terms
        assert terms.count("<tr><td") == len(glossary.terms_for(glossary.PAGE_PAIRS))

    def test_the_page_has_no_script_of_its_own(self, fixture_page):
        text, charts, dom = fixture_page
        # Plotly from the CDN, then one script for each chart, which only calls Plotly
        cdn = [s for s in dom.scripts if s[0].get("src")]
        inline = [s for s in dom.scripts if not s[0].get("src")]
        assert len(cdn) == 1 and cdn[0][0]["src"] == config.LIVE_DASHBOARD_PLOTLY_URL
        assert len(inline) == len(charts)
        for _attrs, body in inline:
            assert "Plotly.newPlot" in body
        assert "innerHTML" not in text and "textContent" not in text

    def test_charts_carry_plain_lists_an_older_plotly_can_read(self, fixture_page):
        text, _, _ = fixture_page
        # Plotly 6 writes a numpy array as base64 ("bdata"), which the page's
        # older copy of Plotly from the CDN cannot read
        assert "bdata" not in text

    def test_a_default_build_reads_and_writes_where_the_config_says(
            self, tmp_path, monkeypatch, pair_data_db):
        # The database is config.PAIR_DATA_FILE, which the guard points at the
        # test's folder, and the page goes to PROJECT_ROOT / the configured name
        monkeypatch.setattr(config, "PROJECT_ROOT", tmp_path / "root")
        monkeypatch.setattr(config, "PAIR_DATA_PAGE_FILENAME", "elsewhere.html")
        path = pair_page.build_pair_page()
        assert path == tmp_path / "root" / "elsewhere.html" and path.is_file()
        assert "<h2>Overview</h2>" in path.read_text(encoding="utf-8")

    def test_a_second_build_replaces_the_page_and_leaves_no_temporary_file(
            self, tmp_path, monkeypatch, pair_data_db):
        out = tmp_path / "out" / "pair_data_page.html"
        first = pair_page.build_pair_page(db_file=pair_data_db, out_path=out)
        assert first == out
        before = out.read_text(encoding="utf-8")
        small = _small(tmp_path, [_Spec(paid=1)])
        assert pair_page.build_pair_page(db_file=small, out_path=out) == out
        after = out.read_text(encoding="utf-8")
        assert after != before and "small.sqlite" in after and "pair_data.sqlite" in before
        assert sorted(p.name for p in out.parent.iterdir()) == [out.name]

    def test_the_forecast_line_is_drawn_for_a_usable_k(self, tmp_path, monkeypatch, pair_data_db):
        _, charts = _build(tmp_path, monkeypatch, pair_data_db, k_reference=0.75)
        traces, kwargs = charts["who-mid"]
        bars, line = traces
        assert tuple(line.x) == (0.0, 1.0)
        assert tuple(line.y) == (100.0, pytest.approx(25.0))
        assert "0.75" in line.name and "0.75" in kwargs["note"]

    @pytest.mark.parametrize("k", [0.05, 0.5, 0.8, 1.0])
    def test_the_forecast_line_equals_the_bots_forecast_at_both_ends(
            self, tmp_path, monkeypatch, pair_data_db, k):
        # The line is written out in the page (test_strategy.py allows a call of
        # the bot's forecast only on a spread worked out from quotes), so this
        # holds it equal to config.time_series_profit_prob, the one definition
        _, charts = _build(tmp_path, monkeypatch, pair_data_db, k_reference=k)
        (_bars, line), _kwargs = charts["who-mid"]
        assert tuple(line.x) == (0.0, 1.0)
        assert tuple(line.y) == pytest.approx(
            tuple(100.0 * config.time_series_profit_prob(x, k=k) for x in (0.0, 1.0)))

    @pytest.mark.parametrize("k", [0.05, 0.8, 1, 1.0])
    def test_a_k_in_the_range_the_live_settings_allow_draws_the_line(
            self, tmp_path, monkeypatch, pair_data_db, k):
        _, charts = _build(tmp_path, monkeypatch, pair_data_db, k_reference=k)
        traces, _ = charts["who-mid"]
        assert len(traces) == 2
        assert tuple(traces[1].y) == (100.0, pytest.approx(100.0 * (1 - k)))

    @pytest.mark.parametrize("given, words", [
        (None, "No saved k was given"),
        (float("nan"), "not a usable number"),
        (float("inf"), "not a usable number"),
        (True, "not a usable number"),
        ("0.8", "not a usable number"),
        # A k is above 0 and at most 1: a line outside that would leave the chart
        (-3, "not a usable number"),
        (0, "not a usable number"),
        (1.5, "not a usable number")])
    def test_no_line_is_drawn_without_a_usable_k(self, tmp_path, monkeypatch, pair_data_db,
                                                 given, words):
        _, charts = _build(tmp_path, monkeypatch, pair_data_db, k_reference=given)
        traces, kwargs = charts["who-mid"]
        assert len(traces) == 1 and words in kwargs["note"]


# ─── Overview ─────────────────────────────────────────────────────────────────

class TestOverview:
    def test_the_facts_are_worked_out_from_the_fixtures_own_data(self, fixture_page, pair_data_db):
        _, _, dom = fixture_page
        facts = {row[0]: row[1] for row in _table_after(dom, "Fact")[1:]}
        rows = sum(len(r) for r in ROWS)
        assert facts["Pairs"] == "4" and facts["Contracts"] == "8"
        assert facts["Hourly rows"] == f"{rows:,}" == "52"
        first = min(r[0]["ts"] for r in ROWS)
        last = max(r[-1]["ts"] for r in ROWS)
        assert facts["First hour (UTC)"] == datetime.fromtimestamp(first, UTC).strftime(
            "%Y-%m-%d %H:%M UTC")
        assert facts["Last hour (UTC)"] == datetime.fromtimestamp(last, UTC).strftime(
            "%Y-%m-%d %H:%M UTC")
        paid, lost = OUTCOMES.count(1), OUTCOMES.count(0)
        assert (paid, lost) == (2, 1)
        assert facts["Share paid"].startswith(f"{100 * paid / (paid + lost):.1f}% "
                                              f"({paid} of the {paid + lost} pairs")
        ladders = sum(a.event_ticker == b.event_ticker for a, b in fx.PAIRS)
        assert facts["Ladder pairs and cross-event pairs"] == (
            f"{ladders} ladder pairs and {len(fx.PAIRS) - ladders} cross-event pairs")
        size = os.stat(pair_data_db).st_size
        assert facts["Database file"].startswith(f"{pair_data_db.name}, ")
        assert re.fullmatch(r"[\d.]+ (KB|MB), ", facts["Database file"][len(pair_data_db.name) + 2:]
                            + ", ") and size > 1000
        # The stored "2025-07-01T12:00:00Z" is written like every other time here
        assert fx.META_VALUES["built_at"] == "2025-07-01T12:00:00Z"
        assert facts["Database built (UTC)"] == "2025-07-01 12:00 UTC"
        assert facts["Market data gathered through (UTC day)"] == fx.META_VALUES["data_through"]
        assert re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d UTC", facts["Page built"])

    def test_the_left_out_table_has_every_left_out_key_with_its_count_and_meaning(
            self, fixture_page):
        _, _, dom = fixture_page
        table = _table_after(dom, "Left out")
        assert table[0] == ["Left out", "Pairs", "What it counts"]
        keys = list(pair_db.LEFT_OUT_KEYS)
        assert [row[0] for row in table[1:]] == [k.replace("_", " ") for k in keys]
        for key, row in zip(keys, table[1:], strict=True):
            assert row[1] == f"{int(fx.META_VALUES[key]):,}", key
            assert row[2] == pair_db.META_KEYS[key], key

    def test_how_the_pairs_were_found_lists_every_recorded_fact_with_its_meaning(
            self, fixture_page):
        # Not pairs left out (some count settled contracts or groups of them, one is
        # a file name and two are times), so they have a table of their own: the
        # reorder count, then every key the build records about where the pairs
        # were looked for
        _, _, dom = fixture_page
        left_out = {row[0] for row in _table_after(dom, "Left out")[1:]}
        table = _table_after(dom, "Recorded fact")
        assert table[0] == ["Recorded fact", "Value", "What it is"]
        keys = ["reordered_from_raw_list", *pair_db.PROVENANCE_KEYS]
        assert len(keys) == 10
        assert [row[0] for row in table[1:]] == [k.replace("_", " ") for k in keys]
        assert not left_out & {row[0] for row in table[1:]}
        shown = {"corpus_file": fx.META_VALUES["corpus_file"],
                 "corpus_assembled_at": "2025-07-01 11:40 UTC",
                 "archive_cutoff": "2025-05-01 00:00 UTC"}
        for key, row in zip(keys, table[1:], strict=True):
            # A file name as stored, a time written like every other, else a count
            expected = shown.get(key) or f"{int(fx.META_VALUES[key]):,}"
            assert row[1] == expected, key
            assert row[2] == pair_db.META_KEYS[key], key

    def test_the_recorded_facts_are_all_the_databases_provenance_keys_and_one_more(self):
        # A key the build starts recording is shown here or the test says so; the
        # three that are text are a file name and two times, every other is a count
        assert pair_page._FOUND_KEYS == ("reordered_from_raw_list", *pair_db.PROVENANCE_KEYS)
        text = pair_page._FOUND_TEXT_KEYS | pair_page._FOUND_TIME_KEYS
        assert text == {"corpus_file", "corpus_assembled_at", "archive_cutoff"}
        assert text <= set(pair_db.PROVENANCE_KEYS)

    def test_the_value_column_is_not_right_aligned(self, fixture_page):
        # A file name and two times sit in it beside counts, so it is left-aligned
        text, _, _ = fixture_page
        start = text.index("<th>Recorded fact</th>")
        table = text[text.rindex("<table", 0, start):text.index("</table>", start)]
        assert "class=num" not in table

    @pytest.mark.parametrize("key", ["corpus_file", "corpus_assembled_at", "archive_cutoff"])
    @pytest.mark.parametrize("how", ["empty", "missing"])
    def test_a_text_fact_the_build_could_not_record_reads_not_recorded(
            self, tmp_path, monkeypatch, pair_data_db, key, how):
        conn = sqlite3.connect(pair_data_db)
        with conn:
            if how == "empty":
                conn.execute("UPDATE meta SET value = '' WHERE key = ?", (key,))
            else:
                conn.execute("DELETE FROM meta WHERE key = ?", (key,))
        conn.close()
        text, _ = _build(tmp_path, monkeypatch, pair_data_db)
        by_key = {row[0]: row[1] for row in _table_after(_Dom(text), "Recorded fact")[1:]}
        assert by_key[key.replace("_", " ")] == "not recorded"

    def test_a_count_that_is_missing_or_not_a_number_reads_not_recorded_here_too(
            self, tmp_path, monkeypatch, pair_data_db):
        conn = sqlite3.connect(pair_data_db)
        with conn:
            conn.execute("DELETE FROM meta WHERE key = 'candle_fill_failures'")
            conn.execute("UPDATE meta SET value = 'many' WHERE key = 'groups'")
        conn.close()
        text, _ = _build(tmp_path, monkeypatch, pair_data_db)
        by_key = {row[0]: row[1] for row in _table_after(_Dom(text), "Recorded fact")[1:]}
        assert by_key["candle fill failures"] == "not recorded"
        assert by_key["groups"] == "not recorded"
        # The others are untouched
        assert by_key["potential pairs"] == f"{int(fx.META_VALUES['potential_pairs']):,}"

    def test_a_corpus_time_that_is_not_a_time_is_shown_as_stored(
            self, tmp_path, monkeypatch, pair_data_db):
        conn = sqlite3.connect(pair_data_db)
        with conn:
            conn.execute("UPDATE meta SET value = 'last Tuesday' WHERE key = 'archive_cutoff'")
        conn.close()
        text, _ = _build(tmp_path, monkeypatch, pair_data_db)
        by_key = {row[0]: row[1] for row in _table_after(_Dom(text), "Recorded fact")[1:]}
        assert by_key["archive cutoff"] == "last Tuesday"

    def test_a_hostile_corpus_file_name_is_shown_as_text(self, tmp_path, monkeypatch,
                                                         pair_data_db):
        evil = "<script>alert(1)</script>.jsonl.gz"
        conn = sqlite3.connect(pair_data_db)
        with conn:
            conn.execute("UPDATE meta SET value = ? WHERE key = 'corpus_file'", (evil,))
        conn.close()
        text, _ = _build(tmp_path, monkeypatch, pair_data_db)
        assert evil not in text
        by_key = {row[0]: row[1] for row in _table_after(_Dom(text), "Recorded fact")[1:]}
        assert by_key["corpus file"] == evil

    def test_the_overview_opens_by_saying_what_a_pair_and_an_hourly_row_are(self, fixture_page):
        text, _, _ = fixture_page
        body = text[text.index('id="sec-overview"'):text.index('id="sec-who-pays"')]
        intro = html.unescape(body[body.index("<p"):body.index("</p>")])
        for words in ("contract A, the one with the earlier deadline",
                      "contract B, the one with the later deadline",
                      "An hourly row is one pair at one whole UTC hour",
                      "a pair's first hour is its first hourly row"):
            assert words in intro, words

    @pytest.mark.parametrize("stored, shown", [
        ("2025-07-01T12:00:00Z", "2025-07-01 12:00 UTC"),
        ("2025-07-01T05:30:00-07:00", "2025-07-01 12:30 UTC"),
        ("2025-07-01T12:00:00", "2025-07-01 12:00 UTC"),
        ("last Tuesday", "last Tuesday"),
        # A time that cannot be moved to UTC without leaving the calendar is
        # shown as stored, not an error that takes the Overview down
        ("0001-01-01T00:00:00+05:00", "0001-01-01T00:00:00+05:00"),
        ("9999-12-31T23:59:59-05:00", "9999-12-31T23:59:59-05:00")])
    def test_the_build_time_is_written_like_every_other_time_when_it_is_one(
            self, tmp_path, monkeypatch, pair_data_db, stored, shown):
        conn = sqlite3.connect(pair_data_db)
        with conn:
            conn.execute("UPDATE meta SET value = ? WHERE key = 'built_at'", (stored,))
        conn.close()
        text, _ = _build(tmp_path, monkeypatch, pair_data_db)
        facts = {row[0]: row[1] for row in _table_after(_Dom(text), "Fact")[1:]}
        assert facts["Database built (UTC)"] == shown

    def test_a_build_time_missing_from_meta_reads_a_dash(self, tmp_path, monkeypatch,
                                                         pair_data_db):
        conn = sqlite3.connect(pair_data_db)
        with conn:
            conn.execute("DELETE FROM meta WHERE key = 'built_at'")
        conn.close()
        text, _ = _build(tmp_path, monkeypatch, pair_data_db)
        facts = {row[0]: row[1] for row in _table_after(_Dom(text), "Fact")[1:]}
        assert facts["Database built (UTC)"] == "—"

    def test_a_count_missing_from_meta_reads_not_recorded(self, tmp_path, monkeypatch, pair_data_db):
        conn = sqlite3.connect(pair_data_db)
        with conn:
            conn.execute("DELETE FROM meta WHERE key = 'no_candles'")
            conn.execute("UPDATE meta SET value = 'many' WHERE key = 'same_day_deadlines'")
        conn.close()
        text, _ = _build(tmp_path, monkeypatch, pair_data_db)
        table = _table_after(_Dom(text), "Left out")
        by_key = {row[0]: row[1] for row in table[1:]}
        assert by_key["no candles"] == "not recorded"
        assert by_key["same day deadlines"] == "not recorded"
        assert by_key["impossible"] == "1"

    def test_an_empty_database_reads_zero_and_dashes(self, tmp_path, monkeypatch):
        text, _ = _build(tmp_path, monkeypatch, _small(tmp_path, []))
        facts = {row[0]: row[1] for row in _table_after(_Dom(text), "Fact")[1:]}
        assert facts["Pairs"] == "0" and facts["Hourly rows"] == "0"
        assert facts["First hour (UTC)"] == "—" and facts["Share paid"] == "—"


# ─── Who pays ─────────────────────────────────────────────────────────────────

class TestWhoPays:
    def test_the_outcome_table_counts_paid_lost_and_impossible(self, fixture_page):
        _, _, dom = fixture_page
        table = _table_after(dom, "Outcome")
        assert [row[:3] for row in table[1:]] == [
            ["Paid", "2", "50.0%"], ["Lost", "1", "25.0%"], ["Impossible", "1", "25.0%"]]

    def test_the_share_by_category_is_most_pairs_first_with_a_name_to_break_ties(
            self, fixture_page):
        _, charts, _ = fixture_page
        (bar,), kwargs = charts["who-category"]
        expected = {}
        for (a, _b), outcome in zip(fx.PAIRS, OUTCOMES, strict=True):
            if outcome is not None:
                entry = expected.setdefault(a.category or "No category listed", [0, 0])
                entry[0 if outcome == 1 else 1] += 1
        order = sorted(expected, key=lambda c: (-sum(expected[c]), c))
        assert tuple(bar.y) == tuple(order)
        assert tuple(bar.x) == tuple(100.0 * expected[c][0] / sum(expected[c]) for c in order)
        assert tuple(bar.text) == tuple(
            f"{100.0 * expected[c][0] / sum(expected[c]):.0f}% of {sum(expected[c]):,}"
            for c in order)
        assert bar.orientation == "h" and kwargs["yaxis"]["autorange"] == "reversed"
        # Contract A is named, with its deadline, wherever a chart files by "its" category
        assert "category of contract A (the earlier deadline)" in kwargs["note"]

    def test_a_pair_with_no_category_is_named_so_and_only_paid_or_lost_pairs_count(
            self, tmp_path, monkeypatch):
        db = _small(tmp_path, [_Spec(1, category=None), _Spec(0, category=None),
                               _Spec(1, category="Sports"), _Spec(None, category="Only impossible")])
        _, charts = _build(tmp_path, monkeypatch, db)
        (bar,), _ = charts["who-category"]
        assert tuple(bar.y) == ("No category listed", "Sports")
        assert tuple(bar.x) == (50.0, 100.0)

    def test_the_gap_chart_files_each_pair_by_the_days_between_its_deadlines(
            self, tmp_path, monkeypatch):
        gaps = [1, 7, 8, 14, 15, 30, 31, 60, 61, 90, 91, 180, 181, 400]
        specs = [_Spec(i % 2, gap=gap) for i, gap in enumerate(gaps)] + [_Spec(None, gap=5)]
        _, charts = _build(tmp_path, monkeypatch, _small(tmp_path, specs))
        (bar,), _ = charts["who-gap"]
        paid, lost = _bin_counts([(s.paid, s.gap) for s in specs], GAP_EDGES)
        assert tuple(bar.x) == ("1 to 7", "8 to 14", "15 to 30", "31 to 60", "61 to 90",
                                "91 to 180", "181 or more")
        assert tuple(bar.y) == tuple(100.0 * p / (p + lo) for p, lo in zip(paid, lost,
                                                                          strict=True))
        # Hover: the pairs that paid and lost in each bin
        for hover, p, lo in zip(bar.hovertext, paid, lost, strict=True):
            assert f"Paid: {p:,}" in hover and f"Lost: {lo:,}" in hover

    def test_the_gap_chart_on_the_fixture_puts_every_pair_in_8_to_14(self, fixture_page):
        _, charts, _ = fixture_page
        (bar,), _ = charts["who-gap"]
        gaps = [(b.stated_deadline - a.stated_deadline).days for a, b in fx.PAIRS]
        assert gaps == [14, 14, 14, 14]
        assert tuple(bar.y) == (None, 100.0 * 2 / 3, None, None, None, None, None)

    def test_the_mid_spread_chart_uses_each_pairs_first_mid_spread_with_a_value(
            self, fixture_page):
        _, charts, _ = fixture_page
        (bars, line), kwargs = charts["who-mid"]
        items = [(o, _first_with(rows, "mid_spread"))
                 for o, rows in zip(OUTCOMES, ROWS, strict=True)]
        paid, lost = _bin_counts(items, MID_EDGES)
        assert len(bars.y) == len(MID_EDGES) + 1 == 11
        assert tuple(bars.y) == tuple(None if p + lo == 0 else 100.0 * p / (p + lo)
                                      for p, lo in zip(paid, lost, strict=True))
        assert tuple(bars.text) == tuple("" if p + lo == 0 else f"{p + lo:,}"
                                         for p, lo in zip(paid, lost, strict=True))
        assert tuple(bars.x) == pytest.approx(
            tuple([-0.05] + [edge + 0.05 for edge in MID_EDGES]))
        assert kwargs["xaxis"]["ticktext"][0] == "below 0"
        assert kwargs["xaxis"]["ticktext"][1] == "0 to 0.1"
        assert kwargs["xaxis"]["ticktext"][-1] == "0.9 or more"
        for hover, p, lo in zip(bars.hovertext, paid, lost, strict=True):
            assert f"Pairs: {p + lo:,}" in hover

    def test_a_negative_and_a_wide_mid_spread_fall_in_the_end_bands(self, tmp_path, monkeypatch):
        specs = [_Spec(1, rows=[{"mid_spread": None}, {"mid_spread": -0.3}]),
                 _Spec(0, rows=[{"mid_spread": 0.0}]),
                 _Spec(1, rows=[{"mid_spread": 0.0999}]),
                 _Spec(0, rows=[{"mid_spread": 0.1}]),
                 _Spec(1, rows=[{"mid_spread": 0.9}]),
                 _Spec(0, rows=[{"mid_spread": 1.5}]),
                 _Spec(1, rows=[{"mid_spread": None}]),
                 _Spec(None, rows=[{"mid_spread": 0.5}])]
        _, charts = _build(tmp_path, monkeypatch, _small(tmp_path, specs))
        (bars,), kwargs = charts["who-mid"]
        # below 0: the first row with a value is -0.3; 0.0 is in "0 to 0.1" with 0.0999;
        # 0.1 starts "0.1 to 0.2"; 0.9 and 1.5 are in "0.9 or more"; one pair has none
        assert tuple(bars.y) == (100.0, 50.0, 0.0, None, None, None, None, None, None, None,
                                 50.0)
        assert "1 pair that paid or lost never has a mid spread" in kwargs["note"]

    def test_the_note_agrees_with_the_count_of_pairs_with_no_mid_spread(self, tmp_path,
                                                                        monkeypatch):
        specs = [_Spec(1, rows=[{"mid_spread": None}]),
                 _Spec(0, rows=[{"mid_spread": None}]),
                 _Spec(1, rows=[{"mid_spread": 0.3}])]
        _, charts = _build(tmp_path, monkeypatch, _small(tmp_path, specs))
        note = charts["who-mid"][1]["note"]
        # More than one pair: plural nouns and verbs all through the sentence
        assert ("2 pairs that paid or lost never have a mid spread and are not drawn."
                in note)
        assert "never has" not in note and "is not drawn" not in note

    def test_the_hours_chart_counts_every_hourly_row_once_with_its_pairs(self, fixture_page):
        _, charts, _ = fixture_page
        (bar,), kwargs = charts["who-hours"]
        items = [(outcome, row["a_hours_to_deadline"])
                 for outcome, rows in zip(OUTCOMES, ROWS, strict=True) for row in rows]
        paid, lost = _bin_counts(items, HOURS_EDGES)
        pairs = [len({i for i, rows in enumerate(ROWS) for row in rows
                      if OUTCOMES[i] is not None
                      and bisect_right(HOURS_EDGES, row["a_hours_to_deadline"]) == index})
                 for index in range(len(HOURS_EDGES) + 1)]
        assert tuple(bar.x) == ("past the deadline", "under 1 day", "1 to 3 days", "3 to 7 days",
                                "7 to 14 days", "14 to 30 days", "30 to 90 days",
                                "90 days or more")
        assert tuple(bar.y) == tuple(None if p + lo == 0 else 100.0 * p / (p + lo)
                                     for p, lo in zip(paid, lost, strict=True))
        for hover, p, lo, n in zip(bar.hovertext, paid, lost, pairs, strict=True):
            assert f"Hourly rows: {p + lo:,}" in hover and f"Pairs: {n:,}" in hover
        # More than one pair and one bin, so the chart is not trivially right
        assert sum(1 for p, lo in zip(paid, lost, strict=True) if p + lo) >= 3
        assert "rows" in kwargs["note"]
        # The bins are labelled in days, so the axis says days, not hours
        assert kwargs["x_title"] == "Time from the row's hour to contract A's deadline (days)"
        assert "whole days" in kwargs["note"] and "the earlier of the two" in kwargs["note"]

    def test_rows_without_a_deadline_are_counted_not_drawn(self, tmp_path, monkeypatch):
        specs = [_Spec(1, rows=[{"a_hours_to_deadline": 5.0}, {"a_hours_to_deadline": None}]),
                 _Spec(0, rows=[{"a_hours_to_deadline": -3.0}, {"a_hours_to_deadline": 100.0}])]
        _, charts = _build(tmp_path, monkeypatch, _small(tmp_path, specs))
        (bar,), kwargs = charts["who-hours"]
        assert tuple(bar.y) == (0.0, 100.0, None, 0.0, None, None, None, None)
        assert "1 row has no hours to the deadline and is not drawn" in kwargs["note"]


# ─── Spreads ──────────────────────────────────────────────────────────────────

class TestSpreads:
    @pytest.mark.parametrize("chart_id, column", [
        ("spreads-ask", "ask_spread"), ("spreads-bid", "bid_spread"),
        ("spreads-mid", "mid_spread")])
    def test_each_pair_is_filed_at_its_first_hourly_row(self, fixture_page, chart_id, column):
        _, charts, _ = fixture_page
        traces, kwargs = charts[chart_id]
        items = [(o, rows[0][column]) for o, rows in zip(OUTCOMES, ROWS, strict=True)]
        paid, lost = _bin_counts(items, SPREAD_EDGES)
        paid_bar, lost_bar = traces
        assert (paid_bar.name, lost_bar.name) == ("Paid", "Lost")
        assert tuple(paid_bar.y) == tuple(paid) and tuple(lost_bar.y) == tuple(lost)
        assert len(paid_bar.x) == len(SPREAD_EDGES) + 1 == 26
        assert paid_bar.x[0] == "under -0.20" and paid_bar.x[1] == "-0.20 to -0.15"
        assert paid_bar.x[-1] == "1.00 or more" and paid_bar.x[-2] == "0.95 to 1.00"
        assert sum(paid) + sum(lost) >= 1
        assert kwargs["layout"] == {"barmode": "stack"}

    def test_a_pair_with_no_value_at_its_first_hour_is_counted_in_the_note(self, fixture_page):
        _, charts, _ = fixture_page
        # The cross-event shutdown pair has a bid at its first hour, so every pair
        # with an outcome has a value there: no missing count
        for chart_id in ("spreads-ask", "spreads-bid", "spreads-mid"):
            first = {"spreads-ask": "ask_spread", "spreads-bid": "bid_spread",
                     "spreads-mid": "mid_spread"}[chart_id]
            missing = sum(1 for o, rows in zip(OUTCOMES, ROWS, strict=True)
                          if o is not None and rows[0][first] is None)
            note = charts[chart_id][1]["note"]
            assert ("has no value at its first hour" in note) == bool(missing)

    def test_spread_bins_are_five_cents_wide_with_an_end_bin_each_side(self, tmp_path,
                                                                      monkeypatch):
        values = [-0.5, -0.2, -0.1999, 0.0, 0.04, 0.05, 0.98, 1.0, 3.0]
        specs = [_Spec(i % 2, rows=[{"ask_spread": v}]) for i, v in enumerate(values)]
        specs.append(_Spec(1, rows=[{"ask_spread": None}]))
        specs.append(_Spec(None, rows=[{"ask_spread": 0.3}]))
        _, charts = _build(tmp_path, monkeypatch, _small(tmp_path, specs))
        (paid_bar, lost_bar), kwargs = charts["spreads-ask"]
        paid, lost = _bin_counts([(s.paid, s.rows[0]["ask_spread"]) for s in specs], SPREAD_EDGES)
        assert tuple(paid_bar.y) == tuple(paid) and tuple(lost_bar.y) == tuple(lost)
        # -0.5 is "under -0.20", -0.2 starts "-0.20 to -0.15", 1.0 and 3.0 are "1.00 or more"
        index = {label: i for i, label in enumerate(paid_bar.x)}
        assert paid[index["under -0.20"]] + lost[index["under -0.20"]] == 1
        assert paid[index["1.00 or more"]] + lost[index["1.00 or more"]] == 2
        assert "1 pair that paid or lost has no value at its first hour" in kwargs["note"]

    def test_the_note_agrees_with_the_count_of_pairs_with_no_value_at_the_first_hour(
            self, tmp_path, monkeypatch):
        specs = [_Spec(1, rows=[{"ask_spread": None}]),
                 _Spec(0, rows=[{"ask_spread": None}]),
                 _Spec(1, rows=[{"ask_spread": 0.3}])]
        _, charts = _build(tmp_path, monkeypatch, _small(tmp_path, specs))
        note = charts["spreads-ask"][1]["note"]
        # More than one pair: plural nouns, verbs and pronoun all through the sentence
        assert ("2 pairs that paid or lost have no value at their first hour and are not "
                "drawn." in note)
        assert "has no value" not in note and "value at its first hour" not in note

    def test_the_width_chart_puts_contract_a_and_b_side_by_side(self, fixture_page):
        _, charts, _ = fixture_page
        (bar_a, bar_b), kwargs = charts["spreads-width"]
        assert kwargs["layout"] == {"barmode": "group"}
        assert (bar_a.name, bar_b.name) == ("Contract A (earlier)", "Contract B (later)")
        for bar, column in ((bar_a, "a_width"), (bar_b, "b_width")):
            items = [(o, rows[0][column]) for o, rows in zip(OUTCOMES, ROWS, strict=True)]
            paid, lost = _bin_counts(items, WIDTH_EDGES)
            assert tuple(bar.y) == tuple(p + lo for p, lo in zip(paid, lost, strict=True))
        assert len(bar_a.x) == len(WIDTH_EDGES) + 1 == 16
        assert bar_a.x[0] == "under 0.02" and bar_a.x[1] == "0.02 to 0.04"
        assert bar_a.x[-1] == "0.30 or more" and bar_a.x[-2] == "0.28 to 0.30"

    def test_widths_are_filed_in_two_cent_bins_and_missing_ones_counted_by_contract(
            self, tmp_path, monkeypatch):
        specs = [_Spec(1, rows=[{"a_width": 0.01, "b_width": 0.05}]),
                 _Spec(0, rows=[{"a_width": 0.02, "b_width": None}]),
                 _Spec(1, rows=[{"a_width": 0.5, "b_width": 0.3}]),
                 _Spec(None, rows=[{"a_width": 0.1, "b_width": 0.1}])]
        _, charts = _build(tmp_path, monkeypatch, _small(tmp_path, specs))
        (bar_a, bar_b), kwargs = charts["spreads-width"]
        assert tuple(bar_a.y)[:3] == (1, 1, 0) and tuple(bar_a.y)[-1] == 1
        assert tuple(bar_b.y)[2] == 1 and tuple(bar_b.y)[-1] == 1
        assert "0 for contract A and 1 for contract B" in kwargs["note"]

    def test_no_pair_that_paid_or_lost_says_so_instead_of_empty_charts(self, tmp_path,
                                                                      monkeypatch):
        text, charts = _build(tmp_path, monkeypatch, _small(tmp_path, [_Spec(None)]))
        assert pair_page.NOTHING_TO_DRAW in text.replace("&#x27;", "'")
        for chart_id in ("spreads-ask", "spreads-width", "who-category", "cat-pairs"):
            assert chart_id not in charts


# ─── Categories and tags ──────────────────────────────────────────────────────

class TestCategoriesAndTags:
    def test_pairs_per_category_split_into_paid_and_lost(self, fixture_page):
        _, charts, _ = fixture_page
        (paid_bar, lost_bar), kwargs = charts["cat-pairs"]
        expected = {}
        for (a, _b), outcome in zip(fx.PAIRS, OUTCOMES, strict=True):
            if outcome is not None:
                entry = expected.setdefault(a.category or "No category listed", [0, 0])
                entry[0 if outcome == 1 else 1] += 1
        order = sorted(expected, key=lambda c: (-sum(expected[c]), c))
        assert tuple(paid_bar.y) == tuple(lost_bar.y) == tuple(order)
        assert tuple(paid_bar.x) == tuple(expected[c][0] for c in order)
        assert tuple(lost_bar.x) == tuple(expected[c][1] for c in order)
        assert "1 impossible pair" in kwargs["note"]
        assert "category of contract A (the earlier deadline)" in kwargs["note"]

    def test_a_pair_counts_once_for_a_tag_either_of_its_contracts_carries(self, tmp_path,
                                                                         monkeypatch):
        specs = [_Spec(1, tags_a=("BTC", "Crypto"), tags_b=("BTC",)),
                 _Spec(0, tags_a=("BTC",), tags_b=("ETH",)),
                 _Spec(1, tags_a=(), tags_b=("ETH",)),
                 _Spec(None, tags_a=("Only impossible",))]
        _, charts = _build(tmp_path, monkeypatch, _small(tmp_path, specs))
        (paid_bar, lost_bar), _ = charts["cat-tags"]
        # BTC: pair 1 (paid, on both contracts, once) and pair 2 (lost);
        # ETH: pair 2 (lost) and pair 3 (paid); Crypto: pair 1 (paid)
        assert tuple(paid_bar.y) == ("BTC", "ETH", "Crypto")
        assert tuple(paid_bar.x) == (1, 1, 1) and tuple(lost_bar.x) == (1, 1, 0)

    def test_only_the_configured_number_of_tags_is_drawn(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "PAIR_PAGE_TOP_TAGS", 2)
        specs = [_Spec(1, tags_a=("a", "b", "c")), _Spec(1, tags_a=("b", "c")),
                 _Spec(0, tags_a=("c",))]
        _, charts = _build(tmp_path, monkeypatch, _small(tmp_path, specs))
        (paid_bar, _lost_bar), kwargs = charts["cat-tags"]
        assert tuple(paid_bar.y) == ("c", "b")
        assert "2 tags on the most pairs of 3" in kwargs["note"]

    def test_the_fixtures_tags_are_counted_from_its_own_contracts(self, fixture_page):
        _, charts, _ = fixture_page
        (paid_bar, lost_bar), _ = charts["cat-tags"]
        expected = {}
        for (a, b), outcome in zip(fx.PAIRS, OUTCOMES, strict=True):
            if outcome is None:
                continue
            for tag in {*a.tags, *b.tags}:
                expected.setdefault(tag, [0, 0])[0 if outcome == 1 else 1] += 1
        order = sorted(expected, key=lambda t: (-sum(expected[t]), t))
        assert tuple(paid_bar.y) == tuple(order)
        assert tuple(paid_bar.x) == tuple(expected[t][0] for t in order)
        assert tuple(lost_bar.x) == tuple(expected[t][1] for t in order)

    def test_a_tag_list_that_cannot_be_read_is_counted_not_fatal(self, tmp_path, monkeypatch):
        db = _small(tmp_path, [_Spec(1, tags_a=("BTC",)), _Spec(0, tags_a=("BTC",))])
        conn = sqlite3.connect(db)
        with conn:
            conn.execute("UPDATE contracts SET tags = 'not json' WHERE ticker = 'B1'")
            conn.execute("UPDATE contracts SET tags = '{\"a\": 1}' WHERE ticker = 'B2'")
        conn.close()
        _, charts = _build(tmp_path, monkeypatch, db)
        (paid_bar, _), kwargs = charts["cat-tags"]
        assert tuple(paid_bar.y) == ("BTC",)
        assert "2 tag lists could not be read" in kwargs["note"]

    def test_no_tags_at_all_says_so(self, tmp_path, monkeypatch):
        text, charts = _build(tmp_path, monkeypatch, _small(tmp_path, [_Spec(1), _Spec(0)]))
        assert "cat-tags" not in charts and "cat-pairs" in charts
        assert "no tags chart" in text


# ─── Over time ────────────────────────────────────────────────────────────────

class TestOverTime:
    @pytest.mark.parametrize("first, last, months", [
        ("2025-11", "2026-02", ["2025-11", "2025-12", "2026-01", "2026-02"]),
        ("2025-03", "2025-03", ["2025-03"]),
        ("2025-03", "2025-01", [])])
    def test_the_month_range_is_every_month_from_one_to_the_other(self, first, last, months):
        assert pair_page._month_range(first, last) == months

    def test_months_are_the_utc_months_of_the_first_rows_and_of_every_row(self, fixture_page):
        _, charts, _ = fixture_page
        first_months = [_month(rows[0]["ts"]) for rows in ROWS]
        row_months = [_month(row["ts"]) for rows in ROWS for row in rows]
        months = ["2025-02", "2025-03", "2025-04", "2025-05", "2025-06"]
        assert min(first_months + row_months) == months[0]
        assert max(first_months + row_months) == months[-1]
        (new,), _ = charts["time-new"]
        assert tuple(new.x) == tuple(months)
        assert tuple(new.y) == tuple(first_months.count(m) for m in months)
        (rows,), _ = charts["time-rows"]
        assert tuple(rows.x) == tuple(months)
        assert tuple(rows.y) == tuple(row_months.count(m) for m in months)
        assert sum(rows.y) == 52 and sum(new.y) == 4

    def test_the_share_paid_by_first_month_leaves_gaps_where_no_pair_paid_or_lost(
            self, fixture_page):
        _, charts, _ = fixture_page
        (line,), kwargs = charts["time-paid"]
        first_months = [_month(rows[0]["ts"]) for rows in ROWS]
        months = ["2025-02", "2025-03", "2025-04", "2025-05", "2025-06"]
        expected = []
        for month in months:
            outcomes = [o for o, m in zip(OUTCOMES, first_months, strict=True)
                        if m == month and o is not None]
            expected.append(None if not outcomes else 100.0 * sum(outcomes) / len(outcomes))
        assert tuple(line.y) == tuple(expected) == (100.0, 100.0, None, None, 0.0)
        assert line.connectgaps is False
        assert "Pairs that paid or lost: 1" in line.hovertext[0]

    def test_months_with_nothing_are_filled_between_the_first_and_the_last(self, tmp_path,
                                                                          monkeypatch):
        specs = [_Spec(1, first="2024-11-30 23:00", rows=[{}, {}, {}]),
                 _Spec(0, first="2025-02-01 00:00", rows=[{}])]
        _, charts = _build(tmp_path, monkeypatch, _small(tmp_path, specs))
        (new,), _ = charts["time-new"]
        assert tuple(new.x) == ("2024-11", "2024-12", "2025-01", "2025-02")
        assert tuple(new.y) == (1, 0, 0, 1)
        # The first pair's rows run past midnight into December (UTC)
        (rows,), _ = charts["time-rows"]
        assert tuple(rows.y) == (1, 2, 0, 1)

    def test_a_database_with_no_pairs_draws_no_time_charts(self, tmp_path, monkeypatch):
        text, charts = _build(tmp_path, monkeypatch, _small(tmp_path, []))
        assert "time-new" not in charts and "The database holds no pairs" in text


# ─── What the sample sections are checked against ─────────────────────────────

# The movement measures and windows, as the plan names them
MEASURES = ["a_mid", "b_mid", "mid_spread", "ask_spread", "bid_spread"]
WINDOWS = [("1h", "1 hour"), ("1d", "1 day"), ("1w", "7 days"), ("1m", "30 days")]
PAID_PAIRS = [i for i, outcome in enumerate(OUTCOMES) if outcome == 1]
LOST_PAIRS = [i for i, outcome in enumerate(OUTCOMES) if outcome == 0]
ALL_PAIRS = list(range(len(fx.PAIRS)))
_PERCENTS = [5, 25, 50, 75, 95]


def _values(column, pairs=ALL_PAIRS):
    """The column's values over every hourly row of the given pairs, the empty ones dropped."""
    return [row[column] for i in pairs for row in ROWS[i] if row[column] is not None]


def _five(values):
    """(5th, 25th, 50th, 75th, 95th percentile) of the values, by numpy; None when none."""
    if not values:
        return None
    return tuple(float(v) for v in np.percentile(values, _PERCENTS))


def _drawn(trace):
    """A box trace as {x label: (lower whisker, q1, median, q3, upper whisker)}."""
    return dict(zip(trace.x, zip(trace.lowerfence, trace.q1, trace.median, trace.q3,
                                 trace.upperfence, strict=True), strict=True))


def _section_text(text, sec_id):
    """One section's HTML with its entities read back (an apostrophe is &#x27; in the page)."""
    start = text.index(f'<section id="{sec_id}">')
    return html.unescape(text[start:text.index("</section>", start)])


def _sample_line(rows, total, step):
    """The sentence every section that reads the sample opens with, as the plan words it."""
    if step == 1:
        return f"Sample: all {rows:,} hourly rows of the database (K = 1)."
    return (f"Sample: {rows:,} of the database's {total:,} hourly rows: one hour in every "
            f"{step} of each pair (K = {step}); every sampled row counts once.")


def _read(db):
    """Read the sample of a database through the page's own reader."""
    conn = pair_db.open_read_only(db)
    try:
        return pair_page._read_sample(conn)
    finally:
        conn.close()


def _sorted(array):
    """An array sorted, the empty values (NaN) last, to compare two samples row for row."""
    return np.sort(np.asarray(array, dtype=float))


def _fixture_arrays():
    """Every column of the sample as the fixture's own rows give it (NaN for empty)."""
    arrays = {}
    for column in pair_features.SNAPSHOT_COLUMNS:
        arrays[column] = np.array([np.nan if row[column] is None else row[column]
                                   for rows in ROWS for row in rows], dtype=float)
    arrays["ladder"] = np.array([float(a.event_ticker == b.event_ticker)
                                 for (a, b), rows in zip(fx.PAIRS, ROWS, strict=True)
                                 for _ in rows])
    arrays["gap_days"] = np.array([float((b.stated_deadline - a.stated_deadline).days)
                                   for (a, b), rows in zip(fx.PAIRS, ROWS, strict=True)
                                   for _ in rows])
    arrays["paid"] = np.array([np.nan if outcome is None else float(outcome)
                               for outcome, rows in zip(OUTCOMES, ROWS, strict=True)
                               for _ in rows])
    return arrays


def _marked_pairs(tmp_path, pairs, rows, name="marked.sqlite"):
    """
    A database of `pairs` pairs of `rows` hourly rows each, every row marked.

    Row i of a pair has a_hours_to_deadline = i, and the pair's gap in days is 10
    plus its number less one, so a sampled row says which pair and which hour it is.
    """
    specs = [_Spec(n % 2, gap=10 + n, rows=[{"a_hours_to_deadline": float(i)}
                                            for i in range(rows)])
             for n in range(pairs)]
    return _small(tmp_path, specs, name=name)


# ─── The sample ───────────────────────────────────────────────────────────────

class TestSample:
    def test_a_database_that_fits_is_read_whole(self, pair_data_db):
        sample = _read(pair_data_db)
        assert (sample.rows, sample.total, sample.step) == (52, 52, 1)
        arrays = _fixture_arrays()
        assert list(sample.columns) == [*pair_features.SNAPSHOT_COLUMNS, "ladder", "gap_days",
                                        "paid"]
        for name, expected in arrays.items():
            assert sample.columns[name].dtype == np.float64, name
            np.testing.assert_array_equal(_sorted(sample.columns[name]), _sorted(expected),
                                          err_msg=name)

    def test_empty_values_are_nan_and_an_impossible_pairs_paid_is_empty(self, tmp_path):
        db = _small(tmp_path, [_Spec(1, rows=[{"a_yes_ask": 0.5}, {}]), _Spec(None, rows=[{}])])
        sample = _read(db)
        assert sample.rows == 3
        assert sorted(np.isnan(sample.columns["a_yes_ask"])) == [False, True, True]
        assert sorted(np.isnan(sample.columns["paid"])) == [False, False, True]
        assert sorted(sample.columns["paid"][~np.isnan(sample.columns["paid"])]) == [1.0, 1.0]

    @pytest.mark.parametrize("limit, step", [
        (200_000, 1), (52, 1), (51, 2), (26, 2), (25, 3), (10, 6), (1, 52), (0, 52), (-5, 52)])
    def test_k_is_the_rows_over_the_limit_rounded_up_and_at_least_one(
            self, monkeypatch, pair_data_db, limit, step):
        monkeypatch.setattr(config, "PAIR_PAGE_SAMPLE_ROWS", limit)
        assert _read(pair_data_db).step == step

    def test_the_default_limit_is_read_when_the_sample_is_read(self, monkeypatch, pair_data_db):
        assert config.PAIR_PAGE_SAMPLE_ROWS == 200_000
        assert _read(pair_data_db).step == 1
        monkeypatch.setattr(config, "PAIR_PAGE_SAMPLE_ROWS", 20)
        assert _read(pair_data_db).step == 3

    def test_a_row_is_in_when_its_pair_and_hour_leave_no_remainder(self, monkeypatch,
                                                                   pair_data_db):
        monkeypatch.setattr(config, "PAIR_PAGE_SAMPLE_ROWS", 10)
        sample = _read(pair_data_db)
        assert sample.step == 6
        # The rule, worked out here in Python from each row's pair number and hour
        picked = [row["a_hours_to_deadline"]
                  for number, rows in enumerate(ROWS, start=1) for row in rows
                  if (number * 7919 + row["ts"] // _HOUR) % 6 == 0]
        assert 0 < len(picked) < 52
        assert sample.rows == len(picked)
        np.testing.assert_array_equal(_sorted(sample.columns["a_hours_to_deadline"]),
                                      _sorted(picked))
        # ... and the other columns of those rows come with them
        asked = [row["a_yes_ask"] for number, rows in enumerate(ROWS, start=1) for row in rows
                 if (number * 7919 + row["ts"] // _HOUR) % 6 == 0]
        np.testing.assert_array_equal(
            _sorted(sample.columns["a_yes_ask"]),
            _sorted([np.nan if v is None else v for v in asked]))

    def test_each_pair_gives_one_hour_in_every_k_and_the_pairs_start_at_different_hours(
            self, tmp_path, monkeypatch):
        db = _marked_pairs(tmp_path, pairs=5, rows=60)
        monkeypatch.setattr(config, "PAIR_PAGE_SAMPLE_ROWS", 50)
        sample = _read(db)
        assert (sample.total, sample.step, sample.rows) == (300, 6, 50)
        first_hour = int(datetime(2025, 3, 1, tzinfo=UTC).timestamp()) // _HOUR
        gaps = sample.columns["gap_days"]
        marks = sample.columns["a_hours_to_deadline"]
        starts = set()
        for number in range(1, 6):
            hours = sorted(marks[gaps == 9 + number])
            # 60 consecutive hours hold exactly ten of the one in six
            assert len(hours) == 10
            assert [b - a for a, b in zip(hours, hours[1:], strict=False)] == [6.0] * 9
            assert all((number * 7919 + first_hour + int(h)) % 6 == 0 for h in hours)
            starts.add(int(hours[0]))
        # Pair numbers 1 to 5 times 7919 leave different remainders, so the hours differ
        assert len(starts) > 1

    def test_every_row_is_in_when_the_database_is_no_bigger_than_the_limit(
            self, tmp_path, monkeypatch):
        db = _marked_pairs(tmp_path, pairs=4, rows=25)
        monkeypatch.setattr(config, "PAIR_PAGE_SAMPLE_ROWS", 100)
        sample = _read(db)
        assert (sample.rows, sample.total, sample.step) == (100, 100, 1)
        monkeypatch.setattr(config, "PAIR_PAGE_SAMPLE_ROWS", 99)
        thinned = _read(db)
        assert thinned.step == 2 and 0 < thinned.rows < 100

    def test_the_same_database_gives_the_same_sample(self, tmp_path, monkeypatch):
        db = _marked_pairs(tmp_path, pairs=3, rows=40)
        monkeypatch.setattr(config, "PAIR_PAGE_SAMPLE_ROWS", 17)
        first, second = _read(db), _read(db)
        assert first.step == 8 and first.rows == second.rows
        for name in first.columns:
            np.testing.assert_array_equal(first.columns[name], second.columns[name])

    def test_the_chunk_size_changes_nothing_but_how_many_rows_are_fetched_at_once(
            self, tmp_path, monkeypatch):
        db = _marked_pairs(tmp_path, pairs=4, rows=30)
        whole = _read(db)
        monkeypatch.setattr(pair_page, "_SAMPLE_CHUNK_ROWS", 7)
        pieces = _read(db)
        assert pieces.rows == whole.rows == 120
        for name in whole.columns:
            np.testing.assert_array_equal(pieces.columns[name], whole.columns[name])
        assert pair_page._SAMPLE_CHUNK_ROWS != 20_000
        monkeypatch.undo()
        assert pair_page._SAMPLE_CHUNK_ROWS == 20_000

    def test_a_database_with_no_hourly_row_gives_an_empty_sample(self, tmp_path):
        sample = _read(_small(tmp_path, [_Spec(1, rows=[]), _Spec(0, rows=[])]))
        assert (sample.rows, sample.total, sample.step) == (0, 0, 1)
        assert all(len(column) == 0 for column in sample.columns.values())

    def test_the_hourly_table_is_scanned_once_and_never_once_for_each_pair(self, pair_data_db):
        conn = pair_db.open_read_only(pair_data_db)
        try:
            traced = []
            conn.set_trace_callback(traced.append)
            pair_page._read_sample(conn)
            statements = [s for s in traced if "snapshots" in s]
        finally:
            conn.close()
        # The row count, then one SELECT that reads the hourly table once
        assert len(statements) == 2
        assert statements[0] == "SELECT COUNT(*) FROM snapshots"
        assert statements[1].count("snapshots AS s") == 1
        assert statements[1].count("SELECT") == 1

    def test_every_pass_over_the_whole_hourly_table_reads_it_in_key_order(
            self, tmp_path, monkeypatch, pair_data_db):
        # A build of the test database, every statement that touches the hourly table
        # kept with the plan SQLite gives it
        monkeypatch.setattr(config, "PAIR_PAGE_SAMPLE_ROWS", 20)
        seen = []
        real = pair_db.open_read_only

        def traced(path, *args, **kwargs):
            conn = real(path, *args, **kwargs)
            conn.set_trace_callback(seen.append)
            return conn

        monkeypatch.setattr(pair_db, "open_read_only", traced)
        _build(tmp_path, monkeypatch, pair_data_db)
        conn = pair_db.open_read_only(pair_data_db)
        try:
            plans = {sql: [row[-1] for row in conn.execute("EXPLAIN QUERY PLAN " + sql)]
                     for sql in dict.fromkeys(seen) if "snapshots" in sql}
        finally:
            conn.close()
        passes = {sql: plan for sql, plan in plans.items()
                  if "CROSS JOIN snapshots AS s" in sql}
        # The three passes over every row: the hours chart, the sample and the column figures
        assert len(passes) == 3, [sql[:60] for sql in passes]
        assert sum("% 3 = 0" in sql for sql in passes) == 1
        for sql, plan in passes.items():
            # Pairs first, then each pair's rows by their key
            assert plan[0].startswith("SCAN p"), (sql[:60], plan)
            assert "SEARCH s USING PRIMARY KEY (pair_id=?)" in plan, (sql[:60], plan)
        # Nothing walks the hourly table in time order, which would jump about the file
        assert not [sql[:60] for sql, plan in plans.items()
                    if any(line.startswith("SCAN s USING INDEX") for line in plan)]

    def test_the_sample_is_read_once_for_every_section_that_needs_it(
            self, tmp_path, monkeypatch, pair_data_db):
        calls = []
        real = pair_page._read_sample

        def spy(conn):
            calls.append(1)
            return real(conn)

        monkeypatch.setattr(pair_page, "_read_sample", spy)
        _build(tmp_path, monkeypatch, pair_data_db)
        assert calls == [1]

    def test_every_section_that_reads_it_says_how_many_rows_and_what_k_is(
            self, tmp_path, monkeypatch, pair_data_db):
        monkeypatch.setattr(config, "PAIR_PAGE_SAMPLE_ROWS", 10)
        text, _ = _build(tmp_path, monkeypatch, pair_data_db)
        sample = _read(pair_data_db)
        assert sample.step == 6
        line = _sample_line(sample.rows, 52, 6)
        for sec_id in ("sec-movement", "sec-volume", "sec-columns", "sec-correlations"):
            assert line in _section_text(text, sec_id), sec_id
        for sec_id in ("sec-overview", "sec-who-pays", "sec-spreads", "sec-categories",
                       "sec-over-time"):
            assert "Sample:" not in _section_text(text, sec_id), sec_id

    def test_a_whole_database_sample_says_k_is_one(self, fixture_page):
        text, _, _ = fixture_page
        for sec_id in ("sec-movement", "sec-volume", "sec-columns", "sec-correlations"):
            assert _sample_line(52, 52, 1) in _section_text(text, sec_id), sec_id

    def test_a_sample_that_cannot_be_read_is_one_warning_and_a_line_in_each_section_using_it(
            self, tmp_path, monkeypatch, pair_data_db, caplog):
        caplog.set_level(logging.WARNING)
        calls = []

        def broken(conn):
            calls.append(1)
            raise sqlite3.OperationalError("disk I/O error")

        monkeypatch.setattr(pair_page, "_read_sample", broken)
        text, charts = _build(tmp_path, monkeypatch, pair_data_db)
        # Read once, remembered for the next sections
        assert calls == [1]
        for heading in ("Movement", "Volume and open interest", "Correlations"):
            assert (f"The {heading} section could not be built (RuntimeError: the sample of "
                    "hourly rows could not be read (OperationalError: disk I/O error))") in text
        # The Columns table is drawn with what the whole table gives, and says so
        columns = _table_after(_Dom(text), "Column")
        assert len(columns) == 1 + 52
        assert columns[1][2] == "100.0%" and columns[1][4:] == ["—", "—", "—"]
        assert "The sample of hourly rows could not be read (OperationalError: disk I/O error)" \
            in _section_text(text, "sec-columns")
        # Everything else still draws
        assert {"who-category", "spreads-ask", "cat-pairs", "time-new"} <= set(charts)
        assert not {"move-a-mid", "vol-volume", "corr-heatmap"} & set(charts)
        messages = [r.getMessage() for r in _warnings(caplog)]
        assert messages.count("Pairs page: the sample of hourly rows could not be read") == 1
        assert sum("section could not be built" in m for m in messages) == 3


# ─── Movement ─────────────────────────────────────────────────────────────────

class TestMovement:
    def test_the_measures_and_windows_are_the_plans(self):
        # The page reads the names off the columns; these are the plan's, typed once here
        assert pair_page._movement_measures() == MEASURES
        assert pair_page._windows_of("_chg_") == [suffix for suffix, _ in WINDOWS]
        assert [suffix for suffix, _ in config.PAIR_FEATURE_WINDOWS] == [s for s, _ in WINDOWS]
        assert [pair_page._window_label(suffix) for suffix, _ in WINDOWS] == [
            words for _, words in WINDOWS]

    @pytest.mark.parametrize("measure", MEASURES)
    def test_a_box_for_paid_and_one_for_lost_in_each_window_worked_out_by_numpy(
            self, fixture_page, measure):
        _, charts, _ = fixture_page
        traces, kwargs = charts["move-" + measure.replace("_", "-")]
        assert kwargs["layout"] == {"boxmode": "group"}
        assert kwargs["xaxis"]["categoryarray"] == [words for _, words in WINDOWS]
        by_name = {trace.name: trace for trace in traces}
        for name, pairs in (("Paid", PAID_PAIRS), ("Lost", LOST_PAIRS)):
            expected = {}
            for suffix, words in WINDOWS:
                five = _five(_values(f"{measure}_chg_{suffix}", pairs))
                if five is not None:
                    expected[words] = five
            if not expected:
                assert name not in by_name
                continue
            drawn = _drawn(by_name[name])
            assert list(drawn) == list(expected), (measure, name)
            for words, five in expected.items():
                assert drawn[words] == pytest.approx(five), (measure, name, words)

    def test_the_fixture_charts_have_both_kinds_of_box_somewhere(self, fixture_page):
        _, charts, _ = fixture_page
        names = {trace.name for measure in MEASURES
                 for trace in charts["move-" + measure.replace("_", "-")][0]}
        assert names == {"Paid", "Lost"}

    def test_the_impossible_pairs_rows_are_in_neither_box(self, fixture_page):
        _, charts, _ = fixture_page
        traces, _ = charts["move-a-mid"]
        with_impossible = {
            name: _five(_values("a_mid_chg_1h", pairs + [3]))
            for name, pairs in (("Paid", PAID_PAIRS), ("Lost", LOST_PAIRS))}
        without = {name: _five(_values("a_mid_chg_1h", pairs))
                   for name, pairs in (("Paid", PAID_PAIRS), ("Lost", LOST_PAIRS))}
        # The test means something: the impossible pair's rows would change a box
        assert with_impossible != without
        for trace in traces:
            assert _drawn(trace)["1 hour"] == pytest.approx(without[trace.name])

    def test_a_box_is_worked_out_by_hand(self, tmp_path, monkeypatch):
        specs = [_Spec(1, rows=[{"mid_spread_chg_1h": float(v)} for v in (1, 2, 3, 4, 5)]),
                 _Spec(0, rows=[{"mid_spread_chg_1h": 10.0}, {"mid_spread_chg_1h": 20.0}]),
                 # An impossible pair's rows, and a row with no figure, are left out
                 _Spec(None, rows=[{"mid_spread_chg_1h": 1000.0}]),
                 _Spec(1, rows=[{}])]
        _, charts = _build(tmp_path, monkeypatch, _small(tmp_path, specs))
        (paid, lost), kwargs = charts["move-mid-spread"]
        # 5th, 25th, 50th, 75th, 95th percentile, linear between neighbours
        assert _drawn(paid) == {"1 hour": pytest.approx((1.2, 2.0, 3.0, 4.0, 4.8))}
        assert _drawn(lost) == {"1 hour": pytest.approx((10.5, 12.5, 15.0, 17.5, 19.5))}
        assert (paid.name, lost.name) == ("Paid", "Lost")
        assert paid.marker.color == pair_page._PAID_COLOR
        assert lost.marker.color == pair_page._LOST_COLOR
        assert "1 hour 5 / 2; 1 day 0 / 0; 7 days 0 / 0; 30 days 0 / 0" in kwargs["note"]

    def test_a_window_with_no_figure_in_one_group_leaves_only_that_box_out(
            self, tmp_path, monkeypatch):
        specs = [_Spec(1, rows=[{"a_mid_chg_1h": 1.0, "a_mid_chg_1d": 2.0}]),
                 _Spec(0, rows=[{"a_mid_chg_1d": 3.0, "a_mid_chg_1w": 4.0}])]
        _, charts = _build(tmp_path, monkeypatch, _small(tmp_path, specs))
        (paid, lost), kwargs = charts["move-a-mid"]
        assert list(_drawn(paid)) == ["1 hour", "1 day"]
        assert list(_drawn(lost)) == ["1 day", "7 days"]
        # The windows keep their order on the axis whichever box comes first
        assert kwargs["xaxis"]["categoryorder"] == "array"
        assert kwargs["xaxis"]["categoryarray"] == ["1 hour", "1 day", "7 days", "30 days"]

    def test_a_measure_with_no_figure_anywhere_has_no_chart_and_one_line(
            self, tmp_path, monkeypatch):
        specs = [_Spec(1, rows=[{"a_mid_chg_1h": 1.0}]), _Spec(0, rows=[{"a_mid_chg_1h": 2.0}])]
        text, charts = _build(tmp_path, monkeypatch, _small(tmp_path, specs))
        assert "move-a-mid" in charts and "move-b-mid" not in charts
        assert "move-bid-spread" not in charts
        section = _section_text(text, "sec-movement")
        assert ("No sampled row of a pair that paid or lost has a change in contract B's mid, "
                "so there is no chart for it.") in section
        assert "No sampled row of a pair that paid or lost has a change in bid spread" in section

    def test_only_impossible_pairs_have_nothing_to_split_and_no_rows_have_nothing_to_read(
            self, tmp_path, monkeypatch):
        impossible = _small(tmp_path, [_Spec(None, rows=[{"a_mid_chg_1h": 1.0}])],
                            name="impossible.sqlite")
        text, charts = _build(tmp_path, monkeypatch, impossible)
        assert pair_page.NOTHING_TO_DRAW in _section_text(text, "sec-movement")
        assert not [c for c in charts if c.startswith("move-")]
        empty = _small(tmp_path, [_Spec(1, rows=[])], name="empty.sqlite")
        text, charts = _build(tmp_path, monkeypatch, empty)
        assert pair_page.NO_HOURLY_ROWS in _section_text(text, "sec-movement")
        assert not [c for c in charts if c.startswith("move-")]

    def test_the_box_figures_are_plain_floats_and_no_raw_points_are_in_the_page(
            self, fixture_page):
        text, charts, _ = fixture_page
        for measure in MEASURES:
            traces, _ = charts["move-" + measure.replace("_", "-")]
            for trace in traces:
                for attribute in ("lowerfence", "q1", "median", "q3", "upperfence"):
                    assert all(type(v) is float for v in getattr(trace, attribute))
                assert trace.y is None and trace.type == "box"
        assert "bdata" not in text

    def test_the_words_for_a_window_follow_the_configured_windows(self, monkeypatch):
        monkeypatch.setattr(config, "PAIR_FEATURE_WINDOWS", (
            ("1h", 3_600), ("2d", 172_800), ("90m", 5_400), ("5h", 18_000), ("1d", 86_400)))
        assert [pair_page._window_label(s) for s in ("1h", "2d", "90m", "5h", "1d")] == [
            "1 hour", "2 days", "5400 seconds", "5 hours", "1 day"]
        # A window the configuration no longer has is named by its suffix
        assert pair_page._window_label("1w") == "1w"

    def test_a_measure_is_named_in_words(self):
        assert [pair_page._measure_words(m) for m in MEASURES] == [
            "contract A's mid", "contract B's mid", "mid spread", "ask spread", "bid spread"]


# ─── Volume and open interest ─────────────────────────────────────────────────

class TestVolume:
    def test_the_windows_are_the_columns_own(self):
        assert pair_page._windows_of("_volume_", ("a", "b")) == [s for s, _ in WINDOWS]

    def test_the_volume_boxes_use_the_rows_that_traded_every_row_of_every_pair(
            self, fixture_page):
        _, charts, _ = fixture_page
        (a, b), kwargs = charts["vol-volume"]
        assert (a.name, b.name) == ("Contract A (earlier)", "Contract B (later)")
        assert kwargs["yaxis"] == {"type": "log"} and kwargs["layout"] == {"boxmode": "group"}
        assert kwargs["xaxis"]["categoryarray"] == [words for _, words in WINDOWS]
        for trace, leg in ((a, "a"), (b, "b")):
            drawn = _drawn(trace)
            expected = {}
            for suffix, words in WINDOWS:
                # Zero cannot sit on a log axis; the impossible pair's rows count here
                five = _five([v for v in _values(f"{leg}_volume_{suffix}") if v > 0])
                if five is not None:
                    expected[words] = five
            assert list(drawn) == list(expected) == [words for _, words in WINDOWS]
            for words, five in expected.items():
                assert drawn[words] == pytest.approx(five), (leg, words)
        # Every value drawn is above zero, so the log axis can show it
        assert all(v > 0 for trace in (a, b) for v in (*trace.lowerfence, *trace.upperfence))

    def test_the_impossible_pairs_rows_count_in_the_volume_boxes(self, fixture_page):
        _, charts, _ = fixture_page
        (a, _b), _ = charts["vol-volume"]
        with_all = _five([v for v in _values("a_volume_1d") if v > 0])
        without = _five([v for v in _values("a_volume_1d", [0, 1, 2]) if v > 0])
        assert with_all != without
        assert _drawn(a)["1 day"] == pytest.approx(with_all)

    def test_open_interest_boxes_are_the_positive_values_on_a_log_axis(self, fixture_page):
        _, charts, _ = fixture_page
        (a, b), kwargs = charts["vol-oi"]
        assert kwargs["yaxis"] == {"type": "log"}
        assert (a.name, b.name) == ("Contract A (earlier)", "Contract B (later)")
        for trace, column in ((a, "a_open_interest"), (b, "b_open_interest")):
            assert _drawn(trace) == {"Open interest": pytest.approx(
                _five([v for v in _values(column) if v > 0]))}
        assert "Rows drawn, contract A / contract B: 52 / 51" in kwargs["note"]
        # Said in words the page defines: no bare "candle"
        assert "hourly price record (Kalshi's hourly candle)" in kwargs["note"]

    def test_the_table_gives_the_share_of_rows_with_no_trades_in_each_window(
            self, fixture_page):
        _, _, dom = fixture_page
        table = _table_after(dom, "Window")
        assert table[0] == ["Window", "Contract A (earlier)", "Contract B (later)"]
        assert [row[0] for row in table[1:]] == [words for _, words in WINDOWS]
        for (suffix, _), row in zip(WINDOWS, table[1:], strict=True):
            for leg, cell in (("a", row[1]), ("b", row[2])):
                known = _values(f"{leg}_volume_{suffix}")
                idle = sum(1 for v in known if v == 0)
                assert cell == f"{100 * idle / len(known):.1f}% ({idle} of {len(known)})"
        # Contract B trades only every six hours, so most of its hours have no volume
        assert table[1][2] == "59.6% (31 of 52)"

    def test_rows_with_no_volume_figure_are_not_in_the_base_of_the_table(
            self, tmp_path, monkeypatch):
        specs = [_Spec(1, rows=[{"a_volume_1h": 0.0}, {"a_volume_1h": 5.0}, {}]),
                 _Spec(None, rows=[{"a_volume_1h": 0.0}])]
        text, charts = _build(tmp_path, monkeypatch, _small(tmp_path, specs))
        table = _table_after(_Dom(text), "Window")
        assert table[1][1] == "66.7% (2 of 3)" and table[1][2] == "—"
        (a,), _ = charts["vol-volume"]
        assert _drawn(a) == {"1 hour": pytest.approx((5.0,) * 5)}

    def test_a_database_where_nothing_trades_has_no_volume_chart_and_says_so(
            self, tmp_path, monkeypatch):
        specs = [_Spec(1, rows=[{"a_volume_1h": 0.0, "b_volume_1h": 0.0, "a_open_interest": 0.0}])]
        text, charts = _build(tmp_path, monkeypatch, _small(tmp_path, specs))
        assert "vol-volume" not in charts and "vol-oi" not in charts
        section = _section_text(text, "sec-volume")
        assert "no volume chart" in section and "no open interest chart" in section
        assert _table_after(_Dom(text), "Window")[1][1] == "100.0% (1 of 1)"

    def test_rows_with_no_open_interest_or_zero_are_counted_apart(self, tmp_path, monkeypatch):
        specs = [_Spec(1, rows=[{"a_open_interest": 100.0, "b_open_interest": 0.0},
                                {"a_open_interest": 0.0}, {}]),
                 _Spec(0, rows=[{"a_open_interest": 400.0, "b_open_interest": 0.0}])]
        _, charts = _build(tmp_path, monkeypatch, _small(tmp_path, specs))
        (a,), kwargs = charts["vol-oi"]
        # Only contract A has a positive value, so there is one box
        assert a.name == "Contract A (earlier)"
        assert _drawn(a) == {"Open interest": pytest.approx(_five([100.0, 400.0]))}
        assert "Rows drawn, contract A / contract B: 2 / 0" in kwargs["note"]
        assert "are not drawn: 1 / 2" in kwargs["note"]

    def test_no_hourly_rows_has_nothing_to_read(self, tmp_path, monkeypatch):
        text, charts = _build(tmp_path, monkeypatch, _small(tmp_path, [_Spec(1, rows=[])]))
        assert pair_page.NO_HOURLY_ROWS in _section_text(text, "sec-volume")
        assert "vol-volume" not in charts


# ─── Columns ──────────────────────────────────────────────────────────────────

def _cell_number(cell):
    """A figure the table shows (three significant digits, thousands separators) as a float."""
    return float(cell.replace(",", ""))


class TestColumns:
    def test_the_figure_has_three_significant_digits_and_a_dash_for_none(self):
        figure = pair_page._figure
        assert [figure(v) for v in (0.45, 0.07, 12.34, 123.4, 3300.0, 1234567.0, -0.0123, 0.0)] \
            == ["0.450", "0.0700", "12.3", "123", "3,300", "1,234,567", "-0.0123", "0"]
        assert [figure(v) for v in (0.00001234, 5.0, 99.4, 1000.4)] == [
            "1.23e-05", "5.00", "99.4", "1,000"]
        assert [figure(v) for v in (None, float("nan"), float("inf"), float("-inf"))] == ["—"] * 4

    def test_every_column_is_listed_in_order_with_its_meaning(self, fixture_page):
        _, _, dom = fixture_page
        table = _table_after(dom, "Column")
        assert table[0] == ["Column", "Meaning", "Filled", "Mean", "Median", "5th percentile",
                            "95th percentile"]
        names = [row[0] for row in table[1:]]
        assert names == [*pair_features.SNAPSHOT_COLUMNS, "ladder", "gap_days"]
        assert len(names) == 52
        for row in table[1:]:
            assert row[1] == pair_features.COLUMN_MEANINGS[row[0]]

    def test_the_share_filled_and_the_mean_are_worked_out_by_hand_over_every_row(
            self, fixture_page):
        _, _, dom = fixture_page
        arrays = _fixture_arrays()
        for row in _table_after(dom, "Column")[1:]:
            name = row[0]
            have = arrays[name][~np.isnan(arrays[name])]
            assert row[2] == f"{100 * len(have) / 52:.1f}%", name
            if len(have):
                assert _cell_number(row[3]) == pytest.approx(sum(have) / len(have),
                                                             rel=6e-3, abs=1e-12), name
            else:
                assert row[3] == "—", name

    def test_the_median_and_the_5th_and_95th_percentile_are_numpys_over_the_sample(
            self, fixture_page):
        _, _, dom = fixture_page
        arrays = _fixture_arrays()
        for row in _table_after(dom, "Column")[1:]:
            have = arrays[row[0]][~np.isnan(arrays[row[0]])]
            if not len(have):
                assert row[4:] == ["—", "—", "—"], row[0]
                continue
            p5, median, p95 = np.percentile(have, [5, 50, 95])
            for cell, expected in zip(row[4:], (median, p5, p95), strict=True):
                assert _cell_number(cell) == pytest.approx(float(expected), rel=6e-3,
                                                           abs=1e-12), (row[0], cell)

    def test_the_pair_columns_count_once_for_each_hourly_row_of_their_pair(self, fixture_page):
        _, _, dom = fixture_page
        rows = {row[0]: row for row in _table_after(dom, "Column")[1:]}
        weights = [len(r) for r in ROWS]
        ladders = [int(a.event_ticker == b.event_ticker) for a, b in fx.PAIRS]
        assert rows["ladder"][2] == "100.0%"
        assert _cell_number(rows["ladder"][3]) == pytest.approx(
            sum(w * v for w, v in zip(weights, ladders, strict=True)) / 52, rel=6e-3)
        assert rows["gap_days"][3] == "14.0"
        assert rows["gap_days"][4:] == ["14.0", "14.0", "14.0"]

    def test_a_column_nothing_fills_reads_dashes_and_a_constant_column_reads_itself(
            self, tmp_path, monkeypatch):
        specs = [_Spec(1, rows=[{"fee": 0.25, "a_yes_ask": 0.4}, {"fee": 0.25}]),
                 _Spec(0, rows=[{"fee": 0.25}])]
        text, _ = _build(tmp_path, monkeypatch, _small(tmp_path, specs))
        rows = {row[0]: row for row in _table_after(_Dom(text), "Column")[1:]}
        assert rows["b_volume_1m"][2:] == ["0.0%", "—", "—", "—", "—"]
        assert rows["fee"][2:] == ["100.0%", "0.250", "0.250", "0.250", "0.250"]
        assert rows["a_yes_ask"][2:] == ["33.3%", "0.400", "0.400", "0.400", "0.400"]
        assert 'class="warn"' not in text

    def test_the_share_and_the_mean_read_every_row_while_the_median_reads_the_sample(
            self, tmp_path, monkeypatch):
        db = _marked_pairs(tmp_path, pairs=5, rows=60)
        monkeypatch.setattr(config, "PAIR_PAGE_SAMPLE_ROWS", 50)
        sample = _read(db)
        assert sample.step == 6 and sample.rows == 50
        marks = sample.columns["a_hours_to_deadline"]
        # The test is only worth something if the sample's own mean and median differ
        assert abs(float(marks.mean()) - 29.5) > 0.05
        text, _ = _build(tmp_path, monkeypatch, db)
        row = {r[0]: r for r in _table_after(_Dom(text), "Column")[1:]}["a_hours_to_deadline"]
        assert row[2] == "100.0%" and row[3] == "29.5"
        p5, median, p95 = np.percentile(marks, [5, 50, 95])
        assert [_cell_number(c) for c in row[4:]] == pytest.approx(
            [float(median), float(p5), float(p95)], rel=6e-3)

    def test_a_database_with_no_hourly_row_still_lists_every_column(self, tmp_path,
                                                                    monkeypatch):
        text, _ = _build(tmp_path, monkeypatch, _small(tmp_path, [_Spec(1, rows=[])]))
        table = _table_after(_Dom(text), "Column")
        assert len(table) == 1 + 52
        assert all(row[2:] == ["—"] * 5 for row in table[1:])
        assert 'class="warn"' not in text

    def test_a_table_that_cannot_be_worked_out_is_one_line_and_the_others_still_draw(
            self, tmp_path, monkeypatch, pair_data_db):
        def boom(conn):
            raise sqlite3.OperationalError("no such column")

        monkeypatch.setattr(pair_page, "_exact_column_stats", boom)
        text, charts = _build(tmp_path, monkeypatch, pair_data_db)
        assert ("The Columns section could not be built (OperationalError: no such column)."
                in text)
        assert text.count('class="warn"') == 1
        assert {"who-category", "move-a-mid", "corr-heatmap"} <= set(charts)


# ─── Correlations ─────────────────────────────────────────────────────────────

def _expected_grid(arrays, names, floor=30):
    """
    Pearson correlations of every two columns over the rows where both have a value.

    A pair of columns with fewer than `floor` such rows, or with one column that never
    changes over them, is None.
    """
    grid = []
    for first in names:
        row = []
        for second in names:
            x, y = arrays[first], arrays[second]
            both = ~np.isnan(x) & ~np.isnan(y)
            if both.sum() < floor or np.ptp(x[both]) == 0 or np.ptp(y[both]) == 0:
                row.append(None)
            else:
                row.append(float(np.corrcoef(x[both], y[both])[0, 1]))
        grid.append(row)
    return grid


def _assert_grids_equal(drawn, expected):
    """Two grids agree cell for cell: blank together, the rest within the 3 decimals drawn."""
    assert len(drawn) == len(expected)
    for i, (drawn_row, expected_row) in enumerate(zip(drawn, expected, strict=True)):
        assert len(drawn_row) == len(expected_row)
        for j, (got, want) in enumerate(zip(drawn_row, expected_row, strict=True)):
            if want is None:
                assert got is None, (i, j, got)
            else:
                assert got is not None and abs(got - want) <= 6e-4, (i, j, got, want)


class TestCorrelations:
    def test_the_heatmap_is_every_numeric_column_and_paid_in_order(self, fixture_page):
        _, charts, _ = fixture_page
        (heat,), kwargs = charts["corr-heatmap"]
        names = [*pair_features.SNAPSHOT_COLUMNS, "ladder", "gap_days", "paid"]
        assert tuple(heat.x) == tuple(heat.y) == tuple(names)
        assert len(names) == 53
        assert (heat.zmin, heat.zmax) == (-1, 1)
        assert heat.colorscale[0][1] != heat.colorscale[-1][1]
        assert heat.colorscale[1][1] == "#ffffff"
        assert kwargs["yaxis"]["autorange"] == "reversed"

    def test_every_cell_is_numpys_correlation_over_the_rows_where_both_have_a_value(
            self, fixture_page):
        _, charts, _ = fixture_page
        (heat,), _ = charts["corr-heatmap"]
        arrays = _fixture_arrays()
        names = list(heat.x)
        expected = _expected_grid(arrays, names)
        _assert_grids_equal([list(row) for row in heat.z], expected)
        # The test means something: a good number of cells have a value, and many are blank
        filled = sum(1 for row in expected for v in row if v is not None)
        assert 300 < filled < 53 * 53 - 300

    def test_a_blank_square_is_a_json_null_and_the_hover_says_how_many_rows_it_has(
            self, fixture_page):
        text, charts, _ = fixture_page
        (heat,), _ = charts["corr-heatmap"]
        assert None in [v for row in heat.z for v in row]
        i, j = list(heat.x).index("a_yes_ask"), list(heat.x).index("a_yes_bid")
        arrays = _fixture_arrays()
        both = ~np.isnan(arrays["a_yes_ask"]) & ~np.isnan(arrays["a_yes_bid"])
        assert heat.text[i][j] == f"Rows with both: {int(both.sum()):,}"
        assert "null" in text

    def test_the_30_row_floor_and_a_column_with_no_spread_leave_blanks(self, tmp_path,
                                                                       monkeypatch):
        # Two pairs of 40 rows: 80 rows, so the whole database is the sample
        rows_1 = [{"mid_spread": float(i), "ask_spread": 2.0 * i + 1, "bid_spread": -float(i),
                   "a_width": 0.1, "a_open_interest": float(i) if i < 30 else None,
                   "b_open_interest": float(i) if i < 29 else None,
                   "a_volume_1h": float((i * i) % 7)} for i in range(40)]
        rows_2 = [{"mid_spread": 100.0 + i, "ask_spread": float(i % 5), "bid_spread": 3.0,
                   "a_width": 0.1, "a_open_interest": None, "b_open_interest": None,
                   "a_volume_1h": float((3 * i) % 11)} for i in range(40)]
        specs = [_Spec(1, rows=rows_1), _Spec(0, rows=rows_2)]
        _, charts = _build(tmp_path, monkeypatch, _small(tmp_path, specs))
        (heat,), _ = charts["corr-heatmap"]
        names = list(heat.x)
        at = {name: i for i, name in enumerate(names)}
        z = [list(row) for row in heat.z]
        # perfectly rising together, perfectly opposite, and with paid (1 on pair 1, 0 on pair 2)
        assert z[at["mid_spread"]][at["ask_spread"]] is not None
        assert z[at["mid_spread"]][at["mid_spread"]] == 1.0
        assert z[at["mid_spread"]][at["bid_spread"]] is not None
        # a_width never changes (0.1 on every row): its whole row and column are blank
        assert all(v is None for v in z[at["a_width"]])
        assert all(row[at["a_width"]] is None for row in z)
        # a_open_interest has exactly 30 rows: counted; b_open_interest has 29: blank
        assert z[at["a_open_interest"]][at["mid_spread"]] == 1.0
        assert z[at["a_open_interest"]][at["a_open_interest"]] == 1.0
        assert all(v is None for v in z[at["b_open_interest"]])
        # bid_spread is constant on pair 2 but not over both, so it still has a value
        assert z[at["bid_spread"]][at["bid_spread"]] == 1.0
        arrays = {name: np.full(80, np.nan) for name in names}
        for name in pair_features.SNAPSHOT_COLUMNS:
            for k, spec in enumerate(specs):
                for i, row in enumerate(spec.rows):
                    if row.get(name) is not None:
                        arrays[name][40 * k + i] = row[name]
        arrays["buyable"] = np.zeros(80)
        arrays["ladder"] = np.ones(80)
        arrays["gap_days"] = np.full(80, 14.0)
        arrays["paid"] = np.array([1.0] * 40 + [0.0] * 40)
        _assert_grids_equal(z, _expected_grid(arrays, names))
        # paid against the volume column, a real one: neither blank nor plus or minus 1
        value = z[at["paid"]][at["a_volume_1h"]]
        assert value is not None and abs(value) < 1

    def test_paid_is_blank_when_every_pair_is_impossible(self, tmp_path, monkeypatch):
        rows = [{"mid_spread": float(i), "ask_spread": float(i % 7)} for i in range(40)]
        text, charts = _build(tmp_path, monkeypatch, _small(tmp_path, [_Spec(None, rows=rows)]))
        (heat,), _ = charts["corr-heatmap"]
        names = list(heat.x)
        assert names[-1] == "paid"
        assert all(v is None for v in heat.z[-1])
        assert heat.z[names.index("mid_spread")][names.index("ask_spread")] is not None
        assert 'class="warn"' not in text

    def test_the_page_says_it_shows_columns_moving_together_and_not_why(self, fixture_page):
        text, _, _ = fixture_page
        section = _section_text(text, "sec-correlations")
        assert "This shows which columns move together, not why" in section
        assert pair_page._CORR_MIN_ROWS == 30 and "fewer than 30 rows have both" in section

    def test_no_hourly_rows_has_no_heatmap(self, tmp_path, monkeypatch):
        text, charts = _build(tmp_path, monkeypatch, _small(tmp_path, [_Spec(1, rows=[])]))
        assert "corr-heatmap" not in charts
        assert pair_page.NO_HOURLY_ROWS in _section_text(text, "sec-correlations")

    def test_a_correlation_is_never_outside_minus_one_to_one(self, fixture_page):
        _, charts, _ = fixture_page
        (heat,), _ = charts["corr-heatmap"]
        assert all(-1.0 <= v <= 1.0 for row in heat.z for v in row if v is not None)

    def test_pandas_is_imported_only_where_the_correlations_are_worked_out(self):
        tree = ast.parse(Path(pair_page.__file__).read_text(encoding="utf-8"))
        users = {func.name for func in ast.walk(tree) if isinstance(func, ast.FunctionDef)
                 for node in ast.walk(func)
                 if isinstance(node, ast.Import) and any(a.name == "pandas" for a in node.names)}
        assert users == {"_correlation_grid"}


# ─── The whole page with the sample sections ──────────────────────────────────

class TestWholePage:
    def test_every_chart_id_on_the_page_is_one_the_plan_names_and_none_repeats(
            self, fixture_page):
        text, charts, dom = fixture_page
        assert len(dom.order) == len(set(dom.order)), "an id is used twice"
        plan = ["who-category", "who-gap", "who-mid", "who-hours", "spreads-ask", "spreads-bid",
                "spreads-mid", "spreads-width", "move-a-mid", "move-b-mid", "move-mid-spread",
                "move-ask-spread", "move-bid-spread", "vol-volume", "vol-oi", "cat-pairs",
                "cat-tags", "time-new", "time-rows", "time-paid", "corr-heatmap"]
        assert list(charts) == plan
        for chart_id in plan:
            assert dom.ids[chart_id][0] == "div"
        # Every chart's div is in its own section
        def charts_in(sec_id):
            return re.findall(r'<div id="([^"]+)"', _section_text(text, sec_id))

        assert charts_in("sec-movement") == plan[8:13]
        assert charts_in("sec-volume") == ["vol-volume", "vol-oi"]
        assert charts_in("sec-correlations") == ["corr-heatmap"]
        assert charts_in("sec-columns") == []

    def test_every_charts_x_axis_makes_room_for_its_labels_before_its_title(
            self, fixture_page):
        """A chart of many narrow bins slants its labels; without room they run into the title."""
        text, charts, _dom = fixture_page
        decoder = json.JSONDecoder()
        for chart_id in charts:
            # The page hands Plotly.newPlot the div's id, the traces, the layout and the config
            call = re.search(r'Plotly\.newPlot\(\s*"' + re.escape(chart_id) + '"', text)
            assert call, chart_id
            _traces, end = decoder.raw_decode(text, text.index("[", call.end()))
            layout, _end = decoder.raw_decode(text, text.index("{", end))
            assert layout["xaxis"]["automargin"] is True, chart_id


# ─── Failures ─────────────────────────────────────────────────────────────────

def html_text(value):
    """What _plot_text makes of a name: & < > as entities, quotes left alone."""
    return value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _warnings(caplog):
    """The WARNING records the Pairs page logged."""
    return [r for r in caplog.records
            if r.levelno == logging.WARNING and r.getMessage().startswith("Pairs page:")]


class TestFailures:
    def test_a_database_with_no_pair_still_gives_a_page(self, tmp_path, monkeypatch):
        text, charts = _build(tmp_path, monkeypatch, _small(tmp_path, []))
        dom = _Dom(text)
        # Every section is there, each saying plainly that it has nothing to draw
        # (the Columns table is there too, all dashes)
        assert dom.headings == _ALL_HEADINGS
        assert text.count(pair_page.NOTHING_TO_DRAW) == 3
        assert text.count(pair_page.NO_HOURLY_ROWS) == 3
        assert "The database holds no pairs, so there is nothing to draw here." in text
        assert not charts
        # Nothing failed: no warning note
        assert 'class="warn"' not in text

    def test_a_database_of_impossible_pairs_alone_has_no_shares(self, tmp_path, monkeypatch):
        text, charts = _build(tmp_path, monkeypatch,
                              _small(tmp_path, [_Spec(None), _Spec(None, ladder=False)]))
        dom = _Dom(text)
        assert [row[:2] for row in _table_after(dom, "Outcome")[1:]] == [
            ["Paid", "0"], ["Lost", "0"], ["Impossible", "2"]]
        facts = {row[0]: row[1] for row in _table_after(dom, "Fact")[1:]}
        assert facts["Share paid"] == "—"
        # Only what does not split pairs by paid and lost can draw: the by-month
        # charts, the volume charts and the heatmap
        assert set(charts) <= {"time-new", "time-rows", "time-paid", "vol-volume", "vol-oi",
                               "corr-heatmap"}
        assert pair_page.NOTHING_TO_DRAW in text.replace("&#x27;", "'")

    def test_hostile_names_are_escaped_everywhere(self, tmp_path, monkeypatch):
        evil = '<script>alert("x")</script> & \'quotes\' "double"'
        specs = [_Spec(1, category=evil, tags_a=(evil,)), _Spec(0, category=evil, tags_b=(evil,))]
        db = _small(tmp_path, specs, name="a<b>&c.sqlite")
        text, charts = _build(tmp_path, monkeypatch, db)
        dom = _Dom(text)
        # One script for Plotly and one for each chart, and none from a name
        assert len(dom.scripts) == 1 + len(charts)
        assert "<script>alert" not in text and "</script><script>" not in text
        assert "a&lt;b&gt;&amp;c.sqlite" in text and "a<b>" not in text
        # The name reaches Plotly as text, with its angle brackets as entities
        (bar,), _ = charts["who-category"]
        assert tuple(bar.y) == (html_text(evil),)
        assert "&lt;script&gt;" in bar.hovertext[0] and "<script" not in bar.hovertext[0]

    def test_a_missing_file_gives_a_page_that_says_so(self, tmp_path, monkeypatch, caplog):
        caplog.set_level(logging.WARNING)
        missing = tmp_path / "nope.sqlite"
        text, charts = _build(tmp_path, monkeypatch, missing)
        dom = _Dom(text)
        assert text.count('class="warn"') == 1
        assert "The pair database could not be read" in text and "no pair database at" in text
        assert not [i for i in dom.ids if i.startswith("sec-")] and not charts
        # The Terms link works: the Terms section is there
        assert glossary.terms_link_html(glossary.PAGE_PAIRS) in text
        assert glossary.TERMS_ANCHOR in dom.ids
        [warning] = _warnings(caplog)
        assert warning.exc_info is not None
        assert not missing.exists()

    def test_the_default_database_missing_gives_the_same_page(self, tmp_path, monkeypatch):
        # No pair_data_db fixture: nothing sits at config.PAIR_DATA_FILE
        out = tmp_path / "page.html"
        assert pair_page.build_pair_page(out_path=out) == out
        assert "no pair database at" in out.read_text(encoding="utf-8")

    def test_a_database_of_another_format_is_refused_in_one_line(self, tmp_path, monkeypatch,
                                                                 pair_data_db):
        conn = sqlite3.connect(pair_data_db)
        with conn:
            conn.execute("UPDATE meta SET value = 'pair-data-v0' WHERE key = 'format'")
        conn.close()
        text, charts = _build(tmp_path, monkeypatch, pair_data_db)
        assert text.count('class="warn"') == 1 and "pair-data-v0" in text and not charts

    @pytest.mark.parametrize("content", [b"this is not a database at all, just text\n" * 40, b""])
    def test_a_file_of_no_database_format_is_refused(self, tmp_path, monkeypatch, content):
        not_db = tmp_path / "text.sqlite"
        not_db.write_bytes(content)
        text, charts = _build(tmp_path, monkeypatch, not_db)
        assert text.count('class="warn"') == 1 and not charts
        assert not_db.read_bytes() == content

    def test_a_folder_is_not_a_database(self, tmp_path, monkeypatch):
        text, _ = _build(tmp_path, monkeypatch, tmp_path)
        assert "The pair database could not be read" in text

    def test_a_section_that_raises_is_one_line_and_the_others_still_draw(
            self, tmp_path, monkeypatch, pair_data_db, caplog):
        caplog.set_level(logging.WARNING)

        def boom(ctx):
            raise RuntimeError("boom\nsecond line")

        monkeypatch.setattr(pair_page, "_who_gap_chart", boom)
        text, charts = _build(tmp_path, monkeypatch, pair_data_db)
        dom = _Dom(text)
        assert "The Who pays section could not be built (RuntimeError: boom)." in text
        assert text.count('class="warn"') == 1
        # The other sections drew, and so did the charts after the failed one's section
        assert {"spreads-ask", "cat-pairs", "time-new"} <= set(charts)
        assert dom.headings[:3] == ["Overview", "Who pays", "Spreads"]
        [warning] = _warnings(caplog)
        assert "Who pays" in warning.getMessage() and warning.exc_info is not None

    def test_a_chart_library_that_cannot_load_leaves_the_tables(self, tmp_path, monkeypatch,
                                                                pair_data_db, caplog):
        caplog.set_level(logging.WARNING)

        def missing():
            raise ImportError("no plotly")

        monkeypatch.setattr(pair_page, "_plotly", missing)
        text, charts = _build(tmp_path, monkeypatch, pair_data_db)
        assert not charts and "the chart library could not be loaded" in text
        # The Overview needs no charts, so it is whole
        assert _table_after(_Dom(text), "Fact")[1][1] == "4"
        assert any("plotly could not be imported" in r.getMessage() for r in caplog.records)

    def test_a_page_that_cannot_be_put_together_is_one_warning(self, tmp_path, monkeypatch,
                                                               pair_data_db, caplog):
        caplog.set_level(logging.WARNING)

        def boom(*args):
            raise RuntimeError("cannot render")

        monkeypatch.setattr(pair_page, "_render", boom)
        out = tmp_path / "out.html"
        assert pair_page.build_pair_page(db_file=pair_data_db, out_path=out) == out
        text = out.read_text(encoding="utf-8")
        assert "The page could not be put together (RuntimeError: cannot render)." in text
        assert [r.getMessage() for r in _warnings(caplog)] == [
            "Pairs page: the page could not be put together"]

    def test_an_output_folder_that_cannot_be_made_gives_none_and_one_warning(
            self, tmp_path, monkeypatch, pair_data_db, caplog):
        caplog.set_level(logging.WARNING)
        blocker = tmp_path / "blocker"
        blocker.write_text("a file where the folder should be")
        out = blocker / "page.html"
        assert pair_page.build_pair_page(db_file=pair_data_db, out_path=out) is None
        assert [r.getMessage() for r in _warnings(caplog)] == [
            f"Pairs page: the page could not be written to {out}"]
        assert blocker.read_text() == "a file where the folder should be"

    @pytest.mark.skipif(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                        reason="a read-only folder stops only a user who is not root")
    def test_a_read_only_output_folder_leaves_an_earlier_page_as_it_was(
            self, tmp_path, pair_data_db, caplog):
        caplog.set_level(logging.WARNING)
        folder = tmp_path / "locked"
        folder.mkdir()
        out = folder / "pair_data_page.html"
        out.write_text("EARLIER PAGE", encoding="utf-8")
        folder.chmod(0o500)
        try:
            assert pair_page.build_pair_page(db_file=pair_data_db, out_path=out) is None
        finally:
            folder.chmod(0o700)
        assert out.read_text(encoding="utf-8") == "EARLIER PAGE"
        assert [p.name for p in folder.iterdir()] == [out.name]
        assert len(_warnings(caplog)) == 1

    def test_a_failed_rename_leaves_the_earlier_page_and_no_temporary_file(
            self, tmp_path, monkeypatch, pair_data_db):
        out = tmp_path / "pair_data_page.html"
        out.write_text("EARLIER PAGE", encoding="utf-8")

        def refuse(source, target):
            raise OSError("no rename for you")

        monkeypatch.setattr(pair_page.os, "replace", refuse)
        assert pair_page.build_pair_page(db_file=pair_data_db, out_path=out) is None
        monkeypatch.undo()
        assert out.read_text(encoding="utf-8") == "EARLIER PAGE"
        assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".")] == []

    def test_the_temporary_file_is_named_the_way_git_ignores_it(self, tmp_path, monkeypatch,
                                                                pair_data_db):
        seen = []
        real = pair_page.os.replace

        def spy(source, target):
            seen.append(Path(source).name)
            real(source, target)

        monkeypatch.setattr(pair_page.os, "replace", spy)
        out = tmp_path / "pair_data_page.html"
        pair_page.build_pair_page(db_file=pair_data_db, out_path=out)
        assert seen == [f".pair_data_page.html.{os.getpid()}.tmp"]


# ─── Isolation ────────────────────────────────────────────────────────────────

class TestIsolation:
    _FORBIDDEN = {"eda", "backtester", "backtest", "dashboard", "scanner", "strategy", "trader",
                  "main", "scheduler", "seller", "run_lock", "defaults_server", "v2_probe",
                  "live_portfolio", "live_dashboard", "historical", "market_details",
                  "depth_model", "treasury", "auth", "reporter", "_http"}

    @staticmethod
    def _tree():
        return ast.parse(Path(pair_page.__file__).read_text(encoding="utf-8"))

    @staticmethod
    def _names(node):
        """The module names one import statement brings in."""
        if isinstance(node, ast.Import):
            return [alias.name for alias in node.names]
        if node.level:
            return [alias.name for alias in node.names]
        return [node.module or ""]

    def test_module_level_imports_are_the_stdlib_numpy_and_four_project_modules(self):
        project, others = set(), set()
        for node in self._tree().body:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                for name in self._names(node):
                    if isinstance(node, ast.ImportFrom) and node.level:
                        project.add(name)
                    else:
                        others.add(name.split(".")[0])
        assert project == {"config", "glossary", "pair_db", "pair_features"}
        assert others <= set(sys.stdlib_module_names) | {"numpy"}, others
        assert not project & self._FORBIDDEN

    def test_function_level_imports_are_only_the_chart_library_numpy_or_pandas(self):
        found = {}
        for func in ast.walk(self._tree()):
            if isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
                names = {n for node in ast.walk(func) if isinstance(node, (ast.Import, ast.ImportFrom))
                         for n in self._names(node)}
                if names:
                    found[func.name] = names
        allowed = {"plotly.graph_objects", "numpy", "pandas"}
        assert found and all(names <= allowed for names in found.values()), found
        assert found["_plotly"] == {"plotly.graph_objects"}

    def test_it_makes_no_database_change(self):
        # Every SQL string is a query; none writes, attaches or sets a mode
        writes = re.compile(r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|ATTACH|REPLACE|PRAGMA|"
                            r"VACUUM|REINDEX|BEGIN|COMMIT)\b")
        tree = self._tree()
        docstrings = {id(n.body[0].value) for n in ast.walk(tree)
                      if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef))
                      and n.body and isinstance(n.body[0], ast.Expr)
                      and isinstance(n.body[0].value, ast.Constant)}
        for node in ast.walk(tree):
            if (isinstance(node, ast.Constant) and isinstance(node.value, str)
                    and id(node) not in docstrings):
                assert not writes.search(node.value), node.value
            if isinstance(node, ast.Attribute):
                assert node.attr not in {"executescript", "commit", "executemany"}, node.attr
        calls = {ast.unparse(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
        # The only way into the database is the read-only reader
        assert "sqlite3.connect" not in calls and "pair_db.open_read_only" in calls

    def test_importing_it_loads_no_chart_library_and_no_other_page_builder(self):
        root = str(Path(pair_page.__file__).parent.parent)
        code = (f"import sys; sys.path.insert(0, {root!r}); import kalshi_betting.pair_page; "
                "bad = [m for m in ('plotly', 'kalshi_betting.eda', 'kalshi_betting.backtester', "
                "'kalshi_betting.dashboard', 'kalshi_betting.backtest', "
                "'kalshi_betting.trader') if m in sys.modules]; "
                "print(bad); sys.exit(1 if bad else 0)")
        done = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True,
                              text=True)
        assert done.returncode == 0, done.stdout + done.stderr

    def test_only_the_backtest_may_import_it(self):
        package = Path(pair_page.__file__).parent
        importers = set()
        for path in package.glob("*.py"):
            if path.name == "pair_page.py":
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                # "from . import pair_page" names it among the imported names,
                # "from .pair_page import build_pair_page" in the module's own name
                named = self._names(node) if isinstance(node, (ast.Import, ast.ImportFrom)) else []
                if isinstance(node, ast.ImportFrom) and node.module:
                    named = [*named, node.module]
                if any(name.split(".")[-1] == "pair_page" for name in named):
                    importers.add(path.name)
        # backtest.py builds the page at the end of each backtest; nothing else may
        assert importers == {"backtest.py"}, importers


# ─── Files ────────────────────────────────────────────────────────────────────

class TestFiles:
    def test_the_config_constants(self):
        assert config.PAIR_DATA_PAGE_FILENAME == "pair_data_page.html"
        assert config.PAIR_PAGE_SAMPLE_ROWS == 200_000
        assert config.PAIR_PAGE_TOP_TAGS == 25

    def test_the_page_and_its_temporary_file_are_in_gitignore(self):
        ignored = (Path(config.PROJECT_ROOT) / ".gitignore").read_text(
            encoding="utf-8").splitlines()
        name = config.PAIR_DATA_PAGE_FILENAME
        for line in (f"/{name}", f"/.{name}.*.tmp"):
            assert line in ignored, line

    def test_git_ignores_the_page_and_the_file_a_stopped_build_leaves(self):
        git = shutil.which("git")
        if git is None:
            pytest.skip("git is not installed")
        root = str(config.PROJECT_ROOT)
        name = config.PAIR_DATA_PAGE_FILENAME
        for path in (name, f".{name}.12345.tmp"):
            done = subprocess.run([git, "check-ignore", "-q", "--no-index", path], cwd=root,
                                  capture_output=True)
            assert done.returncode == 0, path
        # And a name it must not hide
        done = subprocess.run([git, "check-ignore", "-q", "--no-index", "pair_page.py"],
                              cwd=root, capture_output=True)
        assert done.returncode == 1

    def test_the_page_has_its_own_html_name_apart_from_the_data_pages(self):
        assert config.PAIR_DATA_PAGE_FILENAME != config.EDA_DASHBOARD_FILENAME
        assert Path(config.PAIR_DATA_PAGE_FILENAME).suffix == ".html"


# ─── Read-only use ────────────────────────────────────────────────────────────

class TestReadOnly:
    def test_a_build_leaves_the_database_exactly_as_it_was(self, tmp_path, pair_data_db):
        before_bytes = pair_data_db.read_bytes()
        before_stat = pair_data_db.stat()
        before_names = sorted(p.name for p in pair_data_db.parent.iterdir())
        out = pair_data_db.parent / "pair_data_page.html"
        assert pair_page.build_pair_page(db_file=pair_data_db, out_path=out) == out
        assert pair_data_db.read_bytes() == before_bytes
        after_stat = pair_data_db.stat()
        assert (after_stat.st_mtime_ns, after_stat.st_size) == (before_stat.st_mtime_ns,
                                                                 before_stat.st_size)
        # Nothing but the page appeared beside it: no journal, log or temporary file
        assert sorted(p.name for p in pair_data_db.parent.iterdir()) == sorted(
            [*before_names, out.name])

    def test_a_page_path_that_is_the_database_itself_is_refused_and_nothing_is_written(
            self, tmp_path, pair_data_db, caplog):
        before = pair_data_db.read_bytes()
        link = tmp_path / "link.html"
        link.symlink_to(pair_data_db)
        with caplog.at_level(logging.WARNING):
            # The database as the page path, given as the file read, and by a link
            assert pair_page.build_pair_page(db_file=pair_data_db,
                                             out_path=pair_data_db) is None
            assert pair_page.build_pair_page(db_file=pair_data_db, out_path=link) is None
        assert pair_data_db.read_bytes() == before
        conn = pair_db.open_read_only(pair_data_db)
        try:
            assert conn.execute("SELECT COUNT(*) FROM pairs").fetchone()[0] == 4
        finally:
            conn.close()
        assert sum("is the pair database" in r.getMessage() for r in caplog.records) == 2
        assert sorted(p.name for p in tmp_path.iterdir() if p.name.startswith(".")) == []

    def test_the_configured_database_is_never_overwritten_whichever_file_is_read(
            self, tmp_path, pair_data_db):
        # Reading a small database while the page is aimed at config.PAIR_DATA_FILE
        before = pair_data_db.read_bytes()
        small = _small(tmp_path, [_Spec(paid=1)])
        assert config.PAIR_DATA_FILE == pair_data_db
        assert pair_page.build_pair_page(db_file=small, out_path=pair_data_db) is None
        assert pair_page.build_pair_page(db_file=small, out_path=config.PAIR_DATA_FILE) is None
        assert pair_data_db.read_bytes() == before

    def test_a_page_path_that_is_not_a_database_is_still_written(self, tmp_path, pair_data_db):
        # A page beside the database, and one with a name that only looks like it
        for name in ("pair_data_page.html", "pair_data.sqlite.html"):
            out = pair_data_db.parent / name
            assert pair_page.build_pair_page(db_file=pair_data_db, out_path=out) == out
            assert out.read_text(encoding="utf-8").startswith("<!DOCTYPE html>")

    def test_the_connection_is_the_read_only_reader_s_and_is_closed_afterwards(
            self, tmp_path, monkeypatch, pair_data_db):
        opened = []
        real = pair_db.open_read_only

        def spy(path=None):
            conn = real(path)
            opened.append(conn)
            return conn

        monkeypatch.setattr(pair_db, "open_read_only", spy)
        pair_page.build_pair_page(db_file=pair_data_db, out_path=tmp_path / "page.html")
        assert len(opened) == 1
        with pytest.raises(sqlite3.ProgrammingError):
            opened[0].execute("SELECT 1")

    def test_the_connection_is_closed_even_when_the_page_cannot_be_drawn(
            self, tmp_path, monkeypatch, pair_data_db):
        opened = []
        real = pair_db.open_read_only

        def spy(path=None):
            conn = real(path)
            opened.append(conn)
            return conn

        def boom(*args):
            raise RuntimeError("cannot render")

        monkeypatch.setattr(pair_db, "open_read_only", spy)
        monkeypatch.setattr(pair_page, "_render", boom)
        pair_page.build_pair_page(db_file=pair_data_db, out_path=tmp_path / "page.html")
        with pytest.raises(sqlite3.ProgrammingError):
            opened[0].execute("SELECT 1")

    def test_the_database_is_opened_with_the_path_it_was_given_or_the_configured_one(
            self, tmp_path, monkeypatch, pair_data_db):
        seen = []
        real = pair_db.open_read_only

        def spy(path=None):
            seen.append(path)
            return real(path)

        monkeypatch.setattr(pair_db, "open_read_only", spy)
        pair_page.build_pair_page(out_path=tmp_path / "a.html")
        pair_page.build_pair_page(db_file=str(pair_data_db), out_path=tmp_path / "b.html")
        assert [Path(p) for p in seen] == [config.PAIR_DATA_FILE, pair_data_db]
