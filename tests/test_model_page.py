"""
File: test_model_page.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Tests for model_page.py, the Models page builder. Every page is built from
    the test results in tests/model_results_fixture.py, under pytest's tmp_path
    only. They cover what the page says (the menus and their options, the
    metrics table's rows, columns and cells, the notes under it, the lines
    under each month's charts), that its figures agree with the fixture and
    with dashboard._point_kpis (with and without Treasury bill rates), the
    charts (their lines, colours and point counts), the page's script under a
    JavaScript runtime (tests/js/model_harness.js; skipped when there is
    none), that the builder never raises, never changes its input and leaves
    no temporary file, that the module imports no module that places orders,
    the page's file names in .gitignore and config, and that every term the
    Models page's Terms section lists is used on the page. A page whose results
    hold the single-contract models is checked for their columns, cap rows,
    own table, menu choices and the words that say what they are.

Dependencies:
    model_page, backtester, config, dashboard, glossary, input_definitions,
    pair_features, treasury, and the fixture in
    tests/model_results_fixture.py. The JavaScript test runs node, or macOS's
    jsc, when one is installed.

Notes:
    - Each distinct page is built once for the whole module (a build draws
      ten charts), so the content tests read the same text.
    - The tests read the page through small parsers of the page's own markup
      (_blocks, _rows), not through the module's helpers, so they would catch
      a helper and its caller agreeing on a wrong figure.
"""
import ast
import copy
import dataclasses
import html
import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
from datetime import UTC, date, datetime
from html import unescape
from pathlib import Path
from typing import NamedTuple

import pandas as pd
import pytest

from kalshi_betting import (
    backtester,
    config,
    dashboard,
    glossary,
    input_definitions,
    live_dashboard,
    model_page,
    pair_features,
    treasury,
)

from . import model_results_fixture as fx

FORECAST_LABELS = ["Accuracy ratio", "Precision", "Recall", "F1 score", "F0.5 score",
                   "Brier score", "Log loss", "Share paid"]
MONEY_LABELS = ["Trades", "Win rate", "Return", "End value", "Max drawdown", "Sharpe ratio",
                "Sortino ratio"]
ALL_LABELS = FORECAST_LABELS + MONEY_LABELS
# The Rows menu's choices when the saved settings hold rules to keep
ROW_SETS = (*config.MODEL_ROW_SETS, config.MODEL_ROW_SET_RULES)
# Fixed, so the T-bill rate is high enough to change a Sharpe ratio
RATES = treasury.RiskFreeRates(((date(2026, 1, 1), 0.60),), treasury.SOURCE_API,
                               datetime(2026, 12, 17, 12, 0, tzinfo=UTC))
NO_RATES = treasury.RiskFreeRates((), treasury.SOURCE_UNAVAILABLE, None)


# ─── Reading the page ─────────────────────────────────────────────────────────

class Cell(NamedTuple):
    """One table cell: its tag ("th" or "td"), its text lines, its hover text and its class."""
    tag: str
    parts: tuple
    title: str
    css: str

    @property
    def text(self) -> str:
        """The cell's lines joined by one space."""
        return " ".join(self.parts)


class Block(NamedTuple):
    """One view or charts block of the page."""
    kind: str
    iso: str
    rows: str | None
    hidden: bool
    html: str


_BLOCK = re.compile(r'<div id="(view|charts)-(\d{4}-\d\d-\d\d)(?:-(all|monday|my_rules))?" '
                    r'class="view"( hidden)?>')


def _blocks(page: str) -> dict:
    """Every view and charts block, keyed (kind, iso, rows)."""
    marks = list(_BLOCK.finditer(page))
    found = {}
    for number, mark in enumerate(marks):
        end = (marks[number + 1].start() if number + 1 < len(marks)
               else page.index("</section>", mark.end()))
        found[(mark.group(1), mark.group(2), mark.group(3))] = Block(
            mark.group(1), mark.group(2), mark.group(3), bool(mark.group(4)),
            page[mark.end():end])
    return found


def _rows(block_html: str) -> list[list[Cell]]:
    """The first table of a block as rows of cells."""
    table = re.search(r"<table>(.*?)</table>", block_html, re.S).group(1)
    rows = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", table, re.S):
        cells = []
        for tag, attrs, inner in re.findall(r"<t([hd])([^>]*)>(.*?)</t[hd]>", tr, re.S):
            title = re.search(r'title="([^"]*)"', attrs)
            css = re.search(r'class="([^"]*)"', attrs)
            parts = tuple(unescape(p).strip() for p in re.split(r"<[^>]+>", inner)
                          if p.strip())
            cells.append(Cell(f"t{tag}", parts, unescape(title.group(1)) if title else "",
                              css.group(1) if css else ""))
        rows.append(cells)
    return rows


def _notes(block_html: str) -> list[str]:
    """The paragraphs of a block, as plain text."""
    return [unescape(p) for p in re.findall(r'<p class="(?:note|warn)">(.*?)</p>', block_html,
                                            re.S)]


def _section(page: str, sec_id: str) -> str:
    """The inside of one section of the page, from its heading to its end."""
    found = re.search(rf'<section id="sec-{sec_id}">(.*?)</section>', page, re.S)
    assert found, sec_id
    return found.group(1)


def _tables(section_html: str) -> list[list[list[Cell]]]:
    """Every table of a section as rows of cells."""
    return [_rows(f"<table>{inner}</table>")
            for inner in re.findall(r"<table>(.*?)</table>", section_html, re.S)]


def _headings(section_html: str) -> list[str]:
    """The small headings (h3) of a section as plain text."""
    return [unescape(h) for h in re.findall(r"<h3>(.*?)</h3>", section_html, re.S)]


def _after_heading(block_html: str, heading: str) -> str:
    """The part of a block under one small heading (h3), up to the next one."""
    for part in block_html.split("<h3>")[1:]:
        title, _, body = part.partition("</h3>")
        if unescape(title) == heading:
            return body
    raise AssertionError(heading)


def _div(page: str, div_id: str) -> str:
    """The div with this id, up to the end tag that closes it."""
    start = page.index(f'<div id="{div_id}"')
    depth = 0
    for mark in re.finditer(r"<(/?)div\b", page[start:]):
        depth += -1 if mark.group(1) else 1
        if not depth:
            return page[start:start + mark.start()]
    raise AssertionError(f"{div_id} never closes")


def _visible_text(page: str) -> str:
    """The page's text outside scripts and styles."""
    text = re.sub(r"<(script|style)\b.*?</\1>", " ", page, flags=re.S)
    return unescape(re.sub(r"<[^>]+>", " ", text))


def _script_config(page: str) -> dict:
    """The panels the page's script was given."""
    script = re.search(r'<script id="model-page-script">(.*?)</script>', page, re.S).group(1)
    return json.loads(re.search(r"var cfg = (\{.*?\});\n", script, re.S).group(1))


def _figure(page: str, chart_id: str) -> tuple[list, dict]:
    """A Plotly figure's traces and layout, read from the page's own script."""
    call = re.search(r'Plotly\.newPlot\(\s*"' + re.escape(chart_id) + r'"\s*,', page)
    decoder = json.JSONDecoder()
    at = call.end()
    parts = []
    for _ in range(2):
        while page[at] in " ,\n\t":
            at += 1
        value, at = decoder.raw_decode(page, at)
        parts.append(value)
    return parts[0], parts[1]


def _plot_config(page: str, chart_id: str) -> dict:
    """The settings a figure was drawn with (Plotly's config argument), read from the page."""
    call = re.search(r'Plotly\.newPlot\(\s*"' + re.escape(chart_id) + r'"\s*,', page)
    decoder = json.JSONDecoder()
    at = call.end()
    for _ in range(3):
        while page[at] in " ,\n\t":
            at += 1
        value, at = decoder.raw_decode(page, at)
    return value


# ─── Expected figures ─────────────────────────────────────────────────────────

def _two(value): return f"{value:.2f}"
def _three(value): return f"{value:.3f}"
def _pct(value): return f"{value * 100:.1f}%"


_FORECAST_WRITE = {"accuracy_ratio": _two, "precision": _pct, "recall": _pct, "f1": _pct, "f0_5": _pct,
                   "brier_score": _three, "log_loss": _three, "share_paid": _pct}


def _expected_money(kpis: dict) -> list[str]:
    """The seven money cells of one column, from dashboard._point_kpis' figures."""
    trades = kpis["trades"]

    def signed(value):
        percent = round(value * 100, 1)
        return "0.0%" if percent == 0 else f"{percent:+.1f}%"

    def ratio(value):
        return model_page.NOT_AVAILABLE if not trades else _two(value)

    return [f"{trades:,}",
            _pct(kpis["win_rate"]) if trades else "n/a",
            signed(kpis["total_return"]),
            f"${round(kpis['final_balance']):,}",
            _pct(kpis["max_drawdown"]) if trades else "n/a",
            ratio(kpis["sharpe"]), ratio(kpis["sortino"])]


# ─── Pages built once for the module ──────────────────────────────────────────

def _build(path: Path, results, *, rates=None) -> str:
    """Build a page at `path` and read it back."""
    assert model_page.build_model_page(results, risk_free_rates=rates, out_path=path) == path
    return path.read_text(encoding="utf-8")


@pytest.fixture(scope="module", autouse=True)
def _trained_as_config_says():
    """
    Turn the price start, calibrating on every event and reshaped inputs off, as the
    made-up results were trained, whatever config.py ships.
    """
    with pytest.MonkeyPatch.context() as patcher:
        patcher.setattr(config, "MODEL_PRICE_START", False)
        patcher.setattr(config, "MODEL_CALIBRATION", "newest_events")
        patcher.setattr(config, "MODEL_RESHAPED_INPUTS", False)
        yield


@pytest.fixture(scope="module")
def pages(tmp_path_factory):
    """Every distinct page the content tests read, built once."""
    folder = tmp_path_factory.mktemp("model_pages")
    return {
        "band": _build(folder / "band.html", fx.model_results(saved="band")),
        "band_rates": _build(folder / "band_rates.html", fx.model_results(saved="band"),
                             rates=RATES),
        "category_k": _build(folder / "category_k.html", fx.model_results(saved="category_k")),
        "model": _build(folder / "model.html", fx.model_results(saved="model")),
        "my_rules": _build(folder / "my_rules.html", fx.model_results(saved="my_rules")),
        "none": _build(folder / "none.html", fx.model_results(saved=None)),
        "two": _build(folder / "two.html",
                      fx.model_results(saved="band", trained=("logit", "random_forest"))),
        "missing_saved_kind": _build(
            folder / "missing.html",
            fx.model_results(saved="model", trained=("logit", "random_forest"))),
        "empty": _build(folder / "empty.html", fx.model_results(saved="band", trained=())),
        "five": _build(folder / "five.html", fx.model_results(
            saved="band", trained=(*config.MODEL_KINDS, config.MODEL_AVERAGE_KIND))),
        "nine": _build(folder / "nine.html",
                       fx.model_results(saved="band", trained=config.MODEL_FILE_KINDS)),
    }


# The columns a single-contract model reads in the page below, in place of the
# pair columns the fixture lists for it: (column, weight, effect, combined effect)
_OWN_EFFECTS = (("own_price_odds", 0.4, 0.05, 0.06), ("own_no_bid", 0.2, -0.02, -0.03),
                ("own_price_move_1w", 0.1, 0.01, 0.02), ("own_width", 0.05, None, None),
                ("own_volatility_1h", 0.02, 0.001, 0.002))


def _own_inputs(results):
    """The fixture's results with each single-contract model reading columns of its own."""
    dots = ((1.0, 0.1), (0.5, -0.1))
    table = tuple((name, dots) for name, *_ in _OWN_EFFECTS)
    for kind in config.MODEL_CONTRACT_KINDS:
        results.input_effects[kind] = _OWN_EFFECTS
        results.importance[kind] = tuple((name, weight) for name, weight, *_ in _OWN_EFFECTS)
        results.shap[kind] = table
        results.conditional_shap[kind] = tuple(reversed(table))
    return results


@pytest.fixture(scope="module")
def singles(tmp_path_factory):
    """The results with every kind of model, and their page."""
    results = _own_inputs(fx.model_results(saved="band", trained=config.MODEL_FILE_KINDS))
    assert not backtester.model_results_problems(results)
    return results, _build(tmp_path_factory.mktemp("singles") / "singles.html", results)


@pytest.fixture(params=["pair models", "every model"])
def drawn(request, pages, singles):
    """Two results, each with its page: the four pair models', then every kind of model's."""
    return singles if request.param == "every model" else (fx.model_results(saved="band"),
                                                           pages["band"])


# ─── What the page says ───────────────────────────────────────────────────────

class TestPage:
    def test_it_is_a_whole_page_with_the_title_and_the_facts_line(self, pages):
        page = pages["band"]
        assert page.startswith("<!DOCTYPE html>") and page.rstrip().endswith("</html>")
        assert "<title>Models</title>" in page and "<h1>Models</h1>" in page
        facts = re.search(r'<p class="note" id="facts">(.*?)</p>', page).group(1)
        assert unescape(facts) == ("Data through Dec 17, 2026 · trained Dec 17, 2026 15:20 UTC"
                                   " · first tested month Sep 2026")

    def test_it_has_a_terms_link_and_the_models_terms_section(self, pages):
        page = pages["band"]
        assert glossary.terms_link_html(glossary.PAGE_MODELS) in page
        assert glossary.terms_section_html(glossary.PAGE_MODELS) in page
        assert page.index(f'id="{glossary.TERMS_ANCHOR}"') > page.index('id="sec-compare"')

    def test_it_builds_the_sections_it_lists_in_order_with_their_headings(self, pages):
        ids = re.findall(r'<section id="sec-([a-z]+)"><h2>(.*?)</h2>', pages["band"])
        assert ids == [(s.sec_id, s.heading) for s in model_page._SECTIONS]
        assert ids[0] == ("compare", "Models and your saved settings")

    def test_the_menus_and_their_options(self, pages):
        page = pages["band"]
        from_select = re.search(r'<select id="sel-from" autocomplete="off">(.*?)</select>', page)
        options = re.findall(r'<option value="([^"]+)"( selected)?>(.*?)</option>',
                             from_select.group(1))
        assert [(v, bool(s), unescape(label)) for v, s, label in options] == [
            ("2026-09-01", True, "Sep 2026 (all tested months)"),
            ("2026-10-01", False, "Oct 2026"), ("2026-11-01", False, "Nov 2026"),
            ("2026-12-01", False, "Dec 2026")]
        rows_select = re.search(r'<select id="sel-rows" autocomplete="off">(.*?)</select>', page)
        assert re.findall(r'<option value="([^"]+)"( selected)?>(.*?)</option>',
                          rows_select.group(1)) == [("all", " selected", "All hours"),
                                                    ("monday", "", "Mondays 9am"),
                                                    ("my_rules", "", "My rules")]
        # Each menu has a visible label tied to it
        assert '<label for="sel-from">From</label>' in page
        assert '<label for="sel-rows">Rows</label>' in page
        assert page.count("(all tested months)") == 1

    def test_only_the_default_view_and_charts_are_shown(self, pages):
        blocks = _blocks(pages["band"])
        assert len(blocks) == 4 * 3 + 4 * 2
        shown = sorted(key for key, block in blocks.items() if not block.hidden)
        assert shown == [("charts", "2026-09-01", None), ("view", "2026-09-01", "all")]
        for month in fx.MONTHS:
            for row_set in ROW_SETS:
                assert ("view", month.isoformat(), row_set) in blocks

    @pytest.mark.parametrize("name", ["model", "none"])
    def test_with_no_rules_to_keep_there_is_no_my_rules_choice(self, pages, name):
        page = pages[name]
        rows_select = re.search(r'<select id="sel-rows" autocomplete="off">(.*?)</select>', page)
        assert re.findall(r'value="([^"]+)"', rows_select.group(1)) == ["all", "monday"]
        assert len(_blocks(page)) == 4 * 2 + 4
        assert "My rules counts only" not in page

    @pytest.mark.parametrize("band, close, dropped, words", [
        ((0.2, 0.8), 7, False, "Spread band 0.2-0.8, Skip if closing within 7 days"),
        ((0.0, 1.0), None, True, "Spread band none, Skip if closing within off")])
    def test_the_help_names_the_rules_my_rules_counts_by(self, band, close, dropped, words):
        results = fx.model_results(saved="band")
        results.rules_replays = dataclasses.replace(
            results.rules_replays, spread_band=band, buy_min_days_to_close=close,
            tier_floors_dropped=dropped)
        ctx = model_page._Build(results=results, risk_free=None, go=None, starts=list(fx.MONTHS))
        help_text = _notes(model_page._menus_html(ctx))[-1]
        assert help_text.endswith(
            " My rules counts only the All hours rows at which your saved rules allow the pair: "
            f"{words}. Categories and tags you exclude are left out."
            " The money rows and charts then show each model buying only what those rules allow."
            + (" Your Tier floors are left out: a model trades without them." if dropped else ""))

    def test_the_my_rules_view_shows_its_own_scores_and_the_money_under_the_rules(self, pages):
        results = fx.model_results(saved="band")
        blocks = _blocks(pages["band"])
        forecast = len(FORECAST_LABELS) + 1
        for month in fx.MONTHS:
            every, mine = (_rows(blocks[("view", month.isoformat(), row_set)].html)
                           for row_set in ("all", "my_rules"))
            view = results.views[(month, "my_rules")]
            assert [c.text for c in mine[1]] != [c.text for c in every[1]]
            assert mine[1][1].text.startswith(
                f"{view.metrics['accuracy_ratio']['Logit'][0]:.2f}")
            # A model's money is its replay under the rules; the saved settings'
            # column already follows them, so it is the same in both views
            replays = results.rules_replays.replays[month]
            points = [replays.get(column, view.replays[column]) for column in view.columns]
            figures = [dashboard._point_kpis(point, risk_free=None) for point in points]
            assert [c.text for c in mine[forecast][1:]] == [
                f"{len(point.trades):,}" for point in points]
            assert [c.text for c in mine[forecast + 3][1:]] == [
                f"${kpis['final_balance']:,.0f}" for kpis in figures]
            assert mine[forecast][-1].text == every[forecast][-1].text
            # The table under your own rules would repeat these rows, so this view has none
            assert len(_tables(blocks[("view", month.isoformat(), "my_rules")].html)) == 1
            for row_set in ("all", "monday"):
                assert len(_tables(blocks[("view", month.isoformat(), row_set)].html)) == 2
            here = "Here each model buys only the pairs your saved rules allow."
            for row_set in ROW_SETS:
                notes = " ".join(_notes(blocks[("view", month.isoformat(), row_set)].html))
                assert (here in notes) is (row_set == "my_rules")
                assert "do not change with Rows" not in notes

    def test_the_my_rules_charts_draw_the_replays_under_the_rules(self, pages):
        blocks = _blocks(pages["band"])
        for month in fx.MONTHS:
            iso = month.isoformat()
            every = blocks[("charts", iso, None)].html
            mine = blocks[("charts", iso, "my_rules")].html
            assert f"chart-account-{iso}-my_rules" in mine
            assert f"chart-profit-{iso}-my_rules" in mine
            assert every.replace(iso, "") != mine.replace(f"{iso}-my_rules", "")
        # With no rules to keep there is one pair of charts a month, as before
        assert not any(kind == "charts" and rows for kind, _iso, rows in _blocks(pages["none"]))

    def test_the_my_rules_lines_are_the_rules_replays_values(self):
        results = fx.model_results(saved="band", trained=config.MODEL_FILE_KINDS)
        ctx = model_page._Build(results=results, risk_free=None, go=None, starts=list(fx.MONTHS))
        month = fx.MONTHS[0]
        view = results.views[(month, "my_rules")]
        lines = {column: values for column, _dates, values
                 in model_page._equity_lines(model_page._money_points(ctx, view, month))}
        assert list(lines) == list(view.columns)
        for column, values in lines.items():
            point = results.rules_replays.replays[month].get(column, view.replays[column])
            assert values == [float(v) for v in point.equity_df["portfolio_value"]]

    def test_the_metrics_table_rows_and_their_order(self, pages):
        assert [r.key for r in model_page._FORECAST_ROWS] == list(config.MODEL_METRICS)
        for name in ("band", "model", "none", "two", "category_k"):
            for block in _blocks(pages[name]).values():
                if block.kind != "view":
                    continue
                rows = _rows(block.html)
                assert [row[0].text for row in rows[1:]] == ALL_LABELS
                assert all(row[0].tag == "th" and row[0].title for row in rows[1:])
                assert rows[0][0].text == "Metric"

    def test_a_line_separates_the_forecast_rows_from_the_money_rows(self, pages):
        block = _blocks(pages["band"])[("view", "2026-09-01", "all")]
        starts = re.findall(r'<tr class="money-start"><th scope="row"[^>]*>(.*?)</th>',
                            block.html)
        assert starts == ["Trades"]

    @pytest.mark.parametrize("saved, columns", [
        ("band", ["Logit", "Random forest", "XGBoost", "Neural network", fx.BAND_NAME]),
        ("category_k", ["Logit", "Random forest", "XGBoost", "Neural network",
                        fx.CATEGORY_K_NAME]),
        ("none", ["Logit", "Random forest", "XGBoost", "Neural network"]),
        ("two", ["Logit", "Random forest", fx.BAND_NAME]),
    ])
    def test_the_columns(self, pages, saved, columns):
        for block in _blocks(pages[saved]).values():
            if block.kind == "view":
                header = _rows(block.html)[0]
                assert [cell.parts[0] for cell in header[1:]] == columns
                assert all(cell.css == "num" for cell in header[1:])

    def test_the_saved_settings_header_says_when_they_were_read(self, pages):
        header = _rows(_blocks(pages["band"])[("view", "2026-09-01", "all")].html)[0]
        assert header[-1].parts == (fx.BAND_NAME, "Your saved settings, read Dec 17")
        assert all(len(cell.parts) == 1 for cell in header[1:-1])

    def test_a_saved_model_s_column_is_marked_and_no_column_is_added(self, pages):
        header = _rows(_blocks(pages["model"])[("view", "2026-09-01", "all")].html)[0]
        names = [cell.parts[0] for cell in header[1:]]
        assert names == ["Logit", "Random forest", "XGBoost (saved)", "Neural network"]
        assert header[3].parts == ("XGBoost (saved)", "Your saved settings trade this model")
        assert all(len(cell.parts) == 1 for i, cell in enumerate(header[1:]) if i != 2)

    @pytest.mark.parametrize("month", fx.MONTHS)
    def test_forecast_cells_agree_with_the_fixture_in_every_view(self, drawn, month):
        results, page = drawn
        for row_set in ROW_SETS:
            view = results.views[(month, row_set)]
            block = _blocks(page)[("view", month.isoformat(), row_set)]
            rows = _rows(block.html)
            for row, key in zip(rows[1:len(FORECAST_LABELS) + 1], config.MODEL_METRICS, strict=True):
                for cell, column in zip(row[1:], view.columns, strict=True):
                    value, low, high = view.metrics[key][column]
                    if value is None:
                        assert cell.text == "n/a", (month, row_set, key, column)
                        continue
                    write = _FORECAST_WRITE[key]
                    assert cell.text == write(value), (month, row_set, key, column)
                    if low is None or high is None:
                        assert cell.title == "No 90% range: too few events"
                    else:
                        assert cell.title == (f"90% range: {write(low)} to {write(high)}, "
                                              "from resampling whole events")

    def test_a_forecast_that_never_said_buy_is_told_apart_from_too_few_rows(self, pages):
        results = fx.model_results(saved="band")
        december = results.views[(fx.MONTHS[3], "all")]
        assert december.metrics["precision"]["Neural network"][0] is None
        rows = _rows(_blocks(pages["band"])[("view", "2026-12-01", "all")].html)
        assert rows[2][0].text == "Precision"
        # Precision: the Neural network's cell has no value though rows were counted
        assert rows[2][4].text == "n/a"
        assert rows[2][4].title == "n/a: the forecast never said buy in these hours"
        # With no rows at all every forecast cell says so
        monday = _rows(_blocks(pages["band"])[("view", "2026-12-01", "monday")].html)
        assert all(cell.text == "n/a" and cell.title == "n/a: not enough rows"
                   for row in monday[1:len(FORECAST_LABELS) + 1] for cell in row[1:])

    @pytest.mark.parametrize("name, rates, trained", [
        ("band", None, config.MODEL_KINDS), ("band_rates", RATES, config.MODEL_KINDS),
        ("nine", None, config.MODEL_FILE_KINDS)])
    @pytest.mark.parametrize("month", fx.MONTHS)
    def test_money_cells_agree_with_the_backtest_page_s_figures(self, pages, name, rates, trained,
                                                                month):
        results = fx.model_results(saved="band", trained=trained)
        for row_set in ROW_SETS:
            view = results.views[(month, row_set)]
            rows = _rows(_blocks(pages[name])[("view", month.isoformat(), row_set)].html)
            mine = (results.rules_replays.replays[month] if row_set == "my_rules" else {})
            for index, column in enumerate(view.columns, start=1):
                point = mine.get(column, view.replays[column])
                kpis = dashboard._point_kpis(point, risk_free=rates)
                got = [row[index].text for row in rows[-len(MONEY_LABELS):]]
                assert got == _expected_money(kpis), (month, row_set, column)

    def test_the_t_bill_line_follows_the_rates(self, pages, tmp_path):
        net = "net of the 8-week Treasury bill yield"
        none = "not net of any Treasury bill yield: no rates were available"
        assert any(net in n for n in _notes(pages["band_rates"]))
        assert any(none in n for n in _notes(pages["band"]))
        # Rates that hold no auction count as no rates
        page = _build(tmp_path / "no_rates.html", fx.model_results(saved=None), rates=NO_RATES)
        assert any(none in n for n in _notes(page))

    def test_money_cells_that_mean_nothing_without_a_trade_say_n_a(self, tmp_path, monkeypatch):
        flat = {"trades": 0, "win_rate": None, "mean_per_trade": None, "median_per_trade": None,
                "total_return": 0.0, "final_balance": 1000.0, "max_drawdown": 0.0,
                "sharpe": 0.0, "sortino": 0.0}
        monkeypatch.setattr(dashboard, "_point_kpis", lambda point, *, risk_free=None: dict(flat))
        page = _build(tmp_path / "flat.html", fx.model_results(saved="band"))
        rows = _rows(_blocks(page)[("view", "2026-09-01", "all")].html)
        got = {row[0].text: {c.text for c in row[1:]} for row in rows[len(FORECAST_LABELS) + 1:]}
        assert got == {"Trades": {"0"}, "Win rate": {"n/a"}, "Return": {"0.0%"},
                       "End value": {"$1,000"}, "Max drawdown": {"n/a"},
                       "Sharpe ratio": {"n/a"}, "Sortino ratio": {"n/a"}}

    def test_a_money_figure_that_is_not_a_number_says_n_a(self, tmp_path, monkeypatch):
        odd = {"trades": 3, "win_rate": float("nan"), "mean_per_trade": 0.0,
               "median_per_trade": 0.0, "total_return": float("inf"), "final_balance": None,
               "max_drawdown": -0.0, "sharpe": float("-inf"), "sortino": -0.001}
        monkeypatch.setattr(dashboard, "_point_kpis", lambda point, *, risk_free=None: dict(odd))
        page = _build(tmp_path / "odd.html", fx.model_results(saved="band"))
        rows = _rows(_blocks(page)[("view", "2026-09-01", "all")].html)
        got = {row[0].text: {c.text for c in row[1:]} for row in rows[len(FORECAST_LABELS) + 1:]}
        assert got == {"Trades": {"3"}, "Win rate": {"n/a"}, "Return": {"n/a"},
                       "End value": {"n/a"}, "Max drawdown": {"0.0%"},
                       "Sharpe ratio": {"n/a"}, "Sortino ratio": {"0.00"}}

    def test_the_counted_line_for_every_view(self, pages):
        results = fx.model_results(saved="band")
        for month in fx.MONTHS:
            for row_set in ROW_SETS:
                view = results.views[(month, row_set)]
                notes = _notes(_blocks(pages["band"])[("view", month.isoformat(),
                                                       row_set)].html)
                counted = [n for n in notes if n.startswith(("Counted:", "No rows counted"))]
                assert len(counted) == 1
                if view.rows == 0:
                    assert counted[0] == ("No rows counted in this view, so every forecast "
                                          "figure is n/a.")
                else:
                    assert counted[0].startswith(
                        f"Counted: {view.rows:,} rows from {view.events:,} events. ")
                    assert "settle together" in counted[0]

    def test_a_count_of_one_is_not_written_as_a_plural(self, tmp_path):
        results = fx.model_results(saved="band")
        for row_set in ROW_SETS:
            view = results.views[(fx.MONTHS[0], row_set)]
            view.rows, view.events = 1, 1
        page = _build(tmp_path / "one.html", results)
        notes = _notes(_blocks(page)[("view", "2026-09-01", "all")].html)
        assert any(n.startswith("Counted: 1 row from 1 event. ") for n in notes)

    @pytest.mark.parametrize("choice, words", [
        (config.RANK_BY_EXPECTED, "highest expected return"),
        (config.RANK_BY_WIN_PROFIT, "highest profit if it wins")])
    def test_the_settings_say_what_pairs_were_ranked_by(self, choice, words):
        results = fx.model_results(saved="band")
        plain = model_page._settings_note(results)
        assert "ranked by" not in plain
        results.rank_by = choice
        assert model_page._settings_note(results) == plain.replace(
            " First tested month", f" Pairs ranked by: {words}, per 30 days. First tested month")

    def test_the_settings_under_the_table(self, pages):
        def settings(page):
            notes = _notes(_blocks(page)[("view", "2026-09-01", "all")].html)
            return next(n for n in notes if n.startswith("Every column ran with"))

        assert settings(pages["band"]) == (
            "Every column ran with these settings. Size cap: 10% of the portfolio value per "
            "trade. Rebalancing: on, after a price move of at least 5 cents, until 7 days "
            "before maturity, wait 3 days after a trade. Excluded: categories Sports. "
            "Settings from: your saved live settings. First tested month: Sep 2026.")
        run_own = settings(pages["none"])
        assert "Rebalancing: off." in run_own and "Nothing excluded." in run_own
        assert ("Settings from: this backtest run's own choices (no saved live settings were "
                "used).") in run_own

    @pytest.mark.parametrize("changes, expected", [
        ({"size_cap": 1.0}, "No size cap."),
        ({"rebalance": True, "min_price_move": None,
          "rebalance_min_days_to_maturity": None, "rebalance_wait_days": 0},
         "Rebalancing: on, after any price move, until maturity, no wait."),
        ({"rebalance": True, "min_price_move": 0.01, "rebalance_min_days_to_maturity": 1,
          "rebalance_wait_days": 1},
         "Rebalancing: on, after a price move of at least 1 cent, until 1 day before "
         "maturity, wait 1 day after a trade."),
        ({"exclude_tags": ("Soccer",)}, "Excluded: categories Sports; tags Soccer."),
    ])
    def test_each_kept_setting_is_worded(self, tmp_path, changes, expected):
        results = fx.model_results(saved="band")
        results.kept_settings.update(changes)
        # What the Backtest tab's model replays held is the kept settings' own
        kept = results.kept_settings
        results.held_rebalance = (kept["min_price_move"], kept["rebalance_wait_days"])
        assert not backtester.model_results_problems(results)
        page = _build(tmp_path / "s.html", results)
        notes = _notes(_blocks(page)[("view", "2026-09-01", "all")].html)
        assert any(expected in n for n in notes), expected

    def test_what_the_saved_settings_are_in_each_of_the_four_cases(self, pages):
        def saved_note(page):
            notes = _notes(_blocks(page)[("view", "2026-09-01", "all")].html)
            matches = [n for n in notes if "saved" in n.lower() and "Every column" not in n
                       and "Sharpe" not in n and "forecast rows" not in n
                       and "There is no table" not in n and "Each model again" not in n]
            assert len(matches) == 1, matches
            return matches[0]

        assert saved_note(pages["band"]).startswith(
            "The last column is your saved settings as they were on Dec 17 (not as they are now)")
        assert saved_note(pages["category_k"]).startswith("The last column is your saved")
        model = saved_note(pages["model"])
        assert model.startswith("XGBoost is your saved model.")
        assert "walk-forward model" in model and "not the saved model file" in model
        mine = saved_note(pages["my_rules"])
        assert mine.startswith("Your saved settings trade the XGBoost model on only the pairs "
                               "your own rules allow, so the XGBoost column in the table "
                               "“Each model under your own rules” stands for them")
        assert "not the saved model file" in mine
        assert saved_note(pages["missing_saved_kind"]) == (
            "Your saved settings trade the XGBoost model, which has no results here. "
            "Reason: The XGBoost model was not trained: its library could not be loaded.")
        assert saved_note(pages["none"]) == (
            "No live settings are saved, so there is no saved-settings column. Save them on "
            "the Trading tab, and the next full backtest adds a column for them.")

    def test_the_how_counted_note_describes_the_saved_column_only_when_there_is_one(self, pages):
        def how(page):
            notes = _notes(_blocks(page)[("view", "2026-09-01", "all")].html)
            return next(n for n in notes if n.startswith("The forecast rows count"))

        for name in ("band", "category_k"):
            text = how(pages[name])
            assert ("The saved settings' column is scored on the chance those settings "
                    "forecast (1 minus k times the pair's mid spread, the gap between the two "
                    "contracts' middle prices; with per-category k, the k of the pair's "
                    "category and spread band, or of its spread band alone when its series "
                    "has no category), not on a trained model.") in text, name
        for name in ("model", "none", "missing_saved_kind"):
            assert "saved settings" not in how(pages[name]), name
        # It says the training rule once, by pointing to the notes, not by restating it
        assert "walk-forward testing, explained under How to read this page" in how(pages["band"])
        assert "settled before" not in how(pages["band"])

    def test_a_saved_model_that_was_not_trained_marks_no_column(self, pages):
        header = _rows(_blocks(pages["missing_saved_kind"])[("view", "2026-09-01", "all")].html)[0]
        assert [c.parts for c in header[1:]] == [("Logit",), ("Random forest",)]

    @pytest.mark.parametrize("month", fx.MONTHS)
    def test_the_table_under_your_rules_is_each_model_under_them(self, pages, singles, month):
        # The same money rows, worked out from the replays on those pairs alone
        for results, page in ((fx.model_results(saved="band"), pages["band"]),
                              (fx.model_results(saved="my_rules"), pages["my_rules"]), singles):
            replays = results.rules_replays.replays[month]
            for row_set in ("all", "monday"):
                block = _blocks(page)[("view", month.isoformat(), row_set)].html
                second = _tables(_after_heading(block, model_page.RULES_HEAD))[0]
                assert [cell.parts[0].removesuffix(" (saved)") for cell in second[0]] == [
                    "Metric", *replays]
                assert [row[0].text for row in second[1:]] == [
                    row.label for row in model_page._MONEY_ROWS]
                figures = [dashboard._point_kpis(point, risk_free=None)
                           for point in replays.values()]
                assert [cell.text for cell in second[1][1:]] == [
                    f"{len(point.trades):,}" for point in replays.values()]
                assert [cell.text for cell in second[4][1:]] == [
                    f"${kpis['final_balance']:,.0f}" for kpis in figures]
        assert "Spread band 0.2-0.8, Skip if closing within 7 days" in block
        assert "Your Tier floors are left out" not in block

    def test_a_model_saved_with_my_rules_is_marked_in_the_second_table_alone(self, pages):
        first, second = _tables(_blocks(pages["my_rules"])[("view", "2026-09-01", "all")].html)
        assert [cell.parts for cell in first[0][1:]] == [
            ("Logit",), ("Random forest",), ("XGBoost",), ("Neural network",)]
        assert [cell.parts for cell in second[0][1:]] == [
            ("Logit",), ("Random forest",),
            ("XGBoost (saved)", "Your saved settings trade this model"), ("Neural network",)]
        # With the settings' own column on the page, no model's is marked
        _first, second = _tables(_blocks(pages["band"])[("view", "2026-09-01", "all")].html)
        assert not any("(saved)" in cell.text for cell in second[0])

    def test_a_model_saved_with_my_rules_is_marked_in_the_my_rules_view(self, pages):
        block = _blocks(pages["my_rules"])[("view", "2026-09-01", "my_rules")].html
        assert [cell.parts for cell in _rows(block)[0][1:]][2] == (
            "XGBoost (saved)", "Your saved settings trade this model")
        notes = " ".join(_notes(block))
        assert "this table's XGBoost column stands for them" in notes
        # Its own table holds those replays, so it points at no other
        assert "Each model under your own rules" not in notes

    def test_dropped_tier_floors_are_said(self, tmp_path):
        results = fx.model_results(saved="band")
        results.rules_replays = dataclasses.replace(results.rules_replays,
                                                    tier_floors_dropped=True)
        page = _build(tmp_path / "x.html", results)
        assert "Your Tier floors are left out: a model trades without them." in _blocks(page)[
            ("view", "2026-09-01", "all")].html

    @pytest.mark.parametrize("name", ["model", "none"])
    def test_with_no_rules_to_keep_the_page_says_why_there_is_no_second_table(self, pages, name):
        block = _blocks(pages[name])[("view", "2026-09-01", "all")].html
        assert len(_tables(block)) == 1
        why = fx.model_results(saved="model" if name == "model" else None).rules_replays
        assert _notes(block)[-1] == (
            "There is no table of the models under your own rules, and no My rules choice under "
            f"Rows: {why}.")

    def test_the_saved_read_day_names_its_year_when_it_is_not_the_data_s(self, tmp_path):
        results = fx.model_results(saved="band")
        results.saved_read_on = date(2025, 12, 30)
        page = _build(tmp_path / "year.html", results)
        header = _rows(_blocks(page)[("view", "2026-09-01", "all")].html)[0]
        assert header[-1].parts[1] == "Your saved settings, read Dec 30, 2025"

    def test_the_lines_under_each_month_s_charts(self, pages):
        results = fx.model_results(saved="band")
        days = config.MODEL_LABEL_SETTLE_DAYS
        for month in fx.MONTHS:
            view = results.views[(month, "all")]
            notes = _notes(_blocks(pages["band"])[("charts", month.isoformat(), None)].html)
            first = f"{model_page._MONTH_NAMES[month.month - 1]} {month.day}"
            assert notes[0] == (
                f"From {first}, the {days}-day settlement rule set aside "
                f"{view.set_aside_pairs:,} pairs: their later deadline plus {days} days falls "
                "after the last day of data (Dec 17), so they have not all settled.")
            assert notes[1] == (f"Your saved settings would have made "
                                f"{view.saved_trades_set_aside} trades in them.")
            assert notes[2] == ("Every line starts with nothing held on the first day of the "
                                "month, from the same starting value.")
            assert notes[3] == (
                "The last days before Dec 17 can show no new trades in a model's column, "
                "whatever the model would have forecast: a trade needs a forecast, and the "
                "forecasts end at the last hour the pair database holds a row for (it holds "
                "only pairs that have settled, and a pair's rows stop before its markets "
                "close).")
            assert len(notes) == 4

    def test_a_model_run_has_no_saved_trade_count_and_says_why(self, pages):
        notes = _notes(_blocks(pages["model"])[("charts", "2026-09-01", None)].html)
        assert notes[1] == ("The models are tested only on the pairs the rule keeps, so there "
                            "is no saved-settings count.")
        assert not any("would have made" in n for n in notes)
        # With nothing saved there is nothing to say about a saved count at all
        notes = _notes(_blocks(pages["none"])[("charts", "2026-09-01", None)].html)
        assert len(notes) == 3 and "would have made" not in " ".join(notes)

    @pytest.mark.parametrize("pairs, trades, first, second", [
        (0, 0, "From Sep 1, the {days}-day settlement rule set aside no pairs.",
         "Your saved settings would have made 0 trades in them."),
        (1, 1, "From Sep 1, the {days}-day settlement rule set aside 1 pair: its later "
               "deadline plus {days} days falls after the last day of data (Dec 17), so it "
               "has not settled for certain.",
         "Your saved settings would have made 1 trade in them.")])
    def test_the_set_aside_lines_for_zero_and_one(self, tmp_path, pairs, trades, first, second):
        results = fx.model_results(saved="band")
        for row_set in ROW_SETS:
            view = results.views[(fx.MONTHS[0], row_set)]
            view.set_aside_pairs, view.saved_trades_set_aside = pairs, trades
        page = _build(tmp_path / "aside.html", results)
        notes = _notes(_blocks(page)[("charts", "2026-09-01", None)].html)
        # The days in the lines are config's, not a figure typed in the page
        days = config.MODEL_LABEL_SETTLE_DAYS
        assert notes[:2] == [first.format(days=days), second]

    def test_a_page_with_no_trained_model_says_so_and_lists_each_reason(self, pages):
        page = pages["empty"]
        text = _visible_text(page)
        assert "No month was tested, so there are no results to compare." in text
        # The reasons are listed once, by the last section (the first one only says
        # that no month was tested)
        assert page.count("<table>") == 1
        assert "<table>" not in _section(page, "compare")
        rows = _rows(_section(page, "notes"))
        assert [row[0].text for row in rows] == ["Model", "Logit", "Random forest", "XGBoost",
                                                 "Neural network"]
        assert all(row[1].text.endswith("its library could not be loaded.")
                   for row in rows[1:])
        assert re.findall(r'<section id="sec-([a-z]+)">', page) == ["compare", "tests", "notes"]
        # No menus, no charts, no script and no chart library
        assert "sel-from" not in page and "model-page-script" not in page
        assert "Plotly.newPlot" not in page and config.LIVE_DASHBOARD_PLOTLY_URL not in page
        assert glossary.terms_section_html(glossary.PAGE_MODELS) in page
        # The facts line holds only what exists
        facts = re.search(r'<p class="note" id="facts">(.*?)</p>', page).group(1)
        assert unescape(facts) == "Data through Dec 17, 2026 · trained Dec 17, 2026 15:20 UTC"

    def test_every_model_term_is_used_on_the_page(self, pages):
        # The page with every kind of model, the single-contract ones and their picks
        page = pages["nine"]
        body = _visible_text(page[:page.index(f'id="{glossary.TERMS_ANCHOR}"')]).lower()
        used_as = {"Total return": "return", "Brier score (models)": "brier score",
                   "Log loss (models)": "log loss", "Share paid (models)": "share paid",
                   "Rebalance": "rebalancing:", "Event": "events",
                   "Saved settings": "saved settings", "Size cap": "size cap:",
                   "Walk-forward testing": "walk-forward testing",
                   f"{config.MODEL_LABEL_SETTLE_DAYS}-day settlement rule":
                       f"{config.MODEL_LABEL_SETTLE_DAYS}-day settlement rule",
                   "90% range": "90% range", "Break-even": "break-even",
                   "Calibration curve (reliability chart)": "calibration curve",
                   "Weight (input column)": "weight",
                   "Avg. effect (average marginal effect)": "avg. effect",
                   "Combined avg. effect (combined average marginal effect)":
                       "combined avg. effect",
                   "SHAP value (push)": "average push"}
        for name, _, _ in glossary.terms_for(glossary.PAGE_MODELS):
            assert used_as.get(name, name).lower() in body, name


# ─── Charts ───────────────────────────────────────────────────────────────────

class TestCharts:
    _COLORS = {"Logit": "#0072B2", "Random forest": "#E69F00", "XGBoost": "#009E73",
               "Neural network": "#CC79A7"}

    def test_the_two_charts_sit_side_by_side_and_stack_on_a_narrow_page(self, pages):
        page = pages["band"]
        assert ".chart-grid { display: grid; grid-template-columns: 1fr 1fr;" in page
        assert ".chart-grid > div { min-width: 0; }" in page
        assert "@media (max-width: 899px) { .chart-grid { grid-template-columns: 1fr; } }" in page
        assert "[hidden] { display: none !important; }" in page
        # The grid is an inner element, never the one that is hidden
        assert page.count('<div class="chart-grid">') == 4 * 2
        block = _blocks(page)[("charts", "2026-09-01", None)]
        assert block.html.startswith('<div class="chart-grid">')

    def test_each_kind_of_model_keeps_its_colour_and_the_saved_settings_are_dashed(self, pages):
        traces, _ = _figure(pages["band"], "chart-account-2026-09-01")
        by_name = {t["name"]: t["line"] for t in traces}
        for name, color in self._COLORS.items():
            assert by_name[name]["color"] == color and by_name[name]["dash"] == "solid"
        assert by_name[fx.BAND_NAME]["color"] == "#4d4d4d"
        assert by_name[fx.BAND_NAME]["dash"] == "dash"
        # The same colours in the other chart and the other months
        traces, _ = _figure(pages["band"], "chart-profit-2026-12-01")
        assert {t["name"]: t["line"]["color"] for t in traces if t["name"] in self._COLORS} \
            == self._COLORS

    def test_a_saved_model_keeps_its_colour_and_is_marked_in_the_legend(self, pages):
        traces, _ = _figure(pages["model"], "chart-account-2026-09-01")
        by_name = {t["name"]: t["line"] for t in traces}
        assert list(by_name) == ["Logit", "Random forest", "XGBoost (saved)", "Neural network"]
        assert by_name["XGBoost (saved)"] == {"color": "#009E73", "dash": "solid", "width": 2}

    @pytest.mark.parametrize("chart", ["chart-account-2026-09-01", "chart-profit-2026-09-01",
                                       "chart-calibration"])
    def test_no_two_models_have_the_same_line(self, pages, chart):
        """A single-contract model has its pair model's colour; only its dots tell them apart."""
        traces, _ = _figure(pages["nine"], chart)
        lines = {trace["name"]: (trace["line"]["color"], trace["line"]["dash"]) for trace in traces}
        assert set(config.MODEL_NAMES.values()) < set(lines)
        assert len(set(lines.values())) == len(lines) == 10
        for kind, pair_kind in config.MODEL_CONTRACT_BASE.items():
            color, dash = lines[config.MODEL_NAMES[pair_kind]]
            assert dash == "solid" and lines[config.MODEL_NAMES[kind]] == (color, "dot")

    def test_the_account_chart_draws_the_replays_account_value_day_by_day(self, drawn):
        results, page = drawn
        for month in fx.MONTHS:
            view = results.views[(month, "all")]
            traces, layout = _figure(page, f"chart-account-{month.isoformat()}")
            for trace, column in zip(traces, view.columns, strict=True):
                curve = view.replays[column].equity_df
                assert len(trace["x"]) == len(trace["y"]) == len(curve)
                assert trace["x"] == [str(d)[:10] for d in curve["date"]]
                assert trace["y"] == pytest.approx([float(v) for v in curve["portfolio_value"]])
            assert layout["xaxis"]["type"] == "date"
            assert layout["height"] == 380 and layout["yaxis"]["tickprefix"] == "$"

    def test_the_profit_chart_starts_at_zero_and_ends_at_the_percent_gained(self, drawn):
        results, page = drawn
        for month in fx.MONTHS:
            view = results.views[(month, "all")]
            traces, layout = _figure(page, f"chart-profit-{month.isoformat()}")
            for trace, column in zip(traces, view.columns, strict=True):
                values = [float(v) for v in view.replays[column].equity_df["portfolio_value"]]
                assert len(trace["y"]) == len(values)
                assert trace["y"][0] == 0.0
                assert trace["y"][-1] == pytest.approx((values[-1] / values[0] - 1) * 100,
                                                       abs=1e-3)
            assert layout["yaxis"]["ticksuffix"] == "%"

    def test_hover_text_reads_the_line_s_name_from_plotly_not_the_template(self, pages):
        traces, _ = _figure(pages["band"], "chart-account-2026-09-01")
        for trace in traces:
            assert "%{fullData.name}" in trace["hovertemplate"]
            assert trace["name"] not in trace["hovertemplate"]
        assert "$,.0f" in traces[0]["hovertemplate"]
        profit, _ = _figure(pages["band"], "chart-profit-2026-09-01")
        assert "%{y:.1f}%" in profit[0]["hovertemplate"]

    def test_the_figures_hold_plain_lists_not_numpy_arrays(self, pages):
        for name in ("band", "model"):
            assert "bdata" not in pages[name]

    def test_the_legend_sits_under_an_account_chart_and_the_chart_fills_its_column(self, pages):
        page = pages["band"]
        _, layout = _figure(page, "chart-account-2026-09-01")
        assert layout["legend"]["orientation"] == "h"
        assert layout["legend"]["y"] < 0
        assert 'style="height:380px; width:100%;"' in page

    def test_a_chart_with_an_x_axis_title_has_its_legend_above_the_plot(self, pages):
        """
        Every chart with a legend: above the plot if its x axis has a title, else below it.

        With nine models the legend runs to several rows, while an axis title takes a
        fixed strip under the plot, so a legend below the plot would be drawn over it.
        """
        page = pages["nine"]
        titled, untitled = [], []
        for chart_id in re.findall(r'Plotly\.newPlot\(\s*"([^"]+)"', page):
            traces, layout = _figure(page, chart_id)
            # The chart of dots hides every trace from a legend, so it draws none
            if all(trace.get("showlegend") is False for trace in traces):
                continue
            legend = layout["legend"]
            if layout["xaxis"].get("title", {}).get("text"):
                titled.append(chart_id)
                assert legend["yanchor"] == "bottom" and legend["y"] > 1, chart_id
            else:
                untitled.append(chart_id)
                assert legend["y"] < 0, chart_id
        assert "chart-calibration" in titled and "chart-account-2026-09-01" in untitled

    def test_the_page_loads_the_pinned_chart_library_once_for_every_chart(self, pages):
        page = pages["band"]
        tag = (f'<script src="{config.LIVE_DASHBOARD_PLOTLY_URL}" '
               f'integrity="{config.LIVE_DASHBOARD_PLOTLY_SRI}" crossorigin="anonymous"></script>')
        assert page.count(tag) == 1
        assert page.index(tag) < page.index("Plotly.newPlot")
        # Sixteen in the menus' views (two for each month, twice with My rules),
        # the calibration chart and the one chart of dots, which holds every model's panel
        assert page.count('class="plotly-graph-div"') == 18

    def test_the_script_s_panels_match_the_markup(self, pages):
        for name in ("band", "model", "none", "two"):
            page = pages[name]
            cfg = _script_config(page)
            assert [panel["selects"] for panel in cfg["panels"]] == [
                ["sel-from", "sel-rows"], ["sel-shap"], ["sel-months"], ["sel-bands"]]
            # The SHAP menu shows the note that says what its choice means
            assert [(v["div"], v["key"], v["use"], v["charts"])
                    for v in cfg["panels"][1]["views"]] == [
                (f"shap-note-{name}", [name], [0], []) for name in model_page.SHAP_KINDS]
            # The By month and By mid spread menus each show one figure's table at a time
            for panel, name_of in zip(cfg["panels"][2:], ("months", "bands"), strict=True):
                assert [(v["div"], v["key"], v["use"], v["charts"]) for v in panel["views"]] == [
                    (f"{name_of}-{key}", [key], [0], []) for key in _figure_views(page, name_of)]
            panel = cfg["panels"][0]
            assert all(f'<select id="{sid}"' in page for sid in panel["selects"])
            blocks = _blocks(page)
            ids = {f"{b.kind}-{b.iso}" + (f"-{b.rows}" if b.rows else "") for b in blocks.values()}
            assert {v["div"] for v in panel["views"]} == ids
            for view in panel["views"]:
                assert all(0 <= i < len(panel["selects"]) for i in view["use"])
                assert len(view["key"]) == len(view["use"])
                # A table has no chart in it; a month's charts block holds its two
                iso = view["div"].removeprefix("charts-")
                assert view["charts"] == ([f"chart-account-{iso}", f"chart-profit-{iso}"]
                                          if view["div"].startswith("charts-") else [])
                for chart in view["charts"]:
                    assert f'<div id="{chart}"' in page
            # A view's choices say which month, and for a table which rows
            keys = {tuple(v["key"]) for v in panel["views"]
                    if v["div"].startswith("view-")}
            assert keys == {(m.isoformat(), r) for m in fx.MONTHS
                            for r in (ROW_SETS if name in ("band", "two")
                                      else config.MODEL_ROW_SETS)}

    def test_a_chart_that_cannot_be_drawn_leaves_the_tables_and_says_so(self, tmp_path,
                                                                        monkeypatch, caplog):
        class Broken:
            def __getattr__(self, name):
                raise RuntimeError("no chart for you")
        monkeypatch.setattr(model_page, "_plotly", lambda: Broken())
        with caplog.at_level(logging.WARNING):
            page = _build(tmp_path / "broken.html", fx.model_results(saved="band"))
        blocks = _blocks(page)
        assert _rows(blocks[("view", "2026-09-01", "all")].html)[0][0].text == "Metric"
        notes = _notes(blocks[("charts", "2026-09-01", None)].html)
        assert notes[0] == "The charts from Sep 2026 could not be drawn (RuntimeError: no chart for you)."
        assert sum("the charts from" in r.getMessage() for r in caplog.records) == 8

    def test_without_the_chart_library_the_tables_still_show(self, tmp_path, monkeypatch, caplog):
        def refuse():
            raise ImportError("no plotly")
        monkeypatch.setattr(model_page, "_plotly", refuse)
        with caplog.at_level(logging.WARNING):
            page = _build(tmp_path / "noplotly.html", fx.model_results(saved="band"))
        assert config.LIVE_DASHBOARD_PLOTLY_URL not in page
        assert _rows(_blocks(page)[("view", "2026-09-01", "all")].html)[0][0].text == "Metric"
        assert "the chart library could not be loaded" in _notes(
            _blocks(page)[("charts", "2026-09-01", None)].html)[0]
        assert any("plotly could not be imported" in r.getMessage() for r in caplog.records)


# ─── The lower sections ───────────────────────────────────────────────────────

_SECTION_IDS = ["compare", "choices", "price", "tests", "learned", "entry", "calibration",
                "inputs", "months", "bands", "notes"]
_ENTRY_SETS = [("all", "All pairs"), ("monday_eligible", "Open at a Monday 9am checkpoint"),
               ("short_lived", "Open only between checkpoints")]
_MONTH_TEXT = {date(2026, 9, 1): "Sep 2026", date(2026, 10, 1): "Oct 2026",
               date(2026, 11, 1): "Nov 2026", date(2026, 12, 1): "Dec 2026"}
_HOSTILE = '<script>alert(1)</script>&"\'<img src=x onerror=alert(2)>'


def _expected_entry_rows(results, kinds) -> list[list[str]]:
    """The hourly entry check's rows, worked out from the fixture's own counts."""
    rows = []
    for kind in kinds:
        for key, label in _ENTRY_SETS:
            part = results.entry_check[kind][key]
            bought, paid = part["bought"], part["paid"]
            rows.append([
                config.MODEL_NAMES[kind], label, f"{part['pairs']:,}", f"{part['events']:,}",
                f"{bought:,}", f"{paid:,}", f"{paid / bought * 100:.1f}%" if bought else "n/a",
                "n/a" if part["mean_p"] is None else f"{part['mean_p'] * 100:.1f}%"])
    return rows


def _model_names(results) -> list[str]:
    """The names of a page's models, in the order every table and chart lists them."""
    names = ["Logit", "Random forest", "XGBoost", "Neural network"]
    return names if len(results.final_models) == 4 else [*names, "Equal average", *SINGLES]


# The By month table's menu: each figure's key and words, in order
MONTH_FORECASTS = {"accuracy_ratio": "Accuracy ratio", "precision": "Precision",
                   "recall": "Recall", "f1": "F1 score", "f0_5": "F0.5 score",
                   "brier_score": "Brier score", "log_loss": "Log loss"}
MONTH_MONEY = {"total_return": "Return", "trades": "Trades", "win_rate": "Win rate",
               "final_balance": "End value", "max_drawdown": "Max drawdown",
               "sharpe": "Sharpe ratio", "sortino": "Sortino ratio"}
# By month's "Checks" on a page without single-contract models: the made-up results hold a
# pick for every model but the average, so the settings picked are offered
MONTH_CHECKS = {"picked": "Settings picked"}
MONTH_ROWS = ["Sep 2026", "Oct 2026", "Nov 2026", "Dec 2026 (to Dec 17)"]


# The By mid spread table's own figures and its rows
BAND_MONEY = {"return_on_cost": "Return on cost", "profit": "Profit", "trades": "Trades",
              "win_rate": "Win rate"}
BAND_ROWS = [f"{low}–{low + 10}%" for low in range(0, 100, 10)]


def _month_views(page: str) -> dict[str, Block]:
    """Each figure's block of the "By month" section, by the figure's key."""
    return _figure_views(page, "months")


def _figure_views(page: str, name: str) -> dict[str, Block]:
    """Each figure's block of the section named, "months" or "bands", by the figure's key."""
    section = _section(page, name)
    marks = list(re.finditer(rf'<div id="{name}-([a-z0-5_]+)"( hidden)?>', section))
    ends = [mark.start() for mark in marks[1:]] + [len(section)]
    return {mark.group(1): Block(name, "", mark.group(1), bool(mark.group(2)),
                                 section[mark.end():end])
            for mark, end in zip(marks, ends, strict=True)}


class TestLowerSections:
    def test_every_section_is_on_the_page_in_order(self, pages):
        for name in ("band", "model", "none", "two"):
            assert re.findall(r'<section id="sec-([a-z]+)">', pages[name]) == _SECTION_IDS

    # ── Models against Kalshi's price ──

    def test_the_price_section_scores_every_forecast_on_the_purchases_and_the_hours(self, drawn):
        results, page = drawn
        found = results.yardstick
        section = _section(page, "price")
        assert _headings(section) == [
            "On the purchases your settings would have made",
            "Without the first hour's purchases", "On every tested hour", "Monthly k"]
        tables = _tables(section)
        assert len(tables) == 4
        names = ["Kalshi's price", "Monthly k", "Your saved k", *_model_names(results)]
        for table, comparison in zip(
                tables, (found.purchases, found.without_first, found.hours), strict=False):
            assert [c.text for c in table[0]] == [
                "Forecast", "Log loss", "Against the price", "Brier score", "Against the price",
                "Accuracy ratio", "Against the price", "Average miss"]
            assert [row[0].text for row in table[1:]] == names
            # The price is what the others are compared with, so it has no difference
            assert [table[1][at].text for at in (2, 4, 6)] == ["", "", ""]
            for row, forecast in zip(table[2:], found.forecasts[1:], strict=True):
                scores = comparison.scores[forecast]
                assert row[1].text == f"{scores['log_loss']:.3f}"
                value, low, high = scores["against"]["log_loss"]
                assert row[2].text == f"{value:+.3f} ({low:+.3f} to {high:+.3f})"
                assert row[7].text == f"{100 * scores['average_gap']:+.1f}%"
        text = _visible_text(section)
        assert "Scored: 180 rows from 180 events; 74.4% of them paid." in text
        assert "Left out for every forecast, because a model had none there: 3." in text
        assert "24 of them fall in the first hour of the test" in text

    def test_the_price_section_says_what_picked_the_purchases(self, pages):
        band = _visible_text(_section(pages["band"], "price"))
        assert ("a k of 0.75, a gap between the YES asks of 20 to 80 cents and no contract "
                "closing within 7 days, and the exclusions you saved") in band
        assert "Your saved k is the same with the single k you saved, 0.75." in band
        assert "is saved, but the single k" not in band
        model = _visible_text(_section(pages["model"], "price"))
        assert ("a gap between the YES asks of 0 to 100 cents and no limit on how soon a "
                "contract closes") in model
        assert "A model (XGBoost) is saved, but the single k of 0.75 picks these" in model
        assert "The gap limits and closing rule are the ones model mode trades with" in model
        # At My rules the model keeps the person's own limits, so nothing on the
        # page may say that every gap and any closing day is allowed
        mine = _visible_text(_section(pages["my_rules"], "price"))
        assert ("a gap between the YES asks of 20 to 80 cents and no contract closing within "
                "7 days") in mine
        assert "A model (XGBoost) is saved, but the single k of 0.75 picks these" in mine
        assert "which allow every gap and any closing day" in model
        assert "every gap" not in mine and "any closing day" not in mine

    def test_the_tier_floors_and_k_by_days_are_named(self, tmp_path):
        results = fx.model_results(saved="band")
        rules = {**results.yardstick.rules, "tier_floors": True, "not_used": "k_by_days"}
        results.yardstick = dataclasses.replace(results.yardstick, rules=rules)
        text = _visible_text(_section(_build(tmp_path / "x.html", results), "price"))
        assert "20 to 80 cents, the tier floors and no contract closing within 7 days" in text
        assert "K by days is saved, but the single k of 0.75 picks these purchases" in text

    def test_with_nothing_saved_the_price_section_says_why_there_are_no_purchases(self, pages):
        section = _section(pages["none"], "price")
        assert _headings(section) == ["On the purchases your settings would have made",
                                      "On every tested hour", "Monthly k"]
        text = _visible_text(section)
        assert ("There are no purchases to score: no live settings are saved, so there are no "
                "rules to pick purchases by.") in text
        assert "Your saved k" not in text

    def test_each_month_s_k_and_why_it_is_1(self, pages):
        months = _tables(_section(pages["band"], "price"))[-1]
        assert [c.text for c in months[0]] == ["Month", "Monthly k", "Average gap", "Share lost",
                                               "Training pairs", "Note"]
        assert [c.text for c in months[1]] == ["Sep 2026", "0.79", "0.310", "24.5%", "1,812", ""]
        assert [c.text for c in months[-1]] == [
            "Dec 2026", "1.00", "0.310", "0.0%", "2,236", "Set to 1: no training pair lost"]

    def test_the_kinds_with_no_results_are_named_as_not_compared(self, pages):
        text = _visible_text(_section(pages["two"], "price"))
        assert ("Not compared, because they have no results: XGBoost, Neural network." in text)
        assert "Not compared" not in _visible_text(_section(pages["band"], "price"))

    def test_without_a_comparison_the_price_section_says_so(self, tmp_path):
        results = fx.model_results(saved="band")
        results.yardstick = None
        section = _section(_build(tmp_path / "x.html", results), "price")
        assert _notes(section) == ["The models were not compared with Kalshi's price, so there "
                                   "is nothing to show here."]

    # ── Old events against new events ──

    def test_the_learned_section_shows_each_month_three_ways(self, drawn):
        results, page = drawn
        section = _section(page, "learned")
        names = _model_names(results)
        assert _headings(section) == ["Every month together", *names]
        total, *tables = _tables(section)
        assert [c.text for c in total[0]] == ["Model", "Learned from", "New month", "New events"]
        assert [row[0].text for row in total[1:]] == names
        for row, table, checks in zip(total[1:], tables, results.month_checks.values(),
                                      strict=True):
            # Every hour counts the same, so the average is that of all the hours together
            for at, cell in enumerate(row[1:], start=1):
                hours = sum(check[at][0] for check in checks)
                want = sum(check[at][0] * (check[at][2][0] - check[at][3][0])
                           for check in checks if check[at][0]) / hours
                assert cell.text == f"{want:+.3f}"
            assert [c.text for c in table[0]] == [
                "Month", "Hours scored", "Hours", "Events", "Log loss", "Price's log loss",
                "Brier score", "Price's Brier score", "Accuracy ratio", "Price's accuracy ratio"]
            assert len(table) == 1 + 3 * len(fx.MONTHS)
            assert [r[1].text for r in table[1:4]] == ["Learned from", "New month", "New events"]
            month, learned, new, _unseen, _ranking = checks[0]
            assert [c.text for c in table[1]] == [
                "Sep 2026", "Learned from", f"{learned[0]:,}", f"{learned[1]:,}",
                f"{learned[2][0]:.3f}", "0.548", "0.094", "0.183", "0.81", "0.12"]
            assert table[2][2].text == f"{new[0]:,}" and month == fx.MONTHS[0]
            # December has no hour on a new event, and a score that cannot be worked out is n/a
            assert [c.text for c in table[-1][2:]] == ["0", "0"] + ["n/a"] * 6
            assert table[3][8].text == "n/a"
        assert total[1][1].text.startswith("-") and total[1][3].text.startswith("+")

    def test_a_month_counts_by_its_hours_in_the_average_of_every_month(self):
        # 100 hours 0.10 better than the price and 300 hours 0.10 worse are 0.05 worse
        # together. A month with no hour on a new event, or no score, is left out
        def month(hours, model, price=0.60):
            """One set of figures: its hours, one event and the two log losses."""
            return hours, 1, (model, None, None), (price, None, None)

        none = month(0, None, None)
        averages = model_page._learned_averages((
            (fx.MONTHS[0], month(100, 0.50), month(100, 0.50), none, "kept"),
            (fx.MONTHS[1], month(300, 0.70), month(100, 0.80), none, "kept")))
        assert averages == [pytest.approx(0.05), pytest.approx(0.05), None]

    # ── Hourly entry check ──

    def test_the_entry_check_has_three_rows_for_each_model_that_agree_with_the_fixture(
            self, drawn):
        results, page = drawn
        rows = _rows(_section(page, "entry"))
        assert [c.text for c in rows[0]] == [
            "Model", "Which pairs", "Pairs", "Events", "Would buy", "Of those, paid",
            "Of those, % paid", "Mean forecast"]
        assert [row[0].text for row in rows[1::3]] == _model_names(results)
        assert [[c.text for c in row] for row in rows[1:]] == _expected_entry_rows(
            results, results.entry_check)
        # Every figure column is right-aligned and every one but the first two has a hover
        assert [c.css for c in rows[0]] == ["", ""] + ["num"] * 6
        assert all(c.title for c in rows[0][2:]) and not rows[0][0].title
        assert all(c.css == "num" for row in rows[1:] for c in row[2:])

    def test_the_entry_check_marks_where_each_model_s_rows_begin(self, pages):
        section = _section(pages["band"], "entry")
        assert section.count('<tr class="group-start">') == 3
        rows = re.findall(r"<tr[^>]*>.*?</tr>", section, re.S)
        marked = [number for number, row in enumerate(rows) if "group-start" in row]
        assert marked == [4, 7, 10]

    def test_a_model_that_would_never_buy_has_n_a_for_its_share_and_forecast(self, tmp_path):
        results = fx.model_results(saved="band")
        for part in results.entry_check["logit"].values():
            part.update(bought=0, bought_events=0, paid=0, mean_p=None)
        assert not backtester.model_results_problems(results)
        rows = _rows(_section(_build(tmp_path / "x.html", results), "entry"))
        logit = [[c.text for c in row] for row in rows[1:4]]
        assert [row[4:] for row in logit] == [["0", "0", "n/a", "n/a"]] * 3
        assert [[c.text for c in row] for row in rows[1:]] == _expected_entry_rows(
            results, config.MODEL_KINDS)

    def test_two_trained_models_have_six_rows(self, pages):
        results = fx.model_results(saved="band", trained=("logit", "random_forest"))
        rows = _rows(_section(pages["two"], "entry"))
        assert [[c.text for c in row] for row in rows[1:]] == _expected_entry_rows(
            results, ["logit", "random_forest"])

    # ── Calibration ──

    def test_the_calibration_chart_has_a_line_for_each_model_and_a_diagonal(self, drawn):
        results, page = drawn
        traces, layout = _figure(page, "chart-calibration")
        assert [t["name"] for t in traces] == [*_model_names(results),
                                               "Forecast equals share paid"]
        for trace, (kind, tenths) in zip(traces, results.calibration.items(), strict=False):
            assert len(tenths) == 10
            assert trace["x"] == [t[0] for t in tenths]
            assert trace["y"] == [t[1] for t in tenths]
            assert trace["customdata"] == [[t[2], t[3]] for t in tenths]
            assert trace["mode"] == "lines+markers"
            if kind in config.MODEL_KINDS:
                color = TestCharts._COLORS[config.MODEL_NAMES[kind]]
                assert trace["line"]["color"] == color and trace["marker"]["color"] == color
            assert "%{customdata[0]:,} rows" in trace["hovertemplate"]
            assert "%{customdata[1]:,} events" in trace["hovertemplate"]
            assert "%{fullData.name}" in trace["hovertemplate"]
        diagonal = traces[-1]
        assert diagonal["x"] == [0, 1] and diagonal["y"] == [0, 1]
        assert diagonal["line"]["dash"] == "dash" and diagonal["hoverinfo"] == "skip"
        assert diagonal["mode"] == "lines"

    def test_the_calibration_chart_s_axes_run_from_0_to_100_percent(self, pages):
        _, layout = _figure(pages["band"], "chart-calibration")
        assert layout["xaxis"]["range"] == [0, 1] and layout["yaxis"]["range"] == [0, 1]
        assert layout["xaxis"]["tickformat"] == ".0%" and layout["yaxis"]["tickformat"] == ".0%"
        assert layout["xaxis"]["title"]["text"] == "Mean forecast"
        assert layout["yaxis"]["title"]["text"] == "Share paid"
        # A forecast is not a date, so this chart must not take the account charts' date axis
        assert "type" not in layout["xaxis"]
        # Its legend is above the plot, so the chart is drawn taller than the account charts
        assert layout["height"] == model_page._CALIBRATION_HEIGHT
        legend = layout["legend"]
        assert legend["orientation"] == "h" and legend["yanchor"] == "bottom" and legend["y"] > 1

    def test_the_calibration_chart_is_in_no_menu_view(self, pages):
        panels = _script_config(pages["band"])["panels"]
        assert all("chart-calibration" not in view["charts"]
                   for panel in panels for view in panel["views"])
        assert pages["band"].count('id="chart-calibration"') == 1

    def test_the_calibration_chart_alone_still_loads_the_chart_library(self, tmp_path,
                                                                        monkeypatch):
        keep = tuple(s for s in model_page._SECTIONS if s.sec_id == "calibration")
        monkeypatch.setattr(model_page, "_SECTIONS", keep)
        page = _build(tmp_path / "x.html", fx.model_results(saved="band"))
        assert page.count(f'<script src="{config.LIVE_DASHBOARD_PLOTLY_URL}"') == 1
        assert "model-page-script" not in page
        assert _figure(page, "chart-calibration")[0]

    def test_without_any_calibration_the_section_says_so_and_draws_no_chart(self, tmp_path):
        results = fx.model_results(saved="band")
        results.calibration = {}
        section = _section(_build(tmp_path / "x.html", results), "calibration")
        assert _notes(section) == ["No calibration figures were saved for any model, so there "
                                   "is nothing to show here."]
        assert "plotly-graph-div" not in section

    # ── Top 20 input columns ──

    @pytest.mark.parametrize("name, trained", [("band", config.MODEL_KINDS),
                                               ("nine", config.MODEL_FILE_KINDS)])
    def test_the_input_columns_table_agrees_with_the_fixture(self, pages, name, trained):
        # Each model's own columns and figures, also where a model has a pair model beside it
        results, page = fx.model_results(saved="band", trained=trained), pages[name]
        kinds = list(results.importance)
        assert set(kinds) >= set(trained) - {config.MODEL_AVERAGE_KIND}
        rows = _rows(_section(page, "inputs"))
        assert [c.text for c in rows[0]] == ["Rank", *(config.MODEL_NAMES[kind] for kind in kinds)]
        assert [c.text for c in rows[1]] == ["Column", "Weight", "Avg. effect",
                                             "Combined avg. effect"] * len(kinds)
        assert len(rows) == 2 + config.MODEL_IMPORTANCE_TOP
        for place, row in enumerate(rows[2:]):
            assert row[0].text == str(place + 1)
            expected = []
            for kind in kinds:
                name, weight, alone, together = results.input_effects[kind][place]
                expected += [name, f"{weight * 100:.1f}%", f"{alone * 100:+.1f} pts",
                             f"{together * 100:+.1f} pts"]
            assert [c.text for c in row[1:]] == expected
            assert [c.css for c in row[1:]] == ["", "num", "num", "num"] * len(kinds)
        # The rank stays in view while the columns scroll sideways under it, and
        # its cells are white so that nothing shows through them
        assert rows[0][0].css == "rank"
        assert {row[0].css for row in rows[2:]} == {"num rank"}
        assert ("th.rank, td.rank { position: sticky; left: 0; background: #ffffff; }"
                in page)

    def test_a_model_that_lists_fewer_columns_has_blank_cells(self, tmp_path):
        results = fx.model_results(saved="band")
        results.importance["logit"] = results.importance["logit"][:5]
        rows = _rows(_section(_build(tmp_path / "x.html", results), "inputs"))
        assert len(rows) == 2 + config.MODEL_IMPORTANCE_TOP
        assert all(c.text for c in rows[2 + 4])
        for row in rows[2 + 5:]:
            assert [c.text for c in row[1:5]] == [""] * 4
            assert all(c.text for c in row[5:])

    def test_the_cut_and_its_words_follow_the_config_figure(self, tmp_path, monkeypatch):
        results = fx.model_results(saved="band")
        # Both limits move together: the shape check accepts the 20 columns the
        # fixture holds, and the page cuts and words them at config's figure
        monkeypatch.setattr(backtester, "MODEL_IMPORTANCE_TOP", 25)
        monkeypatch.setattr(config, "MODEL_IMPORTANCE_TOP", 12)
        section = _section(_build(tmp_path / "x.html", results), "inputs")
        assert len(_rows(section)) == 2 + 12
        assert any(note.startswith("The 12 input columns each model leaned on most")
                   for note in _notes(section))

    def test_the_figures_in_the_page_s_words_are_config_s(self, tmp_path, monkeypatch):
        # The heading, the notes and the set-aside lines read the three model
        # constants, so no figure is typed in the page's words
        assert model_page.HEADING_INPUTS == f"Top {config.MODEL_IMPORTANCE_TOP} input columns"
        assert not hasattr(model_page, "_SETTLE_DAYS")
        assert not hasattr(model_page, "_TOP_COLUMNS")
        monkeypatch.setattr(config, "MODEL_LABEL_SETTLE_DAYS", 9)
        monkeypatch.setattr(config, "MODEL_CALIBRATION_BINS", 8)
        page = _build(tmp_path / "x.html", fx.model_results(saved="band"))
        text = _visible_text(page[:page.index(f'id="{glossary.TERMS_ANCHOR}"')])
        assert "From Sep 1, the 9-day settlement rule set aside" in text
        assert "plus 9 days falls after the last day of data" in text
        assert "passed at least 9 days before that month began" in text
        assert "one point for each of 8 equal slices" in text
        assert "14-day" not in text and "14 days" not in text and "tenth" not in text

    def test_a_weight_s_note_says_it_leaves_out_the_price_a_forecast_starts_from(
            self, tmp_path, pages):
        # A weight is measured inside the last step, which is where the price comes in
        note = ("A weight covers only the model's own part of a forecast. The price every forecast "
                "starts from is not in it, but it is in Avg. effect and in the dots.")
        results = fx.model_results(saved="band")
        results.changes = ("price_start",)
        section = _section(_build(tmp_path / "x.html", results), "inputs")
        assert note in _notes(section) and note not in _visible_text(pages["band"])

    def test_reshaped_columns_are_explained_and_stored_ones_are_not(self, tmp_path, pages):
        # Only the table of the heaviest columns and the pop-up's
        assert len(_tables(_section(pages["band"], "inputs"))) == 2
        assert "The names are the pair database's own column names, and a weight" in (
            html.unescape(_section(pages["band"], "inputs")))
        results = fx.model_results(saved="band")
        results.changes = ("reshaped_inputs",)
        results.importance = {"logit": (("price_odds", 0.6), ("tag_score", 0.4)),
                              "xgboost": (("price_odds", 0.7), ("b_pickup", 0.3))}
        assert not backtester.model_results_problems(results)
        section = _section(_build(tmp_path / "x.html", results), "inputs")
        assert "Each is made from the pair database's columns, as the second table says" in (
            html.unescape(section))
        # In the order the models read them, and only the ones listed
        assert [[cell.text for cell in row] for row in _tables(section)[1]] == [
            ["Column", "What it holds"], *([name, config.MODEL_RESHAPED_COLUMNS[name]]
                                           for name in ("price_odds", "b_pickup", "tag_score"))]

    def test_a_column_kept_as_stored_beside_reshaped_ones_is_explained(self, tmp_path):
        results = fx.model_results(saved="band")
        results.changes = ("reshaped_inputs",)
        results.importance = {"logit": (("type_ipo", 0.6), ("price_odds", 0.3),
                                        ("net_buying_diff_1w", 0.1))}
        assert not backtester.model_results_problems(results)
        section = _section(_build(tmp_path / "x.html", results), "inputs")
        assert [[cell.text for cell in row] for row in _tables(section)[1]][1:] == [
            ["price_odds", config.MODEL_RESHAPED_COLUMNS["price_odds"]],
            ["net_buying_diff_1w", pair_features.COLUMN_MEANINGS["net_buying_diff_1w"]],
            ["type_ipo", pair_features.COLUMN_MEANINGS["type_ipo"]]]

    def test_a_missing_or_empty_list_is_named_or_said(self, tmp_path):
        results = fx.model_results(saved="band")
        del results.importance["xgboost"]
        section = _section(_build(tmp_path / "x.html", results), "inputs")
        assert "No input columns for XGBoost." in _notes(section)
        assert [c.text for c in _rows(section)[0]] == ["Rank", "Logit", "Random forest",
                                                       "Neural network"]
        results.importance = {}
        section = _section(_build(tmp_path / "y.html", results), "inputs")
        assert _notes(section) == ["No input columns were saved for any model, so there is "
                                   "nothing to show here."]
        assert "<table>" not in section

    def test_every_model_has_a_panel_of_dots_above_the_table_side_by_side(self, tmp_path, pages):
        results = fx.model_results(saved="band")
        page = pages["band"]
        section = _section(page, "inputs")
        assert section.count(f'id="{model_page._SWARM_CHART}"') == 1
        assert section.index(f'id="{model_page._SWARM_CHART}"') < section.index("<table>")
        # The row scrolls sideways, and no grid sizes the chart to the window
        assert ".swarms { overflow-x: auto; }" in page
        # The chart sits in the box that rule scrolls
        assert re.search(r'<div class="wide swarms"><div[^>]*>\s*<div id="'
                         + re.escape(model_page._SWARM_CHART) + '"', section)
        assert "grid-template-columns: repeat(" not in page
        # One panel a model, in order, each named above itself and at the least width, since the
        # fixture's names are short. The chart's width is fixed: it does not follow the window's
        traces, layout = _figure(page, model_page._SWARM_CHART)
        assert [note["text"] for note in layout["annotations"]] == [
            f"<b>{config.MODEL_NAMES[kind]}</b>" for kind in config.MODEL_KINDS]
        assert layout["width"] == len(config.MODEL_KINDS) * model_page._SWARM_CELL
        assert _plot_config(page, model_page._SWARM_CHART)["responsive"] is False
        assert layout["yaxis"]["tickfont"]["family"].endswith("monospace")
        grey, coloured = traces[:2]
        assert grey["customdata"] == ["n/a"] and coloured["marker"]["color"][0] == 0.0
        # Plotly shows the raw figure for a format that asks for a plus sign
        assert "%{x:.1f} pts" in coloured["hovertemplate"]
        # No model with SHAP values: no row, and everything below it still there
        results.shap = results.conditional_shap = {}
        section = _section(_build(tmp_path / "x.html", results), "inputs")
        assert model_page.SHAP_HEADING not in unescape(section) and "chart-shap" not in section
        assert len(_tables(section)) == 2

    @pytest.mark.parametrize("name, trained", [("band", config.MODEL_KINDS),
                                               ("nine", config.MODEL_FILE_KINDS)])
    def test_each_panel_holds_its_own_model_s_dots(self, pages, name, trained):
        # For each column, in its row, the grey hours with no value, then the others, coloured by
        # it. The interventional dots come first and are shown, then the conditional ones, hidden,
        # and the rows open with the interventional columns' names. A single-contract model's
        # panel holds that model's dots, not its pair model's
        results = fx.model_results(saved="band", trained=trained)
        kinds = list(results.shap)
        assert set(kinds) >= set(trained) - {config.MODEL_AVERAGE_KIND}
        traces, layout = _figure(pages[name], model_page._SWARM_CHART)
        half = 2 * config.MODEL_IMPORTANCE_TOP
        for place, kind in enumerate(kinds):
            number = str(place + 1) if place else ""
            panel = [trace for trace in traces
                     if (trace["xaxis"], trace["yaxis"]) == (f"x{number}", f"y{number}")]
            assert [trace["visible"] for trace in panel] == [True] * half + [False] * half, kind
            assert [(trace["name"], {round(-y) for y in trace["y"]}, trace["x"])
                    for trace in panel] == [
                (column, {row}, [round(push * 100, 2) for value, push in dots
                                 if (value is None) is empty])
                for table in (results.shap[kind], results.conditional_shap[kind])
                for row, (column, dots) in enumerate(table) for empty in (True, False)], kind
            assert layout[f"yaxis{number}"]["ticktext"] == [
                column for column, _ in results.shap[kind]], kind

    def test_eight_models_are_eight_panels_in_one_chart(self, pages):
        page = pages["nine"]
        kinds = (*config.MODEL_KINDS, *config.MODEL_CONTRACT_KINDS)
        traces, layout = _figure(page, model_page._SWARM_CHART)
        (told,) = _script_config(page)["tips"]
        cell, width = model_page._SWARM_CELL, layout["width"]
        assert told["plots"] == ["xy", *(f"x{n}y{n}" for n in range(2, 9))]
        assert width == len(kinds) * cell
        # The chart keeps that width on the page, so the page scrolls it rather than squeeze the
        # panels: Plotly puts the size on the chart's own div or, in its newer versions, around it
        chart = rf'<div id="{model_page._SWARM_CHART}"'
        assert re.search(rf'width:{width}px;">\s*{chart}|{chart}[^>]*width:{width}px', page)
        assert _plot_config(page, model_page._SWARM_CHART)["responsive"] is False
        assert [note["text"] for note in layout["annotations"]] == [
            f"<b>{config.MODEL_NAMES[kind]}</b>" for kind in kinds]
        # The dots are on eight pairs of axes, one for each panel. A panel has its names in the
        # strip left of its dots, and nothing of its own in its neighbour's part of the chart
        assert len({(trace["xaxis"], trace["yaxis"]) for trace in traces}) == 8
        for n in range(8):
            number = "" if n == 0 else str(n + 1)
            left, right = (side * width for side in layout[f"xaxis{number}"]["domain"])
            assert n * cell + told["names_px"] <= left + 1e-6
            assert right <= (n + 1) * cell + 1e-6
            assert layout[f"yaxis{number}"]["anchor"] == f"x{number}"
            assert n * cell <= layout["annotations"][n]["x"] * width < (n + 1) * cell

    def test_a_long_column_name_widens_every_panel_and_leaves_the_dots_their_room(self):
        long = "x" * 65
        dots = ((1.0, 0.1), (2.0, -0.1))
        short = (("gap_days", dots),)
        # The long name is in one list of one model, drawn neither first nor last
        tables = {"logit": (short, short), "random_forest": (short, ((long, dots),)),
                  "xgboost": (short, short)}
        _, told = model_page._swarm_chart(_FakeGo, tables)
        _, layout = _FakeGo.last
        assert told["names_px"] == math.ceil(65 * model_page._SWARM_NAME_PX) + 12
        cell = told["names_px"] + model_page._SWARM_DOTS
        assert cell > model_page._SWARM_CELL and layout["width"] == 3 * cell
        for n, axis in enumerate(("xaxis", "xaxis2", "xaxis3")):
            left, right = (side * layout["width"] for side in layout[axis]["domain"])
            # Each panel's dots start right of its own names, clear of the panel before it
            assert left == pytest.approx(n * cell + told["names_px"])
            assert right - left == pytest.approx(model_page._SWARM_DOTS - 8)

    def test_the_shap_menu_offers_both_kinds_and_opens_on_interventional(self, pages):
        section = html.unescape(_section(pages["band"], "inputs"))
        assert re.findall(r'<option value="(\w+)"( selected)?>([^<]+)</option>', section) == [
            ("interventional", " selected", "Interventional (each column alone)"),
            ("conditional", "", "Conditional (columns move together)")]
        assert '<label for="sel-shap">SHAP type</label>' in section
        # One line under the menu says what the choice means, the other kind's is hidden
        assert '<div id="shap-note-interventional"><p class="note">' in section
        assert '<div id="shap-note-conditional" hidden><p class="note">' in section
        assert section.index('id="sel-shap"') < section.index(f'id="{model_page._SWARM_CHART}"')
        # One chart, whatever the number of models: one for each of eight models would use all of
        # a browser's graphics slots
        assert section.count(f'id="{model_page._SWARM_CHART}"') == 1

    def test_a_column_with_no_empty_hour_has_one_set_of_dots(self):
        """The lists the menu switches the dots with count the sets the chart really has."""
        full, gaps = ((1.0, 0.1), (2.0, -0.1)), ((1.0, 0.1), (None, -0.1))
        _, views = model_page._swarm_chart(
            _FakeGo, {"logit": ((("a", full), ("b", gaps)), (("c", full), ("d", full)))})
        assert views["interventional"]["visible"] == [True] * 3 + [False] * 2
        assert views["conditional"]["visible"] == [False] * 3 + [True] * 2
        assert len(_FakeGo.last[0]) == 5

    @pytest.mark.parametrize(("alone", "together"), [(20, 5), (5, 20)])
    def test_every_panel_has_the_rows_of_the_longest_list_on_the_chart(self, alone, together):
        results = fx.model_results(saved="band")
        # The longest list is one of the second model's, drawn neither first nor last
        _, views = model_page._swarm_chart(_FakeGo, {
            "logit": (results.shap["logit"][:3], results.conditional_shap["logit"][:3]),
            "random_forest": (results.shap["random_forest"][:alone],
                              results.conditional_shap["random_forest"][:together]),
            "xgboost": (results.shap["xgboost"][:3], results.conditional_shap["xgboost"][:3])})
        _, layout = _FakeGo.last
        # A row for each column of the longest list, in either view and in every panel, so
        # one row height serves all; a shorter list ends blank
        for axis in ("yaxis", "yaxis2", "yaxis3"):
            assert layout[axis]["range"] == [0.6 - 20, 0.6]
            assert layout[axis]["tickvals"] == [-row for row in range(20)]
            assert layout[axis]["ticktext"] == views["interventional"]["names"][f"{axis}.ticktext"]
        assert layout["height"] == model_page._SWARM_ROW * 20 + model_page._SWARM_REST
        for name, table, count in (("interventional", results.shap, alone),
                                   ("conditional", results.conditional_shap, together)):
            assert views[name]["names"] == {
                "yaxis.ticktext": [column for column, _ in table["logit"][:3]] + [""] * 17,
                "yaxis2.ticktext": [column for column, _ in table["random_forest"][:count]]
                + [""] * (20 - count),
                "yaxis3.ticktext": [column for column, _ in table["xgboost"][:3]] + [""] * 17}

    def test_every_row_of_every_panel_has_its_columns_definition(self, tmp_path):
        results = fx.model_results(saved="band")
        results.changes = ("reshaped_inputs",)
        dots = ((1.0, 0.1), (None, -0.1))
        names = list(input_definitions.DEFINITIONS)
        # A panel shows 20 columns at most, so every definition takes two pages of four panels:
        # one from the first column on, one up to the last
        shown = set()
        for first in (0, len(names) - 76):
            results.shap = {kind: tuple((name, dots) for name in
                                        names[first + place * 19:first + place * 19 + 19])
                            for place, kind in enumerate(config.MODEL_KINDS)}
            # A column with no definition, and one that two panels show
            results.shap["logit"] = (("not_a_column", dots), *results.shap["logit"])
            results.shap["neural_network"] += (("gap_days", dots),)
            # The conditional list has columns of its own, one of them in no other list
            back = names[::-1]
            results.conditional_shap = {
                kind: tuple((name, dots) for name in back[place * 15:place * 15 + 15])
                for place, kind in enumerate(config.MODEL_KINDS)}
            results.conditional_shap["logit"] += (("only_together", dots),)
            assert not backtester.model_results_problems(results)
            self._check_definitions(tmp_path / "x.html", results)
            shown |= {name for drawn in results.shap.values() for name, _ in drawn}
        assert set(names) <= shown

    @staticmethod
    def _check_definitions(path, results):
        """
        Check that every row of every panel shows its own column's definition, for both SHAP types.

        Args:
            path (Path): Where the page goes.
            results: The results it is built from.
        """
        page = _build(path, results)
        boxes = _boxes(page)
        (entry,) = _script_config(page)["tips"]
        tables = {"interventional": results.shap, "conditional": results.conditional_shap}
        # Every panel has the rows of the longest list on the whole chart
        rows = max(len(table[kind]) for table in tables.values() for kind in config.MODEL_KINDS)
        for panel, kind in enumerate(config.MODEL_KINDS):
            for view, table in tables.items():
                expected = []
                for name, _ in table[kind]:
                    what, formula = input_definitions.DEFINITIONS.get(name, ("", ""))
                    expected.append([name, *([what] if what else []),
                                     *([f"Formula: {formula}"] if formula else [])])
                tips = entry["views"][view]["tips"][panel]
                # A row past the end of this list has no column, so no box
                assert tips[len(table[kind]):] == [""] * (rows - len(table[kind]))
                assert [boxes[box] for box in tips[:len(table[kind])]] == expected
        first = entry["views"]["interventional"]["tips"][config.MODEL_KINDS.index("logit")]
        assert boxes[first[0]] == ["not_a_column"]
        assert ["only_together"] in boxes.values()
        # One box a name, however many panels, lists and tables show it
        assert len(boxes) == len({lines[0] for lines in boxes.values()})

    @pytest.mark.parametrize("charts", [True, False])
    def test_every_name_in_both_tables_has_a_box_that_says_what_it_means(self, tmp_path, charts):
        results = fx.model_results(saved="band")
        results.importance["logit"] = (("not_a_column", 0.5), *results.importance["logit"][1:])
        if not charts:
            results.shap = results.conditional_shap = {}
        page = _build(tmp_path / "x.html", results)
        boxes = _boxes(page)
        for popup in (None, "all-inputs"):
            cells = [(name, boxes[box]) for box, inside, name in _described(page) if inside == popup]
            # Each says what its own name means, in the words the chart of dots uses
            for name, lines in cells:
                assert lines[0] == name and len(lines) > 1
            told = {name: lines[1] for name, lines in cells}
            names = {name for kind in config.MODEL_KINDS for name, *_ in (
                results.input_effects[kind] if popup
                else results.importance[kind][:config.MODEL_IMPORTANCE_TOP])}
            # A column nothing is known about has no box; the fixture makes up three such names
            unknown = {name for name in names if not any(model_page._definition(name, False))}
            assert unknown <= {"not_a_column", "a_cat_crypto", "a_tag_btc"}
            assert set(told) == (names - unknown) | set(model_page.INPUTS_TIPS)
            assert told["gap_days"] == "How many days apart the two deadlines are."
            assert model_page.INPUTS_TIPS.items() <= told.items()

    def test_dots_with_the_same_push_are_spread_and_shades_run_low_to_high(self):
        heights = model_page._swarm_heights([1.0] * 41 + [5.0], 0.5)
        assert len(set(heights[:41])) == 41 and heights[41] == 0.0
        assert max(map(abs, heights)) == pytest.approx(model_page._SWARM_REACH, abs=1e-3)
        # One huge value does not make every other dot the same colour
        shades = model_page._shades([*map(float, range(100)), 1e9, None])
        assert shades[0] == 0.0 and shades[100] == 1.0 and shades[101] is None
        assert 0.4 < shades[50] < 0.6
        assert model_page._shades([0.0] * 99 + [1.0]) == [0.0] * 99 + [1.0]
        assert model_page._shades([None, None]) == [None, None]

    def test_the_link_opens_a_pop_up_with_every_input_column(self, tmp_path, pages):
        results = fx.model_results(saved="band")
        section = _section(pages["band"], "inputs")
        link = '<button type="button" class="link" id="all-inputs-open">see this data for all inputs'
        dialog = section[section.index('<dialog id="all-inputs"'):]
        assert section.index("<table>") < section.index(link) < section.index("<dialog")
        # Closed until the link is clicked
        assert " open" not in dialog[:dialog.index(">")]
        rows = _rows(dialog)
        assert [c.text for c in rows[1]] == ["Column", *["Weight", "Avg. effect",
                                                         "Combined avg. effect"] * 4]
        columns = {name for kind in config.MODEL_KINDS
                   for name, *_ in results.input_effects[kind]}
        assert len(rows) == 2 + len(columns) and {row[0].text for row in rows[2:]} == columns
        assert len(columns) > config.MODEL_IMPORTANCE_TOP
        by_name = {row[0].text: row for row in rows[2:]}
        for place, kind in enumerate(config.MODEL_KINDS):
            for name, weight, alone, together in results.input_effects[kind]:
                assert [c.text for c in by_name[name][1 + 3 * place:4 + 3 * place]] == [
                    f"{weight * 100:.1f}%", *("n/a" if effect is None else f"{effect * 100:+.1f} pts"
                                              for effect in (alone, together))]
        results.input_effects = {}
        section = _section(_build(tmp_path / "x.html", results), "inputs")
        assert "see this data for all inputs" not in section and "<dialog" not in section
        assert [c.text for c in _rows(section)[2]][3:5] == ["n/a", "n/a"]

    def test_the_note_on_yes_or_no_columns_shows_only_when_a_model_reads_one(self, tmp_path, pages):
        assert model_page.INPUTS_YES_NO not in _notes(_section(pages["band"], "inputs"))
        results = fx.model_results(saved="band")
        results.input_effects["logit"] = (("type_ipo", 1.0, 0.0, 0.1),)
        assert model_page.INPUTS_YES_NO in _notes(
            _section(_build(tmp_path / "x.html", results), "inputs"))

    # ── By month ──

    def test_by_month_is_one_table_with_a_menu_of_figures(self, pages):
        page = pages["band"]
        views = _month_views(page)
        figures = {**MONTH_FORECASTS, **MONTH_MONEY, **MONTH_CHECKS}
        assert list(views) == list(figures)
        # One table shows at a time, the first figure's until the menu is used
        assert [key for key, block in views.items() if not block.hidden] == ["accuracy_ratio"]
        section = _section(page, "months")
        assert _headings(section) == []
        menu = re.search(r'<select id="sel-months"[^>]*>(.*?)</select>', section, re.S).group(1)
        assert re.findall(r'<optgroup label="([^"]+)">', menu) == [
            "Accuracy", "Loss", "Return, under your rules", "Checks"]
        assert dict(re.findall(r'<option value="([^"]+)"(?: selected)?>([^<]+)<', menu)) == figures
        for key, block in views.items():
            table, = _tables(block.html)
            # Months down the side; Kalshi's price, the saved settings and every model across
            assert [cell.parts[0] for cell in table[0]] == [
                "Month", "Kalshi's price", fx.BAND_NAME, *list(config.MODEL_NAMES.values())[:4]]
            assert table[0][2].parts[1].startswith("Your saved settings, read")
            assert [row[0].text for row in table[1:]] == MONTH_ROWS, key
            assert _notes(block.html)[0].startswith(figures[key] + ": ")

    def test_by_month_shows_each_month_s_own_scores(self, drawn):
        results, page = drawn
        views = _month_views(page)
        for key in MONTH_FORECASTS:
            table, = _tables(views[key].html)
            write = (lambda v: f"{v:.2f}") if key == "accuracy_ratio" else (
                (lambda v: f"{v:.3f}") if key in ("brier_score", "log_loss")
                else (lambda v: f"{v:.1%}"))
            for row, month in zip(table[1:], fx.MONTHS, strict=True):
                found = results.month_scores[month].metrics[key]
                assert [cell.text for cell in row[1:]] == [
                    "n/a" if found[name.parts[0]][0] is None else write(found[name.parts[0]][0])
                    for name in table[0][1:]], (key, month)
        table, = _tables(views["accuracy_ratio"].html)
        assert table[1][0].title == "10,440 hours from 96 events"
        assert table[1][1].title.startswith("90% range: ")
        assert _tables(views["trades"].html)[0][1][0].title == ""

    def test_by_month_money_is_each_month_s_part_of_the_replay_under_the_rules(self, drawn):
        results, page = drawn
        views = {key: _tables(block.html)[0] for key, block in _month_views(page).items()
                 if key in MONTH_MONEY}
        first = fx.MONTHS[0]
        names = [cell.parts[0] for cell in views["trades"][0]]
        replays = {**results.rules_replays.replays[first],
                   fx.BAND_NAME: results.views[(first, "all")].replays[fx.BAND_NAME]}
        for name, point in replays.items():
            place = names.index(name)
            worth = dict(zip(point.equity_df["date"], point.equity_df["portfolio_value"],
                             strict=True))
            grown = 1.0
            for number, start in enumerate(fx.MONTHS, start=1):
                last = (fx.MONTHS[number] - pd.Timedelta(days=1) if number < 4
                        else fx.DATA_THROUGH)
                opening, closing = worth[start - pd.Timedelta(days=1)], worth[last]
                # A return that rounds to nothing has no sign
                change = f"{closing / opening - 1:+.1%}"
                assert views["total_return"][number][place].text == (
                    "0.0%" if change in ("+0.0%", "-0.0%") else change)
                assert views["final_balance"][number][place].text == f"${closing:,.0f}"
                bought = [t for t in point.trades if start <= t.entry_date <= last]
                assert views["trades"][number][place].text == str(len(bought))
                assert views["win_rate"][number][place].text == (
                    f"{sum(t.profit > 0 for t in bought) / len(bought):.1%}" if bought else "n/a")
                grown *= closing / opening
            # The months add up to the whole replay, with nothing dropped between them
            whole = dashboard._point_kpis(point)
            assert grown == pytest.approx(1 + whole["total_return"])
            assert sum(int(row[place].text) for row in views["trades"][1:]) == whole["trades"]
        # Any pair would have given a model other trades: the page must not show those
        assert any(len(results.views[(first, "all")].replays[name].trades) != len(point.trades)
                   for name, point in replays.items() if name != fx.BAND_NAME)
        price = names.index("Kalshi's price")
        assert [[views[key][row][price].text for key in MONTH_MONEY] for row in (1, 4)] == [
            ["0.0%", "0", "n/a", "$1,000", "n/a", "n/a", "n/a"]] * 2

    def test_a_month_s_ratios_charge_the_yield_on_trades_bought_before_it(self):
        point = fx.model_results(saved="band").rules_replays.replays[fx.MONTHS[0]]["XGBoost"]
        found = model_page._month_money(point, list(fx.MONTHS), RATES)
        # The yield is worked out over the whole replay, then cut to the month
        curve = point.equity_df
        hurdle = dashboard._rf_hurdle(RATES, curve, point.trades)
        changed = 0
        for start in fx.MONTHS:
            rows = [n for n, day in enumerate(curve["date"])
                    if (day.year, day.month) == (start.year, start.month)]
            if found[start]["sharpe"] is None:
                continue
            assert found[start]["sharpe"] == dashboard._sharpe(
                curve["daily_return"].iloc[rows], rf=hurdle[rows])
            assert found[start]["sortino"] == dashboard._sortino(
                curve["daily_return"].iloc[rows], rf=hurdle[rows])
            held = [t for t in point.trades if t.entry_date < start < t.exit_date]
            changed += bool(held) and hurdle[rows].any()
        assert changed, "no month held a trade bought before it, so this tests nothing"

    def test_a_month_that_never_traded_has_no_drawdown_or_ratio(self):
        point = fx.model_results(saved="band").rules_replays.replays[fx.MONTHS[0]]["XGBoost"]
        # The same dates with nothing ever bought
        flat = dataclasses.replace(point, trades=[], equity_df=backtester._build_equity_curve(
            [], fx.MONTHS[0], fx.START_BALANCE, end_date=fx.DATA_THROUGH))
        for rates in (None, RATES):
            for figures in model_page._month_money(flat, list(fx.MONTHS), rates).values():
                assert figures == {"total_return": 0.0, "trades": 0, "win_rate": None,
                                   "final_balance": fx.START_BALANCE, "max_drawdown": None,
                                   "sharpe": None, "sortino": None}

    def test_a_saved_model_s_own_column_is_marked(self, pages, tmp_path):
        for page in (pages["model"], _build(tmp_path / "x.html",
                                            fx.model_results(saved="my_rules"))):
            for block in _month_views(page).values():
                head = _tables(block.html)[0][0]
                assert [cell.parts[0] for cell in head] == [
                    "Month", "Kalshi's price", "Logit", "Random forest", "XGBoost (saved)",
                    "Neural network"]
        # A saved model that buys all pairs has no narrower rules: its own replays are shown
        results = fx.model_results(saved="model")
        point = results.views[(fx.MONTHS[0], "all")].replays["XGBoost"]
        table, = _tables(_month_views(pages["model"])["trades"].html)
        assert sum(int(row[4].text) for row in table[1:]) == len(point.trades)

    def test_the_settings_picked_are_offered_whenever_some_month_picked(self, tmp_path, pages):
        # Without single-contract models "Checks" holds the picks alone: the cap figures are
        # those models' only
        page = pages["band"]
        menu = re.search(r'<select id="sel-months"[^>]*>(.*?)</select>', _section(page, "months"),
                         re.S).group(1)
        assert re.findall(r'<option value="([^"]+)"', menu[menu.index('label="Checks"'):]) == [
            "picked"]
        results = fx.model_results(saved="band")
        table, = _tables(_month_views(page)["picked"].html)
        names = [cell.parts[0] for cell in table[0]]
        for kind in config.MODEL_KINDS:
            cells = [row[names.index(config.MODEL_NAMES[kind])] for row in table[1:]]
            # One cell for each tested month's pick, each saying how it was picked on hover
            assert len(cells) == len(results.picked[kind]) - 1
            assert all(cell.text not in ("", "–") and cell.title for cell in cells), kind
        # By mid spread has no pick to show, so no "Checks" without those models
        assert "Checks" not in re.findall(r'<optgroup label="([^"]+)">', _section(page, "bands"))
        # With no pick recorded, By month has nothing to check either
        results.picked = {}
        assert not backtester.model_results_problems(results)
        section = _section(_build(tmp_path / "x.html", results), "months")
        assert re.findall(r'<optgroup label="([^"]+)">', section) == [
            "Accuracy", "Loss", "Return, under your rules"]

    def test_with_nothing_saved_the_menu_has_no_return_figures_and_says_why(self, pages):
        assert list(_month_views(pages["none"])) == [*MONTH_FORECASTS, *MONTH_CHECKS]
        section = _section(pages["none"], "months")
        assert "Return, under" not in section
        assert any("no live settings are saved" in note for note in _notes(section))
        assert not any("no live settings are saved" in note
                       for note in _notes(_section(pages["band"], "months")))

    def test_months_before_k_by_days_had_values_are_not_measured(self, tmp_path):
        results = fx.model_results(saved="band")
        name, first = results.saved_name, fx.MONTHS[0]
        for (month, _rows_of), view in results.views.items():
            if month == first:
                view.not_measured = (name,)
                view.replays[name] = None
                view.saved_trades_set_aside = None
                for metric in set(config.MODEL_METRICS) - {"share_paid"}:
                    view.metrics[metric][name] = (None, None, None)
        for metric in set(config.MODEL_METRICS) - {"share_paid"}:
            results.month_scores[first].metrics[metric][name] = (None, None, None)
        assert not backtester.model_results_problems(results)
        views = _month_views(_build(tmp_path / "x.html", results))
        for key, block in views.items():
            table, = _tables(block.html)
            if key in MONTH_CHECKS:
                # Saved settings have no settings to pick, measured or not
                assert {row[2].text for row in table[1:]} == {"–"}
                continue
            assert [row[2].text == "not measured" for row in table[1:]] == [
                True, False, False, False], key
        # Its account opens in the first month it was measured in
        later = results.views[(fx.MONTHS[1], "all")].replays[name]
        table, = _tables(views["trades"].html)
        assert sum(int(row[2].text) for row in table[2:]) == len(later.trades)

    def test_the_months_whose_ranking_calibration_reversed_are_named(self, pages, tmp_path):
        marked = [note for note in _notes(_section(pages["band"], "months"))
                  if "Calibration reversed" in note]
        assert len(marked) == 1 and "ranking in: Nov 2026 (Random forest)." in marked[0]
        results = fx.model_results(saved="band")
        del results.month_checks["random_forest"]
        assert "Calibration reversed" not in _section(_build(tmp_path / "x.html", results),
                                                      "months")

    # ── By mid spread ──

    def test_by_mid_spread_has_a_row_for_every_ten_percent_and_a_menu_of_figures(self, pages):
        page = pages["band"]
        views = _figure_views(page, "bands")
        assert list(views) == [*MONTH_FORECASTS, *BAND_MONEY]
        assert [key for key, block in views.items() if not block.hidden] == ["accuracy_ratio"]
        section = _section(page, "bands")
        assert re.findall(r'<optgroup label="([^"]+)">', section) == [
            "Accuracy", "Loss", "Money, buying any pair"]
        assert dict(re.findall(r'<option value="([^"]+)"(?: selected)?>([^<]+)<', section)) == {
            **MONTH_FORECASTS, **BAND_MONEY}
        columns = ["Kalshi's price", fx.BAND_NAME, *list(config.MODEL_NAMES.values())[:4]]
        for key, block in views.items():
            table, = _tables(block.html)
            before = ["Mid spread"] + ["Events", "Share paid"] * (key in MONTH_FORECASTS)
            assert [cell.parts[0] for cell in table[0]] == before + columns, key
            assert [row[0].text for row in table[1:]] == BAND_ROWS, key

    def test_by_mid_spread_shows_each_band_s_own_scores(self, drawn):
        results, page = drawn
        views = _figure_views(page, "bands")
        for key in MONTH_FORECASTS:
            table, = _tables(views[key].html)
            write = (lambda v: f"{v:.2f}") if key == "accuracy_ratio" else (
                (lambda v: f"{v:.3f}") if key in ("brier_score", "log_loss")
                else (lambda v: f"{v:.1%}"))
            for band, row in enumerate(table[1:]):
                scored = results.band_scores[band]
                assert row[0].title == f"{scored.rows:,} hours"
                assert row[1].text == str(scored.events)
                assert row[2].text == f"{scored.metrics['share_paid']['Logit'][0]:.1%}"
                for cell, name in zip(row[3:], table[0][3:], strict=True):
                    value = scored.metrics[key][name.parts[0]][0]
                    assert cell.text == ("n/a" if value is None else write(value)), (key, band)

    def test_by_mid_spread_money_counts_each_trade_in_the_band_it_was_bought_in(self, drawn):
        results, page = drawn
        views = {key: _tables(block.html)[0]
                 for key, block in _figure_views(page, "bands").items()
                 if key in BAND_MONEY}
        replays = results.views[(fx.MONTHS[0], "all")].replays
        names = [cell.parts[0] for cell in views["trades"][0]]
        filled = set()
        for name, point in replays.items():
            place = names.index(name)
            for band in range(10):
                trades = [t for t in point.trades if band / 10 <= round(
                    dashboard._entry_mid_spread(t), 6) < (band + 1) / 10]
                shown = [views[key][band + 1][place].text for key in BAND_MONEY]
                profit = sum(t.profit for t in trades)
                if not trades:
                    assert shown == ["n/a", "$0", "0", "n/a"]
                    continue
                filled.add(band)
                assert shown[0] == (
                    f"{profit / sum(t.total_cost + t.fees for t in trades):+.1%}")
                assert shown[1].replace("$", "").replace(",", "") == f"{round(profit)}"
                assert shown[2] == str(len(trades))
                assert shown[3] == f"{sum(t.profit > 0 for t in trades) / len(trades):.1%}"
        assert len(filled) > 1, "every trade was in one band, so this tests little"
        price = names.index("Kalshi's price")
        assert {views["trades"][row][price].text for row in range(1, 11)} == {"0"}

    def test_a_mid_spread_with_no_hour_shows_no_scores(self, tmp_path):
        results = fx.model_results(saved="band")
        columns = results.band_scores[9].metrics["log_loss"]
        results.band_scores[9] = backtester.ModelPartScores(rows=0, events=0, metrics={
            metric: dict.fromkeys(columns, (None, None, None)) for metric in config.MODEL_METRICS})
        assert not backtester.model_results_problems(results)
        views = _figure_views(_build(tmp_path / "x.html", results), "bands")
        table, = _tables(views["log_loss"].html)
        assert [cell.text for cell in table[10]] == ["90–100%", "0"] + ["n/a"] * 7

    def test_by_mid_spread_with_a_saved_model_or_nothing_saved(self, pages):
        for name in ("model", "none"):
            for block in _figure_views(pages[name], "bands").values():
                head = [cell.parts[0] for cell in _tables(block.html)[0][0]]
                assert ("XGBoost (saved)" in head) == (name == "model")
            assert "your saved rules allow" not in _section(pages[name], "bands")
        assert f"{fx.BAND_NAME} bought only what" in unescape(_section(pages["band"], "bands"))

    def test_a_saved_column_not_measured_from_the_first_month_has_no_bands(self, tmp_path):
        results = fx.model_results(saved="band")
        name, first = results.saved_name, fx.MONTHS[0]
        for (month, _rows_of), view in results.views.items():
            if month == first:
                view.not_measured = (name,)
                view.replays[name] = None
                view.saved_trades_set_aside = None
                for metric in set(config.MODEL_METRICS) - {"share_paid"}:
                    view.metrics[metric][name] = (None, None, None)
        for scored in (results.month_scores[first], *results.band_scores.values()):
            for metric in set(config.MODEL_METRICS) - {"share_paid"}:
                scored.metrics[metric][name] = (None, None, None)
        assert not backtester.model_results_problems(results)
        for block in _figure_views(_build(tmp_path / "x.html", results), "bands").values():
            table, = _tables(block.html)
            place = [cell.parts[0] for cell in table[0]].index(name)
            assert {row[place].text for row in table[1:]} == {"not measured"}

    def test_the_pairs_left_out_of_training_are_not_on_the_page(self, pages):
        for name in ("band", "model", "none"):
            assert "left out of training" not in pages[name]

    # ── How to read this page ──

    def test_the_events_note_uses_the_newest_month_of_the_first_model_with_a_history(
            self, tmp_path):
        results = fx.model_results(saved="band")
        del results.history["logit"]
        month, ratio, brier, rows, pairs, _, calibration, calibrated = \
            results.history["random_forest"][-1]
        results.history["random_forest"] = (
            *results.history["random_forest"][:-1],
            (month, ratio, brier, rows, pairs, 4_321, calibration, calibrated))
        assert not backtester.model_results_problems(results)
        section = _section(_build(tmp_path / "x.html", results), "notes")
        assert "about 4,321 training events" in section
        results.history = {}
        assert not backtester.model_results_problems(results)
        section = _section(_build(tmp_path / "y.html", results), "notes")
        assert "about" not in section and "Pairs on one event settle together" in section

    def test_each_change_to_training_that_was_on_is_named(self, tmp_path, pages):
        results = fx.model_results(saved="band")
        assert "Switched on when" not in pages["band"]
        results.changes = tuple(config.MODEL_TRAINING_CHANGES)
        assert not backtester.model_results_problems(results)
        section = html.unescape(_section(_build(tmp_path / "x.html", results), "notes"))
        for what in config.MODEL_TRAINING_CHANGES.values():
            assert f"Switched on when these models were trained: {what}" in section

    def test_the_page_says_which_events_calibrate_the_models(self, tmp_path, pages):
        assert "It is calibrated on its newest events, then" in _section(pages["band"], "notes")
        results = fx.model_results(saved="band")
        results.changes = ("all_events",)
        page = _build(tmp_path / "x.html", results)
        assert "It is calibrated on every event it learned from, then" in _section(page, "notes")

    def test_the_page_says_what_counts_once(self, tmp_path, pages):
        assert "hours only. Every row counts equally, and" in _section(pages["band"], "notes")
        results = fx.model_results(saved="band")
        results.changes = ("sized_to_events",)
        section = _section(_build(tmp_path / "x.html", results), "notes")
        assert "Each pair counts about once, however many hours it was open, and" in section
        assert "Every row counts equally" not in section

    @pytest.mark.parametrize("choice", config.MODEL_ROW_WEIGHT_CHOICES)
    def test_the_page_says_how_much_each_row_counted(self, tmp_path, choice):
        results = fx.model_results(saved="band")
        results.changes = () if choice == "hour" else (choice,)
        assert not backtester.model_results_problems(results)
        section = html.unescape(_section(_build(tmp_path / "x.html", results), "notes"))
        assert f"hours only. {config.MODEL_ROW_WEIGHT_NOTES[choice]}, and the rows" in section

    def test_the_final_model_files_are_listed_and_not_said_to_trade(self, pages):
        results = fx.model_results(saved="band")
        section = _section(pages["band"], "notes")
        rows = _tables(section)[0]
        assert [c.text for c in rows[0]] == ["Model", "File", "Trained (UTC)", "Data through"]
        assert [[c.text for c in row] for row in rows[1:]] == [
            [config.MODEL_NAMES[kind], file, "Dec 17, 2026 15:20", "Dec 17, 2026"]
            for kind, file, _digest, _moment, _day in results.final_models]
        assert _headings(section) == ["The final model files"]
        lead = _notes(section)[0]
        assert "built the same way as each tested month's model" in lead
        # A live run trades with a file only once it is picked on the Trading
        # tab and saved: the page says so and names no file as traded
        assert lead.endswith("A live run trades with one only once it is picked under Model "
                             "on the dashboard's Trading tab and saved.")
        assert "traded" not in section.lower()

    def test_the_average_is_shown_like_a_fifth_model(self, pages):
        page = pages["five"]
        for block in _blocks(page).values():
            if block.kind == "view":
                for table in _tables(block.html):
                    assert [cell.parts[0] for cell in table[0]][5] == "Equal average"
        assert model_page._column_style("Equal average") == ("#D55E00", "solid")
        for block in _month_views(page).values():
            assert _tables(block.html)[0][0][-1].parts[0] == "Equal average"
        # It has no heaviest columns of its own, and says so
        assert "Equal average" in _section(page, "inputs")
        assert [row[0].text for row in _tables(_section(page, "notes"))[0][1:]] == [
            "Logit", "Random forest", "XGBoost", "Neural network", "Equal average"]

    def test_an_average_that_is_off_is_not_mentioned(self, pages):
        for name in ("band", "two", "empty"):
            assert "Equal average" not in pages[name], name

    def test_a_saved_average_that_is_off_says_so(self, tmp_path):
        results = fx.model_results(saved="model")
        results.saved_model_kind = "equal_average"
        page = _build(tmp_path / "x.html", results)
        assert ("Your saved settings trade the Equal average model, which has no results here. "
                "Reason: The average of the four pair models was not switched on for this run."
                ) in unescape(page)

    def test_a_single_contract_model_a_run_was_not_asked_to_train_says_so(self, tmp_path):
        results = fx.model_results(saved="model")
        # Saved settings can name one: the run trained none of the four, or the
        # one they name has been taken out of the list of those trained
        results.saved_model_kind = "contract_logit"
        assert not backtester.model_results_problems(results)
        page = _build(tmp_path / "x.html", results)
        assert ("Your saved settings trade the Logit (single) model, which has no results here. "
                "Reason: This run was not asked to train that model.") in _notes(
            _blocks(page)[("view", "2026-09-01", "all")].html)

    def test_the_kinds_with_no_results_are_always_listed(self, pages):
        for name, kinds in (("two", ["XGBoost", "Neural network"]),
                            ("missing_saved_kind", ["XGBoost", "Neural network"]),
                            ("empty", ["Logit", "Random forest", "XGBoost", "Neural network"])):
            section = _section(pages[name], "notes")
            assert "Models with no results" in _headings(section), name
            rows = _tables(section)[-1]
            assert [c.text for c in rows[0]] == ["Model", "Why it has no results"]
            assert [row[0].text for row in rows[1:]] == kinds, name
            assert all(row[1].text.endswith("its library could not be loaded.")
                       for row in rows[1:])
        # Every model was trained: nothing to list
        assert "Models with no results" not in pages["band"]

    def test_a_page_with_no_final_model_file_says_so(self, tmp_path):
        page = _build(tmp_path / "x.html", fx.model_results(saved="band", trained=()))
        section = _section(page, "notes")
        assert _notes(section)[0] == "No final model file was built."
        assert "<li>" not in section

    # ── A section that fails, a hostile string ──

    def test_a_lower_section_that_fails_is_named_and_the_others_still_draw(
            self, tmp_path, monkeypatch, caplog):
        def boom(ctx, reg):
            raise ValueError("this section broke")
        sec_id = "calibration"
        headings = {s.sec_id: s.heading for s in model_page._SECTIONS}
        monkeypatch.setattr(model_page, "_SECTIONS", tuple(
            dataclasses.replace(s, build=boom) if s.sec_id == sec_id else s
            for s in model_page._SECTIONS))
        with caplog.at_level(logging.WARNING):
            page = _build(tmp_path / "x.html", fx.model_results(saved="band"))
        assert f"The {headings[sec_id]} section could not be built (ValueError: this section " \
               "broke)." in _visible_text(page)
        assert re.findall(r'<section id="sec-([a-z]+)">', page) == _SECTION_IDS
        assert sum(f"the {headings[sec_id]} section could not be built" in m
                   for m in _warnings(caplog)) == 1
        for other in _SECTION_IDS:
            if other != sec_id:
                assert "could not be built" not in _section(page, other), other
        # The menus' script and tables are not lost with a lower section
        assert _rows(_blocks(page)[("view", "2026-09-01", "all")].html)[0][0].text == "Metric"

    def test_the_chart_library_missing_leaves_every_other_lower_section(self, tmp_path,
                                                                        monkeypatch):
        def refuse():
            raise ImportError("no plotly")
        monkeypatch.setattr(model_page, "_plotly", refuse)
        page = _build(tmp_path / "x.html", fx.model_results(saved="band"))
        assert "The Calibration section could not be built (RuntimeError: the chart library " \
               "could not be loaded)." in _visible_text(page)
        assert len(_tables(_section(page, "entry"))) == 1
        # The chart of dots leaves one line in its place, and the table and the pop-up still show
        assert _notes(_section(page, "inputs"))[0] == model_page.CHARTS_UNAVAILABLE
        assert len(_tables(_section(page, "inputs"))) == 2
        assert len(_tables(_section(page, "months"))) == len(_month_views(page))
        assert len(_tables(_section(page, "notes"))) == 1

    def test_hostile_strings_in_the_lower_sections_are_escaped(self, tmp_path, monkeypatch):
        results = fx.model_results(saved="band", trained=("logit", "random_forest"))
        results.importance["logit"] = ((_HOSTILE, 0.5), *results.importance["logit"][1:])
        results.input_effects["logit"] = ((_HOSTILE, 0.5, 0.1, 0.1),)
        results.shap["logit"] = ((_HOSTILE, ((1.0, 0.1),)),)
        results.conditional_shap["logit"] = ((f"{_HOSTILE} together", ((1.0, 0.1),)),)
        results.not_trained = dict.fromkeys(results.not_trained, _HOSTILE)
        kind, _file, digest, trained_at, through = results.final_models[0]
        results.final_models = ((kind, _HOSTILE, digest, trained_at, through),
                                *results.final_models[1:])
        # The shape check would refuse a file name like this; the page must still escape it
        monkeypatch.setattr(backtester, "model_results_problems", lambda r: [])
        page = _build(tmp_path / "x.html", results)
        assert "<script>alert" not in page and "<img src=x" not in page
        assert "onerror=alert(2)>" not in page.replace("&gt;", "")
        assert page.count("<script") == page.count("</script>")
        shown = "&lt;script&gt;alert(1)&lt;/script&gt;"
        assert shown in _section(page, "inputs")
        # The names the menu hands the chart library are escaped as well
        (entry,) = _script_config(page)["tips"]
        assert entry["views"]["conditional"]["names"]["yaxis.ticktext"][0] == model_page._plot_text(
            f"{_HOSTILE} together")
        notes = _section(page, "notes")
        assert notes.count(shown) == 1 + 2
        assert [row[1].text for row in _tables(notes)[0][1:2]] == [_HOSTILE]


# ─── The single-contract models ───────────────────────────────────────────────

# The first table's three cap rows: each one's name, and why its cell can be n/a
CAP_ROWS = (("At the 99.9% cap", "No hours counted"),
            ("Stake on a capped pair", "No hour reached the cap"),
            ("Share of buying at the cap", "This model would buy nothing"))
CONTRACT_HEADING = "Single-contract models and Kalshi's price"
CONTRACT_LABELS = ["Accuracy ratio", "Brier score", "Log loss", "Share settled YES", "Hours",
                   "Contracts", "Events"]
SINGLES = tuple(config.MODEL_NAMES[kind] for kind in config.MODEL_CONTRACT_KINDS)


def _cap_text(part, key: str, column: str, why: str) -> tuple[str, str]:
    """A cap figure's cell for one column of a view, month or band: its text and hover text."""
    figures = getattr(part, key)
    if column not in figures:
        return "–", ""
    if figures[column] is None:
        return "n/a", why
    hours = f"{round(figures[column] * part.rows):,} of {part.rows:,} hours"
    return _pct(figures[column]), hours if key == "at_cap" else ""


def _names(table: list[list[Cell]]) -> list[str]:
    """The names at the head of a table's columns, after the first."""
    return [cell.parts[0] for cell in table[0][1:]]


def _picked_nothing(pick: backtester.ModelPick, why: str) -> backtester.ModelPick:
    """A pick as training records it for a model that picked no settings, and why it did not."""
    return dataclasses.replace(pick, settings={}, score=None, events=0, worth=None, tried=0, near=0,
                               other=None, rule=None, why_not=why)


class TestSingleContractModels:
    """A page whose results hold the four single-contract models, with their picks."""

    def test_the_first_table_ends_its_forecast_rows_with_the_three_cap_rows(self, singles):
        results, page = singles
        for (start, row_set), view in results.views.items():
            table = _rows(_blocks(page)[("view", start.isoformat(), row_set)].html)
            assert _names(table) == list(view.columns)
            assert [row[0].text for row in table[1:]] == [
                *FORECAST_LABELS, *(label for label, _ in CAP_ROWS), *MONEY_LABELS]

    def test_a_cap_cell_is_a_share_a_dash_or_n_a_with_why(self, singles):
        results, page = singles
        shown = set()
        for (start, row_set), view in results.views.items():
            table = _rows(_blocks(page)[("view", start.isoformat(), row_set)].html)
            rows = table[1 + len(FORECAST_LABELS):][:len(CAP_ROWS)]
            for row, key, (_, why) in zip(rows, ("at_cap", "cap_size", "cap_stake"), CAP_ROWS,
                                          strict=True):
                for column, cell in zip(view.columns, row[1:], strict=True):
                    assert (cell.text, cell.title) == _cap_text(view, key, column, why), (
                        start, row_set, column)
                    shown.add(cell.title if cell.text == "n/a" else cell.text[-1])
        # The made-up figures give each of the three reasons, a share and a dash
        assert shown == {"%", "–", *(why for _, why in CAP_ROWS)}

    def test_a_cap_share_reads_0_only_when_it_is_0(self, tmp_path):
        # Two hours in a million, and none: as a plain percent both would read 0.0%
        results = fx.model_results(saved="band", trained=config.MODEL_FILE_KINDS)
        few, none, month = "XGBoost (single)", "Logit (single)", fx.MONTHS[0]
        for parts, key in ((results.views, (month, "all")), (results.month_scores, month),
                           (results.band_scores, 0)):
            parts[key] = dataclasses.replace(parts[key], rows=1_000_000)
            parts[key].at_cap.update({few: 0.000002, none: 0.0})
            parts[key].cap_size.update({few: 0.0004, none: None})
        results.views[(month, "all")].cap_stake.update({few: 0.0004, none: 0.0})
        assert not backtester.model_results_problems(results)
        page = _build(tmp_path / "x.html", results)

        def cells(row: list[Cell], table: list[list[Cell]]) -> list[tuple[str, str]]:
            """The two models' cells in one row of a table: each one's text and hover text."""
            names = [cell.parts[0] for cell in table[0]]
            return [(row[names.index(name)].text, row[names.index(name)].title)
                    for name in (few, none)]

        first = _rows(_blocks(page)[("view", month.isoformat(), "all")].html)
        rows = {row[0].text: row for row in first[1:]}
        drawn = {label: [cells(rows[label], first)] for label, _ in CAP_ROWS}
        for key, label in (("at_cap", CAP_ROWS[0][0]), ("cap_size", CAP_ROWS[1][0])):
            for block in (_month_views(page)[key], _figure_views(page, "bands")[key]):
                table = _tables(block.html)[0]
                drawn[label].append(cells(table[1], table))
        assert drawn == {
            "At the 99.9% cap": [[("under 0.1%", "2 of 1,000,000 hours"),
                                  ("0.0%", "0 of 1,000,000 hours")]] * 3,
            "Stake on a capped pair": [
                [("under 0.1%", ""), ("n/a", "No hour reached the cap")]] * 3,
            "Share of buying at the cap": [[("under 0.1%", ""), ("0.0%", "")]]}

    def test_each_cap_row_says_what_it_means(self, singles):
        _, page = singles
        table = _rows(_blocks(page)[("view", "2026-09-01", "all")].html)
        told = {row[0].text: row[0].title for row in table[1:]}
        hours = (" It counts the same hours as the forecast scores, all of them hours at which "
                 "the pair could be bought.")
        assert told["At the 99.9% cap"] == (
            "Share of hours where the forecast is 99.9%, the highest chance a model may give. A "
            "single-contract model gets there when its chance for the earlier contract is above "
            "its chance for the later one, or no more than 0.1 points below it: 1 − (B − A) is "
            "then 99.9% or more. For those models, a high share means the two answers are often "
            "the wrong way round or almost the same." + hours)
        assert told["Stake on a capped pair"] == (
            "How much of the portfolio this model would put on a pair at the cap, on average, "
            "before your size cap. Kelly sizes a pair that looks almost sure to pay very large. "
            "It averages only the hours at the cap, out of the hours the forecast scores count, "
            "all of them hours at which the pair could be bought.")
        assert told["Share of buying at the cap"] == (
            "Of everything this model would buy with no size cap, the share that goes to pairs at "
            "the cap. It can be large when the share of hours is small." + hours)

    def test_the_cap_s_figures_are_config_s(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "MODEL_PROBABILITY_BOUNDS", (0.002, 0.998))
        page = _build(tmp_path / "x.html",
                      fx.model_results(saved="band", trained=config.MODEL_FILE_KINDS))
        block = _blocks(page)[("view", "2026-09-01", "all")].html
        told = {row[0].text: row[0].title for row in _rows(block)[1:]}
        assert "no more than 0.2 points below it" in told["At the 99.8% cap"]
        assert "held between 0.2% and 99.8%" in " ".join(_notes(block))

    def test_every_view_holds_their_own_table_above_the_one_under_your_rules(self, singles):
        results, page = singles
        for (start, row_set), found in results.contract_views.items():
            # Inside the view's own block, so it is hidden with it
            block = _div(page, f"view-{start.isoformat()}-{row_set}")
            under = [] if row_set == config.MODEL_ROW_SET_RULES else [model_page.RULES_HEAD]
            assert _headings(block) == [CONTRACT_HEADING, *under]
            # Under the first table's notes
            assert block.index("The forecast rows count") < block.index("<h3>")
            table = _tables(_after_heading(block, CONTRACT_HEADING))[0]
            assert _names(table) == list(found.columns)
            assert [row[0].text for row in table[1:]] == CONTRACT_LABELS
            for key, row, write in zip(config.MODEL_CONTRACT_METRICS, table[1:4],
                                       (_two, _three, _three), strict=True):
                for column, cell in zip(found.columns, row[1:], strict=True):
                    value, low, _ = found.metrics[key][column]
                    assert cell.text == ("n/a" if value is None else write(value)), (start, row_set)
                    assert cell.title.startswith("90% range: ") == (low is not None)
            share = "n/a" if found.share_yes is None else _pct(found.share_yes)
            for row, text in zip(table[4:], (share, f"{found.rows:,}", f"{found.contracts:,}",
                                             f"{found.events:,}"), strict=True):
                assert [cell.text for cell in row[1:]] == [text] * len(found.columns)

    @pytest.mark.parametrize("row_set, counted", [
        ("all", "Counted: a fixed sample of every hour a tested contract had prices, whether or "
                "not it was in a pair."),
        ("monday", "Counted: the tested contracts' Monday 9am Pacific checkpoint hours, whether "
                   "or not they were in a pair."),
        ("my_rules", "Counted: both contracts of each pair hour the first table counts, each "
                     "contract hour once.")])
    def test_the_note_under_their_table(self, singles, row_set, counted):
        _, page = singles
        block = _blocks(page)[("view", "2026-09-01", row_set)].html
        body = _after_heading(block, CONTRACT_HEADING)
        note, left_out = _notes(body)
        assert note == (
            f"{counted} Each figure is one contract's chance of settling YES. The bot only ever "
            "trades these models as pairs, on the combined chance in the first table. A model can "
            "beat the price on single contracts and still lose on pairs, because much of what it "
            "knows about an event is the same for both contracts and cancels. Of these two tables "
            "only the first tests pairs; “Models against the Kalshi price” below compares every "
            "model with Kalshi's price on pairs.")
        assert left_out == ("Precision, Recall, F1, F0.5 and the money rows are left out, because "
                            "they judge a decision to buy, and the bot never buys one contract "
                            "alone.")
        # Each score's row name says it is about one contract
        first = {row[0].text: row[0].title for row in _rows(block)[1:]}
        for row in _tables(body)[0][1:4]:
            assert "contract" in row[0].title and row[0].title != first[row[0].text]

    def test_a_view_with_no_pair_hours_says_it_of_the_first_table_alone(self, singles):
        # Single contracts can have hours in it all the same, in the table under the note
        results, page = singles
        assert results.views[(fx.MONTHS[3], "monday")].rows == 0
        notes = _notes(_blocks(page)[("view", "2026-12-01", "monday")].html)
        assert [note for note in notes if "counted in this view" in note] == [
            "No pair hours counted in this view, so every forecast figure in the first table is "
            "n/a."]

    def test_each_text_they_would_make_untrue_says_more_beside_them(self, singles, pages):
        _, page = singles
        sentences = (
            "A single-contract model instead learned from earlier single contracts, and its "
            "forecast for a pair is 1 − (B − A), held between 0.1% and 99.9%, where A and B are "
            "its chances that the earlier and the later contract settle YES.",
            "The single-contract table counts hours of single contracts instead; the note under "
            "it says which.",
            "A single-contract model follows the same rule with single contracts, in a pair or "
            "not: it learns from those whose own deadline passed at least "
            f"{config.MODEL_LABEL_SETTLE_DAYS} days before that month began and that had settled "
            "by then. Its rows are hours at which the contract had prices, whether or not a pair "
            "could be bought.",
            "A single-contract model learns from more contracts, paired or not, but contracts "
            "that can settle together still count as one.",
            "For a single-contract model, Learned from is scored on the pairs whose two contracts "
            "it learned from, and New events are those whose event had no contract in its "
            "training, in a pair or not.",
            "For a single-contract model, both are in points of the chance that one contract "
            "settles YES.",
            "In a single-contract model's panel, one dot is one hour of one contract, and the "
            "push is on that contract's chance of settling YES. In a pair, a higher chance for "
            "contract A raises the pair's chance and a higher one for contract B lowers it.")
        with_them, without = _visible_text(page), _visible_text(pages["band"])
        for sentence in sentences:
            assert sentence in with_them, sentence
            assert sentence not in without, sentence
        # The help beside the Rows menu ends with the sentence on their table
        help_ = next(note for note in _notes(_section(page, "compare"))
                     if note.startswith("All hours counts"))
        assert help_.endswith(sentences[1])

    def test_the_learned_note_says_the_network_s_hours_hold_its_kept_back_events(self, pages):
        # "Any": with every event calibrating a model, none is kept back to do it
        for name in ("band", "two"):
            text = " ".join(_notes(_section(pages[name], "learned")))
            assert ("without any events kept back to calibrate it. For the neural network they "
                    "include any events it kept back to decide when to stop.") in text, name

    def test_the_inputs_section_names_and_explains_their_columns(self, singles):
        _, page = singles
        section = _section(page, "inputs")
        assert ("The names are the pair database's own column names, with own_ in front for a "
                "single-contract model, and a weight") in unescape(section)
        # own_no_bid is a yes-or-no column, as a_no_bid is
        assert model_page.INPUTS_YES_NO in _notes(section)

    def test_every_column_one_of_them_can_read_has_a_meaning(self):
        # Imported here: it loads the model libraries, and only this test needs it
        from kalshi_betting import model_wrappers
        made = model_page._input_meanings(True)
        stored = model_page._input_meanings(False)
        kept = [f"own_{name}" for name in pair_features.CONTRACT_KEPT_AS_STORED_COLUMNS]
        assert len({*config.MODEL_CONTRACT_RESHAPED_COLUMNS, *kept}) == 25
        for name in (*config.MODEL_CONTRACT_RESHAPED_COLUMNS, *kept):
            assert made[name], name
        for name in pair_features.CONTRACT_COLUMNS:
            assert stored[f"own_{name}"] == pair_features.COLUMN_MEANINGS[name], name
        # The page types the prefix, as it may not import the module that trains
        assert model_page._OWN_PREFIX == model_wrappers.OWN_PREFIX

    @pytest.mark.parametrize("name, stored", [
        ("a_width", "a_width"), ("b_width", "b_width"), ("own_width", "width")])
    def test_a_width_read_as_stored_has_the_database_s_own_meaning(self, name, stored):
        # Reshaping counts a missing bid as $0; the database leaves the width empty then
        assert "a missing bid counting as $0" in model_page._definition(name, True)[1]
        assert model_page._definition(name, False) == (pair_features.COLUMN_MEANINGS[stored], "")

    def test_the_pop_up_leaves_a_model_s_cells_empty_for_a_column_it_does_not_read(self, singles):
        _, page = singles
        dialog = page[page.index('<dialog id="all-inputs"'):]
        rows = dict(re.findall(r'<tr><th scope="row" data-v="([^"]+)"[^>]*>[^<]*</th>(.*?)</tr>',
                               dialog[:dialog.index("</dialog>")]))
        kinds = (*config.MODEL_KINDS, *config.MODEL_CONTRACT_KINDS)

        def cells(name: str, kind: str) -> list[str]:
            at = 3 * kinds.index(kind)
            return re.findall(r"<td[^>]*>[^<]*</td>", rows[name])[at:at + 3]

        empty = ['<td class="num"></td>'] * 3
        assert cells("gap_days", "contract_logit") == empty
        assert cells("own_width", "logit") == empty
        # A figure the model has a column for and could not work out still reads n/a
        assert cells("own_width", "contract_logit") == [
            '<td class="num" data-v="0.05">5.0%</td>', '<td class="num">n/a</td>',
            '<td class="num">n/a</td>']

    def test_by_month_s_menu_ends_with_the_checks(self, singles):
        _, page = singles
        menu = re.search(r'<select id="sel-months"[^>]*>(.*?)</select>', _section(page, "months"),
                         re.S).group(1)
        assert re.findall(r'<optgroup label="([^"]+)">', menu) == [
            "Accuracy", "Loss", "Return, under your rules", "Checks"]
        assert re.findall(r'<option value="([^"]+)"', menu[menu.index('label="Checks"'):]) == [
            "at_cap", "cap_size", "picked"]

    def test_by_mid_spread_s_menu_ends_with_the_two_cap_figures(self, singles):
        _, page = singles
        section = _section(page, "bands")
        assert re.findall(r'<optgroup label="([^"]+)">', section) == [
            "Accuracy", "Loss", "Money, buying any pair", "Checks"]
        assert list(_figure_views(page, "bands"))[-2:] == ["at_cap", "cap_size"]

    @pytest.mark.parametrize("key, label, why, note", [
        ("at_cap", "At the 99.9% cap", "No hours counted",
         "Each row counts its own hours only. Only the single-contract models have this figure."),
        ("cap_size", "Stake on a capped pair", "No hour reached the cap",
         "Averaged over the row's hours at the cap only. n/a: no hour reached the cap. Only the "
         "single-contract models have this figure.")])
    def test_a_cap_choice_is_drawn_as_shares_by_month_and_by_mid_spread(
            self, singles, key, label, why, note):
        results, page = singles
        by_month, by_band = _month_views(page)[key], _figure_views(page, "bands")[key]
        for block in (by_month, by_band):
            told, under = _notes(block.html)[:2]
            assert told.startswith(f"{label}: ") and under == note
        table = _tables(by_month.html)[0]
        for row, month in zip(table[1:], fx.MONTHS, strict=True):
            found = results.month_scores[month]
            assert row[0].title == f"{found.rows:,} hours from {found.events} events"
            assert [(cell.text, cell.title) for cell in row[1:]] == [
                _cap_text(found, key, column, why) for column in _names(table)]
        # By mid spread keeps the Events and Share paid columns of the scored hours
        table = _tables(by_band.html)[0]
        assert [cell.parts[0] for cell in table[0][:3]] == ["Mid spread", "Events", "Share paid"]
        columns = [cell.parts[0] for cell in table[0][3:]]
        for band, row in enumerate(table[1:]):
            found = results.band_scores[band]
            assert (row[0].title, row[1].text) == (f"{found.rows:,} hours", str(found.events))
            assert row[2].text == _pct(found.metrics["share_paid"]["Logit"][0])
            assert [(cell.text, cell.title) for cell in row[3:]] == [
                _cap_text(found, key, column, why) for column in columns]

    def test_by_month_shows_the_settings_picked_and_why_on_hover(self, singles):
        _, page = singles
        block = _month_views(page)["picked"]
        table = _tables(block.html)[0]
        place = {name: 1 + number for number, name in enumerate(_names(table))}
        picked = {
            "Logit": ["C 0.00001", "C 0.0001", "C 0.001", "C 1"],
            "Random forest": ["fixed"] * 4,
            "XGBoost": ["5 rounds, depth 2, min. weight 1,500", "5 rounds, depth 2, min. weight 1",
                        "5 rounds, depth 5, min. weight 1,500", "5 rounds, depth 5, min. weight 1"],
            "Neural network": ["own stop", "1 pass", "3 passes", "10 passes"],
            "Logit (single)": ["C 0.0001", "C 0.001", "C 1", "C 0.00001"],
            "Random forest (single)": ["fixed"] * 4,
            "XGBoost (single)": [
                "25 rounds, depth 1, min. weight 1", "25 rounds, depth 2, min. weight 1,500",
                "25 rounds, depth 2, min. weight 1", "25 rounds, depth 5, min. weight 1,500"],
            "Neural network (single)": ["1 pass", "3 passes", "10 passes", "own stop"]}
        for name, texts in picked.items():
            assert [row[place[name]].text for row in table[1:]] == texts, name
        for name in ("Kalshi's price", fx.BAND_NAME, "Equal average"):
            assert [(row[place[name]].text, row[place[name]].title) for row in table[1:]] == [
                ("–", "")] * 4, name
        assert [row[0].title for row in table[1:]] == [""] * 4
        assert table[1][place["Logit"]].title == (
            "Lowest log loss of 4 tried: 0.531 on 54 held-back events, worth 32 equal ones. Every "
            "other could be told apart from it. The cautious rule would have taken C 0.00001.")
        assert table[2][place["XGBoost"]].title == (
            "Lowest log loss of 24 tried: 0.541 on 59 held-back events, worth 35 equal ones. 1 "
            "other could not be told apart from it. The cautious rule would have taken 5 rounds, "
            "depth 5, min. weight 1,500.")
        assert table[3][place["Neural network (single)"]].title == (
            "Lowest log loss of 4 tried: 0.563 on 64 held-back events, worth 38 equal ones. 2 "
            "others could not be told apart from it. The cautious rule would have taken 1 pass.")
        assert table[1][place["Random forest"]].title == "This model has no settings to pick"
        told, under = _notes(block.html)[:2]
        assert told == ("Settings picked: The settings each model used that month, picked on "
                        "held-back events.")
        assert under == (
            "Each month's settings were picked on that month's held-back events: about the newest "
            "fifth of what was known before the month, and at least 30 event groups are held "
            "back. A cell can show fewer, because only groups with hours to score count. The "
            "setting with the lowest log loss there was taken. Point at a cell to see how many "
            "other settings could not be told apart from it.")

    def test_the_picked_note_and_hover_follow_config_and_the_picks_rule(self, tmp_path,
                                                                        monkeypatch):
        monkeypatch.setattr(config, "MODEL_VALIDATION_SHARE", 0.25)
        monkeypatch.setattr(config, "MODEL_MIN_VALIDATION_EVENTS", 12)
        results = fx.model_results(saved="band", trained=config.MODEL_FILE_KINDS)
        # As a run whose settings were picked by the cautious rule records them
        results.picked = {kind: tuple(dataclasses.replace(
            pick, rule=None if pick.rule is None else "one_standard_error") for pick in picks)
            for kind, picks in results.picked.items()}
        block = _month_views(_build(tmp_path / "x.html", results))["picked"]
        under = _notes(block.html)[1]
        assert under.startswith(
            "Each month's settings were picked on that month's held-back events: about the newest "
            "quarter of what was known before the month, and at least 12 event groups are held "
            "back.")
        assert under.endswith(
            "Of the settings not clearly worse than the best, the one closest to the price was "
            "taken. Point at a cell to see how many other settings could not be told apart from "
            "the best.")
        table = _tables(block.html)[0]
        place = 1 + _names(table).index("XGBoost")
        assert table[2][place].title == (
            "Log loss 0.541 on 59 held-back events, worth 35 equal ones, of 24 tried. 1 other "
            "could not be told apart from the best. The lowest score would have taken 5 rounds, "
            "depth 5, min. weight 1,500.")

    def test_a_model_that_picked_nothing_says_why(self, tmp_path):
        results = fx.model_results(saved="band", trained=config.MODEL_FILE_KINDS)
        first, *later = results.picked["logit"]
        why = "it does not start from Kalshi's price, which picking settings needs"
        results.picked["logit"] = (_picked_nothing(first, why), *later)
        # As a rebuild from forecasts an earlier version saved gives them
        results.picked["xgboost"] = ()
        assert not backtester.model_results_problems(results)
        table = _tables(_month_views(_build(tmp_path / "x.html", results))["picked"].html)[0]
        logit, xgboost = (1 + _names(table).index(name) for name in ("Logit", "XGBoost"))
        assert (table[1][logit].text, table[1][logit].title) == (
            "shipped", "It does not start from Kalshi's price, which picking settings needs.")
        assert [(row[xgboost].text, row[xgboost].title) for row in table[1:]] == [
            ("n/a", "No settings were recorded for this month")] * 4

    @pytest.mark.parametrize("recorded", [False, True])
    def test_settings_picked_is_offered_only_when_a_month_picked_some(self, tmp_path, recorded):
        results = fx.model_results(saved="band", trained=config.MODEL_FILE_KINDS)
        # Nothing recorded, as in forecasts an earlier version saved, or every month says why it
        # picked nothing and only the final models, which learn from more events, picked some
        why = ("it had too few event groups (55) to keep 30 back to pick settings on and learn "
               "from at least as many")
        results.picked = {kind: tuple(
            pick if pick.month == "final" or not pick.settings else _picked_nothing(pick, why)
            for pick in picks) if recorded else () for kind, picks in results.picked.items()}
        assert not backtester.model_results_problems(results)
        views = _month_views(_build(tmp_path / "x.html", results))
        assert "picked" not in views and "at_cap" in views

    def test_the_words_for_no_settings_to_pick_are_the_trainer_s(self):
        # The page reads a pick's reason to write "fixed" for a model with no settings
        source = (Path(model_page.__file__).parent / "model_lab.py").read_text(encoding="utf-8")
        assert f'why_not="{model_page.PICK_NO_SETTINGS}"' in source


class _FakeGo:
    """A stand-in for plotly.graph_objects that keeps the last figure as plain values."""
    last: tuple[list[dict], dict] = ([], {})
    # What the last figure was written out with (the settings, size and element id)
    written: dict = {}

    @staticmethod
    def Scattergl(**given):  # noqa: N802 - the library's own name
        """One set of dots, as given."""
        return given

    class Figure:
        """Keeps its traces and every layout setting."""

        def __init__(self, data):
            self.layout: dict = {}
            _FakeGo.last = (data, self.layout)

        def update_layout(self, *given, **named):
            """Keep the settings."""
            for settings in (*given, named):
                self.layout.update(settings)

        def to_html(self, *, div_id, **given):
            """The chart's element alone, keeping what it was written with."""
            _FakeGo.written = {"div_id": div_id, **given}
            return f'<div id="{div_id}"></div>'


# ─── The page's script ────────────────────────────────────────────────────────

_HARNESS = Path(__file__).parent / "js" / "model_harness.js"
_JSC = Path("/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc")


def _js_runtime() -> str | None:
    """node when installed (CI's runners have it), else macOS's JavaScriptCore shell; None when neither is."""
    node = shutil.which("node")
    if node:
        return node
    return str(_JSC) if _JSC.exists() else None


def _run_page_script(tmp_path: Path, page: str, steps: list, *, values: dict | None = None,
                     plotly: bool = True) -> dict:
    """
    Run the page's own script under tests/js/model_harness.js.

    Args:
        tmp_path (Path): Where the assembled program is written.
        page (str): The page's HTML; its ids, hidden elements, menu choices and
            script are read from it.
        steps (list): The harness's steps: ["choose", id, value], ["click", id],
            ["move", id, x, y], ["leave", id], ["point", n], ["unpoint", n] (the nth of
            _described's cells), ["scroll"], ["scroll", pixels] (the row of panels)
            and ["snap", name].
        values (dict | None): Menu choices to start from in place of the ones the
            markup selects (a browser that kept an old choice).
        plotly (bool): Whether the chart library loaded.

    Returns:
        dict: The snapshots the steps took, by name: {"hidden": {id: bool}, "resized": [id],
            "updates": [[id, visible, {y axis: row names}]], "open": [id],
            "sorted": {id: direction}, "rows": {id: rows}, "placed": {id: [left, top]},
            "host": {id: the pop-up's id or "body"}}.
    """
    runtime = _js_runtime()
    if runtime is None:
        pytest.skip("no JavaScript runtime (node or jsc) to run the page script with")
    ids = sorted(set(re.findall(r'\bid="([^"]+)"', page)))
    hidden = re.findall(r'<[a-z]+ id="([^"]+)"[^>]*\shidden>', page)
    chosen = {}
    for sid, inner in re.findall(r'<select id="([^"]+)"[^>]*>(.*?)</select>', page, re.S):
        options = re.findall(r'<option value="([^"]+)"( selected)?>', inner)
        chosen[sid] = next((v for v, s in options if s), options[0][0])
    chosen.update(values or {})
    # Each pop-up's rows: the figure each cell holds for sorting, None where it has none
    tables = {body: [[(re.search(r'data-v="([^"]*)"', cell) or [None] * 2)[1]
                      for cell in re.findall(r"<t[hd][^>]*>", row)]
                     for row in re.findall(r"<tr>(.*?)</tr>", inner, re.S)]
              for body, inner in re.findall(r'<tbody id="([^"]+)">(.*?)</tbody>', page, re.S)}
    # The chart of dots' panels, left to right, as the figure lays them out
    panels = {}
    if re.search(r'Plotly\.newPlot\(\s*"' + model_page._SWARM_CHART + '"', page):
        traces, layout = _figure(page, model_page._SWARM_CHART)
        axes = {(trace["xaxis"], trace["yaxis"]) for trace in traces}
        panels[model_page._SWARM_CHART] = [x + y for x, y in sorted(
            axes, key=lambda pair: layout[pair[0].replace("x", "xaxis")]["domain"][0])]
    script = re.search(r'<script id="model-page-script">(.*?)</script>', page, re.S).group(1)
    program = "\n".join([
        _HARNESS.read_text(encoding="utf-8"),
        *(f"__IDS[{json.dumps(i)}] = true;" for i in ids),
        *(f"__HIDDEN[{json.dumps(i)}] = true;" for i in hidden),
        *(f"__VALUES[{json.dumps(i)}] = {json.dumps(v)};" for i, v in chosen.items()),
        f"__TABLES = {json.dumps(tables)};",
        f"__PANELS = {json.dumps(panels)};",
        f"__DESCRIBED = {json.dumps([cell[:2] for cell in _described(page)])};",
        f"__NO_PLOTLY = {json.dumps(not plotly)};",
        "__install();",
        script,
        f"__step({json.dumps(steps)});",
    ])
    path = tmp_path / "page_run.js"
    path.write_text(program, encoding="utf-8")
    done = subprocess.run([runtime, str(path)], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


def _boxes(page: str) -> dict[str, list[str]]:
    """Every hidden box that says what a name means: its id, and its heading and lines."""
    return {box: [html.unescape(line) for line in re.findall(
                r"<(?:strong|p)>(.*?)</(?:strong|p)>", inner)]
            for box, inner in re.findall(
                r'<div id="(tip-\d+)" class="tip" role="tooltip" hidden>(.*?)</div>', page)}


def _described(page: str) -> list[tuple[str, str | None, str]]:
    """Every table cell with such a box, in page order: (the box, its pop-up or None, its text)."""
    popup = page.find('<dialog id="all-inputs"')
    return [(cell.group(1), "all-inputs" if -1 < popup < cell.start() else None,
             html.unescape(re.sub(r"<[^>]+>", "", cell.group(2))))
            for cell in re.finditer(
                r'<t[hd][^>]* aria-describedby="(tip-\d+)"[^>]*>(.*?)</t[hd]>', page)]


def _script_config(page: str) -> dict:
    """What the sections registered with the page's script, read back from the script."""
    return json.JSONDecoder().raw_decode(page, page.index('{"panels":'))[0]


def _shown(snapshot: dict, kind: str) -> list[str]:
    """The ids of the shown (not hidden) view or charts blocks in a snapshot."""
    return sorted(i for i, hidden in snapshot["hidden"].items()
                  if i.startswith(f"{kind}-") and not hidden)


def _tips_shown(snapshot: dict) -> list[str]:
    """The ids of the column definitions showing in a snapshot."""
    return [i for i, hidden in snapshot["hidden"].items() if i.startswith("tip-") and not hidden]


def _switched(page: str, results, view: str) -> list:
    """
    What choosing one SHAP kind should ask the chart library to do to the chart of dots.

    Read from the figure and the results, not from what the script was given:
    the chart's sets of dots come panel by panel, each panel's interventional
    dots first (drawn shown), then its conditional ones (drawn hidden).

    Args:
        page (str): The page's HTML.
        results: The made-up results the page was built from.
        view (str): "interventional" or "conditional".

    Returns:
        list: The one update: [chart id, which sets of dots show, each panel's row names].
    """
    table = results.shap if view == "interventional" else results.conditional_shap
    traces, _ = _figure(page, model_page._SWARM_CHART)
    names = {f"yaxis{n + 1 if n else ''}.ticktext": [column for column, _ in table[kind]]
             for n, kind in enumerate(config.MODEL_KINDS)}
    return [[model_page._SWARM_CHART,
             [trace["visible"] is (view == "interventional") for trace in traces], names]]


def _definition_box(page: str, name: str) -> str:
    """The id of the hidden box that explains one column."""
    return re.search(rf'<div id="(tip-\d+)" class="tip" role="tooltip" hidden>'
                     rf"<strong>{re.escape(name)}</strong>", page).group(1)


class TestScript:
    def test_it_opens_on_the_first_month_and_all_hours(self, tmp_path, pages):
        snaps = _run_page_script(tmp_path, pages["band"], [["snap", "start"]])
        assert _shown(snaps["start"], "view") == ["view-2026-09-01-all"]
        assert _shown(snaps["start"], "charts") == ["charts-2026-09-01"]
        assert snaps["start"]["resized"] == ["chart-account-2026-09-01",
                                             "chart-profit-2026-09-01"]

    def test_both_menus_together_pick_one_table(self, tmp_path, pages):
        snaps = _run_page_script(tmp_path, pages["band"], [
            ["choose", "sel-from", "2026-11-01"], ["choose", "sel-rows", "monday"],
            ["snap", "a"], ["choose", "sel-from", "2026-10-01"], ["snap", "b"],
            ["choose", "sel-rows", "all"], ["snap", "c"],
            ["choose", "sel-rows", "my_rules"], ["snap", "d"]])
        assert _shown(snaps["a"], "view") == ["view-2026-11-01-monday"]
        assert _shown(snaps["b"], "view") == ["view-2026-10-01-monday"]
        assert _shown(snaps["c"], "view") == ["view-2026-10-01-all"]
        assert _shown(snaps["c"], "charts") == ["charts-2026-10-01"]
        assert _shown(snaps["d"], "view") == ["view-2026-10-01-my_rules"]
        assert _shown(snaps["d"], "charts") == ["charts-2026-10-01-my_rules"]

    def test_a_browser_that_kept_an_old_choice_still_shows_the_matching_view(self, tmp_path,
                                                                             pages):
        snaps = _run_page_script(tmp_path, pages["band"], [["snap", "start"]],
                                 values={"sel-from": "2026-12-01", "sel-rows": "monday"})
        assert _shown(snaps["start"], "view") == ["view-2026-12-01-monday"]
        assert _shown(snaps["start"], "charts") == ["charts-2026-12-01"]

    def test_it_asks_plotly_to_resize_only_the_charts_it_reveals(self, tmp_path, pages):
        snaps = _run_page_script(tmp_path, pages["band"], [
            ["snap", "start"], ["choose", "sel-rows", "monday"], ["snap", "rows"],
            ["choose", "sel-from", "2026-10-01"], ["snap", "month"]])
        # Each change asks for the charts now shown, and only those, to be resized
        assert snaps["rows"]["resized"] == ["chart-account-2026-09-01",
                                            "chart-profit-2026-09-01"]
        assert snaps["month"]["resized"] == ["chart-account-2026-10-01",
                                             "chart-profit-2026-10-01"]

    def test_it_works_when_the_chart_library_did_not_load(self, tmp_path, pages):
        snaps = _run_page_script(tmp_path, pages["band"], [
            ["snap", "start"], ["choose", "sel-from", "2026-11-01"], ["snap", "after"]],
            plotly=False)
        assert snaps["start"]["resized"] == [] and snaps["after"]["resized"] == []
        assert _shown(snaps["after"], "view") == ["view-2026-11-01-all"]
        assert _shown(snaps["after"], "charts") == ["charts-2026-11-01"]

    def test_the_link_opens_the_pop_up_and_its_button_closes_it(self, tmp_path, pages):
        snaps = _run_page_script(tmp_path, pages["band"], [
            ["snap", "start"], ["click", "all-inputs-open"], ["snap", "opened"],
            ["click", "all-inputs-close"], ["snap", "closed"]])
        assert [snaps[name]["open"] for name in ("start", "opened", "closed")] == [
            [], ["all-inputs"], []]

    def test_a_click_on_a_header_sorts_the_pop_up_and_a_second_turns_it_round(self, tmp_path,
                                                                              pages):
        head = "all-inputs-head-{}".format
        snaps = _run_page_script(tmp_path, pages["band"], [
            ["snap", "start"], ["click", head(2)], ["snap", "high"], ["click", head(2)],
            ["snap", "low"], ["click", head(0)], ["snap", "names"]])
        rows = {name: snap["rows"]["all-inputs-rows"] for name, snap in snaps.items()}
        assert all(sorted(map(str, rows[name])) == sorted(map(str, rows["start"])) for name in rows)
        # As numbers, not as text, and a column with no figure stays last both ways
        for name, turned in (("high", True), ("low", False)):
            figures = [row[2] for row in rows[name]]
            known = [float(figure) for figure in figures if figure is not None]
            assert known == sorted(known, reverse=turned) and len(set(known)) > 10
            assert figures[len(known):] == [None] * (len(figures) - len(known)) != []
        assert [row[0] for row in rows["names"]] == sorted(row[0] for row in rows["start"])
        assert [snaps[name]["sorted"][head(2)] for name in snaps] == [
            "none", "descending", "ascending", "none"]
        assert snaps["names"]["sorted"][head(0)] == "ascending"

    def test_a_chart_row_under_the_pointer_shows_its_definition(self, tmp_path, pages):
        """On a row's name, a dot or the empty space alike: in a panel only the height counts."""
        (entry,) = _script_config(pages["band"])["tips"]
        chart = entry["chart"]
        # The XGBoost panel, the third: the harness puts its dots from x 800 to 950
        tips = entry["views"]["interventional"]["tips"][config.MODEL_KINDS.index("xgboost")]
        x, high = 850, 400 / config.MODEL_IMPORTANCE_TOP
        assert len(tips) == config.MODEL_IMPORTANCE_TOP
        # The harness's plot starts 200 pixels down, and its first row a tenth of a row below that
        middle = [200 + (row + 0.6) * high for row in range(len(tips))]
        steps = [["snap", "start"]]
        for row, y in enumerate(middle):
            steps += [["move", chart, x, y], ["snap", f"row{row}"]]
            # A pixel inside the row's own top and bottom edges
            for edge in (0.5 * high - 1, 1 - 0.5 * high):
                steps += [["move", chart, x, y + edge], ["snap", f"row{row} {edge}"]]
        steps += [["move", chart, x, 201], ["snap", "top edge"], ["move", chart, x, 599.9],
                  ["snap", "bottom edge"], ["move", chart, x, 605], ["snap", "axis"],
                  ["move", chart, x, middle[3]], ["leave", chart], ["snap", "left"],
                  ["move", chart, x, middle[3]], ["scroll"], ["snap", "scrolled"]]
        snaps = _run_page_script(tmp_path, pages["band"], steps)
        shown = {name: [box for box in snap["hidden"]
                        if box.startswith("tip-") and not snap["hidden"][box]]
                 for name, snap in snaps.items()}
        for row, tip in enumerate(tips[:-1]):
            assert {tuple(shown[name]) for name in shown
                    if name.split()[0] == f"row{row}"} == {(tip,)}
        assert shown["row19"] == [tips[19]]
        assert (shown["top edge"], shown["bottom edge"]) == ([tips[0]], [tips[-1]])
        assert [shown[name] for name in ("start", "axis", "left", "scrolled")] == [[]] * 4
        # Under its row, or above it where the window (700 pixels high) ends too soon, and
        # as far left of the panel's dots as its strip of names is wide
        left = f"{800 - entry['names_px']}px"
        assert snaps["row0"]["placed"][tips[0]] == [left, f"{200 + 1.1 * high + 14:g}px"]
        assert snaps["row19"]["placed"][tips[19]] == [left, f"{200 + 19.1 * high - 14 - 120:g}px"]

    def test_the_pointer_finds_its_panel_and_row_also_after_the_row_is_scrolled(self, tmp_path):
        results = fx.model_results(saved="band")
        # The first two panels list the same columns in the same rows, so they show the same
        # boxes, and only where a box is put tells the two apart
        results.shap["random_forest"] = results.shap["logit"]
        results.conditional_shap["random_forest"] = results.conditional_shap["logit"]
        assert not backtester.model_results_problems(results)
        page = _build(tmp_path / "x.html", results)
        (entry,) = _script_config(page)["tips"]
        chart, strip = entry["chart"], entry["names_px"]
        # The harness's panel n (0 is the first) has its dots from x 200 + 300n to 350 + 300n,
        # and y is the middle of the second row
        y = 200 + 1.6 * 400 / config.MODEL_IMPORTANCE_TOP
        third = _definition_box(page, results.shap["xgboost"][1][0])
        both = _definition_box(page, results.shap["logit"][1][0])
        assert third != both
        snaps = _run_page_script(tmp_path, page, [
            # Over the third panel's names, then, from nothing shown, over its dots
            ["move", chart, 740, y], ["snap", "names"], ["leave", chart],
            ["move", chart, 850, y], ["snap", "dots"],
            # Straight from the first panel to the same row of the second
            ["move", chart, 250, y], ["snap", "first"], ["move", chart, 550, y], ["snap", "next"],
            # The row scrolled 200 pixels: the third panel's dots now start at x 600
            ["scroll", 200], ["move", chart, 650, y], ["snap", "scrolled"]])
        top = f"{200 + 2.1 * 20 + 14:g}px"  # under the second row
        for name, box, left in (("names", third, 800), ("dots", third, 800), ("first", both, 200),
                                ("next", both, 500), ("scrolled", third, 600)):
            assert _tips_shown(snaps[name]) == [box], name
            assert snaps[name]["placed"][box] == [f"{left - strip}px", top], name

    def test_the_menu_switches_dots_names_and_definitions(self, tmp_path, pages):
        page, results = pages["band"], fx.model_results(saved="band")
        chart = model_page._SWARM_CHART
        # The first row's middle: the harness's plot is 400 pixels high, from 200 down, and the
        # first panel's dots are from x 200 to 350
        x, first = 250, 200 + 0.6 * 400 / config.MODEL_IMPORTANCE_TOP
        snaps = _run_page_script(tmp_path, page, [
            ["snap", "start"], ["move", chart, x, first], ["snap", "alone"],
            ["choose", "sel-shap", "conditional"], ["snap", "switched"],
            ["move", chart, x, first], ["snap", "together"],
            ["choose", "sel-shap", "interventional"], ["snap", "back"],
            ["move", chart, x, first], ["snap", "alone again"]])
        # The page opens as it was drawn, with nothing to redo
        assert snaps["start"]["updates"] == []
        assert snaps["switched"]["updates"] == _switched(page, results, "conditional")
        assert snaps["back"]["updates"] == _switched(page, results, "interventional")
        # A definition up when the menu changes is put away
        assert _tips_shown(snaps["switched"]) == [] and _tips_shown(snaps["back"]) == []
        alone = _definition_box(page, results.shap["logit"][0][0])
        together = _definition_box(page, results.conditional_shap["logit"][0][0])
        assert alone != together
        assert _tips_shown(snaps["alone"]) == [alone] == _tips_shown(snaps["alone again"])
        assert _tips_shown(snaps["together"]) == [together]
        assert [snaps["switched"]["hidden"][f"shap-note-{name}"]
                for name in model_page.SHAP_KINDS] == [True, False]
        assert [snaps["back"]["hidden"][f"shap-note-{name}"]
                for name in model_page.SHAP_KINDS] == [False, True]

    def test_a_kept_menu_choice_is_applied_when_the_page_opens(self, tmp_path, pages):
        page, results = pages["band"], fx.model_results(saved="band")
        first = 200 + 0.6 * 400 / config.MODEL_IMPORTANCE_TOP
        snaps = _run_page_script(tmp_path, page, [
            ["snap", "start"], ["move", model_page._SWARM_CHART, 250, first], ["snap", "pointed"]],
            values={"sel-shap": "conditional"})
        assert snaps["start"]["updates"] == _switched(page, results, "conditional")
        assert [snaps["start"]["hidden"][f"shap-note-{name}"]
                for name in model_page.SHAP_KINDS] == [True, False]
        assert _tips_shown(snaps["pointed"]) == [
            _definition_box(page, results.conditional_shap["logit"][0][0])]

    def test_without_the_chart_library_the_menu_does_no_harm(self, tmp_path, pages):
        snaps = _run_page_script(tmp_path, pages["band"], [
            ["choose", "sel-shap", "conditional"], ["snap", "after"]], plotly=False)
        assert snaps["after"]["updates"] == []
        assert not snaps["after"]["hidden"]["shap-note-conditional"]

    @pytest.mark.parametrize("popup", [None, "all-inputs"])
    def test_a_name_in_a_table_under_the_pointer_shows_its_definition(self, tmp_path, pages, popup):
        cells = _described(pages["band"])
        at, (box, _, _) = next((n, cell) for n, cell in enumerate(cells)
                               if cell[1:] == (popup, "gap_days"))
        opens = [["click", "all-inputs-open"]] if popup else []
        snaps = _run_page_script(tmp_path, pages["band"], [
            *opens, ["snap", "start"], ["point", at], ["snap", "on"], ["unpoint", at], ["snap", "off"],
            ["point", at], ["scroll"], ["snap", "scrolled"],
            ["point", at], ["click", "all-inputs-close"], ["snap", "closed"]])
        shown = {name: [i for i, hidden in snap["hidden"].items()
                        if i.startswith("tip-") and not hidden] for name, snap in snaps.items()}
        assert shown == {"start": [], "on": [box], "off": [], "scrolled": [], "closed": []}
        # Under its cell, and inside the pop-up when the cell is: an open pop-up covers the page
        assert snaps["on"]["placed"][box] == ["40px", "336px"]
        assert snaps["on"]["host"][box] == (popup or "body")

    def test_a_box_the_pop_up_used_comes_back_out_for_a_dot_chart(self, tmp_path, pages):
        page = pages["band"]
        (chart,) = _script_config(page)["tips"]
        box = chart["views"]["interventional"]["tips"][0][0]
        at = next(n for n, cell in enumerate(_described(page))
                  if cell[:2] == (box, "all-inputs"))
        snaps = _run_page_script(tmp_path, page, [
            ["click", "all-inputs-open"], ["point", at], ["snap", "table"],
            ["click", "all-inputs-close"], ["move", chart["chart"], 250, 205], ["snap", "chart"]])
        assert [snaps[name]["host"][box] for name in snaps] == ["all-inputs", "body"]
        assert [snaps[name]["hidden"][box] for name in snaps] == [False, False]

    def test_with_no_chart_library_there_is_no_row_to_point_at(self, tmp_path, pages):
        snaps = _run_page_script(tmp_path, pages["band"], [
            ["move", model_page._SWARM_CHART, 250, 300], ["snap", "after"]], plotly=False)
        assert all(hidden for box, hidden in snaps["after"]["hidden"].items()
                   if box.startswith("tip-"))

    def test_the_script_writes_no_text(self, pages):
        script = re.search(r'<script id="model-page-script">(.*?)</script>', pages["band"],
                           re.S).group(1)
        for word in ("innerHTML", "eval(", "document.write", "textContent", "outerHTML",
                     "Function("):
            assert word not in script, word
        assert "'" not in re.sub(r"'[^']*'", "", script)
        assert script.isascii()


# ─── Never raises ─────────────────────────────────────────────────────────────

def _same(a, b) -> bool:
    """Whether two results hold the same figures all the way down (dataclasses, dicts, frames)."""
    if isinstance(a, pd.DataFrame):
        return isinstance(b, pd.DataFrame) and a.equals(b)
    if dataclasses.is_dataclass(a) and not isinstance(a, type):
        return type(a) is type(b) and all(_same(getattr(a, f.name), getattr(b, f.name))
                                          for f in dataclasses.fields(a))
    if isinstance(a, dict):
        return (isinstance(b, dict) and list(a) == list(b)
                and all(_same(a[k], b[k]) for k in a))
    if isinstance(a, (list, tuple)):
        return (type(a) is type(b) and len(a) == len(b)
                and all(_same(x, y) for x, y in zip(a, b, strict=True)))
    return bool(a == b) or (a != a and b != b)


def _warnings(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records
            if r.levelno >= logging.WARNING and r.getMessage().startswith("Models page:")]


class TestNeverRaises:
    def test_no_results_give_a_page_that_says_so(self, tmp_path, caplog):
        out = tmp_path / "none.html"
        with caplog.at_level(logging.WARNING):
            assert model_page.build_model_page(None, risk_free_rates=None, out_path=out) == out
        text = _visible_text(out.read_text(encoding="utf-8"))
        assert "There are no model results yet, so there is nothing to show." in text
        assert not _warnings(caplog)
        assert "Terms" in text

    def test_a_view_missing_a_column_gives_the_wrong_shape_page(self, tmp_path):
        results = fx.model_results(saved="band")
        del results.views[(fx.MONTHS[1], "all")].metrics["precision"]["Logit"]
        text = _visible_text(_build(tmp_path / "x.html", results))
        assert "do not have the shape this page expects" in text
        assert "Problems found: " in text
        assert "sel-from" not in text

    def test_the_wrong_shape_page_lists_the_first_five_problems_and_how_many_more(
            self, tmp_path, monkeypatch):
        problems = [f"problem {n} <b>&" for n in range(12)]
        monkeypatch.setattr(backtester, "model_results_problems", lambda r: list(problems))
        page = _build(tmp_path / "x.html", fx.model_results())
        items = [unescape(i) for i in re.findall(r"<li>(.*?)</li>", page)]
        assert items == problems[:5] + ["7 more are not listed."]
        assert "Problems found: 12." in _visible_text(page)
        assert "<b>" not in page.split("<main>")[1].split('id="terms"')[0]

    def test_hostile_strings_are_escaped_wherever_they_land(self, tmp_path):
        hostile = '<script>alert(1)</script>&"\'<img src=x onerror=alert(2)>'
        results = fx.model_results(saved="band")
        old = results.saved_name
        results.saved_name = hostile
        for view in results.views.values():
            view.columns = tuple(hostile if c == old else c for c in view.columns)
            for table in view.metrics.values():
                table[hostile] = table.pop(old)
            view.replays[hostile] = view.replays.pop(old)
            view.trades_excluded[hostile] = view.trades_excluded.pop(old)
        for scores in (*results.month_scores.values(), *results.band_scores.values()):
            for table in scores.metrics.values():
                table[hostile] = table.pop(old)
        results.kept_settings["exclude_categories"] = (hostile,)
        results.kept_settings["exclude_tags"] = (hostile,)
        assert not backtester.model_results_problems(results), \
            backtester.model_results_problems(results)
        page = _build(tmp_path / "hostile.html", results)
        assert "<script>alert" not in page and "<img src=x" not in page
        assert "onerror=alert(2)>" not in page.replace("&gt;", "")
        assert page.count("<script") == page.count("</script>")
        # The text shows as text
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
        header = _rows(_blocks(page)[("view", "2026-09-01", "all")].html)[0]
        assert header[-1].parts[0] == hostile

    def test_hostile_reasons_for_a_model_with_no_results_are_escaped(self, tmp_path):
        hostile = '"><script>alert(3)</script>'
        results = fx.model_results(saved="model", trained=("logit", "random_forest"))
        results.not_trained = dict.fromkeys(results.not_trained, hostile)
        assert not backtester.model_results_problems(results)
        page = _build(tmp_path / "hostile2.html", results)
        assert "<script>alert" not in page
        assert "&lt;script&gt;alert(3)&lt;/script&gt;" in page

    def test_a_write_that_fails_leaves_the_earlier_page_and_no_temporary_file(
            self, tmp_path, monkeypatch, caplog):
        out = tmp_path / "model.html"
        _build(out, fx.model_results(saved=None))
        before = out.read_text(encoding="utf-8")

        def refuse(src, dst):
            raise OSError("disk full")
        monkeypatch.setattr(model_page.os, "replace", refuse)
        with caplog.at_level(logging.WARNING):
            assert model_page.build_model_page(fx.model_results(saved="band"),
                                               risk_free_rates=None, out_path=out) is None
        assert out.read_text(encoding="utf-8") == before
        assert sorted(p.name for p in tmp_path.iterdir()) == ["model.html"]
        assert len(_warnings(caplog)) == 1 and "could not be written" in _warnings(caplog)[0]

    def test_a_good_write_leaves_no_temporary_file_and_a_second_build_overwrites(self, tmp_path):
        out = tmp_path / "model.html"
        first = _build(out, fx.model_results(saved=None))
        second = _build(out, fx.model_results(saved="band"))
        assert first != second and fx.BAND_NAME in second and fx.BAND_NAME not in first
        assert sorted(p.name for p in tmp_path.iterdir()) == ["model.html"]

    def test_the_temporary_file_is_named_as_gitignore_expects(self, tmp_path, monkeypatch):
        seen = []
        real = os.replace

        def spy(src, dst):
            seen.append(Path(src).name)
            real(src, dst)
        monkeypatch.setattr(model_page.os, "replace", spy)
        _build(tmp_path / "model_dashboard.html", None)
        assert seen == [f".model_dashboard.html.{os.getpid()}.tmp"]

    def test_the_page_keeps_the_saved_settings_it_was_given_near_its_start(self, tmp_path):
        # The live dashboard reads them back with its own reader, from the first bytes alone
        used = {"exclude_tags": 'A "quoted" <tag> & more', "interval_discount": "0.5"}
        results = fx.model_results(saved="band")
        for given in (used, None):
            out = tmp_path / "s.html"
            assert model_page.build_model_page(results, risk_free_rates=None, out_path=out,
                                               settings_used=given) == out
            assert live_dashboard._page_settings(out) == {
                "read_on": model_page._full_day_text(results.saved_read_on), "settings": given}
        assert out.read_text(encoding="utf-8").index(config.MODEL_PAGE_SETTINGS_META) < 200

    def test_a_page_with_no_results_has_no_settings_to_compare(self, tmp_path):
        out = tmp_path / "s.html"
        model_page.build_model_page(None, risk_free_rates=None, out_path=out,
                                    settings_used={"interval_discount": "0.5"})
        assert live_dashboard._page_settings(out) is None

    def test_a_section_that_fails_is_named_and_the_rest_still_draw(self, tmp_path, monkeypatch,
                                                                  caplog):
        def boom(ctx, reg):
            raise ValueError("this section broke\nsecond line")
        extra = model_page._Section("extra", "Extra <section>", lambda ctx, reg: "<p>ok</p>",
                                    False, True)
        broken = model_page._Section(model_page.SEC_COMPARE, model_page.HEADING_COMPARE, boom,
                                     False, True)
        monkeypatch.setattr(model_page, "_SECTIONS", (broken, extra))
        with caplog.at_level(logging.WARNING):
            page = _build(tmp_path / "x.html", fx.model_results())
        text = _visible_text(page)
        assert ("The Models and your saved settings section could not be built "
                "(ValueError: this section broke).") in text
        assert "<p>ok</p>" in page and "<h2>Extra &lt;section&gt;</h2>" in page
        assert "second line" not in page
        assert "model-page-script" not in page
        assert any("the Models and your saved settings section could not be built" in m
                   for m in _warnings(caplog))

    def test_a_failing_section_registers_none_of_its_views(self, tmp_path, monkeypatch):
        def half(ctx, reg):
            reg.panel(["sel-x"], [{"div": "x", "use": [0], "key": ["a"], "charts": []}])
            raise RuntimeError("late")
        monkeypatch.setattr(model_page, "_SECTIONS", (
            model_page._Section("compare", "Models", half, False, True),))
        page = _build(tmp_path / "x.html", fx.model_results())
        assert "model-page-script" not in page and "sel-x" not in page

    def test_the_input_is_not_changed(self, tmp_path):
        results = fx.model_results(saved="band")
        before = copy.deepcopy(results)
        _build(tmp_path / "x.html", results, rates=RATES)
        assert _same(results, before)
        assert not backtester.model_results_problems(results)

    def test_a_failure_in_the_whole_build_gives_a_page_that_says_so(self, tmp_path, monkeypatch,
                                                                    caplog):
        def boom(*_args):
            raise RuntimeError("nothing works")
        monkeypatch.setattr(model_page, "_render", boom)
        with caplog.at_level(logging.WARNING):
            page = _build(tmp_path / "x.html", fx.model_results())
        assert "The page could not be put together (RuntimeError: nothing works)." in \
            _visible_text(page)
        assert len(_warnings(caplog)) == 1


# ─── Results some of whose models are newer than the rest ─────────────────────

_NEWER = "Neural network retrained December 26. Everything else is from the full run of December 25."


class TestModelsBroughtUpToDate:
    """A page whose results were brought up to date says so at the top, and
    never marks a newer version of the saved model as the one those settings trade."""

    @staticmethod
    def _page(tmp_path, saved: str, **options) -> str:
        """A page of results, built with the options of a saved run that was updated."""
        out = tmp_path / "x.html"
        assert model_page.build_model_page(fx.model_results(saved=saved), risk_free_rates=None,
                                           out_path=out, **options) == out
        return out.read_text(encoding="utf-8")

    def test_the_line_stands_above_every_figure_and_only_when_there_is_one(self, tmp_path):
        without = self._page(tmp_path, "band")
        page = self._page(tmp_path, "band", note=_NEWER)
        line = f'<p class="note">{_NEWER}</p>'
        assert page.count(line) == 1 and page.replace(line, "") == without
        text = _visible_text(page)
        assert text.index(_NEWER) < text.index("Models and your saved settings")

    @pytest.mark.parametrize("saved", ["model", "my_rules"])
    def test_an_older_saved_model_is_never_marked_saved(self, tmp_path, saved):
        usual = self._page(tmp_path, saved)
        page = self._page(tmp_path, saved, live_model_older=True)
        # Every place the usual page has the mark (tables, charts and the
        # tables under the saved settings' own rules) says older instead
        marks = usual.count("XGBoost (saved)")
        assert marks > 0 and "XGBoost (saved)" not in page
        assert page.count("XGBoost (older version saved)") == marks
        lines = usual.count(model_page.SAVED_TRADES_MODEL)
        assert lines > 0 and model_page.SAVED_TRADES_MODEL not in page
        assert page.count("Your saved settings, read Dec 17, trade an older version<") == lines

    @pytest.mark.parametrize("saved", ["model", "my_rules"])
    def test_the_sentence_under_every_table_says_so_too(self, tmp_path, saved):
        usual = unescape(self._page(tmp_path, saved))
        page = unescape(self._page(tmp_path, saved, live_model_older=True))
        usual_notes = [note.format(model="XGBoost") for note in (
            model_page.SAVED_MODEL_NOTE, model_page.SAVED_RULES_NOTE,
            model_page.SAVED_RULES_NOTE_HERE)]
        said = sum(usual.count(note) for note in usual_notes)
        assert said > 0 and not any(note in page for note in usual_notes)
        assert page.count(model_page.OLDER_MODEL_NOTE.format(day="Dec 17", model="XGBoost")) == said


# ─── Training choices ─────────────────────────────────────────────────────────

_STALE = "These results are out of date"


class TestTrainingChoices:
    """The page sets how its models were trained beside today's settings, and
    warns at the top when they differ."""

    @staticmethod
    def _choices(page: str) -> list[list[str]]:
        """The rows of the choices table, without its header."""
        return [[cell.text for cell in row]
                for row in _tables(_section(page, "choices"))[0][1:]]

    def test_results_trained_as_config_is_now_carry_no_warning(self, pages):
        assert self._choices(pages["band"]) == [
            ["Starts from", "Nothing", "Nothing"],
            ["Calibrated on", "Newest events", "Newest events"],
            ["Model settings", "Standard", "Standard"],
            ["Input columns", "As stored", "As stored"],
            ["Training rows", "Every hour equal", "Every hour equal"],
            ["Average of the four pair models", "Off", "Off"]]
        assert _STALE not in _visible_text(pages["band"])

    @pytest.mark.parametrize("name, value, row, then, now", [
        ("MODEL_PRICE_START", True, "Starts from", "Nothing", "Kalshi's price"),
        ("MODEL_CALIBRATION", "all_events", "Calibrated on", "Newest events", "Every event"),
        ("MODEL_ROW_WEIGHTS", "pair_planned", "Training rows", "Every hour equal",
         "One vote a pair"),
        ("MODEL_RESHAPED_INPUTS", True, "Input columns", "As stored", "Reshaped"),
        ("MODEL_EQUAL_AVERAGE", True, "Average of the four pair models", "Off", "On")])
    def test_each_setting_changed_since_is_shown_and_warned_about(
            self, tmp_path, monkeypatch, name, value, row, then, now):
        monkeypatch.setattr(config, name, value)
        page = _build(tmp_path / "x.html", fx.model_results(saved="band"))
        assert [one for one in self._choices(page) if one[1] != one[2]] == [[row, then, now]]
        text = _visible_text(page)
        assert f"models were trained: {row}, was “{then}”, now “{now}”. Run the command "\
            "under Training choices" in text
        # Above every figure
        assert text.index(_STALE) < text.index("Models and your saved settings")

    def test_settings_are_picked_each_month_only_with_the_price_start_and_every_event(
            self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "MODEL_PRICE_START", True)
        monkeypatch.setattr(config, "MODEL_CALIBRATION", "all_events")
        results = fx.model_results(saved="band")
        results.changes = ("price_start", "all_events")
        page = _build(tmp_path / "x.html", results)
        assert ["Model settings", "Picked each month", "Picked each month"] in self._choices(page)
        assert _STALE not in _visible_text(page)
        # Sized to events, the settings are fixed and nothing is picked
        monkeypatch.setattr(config, "MODEL_SIZED_TO_EVENTS", True)
        assert ["Model settings", "Picked each month", "Simpler, for few events"] in (
            self._choices(_build(tmp_path / "y.html", results)))

    def test_settings_sized_to_events_bring_their_own_row_weights(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "MODEL_SIZED_TO_EVENTS", True)
        monkeypatch.setattr(config, "MODEL_ROW_WEIGHTS", "pair_event")
        results = fx.model_results(saved="band")
        page = _build(tmp_path / "x.html", results)
        assert [one for one in self._choices(page) if one[1] != one[2]] == [
            ["Model settings", "Standard", "Simpler, for few events"],
            ["Training rows", "Every hour equal", "One vote a pair"]]
        # Trained that way too, there is nothing to warn about
        results.changes = ("sized_to_events",)
        assert _STALE not in _visible_text(_build(tmp_path / "y.html", results))

    def test_the_command_that_trains_only_what_changed_is_shown_to_copy(self, pages):
        section = _section(pages["band"], "choices")
        assert (f'<pre class="command">{config.NEW_MODELS_COMMAND}</pre>') in section
        assert model_page.CHOICES_COMMAND in [unescape(note) for note in _notes(section)]
        # One click selects the whole line
        assert ".command {" in pages["band"] and "user-select: all" in pages["band"]

    def test_every_row_weight_has_its_words(self):
        assert tuple(config.MODEL_ROW_WEIGHT_NOTES) == config.MODEL_ROW_WEIGHT_CHOICES
        assert tuple(model_page.CHOICES_ROW_LABELS) == config.MODEL_ROW_WEIGHT_CHOICES

    def test_a_page_with_no_tested_month_has_no_warning(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "MODEL_PRICE_START", True)
        page = _build(tmp_path / "x.html", fx.model_results(saved="band", trained=()))
        assert _STALE not in _visible_text(page) and 'id="sec-choices"' not in page


# ─── The accuracy test's reports ──────────────────────────────────────────────

_REPORT = """# Did it <work>?

> **Note:** made-up <i>figures</i>.

**It does <i>not</i> pass.** Keep the <i>simple</i> rule.

- Rule one, `--average`.
- Rule <i>two</i>.

## On the purchases

| Forecast | Log loss |
| --- | --- |
| Kalshi's price | 0.7000 |
| Made <b>up</b> | 0.6900 |

The end."""


class TestAccuracyTests:
    """The page shows every report in the folder it is given, newest first."""

    @staticmethod
    def _page(tmp_path, reports, **given) -> str:
        """Build a page that reads its reports from `reports`."""
        out = tmp_path / "page.html"
        assert model_page.build_model_page(fx.model_results(saved="band", **given),
                                           risk_free_rates=None, out_path=out,
                                           reports_dir=reports) == out
        return out.read_text(encoding="utf-8")

    @staticmethod
    def _write(folder, name: str, text: str, day: datetime) -> None:
        """Write one report as if on `day`."""
        folder.mkdir(exist_ok=True)
        (folder / name).write_text(text, encoding="utf-8")
        os.utime(folder / name, (day.timestamp(), day.timestamp()))

    def test_no_folder_and_an_empty_one_both_say_no_test_was_run(self, tmp_path, pages):
        (tmp_path / "empty").mkdir()
        for page in (pages["band"], self._page(tmp_path, tmp_path / "missing"),
                     self._page(tmp_path, tmp_path / "empty")):
            assert _notes(_section(page, "tests")) == [model_page.TESTS_EMPTY]

    def test_a_report_is_drawn_whole_and_escaped(self, tmp_path):
        folder = tmp_path / "reports"
        # Still December 23 in the bot's own time zone, Pacific
        self._write(folder, "one.md", _REPORT, datetime(2026, 12, 24, 3, tzinfo=UTC))
        section = _section(self._page(tmp_path, folder), "tests")
        summary = re.search(r"<summary>(.*?)</summary>", section).group(1)
        assert "Did it &lt;work&gt;?" in summary and "Written Dec 23, 2026" in summary
        assert "<strong>It does &lt;i&gt;not&lt;/i&gt; pass.</strong>" in summary
        assert '<p class="warn"><strong>Note:</strong> made-up &lt;i&gt;figures&lt;/i&gt;.</p>' in section
        assert "<li>Rule one, <code>--average</code>.</li><li>Rule &lt;i&gt;two&lt;/i&gt;.</li>" in section
        assert "<h3>On the purchases</h3>" in section and "<p>The end.</p>" in section
        assert [[cell.text for cell in row] for row in _tables(section)[0]] == [
            ["Forecast", "Log loss"], ["Kalshi's price", "0.7000"], ["Made <b>up</b>", "0.6900"]]
        assert "<b>" not in section and "<i>" not in section and "---" not in section

    def test_a_list_and_a_table_side_by_side_are_kept_apart(self):
        drawn = model_page._report_html(
            ["- One", "| A |", "| --- |", "| 1 |", "- Two", "Text"])
        kinds = re.findall(r"<(ul|table|p)\b", drawn)
        assert kinds == ["ul", "table", "ul", "p"]
        assert "<li>One</li></ul>" in drawn and "<li>Two</li></ul>" in drawn

    def test_the_newest_comes_first_and_only_it_starts_open(self, tmp_path):
        folder = tmp_path / "reports"
        self._write(folder, "a.md", "# Older\n\nText.", datetime(2026, 12, 1, tzinfo=UTC))
        self._write(folder, "b.md", "# Newer\n\nText.", datetime(2026, 12, 2, tzinfo=UTC))
        # The test's other files hold the user's own settings, and never show
        self._write(folder, "settings.json", "private", datetime(2026, 12, 3, tzinfo=UTC))
        page = self._page(tmp_path, folder)
        assert re.findall(r"<details( open)?><summary>(\w+)", page) == [
            (" open", "Newer"), ("", "Older")]
        assert "private" not in page

    def test_a_report_that_cannot_be_read_leaves_the_others(self, tmp_path):
        folder = tmp_path / "reports"
        self._write(folder, "good.md", "# Good", datetime(2026, 12, 1, tzinfo=UTC))
        (folder / "bad.md").write_bytes(b"\xff\xfe\xff")
        section = _section(self._page(tmp_path, folder), "tests")
        assert "The report bad.md could not be read (UnicodeDecodeError" in _visible_text(section)
        assert "Good" in section

    def test_a_report_that_has_gone_leaves_the_others(self, tmp_path):
        folder = tmp_path / "reports"
        self._write(folder, "good.md", "# Good", datetime(2026, 12, 1, tzinfo=UTC))
        # As if removed just after the folder was listed; and a folder named like a report
        (folder / "gone.md").symlink_to(folder / "nothing")
        (folder / "folder.md").mkdir()
        (folder / "._good.md").write_bytes(b"\xff")
        section = _section(self._page(tmp_path, folder), "tests")
        assert "Good" in section and "could not be built" not in section
        assert "The report gone.md could not be read (FileNotFoundError" in section
        assert "The report folder.md could not be read (IsADirectoryError" in section
        assert "._good.md" not in section

    def test_a_folder_that_cannot_be_listed_is_not_called_empty(self, tmp_path):
        (tmp_path / "file").write_text("not a folder", encoding="utf-8")
        section = _section(self._page(tmp_path, tmp_path / "file"), "tests")
        assert "folder could not be read (NotADirectoryError" in section
        assert model_page.TESTS_EMPTY not in section

    def test_reports_show_even_when_no_month_was_tested(self, tmp_path):
        folder = tmp_path / "reports"
        self._write(folder, "one.md", _REPORT, datetime(2026, 12, 24, tzinfo=UTC))
        assert "Rule one," in _section(self._page(tmp_path, folder, trained=()), "tests")


# ─── Isolation ────────────────────────────────────────────────────────────────

class TestIsolation:
    _ORDER_PATH = {"trader", "main", "scheduler", "seller", "run_lock", "defaults_server",
                   "v2_probe", "live_dashboard", "live_portfolio", "scanner", "strategy",
                   "auth", "reporter", "_http", "historical", "market_details", "depth_model",
                   "eda", "pair_page", "pair_db", "backtest"}

    @staticmethod
    def _tree():
        return ast.parse(Path(model_page.__file__).read_text(encoding="utf-8"))

    @staticmethod
    def _names(node):
        """The module names one import statement brings in."""
        if isinstance(node, ast.Import):
            return [alias.name for alias in node.names]
        if node.level:
            return [alias.name for alias in node.names]
        return [node.module or ""]

    def test_module_level_imports_are_the_stdlib_and_eight_project_modules(self):
        project, others = set(), set()
        for node in self._tree().body:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                for name in self._names(node):
                    if isinstance(node, ast.ImportFrom) and node.level:
                        project.add(name)
                    else:
                        others.add(name.split(".")[0])
        assert project == {"backtester", "config", "dashboard", "event_types", "glossary",
                           "input_definitions", "pair_features", "treasury"}
        assert others <= set(sys.stdlib_module_names), others
        assert not project & self._ORDER_PATH

    def test_function_level_imports_are_only_the_chart_library(self):
        found = {}
        for func in ast.walk(self._tree()):
            if isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
                names = {n for node in ast.walk(func) if isinstance(node, (ast.Import, ast.ImportFrom))
                         for n in self._names(node)}
                if names:
                    found[func.name] = names
        assert found == {"_plotly": {"plotly.graph_objects"}}

    def test_no_order_path_module_is_named_in_any_import(self):
        named = set()
        for node in ast.walk(self._tree()):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                named.update(n.split(".")[-1] for n in self._names(node))
                if isinstance(node, ast.ImportFrom) and node.module:
                    named.add(node.module.split(".")[-1])
        assert not named & self._ORDER_PATH, named & self._ORDER_PATH

    def test_it_loads_no_module_by_a_name_it_builds_at_run_time(self):
        # An import statement is what the pins above read, so a module brought in by
        # __import__, importlib, eval or exec would pass them: none is used
        found = set()
        for node in ast.walk(self._tree()):
            if isinstance(node, ast.Name) and node.id in {"__import__", "importlib", "eval",
                                                          "exec", "import_module"}:
                found.add(node.id)
            if isinstance(node, ast.Attribute) and node.attr in {"import_module", "__import__"}:
                found.add(node.attr)
        assert not found, found

    def test_it_reads_no_trading_state_and_writes_only_its_own_page(self):
        text = Path(model_page.__file__).read_text(encoding="utf-8")
        for word in ("live_defaults", "secrets.json", "pair_data.sqlite", "backtest_cache",
                     "requests", "urllib", "subprocess", "socket"):
            assert word not in text, word

    def test_importing_it_loads_no_module_that_places_orders_or_trains_a_model(self):
        # backtester and dashboard are imported at module level, and they bring
        # scanner, strategy, plotly and yfinance with them; the point here is that
        # nothing that sends orders, serves a dashboard or trains a model comes too
        root = str(Path(model_page.__file__).parent.parent)
        code = (f"import sys; sys.path.insert(0, {root!r}); import kalshi_betting.model_page; "
                "banned = ('trader', 'main', 'scheduler', 'seller', 'run_lock', "
                "'defaults_server', 'v2_probe', 'live_dashboard', 'live_portfolio', 'eda', "
                "'pair_page'); "
                "bad = [m for m in sys.modules if m.startswith('kalshi_betting.') and "
                "m.split('.')[1] in banned]; "
                "bad += [m for m in ('sklearn', 'xgboost', 'joblib', 'torch') if m in sys.modules]; "
                "print(bad); sys.exit(1 if bad else 0)")
        done = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True,
                              text=True)
        assert done.returncode == 0, done.stdout + done.stderr

    def test_only_the_backtest_and_its_update_may_import_it(self):
        package = Path(model_page.__file__).parent
        importers = set()
        for path in package.glob("*.py"):
            if path.name == "model_page.py":
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                named = self._names(node) if isinstance(node, (ast.Import, ast.ImportFrom)) else []
                if isinstance(node, ast.ImportFrom) and node.module:
                    named = [*named, node.module]
                if any(name.split(".")[-1] == "model_page" for name in named):
                    importers.add(path.name)
        # The backtest builds the page after each run; its update for changed models
        # asks whether the page it built shows everything. No other module imports it
        assert importers == {"backtest.py", "new_models.py"}, importers


# ─── Files and constants ──────────────────────────────────────────────────────

class TestFiles:
    def test_the_backtest_tab_s_model_replays_change_nothing_on_the_page(self, tmp_path):
        # The results also hold the Backtest tab's model replays (cap_replays
        # and held_rebalance), which this page never reads: it builds the
        # same page from results with them as from results without
        for saved in fx.SAVED_CHOICES:
            filled = fx.model_results(saved=saved)
            assert filled.cap_replays and filled.held_rebalance is not None
            bare = fx.model_results(saved=saved, cap_replays=False)
            assert bare.cap_replays is None
            assert (_build(tmp_path / f"filled-{saved}.html", filled, rates=RATES)
                    == _build(tmp_path / f"bare-{saved}.html", bare, rates=RATES))

    def test_the_config_constant(self):
        assert config.MODEL_PAGE_FILENAME == "model_dashboard.html"
        assert Path(config.MODEL_PAGE_FILENAME).suffix == ".html"
        assert config.MODEL_PAGE_FILENAME not in (config.EDA_DASHBOARD_FILENAME,
                                                  config.DASHBOARD_FILENAME)

    def test_git_ignores_the_page_and_the_file_a_stopped_build_leaves(self):
        git = shutil.which("git")
        if git is None:
            pytest.skip("git is not installed")
        root = str(config.PROJECT_ROOT)
        name = config.MODEL_PAGE_FILENAME
        for path in (name, f".{name}.12345.tmp"):
            done = subprocess.run([git, "check-ignore", "-q", "--no-index", path], cwd=root,
                                  capture_output=True)
            assert done.returncode == 0, path
        # And a name it must not hide
        done = subprocess.run([git, "check-ignore", "-q", "--no-index", "model_page.py"],
                              cwd=root, capture_output=True)
        assert done.returncode == 1
