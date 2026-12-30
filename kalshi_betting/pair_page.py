"""
File: pair_page.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    The Pairs page: a reporting-only look at the pair database (the SQLite
    file config.PAIR_DATA_FILE, whose tables pair_db.py defines), which holds
    settled potential time-series pairs: one question at two deadlines, YES on
    contract A (the earlier deadline) and NO on contract B (the later one),
    with one row for each pair for each whole UTC hour both contracts were
    open. The page shows what is in it: the overview and the pairs left out
    (Overview), who pays by category, deadline gap, mid spread and hours to
    the deadline (Who pays), how wide the spreads and books were (Spreads),
    how prices, spreads, volume and open interest move (Movement and Volume
    and open interest), which categories and tags the pairs fall in
    (Categories and tags), how the database grows month by month (Over time),
    what every column holds (Columns) and which columns move together
    (Correlations), then the Terms.

    build_pair_page() opens the database read-only (pair_db.open_read_only),
    draws every section with Plotly and writes one HTML page, by default
    config.PAIR_DATA_PAGE_FILENAME under PROJECT_ROOT beside the Data page.
    It never raises. A database that cannot be read gives a page that says
    why, a section that cannot be built gives one line in its place while the
    others still draw, and a page that cannot be written leaves any earlier
    page as it was.

Dependencies:
    The standard library, numpy, config, glossary, pair_db (the read-only
    reader and the meta keys with their meanings) and pair_features (the
    column names and their meanings). plotly.graph_objects is imported inside
    the function that draws charts (_plotly) and pandas inside the one that
    works out the correlations (_correlation_grid), so importing this module
    is quick. It imports neither eda nor the backtester nor any live module.
    Only backtest.py imports it, to build the page at the end of each backtest
    and after --pair-data-only. The live dashboard (live_dashboard.py) serves
    the page this module writes, as its Pairs tab, without importing this
    module.

Notes:
    - Three ways of counting come up. "Pair level" counts each pair once;
      "first hour" reads each pair at its first hourly row (the pair's
      first_ts); "hourly rows" counts every row once, so a pair that lasts
      longer counts more. Each chart's note says which it uses.
    - "Paid" is a pair_paid of 1 and "lost" a pair_paid of 0. An impossible
      pair (pair_paid empty) is counted in the Overview and left out of every
      share and every split into paid and lost.
    - Totals are worked out by SQL (COUNT, SUM, GROUP BY, joins on primary
      keys). The hourly table holds millions of rows on the real database, so
      each section scans it a few times at most, and no code here loops over
      its rows or loads it whole. Distributions, percentiles and
      correlations read a sample of the hourly rows instead.
    - The sample is read once, on the first section that asks (Movement,
      Volume and open interest, the median and percentiles of Columns, and
      Correlations), and shared. K, its step, is the database's hourly rows
      divided by config.PAIR_PAGE_SAMPLE_ROWS, rounded up, and at least 1. A
      row is in when its pair's number times 7,919, plus its hour in whole
      hours since 1970 (UTC), leaves no remainder when divided by K: each
      pair gives one hour in every K, every sampled row counts once whatever
      its pair, and the same database gives the same sample each time. Every
      section that reads it says how many rows it holds, and K. It comes
      as float64 numpy arrays, an empty value (NULL) being NaN, read 20,000
      rows at a time. A whole pass over the hourly table is written with the
      pairs read first (_HOURLY_WITH_PAIR), which is much faster than the
      time order SQLite picks on its own.
    - A box (Movement, Volume and open interest) is drawn from five
      figures worked out here with numpy: the 5th, 25th, 50th, 75th and 95th
      percentile of the rows, linear between neighbours. The 25th to 75th is
      the box, the 50th its line and the 5th and 95th its whiskers, so the
      page carries no raw points. The correlations come from pandas
      (DataFrame.corr over the sampled rows where both columns have a value,
      imported inside the function that needs it). The Columns table is
      the one section that mixes the two: its share filled and mean are
      SQL over every hourly row, its median and percentiles come from the
      sample.
    - Every chart gets plain Python lists, never numpy arrays: plotly 6 would
      write an array as base64 text, which the older Plotly the page loads
      from the CDN (config.LIVE_DASHBOARD_PLOTLY_URL) cannot read.
    - All times are UTC. The page has no script of its own: only Plotly's
      (from the CDN, pinned by config.LIVE_DASHBOARD_PLOTLY_SRI) and the one
      each chart carries. Every name, category and tag is escaped.
    - The page is written over whatever file is at its path, so
      build_pair_page refuses an out_path that is the pair database itself
      (the file it reads or config.PAIR_DATA_FILE, a link to either one
      included): it logs one warning, writes nothing and returns None.
    - The live dashboard's Pairs tab shows the page this module writes. It
      reads the file from disk on each request, so a page written here is
      the one the tab's frame loads next (on the tab's first visit, and
      again after the tab has been hidden for
      config.LIVE_DASHBOARD_FRAME_UNLOAD_SECONDS). It never builds the page
      or opens the pair database, and while there is no page file it shows
      a short note that says so. backtest.py calls build_pair_page() after
      the Data page on a full run and on --dashboard-only (before the Models
      page), and right after the rebuild of --pair-data-only (skipped with
      --no-pair-page); nothing else calls it.
"""
import html
import json
import logging
import math
import os
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from . import config, glossary, pair_db, pair_features

# ─── Page text ────────────────────────────────────────────────────────────────

PAGE_TITLE = "Pairs"
BUILT_TIME_FORMAT = "%Y-%m-%d %H:%M UTC"
PAGE_BUILT = ("Built {when}. All times on this page are UTC; prices, spreads and "
              "widths are in dollars per contract (0.45 is 45 cents).")
PAGE_FAILED = "The page could not be put together ({reason})."
DATABASE_UNREADABLE = "The pair database could not be read ({reason})."
CHARTS_UNAVAILABLE = "the chart library could not be loaded"
SECTION_FAILED = "The {section} section could not be built ({reason})."
NOT_AVAILABLE = "—"
NOT_RECORDED = "not recorded"
NO_CATEGORY = "No category listed"
NOTHING_TO_DRAW = ("No pair has paid or lost yet, so there is nothing to draw here "
                   "(an impossible pair is left out).")
NO_HOURLY_ROWS = "The database holds no hourly rows, so there is nothing to draw here."
OVERVIEW_INTRO = (
    "A pair is one question at two deadlines. The bot buys YES on contract A, the one with "
    "the earlier deadline, and NO on contract B, the one with the later deadline. The pair "
    "pays $1 when both contracts settle the same way and $0 when the event happens between "
    "the deadlines. An hourly row is one pair at one whole UTC hour in which both contracts "
    "were open, and a pair's first hour is its first hourly row. The Terms at the foot of "
    "the page explain the other words.")
SAMPLE_UNREAD = ("The sample of hourly rows could not be read ({reason}), so the figures "
                 "that need it are left out.")

# The sections, in page order: each has an id ("sec-<id>") and a heading. The
# nine are listed here so each id and heading has one definition; _SECTIONS
# says which of them the page builds
SEC_OVERVIEW, HEADING_OVERVIEW = "overview", "Overview"
SEC_WHO_PAYS, HEADING_WHO_PAYS = "who-pays", "Who pays"
SEC_SPREADS, HEADING_SPREADS = "spreads", "Spreads"
SEC_MOVEMENT, HEADING_MOVEMENT = "movement", "Movement"
SEC_VOLUME, HEADING_VOLUME = "volume", "Volume and open interest"
SEC_CATEGORIES, HEADING_CATEGORIES = "categories", "Categories and tags"
SEC_OVER_TIME, HEADING_OVER_TIME = "over-time", "Over time"
SEC_COLUMNS, HEADING_COLUMNS = "columns", "Columns"
SEC_CORRELATIONS, HEADING_CORRELATIONS = "correlations", "Correlations"

# The facts the Overview lists under "How the pairs were found", besides the
# pairs left out (pair_db.LEFT_OUT_KEYS): how many pairs are stored in the
# opposite order from the backtest's raw list, then what the build recorded
# about where the pairs were looked for (pair_db.PROVENANCE_KEYS). Three of
# those are text, not counts: the file of settled contracts, and the two UTC
# times that file records (each is empty text when the file does not record it)
_FOUND_KEYS = ("reordered_from_raw_list", *pair_db.PROVENANCE_KEYS)
_FOUND_TEXT_KEYS = frozenset({"corpus_file"})
_FOUND_TIME_KEYS = frozenset({"corpus_assembled_at", "archive_cutoff"})

# ─── Chart looks ──────────────────────────────────────────────────────────────

_PAID_COLOR = "#1baf7a"
_LOST_COLOR = "#eb6834"
_BLUE = "#2a78d6"
_AMBER = "#eda100"
_INK = "#0b0b0b"
_GRID = "#e1e0d9"
_PLOT_CONFIG = {"displaylogo": False, "responsive": True}
_CHART_HEIGHT = 340
# Pixels per bar of a horizontal bar chart, and the room its labels need
_BAR_ROW_PX = 26
_LEGEND_ROW_PX = 22
# Legend entries that fit on one row above a chart
_LEGEND_PER_ROW = 5
# The longest reason shown for a failure
_REASON_MAX_CHARS = 200

# ─── Bins ─────────────────────────────────────────────────────────────────────
# Each chart files a value in the first bin whose upper edge is above it, so
# a bin holds the values from its lower edge up to, not including, its upper
# edge; the first bin holds everything below the first edge and the last
# everything at or above the last edge. Dollar edges are whole cents divided
# by 100, which gives the same number as typing the decimal.

# Days between a pair's two stated deadlines: 1 to 7, 8 to 14, 15 to 30, 31 to
# 60, 61 to 90, 91 to 180, 181 or more (a gap is at least 1 day)
_GAP_EDGES = (8, 15, 31, 61, 91, 181)
# The mid spread at a pair's first hour that has one: below 0, then bands 0.1
# wide up to 0.9, then 0.9 or more
_MID_BAND_EDGES = tuple(tenth / 10 for tenth in range(10))
_MID_BAND_WIDTH = 0.1
# Hours from an hourly row to contract A's stated deadline: below 0 (past it),
# under 1 day, 1 to 3 days, 3 to 7, 7 to 14, 14 to 30, 30 to 90, 90 or more
_HOURS_EDGES = (0, 24, 72, 168, 336, 720, 2160)
_HOURS_PER_DAY = 24
# Every pass over the whole hourly table (alias s) takes the pair's own facts
# (alias p) from the pairs table. CROSS JOIN makes SQLite read the pairs first
# and then each pair's hourly rows in key order. Left to itself it walks the
# hourly table in time order, which jumps all over the file: many times
# slower, and worse on a file that does not fit in memory. The result is the
# same as a plain JOIN.
_HOURLY_WITH_PAIR = "pairs AS p CROSS JOIN snapshots AS s ON s.pair_id = p.pair_id"
# A spread at a pair's first hour: $0.05 wide bins from -$0.20 to $1.00, with a
# bin below -$0.20 and a bin at $1.00 or more
_SPREAD_EDGES = tuple(cents / 100 for cents in range(-20, 101, 5))
# A contract's bid-ask width at a pair's first hour: $0.02 wide bins up to
# $0.30 and a bin at $0.30 or more
_WIDTH_EDGES = tuple(cents / 100 for cents in range(2, 31, 2))

_CSS = """
body { font-family: sans-serif; color: #0b0b0b; background: #ffffff; margin: 0;
       padding: 0 16px 48px 16px; }
main { max-width: 1100px; margin: 0 auto; }
h1 { font-size: 26px; margin: 20px 0 4px 0; }
h2 { font-size: 22px; margin: 40px 0 8px 0; padding-bottom: 8px;
     border-bottom: 2px solid #E0E0E0; scroll-margin-top: 16px; }
h3 { font-size: 16px; margin: 24px 0 2px 0; }
p { font-size: 14px; line-height: 1.4; margin: 6px 0; }
.note { color: #52514e; font-size: 13px; }
.warn { background: #fff4d6; border: 1px solid #eda100; padding: 8px 12px;
        border-radius: 4px; }
table { font-size: 14px; border-collapse: collapse; margin: 12px 0; width: 100%; }
caption { text-align: left; color: #52514e; font-size: 13px; padding: 4px 0; }
th { padding: 6px 12px; text-align: left; background: #E3F2FD; }
td { padding: 5px 12px; vertical-align: top; border-top: 1px solid #E0E0E0; }
td.num, th.num { text-align: right; }
.chart { margin: 8px 0 16px 0; }
"""


# ─── Small helpers ────────────────────────────────────────────────────────────

def _esc(value: Any) -> str:
    """
    Escape a value for use as HTML text or inside a double-quoted attribute.

    Args:
        value (Any): Anything; it is shown as text.

    Returns:
        str: The text with &, <, > and quotes escaped.
    """
    return html.escape(str(value), quote=True)


def _plot_text(value: Any) -> str:
    """
    Make a name safe to hand to Plotly as a label or hover text.

    Plotly reads a few HTML tags in its labels (bold, line breaks). A
    category or tag is Kalshi's text, so < and > are written as entities,
    which Plotly shows as the plain characters, and & is written as an
    entity too so it is read as an ampersand.

    Args:
        value (Any): The text.

    Returns:
        str: The text with &, < and > escaped (quotes are left alone).
    """
    return html.escape(str(value), quote=False)


def _one_line(exc: BaseException) -> str:
    """
    Describe an exception on one short line.

    Args:
        exc (BaseException): The exception.

    Returns:
        str: "<type>: <first line of its message>", at most _REASON_MAX_CHARS long.
    """
    message = str(exc).strip()
    text = message.splitlines()[0] if message else ""
    line = f"{type(exc).__name__}: {text}" if text else type(exc).__name__
    return line[:_REASON_MAX_CHARS]


def _plotly() -> Any:
    """
    Import plotly's graph objects.

    Imported here rather than at the top of the module so importing the page
    builder stays quick and loads no chart library until a page is drawn.

    Returns:
        module: plotly.graph_objects.
    """
    import plotly.graph_objects as go  # local: keeps plotly out of a plain import
    return go


def _count(value: Any) -> str:
    """
    Write a whole number with thousands separators.

    Args:
        value (Any): A number that is whole or None.

    Returns:
        str: For example "12,345"; NOT_AVAILABLE for None.
    """
    return NOT_AVAILABLE if value is None else f"{int(value):,}"


def _percent(share: float | None) -> str:
    """
    Write a share between 0 and 1 as a percent with one decimal.

    Args:
        share (float | None): The share, or None when it is not defined.

    Returns:
        str: For example "66.7%"; NOT_AVAILABLE for None.
    """
    return NOT_AVAILABLE if share is None else f"{share * 100:.1f}%"


def _share(paid: int, lost: int) -> float | None:
    """
    Work out the share paid: pairs that paid out of the pairs that paid or lost.

    Args:
        paid (int): How many paid.
        lost (int): How many lost.

    Returns:
        float | None: paid / (paid + lost), or None when neither paid nor lost.
    """
    decided = paid + lost
    return paid / decided if decided else None


def _human_bytes(size: int | None) -> str:
    """
    Write a file size in bytes as a short decimal figure.

    Args:
        size (int | None): The size in bytes, or None when it is not known.

    Returns:
        str: For example "512 B", "28.4 MB" or "2.1 GB"; NOT_AVAILABLE for
            None or a negative size.
    """
    if size is None or size < 0:
        return NOT_AVAILABLE
    value = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1000 or unit == "TB":
            return f"{int(value)} B" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1000
    return NOT_AVAILABLE


def _utc_text(seconds: Any) -> str:
    """
    Write Unix seconds as a UTC date and hour.

    Args:
        seconds (Any): Unix seconds, or None.

    Returns:
        str: "YYYY-MM-DD HH:MM UTC"; NOT_AVAILABLE for None or a value that
            is not a time.
    """
    try:
        return datetime.fromtimestamp(int(seconds), UTC).strftime(BUILT_TIME_FORMAT)
    except (TypeError, ValueError, OverflowError, OSError):
        return NOT_AVAILABLE


def _table(headers: tuple, rows: list[list[str]], *, caption: str | None = None,
           numeric: tuple = ()) -> str:
    """
    A table whose every cell is escaped.

    Args:
        headers (tuple): Column headers.
        rows (list[list[str]]): Rows of cell text.
        caption (str | None): A short line above the table.
        numeric (tuple): Indexes of columns to right-align.

    Returns:
        str: HTML for the table.
    """
    head = "".join(f'<th{" class=num" if i in numeric else ""}>{_esc(h)}</th>'
                   for i, h in enumerate(headers))
    body = "".join(
        "<tr>" + "".join(f'<td{" class=num" if i in numeric else ""}>{_esc(c)}</td>'
                         for i, c in enumerate(row)) + "</tr>"
        for row in rows)
    cap = f"<caption>{_esc(caption)}</caption>" if caption else ""
    return f"<table>{cap}<tr>{head}</tr>{body}</table>"


def _note(text: str, css: str = "note") -> str:
    """
    A paragraph.

    Args:
        text (str): Its text, escaped here.
        css (str): Its class: "note" (grey) or "warn" (amber box).

    Returns:
        str: HTML.
    """
    return f'<p class="{css}">{_esc(text)}</p>'


def _chart(go: Any, title: str, note: str | None, traces: list, chart_id: str, *,
           x_title: str | None = None, y_title: str | None = None,
           layout: dict | None = None, xaxis: dict | None = None,
           yaxis: dict | None = None, height: int = _CHART_HEIGHT,
           right: int = 16) -> str:
    """
    One chart: a heading, an optional note and the figure.

    The figure carries no copy of Plotly itself (the page loads it once) and
    no template, which keeps each chart a few KB.

    Args:
        go (Any): plotly.graph_objects.
        title (str): The heading above the chart.
        note (str | None): A grey line under the heading.
        traces (list): The figure's traces; every list in them must be a
            plain Python list (see this module's Notes).
        chart_id (str): The chart's div id.
        x_title (str | None): The x axis title.
        y_title (str | None): The y axis title.
        layout (dict | None): Extra layout settings.
        xaxis (dict | None): Extra x axis settings.
        yaxis (dict | None): Extra y axis settings.
        height (int): The plot's height in pixels; the legend's room is added.
        right (int): The right margin in pixels (room for bar labels).

    Returns:
        str: HTML.
    """
    fig = go.Figure(data=traces)
    # The legend sits above the plot, clear of the axis titles below it; with
    # many entries it wraps onto more rows, so the top margin grows with them
    legend_rows = 0 if len(traces) < 2 else 1 + len(traces) // _LEGEND_PER_ROW
    top = 12 + _LEGEND_ROW_PX * legend_rows
    # The x axis makes room for its tick labels before it places its title: a
    # chart with many narrow bins turns its labels slantwise, and without this
    # the title is drawn across them
    fig.update_layout(
        template="none", height=height + top + 48,
        margin={"l": 64, "r": right, "t": top, "b": 48},
        paper_bgcolor="#ffffff", plot_bgcolor="#ffffff", font={"color": _INK, "size": 12},
        legend={"orientation": "h", "yanchor": "bottom", "y": 1.0, "x": 0},
        xaxis={"gridcolor": _GRID, "automargin": True,
               **({"title": {"text": x_title}} if x_title else {}),
               **(xaxis or {})},
        yaxis={"gridcolor": _GRID, **({"title": {"text": y_title}} if y_title else {}),
               **(yaxis or {})},
        **(layout or {}))
    figure = fig.to_html(full_html=False, include_plotlyjs=False, div_id=chart_id,
                         config=_PLOT_CONFIG, default_height=f"{height + top + 48}px",
                         default_width="100%")
    note_html = _note(note) if note else ""
    return f'<div class="chart"><h3>{_esc(title)}</h3>{note_html}{figure}</div>'


def _bar_height(rows: int) -> int:
    """
    Choose the plot height of a horizontal bar chart from its number of bars.

    Args:
        rows (int): How many bars.

    Returns:
        int: Pixels: _BAR_ROW_PX for each bar plus room for the axis, and at
            least the usual chart height.
    """
    return max(_CHART_HEIGHT, _BAR_ROW_PX * rows + 40)


# ─── What every section reads ─────────────────────────────────────────────────

@dataclass(frozen=True)
class _Sample:
    """
    A sample of the hourly rows, read once for every section that needs one.

    Attributes:
        rows (int): How many hourly rows the sample holds.
        total (int): How many hourly rows the database holds.
        step (int): K, the sample's step: it holds one hour in every K of each
            pair (1 means every row).
        columns (dict[str, np.ndarray]): One float64 array of `rows` values
            for each hourly column (pair_features.SNAPSHOT_COLUMNS), each pair
            column (pair_features.PAIR_INPUT_COLUMNS) and "paid" (the pair's
            pair_paid: 1, 0, or NaN for an impossible pair). An empty value
            (NULL) is NaN.
    """
    rows: int
    total: int
    step: int
    columns: dict[str, np.ndarray]


@dataclass
class _Build:
    """
    What one build gives every section.

    Attributes:
        conn (sqlite3.Connection): The read-only connection to the pair
            database, open until the page is drawn; no section writes.
        db_path (Path): The database file, for its name and size.
        go (Any): plotly.graph_objects, or None when it could not be imported.
        k_reference (float | None): The saved k the by-mid-spread chart draws
            its line for, or None for no line.
        k_unusable (bool): True when a k was given but is not a number above 0 and at most 1.
        built (str): When the page was built, as text (UTC).
        sample (_Sample | None): The sample of hourly rows, once a section has
            asked for it (see _sample_of); None until then.
        sample_error (str | None): One line saying why the sample could not be
            read, when it could not; None otherwise.
    """
    conn: sqlite3.Connection
    db_path: Path
    go: Any
    k_reference: float | None
    k_unusable: bool
    built: str
    sample: _Sample | None = None
    sample_error: str | None = None


@dataclass(frozen=True)
class _Section:
    """
    One section of the page.

    Attributes:
        sec_id (str): Its short name; its HTML id is "sec-<sec_id>".
        heading (str): Its heading.
        build (Callable[[_Build], str]): Draws its body as HTML.
        needs_charts (bool): Whether it draws charts, so it needs plotly.
    """
    sec_id: str
    heading: str
    build: Callable[[_Build], str]
    needs_charts: bool


def _snapshot_column(name: str) -> str:
    """
    Check that a name is a column of the hourly table, and quote it for SQL.

    Every hourly column this page reads is named here in the page's own code;
    this check makes a column the database no longer has stop that section
    with a plain reason, before any SQL is built from the name.

    Args:
        name (str): A column name this module wrote itself.

    Returns:
        str: The name in double quotes.

    Raises:
        ValueError: If the name is not one of pair_features.SNAPSHOT_COLUMNS.
    """
    # The one list of the hourly table's columns, kept by pair_features
    if name not in pair_features.SNAPSHOT_COLUMNS:
        raise ValueError(f"{name!r} is not a column of the hourly table")
    return '"' + name + '"'


def _bin_case(expression: str, edges: tuple) -> str:
    """
    Write the SQL that files a value in its bin.

    Args:
        expression (str): An SQL expression for the value, written by this
            module (a column name or "v"), never outside text.
        edges (tuple): The bins' upper edges, ascending: numbers from this
            module's own constants.

    Returns:
        str: A CASE expression giving -1 when the value is empty (NULL), i
            for the first edge above the value (the value is below
            edges[i]), and len(edges) when it is at or above the last edge.
    """
    whens = " ".join(f"WHEN {expression} < {edge!r} THEN {i}" for i, edge in enumerate(edges))
    return f"CASE WHEN {expression} IS NULL THEN -1 {whens} ELSE {len(edges)} END"


@dataclass(frozen=True)
class _Bins:
    """
    Pairs or rows that paid or lost, filed in bins.

    Attributes:
        paid (list[int]): For each bin, how many paid.
        lost (list[int]): For each bin, how many lost.
        pairs (list[int]): For each bin, how many distinct pairs the paid
            and lost counts come from.
        missing (int): How many paid or lost pairs or rows have no value to
            file, so are in no bin.
    """
    paid: list[int]
    lost: list[int]
    pairs: list[int]
    missing: int


def _outcome_bins(conn: sqlite3.Connection, source: str, edges: tuple) -> _Bins:
    """
    Count what paid and what lost in each bin of a value.

    Args:
        conn (sqlite3.Connection): The read-only connection.
        source (str): A SELECT, written by this module, that gives every
            candidate its pair_id, its pair_paid and the value to file as v.
        edges (tuple): The bins' upper edges (see _bin_case).

    Returns:
        _Bins: One entry per bin (len(edges) + 1), and the count with no
            value. An impossible pair (empty pair_paid) is in neither.
    """
    case = _bin_case("v", edges)
    sql = (f"SELECT {case} AS bin, COALESCE(SUM(pair_paid = 1), 0), "
           f"COALESCE(SUM(pair_paid = 0), 0), COUNT(DISTINCT pair_id) "
           f"FROM ({source}) WHERE pair_paid IS NOT NULL GROUP BY bin")
    size = len(edges) + 1
    paid, lost, pairs = [0] * size, [0] * size, [0] * size
    missing = 0
    for bin_index, bin_paid, bin_lost, bin_pairs in conn.execute(sql):
        if bin_index < 0:
            missing = int(bin_paid) + int(bin_lost)
            continue
        paid[bin_index], lost[bin_index], pairs[bin_index] = (
            int(bin_paid), int(bin_lost), int(bin_pairs))
    return _Bins(paid, lost, pairs, missing)


def _outcome_counts(conn: sqlite3.Connection) -> tuple[int, int, int]:
    """
    Count the pairs by outcome.

    Args:
        conn (sqlite3.Connection): The read-only connection.

    Returns:
        tuple[int, int, int]: How many pairs paid (pair_paid 1), lost
            (pair_paid 0) and are impossible (pair_paid empty).
    """
    row = conn.execute(
        "SELECT COALESCE(SUM(pair_paid = 1), 0), COALESCE(SUM(pair_paid = 0), 0), "
        "COALESCE(SUM(pair_paid IS NULL), 0) FROM pairs").fetchone()
    return int(row[0]), int(row[1]), int(row[2])


def _left_out_note(impossible: int) -> str:
    """
    Say how many impossible pairs a chart leaves out.

    Args:
        impossible (int): The number of impossible pairs.

    Returns:
        str: A sentence; empty when there are none.
    """
    if not impossible:
        return ""
    return (f" {_count(impossible)} impossible pair{'' if impossible == 1 else 's'} "
            "(the earlier contract settled YES and the later one NO) "
            f"{'is' if impossible == 1 else 'are'} left out.")


def _stacked_traces(go: Any, labels: list[str], paid: list[int], lost: list[int],
                    hover: list[str]) -> list:
    """
    Make the two bars of a stacked paid and lost chart.

    Args:
        go (Any): plotly.graph_objects.
        labels (list[str]): One label for each bin.
        paid (list[int]): How many paid in each bin.
        lost (list[int]): How many lost in each bin.
        hover (list[str]): The hover text of each bin.

    Returns:
        list: Two go.Bar traces, paid then lost, to be stacked.
    """
    return [go.Bar(x=labels, y=paid, name="Paid", marker_color=_PAID_COLOR,
                   hovertext=hover, hoverinfo="text"),
            go.Bar(x=labels, y=lost, name="Lost", marker_color=_LOST_COLOR,
                   hovertext=hover, hoverinfo="text")]


def _range_labels(edges: tuple, show: Callable[[float], str], below: str, above: str) -> list[str]:
    """
    Name the bins an edge list makes.

    Args:
        edges (tuple): The bins' upper edges, ascending.
        show (Callable[[float], str]): Writes an edge as text.
        below (str): The first bin's label, with {edge} for the first edge.
        above (str): The last bin's label, with {edge} for the last edge.

    Returns:
        list[str]: len(edges) + 1 labels: below, then "<low> to <high>" for each
            pair of neighbouring edges, then above.
    """
    labels = [below.format(edge=show(edges[0]))]
    labels += [f"{show(low)} to {show(high)}" for low, high in zip(edges, edges[1:], strict=False)]
    labels.append(above.format(edge=show(edges[-1])))
    return labels


def _dollars(value: float) -> str:
    """
    Write a dollar edge with two decimals.

    Args:
        value (float): The edge, in dollars.

    Returns:
        str: For example "-0.20" or "0.05".
    """
    return f"{value:.2f}"


# ─── Overview ─────────────────────────────────────────────────────────────────

def _meta_count(meta: dict[str, str], key: str) -> str:
    """
    Read a whole-number count from the meta table's text.

    Args:
        meta (dict[str, str]): The meta table, key to value.
        key (str): The fact to read.

    Returns:
        str: The count with thousands separators; NOT_RECORDED when the
            key is missing or its text is not a whole number.
    """
    try:
        return f"{int(meta[key]):,}"
    except (KeyError, ValueError, TypeError):
        return NOT_RECORDED


def _meta_found(meta: dict[str, str], key: str) -> str:
    """
    Read one of the facts listed under "How the pairs were found" from the meta table's text.

    Each is a count, a file name or a UTC time, and the same fact may be
    missing, or empty text where the build could not record it, so each is
    written in its own form and says NOT_RECORDED when it is not there.

    Args:
        meta (dict[str, str]): The meta table, key to value.
        key (str): One of _FOUND_KEYS.

    Returns:
        str: A count with thousands separators, a UTC time written like every
            other time on the page, or the stored text of a file name; or
            NOT_RECORDED.
    """
    if key in _FOUND_TIME_KEYS:
        # An empty time is "not known", never a time written as nothing
        return _meta_time(meta, key) if meta.get(key) else NOT_RECORDED
    if key in _FOUND_TEXT_KEYS:
        return meta.get(key) or NOT_RECORDED
    return _meta_count(meta, key)


def _meta_time(meta: dict[str, str], key: str) -> str:
    """
    Read a UTC time from the meta table's text and write it as the page writes times.

    Args:
        meta (dict[str, str]): The meta table, key to value.
        key (str): The fact to read; its text is a UTC time such as
            "2025-07-01T12:00:00Z".

    Returns:
        str: For example "2025-07-01 12:00 UTC"; the text as it is stored
            when it is not a time, and NOT_AVAILABLE when the key is missing.
    """
    text = meta.get(key)
    if text is None:
        return NOT_AVAILABLE
    try:
        moment = datetime.fromisoformat(text)
        # A time with no zone is read as UTC, the zone the meta table promises;
        # a time at the far edge of the calendar cannot be moved to UTC
        moment = moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)
        return moment.strftime(BUILT_TIME_FORMAT)
    except (ValueError, OverflowError):
        return text


def _overview_section(ctx: _Build) -> str:
    """
    The Overview: the database's size and span, its share paid, and the pairs left out.

    Args:
        ctx (_Build): What the build gives every section.

    Returns:
        str: HTML for the section's body.
    """
    conn = ctx.conn
    pairs = conn.execute("SELECT COUNT(*) FROM pairs").fetchone()[0]
    contracts = conn.execute("SELECT COUNT(*) FROM contracts").fetchone()[0]
    # COUNT(*) on the hourly table reads only its small time index
    rows = conn.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0]
    first_hour, last_hour = conn.execute("SELECT MIN(first_ts), MAX(last_ts) FROM pairs").fetchone()
    paid, lost, impossible = _outcome_counts(conn)
    ladder, cross = conn.execute(
        "SELECT COALESCE(SUM(ladder = 1), 0), COALESCE(SUM(ladder = 0), 0) FROM pairs").fetchone()
    meta = {str(key): str(value) for key, value in conn.execute("SELECT key, value FROM meta")}
    try:
        size = os.stat(ctx.db_path).st_size
    except OSError:
        size = None
    decided = paid + lost
    share = (f"{_percent(_share(paid, lost))} ({_count(paid)} of the {_count(decided)} pairs "
             "that paid or lost; impossible pairs are left out)" if decided else NOT_AVAILABLE)
    facts = [
        ["Pairs", _count(pairs)],
        ["Contracts", _count(contracts)],
        ["Hourly rows", _count(rows)],
        ["First hour (UTC)", _utc_text(first_hour)],
        ["Last hour (UTC)", _utc_text(last_hour)],
        ["Share paid", share],
        ["Ladder pairs and cross-event pairs",
         f"{_count(ladder)} ladder pairs and {_count(cross)} cross-event pairs"],
        ["Database file", f"{ctx.db_path.name}, {_human_bytes(size)}"],
        ["Database built (UTC)", _meta_time(meta, "built_at")],
        ["Market data gathered through (UTC day)", meta.get("data_through", NOT_AVAILABLE)],
        ["Page built", ctx.built],
    ]
    # The counts come from the meta table, each with the plain meaning
    # pair_db gives its key, so the page never words them a second time
    left_out = [[key.replace("_", " "), _meta_count(meta, key), pair_db.META_KEYS.get(key, "")]
                for key in pair_db.LEFT_OUT_KEYS]
    found = [[key.replace("_", " "), _meta_found(meta, key), pair_db.META_KEYS.get(key, "")]
             for key in _FOUND_KEYS]
    return (
        _note(OVERVIEW_INTRO)
        + _table(("Fact", "Value"), facts)
        + "<h3>Pairs left out and why</h3>"
        + _note("These counts were recorded when the database was built. A pair counted here "
                "is not in the database, except an impossible pair: it is kept, but left out "
                "of every share on this page and of the data a model is given.")
        + _table(("Left out", "Pairs", "What it counts"), left_out, numeric=(1,))
        + "<h3>How the pairs were found</h3>"
        + _note("These were recorded when the database was built: the file of settled "
                "contracts the pairs were looked for in and when it was put together, how "
                "many contracts and groups of them there were, and how many potential pairs "
                "were found before any was left out.")
        + _table(("Recorded fact", "Value", "What it is"), found))


# ─── Who pays ─────────────────────────────────────────────────────────────────

def _category_counts(conn: sqlite3.Connection) -> list[tuple[str, int, int]]:
    """
    Count the pairs that paid and lost in each category of contract A.

    Args:
        conn (sqlite3.Connection): The read-only connection.

    Returns:
        list[tuple[str, int, int]]: (category, paid, lost) for every
            category with a pair that paid or lost, most pairs first, then by
            name; a pair with no category is filed under NO_CATEGORY.
    """
    totals: dict[str, list[int]] = {}
    for category, paid, lost in conn.execute(
            "SELECT category, SUM(pair_paid = 1), SUM(pair_paid = 0) FROM pairs "
            "WHERE pair_paid IS NOT NULL GROUP BY category"):
        name = category if isinstance(category, str) and category.strip() else NO_CATEGORY
        entry = totals.setdefault(name, [0, 0])
        entry[0] += int(paid or 0)
        entry[1] += int(lost or 0)
    return sorted(((name, paid, lost) for name, (paid, lost) in totals.items()),
                  key=lambda entry: (-(entry[1] + entry[2]), entry[0]))


def _who_category_chart(ctx: _Build) -> str:
    """
    The share paid by contract A's category.

    Args:
        ctx (_Build): What the build gives every section.

    Returns:
        str: HTML for the chart.
    """
    rows = _category_counts(ctx.conn)
    names = [_plot_text(name) for name, _paid, _lost in rows]
    shares = [100.0 * paid / (paid + lost) for _name, paid, lost in rows]
    trace = ctx.go.Bar(
        y=names, x=shares, orientation="h", marker_color=_BLUE, showlegend=False,
        text=[f"{share:.0f}% of {paid + lost:,}" for share, (_n, paid, lost) in zip(shares, rows, strict=True)],
        textposition="outside", cliponaxis=False, hoverinfo="text",
        hovertext=[f"{name}<br>Share paid: {share:.1f}%<br>Paid: {paid:,}<br>Lost: {lost:,}"
                   for name, share, (_n, paid, lost) in zip(names, shares, rows, strict=True)])
    return _chart(
        ctx.go, "Share paid by category",
        "Pair level: each pair counts once, filed under the Kalshi category of contract A "
        "(the earlier deadline), most pairs first. The bar text is the share and the number "
        "of pairs that paid or lost.", [trace], "who-category", x_title="Share paid (%)",
        xaxis={"range": [0, 100]}, yaxis={"autorange": "reversed", "automargin": True},
        height=_bar_height(len(rows)), right=110)


def _who_gap_chart(ctx: _Build) -> str:
    """
    The share paid by the days between the two stated deadlines.

    Args:
        ctx (_Build): What the build gives every section.

    Returns:
        str: HTML for the chart.
    """
    bins = _outcome_bins(ctx.conn, "SELECT pair_id, pair_paid, gap_days AS v FROM pairs",
                         _GAP_EDGES)
    starts = (1, *_GAP_EDGES[:-1])
    labels = [f"{start} to {edge - 1}" for start, edge in zip(starts, _GAP_EDGES, strict=True)]
    labels.append(f"{_GAP_EDGES[-1]} or more")
    shares = [None if not (p + lo) else 100.0 * p / (p + lo)
              for p, lo in zip(bins.paid, bins.lost, strict=True)]
    trace = ctx.go.Bar(
        x=labels, y=shares, marker_color=_BLUE, showlegend=False, textposition="auto",
        text=["" if s is None else f"{s:.0f}%" for s in shares], hoverinfo="text",
        hovertext=[f"{label} days<br>Share paid: {_percent(None if s is None else s / 100)}"
                   f"<br>Paid: {p:,}<br>Lost: {lo:,}"
                   for label, s, p, lo in zip(labels, shares, bins.paid, bins.lost, strict=True)])
    return _chart(
        ctx.go, "Share paid by days between the deadlines",
        "Pair level: each pair counts once, by the days between the deadlines its two "
        "contracts' wording states. The hover gives the pairs that paid and lost.",
        [trace], "who-gap", x_title="Days between the two deadlines", y_title="Share paid (%)",
        yaxis={"range": [0, 100]})


def _who_mid_chart(ctx: _Build) -> str:
    """
    The share paid by the mid spread at each pair's first hour that has one.

    Draws the line 1 - k x mid spread when a usable k was given.

    Args:
        ctx (_Build): What the build gives every section.

    Returns:
        str: HTML for the chart.
    """
    # The first hourly row of each pair that has a mid spread: a lookup by
    # the table's key, so it stops at that row instead of reading the pair's rows
    mid = _snapshot_column("mid_spread")
    first = (f"SELECT s.{mid} FROM snapshots AS s WHERE s.pair_id = p.pair_id "
             f"AND s.{mid} IS NOT NULL ORDER BY s.ts LIMIT 1")
    source = f"SELECT p.pair_id AS pair_id, p.pair_paid AS pair_paid, ({first}) AS v FROM pairs AS p"
    bins = _outcome_bins(ctx.conn, source, _MID_BAND_EDGES)
    centers = [-_MID_BAND_WIDTH / 2] + [edge + _MID_BAND_WIDTH / 2 for edge in _MID_BAND_EDGES]
    labels = (["below 0"]
              + [f"{low:g} to {high:g}"
                 for low, high in zip(_MID_BAND_EDGES, _MID_BAND_EDGES[1:], strict=False)]
              + [f"{_MID_BAND_EDGES[-1]:g} or more"])
    shares = [None if not (p + lo) else 100.0 * p / (p + lo)
              for p, lo in zip(bins.paid, bins.lost, strict=True)]
    counts = [p + lo for p, lo in zip(bins.paid, bins.lost, strict=True)]
    traces = [ctx.go.Bar(
        x=centers, y=shares, width=_MID_BAND_WIDTH * 0.9, marker_color=_BLUE,
        name="Share paid", text=["" if n == 0 else f"{n:,}" for n in counts],
        textposition="auto", hoverinfo="text",
        hovertext=[f"Mid spread {label}<br>Share paid: {_percent(None if s is None else s / 100)}"
                   f"<br>Pairs: {n:,}<br>Paid: {p:,}<br>Lost: {lo:,}"
                   for label, s, n, p, lo in zip(labels, shares, counts, bins.paid, bins.lost,
                                                 strict=True)])]
    if ctx.k_reference is not None:
        # The bot's forecast, 1 - k x mid spread, at a mid spread of 0 and of 1
        # dollar, written out here: config.time_series_profit_prob may only be
        # called on a spread worked out from quotes (a test in test_strategy.py
        # reads every call of it in the package), and a test in
        # test_pair_page.py holds this line equal to that function at both ends
        traces.append(ctx.go.Scatter(
            x=[0.0, 1.0], y=[100.0 * (1 - ctx.k_reference * x) for x in (0.0, 1.0)],
            mode="lines", name=f"1 − k × mid spread, k = {ctx.k_reference:g}",
            line={"color": _AMBER, "width": 3, "dash": "dash"}, hoverinfo="name"))
        k_note = ("The dashed line is the chance of paying the bot forecasts at the saved k "
                  f"({ctx.k_reference:g}): 1 − k × mid spread.")
    elif ctx.k_unusable:
        k_note = ("The k given was not a usable number (a k is above 0 and at most 1), "
                  "so no forecast line is drawn.")
    else:
        k_note = "No saved k was given, so no forecast line is drawn."
    note = ("Pair level: each pair counts once, at its first hourly row that has a mid "
            "spread, in bands 0.1 wide (dollars). The bar text and hover give the pairs in "
            f"each band. {k_note}")
    if bins.missing:
        one = bins.missing == 1
        note += (f" {_count(bins.missing)} pair{'' if one else 's'} that paid or lost "
                 f"never {'has' if one else 'have'} a mid spread and "
                 f"{'is' if one else 'are'} not drawn.")
    return _chart(
        ctx.go, "Share paid by mid spread", note, traces, "who-mid",
        x_title="Mid spread at the pair's first hour that has one (dollars)",
        y_title="Share paid (%)", layout={"bargap": 0.1},
        xaxis={"tickmode": "array", "tickvals": centers, "ticktext": labels},
        yaxis={"range": [0, 100]})


def _who_hours_chart(ctx: _Build) -> str:
    """
    The share paid by the hours from each hourly row to contract A's deadline.

    Args:
        ctx (_Build): What the build gives every section.

    Returns:
        str: HTML for the chart.
    """
    # One scan of the hourly table: each row is filed by its hours to the
    # deadline and counted as paid or lost by its pair's outcome
    source = ("SELECT s.pair_id AS pair_id, p.pair_paid AS pair_paid, "
              f"s.{_snapshot_column('a_hours_to_deadline')} AS v FROM {_HOURLY_WITH_PAIR}")
    bins = _outcome_bins(ctx.conn, source, _HOURS_EDGES)
    days = [edge // _HOURS_PER_DAY for edge in _HOURS_EDGES]
    labels = (["past the deadline", f"under {days[1]} day"]
              + [f"{low} to {high} days" for low, high in zip(days[1:], days[2:], strict=False)]
              + [f"{days[-1]} days or more"])
    rows = [p + lo for p, lo in zip(bins.paid, bins.lost, strict=True)]
    shares = [None if n == 0 else 100.0 * p / n
              for n, p in zip(rows, bins.paid, strict=True)]
    trace = ctx.go.Bar(
        x=labels, y=shares, marker_color=_BLUE, showlegend=False, textposition="auto",
        text=["" if s is None else f"{s:.0f}%" for s in shares], hoverinfo="text",
        hovertext=[f"{label}<br>Share paid: {_percent(None if s is None else s / 100)}"
                   f"<br>Hourly rows: {n:,}<br>Pairs: {pairs:,}"
                   for label, s, n, pairs in zip(labels, shares, rows, bins.pairs, strict=True)])
    note = ("Hourly rows: each row counts once, by the time from that hour to contract A's "
            "stated deadline (the earlier of the two), so a pair that lasts longer counts "
            "more. The bins are whole days: 1 to 3 days is 24 hours up to, not including, "
            "72. The hover gives the rows and the pairs they come from.")
    if bins.missing:
        note += (" 1 row has no hours to the deadline and is not drawn." if bins.missing == 1
                 else f" {_count(bins.missing)} rows have no hours to the deadline and are "
                      "not drawn.")
    return _chart(
        ctx.go, "Share paid by time to the earlier deadline", note, [trace], "who-hours",
        x_title="Time from the row's hour to contract A's deadline (days)",
        y_title="Share paid (%)", yaxis={"range": [0, 100]})


def _who_pays_section(ctx: _Build) -> str:
    """
    Who pays: the outcomes, and the share paid by category, deadline gap, mid spread and hours.

    Args:
        ctx (_Build): What the build gives every section.

    Returns:
        str: HTML for the section's body.
    """
    paid, lost, impossible = _outcome_counts(ctx.conn)
    total = paid + lost + impossible

    def of_all(count: int) -> str:
        """
        Write a count as a share of every pair.

        Args:
            count (int): How many pairs.

        Returns:
            str: A percent with one decimal; NOT_AVAILABLE when the database
                holds no pair.
        """
        return _percent(count / total if total else None)

    outcomes = _table(
        ("Outcome", "Pairs", "Share of all pairs", "What it means"),
        [["Paid", _count(paid), of_all(paid),
          "Both contracts settled the same way: the pair paid $1."],
         ["Lost", _count(lost), of_all(lost),
          "The earlier contract settled NO and the later YES, the in-between outcome: the "
          "pair paid $0."],
         ["Impossible", _count(impossible), of_all(impossible),
          "The earlier contract settled YES and the later NO, which deadlines one inside "
          "the other rule out. Left out of every share."]],
        numeric=(1, 2))
    if paid + lost == 0:
        return outcomes + _note(NOTHING_TO_DRAW)
    intro = _note("Share paid is the pairs that paid out of the pairs that paid or lost. Each "
                  "chart says whether it counts pairs or hourly rows." + _left_out_note(impossible))
    return (outcomes + intro + _who_category_chart(ctx) + _who_gap_chart(ctx)
            + _who_mid_chart(ctx) + _who_hours_chart(ctx))


# ─── Spreads ──────────────────────────────────────────────────────────────────

# The first-hour measures: (chart id, title, snapshot column, what it is)
_SPREAD_MEASURES = (
    ("spreads-ask", "Ask spread at the first hour", "ask_spread",
     "the later contract's YES ask minus the earlier one's, the gap the bot's entry rule reads"),
    ("spreads-bid", "Bid spread at the first hour", "bid_spread",
     "the later contract's YES bid minus the earlier one's"),
    ("spreads-mid", "Mid spread at the first hour", "mid_spread",
     "the later contract's mid minus the earlier one's"))


def _first_hour_source(column: str) -> str:
    """
    Write the SELECT that gives every pair its value at its first hourly row.

    Args:
        column (str): A snapshot column name from this module's own list.

    Returns:
        str: A SELECT of pair_id, pair_paid and the column as v. A pair
            whose first hourly row is missing still appears, with an empty v.

    Raises:
        ValueError: If the column is not a column of the hourly table.
    """
    return ("SELECT p.pair_id AS pair_id, p.pair_paid AS pair_paid, "
            f"s.{_snapshot_column(column)} AS v FROM pairs AS p LEFT JOIN snapshots AS s "
            "ON s.pair_id = p.pair_id AND s.ts = p.first_ts")


def _spread_chart(ctx: _Build, chart_id: str, title: str, column: str, what: str) -> str:
    """
    A stacked paid and lost chart of one spread at each pair's first hour.

    Args:
        ctx (_Build): What the build gives every section.
        chart_id (str): The chart's id.
        title (str): Its heading.
        column (str): The snapshot column that holds the spread.
        what (str): The spread in words, for the note.

    Returns:
        str: HTML for the chart.
    """
    bins = _outcome_bins(ctx.conn, _first_hour_source(column), _SPREAD_EDGES)
    labels = _range_labels(_SPREAD_EDGES, _dollars, "under {edge}", "{edge} or more")
    hover = [f"{label}<br>Pairs: {p + lo:,}<br>Paid: {p:,}<br>Lost: {lo:,}"
             for label, p, lo in zip(labels, bins.paid, bins.lost, strict=True)]
    note = (f"First hour, pair level: each pair counts once, at its first hourly row; {what} "
            "(dollars), in bins $0.05 wide.")
    if bins.missing:
        one = bins.missing == 1
        note += (f" {_count(bins.missing)} pair{'' if one else 's'} that paid or lost "
                 f"{'has' if one else 'have'} no value at {'its' if one else 'their'} first "
                 f"hour and {'is' if one else 'are'} not drawn.")
    return _chart(ctx.go, title, note, _stacked_traces(ctx.go, labels, bins.paid, bins.lost, hover),
                  chart_id, x_title="Spread at the pair's first hour (dollars)",
                  y_title="Pairs", layout={"barmode": "stack"})


def _width_chart(ctx: _Build) -> str:
    """
    Each contract's bid-ask width at each pair's first hour, A and B side by side.

    Args:
        ctx (_Build): What the build gives every section.

    Returns:
        str: HTML for the chart.
    """
    by_leg = {leg: _outcome_bins(ctx.conn, _first_hour_source(f"{leg}_width"), _WIDTH_EDGES)
              for leg in ("a", "b")}
    labels = _range_labels(_WIDTH_EDGES, _dollars, "under {edge}", "{edge} or more")
    traces = []
    for leg, name, color in (("a", "Contract A (earlier)", _BLUE), ("b", "Contract B (later)", _AMBER)):
        bins = by_leg[leg]
        counts = [p + lo for p, lo in zip(bins.paid, bins.lost, strict=True)]
        traces.append(ctx.go.Bar(
            x=labels, y=counts, name=name, marker_color=color, hoverinfo="text",
            hovertext=[f"{name}, width {label}<br>Pairs: {n:,}<br>Paid: {p:,}<br>Lost: {lo:,}"
                       for label, n, p, lo in zip(labels, counts, bins.paid, bins.lost,
                                                  strict=True)]))
    missing = {leg: by_leg[leg].missing for leg in by_leg}
    note = ("First hour, pair level: each pair counts once for each contract, at its first "
            "hourly row; the width is the YES ask minus the YES bid (dollars), in bins $0.02 "
            "wide. The hover gives how many of those pairs paid and lost.")
    if missing["a"] or missing["b"]:
        note += (f" Pairs with no width at their first hour are not drawn: {_count(missing['a'])} "
                 f"for contract A and {_count(missing['b'])} for contract B.")
    return _chart(ctx.go, "Bid-ask width at the first hour", note, traces, "spreads-width",
                  x_title="Bid-ask width at the pair's first hour (dollars)", y_title="Pairs",
                  layout={"barmode": "group"})


def _spreads_section(ctx: _Build) -> str:
    """
    Spreads: the ask, bid and mid spread and each contract's width at the first hour.

    Args:
        ctx (_Build): What the build gives every section.

    Returns:
        str: HTML for the section's body.
    """
    paid, lost, impossible = _outcome_counts(ctx.conn)
    if paid + lost == 0:
        return _note(NOTHING_TO_DRAW)
    parts = [_note("Every chart here reads each pair once, at its first hourly row, and splits "
                   "the pairs by whether they paid or lost." + _left_out_note(impossible))]
    parts += [_spread_chart(ctx, chart_id, title, column, what)
              for chart_id, title, column, what in _SPREAD_MEASURES]
    parts.append(_width_chart(ctx))
    return "".join(parts)


# ─── The sample of hourly rows ────────────────────────────────────────────────
# Movement, Volume and open interest, Columns and Correlations read a sample of
# the hourly rows: the real database holds millions, and a distribution needs
# no more than a couple of hundred thousand. The sample is read once, on the
# first section that asks, and shared.

# Rows fetched from the database at a time while the sample is read
_SAMPLE_CHUNK_ROWS = 20_000
# What a pair's number is multiplied by in the rule that picks the sampled
# hours, so the pairs are read at different hours of the day
_SAMPLE_PAIR_STRIDE = 7_919
_SECONDS_PER_HOUR = 3_600
# The name the sample gives a pair's pair_paid
_PAID = "paid"


def _pair_column(name: str) -> str:
    """
    Check that a name is a column of the pairs table this page reads, and quote it for SQL.

    Args:
        name (str): A column name this module wrote itself.

    Returns:
        str: The name in double quotes.

    Raises:
        ValueError: If the name is not one of pair_features.PAIR_INPUT_COLUMNS
            or pair_paid.
    """
    # The one list of the pair facts a model may read, kept by pair_features
    if name not in (*pair_features.PAIR_INPUT_COLUMNS, "pair_paid"):
        raise ValueError(f"{name!r} is not a column of the pairs table this page reads")
    return '"' + name + '"'


def _sample_columns() -> tuple[str, ...]:
    """
    List the columns of the sample, in order.

    Returns:
        tuple[str, ...]: The hourly columns (pair_features.SNAPSHOT_COLUMNS),
            the pair columns (pair_features.PAIR_INPUT_COLUMNS), then "paid".
    """
    return (*pair_features.SNAPSHOT_COLUMNS, *pair_features.PAIR_INPUT_COLUMNS, _PAID)


def _read_sample(conn: sqlite3.Connection) -> _Sample:
    """
    Read a deterministic sample of the hourly rows.

    K, the step, is the whole number that brings the rows read down to about
    config.PAIR_PAGE_SAMPLE_ROWS: the database's hourly rows divided by that
    many, rounded up, and at least 1. A row is in the sample when its pair's
    number times 7,919, plus its hour counted in whole hours since 1970
    (UTC), leaves no remainder when divided by K. So each pair contributes
    one hour in every K, every row counts once whatever its pair, and the
    same database gives the same sample every time. With K of 1 every row is
    read. Rows of an impossible pair are in the sample, with an empty
    "paid".

    The rows are read in one pass of the hourly table (the pairs table is
    joined on its key) and handed over 20,000 at a time to numpy.

    Args:
        conn (sqlite3.Connection): The read-only connection.

    Returns:
        _Sample: The sample.
    """
    total = int(conn.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0])
    # Read now, so a test or a one-run override can change how much is read
    limit = max(1, int(config.PAIR_PAGE_SAMPLE_ROWS))
    step = max(1, math.ceil(total / limit))
    # Every hourly column and every pair column comes from pair_features' own
    # lists, so the sample reads exactly the columns the database defines
    selected = [f"s.{_snapshot_column(name)}" for name in pair_features.SNAPSHOT_COLUMNS]
    selected += [f"p.{_pair_column(name)}"
                 for name in (*pair_features.PAIR_INPUT_COLUMNS, "pair_paid")]
    sql = f"SELECT {', '.join(selected)} FROM {_HOURLY_WITH_PAIR}"
    params: tuple = ()
    if step > 1:
        sql += (f" WHERE (s.pair_id * {_SAMPLE_PAIR_STRIDE} + s.ts / {_SECONDS_PER_HOUR}) % ? = 0")
        params = (step,)
    chunks = []
    cursor = conn.execute(sql, params)
    while True:
        batch = cursor.fetchmany(_SAMPLE_CHUNK_ROWS)
        if not batch:
            break
        # An empty value (None) becomes NaN
        chunks.append(np.array(batch, dtype=np.float64))
    names = _sample_columns()
    if chunks:
        matrix = np.concatenate(chunks)
        del chunks
        columns = {name: np.ascontiguousarray(matrix[:, i]) for i, name in enumerate(names)}
    else:
        columns = {name: np.empty(0, dtype=np.float64) for name in names}
    return _Sample(rows=len(columns[_PAID]), total=total, step=step, columns=columns)


def _sample_of(ctx: _Build) -> _Sample:
    """
    Give the build's sample of the hourly rows, reading it the first time it is asked for.

    A failed read is logged once, as one WARNING with its traceback, and
    remembered, so each section that needs the sample fails at once with the
    same reason instead of reading again.

    Args:
        ctx (_Build): What the build gives every section.

    Returns:
        _Sample: The sample.

    Raises:
        RuntimeError: If the sample could not be read, with the reason.
    """
    if ctx.sample is None and ctx.sample_error is None:
        try:
            ctx.sample = _read_sample(ctx.conn)
        except Exception as exc:
            logging.warning("Pairs page: the sample of hourly rows could not be read",
                            exc_info=True)
            ctx.sample_error = _one_line(exc)
    if ctx.sample is None:
        raise RuntimeError(f"the sample of hourly rows could not be read ({ctx.sample_error})")
    return ctx.sample


def _sample_words(sample: _Sample) -> str:
    """
    Say in a sentence how many hourly rows a sample holds, and its step K.

    Args:
        sample (_Sample): The sample.

    Returns:
        str: For example "Sample: 187,432 of the database's 1,500,000 hourly rows: one hour
            in every 8 of each pair (K = 8); every sampled row counts once."
    """
    if sample.step == 1:
        return f"Sample: all {_count(sample.rows)} hourly rows of the database (K = 1)."
    return (f"Sample: {_count(sample.rows)} of the database's {_count(sample.total)} hourly rows: "
            f"one hour in every {sample.step} of each pair (K = {sample.step}); every sampled "
            "row counts once.")


@dataclass(frozen=True)
class _Box:
    """
    The five figures of one box of a box chart.

    Attributes:
        count (int): How many values the box is made from.
        lower (float): The 5th percentile, where the lower whisker ends.
        q1 (float): The 25th percentile, the box's bottom.
        median (float): The 50th percentile, the line in the box.
        q3 (float): The 75th percentile, the box's top.
        upper (float): The 95th percentile, where the upper whisker ends.
    """
    count: int
    lower: float
    q1: float
    median: float
    q3: float
    upper: float


# The percentiles a box shows, bottom whisker to top whisker
_BOX_PERCENTILES = (5, 25, 50, 75, 95)
# How to read a box, said once in the intro of each section that draws them
_BOX_READING = ("A box spans the 25th to the 75th percentile of the rows (the middle half), "
                "its line is the median and its whiskers reach the 5th and the 95th percentile.")


def _box_of(values: np.ndarray) -> _Box | None:
    """
    Work out a box from values, leaving out any that are empty.

    Args:
        values (np.ndarray): The values; NaN (and infinity) are left out.

    Returns:
        _Box | None: The box, with percentiles worked out by numpy's default
            (linear) rule; None when no value is left.
    """
    finite = values[np.isfinite(values)]
    if finite.size == 0:
        return None
    lower, q1, median, q3, upper = (float(v) for v in np.percentile(finite, _BOX_PERCENTILES))
    return _Box(int(finite.size), lower, q1, median, q3, upper)


def _box_trace(go: Any, name: str, color: str, labels: list[str],
               boxes: list[_Box | None]) -> Any | None:
    """
    Make one series of boxes, one for each label that has a box.

    Plotly draws each box from the figures given here (its quartiles and
    whiskers), so the page carries no raw points.

    Args:
        go (Any): plotly.graph_objects.
        name (str): The series' name, in the legend.
        color (str): The series' colour.
        labels (list[str]): One label for each position along the x axis.
        boxes (list[_Box | None]): The box at each label, or None for none.

    Returns:
        Any | None: A go.Box trace; None when no label has a box.
    """
    present = [(label, box) for label, box in zip(labels, boxes, strict=True) if box is not None]
    if not present:
        return None
    return go.Box(
        name=name, x=[label for label, _box in present], marker_color=color,
        lowerfence=[box.lower for _label, box in present],
        q1=[box.q1 for _label, box in present],
        median=[box.median for _label, box in present],
        q3=[box.q3 for _label, box in present],
        upperfence=[box.upper for _label, box in present])


def _window_label(suffix: str) -> str:
    """
    Say a window of config.PAIR_FEATURE_WINDOWS in words.

    Args:
        suffix (str): The window's column-name suffix ("1h", "1d", ...).

    Returns:
        str: For example "1 hour", "1 day", "7 days" or "30 days": whole days
            when the window is a whole number of days, else whole hours, else
            seconds. Two windows set against each other ("1h_of_1d") read
            "1 hour of 1 day". The suffix itself when the configuration has no
            such window.
    """
    if "_of_" in suffix:
        return " of ".join(_window_label(part) for part in suffix.split("_of_"))
    # Read now, so the words follow the configured windows
    seconds = dict(config.PAIR_FEATURE_WINDOWS).get(suffix)
    if seconds is None:
        return suffix
    day = _SECONDS_PER_HOUR * _HOURS_PER_DAY
    for unit, length in (("day", day), ("hour", _SECONDS_PER_HOUR)):
        if seconds >= length and seconds % length == 0:
            number = seconds // length
            return f"{number} {unit}{'' if number == 1 else 's'}"
    return f"{seconds} seconds"


def _windows_of(marker: str, legs: tuple[str, ...] | None = None) -> list[str]:
    """
    List the windows an hourly column family comes in, from the columns' own names.

    Args:
        marker (str): What sits between a column's start and its window suffix,
            "_chg_" for movements, "_volume_" for volumes and
            "_volatility_pct_" for the volatilities set against each other.
        legs (tuple[str, ...] | None): The only column starts to read ("a",
            "b"); None reads every column that has the marker.

    Returns:
        list[str]: The window suffixes in the order the columns list them,
            each once.
    """
    found: list[str] = []
    # The windows are in the hourly columns' own names (such as a_volume_1d),
    # so a window added to the columns shows up here without a second list
    for name in pair_features.SNAPSHOT_COLUMNS:
        start, sep, suffix = name.partition(marker)
        if sep and (legs is None or start in legs) and suffix not in found:
            found.append(suffix)
    return found


def _movement_measures() -> list[str]:
    """
    List the measures whose movement is a column, from the columns' own names.

    Returns:
        list[str]: Each measure once, in column order (a_mid, b_mid,
            mid_spread, ask_spread and bid_spread in the current layout).
    """
    found: list[str] = []
    # The measures are in the hourly columns' own names (such as a_mid_chg_1h),
    # so a measure added to the columns shows up here without a second list
    for name in pair_features.SNAPSHOT_COLUMNS:
        measure, sep, _suffix = name.partition("_chg_")
        if sep and measure not in found:
            found.append(measure)
    return found


def _measure_words(measure: str) -> str:
    """
    Say a measure's name in words.

    Args:
        measure (str): A measure from _movement_measures, such as "a_mid" or "mid_spread".

    Returns:
        str: "contract A's mid" for a contract's measure, else the name with spaces
            ("mid spread").
    """
    leg, _sep, rest = measure.partition("_")
    if leg in ("a", "b") and rest:
        return f"contract {leg.upper()}'s {rest.replace('_', ' ')}"
    return measure.replace("_", " ")


# ─── Movement ─────────────────────────────────────────────────────────────────

def _paid_and_lost_chart(ctx: _Build, sample: _Sample, columns: str, windows: list[str],
                         masks: tuple, *, chart_id: str, title: str, figure: str, what: str,
                         x_title: str, y_title: str) -> str:
    """
    One figure over each of its windows, as boxes for paid and for lost pairs.

    Args:
        ctx (_Build): What the build gives every section.
        sample (_Sample): The sample.
        columns (str): What the figure's column names start with, up to their
            window suffix, such as "mid_spread_chg_".
        windows (list[str]): The window suffixes, in column order.
        masks (tuple): (name, colour, mask) for paid and for lost: the mask is
            True for the sample's rows of pairs that paid (or lost).
        chart_id (str): Keyword-only. The chart's id on the page.
        title (str): Keyword-only. The chart's title.
        figure (str): Keyword-only. The figure in words, after "has a", such as
            "change in mid spread".
        what (str): Keyword-only. The note's first words: what the figure is.
        x_title (str): Keyword-only. The windows' axis title.
        y_title (str): Keyword-only. The figure's axis title.

    Returns:
        str: HTML for the chart, or one line saying there is nothing to draw
            when no sampled row has the figure.
    """
    labels = [_window_label(window) for window in windows]
    series = []
    counts = []
    for name, color, mask in masks:
        boxes = [_box_of(sample.columns[f"{columns}{window}"][mask]) for window in windows]
        counts.append([0 if box is None else box.count for box in boxes])
        series.append(_box_trace(ctx.go, name, color, labels, boxes))
    traces = [trace for trace in series if trace is not None]
    if not traces:
        return _note(f"No sampled row of a pair that paid or lost has a {figure}, "
                     "so there is no chart for it.")
    per_window = "; ".join(f"{label} {_count(p)} / {_count(lo)}"
                           for label, p, lo in zip(labels, counts[0], counts[1], strict=True))
    note = f"{what} Rows with a figure, paid / lost: {per_window}."
    return _chart(
        ctx.go, title, note, traces, chart_id, x_title=x_title, y_title=y_title,
        layout={"boxmode": "group"},
        xaxis={"type": "category", "categoryorder": "array", "categoryarray": labels})


def _movement_chart(ctx: _Build, sample: _Sample, measure: str, windows: list[str],
                    masks: tuple) -> str:
    """
    One measure's change over each window, as boxes for paid and for lost pairs.

    Args:
        ctx (_Build): What the build gives every section.
        sample (_Sample): The sample.
        measure (str): The measure, such as "mid_spread".
        windows (list[str]): The window suffixes, in column order.
        masks (tuple): As _paid_and_lost_chart takes them.

    Returns:
        str: HTML for the chart, or one line saying there is nothing to draw
            when no sampled row has a change figure.
    """
    words = _measure_words(measure)
    return _paid_and_lost_chart(
        ctx, sample, f"{measure}_chg_", windows, masks,
        chart_id=f"move-{measure.replace('_', '-')}", title=f"Change in {words}",
        figure=f"change in {words}",
        what=(f"The change in {words} (dollars): its value at the sampled hour minus its value "
              "one window earlier."),
        x_title="Window the change is measured over", y_title="Change (dollars)")


def _volatility_chart(ctx: _Build, sample: _Sample, start: str, words: str, windows: list[str],
                      masks: tuple) -> str:
    """
    How much one price jumped on the way, as boxes for paid and for lost pairs.

    Args:
        ctx (_Build): What the build gives every section.
        sample (_Sample): The sample.
        start (str): What the columns' names start with: "a", "b" or "spread".
        words (str): Whose price it is, such as "contract A's price".
        windows (list[str]): The window suffixes, in column order.
        masks (tuple): As _paid_and_lost_chart takes them.

    Returns:
        str: HTML for the chart, or one line saying there is nothing to draw
            when no sampled row has a volatility.
    """
    return _paid_and_lost_chart(
        ctx, sample, f"{start}_volatility_", windows, masks,
        chart_id=f"move-{start}-volatility", title=f"Volatility of {words}",
        figure=f"volatility of {words}",
        what=(f"How much {words} jumped from one minute to the next in the window (dollars): "
              "0.002 means a usual minute's move was about 0.2 cents away from the average one. "
              "Every window is measured the same way, so they can be compared. An offer that "
              "appears, goes or shifts counts as a move, so in a contract few people trade much of "
              "it is not trading. When nobody offers YES there is no price, so moves into, out of "
              "or across that time are not counted."),
        x_title="Window the volatility is measured over", y_title="Volatility (dollars)")


def _volatility_ratio_chart(ctx: _Build, sample: _Sample, start: str, words: str,
                            windows: list[str], masks: tuple) -> str:
    """
    One price's volatility over a shorter window in percent of a longer one's, paid against lost.

    Args:
        ctx (_Build): What the build gives every section.
        sample (_Sample): The sample.
        start (str): What the columns' names start with: "a", "b" or "spread".
        words (str): Whose price it is, such as "contract A's price".
        windows (list[str]): The pairs of windows, such as "1h_of_1d", in column order.
        masks (tuple): As _paid_and_lost_chart takes them.

    Returns:
        str: HTML for the chart, or one line saying there is nothing to draw
            when no sampled row has a figure.
    """
    return _paid_and_lost_chart(
        ctx, sample, f"{start}_volatility_pct_", windows, masks,
        chart_id=f"move-{start}-volatility-pct",
        title=f"Recent against usual volatility of {words}",
        figure=f"recent against usual volatility of {words}",
        what=(f"How much {words} jumped in the shorter window, as a percent of how much it jumped "
              "in the longer one. Above 100 it was jumpier than usual, and 0 means no jumps in the "
              "shorter window. A row has no figure when the price never moved in the longer one."),
        x_title="Shorter window of longer window", y_title="Volatility (percent of the longer)")


def _movement_section(ctx: _Build) -> str:
    """
    Movement: how each contract's mid and each spread moved over each window, and how much
    the prices jumped on the way, paid against lost.

    Reads the sample. A sampled row of an impossible pair is in neither group.

    Args:
        ctx (_Build): What the build gives every section.

    Returns:
        str: HTML for the section's body.

    Raises:
        RuntimeError: If the sample could not be read.
    """
    sample = _sample_of(ctx)
    if sample.rows == 0:
        return _note(NO_HOURLY_ROWS)
    paid = sample.columns[_PAID] == 1.0
    lost = sample.columns[_PAID] == 0.0
    if not (paid.any() or lost.any()):
        return _note(NOTHING_TO_DRAW)
    masks = (("Paid", _PAID_COLOR, paid), ("Lost", _LOST_COLOR, lost))
    windows = _windows_of("_chg_")
    intro = _note(
        f"{_sample_words(sample)} Each chart takes one measure and shows, for each window, "
        "how it changed in the sampled rows of pairs that paid (green) and of pairs that lost "
        "(orange), then how much each price, and the gap between the two, jumped on the way "
        f"(volatility). {_BOX_READING} A row's change is empty, and not counted, when either "
        "value it needs is missing, as in a pair's first hours, and its volatility when fewer "
        f"than {config.PAIR_VOLATILITY_MIN_SHARE:.0%} of the window's moves are known. Rows of an "
        "impossible pair are left out.")
    # The volatilities' own windows, and the pairs of them set against each other
    jumps, ratios = list(config.PAIR_VOLATILITY_WINDOWS), _windows_of("_volatility_pct_")
    prices = (("a", "contract A's price"), ("b", "contract B's price"),
              ("spread", "the gap between the two prices"))
    return (intro
            + "".join(_movement_chart(ctx, sample, measure, windows, masks)
                      for measure in _movement_measures())
            + "".join(_volatility_chart(ctx, sample, start, words, jumps, masks)
                      for start, words in prices)
            + "".join(_volatility_ratio_chart(ctx, sample, start, words, ratios, masks)
                      for start, words in prices))


# ─── Volume and open interest ─────────────────────────────────────────────────

def _volume_chart(ctx: _Build, sample: _Sample, windows: list[str]) -> str:
    """
    Each contract's volume over each window, A and B side by side, on a log axis.

    Args:
        ctx (_Build): What the build gives every section.
        sample (_Sample): The sample.
        windows (list[str]): The window suffixes, in column order.

    Returns:
        str: HTML for the chart, or one line saying there is nothing to draw
            when no sampled row has a volume above 0.
    """
    labels = [_window_label(window) for window in windows]
    series = []
    counts = {}
    for leg, name, color in (("a", "Contract A (earlier)", _BLUE),
                             ("b", "Contract B (later)", _AMBER)):
        boxes = []
        for window in windows:
            values = sample.columns[f"{leg}_volume_{window}"]
            # Only rows that traded: zero cannot be drawn on a log axis, and the
            # table beside the chart counts the rows that did not
            boxes.append(_box_of(values[values > 0]))
        counts[leg] = [0 if box is None else box.count for box in boxes]
        series.append(_box_trace(ctx.go, name, color, labels, boxes))
    traces = [trace for trace in series if trace is not None]
    if not traces:
        return _note("No sampled row has any contract trading in any window, so there is no "
                     "volume chart.")
    per_window = "; ".join(f"{label} {_count(a)} / {_count(b)}"
                           for label, a, b in zip(labels, counts["a"], counts["b"], strict=True))
    note = ("For each contract and window, how many contracts traded in the window that ends "
            "at the sampled hour. Only sampled rows in which the contract traded something are "
            "drawn (zero cannot sit on a log axis; the table below counts the rows with no "
            "trades). The axis is logarithmic: each gridline is ten times the one before. "
            f"Rows drawn, contract A / contract B: {per_window}.")
    return _chart(
        ctx.go, "Volume over each window", note, traces, "vol-volume",
        x_title="Window the volume is added up over",
        y_title="Contracts traded in the window (log scale)",
        layout={"boxmode": "group"},
        xaxis={"type": "category", "categoryorder": "array", "categoryarray": labels},
        yaxis={"type": "log"})


def _open_interest_chart(ctx: _Build, sample: _Sample) -> str:
    """
    Each contract's open interest, A and B side by side, on a log axis.

    Args:
        ctx (_Build): What the build gives every section.
        sample (_Sample): The sample.

    Returns:
        str: HTML for the chart, or one line saying there is nothing to draw
            when no sampled row has an open interest above 0.
    """
    label = "Open interest"
    series = []
    drawn = {}
    left_out = {}
    for leg, name, color in (("a", "Contract A (earlier)", _BLUE),
                             ("b", "Contract B (later)", _AMBER)):
        values = sample.columns[f"{leg}_open_interest"]
        box = _box_of(values[values > 0])
        drawn[leg] = 0 if box is None else box.count
        # Rows with an open interest of 0, and rows with none, are not drawn
        left_out[leg] = int(np.count_nonzero(values == 0))
        series.append(_box_trace(ctx.go, name, color, [label], [box]))
    traces = [trace for trace in series if trace is not None]
    if not traces:
        return _note("No sampled row has an open interest above 0, so there is no open "
                     "interest chart.")
    note = ("Contracts held open at the sampled hour, for each contract, from its latest "
            "hourly price record (Kalshi's hourly candle). The axis is logarithmic: each "
            "gridline is ten times the one before. "
            f"Rows drawn, contract A / contract B: {_count(drawn['a'])} / {_count(drawn['b'])}. "
            "Sampled rows with an open interest of 0 are not drawn: "
            f"{_count(left_out['a'])} / {_count(left_out['b'])}.")
    return _chart(
        ctx.go, "Open interest", note, traces, "vol-oi", y_title="Contracts held open (log scale)",
        layout={"boxmode": "group"}, yaxis={"type": "log"})


def _no_trades_table(sample: _Sample, windows: list[str]) -> str:
    """
    The share of sampled rows in which each contract traded nothing in each window.

    Args:
        sample (_Sample): The sample.
        windows (list[str]): The window suffixes, in column order.

    Returns:
        str: HTML for the table: one row for each window, and for each contract
            the share of the sampled rows that have a volume figure whose
            volume is 0, with the counts.
    """
    rows = []
    for window in windows:
        cells = [_window_label(window)]
        for leg in ("a", "b"):
            values = sample.columns[f"{leg}_volume_{window}"]
            known = int(np.count_nonzero(np.isfinite(values)))
            idle = int(np.count_nonzero(values == 0))
            cells.append(f"{_percent(idle / known)} ({_count(idle)} of {_count(known)})"
                         if known else NOT_AVAILABLE)
        rows.append(cells)
    return _table(
        ("Window", "Contract A (earlier)", "Contract B (later)"), rows, numeric=(1, 2),
        caption="Sampled rows in which the contract traded nothing in the window (volume 0), "
                "out of the sampled rows that have a volume figure.")


def _volume_section(ctx: _Build) -> str:
    """
    Volume and open interest: how much each contract traded and how many contracts are held.

    Reads the sample.

    Args:
        ctx (_Build): What the build gives every section.

    Returns:
        str: HTML for the section's body.

    Raises:
        RuntimeError: If the sample could not be read.
    """
    sample = _sample_of(ctx)
    if sample.rows == 0:
        return _note(NO_HOURLY_ROWS)
    windows = _windows_of("_volume_", ("a", "b"))
    return (_note(f"{_sample_words(sample)} Every sampled row counts, whether its pair paid, "
                  f"lost or is impossible. {_BOX_READING}")
            + _volume_chart(ctx, sample, windows) + _no_trades_table(sample, windows)
            + _open_interest_chart(ctx, sample))


# ─── Categories and tags ──────────────────────────────────────────────────────

def _tag_counts(conn: sqlite3.Connection) -> tuple[list[tuple[str, int, int]], int]:
    """
    Count the pairs that paid and lost under each tag.

    A pair counts once for a tag that either of its two contracts carries.
    The tags are a JSON list in the contracts table, read here in Python.

    Args:
        conn (sqlite3.Connection): The read-only connection.

    Returns:
        tuple[list[tuple[str, int, int]], int]: (tag, paid, lost) for every
            tag on a pair that paid or lost, most pairs first, then by name;
            and how many tag lists (a pair has two, one for each contract)
            could not be read.
    """
    totals: dict[str, list[int]] = {}
    unreadable = 0
    for paid_flag, tags_a, tags_b in conn.execute(
            "SELECT p.pair_paid, ca.tags, cb.tags FROM pairs AS p "
            "LEFT JOIN contracts AS ca ON ca.ticker = p.ticker_a "
            "LEFT JOIN contracts AS cb ON cb.ticker = p.ticker_b "
            "WHERE p.pair_paid IS NOT NULL"):
        names: set[str] = set()
        for text in (tags_a, tags_b):
            try:
                listed = json.loads(text) if text else []
            except (TypeError, ValueError):
                unreadable += 1
                continue
            if isinstance(listed, list):
                names.update(tag for tag in listed if isinstance(tag, str) and tag.strip())
            else:
                unreadable += 1
        for name in names:
            entry = totals.setdefault(name, [0, 0])
            entry[0 if paid_flag == 1 else 1] += 1
    ranked = sorted(((name, paid, lost) for name, (paid, lost) in totals.items()),
                    key=lambda entry: (-(entry[1] + entry[2]), entry[0]))
    return ranked, unreadable


def _stacked_bar_chart(ctx: _Build, chart_id: str, title: str, note: str,
                       rows: list[tuple[str, int, int]], what: str) -> str:
    """
    A horizontal stacked bar chart of pairs that paid and lost, one bar per name.

    Args:
        ctx (_Build): What the build gives every section.
        chart_id (str): The chart's id.
        title (str): Its heading.
        note (str): Its note.
        rows (list[tuple[str, int, int]]): (name, paid, lost), in the order to
            draw them from the top.
        what (str): What a bar is a bar of, for the axis title.

    Returns:
        str: HTML for the chart.
    """
    names = [_plot_text(name) for name, _paid, _lost in rows]
    traces = [
        ctx.go.Bar(y=names, x=[paid for _n, paid, _l in rows], orientation="h", name="Paid",
                   marker_color=_PAID_COLOR, hoverinfo="text",
                   hovertext=[f"{name}<br>Paid: {paid:,}<br>Lost: {lost:,}"
                              for name, (_n, paid, lost) in zip(names, rows, strict=True)]),
        ctx.go.Bar(y=names, x=[lost for _n, _p, lost in rows], orientation="h", name="Lost",
                   marker_color=_LOST_COLOR, hoverinfo="text",
                   hovertext=[f"{name}<br>Paid: {paid:,}<br>Lost: {lost:,}"
                              for name, (_n, paid, lost) in zip(names, rows, strict=True)])]
    return _chart(ctx.go, title, note, traces, chart_id, x_title=what,
                  layout={"barmode": "stack"},
                  yaxis={"autorange": "reversed", "automargin": True},
                  height=_bar_height(len(rows)))


def _categories_section(ctx: _Build) -> str:
    """
    Categories and tags: pairs per category and the tags on the most pairs.

    Args:
        ctx (_Build): What the build gives every section.

    Returns:
        str: HTML for the section's body.
    """
    paid, lost, impossible = _outcome_counts(ctx.conn)
    if paid + lost == 0:
        return _note(NOTHING_TO_DRAW)
    categories = _category_counts(ctx.conn)
    tags, unreadable = _tag_counts(ctx.conn)
    # Only the tags on the most pairs are drawn: there can be hundreds, and the
    # chart stays readable at the configured number
    top = tags[:config.PAIR_PAGE_TOP_TAGS]
    left_out = _left_out_note(impossible)
    parts = [_stacked_bar_chart(
        ctx, "cat-pairs", "Pairs per category",
        "Pair level: each pair counts once, under the Kalshi category of contract A (the "
        "earlier deadline), most pairs first, split into the pairs that paid and lost. "
        f"A pair with no category listed is under '{NO_CATEGORY}'." + left_out,
        categories, "Pairs")]
    if top:
        tag_note = (
            f"Pair level: the {_count(len(top))} tags on the most pairs of {_count(len(tags))}. "
            "A pair counts once for a tag that either of its two contracts carries, so a pair "
            "with several tags is in several bars, and a bar's pairs are not additive "
            "across bars." + left_out)
        if unreadable:
            tag_note += (" 1 tag list could not be read and is not counted." if unreadable == 1
                         else f" {_count(unreadable)} tag lists could not be read and are not "
                              "counted.")
        parts.append(_stacked_bar_chart(ctx, "cat-tags", "Pairs per tag", tag_note, top, "Pairs"))
    else:
        parts.append(_note("No pair that paid or lost carries a tag, so there is no tags chart."))
    return "".join(parts)


# ─── Over time ────────────────────────────────────────────────────────────────

def _month_range(first: str, last: str) -> list[str]:
    """
    List every UTC month from one to another, both included.

    Args:
        first (str): The first month, "YYYY-MM".
        last (str): The last month, "YYYY-MM".

    Returns:
        list[str]: Every month in between, in order: one month when the two
            are the same, and an empty list when last is before first.
    """
    year, month = int(first[:4]), int(first[5:7])
    end_year, end_month = int(last[:4]), int(last[5:7])
    months = []
    while (year, month) <= (end_year, end_month):
        months.append(f"{year:04d}-{month:02d}")
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return months


def _over_time_section(ctx: _Build) -> str:
    """
    Over time: new pairs and hourly rows per month, and the share paid by first month.

    Months are UTC calendar months.

    Args:
        ctx (_Build): What the build gives every section.

    Returns:
        str: HTML for the section's body.
    """
    conn = ctx.conn
    by_first = {month: (n, paid, lost) for month, n, paid, lost in conn.execute(
        "SELECT strftime('%Y-%m', first_ts, 'unixepoch') AS m, COUNT(*), "
        "COALESCE(SUM(pair_paid = 1), 0), COALESCE(SUM(pair_paid = 0), 0) "
        "FROM pairs GROUP BY m")}
    # One scan of the hourly table's time index
    by_row = dict(conn.execute(
        "SELECT strftime('%Y-%m', ts, 'unixepoch') AS m, COUNT(*) FROM snapshots GROUP BY m"))
    seen = [month for month in (*by_first, *by_row) if isinstance(month, str)]
    if not seen:
        return _note("The database holds no pairs, so there is nothing to draw here.")
    months = _month_range(min(seen), max(seen))
    counts = [by_first.get(month, (0, 0, 0)) for month in months]
    new_pairs = [n for n, _paid, _lost in counts]
    new_rows = [by_row.get(month, 0) for month in months]
    decided = [paid + lost for _n, paid, lost in counts]
    shares = [None if count == 0 else 100.0 * paid / count
              for (_n, paid, _lost), count in zip(counts, decided, strict=True)]
    month_axis = {"type": "category"}
    new_chart = _chart(
        ctx.go, "New pairs per month",
        "Pair level: each pair counts once, in the UTC month of its first hourly row.",
        [ctx.go.Bar(x=months, y=new_pairs, marker_color=_BLUE, showlegend=False)],
        "time-new", x_title="Month (UTC)", y_title="New pairs", xaxis=month_axis)
    rows_chart = _chart(
        ctx.go, "Hourly rows per month",
        "Hourly rows: each row counts once, in the UTC month of its hour.",
        [ctx.go.Bar(x=months, y=new_rows, marker_color=_BLUE, showlegend=False)],
        "time-rows", x_title="Month (UTC)", y_title="Hourly rows", xaxis=month_axis)
    paid_chart = _chart(
        ctx.go, "Share paid by the month a pair first appears",
        "Pair level: each pair counts once, in the UTC month of its first hourly row. A month "
        "with few pairs swings widely, so read the pair count in the hover; a month with no "
        "pair that paid or lost has no point.",
        [ctx.go.Scatter(
            x=months, y=shares, mode="lines+markers", line={"color": _BLUE}, showlegend=False,
            connectgaps=False, hoverinfo="text",
            hovertext=[f"{month}<br>Share paid: {_percent(None if s is None else s / 100)}"
                       f"<br>Pairs that paid or lost: {n:,}"
                       for month, s, n in zip(months, shares, decided, strict=True)])],
        "time-paid", x_title="Month a pair first appears (UTC)", y_title="Share paid (%)",
        xaxis=month_axis, yaxis={"range": [0, 100]})
    return new_chart + rows_chart + paid_chart


# ─── Columns ──────────────────────────────────────────────────────────────────

# Significant digits a figure in the Columns table is shown with, and the size
# below which it is written in scientific form instead
_FIGURE_DIGITS = 3
_SMALLEST_PLAIN_FIGURE = 0.0001


def _figure(value: float | None) -> str:
    """
    Write a figure with three significant digits and thousands separators.

    Args:
        value (float | None): The figure, or None when there is none.

    Returns:
        str: For example "0.450", "12.3", "3,300" or "-0.0123"; "1.23e-05" for a
            figure smaller than 0.0001; NOT_AVAILABLE for None, NaN or infinity.
    """
    if value is None or not math.isfinite(value):
        return NOT_AVAILABLE
    if value == 0:
        return "0"
    size = abs(value)
    if size < _SMALLEST_PLAIN_FIGURE:
        return f"{value:.{_FIGURE_DIGITS - 1}e}"
    decimals = max(0, _FIGURE_DIGITS - 1 - math.floor(math.log10(size)))
    return f"{value:,.{decimals}f}"


def _exact_column_stats(
        conn: sqlite3.Connection) -> tuple[int, dict[str, tuple[int, float | None]]]:
    """
    Count how many hourly rows fill each column, and average each column, over every row.

    One pass of the hourly table with the pairs table joined on its key, so a
    pair column (such as ladder) is counted once for each hourly row of its
    pair, like the hourly columns.

    Args:
        conn (sqlite3.Connection): The read-only connection.

    Returns:
        tuple[int, dict[str, tuple[int, float | None]]]: How many hourly rows
            there are, and for each column of pair_features.SNAPSHOT_COLUMNS and
            pair_features.PAIR_INPUT_COLUMNS the rows where it has a value and
            its mean over them (None when it has none).
    """
    # The same two lists as the table of columns, so every column gets a figure
    names = (*pair_features.SNAPSHOT_COLUMNS, *pair_features.PAIR_INPUT_COLUMNS)
    selected = []
    for name in pair_features.SNAPSHOT_COLUMNS:
        quoted = f"s.{_snapshot_column(name)}"
        selected += [f"COUNT({quoted})", f"AVG({quoted})"]
    for name in pair_features.PAIR_INPUT_COLUMNS:
        quoted = f"p.{_pair_column(name)}"
        selected += [f"COUNT({quoted})", f"AVG({quoted})"]
    row = conn.execute(
        f"SELECT COUNT(*), {', '.join(selected)} FROM {_HOURLY_WITH_PAIR}").fetchone()
    stats = {name: (int(row[1 + 2 * i]), row[2 + 2 * i]) for i, name in enumerate(names)}
    return int(row[0]), stats


def _columns_section(ctx: _Build) -> str:
    """
    Columns: what every hourly and pair column means, how full it is, and its typical values.

    The share of hourly rows filled and the mean are exact, worked out by SQL
    over every row. The median and the 5th and 95th percentiles read the
    sample, so they are left as dashes, with a warning, when it cannot be read.

    Args:
        ctx (_Build): What the build gives every section.

    Returns:
        str: HTML for the section's body.
    """
    total, exact = _exact_column_stats(ctx.conn)
    sample, unread = None, ""
    try:
        sample = _sample_of(ctx)
    except RuntimeError:
        # The sample is only part of this table: say so and draw the rest
        unread = _note(SAMPLE_UNREAD.format(reason=ctx.sample_error), "warn")
    rows = []
    # One row for each column the database defines, with its meaning in the
    # words pair_features gives it (never worded a second time here)
    for name in (*pair_features.SNAPSHOT_COLUMNS, *pair_features.PAIR_INPUT_COLUMNS):
        filled, mean = exact[name]
        box = None if sample is None else _box_of(sample.columns[name])
        rows.append([
            name, pair_features.COLUMN_MEANINGS.get(name, NOT_AVAILABLE),
            _percent(filled / total if total else None),
            _figure(None if mean is None else float(mean)),
            NOT_AVAILABLE if box is None else _figure(box.median),
            NOT_AVAILABLE if box is None else _figure(box.lower),
            NOT_AVAILABLE if box is None else _figure(box.upper)])
    sample_line = "" if sample is None else f" {_sample_words(sample)}"
    intro = _note(
        f"Every column of the hourly table, then the facts about a whole pair (from ladder "
        f"on). Filled and Mean read all {_count(total)} hourly rows of the database: "
        "Filled is the share of rows that have a value, Mean the average of those values. A "
        "pair's own columns count once for each of its hourly rows, so a pair that lasts longer "
        "counts more. Median and the 5th and 95th percentiles (the values below which half, "
        f"5% and 95% of the rows fall) read the sample.{sample_line} A dash means there is no "
        "value to work it out from.")
    table = _table(
        ("Column", "Meaning", "Filled", "Mean", "Median", "5th percentile", "95th percentile"),
        rows, numeric=(2, 3, 4, 5, 6))
    return unread + intro + table


# ─── Correlations ─────────────────────────────────────────────────────────────

# A pair of columns needs at least this many sampled rows where both have a
# value to have a correlation
_CORR_MIN_ROWS = 30
# Colours of the correlation scale: -1 red, 0 white, +1 blue
_CORR_SCALE = [[0.0, "#b2182b"], [0.5, "#ffffff"], [1.0, "#2166ac"]]
# Pixels for each column of the heatmap, and the room its labels and bar need
_CORR_ROW_PX = 16
_CORR_EXTRA_PX = 140


def _correlation_grid(
        sample: _Sample) -> tuple[list[str], list[list[float | None]], list[list[int]]]:
    """
    Work out the correlation of every two columns of the sample.

    Pearson's correlation, taken pairwise: for each two columns, over the
    sampled rows where both have a value. A pair of columns reads None (blank)
    when fewer than _CORR_MIN_ROWS rows have both, or when either has no spread
    over those rows (every value the same).

    Args:
        sample (_Sample): The sample.

    Returns:
        tuple[list[str], list[list[float | None]], list[list[int]]]: The
            column names, in order (the hourly columns, the pair columns, paid);
            the grid of correlations, rounded to 3 decimals, row i being the
            column named i; and the grid of how many rows have both.
    """
    import pandas as pd  # local: only this section needs pandas
    names = list(_sample_columns())
    frame = pd.DataFrame({name: sample.columns[name] for name in names})
    # Pairwise-complete Pearson: pandas leaves a pair under min_periods rows,
    # or with no spread, as NaN
    correlations = frame.corr(method="pearson", min_periods=_CORR_MIN_ROWS).to_numpy(dtype=float)
    present = frame.notna().to_numpy().astype(np.float32)
    # Rows where both columns have a value: a count of at most the sample's
    # size, which float32 holds exactly below 16.7 million rows
    shared = np.rint(present.T @ present).astype(np.int64)
    grid: list[list[float | None]] = []
    for i in range(len(names)):
        grid.append([
            round(float(min(1.0, max(-1.0, correlations[i, j]))), 3)
            if shared[i, j] >= _CORR_MIN_ROWS and np.isfinite(correlations[i, j]) else None
            for j in range(len(names))])
    return names, grid, shared.tolist()


def _correlations_section(ctx: _Build) -> str:
    """
    Correlations: which columns move together, as a heatmap over the sample.

    Args:
        ctx (_Build): What the build gives every section.

    Returns:
        str: HTML for the section's body.

    Raises:
        RuntimeError: If the sample could not be read.
    """
    sample = _sample_of(ctx)
    if sample.rows == 0:
        return _note(NO_HOURLY_ROWS)
    names, grid, shared = _correlation_grid(sample)
    trace = ctx.go.Heatmap(
        z=grid, x=names, y=names, zmin=-1, zmax=1, colorscale=_CORR_SCALE, hoverongaps=False,
        text=[[f"Rows with both: {n:,}" for n in row] for row in shared],
        hovertemplate="%{y}<br>%{x}<br>Correlation: %{z}<br>%{text}<extra></extra>",
        colorbar={"title": {"text": "Correlation"}, "thickness": 14})
    note = (
        f"{_sample_words(sample)} Each square is the correlation of two columns, over the "
        "sampled rows where both have a value: 1 (dark blue) means they rise and fall together, "
        "-1 (dark red) that one rises as the other falls, 0 (white) no straight-line link. A "
        f"square is blank when fewer than {_CORR_MIN_ROWS} rows have both values or a column "
        "never changes over them. \"paid\" is 1 for a pair that paid and 0 for one that lost; "
        "rows of an impossible pair have no value for it. This shows which columns move "
        "together, not why: many columns are worked out from the same quotes, so they move "
        "together by construction, and the rows of one pair, or of one event, are not "
        "independent of each other.")
    axis = {"type": "category", "dtick": 1, "automargin": True, "tickfont": {"size": 9}}
    chart = _chart(
        ctx.go, "How the columns move together", note, [trace], "corr-heatmap",
        xaxis={**axis, "tickangle": -90}, yaxis={**axis, "autorange": "reversed"},
        height=max(_CHART_HEIGHT, _CORR_ROW_PX * len(names) + _CORR_EXTRA_PX))
    return chart


# ─── The page ─────────────────────────────────────────────────────────────────

# The sections the page builds, in page order. Overview and Columns draw no
# chart; Movement, Volume and open interest, Columns and Correlations read the
# sample of hourly rows
_SECTIONS: tuple[_Section, ...] = (
    _Section(SEC_OVERVIEW, HEADING_OVERVIEW, _overview_section, False),
    _Section(SEC_WHO_PAYS, HEADING_WHO_PAYS, _who_pays_section, True),
    _Section(SEC_SPREADS, HEADING_SPREADS, _spreads_section, True),
    _Section(SEC_MOVEMENT, HEADING_MOVEMENT, _movement_section, True),
    _Section(SEC_VOLUME, HEADING_VOLUME, _volume_section, True),
    _Section(SEC_CATEGORIES, HEADING_CATEGORIES, _categories_section, True),
    _Section(SEC_OVER_TIME, HEADING_OVER_TIME, _over_time_section, True),
    _Section(SEC_COLUMNS, HEADING_COLUMNS, _columns_section, False),
    _Section(SEC_CORRELATIONS, HEADING_CORRELATIONS, _correlations_section, True),
)


def _section_html(section: _Section, ctx: _Build) -> str:
    """
    One section of the page; a section that cannot be built says so and the rest go on.

    Args:
        section (_Section): The section.
        ctx (_Build): What the build gives every section.

    Returns:
        str: HTML for the section: its heading and either its body or one
            warning that names it and says why it could not be built.
    """
    try:
        if section.needs_charts and ctx.go is None:
            raise RuntimeError(CHARTS_UNAVAILABLE)
        body = section.build(ctx)
    except Exception as exc:
        logging.warning("Pairs page: the %s section could not be built", section.heading,
                        exc_info=True)
        body = _note(SECTION_FAILED.format(section=section.heading, reason=_one_line(exc)),
                     "warn")
    return (f'<section id="sec-{_esc(section.sec_id)}"><h2>{_esc(section.heading)}</h2>'
            f"{body}</section>")


def _page_html(body: str, built: str) -> str:
    """
    Wrap a page's body in the page chrome.

    Args:
        body (str): The sections (or the one warning) and the Terms.
        built (str): When the page was built, as text (UTC).

    Returns:
        str: The whole page: the head (Plotly from the CDN, pinned), the
            title, the Terms link and the built line, then the body.
    """
    return (
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{_esc(PAGE_TITLE)}</title>"
        # The same pinned Plotly the Data page loads, so the browser fetches it once
        f'<script src="{_esc(config.LIVE_DASHBOARD_PLOTLY_URL)}" '
        f'integrity="{_esc(config.LIVE_DASHBOARD_PLOTLY_SRI)}" crossorigin="anonymous">'
        f"</script><style>{_CSS}</style></head><body><main>"
        f"<h1>{_esc(PAGE_TITLE)}</h1>"
        # The link to the Terms section the page ends with
        f"<p>{glossary.terms_link_html(glossary.PAGE_PAIRS)}</p>"
        f'<p class="note" id="built">{_esc(PAGE_BUILT.format(when=built))}</p>'
        f"{body}"
        # The dictionary's own terms for this page
        f"{glossary.terms_section_html(glossary.PAGE_PAIRS)}"
        "</main></body></html>\n")


def _render(conn: sqlite3.Connection, db_path: Path, k_reference: Any, built: str) -> str:
    """
    Draw every section from an open database.

    Args:
        conn (sqlite3.Connection): The read-only connection.
        db_path (Path): The database file.
        k_reference (Any): The k to draw the forecast line for, as given.
        built (str): When the page was built, as text (UTC).

    Returns:
        str: The page's HTML.
    """
    go = None
    try:
        go = _plotly()
    except Exception:
        logging.warning("Pairs page: plotly could not be imported", exc_info=True)
    # A usable k is a number above 0 and at most 1, the range the live settings
    # accept for k (config.LiveSettings); a bool is not a number here
    usable = (isinstance(k_reference, (int, float)) and not isinstance(k_reference, bool)
              and math.isfinite(k_reference) and 0 < k_reference <= 1)
    ctx = _Build(conn=conn, db_path=db_path, go=go,
                 k_reference=float(k_reference) if usable else None,
                 k_unusable=k_reference is not None and not usable, built=built)
    return _page_html("".join(_section_html(section, ctx) for section in _SECTIONS), built)


def _unreadable_page(reason: str, built: str) -> str:
    """
    A page that says the pair database could not be read, and why.

    It still ends with the Terms, so the Terms link works.

    Args:
        reason (str): One line saying why.
        built (str): When the page was built, as text (UTC).

    Returns:
        str: The page's HTML.
    """
    return _page_html(_note(DATABASE_UNREADABLE.format(reason=reason), "warn"), built)


def _fallback_page(reason: str) -> str:
    """
    A page that only says the build failed.

    Args:
        reason (str): One line saying why.

    Returns:
        str: HTML.
    """
    return ('<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
            f"<title>{_esc(PAGE_TITLE)}</title><style>{_CSS}</style></head><body><main>"
            f"<h1>{_esc(PAGE_TITLE)}</h1>{_note(PAGE_FAILED.format(reason=reason), 'warn')}"
            "</main></body></html>\n")


def _write_page(out: Path, text: str) -> Path:
    """
    Write the page beside its final name and rename it into place.

    The temporary file is ".<page name>.<process id>.tmp" in the page's own
    folder, which .gitignore lists, so a write stopped part way leaves nothing
    git would add.

    Args:
        out (Path): The page's path.
        text (str): Its HTML.

    Returns:
        Path: `out`.

    Raises:
        OSError: When the folder or file cannot be written; any earlier page
            is left as it was. Whatever is raised, the temporary file is removed.
    """
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(f".{out.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, out)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    return out


def _same_file(first: Path, second: Path) -> bool:
    """
    Say whether two paths name the same file.

    Args:
        first (Path): One path.
        second (Path): The other.

    Returns:
        bool: True when both exist and are one file (a link counts), or when
            they are the same path once made absolute; False otherwise.
    """
    try:
        if first.exists() and second.exists():
            return os.path.samefile(first, second)
    except OSError:
        pass
    return os.path.abspath(first) == os.path.abspath(second)


def build_pair_page(*, db_file: Path | str | None = None, k_reference: float | None = None,
                    out_path: Path | None = None) -> Path | None:
    """
    Build the Pairs page from the pair database and write it.

    Opens the database read-only, draws every section and writes the page to
    a temporary file beside `out_path`, then renames it into place. Reporting
    only, and it never raises. A database that cannot be opened gives a page
    that says why. A section that fails is logged as one WARNING with its
    traceback and named on the page, and the other sections still draw. A
    page that cannot be written is logged and gives None, and any earlier
    page is left as it was.

    Args:
        db_file (Path | str | None): The pair database; None is
            config.PAIR_DATA_FILE, read now.
        k_reference (float | None): The saved k whose line, 1 - k x mid
            spread, the by-mid-spread chart draws; None draws no line and the
            chart's note says so, and so does a value that is not a number
            above 0 and at most 1.
        out_path (Path | None): Where to write the page; None is
            config.PROJECT_ROOT / config.PAIR_DATA_PAGE_FILENAME, read now.
            A path that is the pair database itself (the one being read or
            config.PAIR_DATA_FILE) is refused: nothing is written.

    Returns:
        Path | None: The page's path, or None when it could not be written.
    """
    out: Path | None = None
    try:
        # The page sits beside the Data page in the project folder, and the
        # database where the pair database is built; both are read now so a
        # test or a one-run override can point them elsewhere
        out = (Path(out_path) if out_path is not None
               else Path(config.PROJECT_ROOT) / config.PAIR_DATA_PAGE_FILENAME)
        built = datetime.now(UTC).strftime(BUILT_TIME_FORMAT)
        db_path = Path(config.PAIR_DATA_FILE if db_file is None else db_file)
        # The page replaces whatever file is at its path, so a path that is a
        # pair database would destroy it: refuse before anything is opened
        if _same_file(out, db_path) or _same_file(out, Path(config.PAIR_DATA_FILE)):
            logging.warning("Pairs page: %s is the pair database, so no page was written there",
                            out)
            return None
        try:
            # Read-only, and refuses a file that is not a pair database of this
            # format; db_path is passed on so the file read is the file the page names
            conn = pair_db.open_read_only(db_path)
        except Exception as exc:
            logging.warning("Pairs page: the pair database could not be read", exc_info=True)
            text = _unreadable_page(_one_line(exc), built)
        else:
            try:
                text = _render(conn, db_path, k_reference, built)
            finally:
                conn.close()
    except Exception as exc:
        logging.warning("Pairs page: the page could not be put together", exc_info=True)
        if out is None:
            return None
        text = _fallback_page(_one_line(exc))
    try:
        return _write_page(out, text)
    except Exception:
        logging.warning("Pairs page: the page could not be written to %s", out, exc_info=True)
        return None
