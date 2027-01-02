"""Tests for live_dashboard.py: what the Portfolio tab shows (payload), the
tab page's server (one read of the account at a time, refusals of every
request not from its own page), the backtest page's server (the page and its
chunk files, and nothing outside them, the Data page at /eda/, the Pairs page
at /pairs/ and the Models page at /models/), the socket side, main()'s start
and its reuse of a running dashboard, the page's script (run under
tests/js/live_harness.js with node or jsc, skipping without either), including
the Trading and Run tabs (the frames that show the live-defaults server's
pages and the messages those pages and the backtest page send), the checks
that the tab page and the live-defaults server name each other alike (the one
place these tests read defaults_server), and the rules that keep the dashboard
read-only and away from the order path.

All offline: the Kalshi client is never built for real (historical's builder
and live_portfolio's view are replaced), servers bind loopback ports the
operating system chooses and are closed again, and the browser is replaced.
"""
import ast
import dataclasses
import errno
import hashlib
import html
import http.client
import importlib
import inspect
import io
import json
import logging
import os
import pkgutil
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from base64 import b64encode
from collections import Counter
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from email.utils import formatdate
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from kalshi_python_sync.exceptions import ApiException

import kalshi_betting
from kalshi_betting import (
    config,
    defaults_server,
    historical,
    live_dashboard,
    live_portfolio,
    model_page,
    treasury,
)
from kalshi_betting.live_dashboard import (
    CASH,
    MORE_CATEGORIES,
    BacktestApp,
    PageApp,
    _Request,
    _Response,
    payload,
)
from kalshi_betting.live_portfolio import (
    BY_SPREAD,
    BY_TAG,
    INTEREST_CREDIT,
    NOT_RECORDED,
    OTHER_BETS,
    CashCheck,
    Credit,
    GroupReturn,
    History,
    Holding,
    LiveView,
    PeriodStats,
)

from .test_scheduler import _host_zone

D = Decimal
PAGE_HOST = f"127.0.0.1:{config.LIVE_DASHBOARD_PORT}"
BACKTEST_HOST = f"127.0.0.1:{config.LIVE_BACKTEST_PORT}"
# A read of the account at 01:23 PDT on Oct 8, and the bot's first fill
READ = datetime(2026, 10, 8, 8, 23, tzinfo=UTC)
START = datetime(2026, 9, 28, 6, 30, tzinfo=UTC)
# The page script's own request header, as config names it
LIVE_HEADER = {config.LIVE_DASHBOARD_REQUEST_HEADER: "1"}


# ---- views built from Decimal fixtures ------------------------------------------

def _times() -> tuple[datetime, ...]:
    """The moments a history from START to READ is valued at."""
    return (START, *live_portfolio.day_ends(START, READ), READ)


def _history(groups: dict[str, float], cash: float = 100.0) -> History:
    """
    A history in which each group starts at its value and gains 1% a moment, and the cash stays put.

    The groups first appear in the order given, a minute apart (one change
    each, moving no cash), which is the order live_portfolio lists them in.

    Args:
        groups (dict[str, float]): Each group's value at the start.
        cash (float): The cash at every moment.

    Returns:
        History: The history (no cash in or out by any group, no deposit).
    """
    times = _times()
    value = {g: tuple(start * 1.01 ** i for i in range(len(times))) for g, start in groups.items()}
    zeros = tuple(0.0 for _ in times)
    steps = {g: ((START + timedelta(minutes=i + 1), 0.0),) for i, g in enumerate(groups)}
    return History(times, tuple(cash for _ in times), value, dict.fromkeys(groups, zeros),
                   dict.fromkeys(groups, zeros), steps, zeros)


def _holding(ticker, group, side="yes", contracts="10", price="0.45", cost="3.07",
             subtitle="") -> Holding:
    """One holding, its value contracts × price."""
    count = D(contracts)
    worth = None if price is None else count * D(price)
    return Holding(ticker, f"Will {ticker}?", group, side, count,
                   None if price is None else D(price),
                   worth if worth is not None else D(cost), D(cost), subtitle)


def _view(groups: dict[str, float] | None = None, *, holdings=None, warnings=(),
          history=True, tags=None, spreads=None, **changes) -> LiveView:
    """
    A LiveView as build_live_view returns one, its periods worked out by live_portfolio itself.

    Args:
        groups (dict[str, float] | None): Each group's value at the start;
            None is Crypto, Climate and Other bets.
        holdings: The holdings; None is one per group.
        warnings: The view's warnings.
        history (bool): False for a view from before the bot's first trade.
        tags (dict[str, float] | None): Each tag's value at the start; None is BTC, Rain and
            Other bets.
        spreads (dict[str, float] | None): Each mid-spread group's likewise; None is two
            bands and Other bets.
        **changes: Any other field.

    Returns:
        LiveView: The view.
    """
    groups = {"Crypto": 20.0, "Climate": 10.0, OTHER_BETS: 5.0} if groups is None else groups
    held = (tuple(_holding(f"T{i}", g) for i, g in enumerate(groups))
            if holdings is None else tuple(holdings))
    hist = _history(groups) if history else None
    periods = None if hist is None else tuple(
        live_portfolio.period_stats(hist, [], None, label, months, days)
        for label, months, days in config.LIVE_DASHBOARD_PERIODS)
    order = live_portfolio._group_order(hist, list(held))
    tags = {"BTC": 20.0, "Rain": 10.0, OTHER_BETS: 5.0} if tags is None else tags
    spreads = ({"60–70%": 12.0, "20–30%": 18.0, OTHER_BETS: 5.0} if spreads is None
               else spreads)
    splits = () if periods is None else tuple(
        live_portfolio._breakdown(key, _history(split), periods)
        for key, split in ((BY_TAG, tags), (BY_SPREAD, spreads)))
    view = LiveView(READ, D("90.9050"), D("12.25"), held, order, hist, periods, (),
                    CashCheck(22, 22, D("0.0075"), ()), None, False, tuple(warnings),
                    breakdowns=splits)
    return dataclasses.replace(view, **changes)


def _with_returns(view: LiveView) -> LiveView:
    """
    The view with a return for its first holding in every period: period i gained $(i + 1).

    Each period's weights are set so its return is (i + 1) / 10, so the
    holdings table differs from one period to the next.
    """
    h = view.holdings[0]
    periods = tuple(dataclasses.replace(p, holdings=(live_portfolio.HoldingReturn(
        h.ticker, h.group, h.side, D(i + 1), D(i + 1), D(10)),))
        for i, p in enumerate(view.periods))
    return dataclasses.replace(view, periods=periods)


def _stats(**changes) -> PeriodStats:
    """One period's figures, set by hand."""
    stats = PeriodStats("All", START, READ, 0.123, 4.56, 1.234, 2.5, 9, 0.05, -0.02,
                        D("312"), 41, D("247"), (GroupReturn("Crypto", 4.56, 37.08, 0.123),))
    return dataclasses.replace(stats, **changes)


# ---- payload -----------------------------------------------------------------------

class TestCards:
    """The seven cards' text, color and tooltip."""

    def test_each_card_is_formatted_and_colored_by_its_sign(self):
        cards = live_dashboard._cards(_stats(), D("102.3850"))
        assert list(cards) == [key for key, _ in live_dashboard.CARD_LABELS]
        assert {k: (c["text"], c["tone"]) for k, c in cards.items()} == {
            "value": ("$102.39", "flat"), "return": ("+12.3%", "up"), "pnl": ("+$4.56", "up"), "sharpe": ("1.23", "up"),
            "sortino": ("2.50", "up"), "mean": ("+5.0%", "up"), "median": ("-2.0%", "down")}
        assert "9 whole days" in cards["sharpe"]["title"]
        assert "312 contract pairs" in cards["mean"]["title"]
        # The span, without parentheses inside the sentence's own
        assert cards["return"]["title"].endswith(
            "with deposits and withdrawals taken out, over Sep 28 – Oct 8, 2026, 10 days")
        assert cards["pnl"]["title"].endswith(
            "interest and rewards Kalshi paid in count as profit")

    def test_losses_and_missing_figures(self):
        cards = live_dashboard._cards(_stats(
            total_return=-0.0412, pnl=-4.56, sharpe=None, sortino=-0.5, whole_days=1,
            mean_trade=None, median_trade=None, purchases=0, pairs=D(0)), D(0))
        assert {k: (c["text"], c["tone"]) for k, c in cards.items()} == {
            "value": ("$0.00", "flat"), "return": ("-4.1%", "down"), "pnl": ("-$4.56", "down"), "sharpe": ("—", "flat"),
            "sortino": ("-0.50", "down"), "mean": ("—", "flat"), "median": ("—", "flat")}
        assert "needs at least 2 whole days" in cards["sharpe"]["title"]
        assert "this period has 1 whole day" in cards["sharpe"]["title"]
        assert cards["mean"]["title"] == "The bot bought no contract pair in this period"

    @pytest.mark.parametrize("least, shown", [(9, True), (10, False)])
    def test_the_ratio_minimum_is_one_setting(self, monkeypatch, least, shown):
        # The figure (live_portfolio) and its card's tooltip read one setting
        monkeypatch.setattr(config, "LIVE_RATIO_MIN_WHOLE_DAYS", least)
        stats = _view().periods[0]
        assert stats.whole_days == 9
        assert (stats.sharpe is not None, stats.sortino is not None) == (shown, shown)
        title = live_dashboard._cards(stats, D(100))["sharpe"]["title"]
        if shown:
            assert title.endswith("; over 9 whole days")
        else:
            assert title.endswith("needs at least 10 whole days (one daily close to the next); "
                                  "this period has 9 whole days")

    def test_a_figure_that_rounds_to_zero_is_not_colored(self):
        cards = live_dashboard._cards(_stats(total_return=-0.00004, pnl=0.004, sharpe=-0.001),
                                      D(100))
        assert (cards["return"]["text"], cards["return"]["tone"]) == ("0.0%", "flat")
        assert (cards["pnl"]["text"], cards["pnl"]["tone"]) == ("$0.00", "flat")
        assert (cards["sharpe"]["text"], cards["sharpe"]["tone"]) == ("0.00", "flat")

    def test_the_trades_note(self):
        assert live_dashboard._trades_note(_stats()) == (
            "312 contract pairs in 41 purchases (247 still open) · Sharpe and Sortino use "
            "9 whole days")
        assert live_dashboard._trades_note(_stats(pairs=D(1), purchases=1, open_pairs=D(0),
                                                  whole_days=1)) == (
            "1 contract pair in 1 purchase (0 still open) · Sharpe and Sortino use 1 whole day")
        assert live_dashboard._trades_note(_stats(pairs=D(0), purchases=0, open_pairs=D(0))) == (
            "No bot purchase in this period · Sharpe and Sortino use 9 whole days")

    def test_cards_and_tones_per_period(self):
        out = payload(_view())
        assert [p["label"] for p in out["periods"]] == [
            label for label, _, _ in config.LIVE_DASHBOARD_PERIODS]
        view = _view()
        for stats, period in zip(view.periods, out["periods"], strict=True):
            # Every period's value card is the holdings table's Total: cash plus holdings
            assert period["cards"] == live_dashboard._cards(stats,
                                                            view.cash + view.holdings_value)
            assert period["cards"]["value"]["text"] == out["holdings"]["foot"][-1]["cells"][4]
            assert period["trades"] == live_dashboard._trades_note(stats)
            assert period["range"] == [live_dashboard._chart_time(stats.first),
                                       live_dashboard._chart_time(stats.last)]
        # Every value gains 1% a moment, so every period's return is a gain
        assert out["periods"][0]["cards"]["return"]["tone"] == "up"
        # A 1M period over a 10-day history is the whole history
        labels = [p["label"] for p in out["periods"]]
        assert out["periods"][labels.index("1M")]["note"] == out["periods"][0]["note"] == (
            "Sep 28 – Oct 8, 2026 (10 days)")


class TestFormats:
    def test_money_and_prices(self):
        assert live_dashboard._money(D("1234.5")) == "$1,234.50"
        assert live_dashboard._signed_money(-0.004) == "$0.00"
        assert live_dashboard._signed_money(1234.567) == "+$1,234.57"
        assert live_dashboard._price(D("0.45")) == "$0.45"
        assert live_dashboard._price(D("0.455")) == "$0.455"
        assert live_dashboard._price(D("0.0001")) == "$0.0001"
        assert live_dashboard._price(D("1")) == "$1.00"
        assert live_dashboard._price(None) == "—"

    def test_range_notes(self):
        note = live_dashboard._range_note
        assert note(START, READ) == "Sep 28 – Oct 8, 2026 (10 days)"
        assert note(READ - timedelta(hours=3), READ) == "Oct 8, 2026 (under a day)"
        new_year = datetime(2027, 1, 2, 12, tzinfo=UTC)
        assert note(datetime(2026, 12, 31, 12, tzinfo=UTC), new_year) == (
            "Dec 31, 2026 – Jan 2, 2027 (2 days)")
        assert note(READ - timedelta(days=1), READ) == "Oct 7 – Oct 8, 2026 (1 day)"

    def test_the_chart_reads_new_york_wall_time(self):
        # A daily close is midnight in New York, so it sits on the day's line
        close = live_portfolio.day_ends(START, READ)[0]
        assert live_dashboard._chart_time(close) == "2026-09-29 00:00:00"

    def test_the_read_time_is_this_computer_s(self):
        with _host_zone("America/Los_Angeles"):
            assert live_dashboard._read_text(READ) == "Read from Kalshi Oct 8, 01:23 PDT"
            assert payload(_view())["stale"] == "Still showing the read from Oct 8, 01:23 PDT"

    def test_a_wait_in_words(self):
        assert live_dashboard._duration_words(300) == "5 minutes"
        assert live_dashboard._duration_words(30) == "30 seconds"
        assert live_dashboard._duration_words(1) == "1 second"


class TestArea:
    def test_bands_run_cash_first_and_other_bets_last_and_add_up(self):
        view = _view()
        area = payload(view)["breakdowns"][0]["area"]
        stacked = [t for t in area["data"] if "stackgroup" in t]
        assert [t["name"] for t in stacked] == [CASH, "Crypto", "Climate", OTHER_BETS]
        for i in range(len(view.history.times)):
            assert sum(t["y"][i] for t in stacked) == pytest.approx(view.history.total(i))
        assert all(t["stackgroup"] == "one" for t in stacked)
        # A 2-pixel gap in the surface color between bands; each band its own color
        assert {(t["line"]["color"], t["line"]["width"]) for t in stacked} == {
            (live_dashboard._SURFACE, 2)}
        assert [t["fillcolor"] for t in stacked] == ["#c3c2b7", "#2a78d6", "#eb6834", "#4a3aa7"]
        # The hover also shows the account's total, from a line drawn in no width
        total = area["data"][-1]
        assert area["data"][:-1] == stacked and total["name"] == "Total"
        assert total["y"] == pytest.approx([view.history.total(i)
                                            for i in range(len(view.history.times))])
        assert (total["showlegend"], total["line"]["width"], "stackgroup" in total) == (
            False, 0, False)
        layout = area["layout"]
        assert layout["hovermode"] == "x unified"
        # One set of range controls: the period buttons above, the slider below
        assert "rangeselector" not in layout["xaxis"]
        assert layout["xaxis"]["rangeslider"]["visible"] is True
        assert layout["yaxis"]["tickformat"] == ",.2~f"
        # The legend lists the bands as they stack, the top band first
        assert layout["legend"]["traceorder"] == "reversed"
        assert area["data"][0]["x"][0] == live_dashboard._chart_time(START)

    def test_eight_categories_fold_into_six_and_more(self):
        groups = {f"Cat{i}": 80.0 - 5 * i for i in range(8)}
        groups[OTHER_BETS] = 3.0
        view = _view(groups)
        assert view.group_order[:8] == tuple(f"Cat{i}" for i in range(8))
        out = payload(view)
        stacked = out["breakdowns"][0]["area"]["data"][:-1]
        names = [t["name"] for t in stacked]
        assert names == [CASH, *(f"Cat{i}" for i in range(6)), MORE_CATEGORIES, OTHER_BETS]
        more = stacked[7]["y"]
        assert more == pytest.approx([view.history.value["Cat6"][i] + view.history.value["Cat7"][i]
                                      for i in range(len(view.history.times))])
        for i in range(len(view.history.times)):
            assert sum(t["y"][i] for t in stacked) == pytest.approx(view.history.total(i))
        # The band names the categories it holds when hovered
        assert stacked[7]["customdata"] == ["Cat6, Cat7"] * len(view.history.times)
        assert stacked[7]["hovertemplate"] == "%{y:$,.2f} (%{customdata})"
        assert "customdata" not in stacked[6]
        # The folded returns: profit and money put in added up, then divided
        stats = view.periods[0]
        folded = [r for r in stats.groups if r.group in ("Cat6", "Cat7")]
        pnl, put_in = sum(r.pnl for r in folded), sum(r.put_in for r in folded)
        rows = live_dashboard._group_rows(stats.groups, live_dashboard._bands(view))
        assert [r.label for r in rows] == [*(f"Cat{i}" for i in range(6)), MORE_CATEGORIES,
                                           OTHER_BETS]
        assert rows[6].pnl == pytest.approx(pnl)
        assert rows[6].put_in == pytest.approx(put_in)
        assert rows[6].ret == pytest.approx(pnl / put_in)
        assert rows[6].members == ("Cat6", "Cat7")
        returns = out["breakdowns"][0]["returns"][0]
        bars = returns["pct"]["bars"]["data"][0]
        assert bars["y"] == [r.label for r in rows]
        assert bars["text"][6] == (f"{live_dashboard._pct(pnl / put_in)} · "
                                   f"{live_dashboard._signed_money(pnl)}")
        assert bars["customdata"][6] == " (Cat6, Cat7)" and bars["customdata"][5] == ""
        assert bars["hovertemplate"] == "%{y}: %{text}%{customdata}<extra></extra>"
        assert bars["marker"]["cornerradius"] == 4
        # The table gives each of them a row of its own, in the gray they are drawn in
        for unit, cell in (("usd", lambda r: live_dashboard._signed_money(r.pnl)),
                           ("pct", lambda r: live_dashboard._pct(r.ret))):
            assert [row["cells"] for row in returns[unit]["rows"]] == [
                [r.group, cell(r), live_dashboard._money(r.put_in)] for r in stats.groups]
        assert [row["swatch"] for row in returns["usd"]["rows"][6:8]] == [
            [0, live_dashboard._MORE_COLOR]] * 2

    def test_a_lone_category_past_the_six_keeps_its_name(self):
        groups = {f"Cat{i}": 80.0 - 5 * i for i in range(7)}
        view = _view(groups)
        out = payload(view)
        stacked = out["breakdowns"][0]["area"]["data"][:-1]
        assert [t["name"] for t in stacked] == [CASH, *(f"Cat{i}" for i in range(7))]
        assert stacked[7]["fillcolor"] == live_dashboard._MORE_COLOR
        rows = out["breakdowns"][0]["returns"][0]["pct"]["rows"]
        assert [r["cells"][0] for r in rows] == [f"Cat{i}" for i in range(7)]
        assert rows[6]["swatch"] == [0, live_dashboard._MORE_COLOR] and rows[6]["tip"] is None
        swatches = {r["cells"][-1]: r["swatch"][1] for r in out["holdings"]["rows"]}
        assert swatches["Cat6"] == live_dashboard._MORE_COLOR
        assert swatches["Cat0"] == live_dashboard._PALETTE[0]

    def test_returns_are_folded_from_profit_and_money_put_in_not_averaged(self):
        bands = live_dashboard._Bands(("A",), ("B", "C"), {"A": "#2a78d6", "B": "#898781",
                                                           "C": "#898781",
                                                           OTHER_BETS: "#4a3aa7"})
        rows = live_dashboard._group_rows(
            (GroupReturn("A", 1.0, 10.0, 0.1), GroupReturn("B", 9.0, 10.0, 0.9),
             GroupReturn("C", -1.0, 90.0, -1 / 90), GroupReturn(OTHER_BETS, 0.5, 0.0, None)),
            bands)
        more = rows[1]
        assert (more.label, more.pnl, more.put_in, more.ret) == (MORE_CATEGORIES, 8.0, 100.0,
                                                                  0.08)
        assert rows[2].ret is None
        bars = live_dashboard._bars(rows, "pct")
        assert bars["data"][0]["text"][2] == "— · +$0.50"
        assert bars["data"][0]["x"] == pytest.approx([10.0, 8.0, 0.0])
        # Room past the longest bar for its label; a side with no bar barely any
        assert bars["layout"]["xaxis"]["range"] == pytest.approx([-0.5, 15.0])
        losing = live_dashboard._bars([dataclasses.replace(rows[0], ret=-0.4)], "pct")
        assert losing["layout"]["xaxis"]["range"] == pytest.approx([-60.0, 2.0])
        # In dollars the bars are as long as the profits, and each label still gives both
        dollars = live_dashboard._bars(rows, "usd")
        assert dollars["data"][0]["x"] == [1.0, 8.0, 0.5]
        assert dollars["data"][0]["text"] == bars["data"][0]["text"]
        assert dollars["layout"]["xaxis"]["range"] == pytest.approx([-0.4, 12.0])
        assert dollars["layout"]["xaxis"]["tickformat"] == "$,.2~f"
        assert "ticksuffix" not in dollars["layout"]["xaxis"]

    def test_a_category_keeps_its_color_across_periods(self):
        out = payload(_view())
        bars = [r["usd"]["bars"]["data"][0] for r in out["breakdowns"][0]["returns"]]
        colors = [dict(zip(b["y"], b["marker"]["color"], strict=True)) for b in bars]
        assert all(c == colors[0] for c in colors)
        assert colors[0] == {"Crypto": "#2a78d6", "Climate": "#eb6834", OTHER_BETS: "#4a3aa7"}
        area = {t["name"]: t["fillcolor"] for t in out["breakdowns"][0]["area"]["data"] if "fillcolor" in t}
        assert all(area[name] == color for name, color in colors[0].items())
        swatches = {row["cells"][-1]: row["swatch"][1] for row in out["holdings"]["rows"]}
        assert swatches == colors[0]

    def test_a_later_bigger_category_does_not_take_an_earlier_ones_color(self):
        # Crypto first, then Climate; then Politics arrives worth far more than
        # both, and later still a seventh category, past the six slots: every
        # earlier category keeps its color, and each new one takes the next
        # slot, then the gray
        def colors(groups):
            out = payload(_view(groups))
            return {t["name"]: t["fillcolor"] for t in out["breakdowns"][0]["area"]["data"] if "fillcolor" in t}

        before = colors({"Crypto": 20.0, "Climate": 10.0, OTHER_BETS: 5.0})
        after = colors({"Crypto": 20.0, "Climate": 10.0, "Politics": 900.0, OTHER_BETS: 5.0})
        assert before == {CASH: live_dashboard._CASH_COLOR, "Crypto": live_dashboard._PALETTE[0],
                          "Climate": live_dashboard._PALETTE[1],
                          OTHER_BETS: live_dashboard._OTHER_BETS_COLOR}
        assert after == {**before, "Politics": live_dashboard._PALETTE[2]}
        six = {f"Cat{i}": 1.0 + i for i in range(6)}
        full = colors({**six, "Huge": 1000.0})
        assert {g: full[g] for g in six} == {f"Cat{i}": live_dashboard._PALETTE[i]
                                             for i in range(6)}
        assert full["Huge"] == live_dashboard._MORE_COLOR

    def test_a_group_held_but_not_in_the_history_still_has_a_color(self):
        view = _view(holdings=(_holding("T0", "Crypto"), _holding("N", "Newcomer")))
        out = payload(view)
        assert "Newcomer" in view.group_order
        assert "Newcomer" not in [t["name"] for t in out["breakdowns"][0]["area"]["data"]]
        row = next(r for r in out["holdings"]["rows"] if r["cells"][-1] == "Newcomer")
        assert row["swatch"][1] in live_dashboard._PALETTE


class TestBreakdowns:
    """The value chart and the returns by category, by tag and by mid spread at purchase."""

    def test_each_button_has_its_chart_and_its_returns(self):
        view = _view()
        out = payload(view)["breakdowns"]
        assert [(b["name"], b["value_title"], b["return_title"]) for b in out] == [
            ("Category", "Account value by category", "Return by category"),
            ("Tag", "Account value by tag", "Return by tag"),
            ("Mid spread", "Account value by mid spread at purchase",
             "Return by mid spread at purchase")]
        bands = [[t["name"] for t in b["area"]["data"]] for b in out]
        assert bands == [[CASH, "Crypto", "Climate", OTHER_BETS, "Total"],
                         [CASH, "BTC", "Rain", OTHER_BETS, "Total"],
                         [CASH, "20–30%", "60–70%", OTHER_BETS, "Total"]]
        for b, names in zip(out, bands, strict=True):
            assert b["area_table"]["head"] == ["Time (New York)", *names]
            # One set of returns per period, each in dollars and in percent
            assert len(b["returns"]) == len(view.periods)
            for returns in b["returns"]:
                assert list(returns) == ["usd", "pct"]
                for shown in returns.values():
                    assert [r["cells"][0] for r in shown["rows"]] == names[1:-1]
                    assert shown["bars"]["data"][0]["y"] == names[1:-1]

    def test_the_returns_are_in_the_unit_asked_for(self):
        rows = {unit: shown["rows"][0]["cells"] for unit, shown in
                live_dashboard._returns((GroupReturn("BTC", -4.56, 37.08, -0.123),),
                                        live_dashboard._Bands(("BTC",), (), {"BTC": "#2a78d6"})
                                        ).items()}
        assert rows == {"usd": ["BTC", "-$4.56", "$37.08"], "pct": ["BTC", "-12.3%", "$37.08"]}

    def test_the_tags_with_the_most_money_put_in_have_the_colors(self):
        # Nine tags, the later ones bigger: the six with the most spent are drawn by name, in
        # the order they first appeared, and the first three together in gray
        tags = {f"Tag{i}": 1.0 for i in range(9)}
        view = _view(tags={**tags, OTHER_BETS: 1.0})
        split = view.breakdowns[0]
        n = len(split.history.times)
        spent = {g: (0.0,) * (n - 1) + (float(i),) for i, g in enumerate((*tags, OTHER_BETS))}
        split = dataclasses.replace(split, history=dataclasses.replace(split.history, spent=spent))
        out = payload(dataclasses.replace(view, breakdowns=(split, view.breakdowns[1])))
        drawn = out["breakdowns"][1]["area"]["data"][:-1]
        assert [(t["name"], t["fillcolor"]) for t in drawn[1:]] == [
            *((f"Tag{i + 3}", live_dashboard._PALETTE[i]) for i in range(6)),
            (live_dashboard.MORE_TAGS, live_dashboard._MORE_COLOR),
            (OTHER_BETS, live_dashboard._OTHER_BETS_COLOR)]
        assert drawn[7]["customdata"][0] == "Tag0, Tag1, Tag2"
        # The table still lists all nine
        rows = out["breakdowns"][1]["returns"][0]["usd"]["rows"]
        assert sorted(r["cells"][0] for r in rows) == sorted([*tags, OTHER_BETS])

    def test_a_long_list_of_names_is_cut_short(self):
        text = live_dashboard._members_text
        assert text(["A", "B", "C", "D"]) == "A, B, C, D"
        assert text(["A", "B", "C", "D", "E", "F"]) == "A, B, C, D and 2 more"

    def test_each_spread_band_has_its_own_step_of_blue(self):
        assert len(set(live_dashboard._SPREAD_RAMP)) == config.MODEL_SPREAD_BAND_COUNT

        def colors(spreads):
            data = payload(_view(spreads=spreads))["breakdowns"][2]["area"]["data"]
            return {t["name"]: t["fillcolor"] for t in data if "fillcolor" in t}

        few = colors({"70–80%": 1.0, "20–30%": 1.0})
        assert few == {CASH: live_dashboard._CASH_COLOR,
                       "20–30%": live_dashboard._SPREAD_RAMP[2],
                       "70–80%": live_dashboard._SPREAD_RAMP[7]}
        # Every band has a name and a color, whichever others are there
        names = [live_portfolio.spread_band_name(i)
                 for i in range(config.MODEL_SPREAD_BAND_COUNT)]
        every = colors({NOT_RECORDED: 1.0, **dict.fromkeys(names, 1.0)})
        assert list(every) == [CASH, *names, NOT_RECORDED]
        assert [every[name] for name in names] == list(live_dashboard._SPREAD_RAMP)
        assert every[NOT_RECORDED] == live_dashboard._MORE_COLOR


class TestHoldings:
    def test_rows_cash_and_totals(self):
        held = (_holding("A1", "Crypto", "yes", "13", "0.45", "3.90"),
                _holding("B1", "Crypto", "no", "13", "0.40", "5.20"),
                _holding("X", OTHER_BETS, "yes", "5", None, "1.00"))
        view = _view(holdings=held)
        table = payload(view)["holdings"]
        assert [r["cells"] for r in table["rows"]] == [
            ["Will A1?", "YES", "13", "$0.45", "$5.85", "$3.90", "—", "—", "Crypto"],
            ["Will B1?", "NO", "13", "$0.40", "$5.20", "$5.20", "—", "—", "Crypto"],
            ["Will X?", "YES", "5", "—", "$1.00", "$1.00", "—", "—", OTHER_BETS]]
        assert [r["tip"] for r in table["rows"]] == ["A1", "B1", "X"]
        # The holdings' value beside their cost; cash and the total have no cost.
        # With no period's returns, both return columns show "—"
        assert [r["cells"] for r in table["foot"]] == [
            ["Holdings", "", "", "", "$12.05", "$10.10", "—", "—", ""],
            [CASH, "", "", "", "$90.91", "", "", "", ""],
            ["Total", "", "", "", "$102.96", "", "", "", ""]]
        assert table["rows"][0]["swatch"][0] == len(live_dashboard.HOLDINGS_COLUMNS) - 1
        assert table["empty"] is None

    def test_each_period_shows_its_own_returns(self):
        held = (_holding("A1", "Crypto", "yes", "13", "0.45", "3.90"),
                _holding("B1", "Crypto", "no", "13", "0.40", "5.20"),
                _holding("X", OTHER_BETS, "yes", "5", None, "1.00"))
        view = _view(holdings=held)
        a1 = live_portfolio.HoldingReturn("A1", "Crypto", "yes", D("1.95"), D("39"), D("78"))
        b1 = live_portfolio.HoldingReturn("B1", "Crypto", "no", D("-0.40"), D("-2"), D("52"))
        stats = dataclasses.replace(view.periods[0], holdings=(b1, a1))
        view = dataclasses.replace(view, periods=(stats, *view.periods[1:]))
        table = payload(view)["periods"][0]["holdings"]
        # Matched by market, side and category, whatever the order; X has none: "—"
        assert [r["cells"][6:8] for r in table["rows"]] == [
            ["+$1.95", "+50.0%"], ["-$0.40", "-3.8%"], ["—", "—"]]
        # The total pools the weights: (39 - 2) / (78 + 52)
        assert table["foot"][0]["cells"] == ["Holdings", "", "", "", "$12.05", "$10.10",
                                             "+$1.55", "+28.5%", ""]
        assert [r["cells"][6:8] for r in table["foot"][1:]] == [["", ""], ["", ""]]

    def test_every_period_lists_every_holding(self):
        out = payload(_with_returns(_view()))
        markets = [r["cells"][0] for r in out["holdings"]["rows"]]
        assert len(markets) == 3
        for i, period in enumerate(out["periods"]):
            assert [r["cells"][0] for r in period["holdings"]["rows"]] == markets
            assert [r["cells"][0] for r in period["holdings"]["foot"]] == [
                "Holdings", CASH, "Total"]
            assert period["holdings"]["rows"][0]["cells"][6] == f"+${i + 1}.00"
            assert [r["cells"][6] for r in period["holdings"]["rows"][1:]] == ["—", "—"]

    def test_the_headings_and_the_second_row_of_buttons(self):
        page = live_dashboard._SHELL
        head = page.split('<table id="holdings-table"><thead><tr>', 1)[1].split("</tr>", 1)[0]
        assert re.findall(r">([^<]+)</button></th>", head) == [
            name for name, _ in live_dashboard.HOLDINGS_COLUMNS]
        assert head.count('title="') == 2
        assert ('<th id="holdings-head-6" title="Dollars gained or lost on this holding over the '
                'period chosen, sales and fees included"><button type="button" '
                'id="holdings-sort-6">Return $</button></th>') in head
        # The buttons sit between the heading and the table, labelled as the top row
        between = page.split("<h2>Holdings now</h2>", 1)[1].split('<table id="holdings-table">')[0]
        assert 'id="live-holdings-periods"' in between and 'id="live-holdings-range"' in between
        for i, (label, _, _) in enumerate(config.LIVE_DASHBOARD_PERIODS):
            pressed = "true" if i == 0 else "false"
            assert f'id="holdings-period-{i}" aria-pressed="{pressed}">{label}</button>' in between

    def test_the_outcome_label_tells_two_rungs_apart(self):
        held = (_holding("Q-26NOV01", "Tech", "yes", subtitle="Before Nov 1, 2026"),
                _holding("Q-26DEC01", "Tech", "no", subtitle="Before Dec 1, 2026"),
                _holding("P", "Tech", subtitle="Will P?"))
        table = payload(_view({"Tech": 10.0}, holdings=held))["holdings"]
        assert [r["cells"][0] for r in table["rows"]] == [
            "Will Q-26NOV01? — Before Nov 1, 2026", "Will Q-26DEC01? — Before Dec 1, 2026",
            "Will P?"]

    def test_nothing_held(self):
        table = payload(_view(holdings=()))["holdings"]
        assert table["rows"] == [] and table["empty"] == "Nothing is held now."


class TestNotes:
    def test_the_notes(self):
        notes = payload(_view())["notes"]
        assert notes[0].startswith("Positions are valued at the midpoint of the best bid and "
                                   "ask; an empty side counts at 0 or 1; with both sides "
                                   "empty, the last trade.")
        assert notes[1] == ("Cash rebuilt from Kalshi's records matches 22 of 22 runs' "
                            "logged balances (largest gap $0.0075).")
        assert notes[2] == ("Holdings at the midpoint: $13.50. Kalshi's own value of the "
                            "positions: $12.25.")
        assert notes[3].startswith("Sharpe and Sortino subtract 0%")
        assert notes[4] == (
            "The chart's times are New York time. It has a point at each daily close (midnight "
            "there, where Kalshi's days close) and now, joined by straight lines, so a trade made "
            "during a day shows as a slope up to that day's close.")
        assert notes[5] == (
            "A purchase's tag is its earlier contract's first Kalshi tag; \"General\" means it "
            "has none. Its mid spread at purchase is the later contract's midpoint less the "
            "earlier one's, worked out from the prices in the trade log, so it can be about a "
            "cent off what the bot measured. \"Not recorded\" means the log does not hold those "
            "prices.")
        assert len(notes) == 6

    def test_the_credits_note_says_how_much_of_the_profit_kalshi_paid_in(self):
        # Kalshi's credits count as profit, so the note under the cash check
        # says what they add up to, interest apart from the rest
        reward = Credit(START + timedelta(days=29), D("25.0000"), "incentive", "Promotional reward")
        interest = Credit(START + timedelta(days=39), D("2.4000"), INTEREST_CREDIT,
                          "Interest for October 2026")
        notes = payload(_view(credits=(reward, interest)))["notes"]
        assert notes[2] == ("Since the bot's first trade Kalshi has paid $27.40 into the "
                            "account outside any trade: $2.40 of interest and $25.00 of other "
                            "credits, such as rewards. Profit and total return count them.")
        assert payload(_view(credits=(interest,)))["notes"][2] == (
            "Since the bot's first trade Kalshi has paid $2.40 into the account outside any "
            "trade: $2.40 of interest. Profit and total return count them.")
        assert payload(_view(credits=(reward,)))["notes"][2].startswith(
            "Since the bot's first trade Kalshi has paid $25.00 into the account outside any "
            "trade: $25.00 of other credits, such as rewards.")
        # No credit, or credits adding up to nothing: no note
        nothing = dataclasses.replace(reward, amount=D(0))
        for credits in ((), (nothing,)):
            assert not any("Kalshi has paid" in note
                           for note in payload(_view(credits=credits))["notes"])

    def test_unread_positions_value_and_no_run_checked(self):
        notes = payload(_view(kalshi_positions_value=None,
                              cash_check=CashCheck(0, 0, D(0), ())))["notes"]
        assert notes[1] == "No run's logged balance to check the rebuilt cash against yet."
        assert notes[2].endswith("Kalshi's own value of the positions could not be read.")

    def test_the_risk_free_note(self):
        note = live_dashboard._risk_free_note
        api = treasury.RiskFreeRates(((datetime(2026, 10, 6).date(), 0.04071),),
                                     treasury.SOURCE_API, READ)
        assert note(api) == ("Sharpe and Sortino subtract the 8-week Treasury bill's yield "
                             "(latest auction 4.07%, Oct 6, 2026) on the share of the account "
                             "held in positions.")
        cached = dataclasses.replace(api, source=treasury.SOURCE_CACHE)
        assert note(cached).endswith("an earlier saved download is used.")
        none = treasury.RiskFreeRates((), treasury.SOURCE_UNAVAILABLE, None)
        assert "could not be downloaded" in note(none)
        assert "not been downloaded yet" in note(None)


class TestSortValues:
    """What the page sorts each table by: each row's own values, not the text its cells show."""

    def test_the_holdings_sort_by_their_own_numbers(self):
        held = (_holding("A1", "Crypto", "yes", "1300", "0.45", "3.90"),
                _holding("X", OTHER_BETS, "no", "5", None, "1.00"))
        view = _view(holdings=held)
        a1 = live_portfolio.HoldingReturn("A1", "Crypto", "yes", D("-1.95"), D("39"), D("78"))
        view = dataclasses.replace(view, periods=(
            dataclasses.replace(view.periods[0], holdings=(a1,)), *view.periods[1:]))
        rows = payload(view)["periods"][0]["holdings"]["rows"]
        assert rows[0]["sort"] == ["Will A1?", "YES", 1300.0, 0.45, 585.0, 3.9, -1.95, 0.5,
                                   "Crypto"]
        # A cell that shows "—" has no value to sort by
        assert rows[1]["sort"] == ["Will X?", "NO", 5.0, None, 1.0, 1.0, None, None, OTHER_BETS]

    def test_the_categories_and_the_chart_s_figures(self):
        view = _view()
        out = payload(view)
        stats = view.periods[0]
        crypto = next(g for g in stats.groups if g.group == "Crypto")
        returns = out["breakdowns"][0]["returns"][0]
        assert returns["usd"]["rows"][0]["sort"] == ["Crypto", crypto.pnl, crypto.put_in]
        assert returns["pct"]["rows"][0]["sort"] == ["Crypto", crypto.ret, crypto.put_in]
        history = view.history
        assert out["breakdowns"][0]["area_table"]["rows"][1]["sort"] == [
            history.times[1].timestamp(), history.cash[1], history.value["Crypto"][1],
            history.value["Climate"][1], history.value[OTHER_BETS][1], history.total(1)]

    def test_every_row_has_one_value_per_cell(self):
        out = payload(_with_returns(_view()))
        tables = [out["holdings"]["rows"]]
        tables += [b["area_table"]["rows"] for b in out["breakdowns"]]
        tables += [p["holdings"]["rows"] for p in out["periods"]]
        tables += [r[unit]["rows"] for b in out["breakdowns"] for r in b["returns"]
                   for unit in ("usd", "pct")]
        for row in (row for table in tables for row in table):
            assert len(row["sort"]) == len(row["cells"])


class TestPayload:
    def test_it_is_plain_json(self):
        view = _view(warnings=("A1: Kalshi holds 12 YES, but the fills and payouts add up to "
                               "13 YES",))
        out = payload(view)
        assert json.loads(json.dumps(out, allow_nan=False)) == out
        assert out["warnings"] == list(view.warnings)
        assert out["empty"] is None
        assert out["read_at"] == "2026-10-08T08:23:00+00:00"
        assert out["stale"] == live_dashboard._stale_text(READ)

    def test_the_area_s_figures_as_a_table(self):
        view = _view()
        table = payload(view)["breakdowns"][0]["area_table"]
        assert table["head"] == ["Time (New York)", CASH, "Crypto", "Climate", OTHER_BETS,
                                 "Total"]
        assert len(table["rows"]) == len(view.history.times)
        first, last = table["rows"][0]["cells"], table["rows"][-1]["cells"]
        assert first[0] == "Sep 28, 2026 02:30" and last[0] == "Oct 8, 2026 04:23"
        assert first[1:] == ["$100.00", "$20.00", "$10.00", "$5.00", "$135.00"]
        assert last[-1] == live_dashboard._money(view.history.total(len(view.history.times) - 1))

    def test_no_bot_trade_yet_shows_the_holdings_and_says_so(self):
        view = _view({OTHER_BETS: 5.0}, history=False)
        out = payload(view)
        assert out["periods"] == [] and out["breakdowns"] == []
        assert out["empty"].startswith("The bot has made no live trade yet.")
        assert [r["cells"][0] for r in out["holdings"]["rows"]] == ["Will T0?"]
        assert not any("New York time" in note for note in out["notes"])
        assert json.loads(json.dumps(out, allow_nan=False)) == out

    def test_the_palette_covers_every_named_band(self):
        assert config.LIVE_DASHBOARD_MAX_CATEGORY_BANDS <= len(live_dashboard._PALETTE)


# ---- the tab page's server ----------------------------------------------------------

def _get(app, target: str, *, host: str | None = PAGE_HOST, method: str = "GET",
         headers: dict | None = None) -> _Response:
    """Send one request straight to an application."""
    sent = {name.lower(): value for name, value in (headers or {}).items()}
    if host is not None:
        sent["host"] = host
    return app.handle(_Request(method, target, host, sent))


class _Reads:
    """A read of the account that records its calls."""

    def __init__(self, answer='{"status": "ok"}', *, fail=None, gate=None):
        self.calls, self.answer, self.fail, self.gate = 0, answer, fail, gate
        self.started = threading.Event()

    def __call__(self):
        self.calls += 1
        self.started.set()
        if self.gate is not None:
            assert self.gate.wait(10)
        if self.fail is not None:
            raise self.fail
        return self.answer


class TestPageApp:
    @pytest.mark.parametrize("host", ["evil.com", "127.0.0.1:8765", BACKTEST_HOST,
                                      "127.0.0.1", None])
    def test_a_wrong_host_is_refused(self, host):
        reads = _Reads()
        response = _get(PageApp(build=reads), "/api/live", host=host, headers=LIVE_HEADER)
        assert response.status == 403 and reads.calls == 0

    def test_localhost_is_this_server_too(self):
        response = _get(PageApp(), "/", host=f"LOCALHOST:{config.LIVE_DASHBOARD_PORT}")
        assert response.status == 200

    def test_only_get_and_head(self):
        response = _get(PageApp(), "/", method="POST")
        assert response.status == 405
        assert ("Allow", "GET, HEAD") in response.headers

    def test_the_page(self):
        response = _get(PageApp(), "/")
        assert (response.status, response.content_type) == (200, "text/html; charset=utf-8")
        assert response.body == live_dashboard._SHELL
        headers = dict(response.headers)
        assert headers["X-Frame-Options"] == "DENY"
        assert headers["Cache-Control"] == "no-store"
        assert headers["Referrer-Policy"] == "no-referrer"
        assert headers["Cross-Origin-Resource-Policy"] == "same-origin"
        assert not any(name.lower().startswith("access-control") for name, _ in response.headers)
        tag = re.search(r'<script src="([^"]+)" integrity="([^"]+)" crossorigin="anonymous">',
                        response.body)
        assert tag.groups() == (config.LIVE_DASHBOARD_PLOTLY_URL,
                                config.LIVE_DASHBOARD_PLOTLY_SRI)

    def test_the_csp_hash_is_the_script_s_own(self):
        page = live_dashboard._SHELL
        [script] = re.findall(r"<script>(.*?)</script>", page, re.S)
        digest = b64encode(hashlib.sha256(script.encode("utf-8")).digest()).decode()
        csp = dict(_get(PageApp(), "/").headers)["Content-Security-Policy"]
        assert f"'sha256-{digest}'" in csp
        assert f"script-src {config.LIVE_DASHBOARD_PLOTLY_URL} 'sha256-{digest}';" in csp
        assert "frame-ancestors 'none'" in csp and "connect-src 'self'" in csp
        # The page has no form of its own: the trading page's form is that page's
        assert "form-action 'none'" in csp.split("; ")
        # Its frames: the backtest port's pages and the live-defaults server's, nothing else
        [frame_src] = [p for p in csp.split("; ") if p.startswith("frame-src ")]
        assert frame_src == (f"frame-src http://127.0.0.1:{config.LIVE_BACKTEST_PORT} "
                             f"http://127.0.0.1:{config.DEFAULTS_SERVER_PORT}")
        # The backtest, Data, Pairs and Models addresses, the trading and run pages' addresses
        # and the request header are written into the script; every page it
        # frames is on an origin frame-src allows
        assert json.dumps(live_dashboard.BACKTEST_URL) in script
        assert json.dumps(live_dashboard.DATA_URL) in script
        assert json.dumps(live_dashboard.PAIRS_URL) in script
        assert json.dumps(live_dashboard.MODELS_URL) in script
        assert live_dashboard.DATA_URL == f"http://127.0.0.1:{config.LIVE_BACKTEST_PORT}/eda/"
        assert live_dashboard.PAIRS_URL == f"http://127.0.0.1:{config.LIVE_BACKTEST_PORT}/pairs/"
        assert live_dashboard.MODELS_URL == f"http://127.0.0.1:{config.LIVE_BACKTEST_PORT}/models/"
        for url in (live_dashboard.BACKTEST_URL, live_dashboard.DATA_URL,
                    live_dashboard.PAIRS_URL, live_dashboard.MODELS_URL):
            assert url.startswith(frame_src.split()[1] + "/"), url
        assert json.dumps(config.LIVE_DASHBOARD_REQUEST_HEADER) in script
        for url, value in (("TRADING_URL", live_dashboard.TRADING_URL),
                           ("RUN_URL", live_dashboard.RUN_URL),
                           ("DEFAULTS_ORIGIN", live_dashboard._DEFAULTS_ORIGIN),
                           ("BACKTEST_ORIGIN", live_dashboard._BACKTEST_ORIGIN)):
            assert f"var {url} = {json.dumps(value)};" in script
        assert f"var MAX_QUERY = {live_dashboard._TRADING_QUERY_MAX};" in script
        # Every placeholder was written in
        assert "__" not in script

    def test_the_page_has_its_tabs_buttons_and_frame(self):
        page = live_dashboard._SHELL
        assert re.search(r'id="tab-live" role="tab" aria-selected="true"', page)
        assert re.search(r'id="tab-backtest" role="tab" aria-selected="false"', page)
        assert re.search(r'id="tab-trading" role="tab" aria-selected="false" '
                         r'aria-controls="panel-trading">Trading</button>', page)
        assert re.search(r'id="tab-data" role="tab" aria-selected="false" '
                         r'aria-controls="panel-data">Data</button>', page)
        assert re.search(r'id="tab-pairs" role="tab" aria-selected="false" '
                         r'aria-controls="panel-pairs">Pairs</button>', page)
        assert re.search(r'id="tab-models" role="tab" aria-selected="false" '
                         r'aria-controls="panel-models">Models</button>', page)
        # The Run tab is hidden until the first run is reported
        assert re.search(r'id="tab-run" role="tab" aria-selected="false" '
                         r'aria-controls="panel-run" hidden>Run</button>', page)
        assert re.search(r'id="tab-scheduler" role="tab" aria-selected="false" '
                         r'aria-controls="panel-scheduler">Scheduler</button>', page)
        # Eight tab buttons, in order (Pairs right after Data, Models right after Pairs, Run
        # last), and nothing else in the tab list
        assert re.findall(r'role="tab"[^>]*>([^<]+)</button>', page) == [
            "Portfolio", "Backtest", "Trading", "Scheduler", "Data", "Pairs", "Models", "Run"]
        assert '<div class="head"><h1>Portfolio</h1>' in page
        tablist = page.split('<div class="tabs" role="tablist">', 1)[1].split("</div>", 1)[0]
        assert re.findall(r"<(\w+)", tablist) == ["button"] * 8
        for name in ("backtest", "trading", "scheduler", "data", "pairs", "models", "run"):
            assert re.search(rf'<section id="panel-{name}" role="tabpanel" '
                             rf'aria-labelledby="tab-{name}" hidden>', page)
        # Only the Run tab button starts hidden; the page opens on Portfolio
        assert _hidden_at_start() == ["tab-run", "live-warnings", "live-empty",
                                      "live-holdings-empty", "panel-backtest", "panel-trading",
                                      "panel-scheduler", "panel-data", "panel-pairs",
                                      "panel-models", "models-settings",
                                      "models-settings-table", "panel-run"]
        for i, (label, _, _) in enumerate(config.LIVE_DASHBOARD_PERIODS):
            pressed = "true" if i == 0 else "false"
            assert f'id="period-{i}" aria-pressed="{pressed}">{label}</button>' in page
        for key, label in live_dashboard.CARD_LABELS:
            assert f'>{label}</div><div class="card-value flat" id="card-{key}">' in page
        # The breakdown buttons are above the value chart, in the period buttons' style, and the
        # unit buttons above the returns table, which comes before the bars
        assert ('<h2 id="live-area-title">Account value by category</h2>\n'
                '<div class="periods" role="group" aria-label="Break down by">'
                '<button type="button" id="split-0" aria-pressed="true">Category</button>'
                '<button type="button" id="split-1" aria-pressed="false">Tag</button>'
                '<button type="button" id="split-2" aria-pressed="false">Mid spread</button>'
                '</div>\n<div id="live-area" class="chart"></div>') in page
        assert ('<h2 id="live-returns-title">Return by category</h2>\n'
                '<div class="periods" role="group" aria-label="Returns in">'
                '<button type="button" id="unit-0" aria-pressed="true" '
                'title="Show returns in dollars">$</button>'
                '<button type="button" id="unit-1" aria-pressed="false" '
                'title="Show returns in percent">%</button>') in page
        assert (page.index('id="live-area-details"') < page.index('id="live-returns-title"')
                < page.index('id="group-table"') < page.index('id="live-groups"'))
        frames = re.findall(r'<iframe id="([^"]+)" title="([^"]+)" sandbox="([^"]+)"></iframe>',
                            page)
        assert [(i, t) for i, t, _ in frames] == [("backtest-frame", "Backtest dashboard"),
                                                 ("trading-frame", "Trading"),
                                                 ("scheduler-frame", "Scheduler"),
                                                 ("data-frame", "Data"),
                                                 ("pairs-frame", "Pairs"),
                                                 ("models-frame", "Models"),
                                                 ("run-frame", "Latest run")]
        # Seven frames in all, each in its tab's panel
        assert page.count("<iframe") == 7
        for frame, panel in (("backtest-frame", "backtest"), ("trading-frame", "trading"),
                             ("scheduler-frame", "scheduler"), ("data-frame", "data"),
                             ("pairs-frame", "pairs"), ("models-frame", "models"),
                             ("run-frame", "run")):
            section = page.split(f'<section id="panel-{panel}"', 1)[1].split("</section>", 1)[0]
            assert f'<iframe id="{frame}"' in section
        sandboxes = {i: sandbox.split() for i, _, sandbox in frames}
        # The backtest page: scripts in its own origin and a chart's picture
        # saved; it opens no window (it tells the tab page its bar's choice
        # instead) and never navigates the tab page
        assert sandboxes["backtest-frame"] == ["allow-scripts", "allow-same-origin",
                                               "allow-downloads"]
        # The Data page likewise: scripts, its own origin and a chart's
        # picture saved, nothing more
        assert sandboxes["data-frame"] == ["allow-scripts", "allow-same-origin",
                                           "allow-downloads"]
        # The Pairs page likewise (Plotly's download button needs allow-downloads), and
        # in the same words as the Data page's
        assert sandboxes["pairs-frame"] == ["allow-scripts", "allow-same-origin",
                                            "allow-downloads"]
        assert sandboxes["pairs-frame"] == sandboxes["data-frame"]
        # So does the Models page, in the same words again
        assert sandboxes["models-frame"] == ["allow-scripts", "allow-same-origin",
                                             "allow-downloads"]
        assert sandboxes["models-frame"] == sandboxes["data-frame"]
        # The trading page: its scripts and its own form, in its own origin
        # (without it the browser sends the form's Origin as "null", which the
        # live-defaults server refuses); no window, no download
        assert sandboxes["trading-frame"] == ["allow-scripts", "allow-same-origin",
                                              "allow-forms"]
        # The scheduler page likewise posts its own form, in its own origin
        assert sandboxes["scheduler-frame"] == sandboxes["trading-frame"]
        # A run page: its one script, in its own origin, and nothing more
        assert sandboxes["run-frame"] == ["allow-scripts", "allow-same-origin"]
        # No frame may open a window
        for frame in ("backtest-frame", "data-frame", "pairs-frame", "models-frame",
                      "trading-frame", "run-frame"):
            assert not [s for s in sandboxes[frame] if "popups" in s], frame
        assert "allow-popups" not in live_dashboard._FRAME_SANDBOX
        # The page lets any of its frames load the live-defaults server's pages (frame-src),
        # so the backtest page could point its own frame at the trading page: the Backtest,
        # Data, Pairs and Models frames may never send a form, so its buttons do nothing there
        for frame in ("backtest-frame", "data-frame", "pairs-frame", "models-frame"):
            assert "allow-forms" not in sandboxes[frame], frame
        # No frame is given an address in the markup: the script sets each
        assert ' src="' not in page.split('<section id="panel-backtest"', 1)[1].split(
            "<script>", 1)[0]
        assert "allow-top-navigation" not in page
        # The Trading tab's note names the live-defaults server and what starts
        # it, with a Reload button, above the frame
        trading = page.split('<section id="panel-trading"', 1)[1].split("</section>", 1)[0]
        assert ('<p class="frame-note"><span>Trading uses the live-defaults server '
                f'(127.0.0.1:{config.DEFAULTS_SERVER_PORT}), which ./start_dashboard.sh '
                'starts.</span>\n<button type="button" class="action" id="trading-reload">'
                "Reload</button></p>") in trading
        assert trading.index('id="trading-reload"') < trading.index('id="trading-frame"')
        # The page has no form of its own
        assert "<form" not in page
        # The warnings come before every figure they may qualify
        assert page.index('id="live-warnings"') < page.index('id="live-stats"')
        assert ('<details id="live-area-details"><summary>The chart\'s figures</summary>'
                in page)

    def test_the_script_s_tabs_and_frames_are_the_page_s(self):
        page, script = live_dashboard._SHELL, live_dashboard._SCRIPT
        # TABS holds each tab button's name, in the page's order
        [tabs] = re.findall(r"var TABS = \[([^\]]*)\];", script)
        names = re.findall(r"'(\w+)'", tabs)
        assert names == re.findall(r'<button type="button" id="tab-(\w+)" role="tab"', page)
        assert names == ["live", "backtest", "trading", "scheduler", "data", "pairs", "models",
                         "run"]
        # FRAMES: the four pages of the backtest port's server, each in its own tab's frame,
        # loaded on the tab's first visit and emptied after the delay
        [frames] = re.findall(r"var FRAMES = \{(.*?)\};", script, re.S)
        assert re.findall(r"(\w+): \['([\w-]+)', (\w+)\]", frames) == [
            ("backtest", "backtest-frame", "BACKTEST_URL"), ("data", "data-frame", "DATA_URL"),
            ("pairs", "pairs-frame", "PAIRS_URL"), ("models", "models-frame", "MODELS_URL")]
        for name, frame in (("backtest", "backtest-frame"), ("data", "data-frame"),
                            ("pairs", "pairs-frame"), ("models", "models-frame")):
            section = page.split(f'<section id="panel-{name}"', 1)[1].split("</section>", 1)[0]
            assert f'<iframe id="{frame}"' in section

    def test_every_frame_panel_gives_its_frame_the_page_s_height(self):
        # The one rule that sizes the frames names each panel that holds one: a frame left
        # out would be drawn at the browser's default height
        [selectors] = re.findall(r"(#panel-\w+ iframe(?:,\s*#panel-\w+ iframe)*)\s*\{\s*display: block",
                                 live_dashboard._STYLE)
        sized = set(re.findall(r"#panel-(\w+) iframe", selectors))
        holding = {name for name, body in re.findall(
            r'<section id="panel-(\w+)"[^>]*>(.*?)</section>', live_dashboard._SHELL, re.S)
            if "<iframe" in body}
        assert sized == holding == {"backtest", "trading", "scheduler", "data", "pairs", "models",
                                    "run"}

    def test_health_names_this_checkout_and_its_code(self):
        response = _get(PageApp(), "/health")
        assert response.status == 200
        assert json.loads(response.body) == {
            "app": "kalshi-live-dashboard", "project_root": str(config.PROJECT_ROOT.resolve()),
            "code": live_dashboard._LOADED_CODE}
        assert live_dashboard._LOADED_CODE == live_dashboard._code_fingerprint()

    def test_the_account_needs_the_page_s_own_header(self):
        reads = _Reads()
        app = PageApp(build=reads)
        assert _get(app, "/api/live").status == 403
        wrong = {config.LIVE_DASHBOARD_REQUEST_HEADER: "0"}
        assert _get(app, "/api/live", headers=wrong).status == 403
        response = _get(app, "/api/live", headers={**LIVE_HEADER, "Sec-Fetch-Site": "cross-site"})
        assert response.status == 403
        assert json.loads(response.body) == {
            "error": "Only this dashboard's own page may read the account."}
        assert _get(app, "/api/live", headers={**LIVE_HEADER, "Sec-Fetch-Site": "same-site"}
                    ).status == 403
        assert _get(app, "/api/live", method="HEAD", headers=LIVE_HEADER).status == 405
        assert reads.calls == 0
        ok = _get(app, "/api/live", headers={**LIVE_HEADER, "Sec-Fetch-Site": "same-origin"})
        assert (ok.status, ok.body, reads.calls) == (200, '{"status": "ok"}', 1)
        assert ok.content_type == "application/json; charset=utf-8"

    def test_five_requests_at_once_make_one_read(self):
        gate = threading.Event()
        reads = _Reads(gate=gate)
        app = PageApp(build=reads)
        answers = []

        def ask():
            answers.append(_get(app, "/api/live", headers=LIVE_HEADER))

        threads = [threading.Thread(target=ask) for _ in range(5)]
        threads[0].start()
        assert reads.started.wait(5)
        for thread in threads[1:]:
            thread.start()
        deadline = time.monotonic() + 5
        while app._flight.waiting < 4 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert app._flight.waiting == 4
        gate.set()
        for thread in threads:
            thread.join(5)
        assert reads.calls == 1
        assert [(a.status, a.body) for a in answers] == [(200, '{"status": "ok"}')] * 5
        # A request after the read finished reads the account afresh
        assert _get(app, "/api/live", headers=LIVE_HEADER).status == 200
        assert reads.calls == 2

    @pytest.mark.parametrize("site", [None, "none", "same-origin", "same-site"])
    def test_the_page_opens_from_this_computer(self, site):
        headers = {} if site is None else {"Sec-Fetch-Site": site}
        assert _get(PageApp(), "/", headers=headers).body == live_dashboard._SHELL

    @pytest.mark.parametrize("method", ["GET", "HEAD"])
    def test_another_site_sending_the_browser_to_the_page_gets_no_script(self, method):
        response = _get(PageApp(), "/", method=method, headers={"Sec-Fetch-Site": "cross-site"})
        assert response.status == 403 and "<script" not in response.body
        assert response.body == ("This dashboard opens only from this computer: type "
                                 f"http://127.0.0.1:{config.LIVE_DASHBOARD_PORT}/ in the address "
                                 "bar, or run ./start_dashboard.sh.\n")
        given_twice = PageApp().handle(_Request("GET", "/", PAGE_HOST, {"host": PAGE_HOST},
                                                frozenset({"sec-fetch-site"})))
        assert given_twice.status == 403

    @pytest.mark.parametrize("target", ["http://evil.com/api/live", "evil", "*"])
    def test_only_a_path_is_answered(self, target):
        reads = _Reads()
        response = _get(PageApp(build=reads), target, headers=LIVE_HEADER)
        assert response.status == 400 and reads.calls == 0

    def test_a_failure_on_the_account_data_is_json(self):
        app = PageApp()
        failed = app.failed(_Request("GET", "/api/live?x=1", PAGE_HOST))
        assert failed.status == 500 and failed.content_type == "application/json; charset=utf-8"
        assert json.loads(failed.body)["error"].startswith("Something went wrong")
        assert app.failed(_Request("GET", "/", PAGE_HOST)).content_type == (
            "text/plain; charset=utf-8")
        assert app.failed().status == 500

    def test_a_request_that_waits_too_long_gets_503(self, monkeypatch):
        monkeypatch.setattr(config, "LIVE_DASHBOARD_BUILD_WAIT_SECONDS", 0.05)
        gate = threading.Event()
        reads = _Reads(gate=gate)
        app = PageApp(build=reads)
        first = []
        thread = threading.Thread(target=lambda: first.append(
            _get(app, "/api/live", headers=LIVE_HEADER)))
        thread.start()
        assert reads.started.wait(5)
        late = _get(app, "/api/live", headers=LIVE_HEADER)
        assert late.status == 503
        assert json.loads(late.body)["error"] == (
            "Another read of the account is still going after 0.05 seconds: Kalshi may be slow "
            "to answer. Try Refresh again in a few minutes.")
        gate.set()
        thread.join(5)
        assert first[0].status == 200 and reads.calls == 1

    @pytest.mark.parametrize("fail, reason", [
        (ApiException(status=500, reason="Internal Server Error"), "HTTP 500 Internal Server Error"),
        (FileNotFoundError("secrets.json is missing\nsecond line"),
         "FileNotFoundError: secrets.json is missing")])
    def test_a_read_that_fails_is_a_502_with_one_line(self, fail, reason, caplog):
        app = PageApp(build=_Reads(fail=fail))
        with caplog.at_level(logging.WARNING):
            response = _get(app, "/api/live", headers=LIVE_HEADER)
        assert response.status == 502
        error = json.loads(response.body)["error"]
        assert error.startswith(f"Could not read the account from Kalshi: {reason}")
        assert "\n" not in error
        assert [r.levelno for r in caplog.records] == [logging.WARNING]

    def test_a_waiting_request_gets_the_read_s_error_too(self):
        gate = threading.Event()
        reads = _Reads(gate=gate, fail=ValueError("bad reply"))
        app = PageApp(build=reads)
        answers = []
        threads = [threading.Thread(target=lambda: answers.append(
            _get(app, "/api/live", headers=LIVE_HEADER))) for _ in range(2)]
        threads[0].start()
        assert reads.started.wait(5)
        threads[1].start()
        deadline = time.monotonic() + 5
        while app._flight.waiting < 1 and time.monotonic() < deadline:
            time.sleep(0.01)
        gate.set()
        for thread in threads:
            thread.join(5)
        assert [a.status for a in answers] == [502, 502] and reads.calls == 1

    def test_unknown_paths(self):
        assert _get(PageApp(), "/favicon.ico").status == 404
        assert _get(PageApp(), "/backtest/").status == 404
        assert _get(PageApp(), "/eda/").status == 404
        assert _get(PageApp(), "/pairs/").status == 404
        assert _get(PageApp(), "/models/").status == 404


# ---- the backtest page's server --------------------------------------------------

@pytest.fixture
def checkout(tmp_path, monkeypatch):
    """config.PROJECT_ROOT at a folder of its own, holding a backtest page, the Data, Pairs and Models pages and one chunk file."""
    root = tmp_path / "checkout"
    chunks = root / config.DASHBOARD_FILES_DIRNAME / "build1"
    chunks.mkdir(parents=True)
    (root / config.DASHBOARD_FILENAME).write_text("<html>the backtest</html>", encoding="utf-8")
    (root / config.EDA_DASHBOARD_FILENAME).write_text("<html>the data</html>", encoding="utf-8")
    (root / config.PAIR_DATA_PAGE_FILENAME).write_text("<html>the pairs</html>", encoding="utf-8")
    (root / config.MODEL_PAGE_FILENAME).write_text("<html>the models</html>", encoding="utf-8")
    (chunks / "chunk-3.js").write_text("window.__dashChunk(1);", encoding="utf-8")
    (chunks / "notes.txt").write_text("not a chunk", encoding="utf-8")
    (root / "secrets.js").write_text("outside", encoding="utf-8")
    (tmp_path / "outside.js").write_text("outside", encoding="utf-8")
    monkeypatch.setattr(config, "PROJECT_ROOT", root)
    return root


def _backtest(target, **kwargs) -> _Response:
    """Ask the backtest page's application."""
    return _get(BacktestApp(), target, host=kwargs.pop("host", BACKTEST_HOST), **kwargs)


class TestBacktestApp:
    def test_the_address_without_its_slash_is_sent_on(self, checkout):
        response = _backtest("/backtest")
        assert response.status == 308
        assert ("Location", "/backtest/") in response.headers

    def test_the_page(self, checkout):
        response = _backtest("/backtest/")
        assert response.status == 200
        assert response.body == checkout / config.DASHBOARD_FILENAME
        assert response.content_type == "text/html; charset=utf-8"

    def test_no_backtest_yet(self, checkout):
        (checkout / config.DASHBOARD_FILENAME).unlink()
        response = _backtest("/backtest/")
        assert response.status == 200
        assert "There is no backtest dashboard yet" in response.body

    def test_a_chunk_file(self, checkout):
        response = _backtest(f"/backtest/{config.DASHBOARD_FILES_DIRNAME}/build1/chunk-3.js")
        assert response.status == 200
        assert response.body == (checkout / config.DASHBOARD_FILES_DIRNAME / "build1"
                                 / "chunk-3.js").resolve()
        assert response.content_type == "text/javascript; charset=utf-8"

    def test_a_files_folder_that_is_a_link_is_served(self, checkout, tmp_path):
        # As in a worktree whose files folder links to the main checkout's
        real = tmp_path / "elsewhere"
        shutil.move(str(checkout / config.DASHBOARD_FILES_DIRNAME), str(real))
        (checkout / config.DASHBOARD_FILES_DIRNAME).symlink_to(real)
        assert _backtest(f"/backtest/{config.DASHBOARD_FILES_DIRNAME}/build1/chunk-3.js"
                         ).status == 200

    @pytest.mark.parametrize("tail", [
        "../secrets.js", "%2e%2e/secrets.js", "build1/%2e%2e/%2e%2e/secrets.js",
        "build1%2f..%2f..%2fsecrets.js", "build1/chunk-3.js%00.js", "build1/a%5cb.js",
        "build1/notes.txt", "build1/outside.js", "build1/missing.js", "build1/chunk-3.js%0a",
        "build1/%7f.js"])
    def test_nothing_outside_the_chunk_files(self, checkout, tmp_path, tail):
        folder = checkout / config.DASHBOARD_FILES_DIRNAME / "build1"
        (folder / "outside.js").symlink_to(tmp_path / "outside.js")
        (folder / "a\\b.js").write_text("a backslash in its name", encoding="utf-8")
        (folder / "\x7f.js").write_text("a control character in its name", encoding="utf-8")
        response = _backtest(f"/backtest/{config.DASHBOARD_FILES_DIRNAME}/{tail}")
        assert response.status == 404

    def test_other_paths_are_404(self, checkout):
        for target in ("/", "/backtest_dashboard.html", "/backtest/secrets.js", "/api/live",
                       f"/{config.EDA_DASHBOARD_FILENAME}", f"/eda/{config.EDA_DASHBOARD_FILENAME}",
                       "/eda/x.js", "/eda/../secrets.js", "/eda//",
                       f"/{config.PAIR_DATA_PAGE_FILENAME}",
                       f"/pairs/{config.PAIR_DATA_PAGE_FILENAME}", "/pairs/x.js",
                       "/pairs/index.html", "/pairs//", "/pairs/../backtest/",
                       "/pairs/../secrets.js", "/pairs/%2e%2e/secrets.js", "/pairs/eda/",
                       "/pairs.html", "/Pairs/", "/PAIRS/",
                       f"/{config.MODEL_PAGE_FILENAME}",
                       f"/models/{config.MODEL_PAGE_FILENAME}", "/models/x.js",
                       "/models/index.html", "/models//", "/models/../backtest/",
                       "/models/../secrets.js", "/models/%2e%2e/secrets.js", "/models/eda/",
                       "/models.html", "/Models/", "/MODELS/"):
            assert _backtest(target).status == 404, target

    def test_an_unchanged_file_is_304(self, checkout):
        page = checkout / config.DASHBOARD_FILENAME
        os.utime(page, (1_700_000_000, 1_700_000_000))
        first = _backtest("/backtest/")
        modified = dict(first.headers)["Last-Modified"]
        assert modified == formatdate(1_700_000_000, usegmt=True)
        again = _backtest("/backtest/", headers={"If-Modified-Since": modified})
        assert (again.status, again.body) == (304, b"")
        older = _backtest("/backtest/", headers={
            "If-Modified-Since": formatdate(1_600_000_000, usegmt=True)})
        assert older.status == 200
        assert _backtest("/backtest/", headers={"If-Modified-Since": "not a date"}).status == 200
        tag = dict(first.headers)["ETag"]
        for match in (tag, f"W/{tag}", f'"other", {tag}', "*"):
            again = _backtest("/backtest/", headers={"If-None-Match": match})
            assert (again.status, dict(again.headers)["ETag"]) == (304, tag), match
        # If-None-Match decides when both are sent
        assert _backtest("/backtest/", headers={"If-None-Match": '"other"',
                                                "If-Modified-Since": modified}).status == 200

    def test_a_page_published_again_within_the_second_is_sent_again(self, checkout):
        page = checkout / config.DASHBOARD_FILENAME
        os.utime(page, (1_700_000_000, 1_700_000_000))
        first = dict(_backtest("/backtest/").headers)
        # A rebuild publishes by rename: a new file, the same whole second
        new = checkout / "new.html"
        new.write_text("<html>the new backtest, longer</html>", encoding="utf-8")
        os.utime(new, ns=(1_700_000_000_500_000_000, 1_700_000_000_500_000_000))
        os.replace(new, page)
        again = _backtest("/backtest/", headers={"If-None-Match": first["ETag"],
                                                 "If-Modified-Since": first["Last-Modified"]})
        assert again.status == 200 and dict(again.headers)["ETag"] != first["ETag"]

    def test_every_answer_may_be_framed_by_the_tab_page_only(self, checkout):
        for target in ("/backtest/", "/backtest", "/nothing",
                       f"/backtest/{config.DASHBOARD_FILES_DIRNAME}/build1/chunk-3.js"):
            headers = dict(_backtest(target).headers)
            ancestors = headers["Content-Security-Policy"].removeprefix("frame-ancestors ")
            assert ancestors.split() == [f"http://127.0.0.1:{config.LIVE_DASHBOARD_PORT}",
                                         f"http://localhost:{config.LIVE_DASHBOARD_PORT}"]
            assert "X-Frame-Options" not in headers
            assert not any(n.lower().startswith("access-control") for n in headers)
            assert headers["Cross-Origin-Resource-Policy"] == "same-site"

    @pytest.mark.parametrize("host", ["evil.com", PAGE_HOST, "127.0.0.1:8765", None])
    def test_a_wrong_host_is_refused(self, checkout, host):
        assert _backtest("/backtest/", host=host).status == 403

    def test_only_get_and_head(self, checkout):
        assert _backtest("/backtest/", method="POST").status == 405
        assert _backtest("/backtest/", method="HEAD").status == 200

    def test_only_a_path_is_answered(self, checkout):
        target = f"http://evil/backtest/{config.DASHBOARD_FILES_DIRNAME}/build1/chunk-3.js"
        assert _backtest(target).status == 400

    @pytest.mark.parametrize("site, mode, status", [
        ("cross-site", "no-cors", 403),          # another site's <script src>
        ("cross-site", "cors", 403),             # another site's fetch
        ("cross-site", None, 403),
        ("cross-site", "navigate", 200),         # localhost:8766 framing it, or a link
        ("same-site", "no-cors", 200),
        ("same-origin", "no-cors", 200),         # the page's own chunk files
        ("none", "navigate", 200),
        (None, None, 200)])
    def test_no_other_site_may_load_it(self, checkout, site, mode, status):
        headers = {name: value for name, value in (("Sec-Fetch-Site", site),
                                                    ("Sec-Fetch-Mode", mode)) if value}
        chunk = f"/backtest/{config.DASHBOARD_FILES_DIRNAME}/build1/chunk-3.js"
        for target in (chunk, "/backtest/"):
            assert _backtest(target, headers=headers).status == status, target

    def test_a_sec_fetch_site_given_twice_loads_nothing(self, checkout):
        request = _Request("GET", "/backtest/", BACKTEST_HOST,
                           {"host": BACKTEST_HOST, "sec-fetch-mode": "navigate"},
                           frozenset({"sec-fetch-site"}))
        assert BacktestApp().handle(request).status == 403


# The pages the backtest page's port serves besides the backtest page itself: each one's
# address without its closing slash, and the config constant that names its file
_FRAMED_PAGES = (("/eda", "EDA_DASHBOARD_FILENAME"), ("/pairs", "PAIR_DATA_PAGE_FILENAME"),
                 ("/models", "MODEL_PAGE_FILENAME"))


class _FramedPageRoutes:
    """
    What the Data page (/eda/), the Pairs page (/pairs/) and the Models page (/models/) share on the backtest page's port.

    Each is one file under config.PROJECT_ROOT (named by a config constant, read when
    a request is handled) shown at its address, with a short note in its place while the
    file is missing, under the backtest page's rules: its Host, method and cross-site
    checks, its framing headers and its 304 answers. A subclass names the route, the
    config constant of the file's name and the words its no-page note must hold, so each
    test holds for every page and each page is checked to be its own file, apart from the
    others.
    """

    route: str
    name_in_config: str
    no_page_words: tuple[str, ...]

    def _name(self) -> str:
        """The file's name, as config gives it now."""
        return getattr(config, self.name_in_config)

    def _others(self) -> list[tuple[str, str]]:
        """The address and file name, as config gives them now, of each other framed page."""
        return [(route, getattr(config, name)) for route, name in _FRAMED_PAGES
                if route != self.route]

    def test_the_address_without_its_slash_is_sent_on(self, checkout):
        response = _backtest(self.route)
        assert response.status == 308
        assert ("Location", f"{self.route}/") in response.headers
        assert response.content_type == "text/plain; charset=utf-8"
        # Framed like every other answer of this server
        assert dict(response.headers)["Content-Security-Policy"].startswith("frame-ancestors ")

    def test_the_page(self, checkout):
        response = _backtest(f"{self.route}/")
        assert response.status == 200
        assert response.body == checkout / self._name()
        assert response.content_type == "text/html; charset=utf-8"
        # Each page is its own file: the backtest page and the other pages are still theirs
        assert _backtest("/backtest/").body == checkout / config.DASHBOARD_FILENAME
        for route, name in self._others():
            assert _backtest(f"{route}/").body == checkout / name, route
            assert self._name() != name

    def test_no_page_yet(self, checkout):
        (checkout / self._name()).unlink()
        response = _backtest(f"{self.route}/")
        assert response.status == 200
        assert response.content_type == "text/html; charset=utf-8"
        for words in self.no_page_words:
            assert words in response.body, words
        # Nothing on it to run
        assert "<script" not in response.body
        # Framed like a page
        assert dict(response.headers)["Content-Security-Policy"].startswith("frame-ancestors ")
        # The other pages are not touched by it
        for route, name in self._others():
            assert _backtest(f"{route}/").body == checkout / name, route

    def test_an_unchanged_page_is_304(self, checkout):
        page = checkout / self._name()
        os.utime(page, (1_700_000_000, 1_700_000_000))
        first = _backtest(f"{self.route}/")
        headers = dict(first.headers)
        assert headers["Last-Modified"] == formatdate(1_700_000_000, usegmt=True)
        tag = headers["ETag"]
        again = _backtest(f"{self.route}/", headers={"If-None-Match": tag})
        assert (again.status, again.body, dict(again.headers)["ETag"]) == (304, b"", tag)
        since = _backtest(f"{self.route}/", headers={"If-Modified-Since": headers["Last-Modified"]})
        assert (since.status, since.body) == (304, b"")
        assert _backtest(f"{self.route}/", headers={"If-None-Match": '"other"'}).status == 200
        older = _backtest(f"{self.route}/", headers={
            "If-Modified-Since": formatdate(1_600_000_000, usegmt=True)})
        assert older.status == 200

    def test_a_query_string_changes_nothing(self, checkout):
        # Only the path picks the answer: the page comes with any query, and the 308 sends
        # the reader on to the plain address
        page = checkout / self._name()
        assert _backtest(f"{self.route}/?x=1").body == page
        assert _backtest(f"{self.route}/?").body == page
        sent_on = _backtest(f"{self.route}?x=1")
        assert sent_on.status == 308 and ("Location", f"{self.route}/") in sent_on.headers


class TestDataPageRoute(_FramedPageRoutes):
    """/eda/ on the backtest page's port: the Data page, under the backtest page's rules."""

    route = "/eda"
    name_in_config = "EDA_DASHBOARD_FILENAME"
    no_page_words = ("There is no Data page yet", "python3 -m kalshi_betting.backtest",
                     "python3 -m kalshi_betting.eda", "choose the Data tab again")


class TestPairsPageRoute(_FramedPageRoutes):
    """/pairs/ on the backtest page's port: the Pairs page, served exactly as the Data page is."""

    route = "/pairs"
    name_in_config = "PAIR_DATA_PAGE_FILENAME"
    no_page_words = ("There is no Pairs page yet", config.PAIR_DATA_FILENAME,
                     "python3 -m kalshi_betting.backtest",
                     "python3 -m kalshi_betting.backtest --pair-data-only",
                     "reload the dashboard and choose the Pairs tab")

    def test_the_note_names_only_commands_that_exist(self, checkout):
        # The note offers the backtest, which builds the page at its end, and the
        # backtest's flag that rebuilds the database and then the page: both the
        # command and the flag must be there in the backtest's own parser
        from kalshi_betting import backtest  # here only, to read its options

        (checkout / config.PAIR_DATA_PAGE_FILENAME).unlink()
        body = _backtest("/pairs/").body
        assert "<title>No Pairs page yet</title>" in body
        options = {option for action in backtest._build_parser()._actions
                   for option in action.option_strings}
        assert "--pair-data-only" in options and "--pair-data-only" in body


class TestModelsPageRoute(_FramedPageRoutes):
    """/models/ on the backtest page's port: the Models page, served exactly as the Data page is."""

    route = "/models"
    name_in_config = "MODEL_PAGE_FILENAME"
    no_page_words = ("There is no Models page yet", config.MODEL_PAGE_FILENAME,
                     "python3 -m kalshi_betting.backtest",
                     "python3 -m kalshi_betting.backtest --dashboard-only",
                     "--no-model-page",
                     "reload the dashboard and choose the Models tab")

    def test_the_note_names_only_commands_that_exist(self, checkout):
        # The note offers the backtest, which builds the page at its end, the backtest's
        # rebuild from its last saved results, and the flag that leaves the page out: every
        # flag it names must be one of the backtest's own options. It must not claim that
        # live trading uses the models either
        from kalshi_betting import backtest  # here only, to read its options

        (checkout / config.MODEL_PAGE_FILENAME).unlink()
        body = _backtest("/models/").body
        assert "<title>No Models page yet</title>" in body
        options = {option for action in backtest._build_parser()._actions
                   for option in action.option_strings}
        named = set(re.findall(r"--[a-z][a-z-]*", body))
        assert named == {"--dashboard-only", "--no-model-page"}
        assert named <= options
        for words in ("<a ", "<script", "<form"):
            assert words not in body, words
        assert "live trading" not in body.lower()
        # Only its words are in it: the file's name once, and nothing from the request
        assert body.count(config.MODEL_PAGE_FILENAME) == 1
        assert _backtest("/models/?x=%3Cscript%3E").body == body

    def test_the_note_names_the_eight_kinds_of_model_config_names(self, checkout):
        # The note types the eight names by hand (the dashboard reads no model constant that
        # holds them), so this is the one place they are held to config's: the kinds a
        # training run trains, in config's order (the average is not one of them)
        (checkout / config.MODEL_PAGE_FILENAME).unlink()
        body = _backtest("/models/").body
        names = [config.MODEL_NAMES[kind] for kind in config.MODEL_FILE_KINDS
                 if kind != config.MODEL_AVERAGE_KIND]
        assert len(names) == 8
        assert f"eight kinds of model ({', '.join(names[:-1])} and {names[-1]})" in body


class TestModelsSettings:
    """/api/models-settings: what changed in the saved settings since the Models page was built."""

    @staticmethod
    def _words(settings) -> dict:
        """Every setting in the words a backtest hands the page."""
        return {name: config.live_setting_text(name, getattr(settings, name))
                for name in config.LIVE_TOGGLE_FIELDS}

    @staticmethod
    def _page(checkout, record) -> None:
        """Write a Models page whose head holds this record, as the page's builder does."""
        (checkout / config.MODEL_PAGE_FILENAME).write_text(
            model_page._page_html("<p>figures</p>", record=record), encoding="utf-8")

    @staticmethod
    def _answer() -> dict:
        """Ask as the tab page's script does."""
        response = _get(PageApp(), "/api/models-settings", headers=LIVE_HEADER)
        assert response.status == 200
        assert dict(response.headers)["Cache-Control"] == "no-store"
        answer = json.loads(response.body)
        # Which copy of the page it is about; the copy's own test reads it
        assert bool(answer.pop("page")) == (
            config.PROJECT_ROOT / config.MODEL_PAGE_FILENAME).is_file()
        return answer

    def test_a_page_built_again_is_named_as_another_copy(self, checkout):
        def named() -> str:
            return json.loads(_get(PageApp(), "/api/models-settings",
                                   headers=LIVE_HEADER).body)["page"]
        self._page(checkout, None)
        first = named()
        assert named() == first
        page = checkout / config.MODEL_PAGE_FILENAME
        model_page._write_page(page, page.read_text(encoding="utf-8"))
        assert named() != first

    def test_a_change_no_figure_depends_on_is_not_listed(self, checkout):
        # The backtest trains its own models, measures its own k values and ranks pairs by
        # its own flag, so a new backtest would not change a figure for any of these
        settings = config.live_settings()
        config.save_live_defaults(settings, source="a test")
        words = {**self._words(settings), "pair_choice": "something else"}
        self._page(checkout, {"read_on": "", "settings": words})
        assert self._answer() == {"note": "", "rows": []}

    @pytest.mark.parametrize("name, one, other, kind", [
        ("model", "XGBoost (file a.joblib, fingerprint 1a…)",
         "XGBoost (file b.joblib, fingerprint 2b…)", "Logit (file c.joblib, fingerprint 3c…)"),
        ("category_k", "on (table 1a, 9 categories)", "on (table 2b, 8 categories)", "off"),
        ("k_by_days", "on (values 1a, 0-7 days 0.4)", "on (values 2b, 0-7 days 0.5)", "off")])
    def test_what_counts_as_a_change_of_model_or_table(self, name, one, other, kind):
        used = live_dashboard._part_used
        assert used(name, one) == used(name, other) != used(name, kind)

    def test_the_words_that_split_a_model_from_its_file_are_the_ones_config_writes(self):
        digest = "ab" * 32
        for model, title in config.MODEL_NAMES.items():
            pin = config.ModelPin(model, f"{model}-20260101T000000Z-{digest[:8]}.joblib", digest)
            assert live_dashboard._part_used(
                "model", config.live_setting_text("model", pin)) == title

    def test_nothing_is_said_while_nothing_has_changed(self, checkout):
        settings = dataclasses.replace(
            config.live_settings(), exclude_categories=('A "quoted" <name> & more',),
            exclude_tags=("Sports · Golf",))
        config.save_live_defaults(settings, source="a test")
        self._page(checkout, {"read_on": "Jan 2, 2026", "settings": self._words(settings)})
        assert self._answer() == {"note": "", "rows": []}

    def test_a_save_made_after_the_page_was_built_is_listed(self, checkout):
        before = dataclasses.replace(config.live_settings(), rebalance_wait_days=7,
                                     interval_discount=0.5, exclude_categories=None)
        self._page(checkout, {"read_on": "Jan 2, 2026", "settings": self._words(before)})
        config.save_live_defaults(before, source="a test")
        assert self._answer()["note"] == ""
        config.save_live_defaults(
            dataclasses.replace(before, rebalance_wait_days=1, interval_discount=0.6,
                                exclude_categories=("Politics",)), source="a test")
        answer = self._answer()
        assert answer["rows"] == [["k", "0.5", "0.6"],
                                  ["Exclude categories", "none", "Politics"],
                                  ["Wait after a trade", "7 days", "1 day"]]
        assert "have changed since this page's backtest read them on Jan 2, 2026." in answer["note"]
        assert "run a new full backtest" in answer["note"]

    @pytest.mark.parametrize("name", [name for name in config.LIVE_TOGGLE_FIELDS
                                      if name != "pair_choice"])
    def test_a_change_in_any_one_setting_is_noticed(self, checkout, name):
        settings = config.live_settings()
        config.save_live_defaults(settings, source="a test")
        self._page(checkout, {"read_on": "",
                              "settings": {**self._words(settings), name: "something else"}})
        answer = self._answer()
        assert [row[1:] for row in answer["rows"]] == [
            ["something else", config.live_setting_text(name, getattr(settings, name))]]
        # With no day recorded the sentence still reads
        assert "backtest read them. The figures" in answer["note"]

    def test_a_setting_the_page_does_not_know_is_left_out(self, checkout):
        settings = config.live_settings()
        config.save_live_defaults(settings, source="a test")
        words = self._words(settings)
        del words["size_cap"]
        self._page(checkout, {"read_on": "", "settings": {**words, "an old setting": "on"}})
        assert self._answer() == {"note": "", "rows": []}

    def test_a_page_with_nothing_to_compare_says_nothing(self, checkout):
        config.save_live_defaults(config.live_settings(), source="a test")
        self._page(checkout, None)
        assert self._answer() == {"note": "", "rows": []}
        (checkout / config.MODEL_PAGE_FILENAME).unlink()
        assert self._answer() == {"note": "", "rows": []}

    @pytest.mark.parametrize("content", [
        "<html>a page built before the tag</html>",
        '<meta name="kalshi-settings-used" content="{not json">',
        '<meta name="kalshi-settings-used" content="[]">',
        '<meta name="kalshi-settings-used" content="{}">',
        '<meta name="kalshi-settings-used" content="{&quot;read_on&quot;: &quot;&quot;, '
        '&quot;settings&quot;: 3}">'])
    def test_a_page_that_does_not_say_its_settings_is_called_unchecked(self, checkout, content):
        config.save_live_defaults(config.live_settings(), source="a test")
        (checkout / config.MODEL_PAGE_FILENAME).write_text(content, encoding="utf-8")
        assert self._answer() == {"note": live_dashboard._SETTINGS_NO_RECORD, "rows": []}

    def test_settings_missing_on_either_side(self, checkout):
        self._page(checkout, {"read_on": "", "settings": self._words(config.live_settings())})
        config.LIVE_DEFAULTS_FILE.unlink(missing_ok=True)
        assert self._answer() == {"note": live_dashboard._SETTINGS_NONE_SAVED, "rows": []}
        config.LIVE_DEFAULTS_FILE.write_text("{broken", encoding="utf-8")
        assert self._answer() == {"note": live_dashboard._SETTINGS_UNREADABLE, "rows": []}
        config.LIVE_DEFAULTS_FILE.unlink()
        config.save_live_defaults(config.live_settings(), source="a test")
        self._page(checkout, {"read_on": "", "settings": None})
        assert self._answer() == {"note": live_dashboard._SETTINGS_FIRST_SAVED, "rows": []}
        # None saved then and none now: nothing has changed
        config.LIVE_DEFAULTS_FILE.unlink()
        assert self._answer() == {"note": "", "rows": []}

    def test_only_the_page_s_own_script_may_ask(self, checkout):
        app = PageApp()
        for headers in (None, {config.LIVE_DASHBOARD_REQUEST_HEADER: "0"},
                        {**LIVE_HEADER, "Sec-Fetch-Site": "cross-site"},
                        {**LIVE_HEADER, "Sec-Fetch-Site": "same-site"}):
            response = _get(app, "/api/models-settings", headers=headers)
            assert response.status == 403 and "rows" not in response.body
        assert _get(app, "/api/models-settings", method="HEAD", headers=LIVE_HEADER).status == 405


class TestModelsSettingsOnThePage:
    """The Models tab shows what /api/models-settings answers, above the page."""

    _CHANGED = {"page": "one", "note": "They changed.", "rows": [["k", "0.5", "0.6"]]}
    _SAME = {"page": "one", "note": "", "rows": []}

    def _run(self, tmp_path, answers, steps):
        """Load the tab page (its account read fails), then answer each check in turn."""
        return _run_live_script(tmp_path, [{"network_error": True}, *answers],
                                [["settle"], *steps])

    def test_each_visit_asks_again_and_shows_the_answer(self, tmp_path):
        snaps = self._run(
            tmp_path, [{"status": 200, "body": self._CHANGED}, {"status": 200, "body": self._SAME}],
            [["snap", "before"], ["click", "tab-models"], ["settle"], ["snap", "changed"],
             ["click", "tab-models"], ["settle"], ["snap", "again"],
             ["click", "tab-trading"], ["click", "tab-models"], ["settle"], ["snap", "same"]])
        assert not [f for f in snaps["before"]["fetches"] if "models" in f["url"]]
        [asked] = snaps["changed"]["fetches"]
        assert asked == {"url": "/api/models-settings", "cache": "no-store",
                         "headers": {config.LIVE_DASHBOARD_REQUEST_HEADER: "1"}}
        shown = snaps["changed"]["el"]
        assert not shown["models-settings"]["hidden"]
        assert not shown["models-settings-table"]["hidden"]
        assert shown["models-settings-note"]["text"] == "They changed."
        assert _cells(snaps["changed"], "models-settings-rows") == [["k", "0.5", "0.6"]]
        # The tab clicked while it is shown asks nothing
        assert snaps["again"]["fetches"] == []
        assert snaps["same"]["el"]["models-settings"]["hidden"]
        assert _cells(snaps["same"], "models-settings-rows") == []

    def test_a_page_built_since_it_was_shown_is_loaded_with_its_note(self, tmp_path):
        # Otherwise the note would go away while the old page stayed on screen
        newer = {**self._SAME, "page": "two"}
        again = [["click", "tab-live"], ["click", "tab-models"], ["settle"]]
        snaps = self._run(
            tmp_path, [{"status": 200, "body": body}
                       for body in (self._CHANGED, self._CHANGED, newer, newer)],
            [["click", "tab-models"], ["settle"], ["snap", "first"], *again, ["snap", "kept"],
             *again, ["snap", "rebuilt"], *again, ["snap", "kept again"]])
        loads = [snaps[name]["loads"]["models-frame"]
                 for name in ("first", "kept", "rebuilt", "kept again")]
        assert loads == [1, 1, 2, 2]
        assert snaps["rebuilt"]["el"]["models-frame"]["src"] == live_dashboard.MODELS_URL
        assert snaps["rebuilt"]["el"]["models-settings"]["hidden"]

    def test_only_the_latest_check_is_shown(self, tmp_path):
        # Two visits before either answer. An answer that cannot be read takes the script
        # longer to give up on than a good one takes to show, so the first visit's failure
        # comes last, and must not replace what the second visit found
        snaps = self._run(
            tmp_path, [{"status": 200, "bad_json": True}, {"status": 200, "body": self._CHANGED}],
            [["click", "tab-models"], ["click", "tab-live"], ["click", "tab-models"],
             ["settle"], ["snap", "end"]])
        assert snaps["end"]["el"]["models-settings-note"]["text"] == "They changed."

    @pytest.mark.parametrize("answer", [
        {"network_error": True}, {"status": 500, "body": {"error": "x"}},
        {"status": 200, "bad_json": True}])
    def test_a_check_that_fails_says_so(self, tmp_path, answer):
        snaps = self._run(tmp_path, [answer],
                          [["click", "tab-models"], ["settle"], ["snap", "end"]])
        shown = snaps["end"]["el"]
        assert not shown["models-settings"]["hidden"]
        assert shown["models-settings-table"]["hidden"]
        assert shown["models-settings-note"]["text"] == live_dashboard._SCRIPT_TEXT[
            "settings_unchecked"]
        # The page itself is shown all the same
        assert shown["models-frame"]["src"] == live_dashboard.MODELS_URL


# ---- the socket side --------------------------------------------------------------

@pytest.fixture
def serve():
    """
    Start a real server for an application on a loopback port the operating system chooses.

    Skipped where the sandbox refuses to bind a port. Every server is
    stopped and closed after the test.

    Yields:
        Callable: start(make) takes a function of the port returning the
            application, and returns the port.
    """
    started = []

    def start(make) -> int:
        try:
            server = ThreadingHTTPServer(("127.0.0.1", 0), live_dashboard._Handler)
        except PermissionError as exc:
            pytest.skip(f"this sandbox does not allow binding a local port: {exc}")
        server.app = make(server.server_address[1])
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05},
                                  daemon=True)
        thread.start()
        started.append((server, thread))
        return server.server_address[1]

    yield start
    for server, thread in started:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _over_socket(port: int, method: str, target: str, headers: dict | None = None):
    """Send one request over the socket and read the whole answer."""
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        connection.request(method, target, headers=headers or {})
        response = connection.getresponse()
        return response.status, dict(response.getheaders()), response.read()
    finally:
        connection.close()


class TestOverASocket:
    def test_get_and_head_of_the_page(self, serve):
        port = serve(lambda port: PageApp(port))
        status, headers, body = _over_socket(port, "GET", "/")
        assert status == 200 and body.decode("utf-8") == live_dashboard._SHELL
        assert int(headers["Content-Length"]) == len(body)
        status, headers, body = _over_socket(port, "HEAD", "/")
        assert status == 200 and body == b""
        assert int(headers["Content-Length"]) == len(live_dashboard._SHELL.encode("utf-8"))

    def test_another_method_is_405(self, serve):
        port = serve(lambda port: PageApp(port))
        status, headers, _ = _over_socket(port, "POST", "/api/live", LIVE_HEADER)
        assert status == 405 and headers["X-Frame-Options"] == "DENY"

    def test_a_streamed_file_is_sent_whole(self, serve, checkout, monkeypatch):
        monkeypatch.setattr(config, "LIVE_DASHBOARD_FILE_BLOCK_BYTES", 4096)
        page = checkout / config.DASHBOARD_FILENAME
        data = os.urandom(300_000)
        page.write_bytes(data)
        port = serve(lambda port: BacktestApp(port))
        status, headers, body = _over_socket(port, "GET", "/backtest/")
        assert status == 200 and body == data and int(headers["Content-Length"]) == len(data)
        status, headers, body = _over_socket(port, "HEAD", "/backtest/")
        assert status == 200 and body == b"" and int(headers["Content-Length"]) == len(data)

    def test_a_file_gone_before_it_is_opened_is_404(self, serve, tmp_path):
        gone = tmp_path / "gone.js"

        class Gone(BacktestApp):
            def handle(self, request):
                return _Response(200, gone, "text/javascript; charset=utf-8",
                                 live_dashboard._FRAMED_HEADERS)

        port = serve(lambda port: Gone(port))
        status, headers, body = _over_socket(port, "GET", "/backtest/x.js")
        assert status == 404 and body == b"No such file.\n"
        assert headers["Content-Security-Policy"].startswith("frame-ancestors")

    def test_a_header_given_twice_is_not_read(self, serve):
        reads = _Reads()
        port = serve(lambda port: PageApp(port, build=reads))
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            connection.putrequest("GET", "/api/live")
            connection.putheader(config.LIVE_DASHBOARD_REQUEST_HEADER, "1")
            connection.putheader(config.LIVE_DASHBOARD_REQUEST_HEADER, "1")
            connection.endheaders()
            response = connection.getresponse()
            assert response.status == 403
            response.read()
        finally:
            connection.close()
        assert reads.calls == 0
        status, _, body = _over_socket(port, "GET", "/api/live", LIVE_HEADER)
        assert (status, body, reads.calls) == (200, b'{"status": "ok"}', 1)

    @pytest.mark.parametrize("sites", [("cross-site", "cross-site"),
                                       ("cross-site", "same-origin")])
    def test_a_sec_fetch_site_given_twice_reads_nothing(self, serve, sites):
        reads = _Reads()
        port = serve(lambda port: PageApp(port, build=reads))
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            connection.putrequest("GET", "/api/live")
            connection.putheader(config.LIVE_DASHBOARD_REQUEST_HEADER, "1")
            connection.putheader("Sec-Fetch-Site", sites[0])
            connection.putheader("sec-fetch-site", sites[1])
            connection.endheaders()
            response = connection.getresponse()
            assert response.status == 403
            response.read()
        finally:
            connection.close()
        assert reads.calls == 0

    def test_a_failure_on_the_account_data_is_json(self, serve):
        class Broken(PageApp):
            def _live(self):
                raise RuntimeError("broken")

        port = serve(lambda port: Broken(port))
        status, headers, body = _over_socket(port, "GET", "/api/live", LIVE_HEADER)
        assert status == 500 and headers["Content-Type"] == "application/json; charset=utf-8"
        assert json.loads(body)["error"].startswith("Something went wrong answering")

    def test_a_file_swapped_after_its_check_is_not_sent(self, serve, checkout, tmp_path,
                                                        monkeypatch):
        folder = checkout / config.DASHBOARD_FILES_DIRNAME / "build1"
        (tmp_path / "secret.js").write_text("SECRET-OUTSIDE\n", encoding="utf-8")
        checked = live_dashboard._file

        def swap_after_the_check(path, content_type, request):
            response = checked(path, content_type, request)
            (folder / "chunk-3.js").unlink()
            (folder / "chunk-3.js").symlink_to(tmp_path / "secret.js")
            return response

        monkeypatch.setattr(live_dashboard, "_file", swap_after_the_check)
        port = serve(lambda port: BacktestApp(port))
        status, _, body = _over_socket(
            port, "GET", f"/backtest/{config.DASHBOARD_FILES_DIRNAME}/build1/chunk-3.js")
        assert status == 404 and b"SECRET" not in body

    def test_another_program_s_health_is_none(self, serve):
        port = serve(lambda port: BacktestApp(port))
        assert live_dashboard._running_dashboard(f"http://127.0.0.1:{port}") is None


# ---- reading the account ----------------------------------------------------------

class _Transport:
    """A client's rest_client stand-in: records what each request was given."""

    def __init__(self):
        self.calls = []

    def request(self, method, url, headers=None, body=None, post_params=None,
                _request_timeout=None):
        self.calls.append({"method": method, "url": url, "timeout": _request_timeout})
        return SimpleNamespace(status=200, data=b'{"ok": true}', reason="OK")


def _client() -> SimpleNamespace:
    """A stand-in KalshiClient: its transport and its signing."""
    auth = SimpleNamespace(create_auth_headers=lambda method, path: {"sig": "x"})
    return SimpleNamespace(rest_client=_Transport(), kalshi_auth=auth)


class TestReader:
    def test_every_request_of_this_server_s_client_has_its_timeouts(self):
        client = live_dashboard._with_timeouts(_client())
        # The signed read every Kalshi request of live_portfolio and historical goes through
        historical._signed_raw_get(client, "/trade-api/v2/portfolio/fills", limit=1)
        client.rest_client.request("GET", "https://x", headers={}, _request_timeout=999)
        assert [c["timeout"] for c in client.rest_client.calls] == [
            config.LIVE_KALSHI_TIMEOUT_SECONDS] * 2
        assert config.LIVE_KALSHI_TIMEOUT_SECONDS == (10, 60)
        # Only this client's transport is changed
        other = _client()
        other.rest_client.request("GET", "https://x")
        assert other.rest_client.calls[-1]["timeout"] is None

    @pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH", "HEAD", "get"])
    def test_this_server_s_client_sends_nothing_but_gets(self, method):
        client = live_dashboard._with_timeouts(_client())
        with pytest.raises(RuntimeError, match="GET requests only"):
            client.rest_client.request(method, "https://x/trade-api/v2/portfolio/events/orders",
                                        headers={}, body={"x": 1})
        assert client.rest_client.calls == []

    def test_a_read(self, monkeypatch, caplog):
        built, seen = [], {}
        client = _client()
        monkeypatch.setattr(historical, "build_prod_live_client",
                            lambda: built.append(1) or client)
        monkeypatch.setattr(historical, "load_series_categories",
                            lambda c: {"KXCRYPTO": ("Crypto", ("BTC",))})
        view = _view()

        def build_live_view(c, *, risk_free, series_categories, trade_logs):
            seen.update(client=c, risk_free=risk_free, series=series_categories,
                        logs=trade_logs)
            return view

        monkeypatch.setattr(live_portfolio, "build_live_view", build_live_view)
        rates = live_dashboard._RiskFree()
        rates.current = treasury.RiskFreeRates((), treasury.SOURCE_UNAVAILABLE, None)
        rates.tried.set()
        reader = live_dashboard._LiveReader(rates)
        with caplog.at_level(logging.INFO):
            text = reader()
            reader()
        assert json.loads(text) == json.loads(json.dumps(payload(view)))
        assert built == [1]                       # built once, on the first read
        assert seen == {"client": client, "risk_free": rates.current,
                        "series": {"KXCRYPTO": ("Crypto", ("BTC",))},
                        "logs": live_portfolio.trade_log_paths()}
        lines = config.LIVE_PORTFOLIO_LOG_FILE.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 2
        assert ("Read the account: cash $90.91, 3 holdings worth $13.50 at the midpoint "
                "(Kalshi: $12.25)") in caplog.text
        # The client was given this server's timeouts
        client.rest_client.request("GET", "https://x")
        assert client.rest_client.calls[-1]["timeout"] == config.LIVE_KALSHI_TIMEOUT_SECONDS

    def test_credentials_that_cannot_be_read_are_a_502_and_tried_again(self, monkeypatch):
        attempts = []

        def build():
            attempts.append(1)
            raise FileNotFoundError("secrets.json")

        monkeypatch.setattr(historical, "build_prod_live_client", build)
        app = PageApp(build=live_dashboard._LiveReader(live_dashboard._RiskFree()))
        for _ in range(2):
            response = _get(app, "/api/live", headers=LIVE_HEADER)
            assert response.status == 502
            assert json.loads(response.body)["error"] == (
                "Could not read the account from Kalshi: FileNotFoundError: secrets.json")
        assert attempts == [1, 1]
        # The page itself still comes up
        assert _get(app, "/").status == 200

    def test_the_t_bill_yields_are_kept_fresh(self, monkeypatch):
        rates = treasury.RiskFreeRates((), treasury.SOURCE_UNAVAILABLE, None)
        calls = []
        monkeypatch.setattr(treasury, "load_risk_free_rates", lambda: calls.append(1) or rates)
        monkeypatch.setattr(config, "LIVE_RISK_FREE_REFRESH_SECONDS", 0.01)
        holder, stop = live_dashboard._RiskFree(), threading.Event()
        assert holder.current is None
        thread = threading.Thread(target=holder.keep_fresh, args=(stop,), daemon=True)
        thread.start()
        deadline = time.monotonic() + 5
        while len(calls) < 3 and time.monotonic() < deadline:
            time.sleep(0.01)
        stop.set()
        thread.join(5)
        assert len(calls) >= 3 and holder.current is rates and not thread.is_alive()
        assert holder.tried.is_set()

    def test_the_first_read_waits_for_the_first_download(self, monkeypatch):
        rates = treasury.RiskFreeRates((), treasury.SOURCE_UNAVAILABLE, None)
        gate = threading.Event()

        def download():
            assert gate.wait(10)
            return rates

        monkeypatch.setattr(treasury, "load_risk_free_rates", download)
        monkeypatch.setattr(config, "LIVE_RISK_FREE_REFRESH_SECONDS", 60)
        holder, stop = live_dashboard._RiskFree(), threading.Event()
        thread = threading.Thread(target=holder.keep_fresh, args=(stop,), daemon=True)
        thread.start()
        got = []
        reader = threading.Thread(target=lambda: got.append(holder.first()))
        reader.start()
        time.sleep(0.2)
        assert got == []                          # still waiting for the download
        gate.set()
        reader.join(5)
        stop.set()
        thread.join(5)
        assert got == [rates]

    def test_a_download_that_does_not_land_in_time_is_not_waited_for(self, monkeypatch):
        monkeypatch.setattr(config, "LIVE_RISK_FREE_FIRST_WAIT_SECONDS", 0.05)
        holder = live_dashboard._RiskFree()
        started = time.monotonic()
        assert holder.first() is None
        assert time.monotonic() - started < 5


# ---- main ---------------------------------------------------------------------------

def _run_main(argv: list[str]) -> str:
    """
    Run live_dashboard.main with the root logger's handlers set aside.

    main configures logging with basicConfig, which does nothing while the
    root logger has handlers (pytest adds its own), so they are set aside for
    the call and put back after it, whatever it raises.

    Returns:
        str: The log file's text ("" when it was never written).
    """
    root = logging.getLogger()
    saved_handlers, saved_level = root.handlers[:], root.level
    for handler in saved_handlers:
        root.removeHandler(handler)
    try:
        live_dashboard.main(argv)
    finally:
        for handler in root.handlers[:]:
            handler.close()
            root.removeHandler(handler)
        for handler in saved_handlers:
            root.addHandler(handler)
        root.setLevel(saved_level)
    log = Path(config.LIVE_DASHBOARD_LOG_FILE)
    return log.read_text(encoding="utf-8") if log.exists() else ""


@pytest.fixture
def run_main(monkeypatch):
    """
    Run main with the servers, the browser, the client builder and the T-bill download replaced.

    Yields:
        dict: "servers" (each fake server, by port), "busy" (ports whose bind
            fails as taken), "listening" (ports another program already
            answers on), "running" (what the stand-in for _running_dashboard
            answers), "opened" (each address opened), "rates" (set when the
            yields were downloaded) and "interrupt" (whether serve_forever
            raises KeyboardInterrupt, True by default).
    """
    state = {"servers": {}, "busy": set(), "listening": set(), "running": None, "opened": [],
             "rates": threading.Event(), "interrupt": True, "asked": []}

    class FakeServer:
        """Records how it was made and used; serves nothing."""

        def __init__(self, address, handler):
            if address[1] in state["busy"]:
                raise OSError(errno.EADDRINUSE, "Address already in use")
            self.address, self.handler = address, handler
            self.served = self.shut = self.closed = False
            state["servers"][address[1]] = self

        def serve_forever(self, poll_interval=0.5):
            self.served = True
            if self is state["servers"].get(config.LIVE_DASHBOARD_PORT) and state["interrupt"]:
                raise KeyboardInterrupt

        def shutdown(self):
            self.shut = True

        def server_close(self):
            self.closed = True

    def running_dashboard(base):
        state["asked"].append(base)
        return state["running"]

    def no_client():
        raise AssertionError("main built a Kalshi client")

    rates = treasury.RiskFreeRates((), treasury.SOURCE_UNAVAILABLE, None)
    monkeypatch.setattr(live_dashboard, "_Server", FakeServer)
    monkeypatch.setattr(live_dashboard, "_port_answers",
                        lambda host, port: port in state["listening"])
    monkeypatch.setattr(live_dashboard, "_running_dashboard", running_dashboard)
    monkeypatch.setattr(live_dashboard.webbrowser, "open", state["opened"].append)
    monkeypatch.setattr(historical, "build_prod_live_client", no_client)
    monkeypatch.setattr(treasury, "load_risk_free_rates",
                        lambda: state["rates"].set() or rates)
    yield state


class TestMain:
    BASE = f"http://127.0.0.1:{config.LIVE_DASHBOARD_PORT}"

    def test_it_serves_both_tabs_until_ctrl_c(self, run_main):
        log = _run_main([])
        servers = run_main["servers"]
        assert set(servers) == {config.LIVE_DASHBOARD_PORT, config.LIVE_BACKTEST_PORT}
        page, backtest = servers[config.LIVE_DASHBOARD_PORT], servers[config.LIVE_BACKTEST_PORT]
        assert page.address == (config.LIVE_DASHBOARD_HOST, config.LIVE_DASHBOARD_PORT)
        assert isinstance(page.app, PageApp) and isinstance(backtest.app, BacktestApp)
        assert page.handler is backtest.handler is live_dashboard._Handler
        assert page.served and page.closed and backtest.shut and backtest.closed
        assert run_main["opened"] == [f"{self.BASE}/"]
        assert run_main["rates"].wait(5)
        assert f"Live dashboard at {self.BASE}/" in log and "Live dashboard stopped" in log
        # The line that gives the page's address names every tab the page has but Run
        assert (f"Open {self.BASE}/ for the Portfolio, Backtest, Trading, Scheduler, Data, "
                "Pairs and Models tabs") in log
        assert run_main["asked"] == []

    def test_no_browser(self, run_main):
        _run_main(["--no-browser"])
        assert run_main["opened"] == []

    def test_it_turns_ctrl_c_back_on(self, run_main, monkeypatch):
        # start_dashboard.sh starts it in the background, where a job begins
        # with Ctrl-C ignored: main makes Ctrl-C stop it again
        calls = []
        monkeypatch.setattr(live_dashboard.signal, "signal",
                            lambda signum, handler: calls.append((signum, handler)))
        _run_main(["--no-browser"])
        assert calls == [(signal.SIGINT, signal.default_int_handler)]

    def test_this_checkout_s_running_dashboard_has_its_page_opened(self, run_main, capsys):
        run_main["busy"].add(config.LIVE_DASHBOARD_PORT)
        run_main["running"] = live_dashboard._Running(str(config.PROJECT_ROOT.resolve()),
                                                      live_dashboard._code_fingerprint())
        assert _run_main([]) == ""
        assert run_main["opened"] == [f"{self.BASE}/"]
        assert run_main["asked"] == [self.BASE]
        assert run_main["servers"] == {}
        assert "This checkout's live dashboard is already running" in capsys.readouterr().err
        assert not Path(config.LIVE_DASHBOARD_LOG_FILE).exists()

    @pytest.mark.parametrize("running, words", [
        (None, "is in use by another program"),
        ("older code", "stop it (Ctrl-C in its terminal) and start it again"),
        ("another checkout", "is served by the live dashboard of /somewhere/else")])
    def test_anything_else_on_the_port_is_refused(self, run_main, capsys, running, words):
        run_main["busy"].add(config.LIVE_DASHBOARD_PORT)
        root = str(config.PROJECT_ROOT.resolve())
        run_main["running"] = {
            None: None,
            "older code": live_dashboard._Running(root, "0" * 64),
            "another checkout": live_dashboard._Running("/somewhere/else",
                                                        live_dashboard._LOADED_CODE)}[running]
        with pytest.raises(SystemExit) as stopped:
            _run_main([])
        assert stopped.value.code == 2
        assert words in capsys.readouterr().err
        assert run_main["opened"] == [] and run_main["servers"] == {}
        assert not Path(config.LIVE_DASHBOARD_LOG_FILE).exists()

    def test_the_backtest_port_taken_is_refused(self, run_main, capsys):
        run_main["busy"].add(config.LIVE_BACKTEST_PORT)
        with pytest.raises(SystemExit) as stopped:
            _run_main([])
        assert stopped.value.code == 2
        assert f"port {config.LIVE_BACKTEST_PORT} is in use" in capsys.readouterr().err
        assert run_main["servers"][config.LIVE_DASHBOARD_PORT].closed
        assert not Path(config.LIVE_DASHBOARD_LOG_FILE).exists()

    def test_a_program_already_answering_on_the_page_port_is_asked_what_it_is(self, run_main,
                                                                             capsys):
        # On macOS binding 127.0.0.1 succeeds beside a program listening on
        # 0.0.0.0, so a port that accepts a connection counts as taken
        run_main["listening"].add(config.LIVE_DASHBOARD_PORT)
        with pytest.raises(SystemExit) as stopped:
            _run_main([])
        assert stopped.value.code == 2
        assert "is in use by another program" in capsys.readouterr().err
        assert run_main["asked"] == [self.BASE] and run_main["servers"] == {}

    def test_a_program_already_answering_on_the_backtest_port_is_refused(self, run_main,
                                                                        capsys):
        run_main["listening"].add(config.LIVE_BACKTEST_PORT)
        with pytest.raises(SystemExit) as stopped:
            _run_main([])
        assert stopped.value.code == 2
        assert f"port {config.LIVE_BACKTEST_PORT} is in use" in capsys.readouterr().err
        assert run_main["servers"] == {}

    def test_the_servers_let_a_burst_of_connections_wait(self):
        assert issubclass(live_dashboard._Server, ThreadingHTTPServer)
        assert live_dashboard._Server.request_queue_size == config.LIVE_DASHBOARD_LISTEN_BACKLOG
        assert config.LIVE_DASHBOARD_LISTEN_BACKLOG >= 64
        assert live_dashboard._Server.daemon_threads is True


@pytest.fixture
def guarded_bind(monkeypatch):
    """main's binds: real, but one that succeeds fails the test (the port should have been taken)."""
    real = ThreadingHTTPServer

    def bind(address, handler):
        server = real(address, handler)
        server.server_close()
        raise AssertionError(f"main bound {address} although the port was taken")

    monkeypatch.setattr(live_dashboard, "_Server", bind)
    monkeypatch.setattr(historical, "build_prod_live_client",
                        lambda: pytest.fail("main built a Kalshi client"))


class TestBusyPortOverASocket:
    def test_this_checkout_s_dashboard_is_reused(self, serve, guarded_bind, monkeypatch, capsys):
        port = serve(lambda port: PageApp(port))
        monkeypatch.setattr(config, "LIVE_DASHBOARD_PORT", port)
        opened = []
        monkeypatch.setattr(live_dashboard.webbrowser, "open", opened.append)
        _run_main([])
        assert opened == [f"http://127.0.0.1:{port}/"]
        assert not Path(config.LIVE_DASHBOARD_LOG_FILE).exists()

    def test_a_program_listening_on_every_address_is_not_taken_over(self, guarded_bind,
                                                                     monkeypatch, capsys):
        other = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            try:
                other.bind(("0.0.0.0", 0))
            except PermissionError as exc:
                pytest.skip(f"this sandbox does not allow binding a local port: {exc}")
            other.listen(5)
            monkeypatch.setattr(config, "LIVE_DASHBOARD_PORT", other.getsockname()[1])
            monkeypatch.setattr(config, "LIVE_DASHBOARD_HEALTH_TIMEOUT_SECONDS", 0.5)
            with pytest.raises(SystemExit) as stopped:
                _run_main(["--no-browser"])
        finally:
            other.close()
        assert stopped.value.code == 2
        assert "is in use by another program" in capsys.readouterr().err


# ---- the page's script ----------------------------------------------------------------

_HARNESS = Path(__file__).parent / "js" / "live_harness.js"
_JSC = Path("/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc")
# The addresses set as the page starts, which every snapshot's srcSets counts:
# the Trading frame's, loaded at once so it opens on the live defaults in force
_AT_START = 1


def _js_runtime() -> str | None:
    """node when installed (CI's runners have it), else macOS's JavaScriptCore shell; None when neither is."""
    node = shutil.which("node")
    if node:
        return node
    return str(_JSC) if _JSC.exists() else None


def _hidden_at_start() -> list[str]:
    """The ids of the elements the tab page's markup hides (its hidden attribute), in page order."""
    markup = live_dashboard._SHELL.split("<body>", 1)[1].split("<script>", 1)[0]
    return [re.search(r'\bid="([^"]+)"', tag).group(1)
            for tag in re.findall(r"<[a-z]+\s[^>]*>", markup)
            if re.search(r"\shidden(?=[\s>])", tag) and re.search(r'\bid="', tag)]


def _run_live_script(tmp_path: Path, answers: list, steps: list, *,
                     plotly: bool = True) -> dict:
    """
    Run the tab page's script under tests/js/live_harness.js.

    Args:
        tmp_path (Path): Where the assembled program is written.
        answers (list): The answers its requests get, in order (see the harness).
        steps (list): The harness's steps (["settle"], ["click", id], ["timers"] (the time
            passing: every pending timer runs), ["message", {origin, source, data}] (a page
            sending the tab page a message; source is the id of the frame whose window sent
            it, or None for a window no frame holds), ["load", id] (that frame finished
            loading its next page; "old:" and an id for the frame last swapped out under that
            id), ["snap", name]). A snapshot's
            "timers" are the delays, in milliseconds, of the timers still pending; its
            "posted" the messages the script sent to frames since the snapshot before; its
            "loads" the addresses set on each frame so far, by id.
        plotly (bool): Keyword-only. Whether the chart library loaded.

    Returns:
        dict: The snapshots the steps took, by name.
    """
    runtime = _js_runtime()
    if runtime is None:
        pytest.skip("no JavaScript runtime (node or jsc) to run the page script with")
    ids = sorted(set(re.findall(r'\bid="([^"]+)"', live_dashboard._SHELL)))
    program = "\n".join([
        _HARNESS.read_text(encoding="utf-8"),
        *(f"__IDS[{json.dumps(i)}] = true;" for i in ids),
        *(f"__HIDDEN[{json.dumps(i)}] = true;" for i in _hidden_at_start()),
        f"__ANSWERS = {json.dumps(answers)};",
        f"__NO_PLOTLY = {json.dumps(not plotly)};",
        "__install();",
        live_dashboard._SCRIPT,
        f"__step({json.dumps(steps)}, 0);",
    ])
    path = tmp_path / "live_run.js"
    path.write_text(program, encoding="utf-8")
    done = subprocess.run([runtime, str(path)], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


def _cells(snap: dict, element: str) -> list[list[str]]:
    """A table body's cell texts, row by row."""
    return [[c["text"] for c in row["cells"]] for row in snap["el"][element]["rows"]]


class TestPageScript:
    def test_the_first_render(self, tmp_path):
        data = payload(_view(warnings=("A1: Kalshi holds 12 YES",)))
        snap = _run_live_script(tmp_path, [{"status": 200, "body": data}],
                                [["settle"], ["snap", "shown"]])["shown"]
        assert snap["fetches"] == [{"url": "/api/live", "cache": "no-store",
                                    "headers": LIVE_HEADER}]
        el = snap["el"]
        assert el["live-status"]["text"] == data["status"]
        assert el["live-status"]["className"] == "status"
        assert el["live-refresh"]["disabled"] is False
        first = data["periods"][0]
        for key, _ in live_dashboard.CARD_LABELS:
            card = first["cards"][key]
            assert (el[f"card-{key}"]["text"], el[f"card-{key}"]["className"],
                    el[f"card-{key}"]["title"]) == (card["text"], f"card-value {card['tone']}",
                                                    card["title"])
        assert el["live-range"]["text"] == first["note"]
        assert el["live-trades"]["text"] == first["trades"]
        assert [el[f"period-{i}"]["attrs"]["aria-pressed"]
                for i in range(len(data["periods"]))] == ["true"] + ["false"] * (
                    len(config.LIVE_DASHBOARD_PERIODS) - 1)
        assert [(p["call"], p["id"]) for p in snap["plots"]] == [
            ("react", "live-area"), ("react", "live-groups"), ("relayout", "live-area")]
        assert snap["plots"][0]["data"] == data["breakdowns"][0]["area"]["data"]
        returns = data["breakdowns"][0]["returns"][0]["usd"]
        assert snap["plots"][1]["data"] == returns["bars"]["data"]
        assert snap["plots"][2]["update"] == {"xaxis.range": first["range"]}
        assert snap["plots"][0]["config"] == {"responsive": True, "displaylogo": False}
        assert _cells(snap, "live-holdings") == [r["cells"] for r in first["holdings"]["rows"]]
        assert _cells(snap, "live-holdings-foot") == [r["cells"] for r in first["holdings"]["foot"]]
        first_row = el["live-holdings"]["rows"][0]["cells"]
        assert first_row[0]["title"] == first["holdings"]["rows"][0]["tip"]
        assert first_row[8]["border"] == f"4px solid {first['holdings']['rows'][0]['swatch'][1]}"
        assert el["live-holdings-range"]["text"] == first["note"]
        assert el["live-holdings-periods"]["hidden"] is False
        assert [el[f"holdings-period-{i}"]["attrs"]["aria-pressed"]
                for i in range(len(data["periods"]))] == ["true"] + ["false"] * (
                    len(config.LIVE_DASHBOARD_PERIODS) - 1)
        assert _cells(snap, "live-group-rows") == [r["cells"] for r in returns["rows"]]
        assert el["live-returns-range"]["text"] == first["note"]
        assert [r["text"] for r in el["live-notes"]["rows"]] == data["notes"]
        assert [r["text"] for r in el["live-warnings"]["rows"]] == data["warnings"]
        assert el["live-warnings"]["hidden"] is False
        assert el["live-empty"]["hidden"] is True and el["live-stats"]["hidden"] is False
        # The area's figures, as a table
        assert el["live-area-details"]["hidden"] is False
        assert [r["text"] for r in el["live-area-head"]["rows"]] == data["breakdowns"][0]["area_table"]["head"]
        assert _cells(snap, "live-area-rows") == [r["cells"] for r in data["breakdowns"][0]["area_table"]["rows"]]

    def test_a_refresh_hides_what_the_read_before_showed(self, tmp_path):
        # A read before the bot's first trade, with no holdings and a warning, shows the
        # warnings, the empty note and the no-holdings note; a later read with none of them
        # hides all three again (the page's markup hides them only until the first read)
        before = payload(_view({OTHER_BETS: 5.0}, history=False, holdings=(),
                               warnings=("A1: Kalshi holds 12 YES",)))
        after = payload(_view())
        assert before["warnings"] and before["empty"] and before["holdings"]["empty"]
        assert not (after["warnings"] or after["empty"] or after["holdings"]["empty"])
        snaps = _run_live_script(tmp_path, [{"status": 200, "body": before},
                                            {"status": 200, "body": after}],
                                 [["settle"], ["snap", "before"], ["click", "live-refresh"],
                                  ["settle"], ["snap", "after"]])
        ids = ("live-warnings", "live-empty", "live-holdings-empty")
        assert [snaps["before"]["el"][i]["hidden"] for i in ids] == [False, False, False]
        assert [snaps["after"]["el"][i]["hidden"] for i in ids] == [True, True, True]
        assert snaps["after"]["el"]["live-warnings"]["rows"] == []

    def test_a_period_click(self, tmp_path):
        view = _view()
        view = dataclasses.replace(view, periods=(
            view.periods[0], dataclasses.replace(view.periods[1], total_return=-0.05,
                                                 label="1Y"), *view.periods[2:]))
        data = payload(view)
        snap = _run_live_script(tmp_path, [{"status": 200, "body": data}],
                                [["settle"], ["snap", "shown"], ["click", "period-1"],
                                 ["snap", "chosen"]])["chosen"]
        chosen = data["periods"][1]
        assert snap["el"]["card-return"]["text"] == "-5.0%"
        assert snap["el"]["card-return"]["className"] == "card-value down"
        assert [snap["el"][f"period-{i}"]["attrs"]["aria-pressed"] for i in range(2)] == [
            "false", "true"]
        assert [(p["call"], p["id"]) for p in snap["plots"]] == [
            ("react", "live-groups"), ("relayout", "live-area")]
        assert snap["plots"][1]["update"] == {"xaxis.range": chosen["range"]}
        assert snap["fetches"] == []

    def test_a_breakdown_click_and_a_unit_click(self, tmp_path):
        data = payload(_view())
        snaps = _run_live_script(
            tmp_path, [{"status": 200, "body": data}, {"status": 200, "body": data}],
            [["settle"], ["snap", "shown"], ["click", "split-2"], ["snap", "spread"],
             ["click", "unit-1"], ["snap", "percent"], ["click", "period-1"], ["snap", "period"],
             ["click", "live-refresh"], ["settle"], ["snap", "refreshed"],
             ["click", "split-1"], ["snap", "tag"]])

        def check(name, split, unit, period):
            el, chosen = snaps[name]["el"], data["breakdowns"][split]
            shown = chosen["returns"][period][("usd", "pct")[unit]]
            assert [el[f"split-{i}"]["attrs"]["aria-pressed"] for i in range(3)] == [
                "true" if i == split else "false" for i in range(3)]
            assert [el[f"unit-{i}"]["attrs"]["aria-pressed"] for i in range(2)] == [
                "true" if i == unit else "false" for i in range(2)]
            assert (el["live-area-title"]["text"], el["live-returns-title"]["text"],
                    el["group-sort-0"]["text"]) == (chosen["value_title"],
                                                    chosen["return_title"], chosen["name"])
            assert [r["text"] for r in el["live-area-head"]["rows"]] == chosen["area_table"]["head"]
            assert _cells(snaps[name], "live-area-rows") == [
                r["cells"] for r in chosen["area_table"]["rows"]]
            assert _cells(snaps[name], "live-group-rows") == [r["cells"] for r in shown["rows"]]
            # Whatever was drawn since the snapshot before is the choice now shown
            for plot in snaps[name]["plots"]:
                if plot["id"] == "live-groups":
                    assert plot["data"] == shown["bars"]["data"]
                elif plot["call"] == "react":
                    assert plot["data"] == chosen["area"]["data"]
                else:
                    assert plot["update"] == {"xaxis.range": data["periods"][period]["range"]}
            return [(p["call"], p["id"]) for p in snaps[name]["plots"]]

        whole = [("react", "live-area"), ("react", "live-groups"), ("relayout", "live-area")]
        assert check("shown", 0, 0, 0) == whole
        # A breakdown click draws both charts, keeping the period
        assert check("spread", 2, 0, 0) == whole
        # A unit click draws the returns alone
        assert check("percent", 2, 1, 0) == [("react", "live-groups")]
        # Both choices outlast a period click and a refresh
        assert check("period", 2, 1, 1) == whole[1:]
        assert check("refreshed", 2, 1, 1) == whole
        assert check("tag", 1, 1, 1) == whole
        # Only the page's opening and the refresh read the account
        assert [len(snaps[n]["fetches"]) for n in ("spread", "percent", "period", "tag")] == [
            0, 0, 0, 0]

    def test_the_two_rows_of_period_buttons_stay_in_step(self, tmp_path):
        data = payload(_with_returns(_view()))
        n = len(data["periods"])
        steps = [["settle"], ["click", "holdings-period-1"], ["snap", "lower"],
                 ["click", "period-0"], ["snap", "upper"]]
        for i in range(n):
            steps += [["click", f"holdings-period-{i}"], ["snap", f"lower-{i}"],
                      ["click", f"period-{i}"], ["snap", f"upper-{i}"]]
        snaps = _run_live_script(tmp_path, [{"status": 200, "body": data}], steps)

        def check(snap, i):
            el, period = snap["el"], data["periods"][i]
            pressed = ["true" if k == i else "false" for k in range(n)]
            assert [el[f"period-{k}"]["attrs"]["aria-pressed"] for k in range(n)] == pressed
            assert [el[f"holdings-period-{k}"]["attrs"]["aria-pressed"]
                    for k in range(n)] == pressed
            assert el["live-range"]["text"] == el["live-holdings-range"]["text"] == period["note"]
            assert el["card-return"]["text"] == period["cards"]["return"]["text"]
            # The heading's table is redrawn for the period, every holding in it
            assert _cells(snap, "live-holdings") == [r["cells"] for r in period["holdings"]["rows"]]
            assert _cells(snap, "live-holdings-foot") == [
                r["cells"] for r in period["holdings"]["foot"]]
            assert len(el["live-holdings"]["rows"]) == len(data["holdings"]["rows"])
            assert el["live-holdings-periods"]["hidden"] is False

        # A lower button presses the top one too, and the reverse
        check(snaps["lower"], 1)
        check(snaps["upper"], 0)
        for i in range(n):
            check(snaps[f"lower-{i}"], i)
            check(snaps[f"upper-{i}"], i)

    def test_a_heading_click_sorts_the_holdings(self, tmp_path):
        held = (_holding("B", "Crypto", contracts="9", price="0.50"),
                _holding("A", "Tech", contracts="1000", price=None, cost="7"),
                _holding("c10", "Climate", contracts="80", price="0.05"),
                _holding("c9", "Climate", contracts="80", price="0.20"))
        data = payload(_view(holdings=held))
        steps = [["settle"], ["snap", "start"]]
        for name, clicked in (("largest", 2), ("smallest", 2), ("price", 3), ("price_up", 3),
                              ("market", 0), ("market_z", 0)):
            steps += [["click", f"holdings-sort-{clicked}"], ["snap", name]]
        snaps = _run_live_script(tmp_path, [{"status": 200, "body": data}], steps)

        def shown(name):
            return [row[0] for row in _cells(snaps[name], "live-holdings")]

        def marks(name):
            return [snaps[name]["el"][f"holdings-head-{i}"]["attrs"].get("aria-sort")
                    for i in range(len(live_dashboard.HOLDINGS_COLUMNS))]

        # The order the server sends until a heading is clicked
        assert shown("start") == ["Will B?", "Will A?", "Will c10?", "Will c9?"]
        assert set(marks("start")) == {"none"}
        # Numbers: largest first, then smallest first; equal ones keep the server's order
        assert shown("largest") == ["Will A?", "Will c10?", "Will c9?", "Will B?"]
        assert marks("largest") == ["none", "none", "descending"] + ["none"] * 6
        assert shown("smallest") == ["Will B?", "Will c10?", "Will c9?", "Will A?"]
        assert marks("smallest")[2] == "ascending"
        # A holding with no price stays last either way
        assert shown("price") == ["Will B?", "Will c9?", "Will c10?", "Will A?"]
        assert shown("price_up") == ["Will c10?", "Will c9?", "Will B?", "Will A?"]
        assert marks("price_up") == ["none"] * 3 + ["ascending"] + ["none"] * 5
        # Words: A to Z whatever the case, the numbers in them by size, then Z to A
        assert shown("market") == ["Will A?", "Will B?", "Will c9?", "Will c10?"]
        assert marks("market")[0] == "ascending"
        assert shown("market_z") == ["Will c10?", "Will c9?", "Will B?", "Will A?"]
        # The totals stay under the table, a row keeps its tooltip, and nothing is read again
        last = snaps["market_z"]
        assert _cells(last, "live-holdings-foot") == [
            r["cells"] for r in data["periods"][0]["holdings"]["foot"]]
        assert last["el"]["live-holdings"]["rows"][0]["cells"][0]["title"] == "c10"
        assert all(snaps[name]["fetches"] == [] and snaps[name]["plots"] == []
                   for name in ("largest", "market_z"))

    def test_the_order_chosen_outlasts_a_period_click_and_a_refresh(self, tmp_path):
        data = payload(_view(holdings=(_holding("A", "Crypto", contracts="1"),
                                       _holding("B", "Crypto", contracts="2"))))
        later = payload(_view(holdings=(_holding("A", "Crypto", contracts="1"),
                                        _holding("B", "Crypto", contracts="2"),
                                        _holding("C", "Crypto", contracts="3"))))
        snaps = _run_live_script(
            tmp_path, [{"status": 200, "body": data}, {"status": 200, "body": later}],
            [["settle"], ["click", "holdings-sort-2"], ["click", "period-1"], ["snap", "period"],
             ["click", "live-refresh"], ["settle"], ["snap", "refreshed"]])
        assert [r[0] for r in _cells(snaps["period"], "live-holdings")] == ["Will B?", "Will A?"]
        assert [r[0] for r in _cells(snaps["refreshed"], "live-holdings")] == [
            "Will C?", "Will B?", "Will A?"]
        assert snaps["refreshed"]["el"]["holdings-head-2"]["attrs"]["aria-sort"] == "descending"

    def test_the_category_table_sorts_on_its_own(self, tmp_path):
        view = _view()
        groups = (GroupReturn("Crypto", 1.0, 10.0, 0.1), GroupReturn("Climate", 9.0, 10.0, 0.9),
                  GroupReturn(OTHER_BETS, -2.0, 0.0, None))
        view = dataclasses.replace(view, periods=tuple(
            dataclasses.replace(p, groups=groups) for p in view.periods))
        data = payload(view)
        snap = _run_live_script(tmp_path, [{"status": 200, "body": data}],
                                [["settle"], ["click", "group-sort-1"], ["snap", "sorted"]])[
                                    "sorted"]
        assert [r[0] for r in _cells(snap, "live-group-rows")] == ["Climate", "Crypto", OTHER_BETS]
        assert snap["el"]["group-head-1"]["attrs"]["aria-sort"] == "descending"
        # Each row keeps its color, and the holdings keep their own order
        assert snap["el"]["live-group-rows"]["rows"][0]["cells"][0]["border"] == (
            f"4px solid {live_dashboard._PALETTE[1]}")
        assert _cells(snap, "live-holdings") == [
            r["cells"] for r in data["periods"][0]["holdings"]["rows"]]

    def test_the_chart_s_figures_sort_and_follow_their_column(self, tmp_path):
        data = payload(_view())
        # A category that appears later moves the columns after it one place along
        later = payload(_view({"Crypto": 20.0, "Climate": 10.0, "Tech": 500.0, OTHER_BETS: 5.0}))
        total, moved = (d["breakdowns"][0]["area_table"]["head"].index("Total") for d in (data, later))
        assert moved == total + 1
        snaps = _run_live_script(
            tmp_path, [{"status": 200, "body": data}, {"status": 200, "body": later}],
            [["settle"], ["heading", "live-area-head", 0], ["snap", "newest"],
             ["heading", "live-area-head", total], ["heading", "live-area-head", total],
             ["snap", "total"], ["click", "live-refresh"], ["settle"], ["snap", "refreshed"]])
        rows = [r["cells"] for r in data["breakdowns"][0]["area_table"]["rows"]]
        # Times sort as moments, the newest first
        assert _cells(snaps["newest"], "live-area-rows") == rows[::-1]
        # The history grows at every point, so its smallest total is its first
        assert _cells(snaps["total"], "live-area-rows") == rows
        marks = [r["sort"] for r in snaps["refreshed"]["el"]["live-area-head"]["rows"]]
        assert marks == ["none"] * moved + ["ascending"]

    def test_no_period_hides_the_second_row_and_keeps_the_table(self, tmp_path):
        data = payload(_view({OTHER_BETS: 5.0}, history=False))
        snap = _run_live_script(tmp_path, [{"status": 200, "body": data}],
                                [["settle"], ["snap", "shown"]])["shown"]
        assert snap["el"]["live-holdings-periods"]["hidden"] is True
        assert _cells(snap, "live-holdings") == [r["cells"] for r in data["holdings"]["rows"]]

    def test_the_data_tab_loads_its_page_once(self, tmp_path):
        data = payload(_view())
        snaps = _run_live_script(tmp_path, [{"status": 200, "body": data}], [
            ["settle"], ["snap", "shown"], ["click", "tab-data"], ["snap", "data"],
            ["click", "tab-backtest"], ["snap", "backtest"], ["click", "tab-data"],
            ["snap", "data-again"], ["click", "tab-live"], ["snap", "live"],
            ["click", "tab-backtest"], ["click", "tab-data"], ["snap", "again"]])
        assert snaps["shown"]["srcSets"] == _AT_START

        def tabs(snap):
            el = snap["el"]
            names = ("live", "backtest", "trading", "data", "pairs", "models", "run")
            return ([el[f"tab-{t}"]["attrs"]["aria-selected"] for t in names],
                    [el[f"panel-{t}"]["hidden"] for t in names])

        first = snaps["data"]
        assert tabs(first) == (["false", "false", "false", "true", "false", "false", "false"],
                               [True, True, True, False, True, True, True])
        assert first["el"]["data-frame"]["src"] == live_dashboard.DATA_URL
        assert first["el"].get("backtest-frame", {"src": ""})["src"] == ""
        assert first["el"].get("pairs-frame", {"src": ""})["src"] == ""
        assert first["el"].get("models-frame", {"src": ""})["src"] == ""
        assert first["srcSets"] == _AT_START + 1
        # Choosing the Data tab draws and resizes no Live chart (a snapshot's
        # plots are the calls since the one before it)
        assert first["plots"] == []
        backtest = snaps["backtest"]
        assert tabs(backtest) == (["false", "true", "false", "false", "false", "false", "false"],
                                  [True, False, True, True, True, True, True])
        assert backtest["el"]["backtest-frame"]["src"] == live_dashboard.BACKTEST_URL
        assert backtest["srcSets"] == _AT_START + 2
        assert tabs(snaps["data-again"]) == (
            ["false", "false", "false", "true", "false", "false", "false"],
            [True, True, True, False, True, True, True])
        assert snaps["data-again"]["srcSets"] == _AT_START + 2
        live = snaps["live"]
        assert tabs(live) == (["true", "false", "false", "false", "false", "false", "false"],
                              [False, True, True, True, True, True, True])
        assert [(p["call"], p["id"]) for p in live["plots"]] == [
            ("resize", "live-area"), ("resize", "live-groups")]
        # Each frame loaded once, however often its tab was chosen
        assert snaps["again"]["srcSets"] == _AT_START + 2
        assert snaps["again"]["loads"] == {"trading-frame": 1, "data-frame": 1,
                                           "backtest-frame": 1}
        assert tabs(snaps["again"]) == (
            ["false", "false", "false", "true", "false", "false", "false"],
            [True, True, True, False, True, True, True])

    def test_the_models_tab_loads_its_page_once(self, tmp_path):
        data = payload(_view())
        snaps = _run_live_script(tmp_path, [{"status": 200, "body": data}], [
            ["settle"], ["snap", "shown"], ["click", "tab-models"], ["snap", "models"],
            ["click", "tab-pairs"], ["snap", "pairs"], ["click", "tab-models"],
            ["snap", "models-again"], ["click", "tab-live"], ["snap", "live"],
            ["click", "tab-backtest"], ["click", "tab-models"], ["snap", "again"]])
        # Nothing loads the Models page until its tab is chosen
        assert snaps["shown"]["srcSets"] == _AT_START
        assert snaps["shown"]["loads"] == {"trading-frame": 1}

        def tabs(snap):
            el = snap["el"]
            names = ("live", "backtest", "trading", "data", "pairs", "models", "run")
            return ([el[f"tab-{t}"]["attrs"]["aria-selected"] for t in names],
                    [el[f"panel-{t}"]["hidden"] for t in names])

        first = snaps["models"]
        assert tabs(first) == (["false", "false", "false", "false", "false", "true", "false"],
                               [True, True, True, True, True, False, True])
        assert first["el"]["models-frame"]["src"] == live_dashboard.MODELS_URL
        # No other page frame is loaded by it
        for frame in ("backtest-frame", "data-frame", "pairs-frame"):
            assert first["el"].get(frame, {"src": ""})["src"] == "", frame
        assert first["srcSets"] == _AT_START + 1
        # Choosing the Models tab draws and resizes no Live chart
        assert first["plots"] == []
        # The Pairs tab loads the Pairs page (and only it); the Models frame keeps its page
        pairs_tab = snaps["pairs"]
        assert tabs(pairs_tab) == (["false", "false", "false", "false", "true", "false", "false"],
                                   [True, True, True, True, False, True, True])
        assert pairs_tab["el"]["pairs-frame"]["src"] == live_dashboard.PAIRS_URL
        assert pairs_tab["el"]["models-frame"]["src"] == live_dashboard.MODELS_URL
        assert pairs_tab["srcSets"] == _AT_START + 2
        assert snaps["models-again"]["srcSets"] == _AT_START + 2
        live = snaps["live"]
        assert tabs(live) == (["true", "false", "false", "false", "false", "false", "false"],
                              [False, True, True, True, True, True, True])
        assert [(p["call"], p["id"]) for p in live["plots"]] == [
            ("resize", "live-area"), ("resize", "live-groups")]
        # Each frame loaded once, however often its tab was chosen
        assert snaps["again"]["srcSets"] == _AT_START + 3
        assert snaps["again"]["loads"] == {"trading-frame": 1, "models-frame": 1,
                                           "pairs-frame": 1, "backtest-frame": 1}
        assert tabs(snaps["again"]) == (["false", "false", "false", "false", "false", "true",
                                         "false"],
                                        [True, True, True, True, True, False, True])

    def test_a_frame_hidden_past_the_delay_is_emptied_and_loads_again(self, tmp_path):
        data = payload(_view())
        delay = config.LIVE_DASHBOARD_FRAME_UNLOAD_SECONDS * 1000
        snaps = _run_live_script(tmp_path, [{"status": 200, "body": data}], [
            ["settle"], ["click", "tab-backtest"], ["click", "tab-live"], ["snap", "hidden"],
            ["timers"], ["snap", "emptied"], ["click", "tab-backtest"], ["snap", "again"],
            ["click", "tab-live"], ["snap", "hidden-again"], ["timers"], ["snap", "emptied-again"]])
        # The frame is loaded and its tab hidden: one timer, with the configured delay
        hidden = snaps["hidden"]
        assert hidden["el"]["backtest-frame"]["src"] == live_dashboard.BACKTEST_URL
        assert (hidden["srcSets"], hidden["timers"]) == (_AT_START + 1, [delay])
        # Once the delay passes the frame is swapped for a copy with no
        # address: nothing is navigated, so the browser's Back history is
        # left as it was
        emptied = snaps["emptied"]
        assert emptied["el"]["backtest-frame"]["src"] == ""
        assert (emptied["srcSets"], emptied["timers"], emptied["replaced"]) == (
            _AT_START + 1, [], 1)
        # Choosing the tab again loads the page into the copy
        again = snaps["again"]
        assert again["el"]["backtest-frame"]["src"] == live_dashboard.BACKTEST_URL
        assert (again["srcSets"], again["timers"], again["replaced"]) == (_AT_START + 2, [], 1)
        assert again["el"]["panel-backtest"]["hidden"] is False
        # Hiding it a second time starts a new timer, which empties it again
        assert snaps["hidden-again"]["timers"] == [delay]
        assert snaps["emptied-again"]["el"]["backtest-frame"]["src"] == ""
        assert (snaps["emptied-again"]["srcSets"], snaps["emptied-again"]["replaced"]) == (
            _AT_START + 2, 2)

    def test_going_back_before_the_delay_leaves_the_frame_as_it_was(self, tmp_path):
        data = payload(_view())
        snaps = _run_live_script(tmp_path, [{"status": 200, "body": data}], [
            ["settle"], ["click", "tab-backtest"], ["click", "tab-live"], ["snap", "hidden"],
            ["click", "tab-backtest"], ["snap", "back"], ["timers"], ["snap", "later"],
            ["click", "tab-live"], ["snap", "hidden-again"], ["timers"], ["snap", "emptied"]])
        delay = config.LIVE_DASHBOARD_FRAME_UNLOAD_SECONDS * 1000
        assert snaps["hidden"]["timers"] == [delay]
        # Choosing the tab again cancels the timer and sets no address
        back = snaps["back"]
        assert (back["srcSets"], back["timers"]) == (_AT_START + 1, [])
        assert back["el"]["backtest-frame"]["src"] == live_dashboard.BACKTEST_URL
        # So nothing is emptied when the time passes
        later = snaps["later"]
        assert (later["srcSets"], later["timers"], later["replaced"]) == (_AT_START + 1, [], 0)
        assert later["el"]["backtest-frame"]["src"] == live_dashboard.BACKTEST_URL
        # The cancelled timer is forgotten: hiding the tab again starts a new
        # one, which empties the frame
        assert snaps["hidden-again"]["timers"] == [delay]
        assert snaps["emptied"]["el"]["backtest-frame"]["src"] == ""
        assert snaps["emptied"]["replaced"] == 1

    def test_an_error_shows_its_message_and_refresh_reads_again(self, tmp_path):
        data = payload(_view())
        error = "Could not read the account from Kalshi: HTTP 500 Internal Server Error"
        snaps = _run_live_script(tmp_path, [{"status": 502, "body": {"error": error}},
                                            {"status": 200, "body": data}],
                                 [["settle"], ["snap", "failed"], ["click", "live-refresh"],
                                  ["settle"], ["snap", "again"]])
        failed = snaps["failed"]
        assert failed["el"]["live-status"]["text"] == error
        assert failed["el"]["live-status"]["className"] == "status error"
        assert failed["el"]["live-refresh"]["disabled"] is False
        assert failed["plots"] == []
        again = snaps["again"]
        assert len(again["fetches"]) == 1 and again["fetches"][0]["headers"] == LIVE_HEADER
        assert again["el"]["live-status"]["text"] == data["status"]
        assert again["el"]["live-status"]["className"] == "status"

    def test_a_refresh_that_fails_says_which_read_is_still_shown(self, tmp_path):
        data = payload(_view())
        error = "Could not read the account from Kalshi: HTTP 500 Internal Server Error"
        snaps = _run_live_script(tmp_path, [{"status": 200, "body": data},
                                            {"status": 502, "body": {"error": error}}],
                                 [["settle"], ["click", "live-refresh"], ["settle"],
                                  ["snap", "failed"]])
        status = snaps["failed"]["el"]["live-status"]
        assert status["text"] == f"{error} · {data['stale']}"
        assert status["className"] == "status error"
        # The figures already shown stay
        assert snaps["failed"]["el"]["card-return"]["text"] == (
            data["periods"][0]["cards"]["return"]["text"])

    def test_no_answer_and_an_unreadable_answer(self, tmp_path):
        snaps = _run_live_script(tmp_path, [{"network_error": True},
                                            {"status": 200, "bad_json": True}],
                                 [["settle"], ["snap", "down"], ["click", "live-refresh"],
                                  ["settle"], ["snap", "garbled"]])
        text = live_dashboard._SCRIPT_TEXT
        assert snaps["down"]["el"]["live-status"]["text"] == text["unreachable"]
        assert snaps["garbled"]["el"]["live-status"]["text"] == text["unreadable"]

    def test_without_the_chart_library_the_figures_still_show(self, tmp_path):
        data = payload(_view())
        snap = _run_live_script(tmp_path, [{"status": 200, "body": data}],
                                [["settle"], ["snap", "shown"]], plotly=False)["shown"]
        assert snap["el"]["live-status"]["text"] == (
            f"{data['status']} · {live_dashboard._SCRIPT_TEXT['no_charts']}")
        assert snap["el"]["card-return"]["text"] == data["periods"][0]["cards"]["return"]["text"]
        assert _cells(snap, "live-holdings") == [r["cells"] for r in data["holdings"]["rows"]]

    def test_before_the_bot_s_first_trade(self, tmp_path):
        data = payload(_view({OTHER_BETS: 5.0}, history=False))
        snap = _run_live_script(tmp_path, [{"status": 200, "body": data}],
                                [["settle"], ["snap", "shown"], ["click", "period-1"],
                                 ["snap", "clicked"]])
        shown = snap["shown"]
        assert shown["el"]["live-stats"]["hidden"] is True
        assert shown["el"]["live-empty"]["hidden"] is False
        assert shown["el"]["live-empty"]["text"] == data["empty"]
        assert shown["plots"] == []
        assert _cells(shown, "live-holdings") == [r["cells"] for r in data["holdings"]["rows"]]
        assert shown["el"]["live-area-details"]["hidden"] is True
        assert snap["clicked"]["plots"] == []

    def test_the_script_words_nothing_itself(self):
        # Every sentence it can show comes from the payload or _SCRIPT_TEXT
        body = live_dashboard._SCRIPT_TEMPLATE
        strings = re.findall(r"'([^']*)'", body)
        assert all(not re.search(r"[A-Z][a-z]+ [a-z]+ ", s) for s in strings), strings
        # The quotes pair up (no stray apostrophe hides a string from the check above)
        assert body.count("'") % 2 == 0


# ---- the Trading and Run tabs: the frames of the live-defaults server's pages -----------

# The tabs the message tests read; the Scheduler tab, which takes no part in any
# message, has its own tests (TestSchedulerTab)
_TABS = ("live", "backtest", "trading", "data", "pairs", "models", "run")
_DEFAULTS = live_dashboard._DEFAULTS_ORIGIN
_BACKTEST = live_dashboard._BACKTEST_ORIGIN
_TRADING_URL = live_dashboard.TRADING_URL
_RUN_URL = live_dashboard.RUN_URL
_LONGEST = live_dashboard._TRADING_QUERY_MAX
# Two proposals, as the trading page reports them (the query the live-defaults server
# builds for the proposal it shows)
_Q = ("tier_floors=off&spread_min=0.0&spread_max=0.5&k=0.8&size_cap=0.1"
      "&exclude_tag=Sports+%C2%B7+Basketball")
_Q2 = "tier_floors=on&spread_min=0.0&spread_max=0.5&k=0.75&size_cap=0.05"
# A run's id, as the live-defaults server makes one, and another
_RUN = "0123456789abcdef"
_RUN2 = "fedcba9876543210"


def _message(source: str | None, origin: str, data) -> list:
    """
    A harness step: the page in the frame with id source sends data.

    source None is a window no frame holds; "old:" and a frame's id is the page that frame
    held before the tab page put a fresh copy of the frame in its place.
    """
    return ["message", {"source": source, "origin": origin, "data": data}]


def _from_trading(data, *, source: str | None = "trading-frame", origin: str = _DEFAULTS) -> list:
    """A harness step: the page in the Trading frame (by default) sends data."""
    return _message(source, origin, data)


def _from_backtest(data, *, source: str | None = "backtest-frame", origin: str = _BACKTEST) -> list:
    """A harness step: the backtest page in its frame (by default) sends data."""
    return _message(source, origin, data)


def _apply(query: str, seq: int = 0) -> dict:
    """The one message the tab page sends: the proposal, with the number of the last choice the
    backtest bar told (seq; 0 before any), to the backtest page, for its origin."""
    return {"frame": "backtest-frame", "origin": _BACKTEST,
            "message": {"type": "kalshi-apply", "query": query, "seq": seq}}


def _relay(tmp_path: Path, steps: list) -> dict:
    """Run the tab page's script with one good read of the account, then these steps."""
    return _run_live_script(tmp_path, [{"status": 200, "body": payload(_view())}],
                            [["settle"], *steps])


def _shown(snap: dict) -> tuple[list[str], list[bool]]:
    """Each tab's aria-selected and each panel's hidden state, in tab order."""
    el = snap["el"]
    return ([el[f"tab-{t}"]["attrs"]["aria-selected"] for t in _TABS],
            [el[f"panel-{t}"]["hidden"] for t in _TABS])


class TestTradingAndRunTabs:
    """The Trading and Run tabs: frames that show the live-defaults server's trading page and
    the latest run's page, and the messages those pages and the backtest page send the tab
    page. Run under tests/js/live_harness.js; each message carries the origin the browser
    reports and the window it came from. The tab page points the Trading and Run frames at
    an address by putting a fresh copy of the frame in its place (a snapshot's "replaced"
    counts those swaps; its "loads" counts the addresses set under each frame's id)."""

    def test_the_trading_frame_loads_at_start(self, tmp_path):
        snap = _relay(tmp_path, [["snap", "start"]])["start"]
        el = snap["el"]
        # Loaded at once, with no proposal: the trading page opens on the live defaults
        assert el["trading-frame"]["src"] == _TRADING_URL
        assert snap["loads"] == {"trading-frame": 1}
        assert snap["replaced"] == 0
        # The Run tab stays hidden, and its frame empty, until a run is reported
        assert el["tab-run"]["hidden"] is True
        assert "run-frame" not in el
        assert snap["posted"] == []
        assert snap["timers"] == []

    def test_coming_to_the_trading_tab_always_loads_the_trading_page_again(self, tmp_path):
        # The trading page's buttons arm once it has been visible for a second, and a browser
        # counts a page in a hidden frame as visible: a page loaded or finished loading while
        # the Trading tab was hidden would arm out of sight, so every time the reader comes to
        # the tab the page is loaded again, its buttons drawn off until they arm in sight. Its
        # tab clicked while it is shown loads nothing: a press of Dry run or Confirm and trade
        # still on its way to the server is never cut off
        snaps = _relay(tmp_path, [
            _from_trading({"type": "kalshi-trading", "query": _Q}),
            ["click", "tab-trading"], ["snap", "first"],
            ["click", "tab-trading"], ["snap", "clicked while shown"],
            ["click", "tab-live"], ["click", "tab-trading"], ["snap", "again"],
            # A page that finished loading after the reader left the tab
            ["click", "tab-live"], _from_trading({"type": "kalshi-trading", "query": _Q2}),
            ["click", "tab-trading"], ["snap", "late"],
            # A page the tab page has since replaced is no longer heard
            ["click", "tab-live"],
            _message("old:trading-frame", _DEFAULTS, {"type": "kalshi-trading", "query": _Q}),
            ["click", "tab-trading"], ["snap", "old"]])
        # The page loaded at start, while the Portfolio tab was shown: loaded again, for
        # the proposal it reported, in a fresh copy of the frame
        first = snaps["first"]
        assert first["el"]["trading-frame"]["src"] == f"{_TRADING_URL}?{_Q}"
        assert (first["loads"], first["replaced"]) == ({"trading-frame": 2}, 1)
        # The tab clicked again while shown: the same frame, nothing loaded
        shown = snaps["clicked while shown"]
        assert shown["el"]["trading-frame"]["src"] == f"{_TRADING_URL}?{_Q}"
        assert (shown["loads"], shown["replaced"]) == ({"trading-frame": 2}, 1)
        # A page loaded while the tab was shown is loaded again too, when the reader comes
        # back to the tab
        again = snaps["again"]
        assert again["el"]["trading-frame"]["src"] == f"{_TRADING_URL}?{_Q}"
        assert (again["loads"], again["replaced"]) == ({"trading-frame": 3}, 2)
        late = snaps["late"]
        assert late["el"]["trading-frame"]["src"] == f"{_TRADING_URL}?{_Q2}"
        assert (late["loads"], late["replaced"]) == ({"trading-frame": 4}, 3)
        # A page the tab page has since replaced is not heard: the proposal stays the last
        # one the current page reported
        old = snaps["old"]
        assert old["el"]["trading-frame"]["src"] == f"{_TRADING_URL}?{_Q2}"
        assert (old["loads"], old["replaced"]) == ({"trading-frame": 5}, 4)
        assert old["posted"] == []

    def test_a_bar_choice_or_a_run_loaded_out_of_sight_is_loaded_again(self, tmp_path):
        snaps = _relay(tmp_path, [
            ["click", "tab-backtest"], _from_backtest({"type": "kalshi-bar", "query": _Q}),
            ["snap", "chosen"], ["click", "tab-trading"], ["snap", "bar"],
            _from_trading({"type": "kalshi-run", "run": _RUN}), ["snap", "run"],
            ["click", "tab-trading"], ["snap", "back"]])
        # The page for a choice on the backtest bar loads while the Backtest tab is shown,
        # and again once the Trading tab is chosen
        assert snaps["chosen"]["loads"]["trading-frame"] == 2
        bar = snaps["bar"]
        assert bar["el"]["trading-frame"]["src"] == f"{_TRADING_URL}?{_Q}"
        assert (bar["loads"]["trading-frame"], bar["replaced"]) == (3, 2)
        # After a run the Trading frame shows the trading page again while the Run tab is
        # shown, and again once the Trading tab is chosen
        assert snaps["run"]["loads"] == {"trading-frame": 4, "backtest-frame": 1, "run-frame": 1}
        back = snaps["back"]
        assert back["el"]["trading-frame"]["src"] == f"{_TRADING_URL}?{_Q}"
        assert back["loads"] == {"trading-frame": 5, "backtest-frame": 1, "run-frame": 1}

    def test_coming_back_while_a_press_is_on_its_way_loads_nothing(self, tmp_path):
        # The trading page says when its form is sent (kalshi-sending). The answer to that
        # press opens the run's page, so coming back to the Trading tab before the answer
        # loads must not load the trading page over it; that page can be clicked no more (its
        # buttons stay off and nothing on it reacts), so keeping it is safe. The next page
        # the frame loads ends the wait, and Reload loads the trading page again regardless
        snaps = _relay(tmp_path, [
            ["click", "tab-trading"], ["snap", "shown"],
            _from_trading({"type": "kalshi-sending"}),
            ["click", "tab-live"], ["click", "tab-trading"], ["snap", "back"],
            # A load in a frame the tab page has replaced ends nothing
            ["load", "old:trading-frame"],
            ["click", "tab-live"], ["click", "tab-trading"], ["snap", "old load"],
            # The answer loads: coming back loads the trading page again, as always
            ["load", "trading-frame"],
            ["click", "tab-live"], ["click", "tab-trading"], ["snap", "answered"],
            _from_trading({"type": "kalshi-sending"}), ["click", "trading-reload"],
            ["click", "tab-live"], ["click", "tab-trading"], ["snap", "reloaded"]])
        shown = snaps["shown"]["loads"]["trading-frame"]
        assert shown == 2
        for name in ("back", "old load"):
            assert snaps[name]["loads"]["trading-frame"] == shown, name
            assert snaps[name]["replaced"] == snaps["shown"]["replaced"], name
        assert snaps["answered"]["loads"]["trading-frame"] == shown + 1
        # Reload, then coming back once the wait has ended
        assert snaps["reloaded"]["loads"]["trading-frame"] == shown + 3

    def test_a_choice_on_the_backtest_bar_while_a_press_is_on_its_way_loads_nothing(
            self, tmp_path):
        # A press of Confirm and trade on its way, then the reader goes to the Backtest tab
        # and chooses there (or a choice made before the press finishes drawing): loading the
        # trading page for that choice would cut the press off, so its answer, the run's page,
        # would never be heard. The choice is not taken, and the bar is put back to the
        # proposal the Trading tab shows; the answer still opens the Run tab, and the
        # Trading frame then shows that proposal again
        snaps = _relay(tmp_path, [
            _from_trading({"type": "kalshi-trading", "query": _Q2}),
            ["click", "tab-backtest"], _from_backtest({"type": "kalshi-ready"}),
            ["click", "tab-trading"], _from_trading({"type": "kalshi-sending"}),
            ["click", "tab-backtest"], ["snap", "before"],
            _from_backtest({"type": "kalshi-bar", "query": _Q, "seq": 1}), ["snap", "chosen"],
            _from_trading({"type": "kalshi-run", "run": _RUN}), ["snap", "answered"],
            # The wait over, a choice on the bar moves the Trading tab again
            _from_backtest({"type": "kalshi-bar", "query": _Q, "seq": 2}), ["snap", "after"]])
        before, chosen = snaps["before"], snaps["chosen"]
        assert chosen["el"]["trading-frame"]["src"] == f"{_TRADING_URL}?{_Q2}"
        assert (chosen["loads"], chosen["replaced"]) == (before["loads"], before["replaced"])
        assert chosen["posted"] == [_apply(_Q2, 1)]
        answered = snaps["answered"]
        assert answered["el"]["tab-run"]["hidden"] is False
        assert answered["el"]["run-frame"]["src"] == _RUN_URL + _RUN
        assert answered["el"]["trading-frame"]["src"] == f"{_TRADING_URL}?{_Q2}"
        assert answered["loads"]["trading-frame"] == before["loads"]["trading-frame"] + 1
        after = snaps["after"]
        assert after["el"]["trading-frame"]["src"] == f"{_TRADING_URL}?{_Q}"
        assert after["loads"]["trading-frame"] == answered["loads"]["trading-frame"] + 1

    @pytest.mark.parametrize("answer", [
        {"type": "kalshi-trading", "query": _Q}, {"type": "kalshi-run", "run": _RUN}])
    def test_the_answer_s_message_ends_the_wait_too(self, tmp_path, answer):
        # A refusal answers with the trading page (kalshi-trading), a run with its page
        # (kalshi-run): either is the next page of the frame
        snaps = _relay(tmp_path, [
            ["click", "tab-trading"], _from_trading({"type": "kalshi-sending"}),
            ["click", "tab-live"], ["snap", "left"], _from_trading(answer), ["snap", "answered"],
            ["click", "tab-trading"], ["snap", "back"]])
        answered = snaps["answered"]["loads"]["trading-frame"]
        assert snaps["back"]["loads"]["trading-frame"] == answered + 1

    @pytest.mark.parametrize("source, origin", [
        ("trading-frame", _BACKTEST), ("backtest-frame", _DEFAULTS), ("run-frame", _DEFAULTS),
        (None, _DEFAULTS), ("old:trading-frame", _DEFAULTS)])
    def test_a_press_is_on_its_way_only_when_the_trading_page_says_so(self, tmp_path, source,
                                                                       origin):
        snaps = _relay(tmp_path, [
            ["click", "tab-trading"], ["click", "tab-live"], ["snap", "left"],
            _message(source, origin, {"type": "kalshi-sending"}),
            ["click", "tab-trading"], ["snap", "back"]])
        assert (snaps["back"]["loads"]["trading-frame"]
                == snaps["left"]["loads"]["trading-frame"] + 1)

    def test_each_proposal_sent_back_carries_the_number_of_the_bar_s_last_choice(
            self, tmp_path):
        # The bar numbers its choices (kalshi-bar's seq). A proposal the tab page sends it
        # carries the number of the last choice it heard, so a proposal sent before the
        # bar's newer choice arrived here is set aside by the bar; a bar just loaded has
        # told nothing yet (0)
        snaps = _relay(tmp_path, [
            _from_trading({"type": "kalshi-trading", "query": _Q2}),
            ["click", "tab-backtest"], _from_backtest({"type": "kalshi-ready"}), ["snap", "ready"],
            _from_backtest({"type": "kalshi-bar", "query": _Q, "seq": 3}),
            # The answer to that choice, then a report the bar did not ask for
            _from_trading({"type": "kalshi-trading", "query": _Q}),
            _from_trading({"type": "kalshi-trading", "query": _Q2}), ["snap", "report"],
            # A choice that arrives after the reader left the tab is answered with its number
            ["click", "tab-live"], _from_backtest({"type": "kalshi-bar", "query": _Q, "seq": 4}),
            ["snap", "late"],
            # The backtest page loaded again: its bar has told nothing
            _from_backtest({"type": "kalshi-ready"}), ["snap", "reloaded"]])
        assert snaps["ready"]["posted"] == [_apply(_Q2, 0)]
        assert snaps["report"]["posted"] == [_apply(_Q2, 3)]
        assert snaps["late"]["posted"] == [_apply(_Q2, 4)]
        assert snaps["reloaded"]["posted"] == [_apply(_Q2, 0)]

    def test_a_choice_with_no_number_counts_as_none(self, tmp_path):
        bar = {"type": "kalshi-bar", "query": _Q}
        snaps = _relay(tmp_path, [
            _from_trading({"type": "kalshi-trading", "query": _Q2}),
            ["click", "tab-backtest"], _from_backtest({"type": "kalshi-ready"}),
            _from_backtest({"type": "kalshi-bar", "query": _Q, "seq": 2}), ["snap", "ready"],
            ["click", "tab-live"], _from_backtest(bar), ["snap", "late"]])
        assert snaps["ready"]["posted"] == [_apply(_Q2, 0)]
        assert snaps["late"]["posted"] == [_apply(_Q, 0)]

    def test_the_trading_page_s_proposal_is_kept_and_told_to_the_open_backtest_page(
            self, tmp_path):
        snaps = _relay(tmp_path, [
            _from_trading({"type": "kalshi-trading", "query": _Q}), ["snap", "unopened"],
            ["click", "trading-reload"], ["snap", "reloaded"],
            ["click", "tab-backtest"], ["snap", "opened"],
            _from_trading({"type": "kalshi-trading", "query": _Q2}), ["snap", "told"]])
        # The backtest frame is not open yet: nothing is sent to it
        assert snaps["unopened"]["posted"] == []
        # A reported proposal never moves the Trading frame by itself
        assert snaps["unopened"]["loads"] == {"trading-frame": 1}
        # It is kept: Reload shows the trading page for it
        assert snaps["reloaded"]["el"]["trading-frame"]["src"] == f"{_TRADING_URL}?{_Q}"
        # Opening the Backtest tab sends nothing: the backtest page asks once its bar is ready
        assert snaps["opened"]["posted"] == []
        # Once it is open, each proposal is sent to it, addressed to the backtest origin only
        told = snaps["told"]
        assert told["posted"] == [_apply(_Q2)]
        assert told["loads"] == {"trading-frame": 2, "backtest-frame": 1}

    @pytest.mark.parametrize("source, origin", [
        # The Trading frame's window, but another origin
        ("trading-frame", _BACKTEST), ("trading-frame", f"http://localhost:{config.DEFAULTS_SERVER_PORT}"),
        ("trading-frame", "null"), ("trading-frame", "https://evil.test"),
        # The live-defaults server's origin, but another window
        ("run-frame", _DEFAULTS), ("backtest-frame", _DEFAULTS), ("data-frame", _DEFAULTS),
        ("pairs-frame", _DEFAULTS), ("models-frame", _DEFAULTS), (None, _DEFAULTS),
        # The page the Trading frame held before the tab page replaced the frame
        ("old:trading-frame", _DEFAULTS),
    ])
    def test_a_trading_message_from_another_origin_or_window_is_ignored(self, tmp_path, source,
                                                                        origin):
        snaps = _relay(tmp_path, [
            ["click", "tab-backtest"], ["click", "tab-trading"],
            _from_trading({"type": "kalshi-trading", "query": _Q}, source=source, origin=origin),
            _from_trading({"type": "kalshi-run", "run": _RUN}, source=source, origin=origin),
            ["snap", "sent"], _from_backtest({"type": "kalshi-ready"}),
            ["click", "tab-live"], ["click", "tab-trading"], ["click", "trading-reload"],
            ["snap", "after"]])
        sent, after = snaps["sent"], snaps["after"]
        # Nothing told to the backtest page, no run shown, the Trading tab left as it was
        assert sent["posted"] == after["posted"] == []
        assert sent["el"].get("run-frame", {"src": ""})["src"] == ""
        assert "run-frame" not in sent["loads"]
        assert sent["el"]["tab-run"]["hidden"] is True
        assert _shown(sent) == (["false", "false", "true", "false", "false", "false", "false"],
                                [True, True, False, True, True, True, True])
        # (loaded at start, and again when the Trading tab was chosen)
        assert sent["loads"]["trading-frame"] == 2
        # No proposal kept: coming back to the tab, and Reload, each load the trading page as
        # it opens on its own
        assert after["loads"]["trading-frame"] == 4
        assert after["el"]["trading-frame"]["src"] == _TRADING_URL

    @pytest.mark.parametrize("source, origin", [
        # The backtest frame's window, but another origin
        ("backtest-frame", _DEFAULTS), ("backtest-frame", f"http://localhost:{config.LIVE_BACKTEST_PORT}"),
        ("backtest-frame", "null"),
        # The backtest origin, but another window: the Data, Pairs and Models pages share
        # that origin
        ("data-frame", _BACKTEST), ("pairs-frame", _BACKTEST), ("models-frame", _BACKTEST),
        ("trading-frame", _BACKTEST),
        ("run-frame", _BACKTEST), (None, _BACKTEST),
    ])
    def test_a_backtest_message_from_another_origin_or_window_is_ignored(self, tmp_path, source,
                                                                         origin):
        snaps = _relay(tmp_path, [
            _from_trading({"type": "kalshi-trading", "query": _Q2}),
            ["click", "tab-backtest"], ["snap", "opened"],
            _from_backtest({"type": "kalshi-bar", "query": _Q}, source=source, origin=origin),
            _from_backtest({"type": "kalshi-ready"}, source=source, origin=origin),
            ["snap", "sent"]])
        sent = snaps["sent"]
        assert sent["posted"] == []
        assert sent["el"]["trading-frame"]["src"] == _TRADING_URL
        assert sent["loads"]["trading-frame"] == snaps["opened"]["loads"]["trading-frame"] == 1

    def test_a_choice_on_the_backtest_bar_moves_the_trading_page_while_backtest_is_shown(
            self, tmp_path):
        snaps = _relay(tmp_path, [
            ["click", "tab-backtest"], _from_backtest({"type": "kalshi-bar", "query": _Q}),
            ["snap", "taken"], ["click", "tab-trading"],
            _from_trading({"type": "kalshi-trading", "query": _Q}), ["snap", "reported"]])
        taken = snaps["taken"]
        assert taken["el"]["trading-frame"]["src"] == f"{_TRADING_URL}?{_Q}"
        assert (taken["loads"]["trading-frame"], taken["replaced"]) == (2, 1)
        # It is not echoed back to the backtest page
        assert taken["posted"] == []
        # The trading page the reader then sees reports the proposal it shows, which the
        # backtest page is told (it does nothing when its bar shows it already)
        reported = snaps["reported"]
        assert reported["posted"] == [_apply(_Q)]
        assert reported["el"]["trading-frame"]["src"] == f"{_TRADING_URL}?{_Q}"

    def test_the_answer_to_a_bar_choice_is_not_told_back_while_backtest_is_shown(
            self, tmp_path):
        # The reader may choose again on the backtest bar before the trading page for the
        # last choice answers: that answer must not put the older choice back on the bar
        snaps = _relay(tmp_path, [
            _from_trading({"type": "kalshi-trading", "query": _Q2}),
            ["click", "tab-backtest"], _from_backtest({"type": "kalshi-ready"}), ["snap", "ready"],
            _from_backtest({"type": "kalshi-bar", "query": _Q}),
            _from_backtest({"type": "kalshi-bar", "query": _Q2}),
            # The page asked for by the first choice answers late, from a frame the tab page
            # has replaced: it is not heard (or it would use up the next page's answer)
            _message("old:trading-frame", _DEFAULTS, {"type": "kalshi-trading", "query": _Q}),
            # The page for the second choice answers: the bar shows that choice already
            _from_trading({"type": "kalshi-trading", "query": _Q2}), ["snap", "answered"],
            # A later report of that page, once it has moved on its own, is told
            _from_trading({"type": "kalshi-trading", "query": _Q}), ["snap", "later"],
            # An answer that arrives after the reader has left the Backtest tab is told
            _from_backtest({"type": "kalshi-bar", "query": _Q2}), ["click", "tab-live"],
            _from_trading({"type": "kalshi-trading", "query": _Q2}), ["snap", "left"]])
        assert snaps["ready"]["posted"] == [_apply(_Q2)]
        answered = snaps["answered"]
        assert answered["posted"] == []
        assert answered["el"]["trading-frame"]["src"] == f"{_TRADING_URL}?{_Q2}"
        assert answered["loads"]["trading-frame"] == 3
        assert snaps["later"]["posted"] == [_apply(_Q)]
        assert snaps["left"]["posted"] == [_apply(_Q2)]

    @pytest.mark.parametrize("shown", ["live", "trading", "data", "pairs", "models", "run"])
    def test_a_late_choice_on_the_backtest_bar_puts_that_bar_back(self, tmp_path, shown):
        # The proposal on the Trading tab must never change while the reader is on another
        # tab, and the two bars must not disagree: a choice that arrives after the reader
        # left the Backtest tab is not taken, and the backtest page is told the proposal
        # the Trading tab shows
        steps = [_from_trading({"type": "kalshi-trading", "query": _Q2}),
                 ["click", "tab-backtest"], _from_backtest({"type": "kalshi-ready"})]
        if shown == "run":
            steps.append(_from_trading({"type": "kalshi-run", "run": _RUN}))
        steps += [["click", f"tab-{shown}"], ["snap", "before"],
                  _from_backtest({"type": "kalshi-bar", "query": _Q}), ["snap", "after"],
                  ["click", "trading-reload"], ["snap", "reloaded"]]
        snaps = _relay(tmp_path, steps)
        before, after = snaps["before"], snaps["after"]
        assert after["posted"] == [_apply(_Q2)]
        assert after["el"]["trading-frame"]["src"] == before["el"]["trading-frame"]["src"]
        assert (after["loads"], after["replaced"]) == (before["loads"], before["replaced"])
        assert after["el"][f"tab-{shown}"]["attrs"]["aria-selected"] == "true"
        # Nor is it kept for later
        assert snaps["reloaded"]["el"]["trading-frame"]["src"] == f"{_TRADING_URL}?{_Q2}"

    @pytest.mark.parametrize("query", [
        "a" * (_LONGEST + 1), "k=0.8#top", "k=0.8 x", "k=0.8/x",
        "k=0.8?x=1", "k=0.8;x", "k=<b>", 'k="x"', "k=0.8\n", "k=0.8\\x", "k=café",
        "a:b@c", "k=0.8 ", 12, None, True, ["k=0.8"], {"k": "0.8"},
        # One character too long as the browser sends it, which writes the apostrophe as %27
        "'" + "a" * (_LONGEST - 2)])
    def test_an_odd_or_over_long_query_is_refused(self, tmp_path, query):
        snaps = _relay(tmp_path, [
            _from_trading({"type": "kalshi-trading", "query": query}),
            ["click", "trading-reload"], ["snap", "trading"],
            ["click", "tab-backtest"], _from_backtest({"type": "kalshi-ready"}),
            _from_backtest({"type": "kalshi-bar", "query": query}), ["snap", "bar"]])
        assert snaps["trading"]["el"]["trading-frame"]["src"] == _TRADING_URL
        bar = snaps["bar"]
        assert bar["posted"] == []
        assert bar["el"]["trading-frame"]["src"] == _TRADING_URL
        assert bar["loads"]["trading-frame"] == 2

    @pytest.mark.parametrize("query", [
        "a" * _LONGEST,
        # The longest with an apostrophe, which the browser sends as %27
        "'" + "a" * (_LONGEST - 3),
        # Every character a URL-encoded query holds
        "exclude_category=Kids%27+Shows&x=AZaz09-_.!~*'()%25&y=+"])
    def test_the_longest_query_and_every_query_character_are_taken(self, tmp_path, query):
        snaps = _relay(tmp_path, [
            _from_trading({"type": "kalshi-trading", "query": query}),
            ["click", "trading-reload"], ["snap", "trading"]])
        assert snaps["trading"]["el"]["trading-frame"]["src"] == f"{_TRADING_URL}?{query}"

    def test_a_run_from_the_trading_tab_opens_the_run_tab(self, tmp_path):
        snaps = _relay(tmp_path, [
            ["click", "tab-trading"], _from_trading({"type": "kalshi-trading", "query": _Q}),
            ["snap", "trading"], _from_trading({"type": "kalshi-run", "run": _RUN}),
            ["snap", "run"]])
        assert snaps["trading"]["el"]["tab-run"]["hidden"] is True
        run = snaps["run"]
        el = run["el"]
        # The run's page in the Run frame, its tab shown and chosen
        assert el["run-frame"]["src"] == _RUN_URL + _RUN
        assert el["tab-run"]["hidden"] is False
        assert _shown(run) == (["false", "false", "false", "false", "false", "false", "true"],
                               [True, True, True, True, True, True, False])
        # The Trading frame back on the trading page for the same proposal (loaded at start,
        # when its tab was chosen and after the run), each frame a fresh copy
        assert el["trading-frame"]["src"] == f"{_TRADING_URL}?{_Q}"
        assert run["loads"] == {"trading-frame": 3, "run-frame": 1}
        assert run["replaced"] == 3
        assert run["posted"] == [] and run["timers"] == []

    @pytest.mark.parametrize("shown", ["live", "backtest", "data", "pairs", "models"])
    def test_a_run_reported_while_another_tab_is_shown_leaves_that_tab(self, tmp_path, shown):
        snap = _relay(tmp_path, [
            ["click", f"tab-{shown}"], _from_trading({"type": "kalshi-run", "run": _RUN}),
            ["snap", "run"]])["run"]
        el = snap["el"]
        assert el["run-frame"]["src"] == _RUN_URL + _RUN
        assert el["tab-run"]["hidden"] is False
        assert el[f"tab-{shown}"]["attrs"]["aria-selected"] == "true"
        assert el["tab-run"]["attrs"]["aria-selected"] == "false"
        assert el["panel-run"]["hidden"] is True
        # No proposal reported yet: the trading page as it opens on its own
        assert el["trading-frame"]["src"] == _TRADING_URL
        assert snap["loads"]["trading-frame"] == 2

    def test_the_same_run_twice_does_not_load_its_page_again(self, tmp_path):
        snaps = _relay(tmp_path, [
            ["click", "tab-trading"], _from_trading({"type": "kalshi-run", "run": _RUN}),
            ["snap", "first"], ["click", "tab-trading"],
            _from_trading({"type": "kalshi-run", "run": _RUN}), ["snap", "again"],
            ["click", "tab-trading"], _from_trading({"type": "kalshi-run", "run": _RUN2}),
            ["snap", "another"]])
        # (the Trading frame loads at start, after each run and each time its tab is chosen
        # after one)
        assert snaps["first"]["loads"] == {"trading-frame": 3, "run-frame": 1}
        # The same run: the Run tab is chosen again, but its frame is left as it is
        again = snaps["again"]
        assert again["el"]["run-frame"]["src"] == _RUN_URL + _RUN
        assert again["loads"] == {"trading-frame": 5, "run-frame": 1}
        assert again["el"]["tab-run"]["attrs"]["aria-selected"] == "true"
        # Another run replaces it
        another = snaps["another"]
        assert another["el"]["run-frame"]["src"] == _RUN_URL + _RUN2
        assert another["loads"] == {"trading-frame": 7, "run-frame": 2}

    @pytest.mark.parametrize("source, origin", [
        ("run-frame", _DEFAULTS), ("backtest-frame", _BACKTEST), ("backtest-frame", _DEFAULTS),
        ("data-frame", _BACKTEST), ("pairs-frame", _BACKTEST), ("models-frame", _BACKTEST),
        (None, _DEFAULTS),
        # The pages the Trading and Run frames held before the tab page replaced them
        ("old:trading-frame", _DEFAULTS), ("old:run-frame", _DEFAULTS)])
    def test_a_run_reported_by_any_other_frame_is_ignored(self, tmp_path, source, origin):
        # The run page in the Run frame reloads itself while the run goes on and reports
        # its id each time; only a run page that opened in the Trading frame is a new run
        snaps = _relay(tmp_path, [
            ["click", "tab-trading"], _from_trading({"type": "kalshi-run", "run": _RUN}),
            ["click", "tab-trading"], ["snap", "before"],
            _message(source, origin, {"type": "kalshi-run", "run": _RUN2}), ["snap", "after"]])
        before, after = snaps["before"], snaps["after"]
        assert after["el"]["run-frame"]["src"] == _RUN_URL + _RUN
        assert after["loads"] == before["loads"] == {"trading-frame": 4, "run-frame": 1}
        assert _shown(after) == _shown(before) == (
            ["false", "false", "true", "false", "false", "false", "false"],
            [True, True, False, True, True, True, True])

    @pytest.mark.parametrize("run", [
        "0123456789ABCDEF", "0123456789abcde", "0123456789abcdef0", "0123456789abcdeg",
        "../../saved", "0123456789abcdef\n", " 0123456789abcdef", "0123456789abcdef/x",
        "", 1234567890123456, None, ["0123456789abcdef"]])
    def test_a_malformed_run_id_is_ignored(self, tmp_path, run):
        snap = _relay(tmp_path, [
            ["click", "tab-trading"], _from_trading({"type": "kalshi-run", "run": run}),
            ["snap", "after"]])["after"]
        assert "run-frame" not in snap["el"]
        assert snap["el"]["tab-run"]["hidden"] is True
        assert snap["loads"] == {"trading-frame": 2}
        assert snap["el"]["tab-trading"]["attrs"]["aria-selected"] == "true"

    @pytest.mark.parametrize("data", [
        "kalshi-run", None, 5, [], ["kalshi-run", _RUN], {"type": "kalshi-trading"},
        {"type": "kalshi-apply", "query": _Q}, {"type": "kalshi-bar", "query": _Q},
        {"query": _Q}, {"run": _RUN}])
    def test_a_message_of_another_shape_is_ignored(self, tmp_path, data):
        snaps = _relay(tmp_path, [
            ["click", "tab-backtest"], ["click", "tab-trading"], _from_trading(data),
            ["click", "tab-backtest"], _from_backtest({"type": "kalshi-ready"}),
            ["click", "trading-reload"], ["snap", "after"]])
        after = snaps["after"]
        assert after["posted"] == []
        assert after["el"]["trading-frame"]["src"] == _TRADING_URL
        assert after["el"]["tab-run"]["hidden"] is True
        assert "run-frame" not in after["loads"]

    def test_a_ready_backtest_page_is_told_the_proposal(self, tmp_path):
        snaps = _relay(tmp_path, [
            ["click", "tab-backtest"], _from_backtest({"type": "kalshi-ready"}), ["snap", "none"],
            _from_trading({"type": "kalshi-trading", "query": _Q}), ["snap", "told"],
            _from_backtest({"type": "kalshi-ready"}), ["snap", "again"],
            ["click", "tab-trading"], ["snap", "trading"],
            _from_backtest({"type": "kalshi-ready"}), ["snap", "other-tab"]])
        # With no proposal reported yet there is nothing to tell
        assert snaps["none"]["posted"] == []
        assert snaps["told"]["posted"] == [_apply(_Q)]
        # Each time it says its bar is ready, it is told the proposal again, on any tab
        assert snaps["again"]["posted"] == [_apply(_Q)]
        assert snaps["other-tab"]["posted"] == [_apply(_Q)]
        # Telling it never moves the Trading frame
        assert snaps["told"]["loads"]["trading-frame"] == 1
        assert snaps["other-tab"]["loads"] == snaps["trading"]["loads"]

    def test_an_emptied_backtest_frame_is_told_nothing_until_it_opens_again(self, tmp_path):
        snaps = _relay(tmp_path, [
            ["click", "tab-backtest"], ["click", "tab-live"], ["timers"], ["snap", "emptied"],
            # The frame holds no page now: nothing is sent to it
            _from_trading({"type": "kalshi-trading", "query": _Q}),
            _from_backtest({"type": "kalshi-ready"}), ["snap", "closed"],
            ["click", "tab-backtest"], ["snap", "reopened"],
            # The page the emptied frame held is no longer heard
            _message("old:backtest-frame", _BACKTEST, {"type": "kalshi-ready"}),
            _message("old:backtest-frame", _BACKTEST, {"type": "kalshi-bar", "query": _Q2}),
            ["snap", "old"],
            # The page loaded again says its bar is ready: it is told the proposal, once
            _from_backtest({"type": "kalshi-ready"}), ["snap", "open"]])
        emptied = snaps["emptied"]
        assert emptied["el"]["backtest-frame"]["src"] == ""
        assert emptied["replaced"] == 1
        assert snaps["closed"]["posted"] == []
        reopened = snaps["reopened"]
        assert reopened["el"]["backtest-frame"]["src"] == live_dashboard.BACKTEST_URL
        assert reopened["posted"] == []
        old = snaps["old"]
        assert old["posted"] == []
        assert old["el"]["trading-frame"]["src"] == _TRADING_URL
        assert old["loads"]["trading-frame"] == 1
        assert snaps["open"]["posted"] == [_apply(_Q)]

    def test_only_the_backtest_data_pairs_and_models_frames_are_emptied(self, tmp_path):
        delay = config.LIVE_DASHBOARD_FRAME_UNLOAD_SECONDS * 1000
        snaps = _relay(tmp_path, [
            ["click", "tab-trading"], _from_trading({"type": "kalshi-run", "run": _RUN}),
            ["snap", "run"], ["click", "tab-backtest"], ["click", "tab-data"],
            ["click", "tab-pairs"], ["click", "tab-models"], ["click", "tab-trading"],
            ["click", "tab-run"], ["click", "tab-live"], ["snap", "hidden"], ["timers"],
            ["snap", "emptied"], ["click", "tab-trading"], ["click", "tab-run"],
            ["snap", "back"]])
        # Choosing the Trading or Run tab, or leaving one, starts no timer
        assert snaps["run"]["timers"] == []
        # Only the four frames the tab page loads on demand get one each
        assert snaps["hidden"]["timers"] == [delay, delay, delay, delay]
        emptied = snaps["emptied"]
        assert emptied["replaced"] - snaps["hidden"]["replaced"] == 4
        assert emptied["el"]["backtest-frame"]["src"] == ""
        assert emptied["el"]["data-frame"]["src"] == ""
        assert emptied["el"]["pairs-frame"]["src"] == ""
        assert emptied["el"]["models-frame"]["src"] == ""
        # The Trading and Run frames keep their pages
        assert emptied["el"]["trading-frame"]["src"] == _TRADING_URL
        assert emptied["el"]["run-frame"]["src"] == _RUN_URL + _RUN
        # Coming back loads the trading page again (as every time its tab is chosen) and
        # leaves the Run frame's page as it was; no timer is started
        back = snaps["back"]
        assert back["loads"] == {"trading-frame": 5, "run-frame": 1, "backtest-frame": 1,
                                 "data-frame": 1, "pairs-frame": 1, "models-frame": 1}
        assert (back["timers"], back["replaced"]) == ([], emptied["replaced"] + 1)

    def test_the_script_points_frames_only_at_its_own_addresses(self):
        script = live_dashboard._SCRIPT
        # Every address it sets on a frame: the backtest, Data, Pairs and Models pages'
        # (FRAMES), the trading page's at start, and the one point() puts on a fresh copy of a frame
        assert Counter(re.findall(r"\.src = ([^;]+);", script)) == Counter({
            "FRAMES[name][1]": 1, "TRADING_URL": 1, "url": 1})
        # point() is given only the trading page's address (with a checked query, through
        # tradingPage), a run page's (with a checked id) and the scheduler's and Models
        # pages' own fixed ones; nothing else from a message reaches an address
        assert re.findall(r"\bpoint\('([\w-]+)', ([^;]+)\);", script) == [
            ("models-frame", "MODELS_URL"), ("scheduler-frame", "SCHEDULER_URL"),
            ("trading-frame", "tradingPage()"), ("run-frame", "RUN_URL + m.run"), ("scheduler-frame", "SCHEDULER_URL")]
        assert ("function tradingPage() { return TRADING_URL + (QUERY === null ? '' : '?' + "
                "QUERY); }") in script
        # QUERY is set only from a query goodQuery passed, RUN only from an id RUN_ID passed
        assert re.findall(r"\bQUERY = ([^;]+);", script) == ["null", "m.query", "m.query"]
        assert script.count("goodQuery(m.query)") == 2
        assert "m.type === 'kalshi-trading' && goodQuery(m.query)" in script
        assert "m.type === 'kalshi-bar' && goodQuery(m.query)" in script
        # A choice on the backtest bar is taken only while the Backtest tab is shown and no
        # press of the trading page's buttons is on its way
        assert re.search(r"if \(SHOWN === 'backtest' && !SENDING\) \{\n(\s*//[^\n]*\n)*"
                         r"\s*QUERY = m\.query;"
                         r"\n\s*loadTrading\(true\);\n\s*\} else \{", script)
        assert ("m.type === 'kalshi-run' && typeof m.run === 'string' && RUN_ID.test(m.run)"
                in script)
        assert "var QUERY_TEXT = /^[A-Za-z0-9_.!~*\\x27()%&=+-]*$/;" in script
        assert ("q.length + 2 * (q.length - q.replace(/\\x27/g, '').length) <= MAX_QUERY"
                in script)
        assert "var RUN_ID = /^[0-9a-f]{16}$/;" in script
        # One message listener, taking each frame's messages only from its window and origin:
        # the Data, Pairs and Models frames are never listened to
        assert script.count("addEventListener('message'") == 1
        assert re.findall(r"sentBy\(e, '([\w-]+)', (\w+)\)", script) == [
            ("trading-frame", "DEFAULTS_ORIGIN"), ("backtest-frame", "BACKTEST_ORIGIN")]
        assert "return w !== null && e.source === w && e.origin === origin;" in script
        # It sends one message, to the backtest page, addressed to the backtest origin
        assert re.findall(r"\.postMessage\(([^;]*)\);", script) == [
            "{type: 'kalshi-apply', query: QUERY, seq: TOLD}, BACKTEST_ORIGIN"]
        # The number it sends back is a choice's only once goodSeq passed it
        assert re.findall(r"\bTOLD = ([^;]+);", script) == ["0", "0", "goodSeq(m.seq) ? m.seq : 0"]
        # It never reaches into a frame's page, opens a window or moves the tab page
        for word in ("contentDocument", "document.domain", "location", "window.open",
                     "window.top", "window.parent", "eval(", "innerHTML", "document.write",
                     "allow-top-navigation"):
            assert word not in script, word


class TestTheDefaultsServerAgrees:
    """The tab page and the live-defaults server name each other alike: where its pages are,
    where they send their messages, the longest query and a run's id.
    defaults_server is read here only; live_dashboard itself never imports it."""

    def test_its_pages_tell_the_tab_page_and_no_other(self):
        assert live_dashboard._PAGE_ORIGIN in config.LIVE_DASHBOARD_ORIGINS
        assert set(config.LIVE_DASHBOARD_ORIGINS) == {
            live_dashboard._PAGE_ORIGIN, f"http://localhost:{config.LIVE_DASHBOARD_PORT}"}
        # The notifier sends each message to exactly those two origins, in one place
        notify = defaults_server._NOTIFY_JS
        assert (f"{json.dumps(list(config.LIVE_DASHBOARD_ORIGINS))}.forEach(function (origin) "
                "{ window.parent.postMessage(message, origin); });") in notify
        assert notify.count("postMessage") == 1
        # The arming script sends one message, that a press is on its way, to those two
        confirm = defaults_server._CONFIRM_JS
        assert (f"{json.dumps(list(config.LIVE_DASHBOARD_ORIGINS))}.forEach(function(origin) "
                "{\n          window.parent.postMessage({type: 'kalshi-sending'}, origin);") in confirm
        assert confirm.count("postMessage") == 1
        # The backtest port's pages may be framed by those same two
        framed = dict(live_dashboard._FRAMED_HEADERS)["Content-Security-Policy"]
        assert framed == "frame-ancestors " + " ".join(config.LIVE_DASHBOARD_ORIGINS)

    def test_the_frames_point_where_it_listens(self):
        assert (defaults_server.DEFAULTS_SERVER_HOST, defaults_server.DEFAULTS_SERVER_PORT) == (
            config.DEFAULTS_SERVER_HOST, config.DEFAULTS_SERVER_PORT)
        assert live_dashboard._DEFAULTS_ORIGIN == (
            f"http://{defaults_server.DEFAULTS_SERVER_HOST}:{defaults_server.DEFAULTS_SERVER_PORT}")
        assert live_dashboard.TRADING_URL == live_dashboard._DEFAULTS_ORIGIN + "/confirm"
        assert live_dashboard.RUN_URL == live_dashboard._DEFAULTS_ORIGIN + "/runs/"
        # Every run id the server makes (16 hexadecimal digits) is one the tab page takes
        assert defaults_server._RUN_ID.pattern == "[0-9a-f]{16}"
        assert "var RUN_ID = /^[0-9a-f]{16}$/;" in live_dashboard._SCRIPT

    def test_the_longest_query_is_the_server_s_limit(self):
        # The longest query the tab page takes, sent as a browser sends it, is answered by
        # the server's own handler, and one character more is refused: the HTTP layer's
        # limit on the request line is the tighter of the server's two. Each request goes
        # through the handler's whole reading of its request line and headers, from memory;
        # only the answer is replaced, by a note of what it would have been
        address = urlsplit(live_dashboard.TRADING_URL)
        assert _LONGEST == min(
            config.DEFAULTS_SERVER_MAX_REQUEST_BYTES - len(f"{address.path}?"),
            config.DEFAULTS_SERVER_REQUEST_LINE_MAX_BYTES
            - len(f"GET {address.path}? HTTP/1.1\r\n"))
        assert defaults_server.DEFAULTS_SERVER_MAX_REQUEST_BYTES == (
            config.DEFAULTS_SERVER_MAX_REQUEST_BYTES)

        def answer(sent: str) -> list:
            answered = []
            handler = object.__new__(defaults_server._Handler)
            handler.client_address = ("127.0.0.1", 5555)
            handler.rfile = io.BytesIO(f"GET {address.path}?{sent} HTTP/1.1\r\n"
                                       f"Host: {address.netloc}\r\n\r\n".encode("ascii"))
            handler.wfile = io.BytesIO()
            handler._send = lambda response: answered.append(response.status)
            handler._serve = lambda body: answered.append("served")
            handler.handle_one_request()
            return answered

        assert answer("a" * _LONGEST) == ["served"]
        assert answer("a" * (_LONGEST + 1)) == [414]
        # The browser writes an apostrophe as %27, which the tab page counts as three
        # characters: the longest query with one is served, one character more is not
        with_apostrophe = "'" + "a" * (_LONGEST - 3)
        assert len(with_apostrophe) + 2 * with_apostrophe.count("'") == _LONGEST
        assert answer(with_apostrophe.replace("'", "%27")) == ["served"]
        assert answer(("'" + "a" * (_LONGEST - 2)).replace("'", "%27")) == [414]

    def test_the_trading_page_s_proposal_is_one_the_tab_page_takes(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "PROJECT_ROOT", tmp_path)
        config.save_live_defaults(config.LiveSettings(
            tier_floors=False, spread_band=(0.0, 0.5), interval_discount=0.8, size_cap=0.1,
            exclude_categories=("Kids' Shows",), exclude_tags=("Sports · Basketball",),
            rebalance=True), source="")
        app = defaults_server._App(config.DEFAULTS_SERVER_PORT, key=b"k" * 32)
        address = urlsplit(live_dashboard.TRADING_URL)

        def told(target: str) -> dict:
            response = app.handle(defaults_server._Request("GET", target, address.netloc))
            assert response.status == 200, response.body
            found = re.search(r'<body data-dashboard-message="([^"]*)">', response.body)
            return json.loads(html.unescape(found.group(1)))

        # The trading page as the tab page first loads it: the saved defaults, as a query
        # made only of the characters the tab page takes, well inside the longest
        first = told(address.path)
        assert first["type"] == "kalshi-trading"
        query = first["query"]
        assert re.fullmatch(r"[A-Za-z0-9_.!~*'()%&=+-]+", query), query
        assert len(query) + 2 * query.count("'") <= _LONGEST
        assert "exclude_category=Kids%27+Shows" in query
        # The address the tab page builds from it (Reload, or after a run) proposes the same
        assert told(f"{address.path}?{query}") == first


# ---- keeping it read-only and away from the order path -----------------------------

def _imports_in(source: str) -> set[str]:
    """
    The package's own modules some source imports, however it spells the import.

    "from . import x", "from .x import y", "from kalshi_betting import x",
    "from kalshi_betting.x import y" and "import kalshi_betting.x" each name x.
    """
    found = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom) and node.level:
            if node.module:
                found.add(node.module)
            else:
                found |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module == "kalshi_betting":
            found |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and (node.module or "").startswith("kalshi_betting."):
            found.add(node.module.split(".", 1)[-1])
        elif isinstance(node, ast.Import):
            found |= {alias.name.split(".", 1)[-1] for alias in node.names
                      if alias.name.startswith("kalshi_betting.")}
    return found


def _package_imports(module) -> set[str]:
    """The package's own modules a module imports."""
    return _imports_in(inspect.getsource(module))


class TestIsolation:
    def test_what_each_module_imports_from_the_package(self):
        assert _package_imports(live_portfolio) == {
            "auth", "config", "historical", "reporter", "dashboard", "treasury", "_http"}
        assert _package_imports(live_dashboard) == {
            "config", "live_portfolio", "historical", "treasury", "_http"}

    def test_no_other_module_imports_either(self):
        names = [m.name for m in pkgutil.iter_modules(kalshi_betting.__path__)]
        assert {"live_portfolio", "live_dashboard"} <= set(names)
        for name in names:
            module = importlib.import_module(f"kalshi_betting.{name}")
            imported = _package_imports(module)
            if name != "live_dashboard":
                assert "live_portfolio" not in imported, name
            assert "live_dashboard" not in imported, name

    def test_every_kalshi_read_goes_through_one_get(self):
        names = {"signed_request_json", "_signed_raw_get", "fetch_json_page",
                 "api_call_with_retry", "create_order"}

        def named(module) -> list[tuple[str, str]]:
            out = []
            parents = {}
            tree = ast.parse(inspect.getsource(module))
            for parent in ast.walk(tree):
                for child in ast.iter_child_nodes(parent):
                    parents[child] = parent
            for node in ast.walk(tree):
                found = (node.attr if isinstance(node, ast.Attribute)
                         else node.id if isinstance(node, ast.Name) else None)
                if found is None:
                    continue
                owner = node
                while owner is not None and not isinstance(owner, ast.FunctionDef):
                    owner = parents.get(owner)
                out.append((found, owner.name if owner is not None else ""))
            return out

        portfolio = named(live_portfolio)
        assert {owner for name, owner in portfolio if name == "_historical_get"} == {"_get"}
        assert not {name for name, _ in portfolio} & names
        dashboard_names = {name for name, _ in named(live_dashboard)}
        assert not dashboard_names & (names | {"_historical_get", "_get"})

    def test_the_record_of_each_read_stays_out_of_git(self):
        # Every page load writes the cash and every holding there
        root = Path(__file__).resolve().parents[1]
        git = shutil.which("git")
        if git is None or not (root / ".git").exists():
            pytest.skip("not a git checkout")
        for name in (config.LIVE_PORTFOLIO_LOG_FILE.name, config.LIVE_DASHBOARD_LOG_FILE.name):
            done = subprocess.run([git, "check-ignore", "-q", "--no-index", name], cwd=root,
                                  capture_output=True, text=True, timeout=60)
            assert done.returncode == 0, f"{name} is not ignored by git"

    def test_importing_it_loads_no_order_path_module(self):
        code = ("import json, sys, kalshi_betting.live_dashboard\n"
                "print(json.dumps(sorted(m for m in sys.modules "
                "if m.startswith('kalshi_betting'))))")
        done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                              timeout=120, cwd=str(Path(__file__).resolve().parents[1]))
        assert done.returncode == 0, done.stderr
        loaded = set(json.loads(done.stdout.strip().splitlines()[-1]))
        assert "kalshi_betting.live_dashboard" in loaded
        # Nor the Data page's builder, nor the backtest that runs it, nor the Pairs
        # page's builder, nor the Models page's builder: the Data, Pairs and Models tabs
        # serve the pages they write, from disk. The pair database's own modules
        # (pair_db, pair_features) are not in this list: the backtester, which the
        # dashboard already loads, imports them for its list of potential pairs, so they
        # are loaded here without the dashboard asking; test_it_never_opens_the_pair_database
        # checks that the dashboard's own imports never name them
        for name in ("trader", "main", "scheduler", "run_lock", "defaults_server", "v2_probe",
                     "eda", "backtest", "pair_page", "model_page", "new_models"):
            assert f"kalshi_betting.{name}" not in loaded, name

    def test_it_never_opens_the_pair_database(self):
        # The Pairs tab serves the page pair_page.build_pair_page wrote, and the Models tab
        # the page model_page.build_model_page wrote, each from disk: this module imports
        # no database or model library, and its one use of the database's name is config's,
        # for the note shown while there is no Pairs page
        tree = ast.parse(inspect.getsource(live_dashboard))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported |= {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and not node.level:
                imported.add((node.module or "").split(".")[0])
        assert not imported & {"sqlite3", "pandas", "numpy", "plotly", "sklearn", "xgboost"}
        # Nor does it import the Pairs or Models page's builder or the pair database's
        # modules, by an absolute or a relative import, at module level or inside a function
        named = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                named |= {(node.module or "").split(".")[-1]} | {alias.name for alias in node.names}
            elif isinstance(node, ast.Import):
                named |= {alias.name.split(".")[-1] for alias in node.names}
        assert not named & {"pair_page", "pair_db", "pair_features", "model_page"}
        used = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name) and node.value.id == "config"
                and node.attr.startswith("PAIR_")}
        assert used == {"PAIR_DATA_PAGE_FILENAME", "PAIR_DATA_FILENAME"}
        # All it reads of the Models page's settings is the page's file name, and the tag
        # near its start that says which saved settings it was built with
        used = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name) and node.value.id == "config"
                and node.attr.startswith("MODEL_")}
        assert used == {"MODEL_PAGE_FILENAME", "MODEL_PAGE_SETTINGS_META",
                        "MODEL_PAGE_SETTINGS_MAX_BYTES"}


class TestSchedulerTab:
    """The Scheduler tab: a frame of the live-defaults server's scheduler page."""

    def test_each_visit_loads_the_scheduler_page_afresh(self, tmp_path):
        snaps = _relay(tmp_path, [
            ["snap", "start"], ["click", "tab-scheduler"], ["snap", "first"],
            ["click", "tab-scheduler"], ["snap", "same"], ["click", "tab-live"],
            ["click", "tab-scheduler"], ["snap", "again"]])
        assert "scheduler-frame" not in snaps["start"]["loads"]
        assert snaps["first"]["el"]["scheduler-frame"]["src"] == live_dashboard.SCHEDULER_URL
        assert snaps["first"]["loads"]["scheduler-frame"] == 1
        # Its tab clicked while shown loads nothing; coming back loads it again
        assert snaps["same"]["loads"]["scheduler-frame"] == 1
        assert snaps["again"]["loads"]["scheduler-frame"] == 2
